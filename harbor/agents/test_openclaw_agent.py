#!/usr/bin/env python3
"""Offline regression tests for OpenClawAgent.

Covers config delivery with and without a mounted logs directory, the gateway model entry
(reasoning and output limit), result parsing with a trailing log line, session export, tool
success, session definitions, response ids, reasoning, call windows, the node version, harbor's
preflight and the denied subagent tools. Upstream `OpenClaw.run` runs as is.

SKIP (exit 0) when harbor is not installed, since the import fails.
Run: python3 agents/test_openclaw_agent.py
"""

import asyncio
import json
import os
import re
import shutil
import sys
import tempfile
from collections import Counter
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    import harbor  # noqa: F401
except ImportError as exc:  # pragma: no cover - harbor not installed in the dev environment
    print(f"SKIP: harbor 가 없습니다 ({exc})")
    sys.exit(0)

# Only a missing harbor counts as SKIP; a path moved by an upgrade fails the import below.
import spans  # noqa: E402
from harbor.agents.factory import AgentFactory
from harbor.agents.installed.openclaw import OpenClaw
from harbor.environments.base import ExecResult
from harbor.models.agent.context import AgentContext
from harbor.models.trial.config import AgentConfig

from agents import openclaw_agent  # noqa: E402
from agents.openclaw_agent import (  # noqa: E402
    SESSION_FILE,
    OpenClawAgent,
    _export_session_transcript,
)
from studio.providers.llm.openai_compatible import ModelLimits  # noqa: E402
from studio.services import model_limits  # noqa: E402
from studio.services.runs import RUNTIMES, _agent_kwargs  # noqa: E402

SAMPLE = Path(__file__).resolve().parent.parent / "samples" / "openclaw" / "agent"

# `tools` of the first and next prompts' `context.compiled` (v2026.10.9).
FIRST_TOOLS = [
    {"name": "exec", "description": "Run a shell command", "parameters": {"type": "object"}},
    {"name": "read", "description": "Read a file", "parameters": {"type": "object"}},
]
LATER_TOOLS = [FIRST_TOOLS[0]]
# Differs from both lists above, so picking the wrong field shows.
VISIBLE_TOOLS = [FIRST_TOOLS[1]]

# Trimmed `openclaw sessions export-trajectory` output of 2026.8.1; the two `context.compiled`
# events are built from the constants above, not measured.
EXPORTED_EVENTS = [
    {"source": "runtime", "type": "session.started", "ts": "2026-09-29T04:31:50.000Z", "data": {}},
    {
        "source": "runtime",
        "type": "context.compiled",
        "ts": "2026-09-29T04:31:50.500Z",
        "data": {"tools": FIRST_TOOLS},
    },
    {
        "source": "transcript",
        "type": "user.message",
        "ts": "2026-09-29T04:31:50.627Z",
        "data": {"message": {"role": "user", "content": "fix it"}},
    },
    {
        "source": "transcript",
        "type": "assistant.message",
        "ts": "2026-09-29T04:31:55.321Z",
        "data": {
            "message": {
                "role": "assistant",
                "content": [
                    {"type": "toolCall", "id": "call-1", "name": "exec", "arguments": {"cmd": "ls"}}
                ],
                "usage": {"input": 30, "output": 5, "cacheRead": 0},
            }
        },
    },
    {
        "source": "transcript",
        "type": "tool.result",
        "ts": "2026-09-29T04:31:55.850Z",
        "data": {
            "message": {
                "role": "toolResult",
                "toolCallId": "call-1",
                "content": [{"type": "text", "text": "a.txt"}],
            }
        },
    },
    {
        "source": "runtime",
        "type": "context.compiled",
        "ts": "2026-09-29T04:31:56.000Z",
        "data": {"tools": LATER_TOOLS},
    },
    {
        "source": "transcript",
        "type": "assistant.message",
        "ts": "2026-09-29T04:31:57.756Z",
        "data": {
            "message": {
                "role": "assistant",
                "content": [{"type": "text", "text": "DONE"}],
                "usage": {"input": 40, "output": 3, "cacheRead": 10},
            }
        },
    },
]

