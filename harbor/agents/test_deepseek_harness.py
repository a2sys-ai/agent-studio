#!/usr/bin/env python3
"""Offline regression tests for DeepseekHarnessAgent's delivery path.

Covers the repo upload and `uv sync`, entry point resolution, the run command and env, gateway
key resolution, harbor's preflight, token sums from the event dump, per-step request tools from
`request/header` events, and sub-sessions moved under the parent trajectory.

Without harbor installed the imports fail, so it SKIPs (exit 0).
Run: python3 agents/test_deepseek_harness.py
"""

import asyncio
import contextlib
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

# Only a missing harbor counts as SKIP; paths moved by an upgrade fail the imports below.
import spans
import start_environment
from harbor.agents.factory import AgentFactory
from harbor.environments.base import ExecResult
from harbor.models.agent.context import AgentContext
from harbor.models.trajectories.trajectory import Trajectory
from harbor.models.trial.config import AgentConfig

from agents import atif_dump
from agents.agent_repo import DEFAULT_AGENT_DIR
from agents.deepseek_harness_agent import (
    EVENTS_ENV,
    EVENTS_FILE,
    EVENTS_PATH,
    KEY_ENV,
    MODEL_ENV,
    NOTIFICATIONS_ENV,
    NOTIFICATIONS_FILE,
    NOTIFICATIONS_PATH,
    DeepseekHarnessAgent,
)

MODEL = "deepseek/deepseek-v4-flash"
INSTRUCTION = "fix the failing test"
KEY = "sk-not-a-real-key"


class _StubEnv:
    """Mimics only what the adapter calls and records the calls in order."""

    default_user = "root"

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        # `calls` holds only each command's first line.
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


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], check=True, capture_output=True, text=True).stdout.strip()


def _agent(logs: Path, source: str, **kwargs) -> DeepseekHarnessAgent:
    # harbor passes `agents[].env` as `extra_env`, which `ModelConnectionSpec` resolves.
    return DeepseekHarnessAgent(
        logs_dir=logs,
        model_name=MODEL,
        agent_source=source,
        extra_env={"DEEPSEEK_API_KEY": KEY},
        **kwargs,
    )


def _ran(agent: DeepseekHarnessAgent) -> _StubEnv:
    """Runs `install()` then `run()` and returns the environment holding the calls."""
    env = _StubEnv()
    asyncio.run(agent.install(env))
    asyncio.run(agent.run(INSTRUCTION, env, AgentContext()))
    return env


def _check_install(env: _StubEnv) -> list[str]:
    """Whether the repo upload comes first and that path is synced after."""
    out: list[str] = []
    kinds = [kind for kind, _ in env.calls]
    if "upload_dir" not in kinds:
        return ["레포가 올라가지 않았다"]
    if env.calls[kinds.index("upload_dir")][1] != DEFAULT_AGENT_DIR:
        out.append(f"올린 자리가 어긋난다: {env.calls[kinds.index('upload_dir')]!r}")

    after = " ".join(cmd for cmd, _ in env.commands[kinds.index("upload_dir") :])
    if f"uv sync --project {DEFAULT_AGENT_DIR}" not in after:
        out.append(f"올린 경로를 sync 하지 않는다: {after!r}")
    if f"UV_PROJECT_ENVIRONMENT={DEFAULT_AGENT_DIR}/.venv" not in after:
        out.append(f"venv 자리를 못박지 않는다: {after!r}")
    if "astral.sh/uv" not in " ".join(cmd for cmd, _ in env.commands):
        out.append("uv 를 받지 않는다. task 컨테이너에는 uv 가 없다")
    return out


def _plain(commands: list) -> list[tuple]:
    """Normalizes `commands` entries to (command, ...) tuples."""
    return [item if isinstance(item, tuple) else (item,) for item in commands]


