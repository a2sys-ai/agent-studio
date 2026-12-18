#!/usr/bin/env python3
"""Offline regression tests for PrimeAgent install and result reading.

The request tools sample (`request_tools_samples/prime-agent/`) is a prime-agent 0.9.8 trial run
locally in docker, with the hook payloads recorded alongside. Extension checks SKIP without node.

SKIP (exit 0) when harbor is not installed.
Run: python3 agents/test_prime_agent.py
"""

import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    import harbor  # noqa: F401
except ImportError as exc:  # pragma: no cover - harbor not installed in the dev environment
    print(f"SKIP: harbor 가 없습니다 ({exc})")
    sys.exit(0)

from harbor.agents.factory import AgentFactory
from harbor.agents.installed.acp import AcpAgent
from harbor.environments.base import BaseEnvironment, ExecResult
from harbor.models.agent.context import AgentContext
from harbor.models.task.config import EnvironmentConfig
from harbor.models.trial.config import AgentConfig
from harbor.models.trial.paths import TrialPaths

from agents.acp_runner_compat import AcpRunnerCompat
from agents.pi_package_agent import (
    REQUEST_MESSAGES,
    REQUEST_TOOLS_DIR,
    REQUEST_TOOLS_FILE,
    REQUEST_TOOLS_PACKAGE,
)
from agents.prime_agent import (
    BASE_URL_ENV,
    KERNEL_PYTHON,
    KEY_ENV,
    MODELS_JSON,
    PRICING_ENV,
    RELEASE_BASE_URL,
    REQUEST_TOOLS_EXTENSION,
    RUNTIME_NAME,
    SESSION_DIR,
    PrimeAgent,
)
from studio.providers.llm.openai_compatible import ModelLimits
from studio.services import model_limits
from studio.services.runs import RUNTIMES, _model_name

VERSION = "0.9.8"
OFFICIAL_MODEL = "openrouter/z-ai/glm-5.2"
GATEWAY_MODEL = "litellm/z-ai/glm-5.2"
GATEWAY_URL = "https://gateway.invalid/v1"


class _StubEnv:
    """Mimics only what AcpAgent calls and records commands in order."""

    default_user = "root"

    def __init__(self, failing: str = "") -> None:
        self.commands: list[str] = []
        # Per-exec env, since commands alone miss settings passed via `env=`.
        self.envs: list[dict[str, str]] = []
        self.uploaded: dict[str, str] = {}
        self.uploaded_dirs: dict[str, Path] = {}
        # Commands containing this string answer exit 1.
        self._failing = failing

    async def exec(self, command=None, env=None, **_kw):
        command = command or ""
        self.commands.append(command)
        self.envs.append(dict(env or {}))
        if self._failing and self._failing in command:
            return ExecResult(stdout="", stderr="boom", return_code=1)
        if "uname" in command:
            return ExecResult(stdout="Linux\nx86_64\n", return_code=0)
        return ExecResult(stdout="", return_code=0)

    async def upload_file(self, source_path, target_path):
        self.uploaded[str(target_path)] = Path(source_path).read_text(
            encoding="utf-8", errors="replace"
        )

    async def upload_dir(self, source_dir, target_dir):
        self.uploaded_dirs[str(target_dir)] = Path(source_dir)

    def index_of(self, needle: str) -> int:
        return next((i for i, c in enumerate(self.commands) if needle in c), -1)


def _agent(logs: Path, model: str, **kwargs) -> PrimeAgent:
    return PrimeAgent(logs_dir=logs, model_name=model, version=VERSION, **kwargs)


def _check_release_and_launcher(root: Path) -> list[str]:
    out: list[str] = []
    logs = root / "launcher"
    logs.mkdir()
    env = _StubEnv()
    asyncio.run(_agent(logs, OFFICIAL_MODEL).install(env))

    archive = f"{RELEASE_BASE_URL}/releases/v{VERSION}/prime-agent-{VERSION}-linux-x64.tar.gz"
    if env.index_of(archive) == -1:
        out.append(f"고른 판본의 tarball 을 받지 않았다: {archive}")
    launcher = env.uploaded.get(AcpAgent._LAUNCHER_REMOTE_PATH, "")
    for piece in (
        "--mode acp",
        f"--session-dir {SESSION_DIR.as_posix()}",
        "--provider openrouter --model z-ai/glm-5.2",
        "export PRIME_AGENT_TELEMETRY=0",
        f'export PRIME_AGENT_KERNEL_PYTHON="$HOME/{KERNEL_PYTHON}"',
    ):
        if piece not in launcher:
            out.append(f"launcher 에 `{piece}` 가 없다:\n{launcher}")
    if env.index_of(MODELS_JSON) != -1:
        out.append("공식 endpoint 실행인데 models.json 을 썼다")

    try:
        PrimeAgent(logs_dir=logs, model_name=OFFICIAL_MODEL)
    except ValueError:
        pass
    else:
        out.append("판본 없이 만들어졌다")
    return out