# A fake openclaw mimicking only the export command.
FAKE_OPENCLAW = """#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
workspace = args[args.index("--workspace") + 1]
out = os.path.join(workspace, ".openclaw", "trajectory-exports", args[args.index("--output") + 1])
os.makedirs(out, exist_ok=True)
with open(os.path.join(out, "events.jsonl"), "w") as f:
    f.write(open(os.environ["FAKE_EVENTS"]).read())
print(json.dumps({"outputDir": out, "sessionKey": args[args.index("--session-key") + 1]}))
"""

# Trimmed `openclaw agent --json` output of OpenClaw 2026.8.1, with log lines around the result.
STDOUT_WITH_TRAILING_LOG = """[provider-transport-fetch] [model-fetch] start provider=openai
{
  "payloads": [{"text": "done"}],
  "meta": {
    "agentMeta": {
      "sessionFile": "agent:main:main",
      "usage": {"input": 100, "output": 20, "cacheRead": 50}
    }
  }
}
[agents/agent-command] [agent] run 1 ended with stopReason=stop
"""

TARGET = "/logs/agent/openclaw.upload.json"


def _uploaded_config(agent: OpenClawAgent) -> dict:
    return json.loads((agent.logs_dir / agent._UPLOAD_CONFIG_FILENAME).read_text())


class _Capabilities:
    def __init__(self, mounted: bool) -> None:
        self.mounted = mounted


class _StubEnv:
    """Mimics only what the adapter calls and records calls in order."""

    default_user = "root"

    def __init__(self, mounted: bool) -> None:
        self.capabilities = _Capabilities(mounted)
        self.calls: list[tuple[str, str]] = []

    async def exec(self, command=None, env=None, **_kw):
        self.calls.append(("exec", command or ""))
        return ExecResult(stdout="", return_code=0)

    async def upload_file(self, source_path, target_path):
        self.calls.append(("upload_file", str(target_path)))


def _ran(mounted: bool, **kwargs) -> tuple[list[tuple[str, str]], dict]:
    """Runs upstream `run` with a gateway key and address; returns the calls and uploaded config."""
    with tempfile.TemporaryDirectory() as tmp:
        agent = OpenClawAgent(
            **kwargs,
            logs_dir=Path(tmp),
            model_name="openai/z-ai/glm-5.2",
            extra_env={
                "OPENAI_API_KEY": "sk-not-a-real-key",
                "OPENAI_BASE_URL": "https://gateway.invalid/v1",
            },
        )
        env = _StubEnv(mounted)
        asyncio.run(agent.run("fix it", env, AgentContext()))
        return env.calls, _uploaded_config(agent)


def _edited_session(logs_dir: Path) -> None:
    """Marks the first exit-code-0 exec as an error and clears both values of the first read."""
    path = logs_dir / SESSION_FILE
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    results = [row["message"] for row in rows if row["message"].get("role") == "toolResult"]
    next(r for r in results if (r.get("details") or {}).get("exitCode") == 0)["isError"] = True
    read = next(r for r in results if r.get("toolName") == "read")
    del read["isError"]
    path.write_text("\n".join(json.dumps(row) for row in rows), encoding="utf-8")


def _tool_oks(edit=None) -> tuple[Counter, AgentContext]:
    """`ok` distribution of tool spans after the adapter's post-run processing, and the context."""
    with tempfile.TemporaryDirectory() as tmp:
        shutil.copytree(SAMPLE, tmp, dirs_exist_ok=True)
        if edit is not None:
            edit(Path(tmp))
        context = AgentContext()
        agent = OpenClawAgent(logs_dir=Path(tmp), model_name="openai/z-ai/glm-5.2")
        agent.populate_context_post_run(context)
        trajectory = json.loads((Path(tmp) / spans.TRAJECTORY_FILE).read_text(encoding="utf-8"))
    rows = spans.from_atif(trajectory, "0" * 32, floor=0.0)
    return Counter((row["name"], row["ok"]) for row in rows if row["type"] == "tool"), context


