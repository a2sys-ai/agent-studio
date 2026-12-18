#!/usr/bin/env python3
"""Offline regression tests for AcpRepoAgent, the `acp` runtime's adapter.

Covers the repo upload, ownership handoff and `uv sync` with its Python fallback, the launcher,
the model env for gateway and official keys, harbor's preflight with the kwargs studio sends, the
commit record, the cost from ACP usage, spans built from the trajectory harbor writes from ACP
session updates, priced the same as the trial, the receive times the runner loader stamps on the
events, and the step and tool times taken from them.

Without harbor installed the imports fail, so it SKIPs (exit 0).
Run: python3 agents/test_acp_repo_agent.py
"""

import asyncio
import json
import os
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    import harbor  # noqa: F401
except ImportError as exc:  # pragma: no cover - harbor not installed in the dev environment
    print(f"SKIP: harbor is not installed ({exc})")
    sys.exit(0)

# Only a missing harbor counts as SKIP; paths moved by an upgrade fail the imports below.
import spans
import start_environment
from harbor.agents.factory import AgentFactory
from harbor.agents.installed import acp
from harbor.agents.installed.acp import AcpAgent
from harbor.environments.base import BaseEnvironment, ExecResult
from harbor.models.agent.context import AgentContext
from harbor.models.task.config import EnvironmentConfig
from harbor.models.trial.config import AgentConfig
from harbor.models.trial.paths import TrialPaths

from agents import atif_dump
from agents.acp_repo_agent import (
    BASE_URL_ENV,
    KEY_ENV,
    MODEL_ENV,
    PYTHON_DIR,
    ROOT_ENV,
    AcpRepoAgent,
    gateway_cost,
)
from agents.acp_runner_compat import EVENT_TIME, RUNNER_LOADER
from agents.agent_repo import DEFAULT_AGENT_DIR
from agents.gateway_model import PRICING_ENV

# Epoch seconds of 2026-01-01T00:00:00Z, the base of the event times in `_check_event_times`.
_STARTED = 1767225600.0

GATEWAY_MODEL = "my-gateway/z-ai/glm-5.2"
GATEWAY_URL = "https://gateway.invalid/v1"
OFFICIAL_MODEL = "openrouter/z-ai/glm-5.2"
KEY = "sk-not-a-real-key"


class _StubEnv:
    """Mimics only what the adapter and upstream `AcpAgent` call, recording commands in order."""

    default_user = "agent"

    def __init__(self) -> None:
        self.commands: list[str] = []
        self.users: list[object] = []
        self.uploaded: dict[str, str] = {}
        self.uploaded_dirs: dict[str, Path] = {}

    async def exec(self, command=None, env=None, user=None, **_kw):
        command = command or ""
        self.commands.append(command)
        self.users.append(user)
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


def _repo(root: Path, name: str, pyproject: str, files: dict[str, str]) -> Path:
    repo = root / name
    repo.mkdir()
    (repo / "pyproject.toml").write_text(pyproject)
    for path, body in files.items():
        (repo / path).write_text(body)
    return repo


def _agent(logs: Path, source: Path | str, model: str = GATEWAY_MODEL, **kwargs) -> AcpRepoAgent:
    kwargs.setdefault("extra_env", {KEY_ENV: KEY, BASE_URL_ENV: GATEWAY_URL})
    return AcpRepoAgent(logs_dir=logs, model_name=model, agent_source=str(source), **kwargs)


def _installed(root: Path, name: str, agent_factory) -> tuple[AcpRepoAgent, _StubEnv, Path]:
    logs = root / name / "agent"
    logs.mkdir(parents=True)
    agent = agent_factory(logs)
    env = _StubEnv()
    asyncio.run(agent.install(env))
    return agent, env, logs