def _check_kernel_bootstrap(root: Path) -> list[str]:
    out: list[str] = []
    logs = root / "bootstrap"
    logs.mkdir()
    env = _StubEnv()
    asyncio.run(_agent(logs, OFFICIAL_MODEL).install(env))
    ours = env.index_of("--prime-agent-bootstrap")
    binary = env.index_of("tar -xzf")
    if ours == -1:
        out.append("커널을 미리 만들지 않았다")
    elif binary == -1 or ours < binary:
        out.append(f"실행 파일을 풀기 전에 커널을 만들었다: bootstrap={ours} tar={binary}")

    # uv stays off PATH; upstream's method would expose uv and python3.11 to the task shell.
    uv = env.index_of("UV_NO_MODIFY_PATH=1")
    if uv == -1:
        out.append("셸 설정을 고치지 않는 uv 설치가 없다")
    elif ours != -1 and uv > ours:
        out.append(f"uv 를 받기 전에 커널을 만들었다: uv={uv} bootstrap={ours}")
    if ours != -1:
        command = env.commands[ours]
        given = env.envs[ours]
        if "PRIME_AGENT_INSTALL_UV" in command or "UV_PYTHON_BIN_DIR=" not in command:
            out.append(f"커널 준비가 uv 와 python 을 PATH 안에 둔다:\n{command}")
        if "PRIME_AGENT_INSTALL_UV" in given:
            out.append(f"커널 준비의 env 가 상류 방법으로 uv 를 깐다: {given}")
        if f'test -x "$HOME/{KERNEL_PYTHON}"' not in command:
            out.append("커널 python 이 launcher 가 가리킬 자리에 생겼는지 보지 않는다")

    failing = _StubEnv(failing="--prime-agent-bootstrap")
    try:
        asyncio.run(_agent(root / "bootstrap", OFFICIAL_MODEL).install(failing))
    except Exception:
        pass
    else:
        out.append("커널 준비가 실패했는데 install 이 끝나지 않았다")
    return out


class _ScopedEnv(BaseEnvironment):
    """The smallest environment that goes through harbor's env merge as is, calling `_merge_env`
    in `exec` as the GKE environment does."""

    @staticmethod
    def type() -> str:
        return "offline"

    def _validate_definition(self) -> None:
        pass

    async def start(self, force_build):
        pass

    async def stop(self, delete):
        pass

    async def upload_file(self, source_path, target_path):
        pass

    async def upload_dir(self, source_dir, target_dir):
        pass

    async def download_file(self, source_path, target_path):
        pass

    async def download_dir(self, source_dir, target_dir):
        pass

    async def exec(self, command, cwd=None, env=None, timeout_sec=None, user=None):
        self.seen.append((command, self._merge_env(env) or {}))
        return ExecResult(stdout="", return_code=0)


def _check_official_key(root: Path) -> list[str]:
    """The key of an official endpoint run lands on the exec that starts the runner, wrapped in
    `scoped_exec_env` as Trial does (harbor 0.25.0)."""
    logs = root / "official"
    logs.mkdir()
    env = _ScopedEnv(
        environment_dir=logs,
        environment_name="offline",
        session_id="offline",
        trial_paths=TrialPaths(trial_dir=logs / "trial"),
        task_env_config=EnvironmentConfig(),
    )
    env.seen = []
    key = {"OPENROUTER_API_KEY": "sk-not-a-real-key"}
    agent = _agent(logs, OFFICIAL_MODEL, extra_env=key)
    with env.scoped_exec_env(agent.extra_env):
        asyncio.run(agent.run("x", env, None))
    runner = [given for command, given in env.seen if AcpAgent._RUNNER_REMOTE_PATH in command]
    if len(runner) != 1:
        return [f"러너를 띄우는 exec 가 한 번이 아니다: {len(runner)}"]
    out = []
    if runner[0].get("OPENROUTER_API_KEY") != key["OPENROUTER_API_KEY"]:
        out.append(f"공식 endpoint 실행의 키가 러너에 실리지 않는다: {sorted(runner[0])}")
    if "HARBOR_ACP_REQUESTED_MODEL" in runner[0]:
        out.append("러너에 모델 협상 env 가 실렸다")
    return out