def _response_ids(edit=None) -> list:
    """Response ids on each llm span of the sample; None when missing."""
    with tempfile.TemporaryDirectory() as tmp:
        shutil.copytree(SAMPLE, tmp, dirs_exist_ok=True)
        if edit is not None:
            edit(Path(tmp))
        OpenClawAgent(
            logs_dir=Path(tmp), model_name="openai/z-ai/glm-5.2"
        ).populate_context_post_run(AgentContext())
        trajectory = json.loads((Path(tmp) / spans.TRAJECTORY_FILE).read_text(encoding="utf-8"))
    return [
        json.loads(row["attrs"]).get(spans.EXTRA_RESPONSE_ID)
        for row in spans.from_atif(trajectory, "0" * 32, floor=0.0)
        if row["type"] == "llm"
    ]


def _session_response_ids() -> list[str]:
    failures = []
    rows = [
        json.loads(line)
        for line in (SAMPLE / SESSION_FILE).read_text(encoding="utf-8").splitlines()
    ]
    sent = [
        row["message"].get("responseId")
        for row in rows
        if row.get("type") == "message" and row["message"].get("role") == "assistant"
    ]
    got = _response_ids()
    if got != sent or None in sent:
        failures.append(f"샘플 llm span 의 응답 id 가 세션 순서와 다르다: {got!r}")

    def blanked(logs_dir: Path) -> None:
        path = logs_dir / SESSION_FILE
        rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        replies = [row["message"] for row in rows if row["message"].get("role") == "assistant"]
        del replies[1]["responseId"]
        path.write_text("\n".join(json.dumps(row) for row in rows), encoding="utf-8")

    got = _response_ids(blanked)
    if got != [sent[0], None, *sent[2:]]:
        failures.append(f"responseId 가 없는 메시지의 스텝이 비지 않았다: {got[:3]!r}")

    def extra_reply(logs_dir: Path) -> None:
        # More messages than steps.
        path = logs_dir / SESSION_FILE
        orphan = {"type": "message", "message": {"role": "assistant", "responseId": "x"}}
        path.write_text(
            f"{path.read_text(encoding='utf-8')}\n{json.dumps(orphan)}", encoding="utf-8"
        )

    with mock.patch.object(OpenClaw, "populate_context_post_run", lambda self, context: None):
        got = _response_ids(extra_reply)
    if any(value is not None for value in got):
        failures.append(f"스텝 수와 메시지 수가 다른데 응답 id 를 실었다: {got[:3]!r}")
    return failures


def _reasonings(edit=None) -> list:
    """Reasoning on each llm span of the sample; None when missing."""
    with tempfile.TemporaryDirectory() as tmp:
        shutil.copytree(SAMPLE, tmp, dirs_exist_ok=True)
        if edit is not None:
            edit(Path(tmp))
        OpenClawAgent(
            logs_dir=Path(tmp), model_name="openai/z-ai/glm-5.2"
        ).populate_context_post_run(AgentContext())
        trajectory = json.loads((Path(tmp) / spans.TRAJECTORY_FILE).read_text(encoding="utf-8"))
    outputs = [
        json.loads(row["output"] or "null")
        for row in spans.from_atif(trajectory, "0" * 32, floor=0.0)
        if row["type"] == "llm"
    ]
    return [output.get("reasoning") if isinstance(output, dict) else None for output in outputs]


