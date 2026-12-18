#!/usr/bin/env python3
"""Offline regression tests for OpenHandsSdkAgent's delivery path.

The task container has no git, credentials or uv, so the repo is uploaded and synced in place.

SKIP (exit 0) when harbor is not installed.
Run: python3 agents/test_openhands_sdk.py
"""

import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    import harbor  # noqa: F401
except ImportError as exc:  # pragma: no cover - harbor not installed in the dev environment
    print(f"SKIP: harbor 가 없습니다 ({exc})")
    sys.exit(0)

import spans
import start_environment
from harbor.agents.factory import AgentFactory
from harbor.environments.base import ExecResult
from harbor.models.agent.context import AgentContext
from harbor.models.trial.config import AgentConfig

from agents import atif_dump, openhands_sdk_agent
from agents.agent_repo import DEFAULT_AGENT_DIR
from agents.openhands_sdk_agent import (
    BASE_URL_ENV,
    COMPLETIONS_DIR,
    KEY_ENV,
    MODEL_ENV,
    TRAJECTORY_ENV,
    TRAJECTORY_PATH,
    OpenHandsSdkAgent,
)

SAMPLE = Path(__file__).resolve().parent.parent / "samples" / "openhands-sdk" / "agent"
TRACE = "0" * 32
MODEL = "openrouter/z-ai/glm-5.2"
INSTRUCTION = "fix the failing test"
KEY = "sk-not-a-real-key"


class _StubEnv:
    """Mimics only what the adapter calls and records calls in order."""

    default_user = "root"

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        # Full commands from exec and the env at the time; `calls` holds only the first line.
        self.commands: list[tuple[str, dict]] = []
        self.uploaded: list[tuple[Path, set[str]]] = []

    async def exec(self, command=None, env=None, **_kw):
        self.commands.append((command or "", dict(env or {})))
        self.calls.append(("exec", (command or "").strip().splitlines()[0]))
        return ExecResult(stdout="", return_code=0)

    async def upload_dir(self, source_dir, target_dir):
        self.calls.append(("upload_dir", str(target_dir)))
        root = Path(source_dir)
        self.uploaded.append((root, {str(i.relative_to(root)) for i in root.rglob("*")}))

    async def upload_file(self, source_path, target_path):
        self.calls.append(("upload_file", str(target_path)))


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], check=True, capture_output=True, text=True).stdout.strip()


def _agent(logs: Path, source: str, **kwargs) -> OpenHandsSdkAgent:
    # The key arrives through `agents[].env`, which harbor passes as `extra_env`.
    return OpenHandsSdkAgent(
        logs_dir=logs,
        model_name=MODEL,
        agent_source=source,
        extra_env={"OPENROUTER_API_KEY": KEY},
        **kwargs,
    )


def _ran(agent: OpenHandsSdkAgent) -> _StubEnv:
    """Runs `install()` then `run()` and returns the environment holding the calls."""
    env = _StubEnv()
    asyncio.run(agent.install(env))
    asyncio.run(agent.run(INSTRUCTION, env, AgentContext()))
    return env


def _check_install(env: _StubEnv) -> list[str]:
    """The repo upload comes first and that path is synced after; upstream setup does not run."""
    out: list[str] = []
    kinds = [kind for kind, _ in env.calls]
    if "upload_dir" not in kinds:
        return ["레포가 올라가지 않았다"]

    after = " ".join(cmd for cmd, _ in env.commands[kinds.index("upload_dir") :])
    if f"uv sync --project {DEFAULT_AGENT_DIR}" not in after:
        out.append(f"올린 경로를 sync 하지 않는다: {after!r}")
    if f"UV_PROJECT_ENVIRONMENT={DEFAULT_AGENT_DIR}/.venv" not in after:
        out.append(f"venv 자리를 못박지 않는다: {after!r}")

    everything = " ".join(cmd for cmd, _ in env.commands)
    if "astral.sh/uv" not in everything:
        out.append("uv 를 받지 않는다. task 컨테이너에는 uv 가 없다")
    # Upstream's fixed venv and runner, which the repo replaces here.
    if "openhands-sdk-venv" in everything:
        out.append("상류의 고정 venv 를 만들었다. 쓰지도 않을 SDK 를 한 번 더 받는다")
    if any(target == "/installed-agent/run_agent.py" for kind, target in env.calls):
        out.append("상류 러너를 올렸다. 이 runtime 에서 부르는 것은 레포의 진입점이다")
    return out