def _check_ownership(env: _StubEnv, writer: str) -> list[str]:
    """Whether writes into the uploaded tree happen after it is handed to the agent user.

    `upload_dir` creates the target as root, so writes before the handoff fail for non-root users.
    """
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
    """Whether the instruction, key and event path go to the run command and its env."""
    out: list[str] = []
    runs = [(cmd, e) for cmd, e in env.commands if want_entry in cmd]
    if not runs:
        return [f"진입점 {want_entry!r} 를 부르지 않았다: {[c for c, _ in env.commands]!r}"]
    command, run_env = runs[-1]

    if INSTRUCTION not in command:
        out.append(f"지시문이 인자로 안 갔다: {command!r}")
    if f"{DEFAULT_AGENT_DIR}/.venv/bin/" not in command:
        out.append(f"sync 한 venv 의 진입점을 안 부른다: {command!r}")
    if run_env.get("DEEPSEEK_API_KEY") != KEY:
        out.append(f"키가 실행 env 로 안 갔다: {sorted(run_env)!r}")
    if run_env.get(EVENTS_ENV) != EVENTS_PATH:
        out.append(f"이벤트 경로가 안 갔다: {run_env.get(EVENTS_ENV)!r}")
    if run_env.get(NOTIFICATIONS_ENV) != NOTIFICATIONS_PATH:
        out.append(f"알림 경로가 안 갔다: {run_env.get(NOTIFICATIONS_ENV)!r}")
    if run_env.get(MODEL_ENV) != "deepseek-v4-flash":
        out.append(f"모델 접두사가 안 벗겨졌다: {run_env.get(MODEL_ENV)!r}")
    return out