# Stands in for harbor's uv: each call logs the env that picks its Python, including an image's
# env that would steer the lookup. `python find` answers with a 3.12 in harbor's Python dir or
# fails, and `sync` exits as the case asks.
_FAKE_UV = """#!/bin/sh
steering="${CONDA_PREFIX+c}${UV_MANAGED_PYTHON+m}${UV_NO_MANAGED_PYTHON+n}"
case "$*" in
  python\\ find*)
    echo "find|$UV_PYTHON_INSTALL_DIR|$UV_PYTHON_DOWNLOADS|$UV_PYTHON_PREFERENCE|$steering|$*" \\
      >> "$UV_LOG"
    [ "$FIND_EXIT" = 0 ] && echo "$UV_PYTHON_INSTALL_DIR/cpython-3.12/bin/python3.12"
    exit "$FIND_EXIT" ;;
  sync*)
    first_on_path=${PATH%%:*}
    echo "sync|$UV_PROJECT_ENVIRONMENT|$UV_PYTHON_INSTALL_DIR|$UV_PYTHON_PREFERENCE|\\
$UV_PYTHON_DOWNLOADS|$first_on_path|$steering|$*" >> "$UV_LOG"
    exit "$SYNC_EXIT" ;;
esac
exit 99
"""


def _run_sync(root: Path, command: str, find_exit: int, sync_exit: int) -> tuple[int, list]:
    """Run the sync command against a fake uv; its exit code and the uv calls it made."""
    uv = root / "fake-uv"
    uv.write_text(_FAKE_UV)
    uv.chmod(0o755)
    log = root / "uv.log"
    log.unlink(missing_ok=True)
    env = {
        "PATH": os.environ["PATH"],
        "UV_LOG": str(log),
        "FIND_EXIT": str(find_exit),
        "SYNC_EXIT": str(sync_exit),
        # An image's env that would steer uv's Python lookup or stop it.
        "CONDA_PREFIX": "/opt/conda",
        "UV_MANAGED_PYTHON": "1",
        "UV_NO_MANAGED_PYTHON": "1",
    }
    command = command.replace(f"{AcpAgent._RUNNER_VENV_PATH}/bin/uv", str(uv))
    done = subprocess.run(["sh", "-c", command], env=env, check=False)
    calls = log.read_text().splitlines() if log.exists() else []
    return done.returncode, [call.split("|") for call in calls]


def _check_install(root: Path, source: Path) -> list[str]:
    """The repo goes to the agent dir, is handed to the agent user, then synced into its venv."""
    out: list[str] = []
    agent, env, _ = _installed(root, "install", lambda logs: _agent(logs, source))
    if env.uploaded_dirs.get(DEFAULT_AGENT_DIR) != source:
        out.append(f"repo not uploaded to {DEFAULT_AGENT_DIR}: {env.uploaded_dirs}")
    owned = env.index_of(f"chown -R agent {DEFAULT_AGENT_DIR}")
    synced = env.index_of(f"uv sync --project {DEFAULT_AGENT_DIR}")
    runner = env.index_of("pip install --python")
    if owned < 0 or env.users[owned] != "root":
        out.append(f"uploaded tree not handed to the agent user as root: {env.commands}")
    if synced < 0:
        return [*out, f"uploaded repo not synced: {env.commands}"]
    if not owned < synced:
        out.append("sync runs before the ownership handoff")
    if not runner < synced:
        out.append("sync runs before harbor's setup step installs uv")
    if agent._sync_command() not in env.commands[synced]:
        out.append(f"install does not run the sync command: {env.commands[synced]!r}")
    harbor_bin = f"{AcpAgent._PYTHON_INSTALL_DIR}/cpython-3.12/bin"
    find = [
        "find",
        AcpAgent._PYTHON_INSTALL_DIR,
        "never",
        "only-managed",
        "",
        f"python find --system --no-project {AcpAgent._RUNNER_PYTHON_VERSION}",
    ]
    # One sync, which picks the Python itself. harbor's 3.12 is first on PATH, so uv takes it
    # when it fits rather than downloading the newest release; a download goes where the agent
    # user can write, since harbor's Python dir is owned by root. The repo's own preference and
    # download settings are overridden, or they could hide harbor's Python, and so is the
    # image's env that would steer the lookup (an active conda). The sync's own exit
    # code is the command's, so a dependency error is what the failure shows.
    for find_exit, sync_exit, first_on_path, case in (
        (0, 0, harbor_bin, "harbor's Python is offered"),
        (0, 1, harbor_bin, "the sync fails"),
        (0, 3, harbor_bin, "the sync fails with another code"),
        (2, 0, os.environ["PATH"].split(":")[0], "harbor's Python is missing"),
    ):
        code, calls = _run_sync(root, agent._sync_command(), find_exit, sync_exit)
        want = [
            find,
            [
                "sync",
                f"{DEFAULT_AGENT_DIR}/.venv",
                f"{DEFAULT_AGENT_DIR}/{PYTHON_DIR}",
                "managed",
                "automatic",
                first_on_path,
                "",
                f"sync --project {DEFAULT_AGENT_DIR}",
            ],
        ]
        if calls != want:
            out.append(f"{case}: uv calls {calls}, want {want}")
        if code != sync_exit:
            out.append(f"{case}: exit {code}, want the sync's {sync_exit}")
    return out