def _check_gateway_models_json(root: Path) -> list[str]:
    out: list[str] = []
    logs = root / "gateway"
    logs.mkdir()
    extra = {KEY_ENV: "sk-proxy-0000", BASE_URL_ENV: GATEWAY_URL}
    pricing = {"input": 1e-6, "output": 2e-6, "cache_read": 5e-7, "cache_write": 1e-6}
    os.environ[PRICING_ENV] = json.dumps(pricing)
    try:
        env = _StubEnv()
        asyncio.run(_agent(logs, GATEWAY_MODEL, extra_env=extra).install(env))
    finally:
        del os.environ[PRICING_ENV]

    written = next((c for c in env.commands if MODELS_JSON in c), "")
    if not written:
        return ["게이트웨이 실행인데 models.json 을 쓰지 않았다"]
    body = json.loads(written.split("printf '%s' ", 1)[1].split(f" > {MODELS_JSON}")[0][1:-1])
    entry = body["providers"].get("litellm", {})
    if entry.get("baseUrl") != GATEWAY_URL:
        out.append(f"주소가 그대로 적히지 않았다: {entry}")
    if entry.get("apiKey") != KEY_ENV:
        out.append(f"키를 env 이름으로 적지 않았다: {entry.get('apiKey')!r}")
    model = (entry.get("models") or [{}])[0]
    if model.get("id") != "z-ai/glm-5.2":
        out.append(f"모델 id 가 그대로가 아니다: {model}")
    want = {"input": 1.0, "output": 2.0, "cacheRead": 0.5, "cacheWrite": 1.0}
    got = {k: round(v, 9) for k, v in (model.get("cost") or {}).items()}
    if got != want:
        out.append(f"단가를 100만 토큰당으로 옮기지 않았다: {got}")
    if env.index_of("--prime-agent-bootstrap") > env.index_of(MODELS_JSON):
        out.append("models.json 을 커널 준비보다 먼저 썼다")
    return out


def _check_gateway_limits(root: Path) -> list[str]:
    """Limits studio passes are written as `contextWindow` and `maxTokens`. Without them prime-agent
    runs with 128,000 and 16,384 (0.9.8 `docs/models.md`)."""
    logs = root / "gateway-limits"
    logs.mkdir()
    extra = {KEY_ENV: "sk-proxy-0000", BASE_URL_ENV: GATEWAY_URL}
    # As studio's binding produces them; a mismatched name silently drops the value.
    bound = model_limits.MODELS_JSON.apply(
        ModelLimits(context_window=90112, max_output_tokens=8192)
    )
    agent = _agent(logs, GATEWAY_MODEL, extra_env=extra, **bound.kwargs)
    env = _StubEnv()
    asyncio.run(agent.install(env))

    written = next((c for c in env.commands if MODELS_JSON in c), "")
    body = json.loads(written.split("printf '%s' ", 1)[1].split(f" > {MODELS_JSON}")[0][1:-1])
    model = body["providers"]["litellm"]["models"][0]
    if (model.get("contextWindow"), model.get("maxTokens")) != (90112, 8192):
        return [f"한도가 models.json 에 적히지 않았다: {model}"]
    return []


def _check_gateway_model_info(root: Path) -> list[str]:
    """A gateway model registered under a slug litellm does not know still leaves `model_info`,
    which fills the Provider and Model fields on Studio's problem screen."""
    logs = root / "slug-model-info"
    logs.mkdir()
    model = _model_name(
        RUNTIMES["prime-agent"],
        "a-user-slug/z-ai/glm-5.2",
        "a-user-slug",
        "https://gateway.invalid",
    )
    info = _agent(logs, model).to_agent_info()
    got = None if info.model_info is None else (info.model_info.name, info.model_info.provider)
    if got != ("z-ai/glm-5.2", "a-user-slug"):
        return [f"{model!r} 의 model_info 가 (모델 id, 슬러그)가 아니다: {got!r}"]
    return []