def _session_reasoning() -> list[str]:
    failures = []
    rows = [
        json.loads(line)
        for line in (SAMPLE / SESSION_FILE).read_text(encoding="utf-8").splitlines()
    ]
    wanted = [
        "".join(b["thinking"] for b in row["message"]["content"] if b.get("type") == "thinking")
        or None
        for row in rows
        if row.get("type") == "message" and row["message"].get("role") == "assistant"
    ]
    got = _reasonings()
    if got != wanted or not any(wanted):
        failures.append(f"llm span 의 추론이 세션 메시지의 thinking 과 다르다: {got[:5]!r}")

    def extra_reply(logs_dir: Path) -> None:
        path = logs_dir / SESSION_FILE
        orphan = {
            "type": "message",
            "message": {"role": "assistant", "content": [{"type": "thinking", "thinking": "x"}]},
        }
        path.write_text(
            f"{path.read_text(encoding='utf-8')}\n{json.dumps(orphan)}", encoding="utf-8"
        )

    # The sample's 23 steps differ from the 24 messages.
    with mock.patch.object(OpenClaw, "populate_context_post_run", lambda self, context: None):
        got = _reasonings(extra_reply)
    if any(value is not None for value in got):
        failures.append(f"스텝 수와 메시지 수가 다른데 추론을 실었다: {got[:5]!r}")
    return failures


def _session_windows() -> list[str]:
    rows = [
        json.loads(line)
        for line in (SAMPLE / SESSION_FILE).read_text(encoding="utf-8").splitlines()
    ]
    wanted = [
        (
            row["message"]["timestamp"] / 1000,
            datetime.fromisoformat(row["timestamp"].replace("Z", "+00:00")).timestamp(),
        )
        for row in rows
        if row.get("type") == "message" and row["message"].get("role") == "assistant"
    ]
    with tempfile.TemporaryDirectory() as tmp:
        shutil.copytree(SAMPLE, tmp, dirs_exist_ok=True)
        OpenClawAgent(
            logs_dir=Path(tmp), model_name="openai/z-ai/glm-5.2"
        ).populate_context_post_run(AgentContext())
        trajectory = json.loads((Path(tmp) / spans.TRAJECTORY_FILE).read_text(encoding="utf-8"))
    got = [
        (row["start"], row["end"])
        for row in spans.from_atif(trajectory, "0" * 32, floor=0.0)
        if row["type"] == "llm"
    ]
    if got != wanted:
        return [f"llm span 구간이 세션의 호출 구간과 다르다: {got[:2]!r} ({wanted[:2]!r})"]
    # The second call took 42 seconds; a window shifted by one call is about 3.
    if not 40 < got[1][1] - got[1][0] < 45:
        return [f"둘째 호출의 폭이 {got[1][1] - got[1][0]:.1f}s 다"]
    return []


def _fill_tokens(self, context: AgentContext) -> None:
    context.n_input_tokens = 123


def _tool_ok() -> list[str]:
    failures = []
    # The one false is an exec with exit code 2 and `isError` false.
    sample = Counter({("exec", True): 28, ("exec", False): 1})
    sample += Counter({("read", True): 2, ("write", True): 2})
    edited = sample - Counter({("exec", True): 1, ("read", True): 1})
    edited += Counter({("exec", False): 1, ("read", None): 1})
    for label, edit, expected in (
        ("샘플", None, sample),
        ("isError true 와 빈 두 값", _edited_session, edited),
    ):
        oks, _ = _tool_oks(edit)
        if oks != expected:
            failures.append(f"{label}의 tool span ok 분포가 {dict(oks)!r} 다 ({dict(expected)!r})")
    with (
        mock.patch.object(OpenClaw, "populate_context_post_run", _fill_tokens),
        mock.patch.object(openclaw_agent, "_oks", side_effect=ValueError("boom")),
    ):
        _, context = _tool_oks()
    if context.n_input_tokens != 123:
        failures.append(f"보정이 실패하면 상류의 토큰이 {context.n_input_tokens!r} 로 바뀐다")
    return failures