def _plain(commands: list) -> list[tuple]:
    """Normalizes `commands` entries to (command, ...) tuples; each file stores them differently."""
    return [item if isinstance(item, tuple) else (item,) for item in commands]


def _check_ownership(env: _StubEnv, writer: str) -> list[str]:
    """Writes into the uploaded tree only after handing it to the agent user, since `upload_dir`
    makes it owned by root."""
    commands = [cmd for cmd, *_ in _plain(env.commands)]
    owned = [i for i, cmd in enumerate(commands) if "chown -R" in cmd and DEFAULT_AGENT_DIR in cmd]
    writes = [i for i, cmd in enumerate(commands) if writer in cmd]
    if not owned:
        return ["올린 트리를 에이전트 사용자에게 넘기지 않는다"]
    if not writes:
        return [f"{writer!r} 를 부르지 않았다"]
    if owned[0] > writes[0]:
        return [f"{writer!r} 가 소유자 변경보다 먼저다"]
    return []


def _check_run(env: _StubEnv, want_entry: str) -> list[str]:
    """Instruction, key, model and trajectory path reach the run command and its env."""
    out: list[str] = []
    runs = [(cmd, e) for cmd, e in env.commands if want_entry in cmd]
    if not runs:
        return [f"진입점 {want_entry!r} 를 부르지 않았다: {[c for c, _ in env.commands]!r}"]
    command, run_env = runs[-1]

    if INSTRUCTION not in command:
        out.append(f"지시문이 인자로 안 갔다: {command!r}")
    if f"{DEFAULT_AGENT_DIR}/.venv/bin/" not in command:
        out.append(f"sync 한 venv 의 진입점을 안 부른다: {command!r}")
    if run_env.get(KEY_ENV) != KEY:
        out.append(f"키가 상류 이름으로 안 갔다: {sorted(run_env)!r}")
    if run_env.get(TRAJECTORY_ENV) != TRAJECTORY_PATH:
        out.append(f"trajectory 경로가 안 갔다: {run_env.get(TRAJECTORY_ENV)!r}")
    # Literal names, as SDK `LLM.load_from_env` reads them; comparing constants would miss a typo.
    logging = (run_env.get("LLM_LOG_COMPLETIONS"), run_env.get("LLM_LOG_COMPLETIONS_FOLDER"))
    if logging != ("true", "/logs/agent/completions"):
        out.append(f"completion 로그를 켜는 값이 안 갔다: {logging!r}")
    # Keep the prefix; litellm picks the provider from it.
    if run_env.get(MODEL_ENV) != MODEL:
        out.append(f"모델이 상류 이름·형태로 안 갔다: {run_env.get(MODEL_ENV)!r}")
    # No base_url nobody chose, which would override what litellm knows from the prefix.
    if BASE_URL_ENV in run_env:
        out.append(f"정해 주지 않은 base_url 이 실렸다: {run_env[BASE_URL_ENV]!r}")
    return out


def _check_entry_resolution(root: Path, logs: Path) -> list[str]:
    """A declared script takes precedence over `entry_file`, which is used without a declaration."""
    out: list[str] = []

    packaged = root / "packaged"
    packaged.mkdir()
    (packaged / "pyproject.toml").write_text(
        "[project]\nname='oh-agent'\nversion='0'\n"
        "[project.scripts]\noh-agent='oh_agent:main'\n"
        "[build-system]\nrequires=['hatchling']\nbuild-backend='hatchling.build'\n"
    )
    (packaged / "main.py").write_text("def main() -> None:\n    pass\n")
    out.extend(
        _check_run(_ran(_agent(logs, str(packaged))), f"{DEFAULT_AGENT_DIR}/.venv/bin/oh-agent")
    )

    plain = root / "plain"
    plain.mkdir()
    (plain / "pyproject.toml").write_text("[project]\nname='x'\nversion='0'\n")
    (plain / "main.py").write_text("def main() -> None:\n    pass\n")
    out.extend(
        _check_run(
            _ran(_agent(logs, str(plain))),
            f"{DEFAULT_AGENT_DIR}/.venv/bin/python {DEFAULT_AGENT_DIR}/main.py",
        )
    )

    # A repo without an entry point stops here, not in the task container.
    empty = root / "empty"
    empty.mkdir()
    (empty / "pyproject.toml").write_text("[project]\nname='x'\nversion='0'\n")
    try:
        _ran(_agent(logs, str(empty)))
    except RuntimeError:
        pass
    else:
        out.append("진입점이 없는 레포가 통과했다")
    return out