def _check_launcher(root: Path, source: Path) -> list[str]:
    """The launcher exports the agent env and execs the synced venv's entry point."""
    out: list[str] = []
    _, env, _ = _installed(root, "launcher", lambda logs: _agent(logs, source))
    launcher = env.uploaded.get(AcpAgent._LAUNCHER_REMOTE_PATH, "")
    expected = {MODEL_ENV: "z-ai/glm-5.2", ROOT_ENV: DEFAULT_AGENT_DIR}
    for name, value in expected.items():
        if f"export {name}={value}\n" not in launcher:
            out.append(f"launcher does not export {name}={value}: {launcher!r}")
    if (
        f'exec {DEFAULT_AGENT_DIR}/.venv/bin/python {DEFAULT_AGENT_DIR}/main.py "$@"'
        not in launcher
    ):
        out.append(f"launcher does not exec the venv entry point: {launcher!r}")
    if KEY in launcher:
        out.append("the key is written into the launcher, which is kept with the logs")
    if "uv run" in launcher or "uvx" in launcher:
        out.append(f"launcher goes through uv, which changes the tools' PATH: {launcher!r}")
    return out


def _check_console_script(root: Path) -> list[str]:
    """A repo that declares `[project.scripts]` is started by that script, in a package dir."""
    repo = root / "mono"
    package = repo / "packages" / "agent"
    package.mkdir(parents=True)
    (package / "pyproject.toml").write_text(
        "[project]\nname = 'my-agent'\nversion = '0'\n"
        "[project.scripts]\nmy-agent = 'my_agent:main'\n"
        "[build-system]\nrequires = ['hatchling']\nbuild-backend = 'hatchling.build'\n"
    )
    _, env, _ = _installed(
        root, "script", lambda logs: _agent(logs, repo, agent_subdir="/packages/agent/")
    )
    launcher = env.uploaded.get(AcpAgent._LAUNCHER_REMOTE_PATH, "")
    root_dir = f"{DEFAULT_AGENT_DIR}/packages/agent"
    out = []
    if f'exec {root_dir}/.venv/bin/my-agent "$@"' not in launcher:
        out.append(f"console script not used as the entry point: {launcher!r}")
    if f"export {ROOT_ENV}={root_dir}\n" not in launcher:
        out.append(f"{ROOT_ENV} does not point at the package dir: {launcher!r}")
    if env.index_of(f"uv sync --project {root_dir}") < 0:
        out.append(f"package dir not synced: {env.commands}")
    return out


def _check_missing_entry(root: Path) -> list[str]:
    """A repo with neither scripts nor the entry file fails at install, not in the container."""
    repo = _repo(root, "empty", "[project]\nname = 'x'\nversion = '0'\n", {})
    try:
        _installed(root, "missing", lambda logs: _agent(logs, repo))
    except RuntimeError:
        return []
    return ["install passed for a repo with nothing to run"]


class _ScopedEnv(BaseEnvironment):
    """The smallest environment that merges the trial env in `exec` as the GKE environment does."""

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