def _check_entry_resolution(root: Path, logs: Path) -> list[str]:
    """A declared script takes precedence over `entry_file`. Without a declaration, that file."""
    out: list[str] = []

    packaged = root / "packaged"
    packaged.mkdir()
    (packaged / "pyproject.toml").write_text(
        "[project]\nname='dsh-agent'\nversion='0'\n"
        "[project.scripts]\ndsh-agent='dsh_agent:main'\n"
        "[build-system]\nrequires=['hatchling']\nbuild-backend='hatchling.build'\n"
    )
    (packaged / "main.py").write_text("def main() -> None:\n    pass\n")
    out.extend(
        _check_run(_ran(_agent(logs, str(packaged))), f"{DEFAULT_AGENT_DIR}/.venv/bin/dsh-agent")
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

    # Failing here keeps the cause in the launcher's log rather than the container's.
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
    """Temporarily removes those names, since harbor falls back to `os.environ` for keys."""
    saved = {name: os.environ.pop(name) for name in names if name in os.environ}
    try:
        yield
    finally:
        os.environ.update(saved)


def _check_missing_key(logs: Path, source: Path) -> list[str]:
    """Whether a missing key stops here, not as an SDK auth error inside the container."""
    agent = DeepseekHarnessAgent(logs_dir=logs, model_name=MODEL, agent_source=str(source))
    env = _StubEnv()
    asyncio.run(agent.install(env))
    with _without(KEY_ENV):
        try:
            asyncio.run(agent.run(INSTRUCTION, env, AgentContext()))
        except ValueError:
            return []
    return ["키가 없는데 실행이 나갔다"]


def _check_known_prefix_gateway(logs: Path) -> list[str]:
    """Whether a gateway registered with a prefix litellm knows (`openai`) resolves its key and
    address to the `DEEPSEEK_*` names the backend loads.
    """
    sent = {KEY_ENV: KEY, "DEEPSEEK_BASE_URL": "https://gateway.invalid/v1"}
    agent = DeepseekHarnessAgent(
        logs_dir=logs, model_name="openai/m", agent_source="/does/not/matter", extra_env=sent
    )
    carried = dict(agent.model_connection.env)
    if carried != sent:
        return [f"openai 접두사의 게이트웨이 키와 주소가 풀리지 않는다: {sorted(carried)}"]
    return []


def _check_preflight() -> list[str]:
    """Whether harbor's pre-job check passes with the kwargs studio hands this runtime."""
    config = AgentConfig(
        name="agents.deepseek_harness_agent:DeepseekHarnessAgent",
        model_name=MODEL,
        kwargs={
            "agent_source": "https://github.com/example/dsh-agent.git",
            "agent_ref": "0" * 40,
            "agent_subdir": "packages/agent",
            "entry_file": "main.py",
        },
        env={KEY_ENV: KEY},
    )
    try:
        AgentFactory.run_preflight(config)
    except Exception as exc:  # noqa: BLE001 - record what blocked it as is
        return [f"studio 의 kwargs 를 harbor preflight 가 거절한다: {type(exc).__name__}: {exc}"]
    return []


def _check_git_excluded(origin: Path, logs: Path) -> list[str]:
    """Whether `.git` is removed from the cloned repo and the next trial reuses the same copy."""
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
    # Fork reads the record from the trial directory, the parent of `logs_dir`.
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


def _check_usage(logs: Path) -> list[str]:
    """Whether tokens are summed from the event dump and cost stays empty."""
    events = [
        # Upstream includes usage only "when the adapter reported it".
        {
            "type": "assistant/message",
            "data": {"turn": 1, "step": 1, "usage": {"inputTokens": 100, "outputTokens": 20}},
        },
        {"type": "turn/end", "data": {"reason": {"kind": "completed"}}},
        {
            "type": "assistant/message",
            "data": {
                "turn": 2,
                "step": 1,
                "usage": {"inputTokens": 300, "outputTokens": 40, "cacheReadTokens": 250},
            },
        },
        {"type": "assistant/message", "data": {"turn": 3, "step": 1}},
    ]
    (logs / EVENTS_FILE).write_text(
        "".join(f"{json.dumps(event)}\n" for event in events)
        # A broken line must not lose the run's tokens.
        + "{not json\n"
    )
    agent = _agent(logs, "/does/not/matter")
    context = AgentContext()
    agent.populate_context_post_run(context)

    out: list[str] = []
    # `inputTokens` 400 plus `cacheReadTokens` 250.
    if context.n_input_tokens != 650:
        out.append(f"입력 토큰 합이 캐시 읽기를 포함하지 않는다: {context.n_input_tokens!r}")
    if context.n_output_tokens != 60:
        out.append(f"출력 토큰 합이 어긋난다: {context.n_output_tokens!r}")
    if context.n_cache_tokens != 250:
        out.append(f"캐시 토큰 합이 어긋난다: {context.n_cache_tokens!r}")
    if context.cost_usd is not None:
        out.append(f"dsh 이벤트에 금액이 없는데 비용이 실렸다: {context.cost_usd!r}")
    # dsh leaves no ATIF, and the span builder reads only ATIF.
    try:
        written = json.loads((logs / "trajectory.json").read_text())
    except (OSError, ValueError) as exc:
        out.append(f"이벤트 덤프를 ATIF 로 쓰지 않았다: {type(exc).__name__}: {exc}")
    else:
        agent_steps = [step for step in written.get("steps", []) if step.get("source") == "agent"]
        if len(agent_steps) != 3:
            out.append(f"응답 셋이 ATIF 스텝 셋으로 옮겨지지 않았다: {agent_steps!r}")

    (logs / EVENTS_FILE).unlink()
    untouched = AgentContext()
    agent.populate_context_post_run(untouched)
    if not untouched.is_empty():
        out.append(f"덤프가 없는데 context 를 건드렸다: {untouched!r}")
    return out


def _check_atif_survives_usage_failure(logs: Path) -> list[str]:
    """Whether ATIF remains even when token summing raises `UnicodeDecodeError` on the dump."""
    trajectory = logs / "trajectory.json"
    trajectory.unlink(missing_ok=True)
    event = {
        "type": "assistant/message",
        "data": {"turn": 1, "step": 1, "usage": {"inputTokens": 10, "outputTokens": 5}},
    }
    (logs / EVENTS_FILE).write_bytes(json.dumps(event).encode() + b"\n\xff\xfe binary output\n")
    with contextlib.suppress(UnicodeDecodeError):
        _agent(logs, "/does/not/matter").populate_context_post_run(AgentContext())
    try:
        written = json.loads(trajectory.read_text())
    except (OSError, ValueError) as exc:
        return [f"합산이 디코드에 실패하자 ATIF 를 쓰지 않았다: {type(exc).__name__}: {exc}"]
    if not any(step.get("source") == "agent" for step in written.get("steps", [])):
        return [f"정상 이벤트가 ATIF 스텝으로 옮겨지지 않았다: {written.get('steps')!r}"]
    return []


def _schema(name: str) -> dict:
    """One dsh `ToolSchema` (`packages/llm/llm/src/types.ts`)."""
    return {"name": name, "description": f"{name} tool", "parameters": {"type": "object"}}


def _header(reason: str, tools: list | None, model: str = "deepseek-v4-flash") -> dict:
    header: dict = {"config": {"provider": "deepseek", "model": model}}
    if tools is not None:
        header["tools"] = tools
    return {"type": "request/header", "data": {"header": header, "reason": reason}}


def _reply(step: int) -> list[dict]:
    message = {"role": "assistant", "source": {"kind": "model"}, "content": []}
    return [
        {"type": "step/start", "time": step * 1000, "data": {"turn": 1, "step": step}},
        {
            "type": "assistant/message",
            "time": step * 1000 + 500,
            "data": {"turn": 1, "step": step, "message": message},
        },
    ]


# Step 4 fails once and is retried, the header before step 5 changes only the model, the one
# before step 6 sends no tools, and the last turn ends with an unretried `turn/end` error.
HEADER_EVENTS = [
    _header("initial", [_schema("bash"), _schema("read")]),
    *_reply(2),
    *_reply(3),
    _header("change", [_schema("bash")]),
    {"type": "step/start", "time": 4000, "data": {"turn": 1, "step": 4}},
    {"type": "llm/retry", "time": 4500, "data": {"turn": 1, "step": 4, "failure": {"kind": "x"}}},
    {"type": "llm/retry-started", "time": 4600, "data": {"turn": 1, "step": 4}},
    {
        "type": "assistant/message",
        "time": 4900,
        "data": {"turn": 1, "step": 4, "message": {"role": "assistant", "content": []}},
    },
    _header("change", [_schema("bash")], model="deepseek-v4-pro"),
    *_reply(5),
    _header("change", None),
    *_reply(6),
    _header("change", [_schema("bash")]),
    {"type": "step/start", "time": 7000, "data": {"turn": 2, "step": 1}},
    {
        "type": "turn/end",
        "time": 7500,
        "data": {"turn": 2, "reason": {"kind": "error", "error": {"kind": "x"}}},
    },
]

# Malformed headers: calls after them carry neither names nor definitions, and a non-dict `data`
# must still clear the previous header.
BROKEN_HEADER_EVENTS = [
    _header("initial", [_schema("bash")]),
    *_reply(1),
    {"type": "request/header", "data": {"header": {"tools": "bash"}, "reason": "change"}},
    *_reply(2),
    _header("change", [{"description": "이름 없음", "parameters": {"type": "object"}}]),
    *_reply(3),
    {"type": "request/header", "data": {"header": {"tools": None}, "reason": "change"}},
    *_reply(4),
    _header("change", [_schema("bash")]),
    *_reply(5),
    {"type": "request/header", "data": None},
    *_reply(6),
]


def _session(name: str, replies: list[tuple[int, list[tuple[str, str, dict, str]]]]) -> list[dict]:
    """Events of one dsh session. Each response is (input tokens, tools called), and a tool is
    (call id, name, arguments, result).
    """
    prompt = {
        "role": "user",
        "source": {"kind": "user"},
        "content": [{"type": "text", "text": name}],
    }
    events: list[dict] = [{"type": "user/message", "time": 1, "data": prompt}]
    for step, (tokens, calls) in enumerate(replies, 1):
        at = step * 1000
        usage = {"inputTokens": tokens, "outputTokens": 1, "cacheReadTokens": tokens // 2}
        message = {"role": "assistant", "content": [{"type": "text", "text": f"{name} {step}"}]}
        events.append({"type": "step/start", "time": at, "data": {"turn": 1, "step": step}})
        events.append(
            {
                "type": "assistant/message",
                "time": at + 100,
                "data": {"turn": 1, "step": step, "message": message, "usage": usage},
            }
        )
        for call_id, tool, arguments, result in calls:
            block = {
                "type": "tool-result",
                "toolCallId": call_id,
                "content": [{"type": "text", "text": result}],
                "isError": False,
            }
            data = {"turn": 1, "step": step, "callId": call_id, "name": tool}
            events.append(
                {
                    "type": "tool/call",
                    "time": at + 200,
                    "data": {**data, "arguments": json.dumps(arguments)},
                }
            )
            events.append(
                {
                    "type": "tool/result",
                    "time": at + 300,
                    "data": {"turn": 1, "step": step, "message": {"content": [block]}},
                }
            )
    return events


def _catalog(child: object, label: str, at: int) -> dict:
    """`subagent/catalog` event; tools of `_session` response k span k*1000+200 to k*1000+300."""
    data = {
        "version": 0,
        "childId": child,
        "childCreatedAt": at,
        "mode": "one-shot",
        "label": label,
    }
    return {"type": "subagent/catalog", "time": at, "data": data}


def _spawn(call_id: str, description: str, result: str) -> tuple[str, str, dict, str]:
    return (call_id, "subagent", {"description": description, "prompt": description}, result)


# `call-bg` names its sub-session in the result text and `call-fg` waits for it. `call-same-1` and
# `call-same-2` cannot be told apart, and `call-retry` differs from `call-fg` only by span.
ROOT = "session-root"
ROOT_EVENTS = [
    *_session(
        "root",
        [
            (
                100,
                [
                    _spawn("call-bg", "same", "started subagent child-a"),
                    _spawn("call-fg", "probe b", "digest b"),
                    _spawn("call-same-1", "same", "one"),
                    _spawn("call-same-2", "same", "two"),
                ],
            ),
            (200, [_spawn("call-retry", "probe b", "digest b again")]),
        ],
    ),
    _catalog("child-a", "same", 1250),
    _catalog("child-b", "probe b", 1250),
    _catalog("child-d", "same", 1250),
    _catalog("child-e", "same", 1250),
    _catalog("child-f", "probe b", 2250),
]
CHILD_EVENTS = {
    "child-a": [
        *_session(
            "child-a", [(10, [_spawn("call-c", "probe c", "started subagent child-c")]), (20, [])]
        ),
        _catalog("child-c", "probe c", 1250),
    ],
    "child-b": _session("child-b", [(30, [("call-bash", "bash", {"command": "true"}, "ok")])]),
    "child-c": _session("child-c", [(40, [])]),
    "child-d": _session("child-d", [(50, [])]),
    "child-e": _session("child-e", [(60, [])]),
    "child-f": _session("child-f", [(70, [])]),
}
# The notification dump also holds the root's events, which must not be added twice.
NOTICES = [
    *({"method": "session.event", "payload": {"sessionId": ROOT, "event": e}} for e in ROOT_EVENTS),
    *(
        {
            "method": "subagent.started",
            "payload": {"parentSessionId": parent, "childSessionId": child},
        }
        for parent, child in (
            (ROOT, "child-a"),
            (ROOT, "child-b"),
            ("child-a", "child-c"),
            (ROOT, "child-d"),
            (ROOT, "child-e"),
            (ROOT, "child-f"),
        )
    ),
    *(
        {"method": "session.event", "payload": {"sessionId": child, "event": e}}
        for child, events in CHILD_EVENTS.items()
        for e in events
    ),
    {"method": "session.status", "payload": {"sessionId": ROOT, "status": "idle"}},
    # A non-string id must be skipped rather than lose the root trace.
    {"method": "session.event", "payload": {"sessionId": ["x"], "event": {"type": "x"}}},
    {
        "method": "session.event",
        "payload": {"sessionId": ROOT, "event": _catalog({}, "same", 1250)},
    },
]


def _refs(trajectory: dict) -> dict:
    """References on each result, as the `trajectory_id`s pointed to from each call id."""
    return {
        result["source_call_id"]: [
            ref["trajectory_id"] for ref in result["subagent_trajectory_ref"]
        ]
        for step in trajectory["steps"]
        for result in (step.get("observation") or {}).get("results", [])
        if "subagent_trajectory_ref" in result
    }


def _check_subagents(logs: Path) -> list[str]:
    """Whether sub-sessions go under the parent, are referenced by their call and add to tokens."""
    out: list[str] = []
    (logs / EVENTS_FILE).write_text("".join(json.dumps(e) + "\n" for e in ROOT_EVENTS))
    (logs / NOTIFICATIONS_FILE).unlink(missing_ok=True)
    agent = _agent(logs, "/does/not/matter")
    alone = AgentContext()
    agent.populate_context_post_run(alone)
    written = json.loads((logs / "trajectory.json").read_text())
    if written != atif_dump.from_deepseek_harness(ROOT_EVENTS, "deepseek-harness"):
        out.append("알림 덤프가 없는데 ATIF 가 루트 변환과 다르다")

    (logs / NOTIFICATIONS_FILE).write_text("".join(json.dumps(n) + "\n" for n in NOTICES))
    context = AgentContext()
    agent.populate_context_post_run(context)
    trajectory = json.loads((logs / "trajectory.json").read_text())
    try:
        Trajectory.model_validate(trajectory)
    except ValueError as exc:
        out.append(f"하위를 실은 ATIF 가 harbor 검증을 지나지 못한다: {exc}")
    subs = {sub["trajectory_id"]: sub for sub in trajectory.get("subagent_trajectories", [])}
    if list(subs) != ["child-a", "child-b", "child-d", "child-e", "child-f"]:
        out.append(f"루트 아래 하위가 알린 순서대로 실리지 않았다: {list(subs)!r}")
    nested = [
        sub["trajectory_id"] for sub in subs.get("child-a", {}).get("subagent_trajectories", [])
    ]
    if nested != ["child-c"]:
        out.append(f"하위가 띄운 세션이 그 하위 아래에 실리지 않았다: {nested!r}")
    want = {"call-bg": ["child-a"], "call-fg": ["child-b"], "call-retry": ["child-f"]}
    if _refs(trajectory) != want:
        out.append(f"루트의 참조가 {_refs(trajectory)!r} 다 ({want!r})")
    if "child-a" in subs and _refs(subs["child-a"]) != {"call-c": ["child-c"]}:
        out.append(f"하위의 참조가 {_refs(subs['child-a'])!r} 다")
    steps = [s for s in subs.get("child-b", {}).get("steps", []) if s["source"] == "agent"]
    # Input includes cache reads: 30 plus 15.
    if [s.get("metrics", {}).get("prompt_tokens") for s in steps] != [45]:
        out.append(f"하위 스텝이 루트와 같은 변환을 거치지 않았다: {steps!r}")

    # Root 300 (cache 150) and subs 10+20+30+40+50+60+70=280 (cache 5+10+15+20+25+30+35=140).
    tokens = (context.n_input_tokens, context.n_output_tokens, context.n_cache_tokens)
    if tokens != (300 + 150 + 280 + 140, 9, 290):
        out.append(f"토큰 칸이 루트와 하위의 합이 아니다: {tokens!r}")

    rows = spans.from_atif(trajectory, "0" * 32, floor=0.0)
    by_id = {row["span_id"]: row for row in rows}
    under = sorted(
        by_id[row["parent_span_id"]]["name"]
        for row in rows
        if row["type"] == "turn" and row.get("parent_span_id") in by_id
    )
    # Unlinked `child-d` and `child-e` go under the root turn.
    if under != ["deepseek-harness"] * 2 + ["subagent"] * 4:
        out.append(f"하위 turn 이 띄운 subagent tool span 아래에 있지 않다: {under!r}")
    llm = sum(1 for row in rows if row["type"] == "llm")
    if llm != 2 + 7:
        out.append(f"llm span 이 루트 둘과 하위 일곱이 아니다: {llm!r}")
    (logs / NOTIFICATIONS_FILE).unlink()
    return out


def _check_request_headers(logs: Path) -> list[str]:
    """Whether each step carries the tools of the last header before it, and where changed
    definitions go."""
    (logs / EVENTS_FILE).write_text("".join(json.dumps(e) + "\n" for e in HEADER_EVENTS))
    _agent(logs, "/does/not/matter").populate_context_post_run(AgentContext())
    written = json.loads((logs / "trajectory.json").read_text())
    failures = []
    try:
        Trajectory.model_validate(written)
    except Exception as exc:
        failures.append(f"tool 기록을 실은 ATIF 를 규격 모델이 거절했다: {exc}")

    expected: list[list[str] | None] = []
    last = None
    for event in HEADER_EVENTS:
        if event["type"] == "request/header":
            last = [tool["name"] for tool in event["data"]["header"].get("tools", [])]
        elif event["type"] in ("assistant/message", "llm/retry", "turn/end"):
            expected.append(last)
    steps = [step for step in written["steps"] if step.get("source") == "agent"]
    ours = [(step.get("extra") or {}).get(spans.EXTRA_NAMESPACE, {}) for step in steps]
    names = [studio.get(spans.EXTRA_REQUEST_TOOLS) for studio in ours]
    if names != expected:
        failures.append(f"스텝의 tool 이름이 그 앞 마지막 헤더와 다르다: {names} != {expected}")
    formats = [studio.get(spans.EXTRA_REQUEST_TOOL_FORMAT) for studio in ours]
    if formats != [spans.REQUEST_TOOL_FORMAT_NATIVE] * len(steps):
        failures.append(f"헤더 뒤 호출의 형식이 native 가 아니다: {formats}")

    def chat(name: str) -> dict:
        schema = _schema(name)
        return {"type": "function", "function": schema}

    if written["agent"].get("tool_definitions") != [chat("bash"), chat("read")]:
        failures.append(f"세션 정의가 첫 헤더의 tools 가 아니다: {written['agent']!r}")
    changed = [studio.get(spans.EXTRA_TOOL_DEFINITIONS) for studio in ours]
    if changed != [None, None, [chat("bash")], None, None, [], [chat("bash")]]:
        failures.append(f"바뀐 정의가 정의가 바뀐 change 헤더 뒤 첫 스텝에만 있지 않다: {changed}")
    return failures


# A malformed first header, or a call before the first header, leaves the starting definitions
# unknown; later headers must not be promoted to them.
UNKNOWN_START_EVENTS = {
    "깨진 첫 헤더": [
        {"type": "request/header", "data": {"header": {"tools": None}, "reason": "initial"}},
        *_reply(1),
        _header("change", [_schema("bash")]),
        *_reply(2),
    ],
    "헤더 앞 호출": [
        *_reply(1),
        _header("initial", [_schema("bash")]),
        *_reply(2),
    ],
}


def _check_unknown_start() -> list[str]:
    """Whether unknown starting definitions carry neither session nor per-step definitions."""
    failures = []
    for label, events in UNKNOWN_START_EVENTS.items():
        written = atif_dump.from_deepseek_harness(events, "deepseek-harness") or {}
        if "tool_definitions" in written.get("agent", {}):
            failures.append(
                f"{label}: 시작 정의를 모르는데 세션 정의가 실렸다: {written['agent']!r}"
            )
        ours = [
            (step.get("extra") or {}).get(spans.EXTRA_NAMESPACE, {})
            for step in written.get("steps", [])
            if step.get("source") == "agent"
        ]
        if any(spans.EXTRA_TOOL_DEFINITIONS in studio for studio in ours):
            failures.append(f"{label}: 시작 정의를 모르는데 스텝별 정의가 실렸다: {ours}")
        names = [studio.get(spans.EXTRA_REQUEST_TOOLS) for studio in ours]
        if names != [None, ["bash"]]:
            failures.append(f"{label}: 이름이 헤더마다 읽은 값이 아니다: {names}")
    return failures


# A malformed header between two valid ones keeps definitions off for the rest of the dump.
RECOVERED_HEADER_EVENTS = [
    _header("initial", [_schema("bash")]),
    *_reply(1),
    {"type": "request/header", "data": {"header": {"tools": "bash"}, "reason": "change"}},
    *_reply(2),
    _header("change", [_schema("bash"), _schema("read")]),
    *_reply(3),
]


def _check_recovered_header() -> list[str]:
    """Whether a malformed middle header keeps definitions off even when a valid one follows."""
    written = atif_dump.from_deepseek_harness(RECOVERED_HEADER_EVENTS, "deepseek-harness") or {}
    ours = [
        (step.get("extra") or {}).get(spans.EXTRA_NAMESPACE, {})
        for step in written.get("steps", [])
        if step.get("source") == "agent"
    ]
    failures = []
    if "tool_definitions" in written.get("agent", {}) or any(
        spans.EXTRA_TOOL_DEFINITIONS in studio for studio in ours
    ):
        failures.append(
            f"깨진 헤더 뒤 정상 헤더로 끝난 덤프에 정의가 실렸다: {written.get('agent')!r}"
        )
    names = [studio.get(spans.EXTRA_REQUEST_TOOLS) for studio in ours]
    if names != [["bash"], None, ["bash", "read"]]:
        failures.append(f"깨진 헤더 뒤 정상 헤더로 끝난 덤프의 이름이 다르다: {names}")
    return failures


def _check_broken_headers() -> list[str]:
    """Whether calls after a malformed header carry no names or definitions."""
    written = atif_dump.from_deepseek_harness(BROKEN_HEADER_EVENTS, "deepseek-harness") or {}
    ours = [
        (step.get("extra") or {}).get(spans.EXTRA_NAMESPACE, {})
        for step in written.get("steps", [])
        if step.get("source") == "agent"
    ]
    keys = (
        spans.EXTRA_REQUEST_TOOLS,
        spans.EXTRA_REQUEST_TOOL_FORMAT,
        spans.EXTRA_TOOL_DEFINITIONS,
    )
    got = [{key: studio[key] for key in keys if key in studio} for studio in ours]
    expected = [
        {spans.EXTRA_REQUEST_TOOLS: ["bash"], spans.EXTRA_REQUEST_TOOL_FORMAT: "native"},
        {},
        {},
        {},
        {spans.EXTRA_REQUEST_TOOLS: ["bash"], spans.EXTRA_REQUEST_TOOL_FORMAT: "native"},
        {},
    ]
    failures = []
    if got != expected:
        failures.append(f"깨진 헤더 뒤 호출의 tool 기록이 비지 않았다: {got}")
    # A malformed middle header turns definitions off for the whole dump.
    if "tool_definitions" in written.get("agent", {}) or any(
        spans.EXTRA_TOOL_DEFINITIONS in studio for studio in ours
    ):
        failures.append(f"중간에 깨진 헤더가 있는데 정의가 실렸다: {written.get('agent')!r}")
    return failures


def main() -> int:
    failures: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        logs = root / "logs"
        logs.mkdir()

        source = root / "dsh-agent"
        source.mkdir()
        (source / "pyproject.toml").write_text("[project]\nname='x'\nversion='0'\n")
        (source / "main.py").write_text("def main() -> None:\n    pass\n")

        ran = _ran(_agent(logs, str(source)))
        failures.extend(_check_install(ran))
        failures.extend(_check_ownership(ran, "uv sync --project"))
        failures.extend(_check_entry_resolution(root, logs))
        failures.extend(_check_missing_key(logs, source))
        failures.extend(_check_known_prefix_gateway(logs))
        failures.extend(_check_preflight())
        failures.extend(_check_git_excluded(root / "origin", logs))
        failures.extend(_check_usage(logs))
        failures.extend(_check_atif_survives_usage_failure(logs))
        failures.extend(_check_subagents(logs))
        failures.extend(_check_request_headers(logs))
        failures.extend(_check_broken_headers())
        failures.extend(_check_unknown_start())
        failures.extend(_check_recovered_header())

    for line in failures:
        print(f"FAIL: {line}")
    if failures:
        return 1
    print(
        "OK: 레포 업로드 후 소유자 이전·sync, 진입점 결정, 지시문·키·이벤트 경로 전달, "
        "알려진 접두사의 게이트웨이, studio kwargs 의 preflight, "
        "키 부재 정지, 토큰 합산, 합산 실패에도 ATIF, 하위 세션의 자리와 참조와 토큰, "
        "헤더의 tool 이름과 바뀐 정의의 자리, 깨진 헤더 뒤 빈 기록"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