@contextmanager
def _without(*names: str):
    """Temporarily removes those names, since harbor also reads keys from `os.environ`."""
    saved = {name: os.environ.pop(name) for name in names if name in os.environ}
    try:
        yield
    finally:
        os.environ.update(saved)


def _check_missing_key(logs: Path, source: Path) -> list[str]:
    """A missing key stops right here; passing an empty value would push the cause into the SDK."""
    agent = OpenHandsSdkAgent(logs_dir=logs, model_name=MODEL, agent_source=str(source))
    env = _StubEnv()
    asyncio.run(agent.install(env))
    with _without(KEY_ENV, "OPENROUTER_API_KEY"):
        try:
            asyncio.run(agent.run(INSTRUCTION, env, AgentContext()))
        except ValueError:
            return []
    return ["키가 없는데 실행이 나갔다"]


def _check_preflight() -> list[str]:
    """harbor's pre-job check passes with the kwargs studio passes this runtime; harbor 0.25.0
    rejects the whole job over any unknown name."""
    config = AgentConfig(
        name="agents.openhands_sdk_agent:OpenHandsSdkAgent",
        model_name="litellm_proxy/z-ai/glm-5.2",
        kwargs={
            "agent_source": "https://github.com/example/oh-agent.git",
            "agent_ref": "0" * 40,
            "agent_subdir": "packages/agent",
            "entry_file": "main.py",
        },
        env={KEY_ENV: KEY, BASE_URL_ENV: "https://gateway.invalid/v1"},
    )
    try:
        AgentFactory.run_preflight(config)
    except Exception as exc:  # noqa: BLE001 - report exactly what blocked it
        return [f"studio 의 kwargs 를 harbor preflight 가 거절한다: {type(exc).__name__}: {exc}"]
    return []


def _check_git_excluded(origin: Path, logs: Path) -> list[str]:
    """`.git` is left out of the cloned repo, and the next trial reuses the same copy."""
    origin.mkdir(parents=True)
    _git("init", "-q", "-b", "main", str(origin))
    (origin / "pyproject.toml").write_text("[project]\nname='x'\nversion='0'\n")
    (origin / "main.py").write_text("def main() -> None:\n    pass\n")
    _git("-C", str(origin), "add", "-A")
    _git("-C", str(origin), "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init")
    head = _git("-C", str(origin), "rev-parse", "HEAD")

    agent = _agent(logs, f"file://{origin}")
    env = _StubEnv()
    asyncio.run(agent.install(env))

    out: list[str] = []
    if not env.uploaded:
        return ["레포가 올라가지 않았다"]
    work, names = env.uploaded[0]
    if any(name == ".git" or name.startswith(".git/") for name in names):
        out.append(".git 이 업로드 대상에 남았다")
    if agent.version() != head:
        out.append(f"체크아웃한 커밋이 판본으로 안 남았다: {agent.version()!r}")
    # In the trial directory, the parent of `logs_dir`, where fork reads it.
    record = json.loads((logs.parent / start_environment.FILE_NAME).read_text())
    if record.get("agent") != {"kind": "commit", "ref": head, "reason": None}:
        out.append(f"받은 커밋이 시작 환경 기록에 없다: {record.get('agent')!r}")

    again = _agent(logs, f"file://{origin}")
    env_again = _StubEnv()
    asyncio.run(again.install(env_again))
    if not env_again.uploaded or env_again.uploaded[0][0] != work:
        out.append("다음 trial 이 받아 둔 사본을 다시 쓰지 않았다")
    if again.version() != head:
        out.append(f"다시 쓴 사본의 커밋이 판본으로 안 남았다: {again.version()!r}")
    shutil.rmtree(work, ignore_errors=True)
    return out