def _runner_env(logs: Path, model: str, sent: dict[str, str]) -> tuple[dict[str, str], str]:
    """The env on the exec that starts the ACP runner, and the launcher's `AGENT_BASE_URL` line."""
    env = _ScopedEnv(
        environment_dir=logs,
        environment_name="offline",
        session_id="offline",
        trial_paths=TrialPaths(trial_dir=logs / "trial"),
        task_env_config=EnvironmentConfig(),
    )
    env.seen = []
    agent = _agent(logs, "/does/not/matter", model=model, extra_env=sent)
    with env.scoped_exec_env(agent.extra_env):
        asyncio.run(agent.run("x", env, None))
    runner = [given for command, given in env.seen if AcpAgent._RUNNER_REMOTE_PATH in command]
    uvx = agent._require_registry_entry().distribution.uvx
    return (runner[0] if len(runner) == 1 else {}), uvx.env.get(BASE_URL_ENV, "")


def _check_model_env(root: Path) -> list[str]:
    """Gateway and official keys both reach the agent as `AGENT_API_KEY` and `AGENT_BASE_URL`."""
    out: list[str] = []
    logs = root / "model-env"
    logs.mkdir()

    gateway, exported = _runner_env(logs, GATEWAY_MODEL, {KEY_ENV: KEY, BASE_URL_ENV: GATEWAY_URL})
    if gateway.get(KEY_ENV) != KEY or gateway.get(BASE_URL_ENV) != GATEWAY_URL:
        out.append(f"gateway key and address not on the runner exec: {sorted(gateway)}")
    if exported:
        out.append(f"the launcher overrides the gateway address: {exported!r}")

    official, exported = _runner_env(logs, OFFICIAL_MODEL, {"OPENROUTER_API_KEY": KEY})
    if official.get(KEY_ENV) != KEY:
        out.append(f"official key not moved to {KEY_ENV}: {sorted(official)}")
    if exported != "https://openrouter.ai/api/v1":
        out.append(f"official OpenAI-compatible address not given: {exported!r}")
    if "HARBOR_ACP_REQUESTED_MODEL" in official:
        out.append("session model negotiation env sent to the runner")

    # The Anthropic API is not OpenAI-compatible, so no address is invented for it.
    _, exported = _runner_env(logs, "anthropic/claude-x", {"ANTHROPIC_API_KEY": KEY})
    if exported:
        out.append(f"an address was given for a non-OpenAI-compatible API: {exported!r}")
    return out


def _check_preflight() -> list[str]:
    """harbor's pre-job check passes with the kwargs studio sends this runtime."""
    config = AgentConfig(
        name="agents.acp_repo_agent:AcpRepoAgent",
        model_name=GATEWAY_MODEL,
        kwargs={
            "agent_source": "https://github.com/example/acp-agent.git",
            "agent_ref": "0" * 40,
            "agent_subdir": "packages/agent",
            "entry_file": "main.py",
        },
        env={KEY_ENV: KEY, BASE_URL_ENV: GATEWAY_URL},
    )
    try:
        AgentFactory.run_preflight(config)
    except Exception as exc:  # noqa: BLE001 - record what blocked it as is
        return [f"harbor preflight rejects studio's kwargs: {type(exc).__name__}: {exc}"]
    return []


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], check=True, capture_output=True, text=True).stdout.strip()


def _check_commit_record(root: Path, source: Path) -> list[str]:
    """A cloned repo records its commit for the run and in the start environment record."""
    origin = root / "origin"
    subprocess.run(["cp", "-R", str(source), str(origin)], check=True)
    _git("-C", str(origin), "init", "-q")
    _git("-C", str(origin), "add", ".")
    _git(
        "-C", str(origin), "-c", "user.name=t", "-c", "user.email=t@example.com",
        "commit", "-qm", "init",
    )  # fmt: skip
    head = _git("-C", str(origin), "rev-parse", "HEAD")
    agent, env, logs = _installed(
        root, "commit", lambda logs: _agent(logs, f"file://{origin}", agent_ref=head)
    )
    out = []
    if agent._require_registry_entry().version != head:
        out.append(f"agent version is not the commit: {agent._require_registry_entry().version}")
    record = json.loads((logs.parent / start_environment.FILE_NAME).read_text())
    if head not in json.dumps(record):
        out.append(f"commit missing from the start environment record: {record}")
    if ".git" in {p.name for p in env.uploaded_dirs[DEFAULT_AGENT_DIR].iterdir()}:
        out.append("the agent repo's .git was uploaded into the graded tree")
    return out