def _check_preflight() -> list[str]:
    """harbor's pre-job check passes with the kwargs studio passes this runtime; harbor 0.25.0
    rejects the whole job over any unknown name."""
    bound = model_limits.MODELS_JSON.apply(
        ModelLimits(context_window=90112, max_output_tokens=8192)
    )
    config = AgentConfig(
        name="agents.prime_agent:PrimeAgent",
        model_name=GATEWAY_MODEL,
        kwargs={"version": VERSION, **bound.kwargs},
        env={KEY_ENV: "sk-proxy-0000", BASE_URL_ENV: GATEWAY_URL},
    )
    try:
        AgentFactory.run_preflight(config)
    except Exception as exc:  # noqa: BLE001 - report exactly what blocked it
        return [f"studio 의 kwargs 를 harbor preflight 가 거절한다: {type(exc).__name__}: {exc}"]
    return []


def _session(path: Path, usages: list[dict]) -> None:
    rows = [{"type": "session", "version": 3, "id": path.stem, "cwd": "/app"}]
    rows += [
        {"type": "message", "message": {"role": "user", "content": "x"}},
        *(
            {"type": "message", "message": {"role": "assistant", "usage": usage}}
            for usage in usages
        ),
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))


def _usage(input_: int, output: int, cache: int, cost: float) -> dict:
    return {"input": input_, "output": output, "cacheRead": cache, "cost": {"total": cost}}


def _check_session_usage(root: Path) -> list[str]:
    out: list[str] = []
    logs = root / "usage"
    base = logs / SESSION_DIR.parent.name
    _session(
        base / "sessions" / "p.jsonl", [_usage(4700, 20, 300, 0.004), _usage(700, 20, 300, 0.001)]
    )
    _session(base / "session-artifacts" / "p" / "sub-1" / "c.jsonl", [_usage(700, 20, 300, 0.001)])
    # A compaction call's usage is only on the summary entry.
    compaction = {"type": "compaction", "summary": "s", "usage": _usage(500, 30, 100, 0.002)}
    with (base / "sessions" / "p.jsonl").open("a") as session:
        session.write(json.dumps(compaction) + "\n")
    # Sub-agent session compactions count too; without usage the token total stays the same.
    with (base / "session-artifacts" / "p" / "sub-1" / "c.jsonl").open("a") as session:
        session.write(json.dumps({"type": "compaction", "summary": "c"}) + "\n")
    # JSONL that is not a session file, in the same directory and told apart only by its first line.
    (base / "session-artifacts" / "p" / "semantic-edges.jsonl").write_text(
        json.dumps({"type": "edge", "message": {"role": "assistant", "usage": _usage(9, 9, 9, 9)}})
        + "\n"
    )

    context = AgentContext()
    _agent(logs, OFFICIAL_MODEL).populate_context_post_run(context)
    got = (context.n_input_tokens, context.n_output_tokens, context.n_cache_tokens)
    if got != (6600 + 1000, 90, 1000):
        out.append(f"부모와 자식 세션, compaction 의 토큰 합이 아니다: {got}")
    if context.cost_usd is None or abs(context.cost_usd - 0.008) > 1e-9:
        out.append(f"부모와 자식 세션, compaction 의 비용 합이 아니다: {context.cost_usd!r}")
    # Studio reads this field as the trial's compactions (`results.parse_trial_counters`).
    if (context.metadata or {}).get("summarization_count") != 2:
        out.append(f"부모와 자식 세션의 compaction 수가 metadata 에 없다: {context.metadata!r}")
    # Upstream's ATIF has no tokens or timestamps and misses sub-agent calls.
    try:
        written = json.loads((logs / "trajectory.json").read_text())
    except (OSError, ValueError) as exc:
        out.append(f"세션 파일을 ATIF 로 쓰지 않았다: {type(exc).__name__}: {exc}")
    else:
        subagents = written.get("subagent_trajectories") or []
        if written.get("agent", {}).get("name") != RUNTIME_NAME or len(subagents) != 1:
            out.append(f"부모 세션 아래 자식 세션이 실린 ATIF 가 아니다: {written!r}")

    free = root / "free"
    _session(free / SESSION_DIR.parent.name / "sessions" / "p.jsonl", [_usage(10, 1, 0, 0)])
    context = AgentContext()
    _agent(free, OFFICIAL_MODEL).populate_context_post_run(context)
    if context.cost_usd is not None:
        out.append(f"단가를 모르는 실행의 비용 0 이 값으로 남았다: {context.cost_usd!r}")
    # 0 for a run without compaction; empty would mean unknown.
    if (context.metadata or {}).get("summarization_count") != 0:
        out.append(f"compaction 이 없던 세션의 수가 0 으로 적히지 않았다: {context.metadata!r}")
    return out