def _check_usage_untouched(logs: Path, source: Path) -> list[str]:
    """Upstream reads tokens and cost: the adapter's `populate_context_post_run` calls it first."""
    # A mismatched file name would make the inherited method read nothing.
    (logs / Path(TRAJECTORY_PATH).name).write_text(
        json.dumps(
            {
                "final_metrics": {
                    "total_prompt_tokens": 400,
                    "total_completion_tokens": 60,
                    "total_cached_tokens": 250,
                    "total_cost_usd": 0.42,
                }
            }
        )
    )
    agent = _agent(logs, str(source))
    context = AgentContext()
    agent.populate_context_post_run(context)

    out: list[str] = []
    if context.n_input_tokens != 400:
        out.append(f"입력 토큰이 안 실렸다: {context.n_input_tokens!r}")
    if context.n_output_tokens != 60:
        out.append(f"출력 토큰이 안 실렸다: {context.n_output_tokens!r}")
    if context.n_cache_tokens != 250:
        out.append(f"캐시 토큰이 안 실렸다: {context.n_cache_tokens!r}")
    if context.cost_usd != 0.42:
        out.append(f"비용이 안 실렸다: {context.cost_usd!r}")
    return out


def _completion(response_id: str, call_ids: list[str], tools: list | None, text: bool) -> dict:
    """Shape of the completion log openhands-sdk 1.51.0 leaves, with only the fields read.

    Tool entries have `title` instead of `name`; MCP tools also carry `mcp_tool`.
    """
    calls = [{"id": c, "type": "function", "function": {"name": "x"}} for c in call_ids]
    completion = {
        "tools": tools,
        "kwargs": {},
        "response": {"id": response_id, "choices": [{"message": {"tool_calls": calls}}]},
    }
    if text:
        completion["raw_messages"] = []
    return completion


def _post_run(logs: Path) -> dict:
    """Runs post-run processing on a copy of the sample and returns its ATIF."""
    agent = OpenHandsSdkAgent(logs_dir=logs, model_name=MODEL, agent_source=str(logs))
    agent.populate_context_post_run(AgentContext())
    return json.loads((logs / spans.TRAJECTORY_FILE).read_text(encoding="utf-8"))