def _check_cost() -> list[str]:
    """Cost from ACP usage at gateway prices; nothing without prices or tokens."""
    price = json.dumps({"input": 1e-6, "output": 2e-6, "cache_read": 1e-7})
    usage = {"inputTokens": 1000, "outputTokens": 100, "cachedReadTokens": 400}
    out = []
    got = gateway_cost(usage, price)
    want = 600 * 1e-6 + 400 * 1e-7 + 100 * 2e-6
    if got is None or abs(got - want) > 1e-12:
        out.append(f"cost {got!r}, expected {want!r}")
    if gateway_cost(usage, "") is not None:
        out.append("cost written without prices")
    if gateway_cost({"inputTokens": 10}, price) is not None:
        out.append("cost written without output tokens")
    return out


def _event(update: dict, at: float | None = None) -> str:
    """One `acp-events.jsonl` line; `at` is the receive time in seconds after `_STARTED`."""
    entry: dict = {"event_type": "session_update", "payload": {"update": update}}
    if at is not None:
        entry[EVENT_TIME] = datetime.fromtimestamp(_STARTED + at, UTC).isoformat()
    return json.dumps(entry) + "\n"


def _text(text: str, at: float | None = None) -> str:
    return _event(
        {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}}, at
    )


def _tool(call_id: str, at: float, status: str | None = None) -> str:
    """The update announcing a tool call, or with `status` a later update of that call."""
    update = {"sessionUpdate": "tool_call", "toolCallId": call_id, "title": "bash"}
    if status:
        update = {"sessionUpdate": "tool_call_update", "toolCallId": call_id, "status": status}
    return _event(update, at)


def _usage(at: float) -> str:
    return _event({"sessionUpdate": "usage_update", "used": 10, "size": 100}, at)


def _check_trace(root: Path) -> list[str]:
    """ACP session updates become a trajectory with turn, llm and tool spans, priced by usage."""
    trial = root / "trace-trial"
    logs = trial / "agent"
    logs.mkdir(parents=True)
    (logs / AcpAgent._EVENTS_FILENAME).write_text(
        _text("ok")
        + _event(
            {
                "sessionUpdate": "tool_call",
                "toolCallId": "call-1",
                "title": "bash",
                "kind": "execute",
                "rawInput": {"command": "echo hi > hello.txt"},
            }
        )
        + _event(
            {
                "sessionUpdate": "tool_call_update",
                "toolCallId": "call-1",
                "status": "completed",
                "rawOutput": "exit 0",
            }
        )
        + _text("done")
    )
    (logs / AcpAgent._SUMMARY_FILENAME).write_text(
        json.dumps(
            {
                "instruction": "write hello.txt",
                "session": {"sessionId": "s-1"},
                "prompt_response": {
                    "stopReason": "end_turn",
                    "usage": {
                        "inputTokens": 1000,
                        "outputTokens": 100,
                        "cachedReadTokens": 400,
                        "cachedWriteTokens": 200,
                    },
                },
            }
        )
    )
    agent = _agent(logs, "/does/not/matter")
    context = AgentContext()
    price = {"input": 1e-6, "output": 2e-6, "cache_read": 1e-7, "cache_write": 3e-6}
    os.environ[PRICING_ENV] = json.dumps(price)
    try:
        agent.populate_context_post_run(context)
    finally:
        os.environ.pop(PRICING_ENV)
    out = []
    want = 400 * 1e-6 + 400 * 1e-7 + 200 * 3e-6 + 100 * 2e-6
    if context.cost_usd is None or abs(context.cost_usd - want) > 1e-12:
        out.append(f"trial cost not written from ACP usage: {context.cost_usd!r}, want {want!r}")
    built = spans.build(trial, "0" * 32, pricing=price)
    if built is None:
        return [*out, "no spans from the ACP trajectory"]
    rows = [json.loads(line) for line in built[1].splitlines()]
    kinds = [row["type"] for row in rows]
    for kind in ("turn", "llm", "tool"):
        if kind not in kinds:
            out.append(f"no {kind} span from the ACP trajectory: {kinds}")
    # The Trace prices the same tokens as the trial, cache share included.
    usages = [json.loads(row["attrs"]).get("usage") for row in rows if row["type"] == "llm"]
    usages = [usage for usage in usages if usage]
    if [usage.get("cache_read") for usage in usages] != [400]:
        out.append(f"cache reads missing from the llm span: {usages}")
    if [usage.get("cache_write") for usage in usages] != [200]:
        out.append(f"cache writes missing from the llm span: {usages}")
    final = json.loads((logs / atif_dump.TRAJECTORY_FILE).read_text())["final_metrics"]
    if final.get("total_cached_tokens") != 400:
        out.append(f"cache reads missing from the trajectory totals: {final}")
    traced = sum(usage.get("cost") or 0 for usage in usages)
    if abs(traced - want) > 1e-12:
        out.append(f"Trace cost {traced!r} differs from the trial cost {want!r}")
    # These events carry no receive time, as runs recorded before the loader stamped them.
    written = (logs / atif_dump.TRAJECTORY_FILE).read_text()
    if '"timestamp"' in written or '"studio"' in written:
        out.append(f"times written for events that carry none: {written}")
    return out