def _check_model_blanked_during_run(root: Path) -> list[str]:
    seen: list[str | None] = []
    agent = _agent(root, OFFICIAL_MODEL)

    async def _probe(*_a, **_kw):
        seen.append(agent.model_name)

    mro = type(agent).__mro__
    base = next(c for c in mro[mro.index(AcpRunnerCompat) + 1 :] if "run" in vars(c))
    original = base.run
    base.run = _probe  # type: ignore[assignment]
    try:
        asyncio.run(agent.run("x", _StubEnv(), None))
    finally:
        base.run = original  # type: ignore[assignment]
    out = []
    if seen != [None]:
        out.append(f"run() 중 model_name 이 안 비워짐: {seen}")
    if agent.model_name != OFFICIAL_MODEL:
        out.append(f"run() 뒤 model_name 이 복구 안 됨: {agent.model_name!r}")
    return out


def _check_request_tools_install(root: Path) -> list[str]:
    """Uploads and places the recording extension with a command that exits 0 if placing fails."""
    out: list[str] = []
    logs = root / "request-tools"
    logs.mkdir()
    env = _StubEnv()
    asyncio.run(_agent(logs, GATEWAY_MODEL).install(env))
    if env.uploaded_dirs.get(REQUEST_TOOLS_DIR) != REQUEST_TOOLS_PACKAGE:
        out.append(f"기록 확장을 올리지 않았다: {env.uploaded_dirs!r}")
    # For official endpoint runs install returns before `models.json`, so the extension goes first.
    official = _StubEnv()
    official_logs = root / "request-tools-official"
    official_logs.mkdir()
    asyncio.run(_agent(official_logs, OFFICIAL_MODEL).install(official))
    if (
        official.uploaded_dirs.get(REQUEST_TOOLS_DIR) != REQUEST_TOOLS_PACKAGE
        or official.index_of(REQUEST_TOOLS_EXTENSION) == -1
    ):
        out.append("공식 endpoint 실행에서 기록 확장을 두지 않았다")
    placed = env.index_of(REQUEST_TOOLS_EXTENSION)
    if placed == -1 or "|| echo" not in env.commands[placed]:
        out.append(f"기록 확장을 실패를 넘기며 두지 않았다: {env.commands[placed : placed + 1]!r}")
        return out
    # One level deeper than the extension directory, prime-agent cannot find the extension.
    line = next(c for c in env.commands[placed].splitlines() if REQUEST_TOOLS_EXTENSION in c)
    with tempfile.TemporaryDirectory() as tmp:
        source = Path(tmp) / "uploaded"
        shutil.copytree(REQUEST_TOOLS_PACKAGE, source)
        home = Path(tmp) / "home"
        home.mkdir()
        ran = subprocess.run(
            ["bash", "-c", line.replace(REQUEST_TOOLS_DIR, str(source))],
            env={**os.environ, "HOME": str(home)},
            capture_output=True,
            text=True,
            check=False,
        )
        placed_dir = home / REQUEST_TOOLS_EXTENSION.removeprefix("~/")
        found = sorted(path.name for path in placed_dir.iterdir()) if placed_dir.is_dir() else []
    if ran.returncode != 0 or found != sorted(p.name for p in REQUEST_TOOLS_PACKAGE.iterdir()):
        out.append(
            f"두는 명령이 확장 자리 바로 아래에 파일을 두지 않았다: {found!r} {ran.stderr!r}"
        )
    return out


# As prime-agent 0.9.8 calls the handler: one instance, with each session's ctx in turn.
_SESSION_DRIVER = """
const [, , module, script] = process.argv;
const handlers = {};
const { default: register } = await import(module);
register({ on: (name, handler) => { (handlers[name] ??= []).push(handler); } });
for (const [session, name, event] of JSON.parse(script)) {
  const ctx = { sessionManager: { getSessionId: () => session } };
  for (const handler of handlers[name] ?? []) await handler(event, ctx);
}
"""