# Tells a missing definitions field from a null one.
ABSENT = "absent"


def _functions(defined) -> list | None:
    """The `function` fields of the session definitions; None when not a list (missing or null)."""
    return [d.get("function") for d in defined] if isinstance(defined, list) else None


def _exported(events: list[dict], raw_prefix: str = "") -> tuple[list[dict], list | str | None]:
    """Steps and session definitions after post-run processing with `events` as the exported
    session; `ABSENT` when the field is missing. `raw_prefix` inserts non-JSON lines.
    """
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "openclaw.txt").write_text(STDOUT_WITH_TRAILING_LOG)
        (root / "events.jsonl").write_text(
            raw_prefix + "".join(json.dumps(e) + "\n" for e in events)
        )
        fake = root / "openclaw"
        fake.write_text(FAKE_OPENCLAW)
        fake.chmod(0o755)
        with mock.patch.dict(os.environ, {"FAKE_EVENTS": str(root / "events.jsonl")}):
            _export_session_transcript(logs_dir=str(root), openclaw=str(fake))
        agent = OpenClawAgent(logs_dir=root, model_name="openai/z-ai/glm-5.2")
        agent.populate_context_post_run(AgentContext())
        trajectory = json.loads((root / "trajectory.json").read_text())
    return trajectory["steps"], trajectory["agent"].get("tool_definitions", ABSENT)


def _system_prompt() -> list[str]:
    """The first `context.compiled` system prompt goes only on lines that carry every message."""
    compiled = {**EXPORTED_EVENTS[1], "data": {"tools": FIRST_TOOLS, "systemPrompt": "SP"}}
    events = [EXPORTED_EVENTS[0], compiled, *EXPORTED_EVENTS[2:]]
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "openclaw.txt").write_text(STDOUT_WITH_TRAILING_LOG)
        (root / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))
        fake = root / "openclaw"
        fake.write_text(FAKE_OPENCLAW)
        fake.chmod(0o755)
        with mock.patch.dict(os.environ, {"FAKE_EVENTS": str(root / "events.jsonl")}):
            _export_session_transcript(logs_dir=str(root), openclaw=str(fake))
        written = (root / openclaw_agent.SYSTEM_PROMPT_FILE).read_text()
        user = {"role": "user", "content": "fix it"}
        reply = {"role": "assistant", "content": "ok"}
        lines = [
            {"calls": ["a"], "input": [user], "input_continues": False},
            {"calls": ["b"], "input": [reply], "input_continues": True},
            {"calls": ["c"]},
        ]
        got = openclaw_agent._with_system_prompt(lines, root)
    failures = []
    if json.loads(written) != "SP":
        failures.append(f"시스템 프롬프트 파일이 {written!r} 다")
    wanted = [
        {
            "calls": ["a"],
            "input": [{"role": "system", "content": "SP"}, user],
            "input_continues": False,
        },
        lines[1],
        lines[2],
    ]
    if got != wanted:
        failures.append(f"시스템 프롬프트를 붙인 줄이 {got!r} 다")
    return failures


def _copied_session_tools() -> list | None:
    """Session definitions from the `.trajectory.jsonl` of versions before 2026.8.1.

    Built from the measured export's runtime lines, not from a real run of such a version.
    """
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        logs = root / "logs"
        sessions = root / "sessions"
        logs.mkdir()
        sessions.mkdir()
        session_file = sessions / "abc.jsonl"
        shutil.copy(SAMPLE / SESSION_FILE, session_file)
        shutil.copy(SAMPLE / SESSION_FILE, logs / SESSION_FILE)
        runtime = [e for e in EXPORTED_EVENTS if e["source"] == "runtime"]
        (sessions / "abc.trajectory.jsonl").write_text(
            "".join(json.dumps(e) + "\n" for e in runtime)
        )
        (logs / "openclaw.txt").write_text(
            STDOUT_WITH_TRAILING_LOG.replace('"agent:main:main"', json.dumps(str(session_file)))
        )
        _export_session_transcript(logs_dir=str(logs), openclaw=str(root / "missing"))
        agent = OpenClawAgent(logs_dir=logs, model_name="openai/z-ai/glm-5.2")
        agent.populate_context_post_run(AgentContext())
        trajectory = json.loads((logs / "trajectory.json").read_text())
    return trajectory["agent"].get("tool_definitions")