def _timed(root: Path, name: str, events: str) -> tuple[dict[str, list], dict[str, list]]:
    """Convert timed `events` as a finished trial does. Returns what the trajectory holds and what
    the spans draw, both in seconds after `_STARTED`: per-step `timestamp`, model call and tool
    windows, then span windows by type."""
    trial = root / name
    logs = trial / "agent"
    logs.mkdir(parents=True)
    (logs / AcpAgent._EVENTS_FILENAME).write_text(events)
    (logs / AcpAgent._SUMMARY_FILENAME).write_text(
        json.dumps({"instruction": "do it", "session": {"sessionId": "s-1"}})
    )
    _agent(logs, "/does/not/matter").populate_context_post_run(AgentContext())
    steps = json.loads((logs / atif_dump.TRAJECTORY_FILE).read_text())["steps"]
    agent_steps = [step for step in steps if step["source"] == "agent"]

    def after(value: float | None) -> float | None:
        return None if value is None else round(value - _STARTED, 6)

    def window(item: dict) -> tuple:
        ours = (item.get("extra") or {}).get("studio", {})
        return after(ours.get("start")), after(ours.get("end"))

    written = {
        "timestamp": [after(spans.epoch(step.get("timestamp"))) for step in agent_steps],
        "llm": [window(step) for step in agent_steps],
        "tool": [
            (call["tool_call_id"], *window(call))
            for step in agent_steps
            for call in step.get("tool_calls") or []
        ],
        # Upstream's own step extra must survive next to the added times.
        "counts": ["session_update_counts" in step["extra"] for step in agent_steps],
    }
    built = spans.build(trial, "0" * 32)
    rows = [json.loads(line) for line in built[1].splitlines()] if built else []
    drawn = {
        kind: [(after(row["start"]), after(row["end"])) for row in rows if row["type"] == kind]
        for kind in ("turn", "llm", "tool")
    }
    return written, drawn


def _differs(label: str, got: dict, want: dict) -> list[str]:
    return [
        f"{label} {key}: {got[key]}, want {value}"
        for key, value in want.items()
        if got[key] != value
    ]