def _check_request_tools_sessions() -> list[str]:
    """Lines pair with their own session's request even when two sessions alternate."""
    node = shutil.which("node")
    if node is None:
        print("SKIP: node 가 없어 기록 확장을 돌리지 못했다")
        return []
    python = {"type": "function", "function": {"name": "python", "parameters": {}}}
    spawn = {"type": "function", "function": {"name": "spawn", "parameters": {}}}

    def request(session: str, *tools: dict) -> list:
        return [session, "before_provider_request", {"payload": {"tools": list(tools)}}]

    def reply(session: str, timestamp: int) -> list:
        return [session, "message_end", {"message": {"role": "assistant", "timestamp": timestamp}}]

    script = [
        request("parent", python, spawn),
        reply("parent", 1),
        request("parent", python, spawn),
        request("child", python),
        reply("child", 2),
        reply("parent", 3),
    ]
    source = (REQUEST_TOOLS_PACKAGE / "index.js").read_text(encoding="utf-8")
    place = f'const OUTPUT = "/logs/agent/{REQUEST_TOOLS_FILE}";'
    with tempfile.TemporaryDirectory() as tmp:
        output = Path(tmp) / REQUEST_TOOLS_FILE
        module = Path(tmp) / "index.mjs"
        module.write_text(source.replace(place, f"const OUTPUT = {json.dumps(str(output))};"))
        shutil.copy(REQUEST_MESSAGES, Path(tmp) / "messages.mjs")
        driver = Path(tmp) / "driver.mjs"
        driver.write_text(_SESSION_DRIVER)
        ran = subprocess.run(
            [node, str(driver), module.as_uri(), json.dumps(script)],
            capture_output=True,
            text=True,
            check=False,
        )
        if ran.returncode != 0:
            return [f"기록 확장이 node 에서 실패했다: {ran.stderr[-2000:]}"]
        lines = [json.loads(line) for line in output.read_text().splitlines()]
    expected = [
        {
            "session": "parent",
            "timestamp": 1,
            "tools": ["python", "spawn"],
            "definitions": [python, spawn],
        },
        {"session": "child", "timestamp": 2, "tools": ["python"], "definitions": [python]},
        {"session": "parent", "timestamp": 3, "tools": ["python", "spawn"]},
    ]
    if lines != expected:
        return [f"세션별 줄이 다르다: {lines!r}"]
    return []


SAMPLE = Path(__file__).resolve().parent / "request_tools_samples" / "prime-agent"