def _node_version() -> list[str]:
    """`nvm use` in this adapter's commands picks the version upstream `install` installed."""

    async def no_system_tools(*_a, **_kw):
        return None

    env = _StubEnv(mounted=False)
    with tempfile.TemporaryDirectory() as tmp:
        agent = OpenClawAgent(
            logs_dir=Path(tmp),
            model_name="openai/z-ai/glm-5.2",
            version="2026.8.1",
            extra_env={
                "OPENAI_API_KEY": "sk-not-a-real-key",
                "OPENAI_BASE_URL": "https://gateway.invalid/v1",
            },
        )
        with mock.patch.object(OpenClaw, "ensure_system_dependencies", no_system_tools):
            asyncio.run(agent.install(env))
        asyncio.run(agent.run("fix it", env, AgentContext()))
    commands = [cmd for kind, cmd in env.calls if kind == "exec"]
    installed = {v for cmd in commands for v in re.findall(r"nvm install (\d+)", cmd)}
    failures = []
    if len(installed) != 1:
        failures.append(f"상류 설치가 깐 node 판이 {sorted(installed)!r} 다")
    markers = (
        "openclaw plugins install ",
        f"nohup node {openclaw_agent.REQUEST_TOOLS_REMOTE} ",
        "_export_session_transcript()",
    )
    for marker in markers:
        used = [set(re.findall(r"nvm use (\d+)", cmd)) for cmd in commands if marker in cmd]
        if used != [installed]:
            failures.append(
                f"`{marker.strip()}` 명령이 고르는 node 판이 {used!r} 다 ({installed!r})"
            )
    return failures


def _preflight() -> list[str]:
    """Runs harbor's job start check with the kwargs Studio sets for this runtime."""
    runtime = RUNTIMES["openclaw"]
    limits = runtime.limit_binding.apply(ModelLimits(context_window=None, max_output_tokens=131072))
    payload = SimpleNamespace(agent_version="2026.8.1", config_specs=None, agent_options=None)
    kwargs = _agent_kwargs(runtime, None, payload, limits.kwargs) or {}

    def preflight(given: dict) -> None:
        config = AgentConfig(name=runtime.agent, model_name="openai/z-ai/glm-5.2", kwargs=given)
        AgentFactory.run_preflight(config, skip_credential_checks=True)

    failures = []
    if set(kwargs) != {"version", "max_output_tokens"}:
        failures.append(f"Studio 가 싣는 kwargs 가 {sorted(kwargs)!r} 다")
    try:
        preflight(kwargs)
    except ValueError as exc:
        failures.append(f"Studio 가 싣는 kwargs 를 job 시작 검사가 거절한다: {exc}")
    try:
        preflight({**kwargs, "not_an_option": 1})
    except ValueError:
        pass
    else:
        failures.append("모르는 kwarg 를 job 시작 검사가 거절하지 않는다")
    return failures