def _check_event_times(root: Path) -> list[str]:
    """Steps and tools take the times the runner received their events; llm and tool spans do not
    overlap."""
    written, drawn = _timed(
        root,
        "timed-trial",
        # Step 2: a reply, then two tools whose runs overlap.
        _text("first", 10)
        + _tool("call-1", 11)
        + _tool("call-2", 12)
        + _tool("call-1", 15, "completed")
        + _tool("call-2", 16, "failed")
        # Step 3: a reply closed by a usage update, so its tool lands in a step of its own.
        + _text("second", 21)
        + _usage(22)
        # Step 4: the tool alone.
        + _tool("call-3", 23)
        + _tool("call-3", 25, "completed")
        # Step 5: the final reply.
        + _text("done", 30),
    )
    out = _differs(
        "trajectory",
        written,
        {
            "timestamp": [10, 21, 23, 30],
            # A call starts at the previous step's last event and ends at its first tool call.
            "llm": [(10, 11), (16, 22), (22, 23), (25, 30)],
            "tool": [("call-1", 11, 15), ("call-2", 12, 16), ("call-3", 23, 25)],
            "counts": [True, True, True, True],
        },
    )
    out += _differs(
        "spans",
        drawn,
        {
            "turn": [(10, 30)],
            "llm": [(10, 11), (16, 22), (22, 23), (25, 30)],
            "tool": [(11, 15), (12, 16), (23, 25)],
        },
    )

    # A usage update closes step 2 while call-1 runs, so its result opens step 3, which lists the
    # call again and is closed by the next usage update. call-2 is cut off after a progress
    # update and never reports a final status.
    written, drawn = _timed(
        root,
        "split-trial",
        _text("first", 1)
        + _tool("call-1", 2)
        + _usage(3)
        + _tool("call-1", 9, "completed")
        + _usage(10)
        + _text("second", 12)
        + _tool("call-2", 13)
        + _tool("call-2", 14, "in_progress"),
    )
    out += _differs(
        "split trajectory",
        written,
        {
            "timestamp": [1, 9, 12],
            # Step 3 only received the result and a usage update, so its model call has no width.
            "llm": [(1, 2), (9, 9), (10, 13)],
            # The listing that holds the result keeps the run.
            "tool": [("call-1", 2, 2), ("call-1", 2, 9), ("call-2", 13, None)],
        },
    )
    out += _differs(
        "split spans",
        drawn,
        {"turn": [(1, 13)], "llm": [(1, 2), (9, 9), (10, 13)], "tool": [(2, 2), (2, 9), (13, 13)]},
    )

    # Upstream keeps a step open after a `failed` tool, so the next reply and its tool join the
    # step the failure opened. call-2 runs across a step boundary and never reports a final status.
    written, drawn = _timed(
        root,
        "failed-trial",
        _text("first", 1)
        + _tool("call-1", 2)
        + _usage(3)
        + _tool("call-1", 9, "failed")
        + _text("second", 12)
        + _tool("call-2", 13)
        + _usage(14)
        + _tool("call-2", 20, "in_progress"),
    )
    out += _differs(
        "failed trajectory",
        written,
        {
            "timestamp": [1, 9, 20],
            # Step 3's model call starts after the failure it opened with.
            "llm": [(1, 2), (9, 13), (20, 20)],
            "tool": [
                ("call-1", 2, 2),
                ("call-1", 2, 9),
                ("call-2", 13, 13),
                ("call-2", 13, None),
            ],
        },
    )
    out += _differs(
        "failed spans",
        drawn,
        {"llm": [(1, 2), (9, 13), (20, 20)], "tool": [(2, 2), (2, 9), (13, 13), (13, 13)]},
    )

    # Upstream reads `toolCallId` on tool updates only, so one on a text chunk is not a call, and
    # it skips tool updates without a non-empty string id, so those never reach a step.
    odd = {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "hi"}}
    written, _ = _timed(
        root,
        "odd-trial",
        _event({**odd, "toolCallId": []}, 5)
        + _event({"sessionUpdate": "tool_call", "title": "bash"}, 6)
        + _event({"sessionUpdate": "tool_call_update", "toolCallId": [], "status": "completed"}, 7)
        + _event({"sessionUpdate": "tool_call", "toolCallId": ""}, 8),
    )
    out += _differs("odd trajectory", written, {"timestamp": [5], "llm": [(5, 5)], "tool": []})
    return out


_FAKE_ACP = """
import asyncio, contextlib, sys, types

class RequestError(Exception):
    pass

class Client:
    pass

PROTOCOL_VERSION = 1
text_block = str

@contextlib.asynccontextmanager
async def spawn_agent_process(client, *args, **kwargs):
    client.on_connect(object())
    await client.session_update("s-1", {"sessionUpdate": "agent_message_chunk"})
    await asyncio.sleep(0.05)
    await client.session_update("s-1", {"sessionUpdate": "agent_message_chunk"})
    raise RuntimeError("no agent behind the fake")
    yield

class _Names(types.ModuleType):
    def __getattr__(self, name):
        return type(name, (), {})

sys.modules["acp.interfaces"] = interfaces = types.ModuleType("acp.interfaces")
interfaces.Client = Client
sys.modules["acp.schema"] = _Names("acp.schema")
"""