def _check_request_tools_same_timestamp() -> list[str]:
    """Lines attach to their own session's steps even when two sessions respond in one millisecond,
    which pairing by `timestamp` alone would mix up."""
    from agents import atif_dump

    def session_file(path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        rows = [
            {"type": "session"},
            {"type": "message", "message": {"role": "assistant", "timestamp": 1000, "content": []}},
        ]
        path.write_text("".join(json.dumps(row) + "\n" for row in rows))

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        session_file(root / "sessions" / "parent.jsonl")
        session_file(root / "session-artifacts" / "parent" / "sub-1" / "child.jsonl")
        lines = [
            {"session": "child", "timestamp": 1000, "tools": ["child-tool"]},
            {"session": "parent", "timestamp": 1000, "tools": ["parent-tool"]},
        ]
        trajectory = atif_dump.from_prime_agent(root, RUNTIME_NAME, requests=lines)
    if trajectory is None:
        return ["같은 timestamp 입력에서 ATIF 를 만들지 못했다"]

    def names(current: dict) -> list:
        return [
            ((step.get("extra") or {}).get("studio") or {}).get("request_tools")
            for step in current["steps"]
            if step.get("source") == "agent"
        ]

    children = trajectory.get("subagent_trajectories") or [{}]
    got = (names(trajectory), names(children[0]) if children[0] else None)
    if got != ([["parent-tool"]], [["child-tool"]]):
        return [f"같은 timestamp 의 두 세션 줄이 섞였다: {got!r}"]
    return []


def _check_session_summaries() -> list[str]:
    """A session file's compaction entry becomes a step between that session's responses, and a
    sub-agent's goes into its sub-trajectory."""
    from agents import atif_dump

    def session_file(path: Path, summary: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        rows = [
            {"type": "session"},
            {"type": "model_change", "provider": "litellm", "modelId": "m"},
            {"type": "message", "message": {"role": "assistant", "timestamp": 1000, "content": []}},
            {
                "type": "compaction",
                "timestamp": "1970-01-01T00:00:01.500Z",
                "summary": summary,
                "usage": {"input": 7, "output": 3, "cacheRead": 0, "cacheWrite": 0},
            },
            {"type": "message", "message": {"role": "assistant", "timestamp": 2000, "content": []}},
        ]
        path.write_text("".join(json.dumps(row) + "\n" for row in rows))

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        session_file(root / "sessions" / "parent.jsonl", "부모 요약")
        session_file(root / "session-artifacts" / "parent" / "sub-1" / "child.jsonl", "자식 요약")
        trajectory = atif_dump.from_prime_agent(root, RUNTIME_NAME)
    if trajectory is None:
        return ["compaction 이 있는 세션에서 ATIF 를 만들지 못했다"]

    def messages(current: dict) -> list:
        return [
            (step.get("message"), (step.get("metrics") or {}).get("completion_tokens"))
            for step in current["steps"]
            if step.get("source") == "agent"
        ]

    children = trajectory.get("subagent_trajectories") or [{}]
    got = (messages(trajectory), messages(children[0]) if children[0] else None)
    want = ([("", None), ("부모 요약", 3), ("", None)], [("", None), ("자식 요약", 3), ("", None)])
    if got != want:
        return [f"compaction 이 그 세션의 응답 사이 스텝이 아니다: {got!r}"]
    return []


def _check_request_tools_sample() -> list[str]:
    """Runs the sample through the adapter's post-run processing and checks each session's step
    names against that session's hook payload tools."""
    from agents import atif_dump

    with tempfile.TemporaryDirectory() as tmp:
        logs = Path(tmp)
        shutil.copytree(SAMPLE / SESSION_DIR.parent.name, logs / SESSION_DIR.parent.name)
        shutil.copy(SAMPLE / REQUEST_TOOLS_FILE, logs)
        _agent(logs, GATEWAY_MODEL).populate_context_post_run(AgentContext())
        path = logs / "trajectory.json"
        trajectory = json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
    if trajectory is None:
        return ["표본에서 ATIF 를 만들지 못했다"]
    payloads: dict[str, list] = {}
    for line in atif_dump.read_events(SAMPLE / "hook-payloads.jsonl"):
        payloads.setdefault(line["session"], []).append(line["tools"])
    out: list[str] = []
    seen = []
    pending = [trajectory]
    while pending:
        current = pending.pop()
        pending.extend(current.get("subagent_trajectories") or [])
        session = current["trajectory_id"]
        seen.append(session)
        names = [
            ((step.get("extra") or {}).get("studio") or {}).get("request_tools")
            for step in current["steps"]
            if step.get("source") == "agent"
        ]
        # This sample has no retries, so one request is one response.
        if names != payloads.get(session):
            out.append(f"{session} 의 스텝 이름이 훅 payload 와 다르다: {names!r}")
        if not current["agent"].get("tool_definitions"):
            out.append(f"{session} 의 세션 정의가 없다")
    if sorted(seen) != sorted(payloads) or len(seen) < 2:
        out.append(f"하위 세션까지 옮기지 못했다: {seen!r}")
    return out


def main() -> int:
    failures: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        failures += _check_release_and_launcher(root)
        failures += _check_kernel_bootstrap(root)
        failures += _check_gateway_models_json(root)
        failures += _check_gateway_limits(root)
        failures += _check_gateway_model_info(root)
        failures += _check_preflight()
        failures += _check_session_usage(root)
        failures += _check_model_blanked_during_run(root)
        failures += _check_official_key(root)
        failures += _check_request_tools_install(root)
    failures += _check_request_tools_sessions()
    failures += _check_request_tools_sample()
    failures += _check_request_tools_same_timestamp()
    failures += _check_session_summaries()

    for line in failures:
        print(f"FAIL: {line}")
    if failures:
        return 1
    print(
        "OK: 판본 tarball, ACP launcher, 커널 준비 실패 시 중단, 게이트웨이 models.json 과 단가, "
        "studio kwargs 의 preflight, "
        "부모와 자식 세션 합과 compaction 수, run 중 모델 비움, 공식 endpoint 키가 러너까지, "
        "기록 확장을 확장 자리 바로 아래 두기"
        + (", 세션별 기록 줄" if shutil.which("node") else "")
        + ", 표본의 세션별 이름이 훅 payload 와 같음, 같은 timestamp 의 두 세션"
        + ", 세션마다의 compaction 스텝"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