def main() -> int:
    failures = []
    failures.extend(_preflight())
    failures.extend(_system_prompt())
    failures.extend(_node_version())
    failures.extend(_tool_ok())
    failures.extend(_session_response_ids())
    failures.extend(_session_windows())
    failures.extend(_session_reasoning())

    calls, config = _ran(mounted=False)
    # Export hangs on upstream's `_copy_openclaw_session_file_to_agent_logs` hook.
    if not any(kind == "exec" and "_export_session_transcript()" in cmd for kind, cmd in calls):
        failures.append("상류 run 이 끝난 뒤 세션을 내보내는 명령을 부르지 않는다")
    copy = next(i for i, (kind, cmd) in enumerate(calls) if kind == "exec" and TARGET in cmd)
    if ("upload_file", TARGET) not in calls[:copy]:
        failures.append(f"마운트하지 않는 환경에서 복사 전에 {TARGET} 를 올리지 않는다")

    if ("upload_file", TARGET) in _ran(mounted=True)[0]:
        failures.append("마운트하는 환경에서도 설정 파일을 올린다")

    deny = config.get("tools", {}).get("deny")
    if deny != ["message", "sessions_spawn", "subagents", "sessions_yield"]:
        failures.append(f"하위 에이전트 도구가 tools.deny 에 없다: {deny!r}")
    mine = {"tools": {"deny": ["browser", "subagents"]}}
    deny = _ran(mounted=False, openclaw_config=mine)[1].get("tools", {}).get("deny")
    if deny != ["browser", "subagents", "message", "sessions_spawn", "sessions_yield"]:
        failures.append(f"사용자가 적은 tools.deny 와 합쳐지지 않는다: {deny!r}")

    entries = config.get("models", {}).get("providers", {}).get("openai", {}).get("models", [])
    if [e.get("reasoning") for e in entries] != [True]:
        failures.append(f"게이트웨이 모델 항목이 추론 모델로 적히지 않는다: {entries!r}")

    bound = model_limits.OPENCLAW.apply(ModelLimits(context_window=None, max_output_tokens=131072))
    limited = _ran(mounted=False, **bound.kwargs)[1]
    entries = limited.get("models", {}).get("providers", {}).get("openai", {}).get("models", [])
    if [e.get("maxTokens") for e in entries] != [131072]:
        failures.append(f"넘겨받은 출력 한도를 모델 항목에 적지 않는다: {entries!r}")
    if any("maxTokens" in e for e in config["models"]["providers"]["openai"]["models"]):
        failures.append("출력 한도를 넘겨받지 않았는데 모델 항목에 적는다")

    with tempfile.TemporaryDirectory() as tmp:
        agent = OpenClawAgent(logs_dir=Path(tmp), model_name="openai/z-ai/glm-5.2")
        (Path(tmp) / "openclaw.txt").write_text(STDOUT_WITH_TRAILING_LOG)
        context = AgentContext()
        agent.populate_context_post_run(context)
        if not (Path(tmp) / "trajectory.json").exists():
            failures.append("결과 뒤에 로그가 붙은 출력에서 trajectory 를 쓰지 않는다")
        if context.n_output_tokens != 20:
            failures.append(f"결과의 출력 토큰을 읽지 않는다: {context.n_output_tokens!r}")

    steps, defined = _exported(EXPORTED_EVENTS)
    tool_steps = [s for s in steps if s.get("tool_calls")]
    if len(steps) != 3 or len(tool_steps) != 1:
        failures.append(
            f"내보낸 세션이 메시지마다 step 으로 나뉘지 않는다: {[s['source'] for s in steps]}"
        )
    if _functions(defined) != FIRST_TOOLS:
        failures.append(f"세션 정의가 첫 context.compiled 의 tools 가 아니다: {defined!r}")
    compacted = [
        {**e, "data": {"tools": FIRST_TOOLS, "providerVisibleTools": VISIBLE_TOOLS}}
        if e["data"].get("tools") == FIRST_TOOLS
        else e
        for e in EXPORTED_EVENTS
    ]
    _, defined = _exported(compacted)
    if _functions(defined) != VISIBLE_TOOLS:
        failures.append(f"세션 정의가 첫 이벤트의 providerVisibleTools 가 아니다: {defined!r}")
    hidden = [
        {**e, "data": {"tools": FIRST_TOOLS, "providerVisibleTools": []}}
        if e["data"].get("tools") == FIRST_TOOLS
        else e
        for e in EXPORTED_EVENTS
    ]
    _, defined = _exported(hidden)
    if defined != []:
        failures.append(f"전부 숨긴 첫 이벤트의 세션 정의가 [] 가 아니다: {defined!r}")
    unreadable = [
        {**e, "data": {"tools": FIRST_TOOLS, "providerVisibleTools": None}}
        if e["data"].get("tools") == FIRST_TOOLS
        else e
        for e in EXPORTED_EVENTS
    ]
    _, defined = _exported(unreadable)
    if defined != ABSENT:
        failures.append(f"읽지 못한 첫 이벤트 대신 다음 이벤트의 목록이 실렸다: {defined!r}")
    nameless = [
        {**e, "data": {"tools": [{"description": "이름 없음"}]}}
        if e["data"].get("tools") == FIRST_TOOLS
        else e
        for e in EXPORTED_EVENTS
    ]
    _, defined = _exported(nameless)
    if defined != ABSENT:
        failures.append(f"옮길 수 없는 항목이 든 목록이 정의 칸으로 실렸다: {defined!r}")
    # The marker shape of v2026.10.9 `limitTrajectoryPayloadValue`.
    cut = {"truncated": True, "reason": "trajectory-array-size-limit", "originalLength": 70}
    big_enum = {"type": "object", "properties": {"kind": {"enum": ["a", cut]}}}
    truncated = [
        {**e, "data": {"tools": [{**FIRST_TOOLS[0], "parameters": big_enum}]}}
        if e["data"].get("tools") == FIRST_TOOLS
        else e
        for e in EXPORTED_EVENTS
    ]
    _, defined = _exported(truncated)
    if defined != ABSENT:
        failures.append(f"잘라 낸 schema 가 세션 정의로 실렸다: {defined!r}")
    # Each object in `examples` meets only one of the marker's two conditions.
    named = {
        "type": "object",
        "properties": {"truncated": {"type": "boolean"}, "reason": {"type": "string"}},
        "examples": [
            {"truncated": True, "reason": "too long"},
            {"truncated": "yes", "reason": "trajectory-note"},
        ],
    }
    lookalike = [
        {**e, "data": {"tools": [{**FIRST_TOOLS[0], "parameters": named}]}}
        if e["data"].get("tools") == FIRST_TOOLS
        else e
        for e in EXPORTED_EVENTS
    ]
    _, defined = _exported(lookalike)
    if _functions(defined) != [{**FIRST_TOOLS[0], "parameters": named}]:
        failures.append(f"truncated, reason 칸을 가진 정상 schema 가 빠졌다: {defined!r}")
    _, defined = _exported(EXPORTED_EVENTS, raw_prefix="not json\n")
    if _functions(defined) != FIRST_TOOLS:
        failures.append(f"JSON 이 아닌 줄 뒤의 세션 정의를 잃었다: {defined!r}")
    defined = _copied_session_tools()
    if _functions(defined) != FIRST_TOOLS:
        failures.append(f"세션 파일을 옮긴 판에서 세션 정의를 싣지 않았다: {defined!r}")

    for line in failures:
        print(f"FAIL: {line}")
    if failures:
        return 1
    print(
        "OK: 마운트 없는 환경에서 복사 전 업로드, 마운트 환경은 상류 그대로, "
        "게이트웨이 모델은 추론 모델, 넘겨받은 출력 한도 기록, 뒤따르는 로그 무시, "
        "내보낸 세션으로 step 분할, isError 와 종료 코드의 tool ok, 보정 실패 뒤 토큰 유지, "
        "첫 context.compiled 가 보낸 tools 의 세션 정의, 세션 순서의 응답 id, 호출 구간, 추론, "
        "상류가 깐 node 판, Studio kwargs 의 job 시작 검사, 하위 에이전트 도구 감춤"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