def _check_requested() -> list[str]:
    """Each step that called a tool carries the request tools of its response log.

    Steps cover a native log, a text log, a log with one name not in the definitions, and no log;
    the last two stay empty.
    """
    with tempfile.TemporaryDirectory() as tmp:
        logs = Path(tmp)
        shutil.copytree(SAMPLE, logs, dirs_exist_ok=True)
        before = json.loads((logs / spans.TRAJECTORY_FILE).read_text(encoding="utf-8"))
        names = [d["function"]["name"] for d in before["agent"]["tool_definitions"]]
        mcp = {"kind": "MCPToolDefinition", "title": "Think it over", "mcp_tool": {"name": "think"}}
        sent = [mcp if n == "think" else {"kind": "X", "title": n} for n in names]
        renamed = [*sent, {"kind": "X", "title": "Run unit tests"}]

        steps = [s for s in before["steps"] if s.get("source") == "agent" and s.get("tool_calls")]
        quarter = len(steps) // 4
        folder = logs / COMPLETIONS_DIR
        folder.mkdir()
        native = {"request_tool_format": "native", "request_tools": names}
        expected: dict[int, dict] = {}
        for index, step in enumerate(steps):
            group = min(index // quarter, 3)
            if group == 3:
                continue
            tools, text = [(sent, False), (sent, True), (renamed, False)][group]
            ids = [c["tool_call_id"] for c in step["tool_calls"]]
            completion = _completion(f"r{index}", ids, tools, text)
            (folder / f"m-{index}.json").write_text(json.dumps(completion), encoding="utf-8")
            if group == 0:
                expected[step["step_id"]] = native
            elif group == 1:
                expected[step["step_id"]] = {"request_tool_format": "text"}
        after = _post_run(logs)

    keys = (spans.EXTRA_REQUEST_TOOL_FORMAT, spans.EXTRA_REQUEST_TOOLS)
    rows = [
        {k: v for k, v in json.loads(row["attrs"]).items() if k in keys}
        for row in spans.from_atif(after, TRACE, floor=0.0)
        if row["type"] == "llm"
    ]
    agent_steps = [s for s in after["steps"] if s.get("source") == "agent"]
    out = []
    for step, attrs in zip(agent_steps, rows, strict=True):
        want = expected.get(step["step_id"], {})
        if attrs != want:
            out.append(f"스텝 {step['step_id']} 의 tools 가 {attrs!r} 다 ({want!r})")
    formats = {v["request_tool_format"] for v in expected.values()}
    if formats != {"native", "text"} or len(expected) == len(agent_steps):
        out.append(f"표본이 native, text, 빈 경우를 다 갖지 않는다: {formats!r}")
    return out


def _check_tools_field() -> list[str]:
    """Logs without a `tools` field are skipped; only null means "no tools sent"."""
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        for name, tools in {"null": None, "dict": {}}.items():
            completion = _completion(name, [f"c-{name}"], tools, False)
            (folder / f"{name}.json").write_text(json.dumps(completion), encoding="utf-8")
        missing = _completion("missing", ["c-missing"], None, False)
        del missing["tools"]
        (folder / "missing.json").write_text(json.dumps(missing), encoding="utf-8")
        _, found = openhands_sdk_agent._requests(folder, {"terminal"})
    expected = {"null": {"request_tool_format": "native", "request_tools": []}}
    return [] if found == expected else [f"tools 칸의 모양별 처리가 다르다: {found!r}"]


def _check_sent_messages() -> list[str]:
    """A log's `messages` (the conversation the SDK sent in that request) go per response id in the
    shape the screen reads, for text logs too."""
    messages = [
        {"role": "system", "content": "s"},
        {"role": "assistant", "content": None, "reasoning_content": "think", "tool_calls": []},
    ]
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        for name, text in {"native": False, "text": True}.items():
            completion = {**_completion(name, [f"c-{name}"], [], text), "messages": messages}
            (folder / f"{name}.json").write_text(json.dumps(completion), encoding="utf-8")
        _, found = openhands_sdk_agent._requests(folder, {"terminal"})
    wanted = [{"role": "system", "content": "s"}, {"role": "assistant", "reasoning": "think"}]
    got = {name: (found.get(name) or {}).get(atif_dump.SENT) for name in ("native", "text")}
    return [] if got == {"native": wanted, "text": wanted} else [f"보낸 messages 가 {got!r} 다"]


def _check_unreadable_log() -> list[str]:
    """One broken log file does not stop the other logs' tools from being recorded."""
    with tempfile.TemporaryDirectory() as tmp:
        logs = Path(tmp)
        shutil.copytree(SAMPLE, logs, dirs_exist_ok=True)
        before = json.loads((logs / spans.TRAJECTORY_FILE).read_text(encoding="utf-8"))
        step = next(s for s in before["steps"] if s.get("tool_calls"))
        call_id = step["tool_calls"][0]["tool_call_id"]
        folder = logs / COMPLETIONS_DIR
        folder.mkdir()
        (folder / "a-broken.json").write_text('{"tools": [', encoding="utf-8")
        completion = _completion("r0", [call_id], None, True)
        (folder / "b-good.json").write_text(json.dumps(completion), encoding="utf-8")
        after = _post_run(logs)
    got = next(s for s in after["steps"] if s["step_id"] == step["step_id"])
    studio = (got.get("extra") or {}).get("studio")
    if studio != {"response_id": "r0", "request_tool_format": "text"}:
        return [f"깨진 로그 하나 때문에 다른 로그의 tools 가 빠졌다: {studio!r}"]
    return []


def _check_without_definitions() -> list[str]:
    """Without `agent.tool_definitions` in the trajectory, native steps stay empty and only text
    steps are recorded; both get the response id."""
    with tempfile.TemporaryDirectory() as tmp:
        logs = Path(tmp)
        shutil.copytree(SAMPLE, logs, dirs_exist_ok=True)
        path = logs / spans.TRAJECTORY_FILE
        before = json.loads(path.read_text(encoding="utf-8"))
        del before["agent"]["tool_definitions"]
        path.write_text(json.dumps(before), encoding="utf-8")
        steps = [s for s in before["steps"] if s.get("tool_calls")]
        folder = logs / COMPLETIONS_DIR
        folder.mkdir()
        tools = [{"kind": "X", "title": "terminal"}]
        for index, (step, text) in enumerate(zip(steps[:2], (False, True), strict=True)):
            ids = [c["tool_call_id"] for c in step["tool_calls"]]
            completion = _completion(f"r{index}", ids, tools, text)
            (folder / f"m-{index}.json").write_text(json.dumps(completion), encoding="utf-8")
        after = _post_run(logs)
    got = {
        s["step_id"]: (s.get("extra") or {}).get("studio")
        for s in after["steps"]
        if s["step_id"] in (steps[0]["step_id"], steps[1]["step_id"])
    }
    expected = {
        steps[0]["step_id"]: {"response_id": "r0"},
        steps[1]["step_id"]: {"response_id": "r1", "request_tool_format": "text"},
    }
    return [] if got == expected else [f"정의가 없는 trajectory 의 처리가 다르다: {got!r}"]


def _check_malformed_logs() -> list[str]:
    """Malformed logs mixed in do not stop the other logs' tools from being recorded."""
    good_tools = [{"kind": "X", "title": "terminal"}]
    malformed = [
        [1],
        {"response": None},
        {"response": {"id": "a", "choices": None}},
        {"response": {"id": "b", "choices": 5}},
        {"response": {"id": "c", "choices": {"x": 1}}},
        {
            "response": {
                "id": "d",
                "choices": [
                    None,
                    {"message": None},
                    {"message": {"tool_calls": None}},
                    {"message": {"tool_calls": [None, {"id": 3}]}},
                ],
            },
            "tools": good_tools,
        },
        _completion("e", ["c-e"], ["terminal"], False),
        _completion("f", ["c-f"], [{"kind": "X", "mcp_tool": "terminal"}], False),
    ]
    with tempfile.TemporaryDirectory() as tmp:
        logs = Path(tmp)
        shutil.copytree(SAMPLE, logs, dirs_exist_ok=True)
        before = json.loads((logs / spans.TRAJECTORY_FILE).read_text(encoding="utf-8"))
        step = next(s for s in before["steps"] if s.get("tool_calls"))
        folder = logs / COMPLETIONS_DIR
        folder.mkdir()
        for index, completion in enumerate(malformed):
            (folder / f"a-{index}.json").write_text(json.dumps(completion), encoding="utf-8")
        ids = [c["tool_call_id"] for c in step["tool_calls"]]
        good = _completion("good", ids, good_tools, False)
        (folder / "b-good.json").write_text(json.dumps(good), encoding="utf-8")
        after = _post_run(logs)
        try:
            _, found = openhands_sdk_agent._requests(folder, {"terminal"})
        except Exception as exc:
            return [f"모양이 어긋난 로그에서 예외가 났다: {type(exc).__name__}: {exc}"]
    out = []
    got = next(s for s in after["steps"] if s["step_id"] == step["step_id"])
    studio = (got.get("extra") or {}).get("studio")
    if studio != {
        "response_id": "good",
        "request_tool_format": "native",
        "request_tools": ["terminal"],
    }:
        out.append(f"모양이 어긋난 로그 때문에 다른 로그의 tools 가 빠졌다: {studio!r}")
    # Logs mixing in tools whose names cannot be read are skipped.
    if set(found) - {"d", "good"}:
        out.append(f"이름을 읽지 못한 tool 이 섞인 로그가 실렸다: {sorted(found)!r}")
    return out


def _check_malformed_definitions() -> list[str]:
    """Malformed `agent.tool_definitions` still yield the names that can be read."""
    valid = {"function": {"name": "terminal"}}
    junk = [None, "x", {"function": None}, {"function": "x"}, {"function": {"name": 3}}]
    cases = {
        "목록": ([1], set()),
        "agent null": ({"agent": None}, set()),
        "agent 글자": ({"agent": "x"}, set()),
        "정의 null": ({"agent": {"tool_definitions": None}}, set()),
        "정의 dict": ({"agent": {"tool_definitions": {"x": 1}}}, set()),
        "섞인 항목": ({"agent": {"tool_definitions": [*junk, valid]}}, {"terminal"}),
    }
    out = []
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / spans.TRAJECTORY_FILE
        for label, (trajectory, expected) in cases.items():
            path.write_text(json.dumps(trajectory), encoding="utf-8")
            try:
                got = openhands_sdk_agent._defined(path)
            except Exception as exc:
                got = f"{type(exc).__name__}: {exc}"
            if got != expected:
                out.append(f"{label} 의 정의 이름이 {got!r} 다 ({expected!r})")
    return out


def _check_ambiguous() -> list[str]:
    """A call id in two logs has no pair, and a log naming the same tool twice stays empty.

    Text mode ids restart from `toolu_01` after summarization; `TerminalTool` subclasses repeat
    names.
    """
    terminal = {"kind": "X", "title": "terminal"}
    subclass = {"kind": "MyTerminal", "title": "terminal"}
    logs = {
        "r1": _completion("r1", ["toolu_01", "c1"], [terminal], True),
        "r2": _completion("r2", ["toolu_01"], [terminal], False),
        "r3": _completion("r3", ["c3"], [terminal, subclass], False),
    }
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        for name, completion in logs.items():
            (folder / f"{name}.json").write_text(json.dumps(completion), encoding="utf-8")
        responses, requests = openhands_sdk_agent._requests(folder, {"terminal"})
    out = []
    if responses != {"c1": "r1", "c3": "r3"}:
        out.append(f"두 로그에 나온 호출 id 가 짝에 남았다: {responses!r}")
    if "r3" in requests:
        out.append(f"같은 이름이 두 번 나온 로그가 실렸다: {requests['r3']!r}")
    return out


def _check_without_completions() -> list[str]:
    """ATIF of a sample without completion logs is the same as before post-run processing."""
    with tempfile.TemporaryDirectory() as tmp:
        logs = Path(tmp)
        shutil.copytree(SAMPLE, logs, dirs_exist_ok=True)
        before = (logs / spans.TRAJECTORY_FILE).read_bytes()
        _post_run(logs)
        after = (logs / spans.TRAJECTORY_FILE).read_bytes()
    return [] if before == after else ["completion 로그가 없는데 ATIF 가 바뀌었다"]


def main() -> int:
    failures: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        logs = root / "logs"
        logs.mkdir()

        source = root / "oh-agent"
        source.mkdir()
        (source / "pyproject.toml").write_text("[project]\nname='x'\nversion='0'\n")
        (source / "main.py").write_text("def main() -> None:\n    pass\n")

        ran = _ran(_agent(logs, str(source)))
        failures.extend(_check_install(ran))
        failures.extend(_check_ownership(ran, "uv sync --project"))
        failures.extend(_check_entry_resolution(root, logs))
        failures.extend(_check_missing_key(logs, source))
        failures.extend(_check_git_excluded(root / "origin", logs))
        failures.extend(_check_usage_untouched(logs, source))
    failures.extend(_check_preflight())
    failures.extend(_check_requested())
    failures.extend(_check_without_completions())
    failures.extend(_check_sent_messages())
    failures.extend(_check_tools_field())
    failures.extend(_check_unreadable_log())
    failures.extend(_check_without_definitions())
    failures.extend(_check_malformed_logs())
    failures.extend(_check_malformed_definitions())
    failures.extend(_check_ambiguous())

    for line in failures:
        print(f"FAIL: {line}")
    if failures:
        return 1
    print(
        "OK: 레포 업로드 후 소유자 이전·sync, 상류 준비 생략, 진입점 결정, "
        "상류 이름으로 모델·키 전달, studio kwargs 의 preflight, 키 부재 정지, 상류 usage 유지, "
        "completion 로그의 호출별 tools"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