def _check_loader(root: Path) -> list[str]:
    """The loader runs harbor's own runner, hands it the task text from the file, and stamps each
    event line with a receive time.

    `agent-client-protocol` is not installed here, so a fake `acp` package stands in for it: it
    sends the runner's client three events and then fails the session.
    """
    work = root / "loader"
    (work / "acp").mkdir(parents=True)
    (work / "acp" / "__init__.py").write_text(_FAKE_ACP)
    (work / "loader.py").write_text(RUNNER_LOADER)
    (work / "instruction.txt").write_text("the task text\n", encoding="utf-8")
    logs = work / "logs"
    before = datetime.now(UTC).timestamp()
    done = subprocess.run(  # noqa: S603
        [
            sys.executable,
            str(work / "loader.py"),
            # The runner harbor uploads (`AcpAgent.install`); importing it here would need `acp`.
            str(Path(acp.__file__).with_name("acp_runner.py")),
            f"--instruction-file={work / 'instruction.txt'}",
            f"--logs-dir={logs}",
            "--launcher=/does/not/matter",
        ],
        cwd=work,
        env={**os.environ, "PYTHONPATH": str(work)},
        capture_output=True,
        text=True,
        check=False,
    )
    after = datetime.now(UTC).timestamp()
    events_path = logs / AcpAgent._EVENTS_FILENAME
    if not events_path.is_file():
        return [f"the loader wrote no events (exit {done.returncode}): {done.stderr[-500:]}"]
    out = []
    # The fake session fails, and the runner reports that as exit 1.
    if done.returncode != 1:
        out.append(f"the runner's exit code was not passed on: {done.returncode} {done.stderr}")
    summary = json.loads((logs / AcpAgent._SUMMARY_FILENAME).read_text())
    if summary.get("instruction") != "the task text\n":
        out.append(f"task text not read from the file: {summary.get('instruction')!r}")
    events = [json.loads(line) for line in events_path.read_text().splitlines()]
    kinds = [event.get("event_type") for event in events]
    if kinds != ["on_connect", "session_update", "session_update"]:
        out.append(f"events {kinds}")
    if any(set(event) != {"event_type", "payload", EVENT_TIME} for event in events):
        out.append(f"event lines changed beyond the added time: {events}")
    times = [spans.epoch(event.get(EVENT_TIME)) for event in events]
    if None in times or times != sorted(times) or not before <= times[0] <= times[-1] <= after:
        out.append(f"event times are not the receive times: {times}, run {before}..{after}")
    elif times[-1] - times[-2] < 0.04:
        out.append(f"the two updates sent 50 ms apart carry the same time: {times}")
    return out


def main() -> int:
    failures: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        source = _repo(
            root,
            "acp-agent",
            "[project]\nname = 'acp-agent'\nversion = '0'\n"
            "dependencies = ['agent-client-protocol']\n",
            {"main.py": "print('agent')\n"},
        )
        failures.extend(_check_install(root, source))
        failures.extend(_check_launcher(root, source))
        failures.extend(_check_console_script(root))
        failures.extend(_check_missing_entry(root))
        failures.extend(_check_model_env(root))
        failures.extend(_check_preflight())
        failures.extend(_check_commit_record(root, source))
        failures.extend(_check_cost())
        failures.extend(_check_trace(root))
        failures.extend(_check_event_times(root))
        failures.extend(_check_loader(root))

    for line in failures:
        print(f"FAIL: {line}")
    if failures:
        return 1
    print(
        "OK: upload, ownership and sync order, one sync with harbor's Python first, launcher env "
        "and entry point, console scripts, missing entry, gateway and official model env, "
        "preflight, commit record, cost, turn/llm/tool spans from ACP updates priced like the "
        "trial, event times stamped by the loader, step and tool times from them"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
