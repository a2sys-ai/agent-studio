#!/usr/bin/env python3
"""Offline regression tests for PiPackageAgent's delivery path.

Several checks pin shapes of upstream harbor 0.25.0 `Pi` commands that live outside this repo,
such as where `--` lands and the depth at which `pi` starts.

SKIP (exit 0) when harbor is not installed.
Run: python3 agents/test_pi_package.py
"""

import asyncio
import contextlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    import harbor  # noqa: F401
except ImportError as exc:  # pragma: no cover - harbor not installed in the dev environment
    print(f"SKIP: harbor 가 없습니다 ({exc})")
    sys.exit(0)

import spans
import start_environment
from harbor.agents.factory import AgentFactory
from harbor.agents.installed.pi import Pi
from harbor.environments.base import ExecResult
from harbor.models.agent.context import AgentContext
from harbor.models.task.config import MCPServerConfig
from harbor.models.trial.config import AgentConfig

from agents import atif_dump
from agents.agent_repo import DEFAULT_AGENT_DIR
from agents.gateway_model import PRICING_ENV
from agents.pi_package_agent import (
    BASE_URL_ENV,
    ISOLATED_CONFIG_DIR,
    KEY_ENV,
    REQUEST_MESSAGES,
    REQUEST_TOOLS_DIR,
    REQUEST_TOOLS_FILE,
    REQUEST_TOOLS_PACKAGE,
    PiPackageAgent,
)
from studio.providers.harbor.results import parse_trial_counters
from studio.providers.llm.openai_compatible import ModelLimits
from studio.services import model_limits

MODEL = "openrouter/z-ai/glm-5.2"
GATEWAY_MODEL = "litellm/solar-pro4"
GATEWAY_ENV = {KEY_ENV: "sk-not-a-real-key", BASE_URL_ENV: "https://gateway.invalid/v1"}


class _StubEnv:
    """Mimics only what the adapter calls and records the calls in order."""

    default_user = "root"

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        # Full commands; `calls` holds only the first line.
        self.commands: list[str] = []
        # "root" for `exec_as_root`, None for `exec_as_agent`. Same order as `commands`.
        self.users: list[str | None] = []
        self.uploaded: list[tuple[Path, set[str]]] = []
        self.snapshots: dict[Path, dict[str, str]] = {}

    async def exec(self, command=None, user=None, **_kw):
        self.commands.append(command or "")
        self.users.append(user)
        self.calls.append(("exec", (command or "").strip().splitlines()[0]))
        return ExecResult(stdout="", return_code=0)

    async def upload_dir(self, source_dir, target_dir):
        self.calls.append(("upload_dir", str(target_dir)))
        root = Path(source_dir)
        names = {str(item.relative_to(root)) for item in root.rglob("*")}
        self.snapshots[root] = {
            name: (root / name).read_text() for name in names if (root / name).is_file()
        }
        self.uploaded.append((root, names))

    async def upload_file(self, source_path, target_path):
        self.calls.append(("upload_file", str(target_path)))
        self.snapshots[Path(source_path)] = {Path(source_path).name: Path(source_path).read_text()}


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], check=True, capture_output=True, text=True).stdout.strip()


def _origin_with_two_commits(path: Path) -> str:
    """A pi package repo with two commits. Pins the old commit to check that it is picked."""
    path.mkdir(parents=True)
    _git("init", "-q", "-b", "main", str(path))
    (path / "package.json").write_text(json.dumps({"name": "x", "pi": {"skills": ["./skills"]}}))
    (path / "marker.txt").write_text("old\n")
    _git("-C", str(path), "add", "-A")
    _git("-C", str(path), "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "old")
    old = _git("-C", str(path), "rev-parse", "HEAD")
    (path / "marker.txt").write_text("new\n")
    _git("-C", str(path), "add", "-A")
    _git("-C", str(path), "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "new")
    return old


def _installed(
    source: str,
    logs: Path,
    ref: str | None = None,
    model: str = MODEL,
    extra_env: dict[str, str] | None = None,
    **kwargs: Any,
) -> _StubEnv:
    """Runs `install()` once and returns the environment holding the calls made meanwhile."""
    agent = PiPackageAgent(
        logs_dir=logs,
        model_name=model,
        agent_source=source,
        agent_ref=ref,
        extra_env=extra_env,
        **kwargs,
    )
    env = _StubEnv()
    asyncio.run(agent.install(env))
    return env


def _check_order(env: _StubEnv) -> list[str]:
    """pi install → repo upload → registration. In any other order, what breaks first changes."""
    out: list[str] = []
    kinds = [kind for kind, _ in env.calls]
    if "upload_dir" not in kinds:
        return ["레포가 올라가지 않았다"]
    upload_at = kinds.index("upload_dir")

    before = " ".join(env.commands[:upload_at])
    if "npm install -g" not in before:
        out.append(f"레포를 올리기 전에 pi 를 깔지 않았다: {env.calls[:upload_at]!r}")

    after = [c for c in env.commands[upload_at:] if "pi install" in c]
    if not after:
        out.append("레포를 올린 뒤 pi 에 등록하지 않았다")
        return out

    register = after[0]
    if f"pi install {DEFAULT_AGENT_DIR}" not in register:
        out.append(f"등록 대상이 올린 경로가 아니다: {register!r}")
    if ". ~/.nvm/nvm.sh" not in register:
        out.append(f"등록 명령이 nvm 을 읽지 않는다: {register!r}")
    # After registration, the package would load without its modules.
    deps = register.find("npm install --prefix")
    if deps < 0:
        out.append(f"의존 설치가 없다: {register!r}")
    elif deps > register.find("pi install"):
        out.append(f"의존 설치가 등록보다 뒤에 있다: {register!r}")
    return out


def _plain(commands: list) -> list[tuple]:
    """Normalizes `commands` entries to (command, ...) tuples, since each file holds different
    things."""
    return [item if isinstance(item, tuple) else (item,) for item in commands]


def _check_ownership(env: _StubEnv, writer: str) -> list[str]:
    """Whether writes into the uploaded tree happen after it is handed to the agent user.

    `upload_dir` creates the target as root, so otherwise non-root images end in EACCES.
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


def _check_ref_pinning(origin: Path, logs: Path) -> list[str]:
    """Whether the pinned commit is picked, uploaded without `.git`, and the next trial uses the
    same copy."""
    out: list[str] = []
    old = _origin_with_two_commits(origin)
    env = _installed(f"file://{origin}", logs, ref=old)
    if not env.uploaded:
        return ["레포가 올라가지 않았다"]
    work, names = env.uploaded[0]
    if env.snapshots[work].get("marker.txt", "").strip() != "old":
        out.append("sha 를 줬는데 그 커밋이 안 잡혔다")
    if any(name == ".git" or name.startswith(".git/") for name in names):
        out.append(".git 이 업로드 대상에 남았다")
    # pi does not keep the commit in its version, so only the start environment record has it.
    record = json.loads((logs.parent / start_environment.FILE_NAME).read_text())
    if record.get("agent") != {"kind": "commit", "ref": old, "reason": None}:
        out.append(f"받은 커밋이 시작 환경 기록에 없다: {record.get('agent')!r}")
    again = _installed(f"file://{origin}", logs, ref=old)
    if not again.uploaded or again.uploaded[0][0] != work:
        out.append("다음 trial 이 받아 둔 사본을 다시 쓰지 않았다")
    shutil.rmtree(work, ignore_errors=True)
    return out


def _check_models_json(source: str, logs: Path, home: Path) -> list[str]:
    """Whether gateway runs write `models.json` after installing pi and openrouter runs do not.

    Runs the commands in a real shell, so broken quoting fails here.
    """
    out: list[str] = []
    if any("models.json" in cmd for cmd in _installed(source, logs).commands):
        out.append("주소가 없는 openrouter 실행이 models.json 을 쓴다")

    installed = _installed(source, logs, model=GATEWAY_MODEL, extra_env=GATEWAY_ENV)
    commands = installed.commands
    writes = [i for i, cmd in enumerate(commands) if "models.json" in cmd]
    if not writes:
        return [*out, "게이트웨이 실행이 models.json 을 쓰지 않는다"]
    # Written as root, pi silently runs against the built-in address. The one `exec_as_root` call
    # must show "root", or the stub is not receiving the user.
    if "root" not in installed.users:
        out.append("stub 이 exec 의 사용자를 받지 못한다. harbor 가 그 kwarg 이름을 바꿨는지 보라")
    if installed.users[writes[0]] == "root":
        out.append("models.json 을 root 로 쓴다. 에이전트 사용자의 홈에 있어야 pi 가 읽는다")
    installs = [i for i, cmd in enumerate(commands) if "npm install -g" in cmd]
    if not installs or installs[0] > writes[0]:
        out.append("models.json 을 pi 설치보다 먼저 쓴다")
    command = commands[writes[0]]
    if GATEWAY_ENV[KEY_ENV] in command:
        out.append("키 값을 models.json 에 적는다")

    subprocess.run(["bash", "-c", command], check=True, env={"HOME": str(home)})
    written = json.loads((home / ".pi" / "agent" / "models.json").read_text())
    expected = {
        "providers": {
            "litellm": {
                "baseUrl": GATEWAY_ENV[BASE_URL_ENV],
                "api": "openai-completions",
                "apiKey": f"${KEY_ENV}",
                "models": [{"id": "solar-pro4"}],
            }
        }
    }
    if written != expected:
        out.append(f"models.json 이 다르다: {written!r}")

    out.extend(_check_run_args(source, logs, home, GATEWAY_MODEL))
    # A prefix that differs from the provider harbor resolves (`gemini` resolves to `google`).
    out.extend(_check_run_args(source, logs, home, "gemini/solar-pro4"))
    return out


MCP_SERVERS = [
    MCPServerConfig(
        name="search-server", transport="streamable-http", url="http://127.0.0.1:8000/mcp"
    )
]


def _check_mcp_config_dir(source: str, logs: Path, home: Path) -> list[str]:
    """Whether, in MCP tasks, the pi settings `install` set up are copied to the folder upstream
    `Pi.run` passes as `PI_CODING_AGENT_DIR`."""
    out: list[str] = []
    plain = _installed(source, logs, model=GATEWAY_MODEL, extra_env=GATEWAY_ENV)
    if any(ISOLATED_CONFIG_DIR in cmd for cmd in plain.commands):
        out.append("MCP 서버가 없는 과제에서도 설정 폴더를 복사한다")

    installed = _installed(
        source, logs, model=GATEWAY_MODEL, extra_env=GATEWAY_ENV, mcp_servers=MCP_SERVERS
    )
    commands = installed.commands
    copies = [i for i, cmd in enumerate(commands) if ISOLATED_CONFIG_DIR in cmd]
    writes = [i for i, cmd in enumerate(commands) if "models.json" in cmd]
    registers = [i for i, cmd in enumerate(commands) if "pi install" in cmd]
    if not copies:
        return [*out, "MCP 과제에서 pi 설정 폴더를 복사하지 않는다"]
    if not writes or not registers or copies[0] < max(writes[0], registers[-1]):
        out.append("설정 폴더를 models.json 쓰기와 패키지 등록보다 먼저 복사한다")
    if installed.users[copies[0]] == "root":
        out.append("설정 폴더를 root 로 복사한다. 에이전트 사용자로 도는 pi 가 읽어야 한다")

    agent_dir = home / ".pi" / "agent"
    subprocess.run(["bash", "-c", commands[writes[0]]], check=True, env={"HOME": str(home)})
    (agent_dir / "settings.json").write_text(json.dumps({"packages": ["/opt/agent"]}))
    with tempfile.TemporaryDirectory() as target:
        command = commands[copies[0]].replace(ISOLATED_CONFIG_DIR, target)
        subprocess.run(["bash", "-c", command], check=True, env={"HOME": str(home)})
        for name in ("models.json", "settings.json"):
            copied = Path(target) / name
            if not copied.exists() or copied.read_text() != (agent_dir / name).read_text():
                out.append(f"{name} 이 MCP 과제의 pi 설정 폴더로 복사되지 않았다")

    captured: list[str] = []

    class _RunEnv:
        default_user = "root"

        async def exec(self, command=None, **_kw):
            captured.append(command or "")
            return ExecResult(stdout="", return_code=0)

        async def upload_file(self, source_path, target_path):
            captured.append(f"upload {target_path}")

    agent = PiPackageAgent(
        logs_dir=logs,
        model_name=GATEWAY_MODEL,
        agent_source=source,
        extra_env=GATEWAY_ENV,
        mcp_servers=MCP_SERVERS,
    )
    asyncio.run(agent.run(instruction="x", environment=_RunEnv(), context=AgentContext()))
    pi_command = next((cmd for cmd in captured if "pi --print" in cmd), "")
    if f"PI_CODING_AGENT_DIR={ISOLATED_CONFIG_DIR} " not in pi_command:
        out.append(
            f"상류 run 이 pi 설정 폴더로 {ISOLATED_CONFIG_DIR} 를 넘기지 않는다: "
            f"{pi_command[:300]!r}"
        )
    return out


def _check_models_json_limits(source: str, logs: Path, home: Path) -> list[str]:
    """Whether the limits studio passed are written as `contextWindow` and `maxTokens`.

    Without them pi uses 128,000 and 16,384, too large for smaller gateway windows.
    """
    bound = model_limits.MODELS_JSON.apply(
        ModelLimits(context_window=90112, max_output_tokens=8192)
    )
    installed = _installed(source, logs, model=GATEWAY_MODEL, extra_env=GATEWAY_ENV, **bound.kwargs)
    command = next(cmd for cmd in installed.commands if "models.json" in cmd)
    subprocess.run(["bash", "-c", command], check=True, env={"HOME": str(home)})
    written = json.loads((home / ".pi" / "agent" / "models.json").read_text())
    model = written["providers"]["litellm"]["models"][0]
    if model != {"id": "solar-pro4", "contextWindow": 90112, "maxTokens": 8192}:
        return [f"한도가 models.json 에 적히지 않았다: {model!r}"]
    return []


def _check_models_json_reasoning(source: str, logs: Path, home: Path) -> list[str]:
    """Whether `reasoning_effort` is written as `reasoning` and `thinkingLevelMap` in `models.json`.

    Without `reasoning`, pi drops `--thinking`; `xhigh` and `max` need `thinkingLevelMap`.
    """
    out: list[str] = []
    for effort, want in (
        ("high", {"reasoning": True}),
        ("max", {"reasoning": True, "thinkingLevelMap": {"max": "max"}}),
        ("off", {}),
        (None, {}),
    ):
        kwargs = {"reasoning_effort": effort} if effort else {}
        installed = _installed(source, logs, model=GATEWAY_MODEL, extra_env=GATEWAY_ENV, **kwargs)
        command = next(cmd for cmd in installed.commands if "models.json" in cmd)
        subprocess.run(["bash", "-c", command], check=True, env={"HOME": str(home)})
        written = json.loads((home / ".pi" / "agent" / "models.json").read_text())
        model = written["providers"]["litellm"]["models"][0]
        got = {k: model[k] for k in ("reasoning", "thinkingLevelMap") if k in model}
        if got != want:
            out.append(f"reasoning_effort {effort!r} 가 {got!r} 로 적혔다. 기대는 {want!r}")
    return out


def _check_models_json_cost(source: str, logs: Path, home: Path) -> list[str]:
    """Whether the Job pod's gateway prices are written as `cost` in `models.json`, per million
    tokens; without them pi records 0 cost."""
    pricing = {"input": 1.5e-7, "output": 5e-7, "cache_read": 3e-8, "cache_write": 1.5e-7}
    os.environ[PRICING_ENV] = json.dumps(pricing)
    try:
        installed = _installed(source, logs, model=GATEWAY_MODEL, extra_env=GATEWAY_ENV)
    finally:
        del os.environ[PRICING_ENV]
    command = next(cmd for cmd in installed.commands if "models.json" in cmd)
    subprocess.run(["bash", "-c", command], check=True, env={"HOME": str(home)})
    written = json.loads((home / ".pi" / "agent" / "models.json").read_text())
    cost = written["providers"]["litellm"]["models"][0].get("cost") or {}
    got = {name: round(value, 9) for name, value in cost.items()}
    want = {"input": 0.15, "output": 0.5, "cacheRead": 0.03, "cacheWrite": 0.15}
    if got != want:
        return [f"단가가 models.json 에 100만 토큰당으로 적히지 않았다: {got!r}"]
    return []


def _check_run_args(source: str, logs: Path, home: Path, model: str) -> list[str]:
    """Whether the `--provider` and `--model` upstream `Pi.run` passes equal the entry in
    `models.json`; otherwise pi silently uses the built-in provider."""
    commands = _installed(source, logs, model=model, extra_env=GATEWAY_ENV).commands
    writes = [cmd for cmd in commands if "models.json" in cmd]
    if not writes:
        return [f"{model}: 게이트웨이 실행이 models.json 을 쓰지 않는다"]
    subprocess.run(["bash", "-c", writes[0]], check=True, env={"HOME": str(home)})
    written = json.loads((home / ".pi" / "agent" / "models.json").read_text())
    provider, entry = next(iter(written["providers"].items()))

    captured: list[str] = []

    class _RunEnv:
        default_user = "root"

        async def exec(self, command=None, **_kw):
            captured.append(command or "")
            return ExecResult(stdout="", return_code=0)

    agent = PiPackageAgent(
        logs_dir=logs, model_name=model, agent_source=source, extra_env=GATEWAY_ENV
    )
    asyncio.run(agent.run(instruction="x", environment=_RunEnv(), context=AgentContext()))
    args = re.search(r"--provider (\S+) --model (\S+)", captured[-1] if captured else "")
    if args is None:
        return [f"{model}: 상류 run 의 명령에서 --provider 와 --model 을 찾지 못했다"]
    if args.groups() != (provider, entry["models"][0]["id"]):
        return [
            f"{model}: 상류 run 이 넘기는 인자 {args.groups()!r} 가 models.json 의 "
            f"{(provider, entry['models'][0]['id'])!r} 와 다르다"
        ]
    return []


def _check_official_key(logs: Path) -> list[str]:
    """Whether keys for official endpoint runs, such as `OPENROUTER_API_KEY`, still resolve through
    harbor's provider table after the `MODEL_CONNECTION` declaration."""
    key = {"OPENROUTER_API_KEY": "sk-not-a-real-key"}
    agent = PiPackageAgent(
        logs_dir=logs, model_name=MODEL, agent_source="/does/not/matter", extra_env=key
    )
    carried = agent.model_connection.env
    if carried != key:
        return [f"openrouter 실행의 키가 옮겨지지 않는다 (남긴 것: {carried!r})"]
    return []


def _check_gateway_key_stays_pi(logs: Path) -> list[str]:
    """Whether the key of a gateway registered under a known provider name is carried only in
    `PI_API_KEY`, so task code cannot send it to the official address."""
    key = {KEY_ENV: "sk-not-a-real-key"}
    agent = PiPackageAgent(
        logs_dir=logs, model_name="openai/m", agent_source="/does/not/matter", extra_env=key
    )
    carried = agent.model_connection.env
    if carried != key:
        return [f"게이트웨이 키가 PI_API_KEY 밖의 이름으로도 실린다 (남긴 것: {sorted(carried)})"]
    return []


def _check_preflight() -> list[str]:
    """Whether harbor's pre-job check passes with the kwargs studio hands this runtime.

    harbor 0.25.0 rejects the whole job if even one kwarg is unknown.
    """
    bound = model_limits.MODELS_JSON.apply(
        ModelLimits(context_window=90112, max_output_tokens=8192)
    )
    config = AgentConfig(
        name="agents.pi_package_agent:PiPackageAgent",
        model_name=GATEWAY_MODEL,
        kwargs={
            "agent_source": "https://github.com/example/pi-package.git",
            "agent_ref": "0" * 40,
            "agent_subdir": "packages/agent",
            **bound.kwargs,
        },
        env=GATEWAY_ENV,
    )
    try:
        AgentFactory.run_preflight(config)
    except Exception as exc:  # noqa: BLE001 - record what blocked it as is
        return [f"studio 의 kwargs 를 harbor preflight 가 거절한다: {type(exc).__name__}: {exc}"]
    return []


def _check_unprefixed_model(source: str, logs: Path) -> list[str]:
    """Whether a model without a prefix does not stop `install`, and is written as the model id."""
    try:
        env = _installed(source, logs, model="solar-pro4", extra_env=GATEWAY_ENV)
    except Exception as exc:  # noqa: BLE001 - record what blocked it as is
        return [f"접두사 없는 모델이 install 에서 멈춘다: {type(exc).__name__}: {exc}"]
    written = next((cmd for cmd in env.commands if "models.json" in cmd), "")
    if '"id": "solar-pro4"' not in written:
        return [f"접두사 없는 모델의 id 가 그 이름 그대로 적히지 않았다: {written!r}"]
    return []


def _check_upstream_untouched(logs: Path) -> list[str]:
    """Whether tokens are upstream's and ATIF is written, and `run` keeps the tee that leaves
    `agent/pi.txt`, this runtime's span source."""
    if PiPackageAgent.run is not Pi.run:
        return ["run 을 덮었다. tee 가 남는지 확인하고 RUNTIMES 의 spans_from_dump 를 보라"]

    (logs / "pi.txt").write_text(
        json.dumps(
            {
                "type": "message_end",
                "message": {
                    "role": "assistant",
                    "usage": {
                        "input": 120,
                        "output": 30,
                        "cacheRead": 80,
                        "cost": {"total": 0.25},
                    },
                },
            }
        )
        + "\n"
    )
    agent = PiPackageAgent(logs_dir=logs, model_name=MODEL, agent_source="/does/not/matter")
    context = AgentContext()
    agent.populate_context_post_run(context)

    out: list[str] = []
    if context.n_input_tokens != 200:
        out.append(f"입력 토큰이 안 실렸다: {context.n_input_tokens!r}")
    if context.n_output_tokens != 30:
        out.append(f"출력 토큰이 안 실렸다: {context.n_output_tokens!r}")
    if context.n_cache_tokens != 80:
        out.append(f"캐시 토큰이 안 실렸다: {context.n_cache_tokens!r}")
    if context.cost_usd != 0.25:
        out.append(f"비용이 안 실렸다: {context.cost_usd!r}")
    try:
        written = json.loads((logs / "trajectory.json").read_text())
    except (OSError, ValueError) as exc:
        return [*out, f"pi 출력을 ATIF 로 쓰지 않았다: {type(exc).__name__}: {exc}"]
    if written.get("agent", {}).get("name") != Pi.name():
        out.append(f"ATIF 의 에이전트 이름이 runtime 이름이 아니다: {written.get('agent')!r}")
    return out


def _check_dash_instruction(logs: Path) -> list[str]:
    """Whether an instruction starting with `-` lands as the last argument right after `--` in pi's
    argv, with and without flags, which upstream assembles differently."""
    # A real BrowseComp first line; multi-line, it must still go as one argument.
    instruction = "- Using clues from the text, answer the question.\n- At least two names."
    captured: list[str] = []

    class _RunEnv:
        default_user = "root"

        async def exec(self, command=None, **_kw):
            captured.append(command or "")
            return ExecResult(stdout="", return_code=0)

    out: list[str] = []
    for flags in ({}, {"thinking": "high"}):
        captured.clear()
        agent = PiPackageAgent(
            logs_dir=logs,
            model_name=MODEL,
            agent_source="/does/not/matter",
            extra_env={"OPENROUTER_API_KEY": "sk-not-a-real-key"},
            **flags,
        )
        try:
            asyncio.run(
                agent.run(instruction=instruction, environment=_RunEnv(), context=AgentContext())
            )
        except Exception as exc:  # noqa: BLE001 - record what blocked it as is
            out.append(f"{flags}: 상류 run 을 돌리지 못했다: {type(exc).__name__}: {exc}")
            continue
        command = captured[-1] if captured else ""
        start = command.find("pi --print")
        end = command.find(" 2>&1 </dev/null", start)
        if start < 0 or end < 0:
            out.append(f"{flags}: 상류 명령에서 pi 호출 구간을 찾지 못했다: {command!r}")
            continue
        argv = shlex.split(command[start:end])
        if "--" not in argv:
            out.append(f"{flags}: pi 의 argv 에 -- 가 없다: {argv!r}")
            continue
        if argv[argv.index("--") + 1 :] != [instruction]:
            out.append(f"{flags}: -- 뒤가 지시문 하나가 아니다: {argv!r}")
        if flags and "--thinking" not in argv[: argv.index("--")]:
            out.append(f"{flags}: 플래그가 -- 앞에 남지 않았다: {argv!r}")
    return out


def _check_atif_survives_upstream_failure(logs: Path) -> list[str]:
    """Whether ATIF remains when upstream raises `UnicodeDecodeError` on a non-UTF-8 byte in
    `pi.txt`, while that exception still propagates."""
    trajectory = logs / "trajectory.json"
    trajectory.unlink(missing_ok=True)
    (logs / "pi.txt").write_bytes(
        json.dumps(
            {
                "type": "message_end",
                "message": {
                    "role": "assistant",
                    "content": [{"type": "text", "text": "done"}],
                    "usage": {"input": 10, "output": 5},
                },
            }
        ).encode()
        + b"\n\xff\xfe binary output\n"
    )
    agent = PiPackageAgent(logs_dir=logs, model_name=MODEL, agent_source="/does/not/matter")
    with contextlib.suppress(UnicodeDecodeError):
        agent.populate_context_post_run(AgentContext())
    try:
        written = json.loads(trajectory.read_text())
    except (OSError, ValueError) as exc:
        return [f"상류가 디코드에 실패하자 ATIF 를 쓰지 않았다: {type(exc).__name__}: {exc}"]
    if not any(step.get("source") == "agent" for step in written.get("steps", [])):
        return [f"정상 이벤트가 ATIF 스텝으로 옮겨지지 않았다: {written.get('steps')!r}"]
    return []


def _check_request_tools_order(env: _StubEnv) -> list[str]:
    """Whether the recording extension is uploaded and registered after the user repo, and its
    directory is included in the image."""
    out: list[str] = []
    if not any(kind == "upload_dir" and target == REQUEST_TOOLS_DIR for kind, target in env.calls):
        out.append(f"기록 확장을 {REQUEST_TOOLS_DIR} 로 올리지 않았다: {env.calls!r}")
    installs = [c for c in env.commands if "pi install" in c]
    # Matched to the end of the line. `/opt/agent` is a prefix of `/opt/agent-studio/...`.
    targets = re.findall(r"^pi install (\S+)", "\n".join(installs), flags=re.MULTILINE)
    if targets != [DEFAULT_AGENT_DIR, REQUEST_TOOLS_DIR]:
        out.append(f"기록 확장이 사용자 레포 다음에 등록되지 않았다: {installs!r}")
    # A failed registration does not stop the install, which would skip the gateway `models.json`.
    recorder = [c for c in installs if f"pi install {REQUEST_TOOLS_DIR}" in c]
    if not recorder or "set -e" in recorder[0] or "||" not in recorder[0]:
        out.append(f"기록 확장 등록의 실패가 설치를 멈춘다: {recorder!r}")
    dockerfile = Path(__file__).resolve().parent.parent / "Dockerfile"
    copied = [
        line
        for line in dockerfile.read_text(encoding="utf-8").splitlines()
        if not line.lstrip().startswith("#") and f"agents/{REQUEST_TOOLS_PACKAGE.name}" in line
    ]
    if not copied:
        out.append(f"{REQUEST_TOOLS_PACKAGE.name} 가 Dockerfile 의 COPY 목록에 없다")
    return out


# Mimics how pi calls extensions: a non-undefined `before_provider_request` return replaces the
# payload (pi 1.4.0 `emitBeforeProviderRequest`).
_EXTENSION_DRIVER = """
import { mkdirSync } from "node:fs";
const [, , module, script, folder] = process.argv;
const handlers = {};
const { default: register } = await import(module);
register({ on: (name, handler) => { (handlers[name] ??= []).push(handler); } });
const kept = [];
// pi 의 확장 러너가 handler 에 넘기는 ctx 는 그 세션의 sessionManager 를 담는다. 기록 확장은 이
// 값으로 줄마다 세션 id 를 적고 상태를 세션마다 든다.
const ctx = { sessionManager: { getSessionId: () => "pi-session" } };
for (const [name, event] of JSON.parse(script)) {
  if (name === "mkdir") mkdirSync(folder);
  for (const handler of handlers[name] ?? []) {
    const result = await handler(event, ctx);
    if (name === "before_provider_request") kept.push(result === undefined);
  }
}
console.log(JSON.stringify(kept));
"""


def _check_request_tools_extension() -> list[str]:
    """Whether the recording extension writes the last request's tools per response, carrying
    definitions only when they change."""
    node = shutil.which("node")
    if node is None:
        print("SKIP: node 가 없어 기록 확장을 돌리지 못했다")
        return []
    bash = {"type": "function", "function": {"name": "bash", "parameters": {}}}
    read = {"type": "function", "function": {"name": "read", "parameters": {}}}
    grep = {"type": "function", "function": {"name": "grep", "parameters": {}}}

    def request(*tools: dict) -> list:
        return ["before_provider_request", {"payload": {"model": "m", "tools": list(tools)}}]

    def reply(role: str, timestamp: int) -> list:
        return ["message_end", {"message": {"role": role, "timestamp": timestamp}}]

    script = [
        request(bash, read),
        reply("user", 1),
        reply("assistant", 2),
        request(bash, read),
        reply("assistant", 3),
        # A retried request with an added tool; the last request remains.
        request(bash),
        request(bash, read, grep),
        reply("assistant", 4),
        # Responses that ended without a request are not written.
        reply("assistant", 5),
        ["before_provider_request", {"payload": {"model": "m"}}],
        reply("assistant", 6),
        ["before_provider_request", {"payload": {"model": "m", "tools": {}}}],
        reply("assistant", 7),
    ]
    with tempfile.TemporaryDirectory() as tmp:
        output = Path(tmp) / REQUEST_TOOLS_FILE
        source = (REQUEST_TOOLS_PACKAGE / "index.js").read_text(encoding="utf-8")
        place = f'const OUTPUT = "/logs/agent/{REQUEST_TOOLS_FILE}";'
        if place not in source:
            return [f"기록 확장의 출력 자리가 {place!r} 가 아니다"]
        module = Path(tmp) / "index.mjs"
        module.write_text(source.replace(place, f"const OUTPUT = {json.dumps(str(output))};"))
        shutil.copy(REQUEST_MESSAGES, Path(tmp) / "messages.mjs")
        driver = Path(tmp) / "driver.mjs"
        driver.write_text(_EXTENSION_DRIVER)
        ran = subprocess.run(
            [node, str(driver), module.as_uri(), json.dumps(script)],
            capture_output=True,
            text=True,
            check=False,
        )
        if ran.returncode != 0:
            return [f"기록 확장이 node 에서 실패했다: {ran.stderr[-2000:]}"]
        lines = [json.loads(line) for line in output.read_text().splitlines()]
    out: list[str] = []
    if json.loads(ran.stdout) != [True] * 6:
        out.append(f"기록 확장이 payload 를 돌려주었다: {ran.stdout!r}")
    expected = [
        {
            "session": "pi-session",
            "timestamp": 2,
            "tools": ["bash", "read"],
            "definitions": [bash, read],
        },
        {"session": "pi-session", "timestamp": 3, "tools": ["bash", "read"]},
        {
            "session": "pi-session",
            "timestamp": 4,
            "tools": ["bash", "read", "grep"],
            "definitions": [bash, read, grep],
        },
        {"session": "pi-session", "timestamp": 6, "tools": [], "definitions": []},
    ]
    if lines != expected:
        out.append(f"기록 확장의 줄이 다르다: {lines!r}")

    # A failed write does not raise, and its definitions are carried again on the next line.
    script = [
        request(bash),
        reply("assistant", 1),
        ["mkdir", {}],
        request(bash),
        reply("assistant", 2),
    ]
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp) / "agent"
        output = folder / REQUEST_TOOLS_FILE
        module = Path(tmp) / "index.mjs"
        module.write_text(source.replace(place, f"const OUTPUT = {json.dumps(str(output))};"))
        shutil.copy(REQUEST_MESSAGES, Path(tmp) / "messages.mjs")
        driver = Path(tmp) / "driver.mjs"
        driver.write_text(_EXTENSION_DRIVER)
        ran = subprocess.run(
            [node, str(driver), module.as_uri(), json.dumps(script), str(folder)],
            capture_output=True,
            text=True,
            check=False,
        )
        lines = (
            [json.loads(line) for line in output.read_text().splitlines()]
            if output.exists()
            else []
        )
    if ran.returncode != 0:
        out.append(f"쓰기 실패가 handler 밖으로 나갔다: {ran.stderr[-2000:]}")
    expected_line = {
        "session": "pi-session",
        "timestamp": 2,
        "tools": ["bash"],
        "definitions": [bash],
    }
    if lines != [expected_line]:
        out.append(f"쓰지 못한 줄의 정의가 다음 줄에 실리지 않았다: {lines!r}")
    return out


def _check_request_tools_atif(logs: Path) -> list[str]:
    """Whether the recording extension's lines are carried over into ATIF's per-step names and
    session and changed definitions."""
    bash = {"type": "function", "function": {"name": "bash"}}
    grep = {"type": "function", "function": {"name": "grep"}}
    events = [
        {"type": "message_end", "message": {"role": "assistant", "timestamp": ts, "content": []}}
        for ts in (1000, 2000, 3000)
    ]
    (logs / "pi.txt").write_text("".join(json.dumps(e) + "\n" for e in events))
    lines = [
        {"timestamp": 1000, "tools": ["bash"], "definitions": [bash]},
        {"timestamp": 2000, "tools": ["bash", "grep"], "definitions": [bash, grep]},
    ]
    (logs / REQUEST_TOOLS_FILE).write_text("".join(json.dumps(line) + "\n" for line in lines))
    agent = PiPackageAgent(logs_dir=logs, model_name=MODEL, agent_source="/does/not/matter")
    with contextlib.suppress(Exception):
        agent.populate_context_post_run(AgentContext())
    (logs / REQUEST_TOOLS_FILE).unlink()
    written = json.loads((logs / "trajectory.json").read_text())
    ours = [
        (step.get("extra") or {}).get("studio") or {}
        for step in written["steps"]
        if step.get("source") == "agent"
    ]
    out: list[str] = []
    got = [(o.get("request_tool_format"), o.get("request_tools")) for o in ours]
    if got != [("native", ["bash"]), ("native", ["bash", "grep"]), (None, None)]:
        out.append(f"스텝별 이름이 다르다: {got!r}")
    if written["agent"].get("tool_definitions") != [bash]:
        out.append(f"세션 정의가 다르다: {written['agent'].get('tool_definitions')!r}")
    if [o.get("tool_definitions") for o in ours] != [None, [bash, grep], None]:
        out.append(f"바뀐 정의가 바뀐 첫 스텝에만 있지 않다: {ours!r}")
    return out


def _check_call_ends(logs: Path) -> list[str]:
    """The llm span's end is the time of that response's line in the session file. Without it, up to
    the next response's start, since `message_end` in `pi.txt` has no wall clock."""
    events = [
        {"type": "message_end", "message": {"role": "assistant", "timestamp": ts, "content": []}}
        for ts in (1_000_000, 1_010_000, 1_020_000)
    ]
    (logs / "pi.txt").write_text("".join(json.dumps(e) + "\n" for e in events))
    sessions = logs / "pi" / "sessions"
    sessions.mkdir(parents=True)
    rows = [
        {
            "type": "message",
            "timestamp": "1970-01-01T00:16:43.500Z",
            "message": {"role": "assistant", "timestamp": 1_000_000},
        },
        {
            "type": "message",
            "timestamp": "1970-01-01T00:16:51Z",
            "message": {"role": "assistant", "timestamp": 1_010_000},
        },
    ]
    (sessions / "s.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows))
    agent = PiPackageAgent(logs_dir=logs, model_name=MODEL, agent_source="/does/not/matter")
    with contextlib.suppress(Exception):
        agent.populate_context_post_run(AgentContext())
    shutil.rmtree(logs / "pi")
    written = json.loads((logs / "trajectory.json").read_text())
    got = [
        (row["start"], row["end"])
        for row in spans.from_atif(written, "0" * 32, floor=0.0)
        if row["type"] == "llm"
    ]
    # The last response has no session line, so it has zero width.
    if got != [(1000.0, 1003.5), (1010.0, 1011.0), (1020.0, 1020.0)]:
        return [f"llm span 의 끝이 세션 줄 시각이 아니다: {got!r}"]
    # When two responses share a start time, the earlier one in line order takes the earlier end
    # (`spans._take`).
    twins = [
        {"type": "message_end", "message": {"role": "assistant", "timestamp": 5000, "content": []}}
    ] * 2
    built = atif_dump.from_pi(twins, "pi", ends={5000: [6.0, 7.0]}) or {}
    ends = [
        ((step.get("extra") or {}).get("studio") or {}).get("end")
        for step in built.get("steps", [])
        if step.get("source") == "agent"
    ]
    if ends != [6.0, 7.0]:
        return [f"같은 시작 시각의 응답이 끝을 줄 순서대로 나눠 갖지 않는다: {ends!r}"]
    # Tools run after the reply arrives: they start at the reply's end when known, else at its time.
    called = [
        {
            "type": "message_end",
            "message": {
                "role": "assistant",
                "timestamp": 10_000,
                "content": [{"type": "toolCall", "id": "c1", "name": "bash", "arguments": {}}],
            },
        },
        {
            "type": "message_end",
            "message": {"role": "toolResult", "toolCallId": "c1", "timestamp": 31_000},
        },
    ]
    for label, given, want in (
        ("끝을 알 때", {10_000: [30.0]}, [(30.0, 31.0)]),
        ("끝을 모를 때", None, [(10.0, 31.0)]),
        ("끝이 결과보다 늦을 때", {10_000: [32.0]}, [(31.0, 31.0)]),
        ("끝이 응답 시각보다 이를 때", {10_000: [9.0]}, [(10.0, 31.0)]),
    ):
        trajectory = atif_dump.from_pi(called, "pi", ends=given) or {}
        tools = [
            (row["start"], row["end"])
            for row in spans.from_atif(trajectory, "0" * 32, floor=0.0)
            if row["type"] == "tool"
        ]
        if tools != want:
            return [f"{label} 툴 span 의 시작이 {want!r} 가 아니다: {tools!r}"]
    return []


def _check_request_messages_extension() -> list[str]:
    """Whether the recording extension carries only new messages per call plus compacted ones with
    `firstKeptEntryId`, and the adapter restores the sent messages from them."""
    node = shutil.which("node")
    if node is None:
        print("SKIP: node 가 없어 기록 확장을 돌리지 못했다")
        return []
    system = {"role": "system", "content": "s"}
    user = {"role": "user", "content": "task"}
    reply = {"role": "assistant", "content": "r"}
    summary = {"role": "user", "content": "summary of before"}

    def request(messages: list) -> list:
        return ["before_provider_request", {"payload": {"tools": [], "messages": messages}}]

    def answered(timestamp: int) -> list:
        return ["message_end", {"message": {"role": "assistant", "timestamp": timestamp}}]

    summarized = [
        {"role": "user", "content": [{"type": "text", "text": "task"}]},
        {
            "role": "assistant",
            "content": [
                {"type": "thinking", "thinking": "t"},
                {"type": "toolCall", "id": "c1", "name": "bash", "arguments": {"c": "ls"}},
            ],
        },
        {"role": "toolResult", "toolCallId": "c1", "content": [{"type": "text", "text": "a"}]},
    ]
    compact = [
        "session_before_compact",
        {"preparation": {"firstKeptEntryId": "k1", "messagesToSummarize": summarized}},
    ]
    script = [
        request([system, user]),
        answered(1_000_000),
        request([system, user, reply]),
        answered(1_020_000),
        compact,
        request([system, summary]),
        answered(1_040_000),
    ]
    with tempfile.TemporaryDirectory() as tmp:
        output = Path(tmp) / REQUEST_TOOLS_FILE
        source = (REQUEST_TOOLS_PACKAGE / "index.js").read_text(encoding="utf-8")
        place = f'const OUTPUT = "/logs/agent/{REQUEST_TOOLS_FILE}";'
        module = Path(tmp) / "index.mjs"
        module.write_text(source.replace(place, f"const OUTPUT = {json.dumps(str(output))};"))
        shutil.copy(REQUEST_MESSAGES, Path(tmp) / "messages.mjs")
        driver = Path(tmp) / "driver.mjs"
        driver.write_text(_EXTENSION_DRIVER)
        ran = subprocess.run(
            [node, str(driver), module.as_uri(), json.dumps(script)],
            capture_output=True,
            text=True,
            check=False,
        )
        if ran.returncode != 0:
            return [f"기록 확장이 node 에서 실패했다: {ran.stderr[-2000:]}"]
        lines = [json.loads(line) for line in output.read_text().splitlines()]
    out: list[str] = []
    shaped = [
        {"role": "user", "content": "task"},
        {
            "role": "assistant",
            "reasoning": "t",
            "tool_calls": [{"id": "c1", "function": {"name": "bash", "arguments": '{"c":"ls"}'}}],
        },
        {"role": "tool", "tool_call_id": "c1", "content": "a"},
    ]
    sent = [
        (line.get("compaction"), line.get("input"), line.get("input_continues")) for line in lines
    ]
    if sent != [
        (None, [system, user], False),
        (None, [reply], True),
        ("k1", shaped, False),
        (None, [system, summary], False),
    ]:
        out.append(f"기록 확장의 messages 줄이 다르다: {sent!r}")

    events = [
        {"type": "message_end", "message": {"role": "assistant", "timestamp": ts, "content": []}}
        for ts in (1_000_000, 1_020_000, 1_040_000)
    ]
    rows = [
        {
            "type": "compaction",
            "timestamp": "1970-01-01T00:17:10Z",
            "summary": "S",
            "firstKeptEntryId": "k1",
        },
    ]
    built = atif_dump.from_pi(
        events, "pi", requests=lines, summaries=atif_dump.session_summaries(rows, lines)
    ) or {"steps": []}
    rows_ = [r for r in spans.from_atif(built, "0" * 32, floor=0.0) if r["type"] == "llm"]
    whole: dict = {}
    got = []
    for row in rows_:
        part = json.loads(row["input"]) if row["input"] else None
        prefix = json.loads(row["attrs"]).get(spans.INPUT_PREFIX_SPAN_ID)
        if part is not None and prefix is not None:
            part = None if whole.get(prefix) is None else whole[prefix] + part
        whole[row["span_id"]] = part
        got.append(part)
    want = [[system, user], [system, user, reply], shaped, [system, summary]]
    if got != want:
        out.append(f"응답과 요약 스텝에서 이은 messages 가 다르다: {got!r}")
    return out


def _check_session_summaries(logs: Path) -> list[str]:
    """Whether compaction and branch summary entries in the session file become llm steps between
    responses, placed by their line time; they are not in `pi.txt`."""
    events = [
        {"type": "message_end", "message": {"role": "assistant", "timestamp": ts, "content": []}}
        for ts in (1_000_000, 1_020_000, 1_040_000)
    ]
    (logs / "pi.txt").write_text("".join(json.dumps(e) + "\n" for e in events))
    sessions = logs / "pi" / "sessions"
    sessions.mkdir(parents=True)
    usage = {"input": 100, "output": 10, "cacheRead": 20, "cacheWrite": 0, "cost": {"total": 0}}
    hooked = {"summary": "H", "fromHook": True}
    rows = [
        {"type": "model_change", "provider": "litellm", "modelId": "m1"},
        {"type": "compaction", "timestamp": "1970-01-01T00:16:50Z", "summary": "S", "usage": usage},
        {"type": "compaction", "timestamp": "1970-01-01T00:16:55Z", **hooked},
        {"type": "model_change", "provider": "litellm", "modelId": "m2"},
        {"type": "branch_summary", "timestamp": "1970-01-01T00:17:10Z", "summary": "B"},
    ]
    (sessions / "s.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows))
    agent = PiPackageAgent(logs_dir=logs, model_name=MODEL, agent_source="/does/not/matter")
    with contextlib.suppress(Exception):
        agent.populate_context_post_run(AgentContext())
    shutil.rmtree(logs / "pi")
    written = json.loads((logs / "trajectory.json").read_text())
    steps = [step for step in written["steps"] if step.get("source") == "agent"]
    out: list[str] = []
    got = [(step["message"], step.get("model_name")) for step in steps]
    want = [("", None), ("S", "m1"), ("", None), ("B", "m2"), ("", None)]
    if got != want:
        out.append(f"요약 스텝이 끝 시각 순서로 응답 사이에 들지 않았다: {got!r}")
    if steps[1].get("metrics") != {
        "prompt_tokens": 120,
        "completion_tokens": 10,
        "cached_tokens": 20,
        "cost_usd": 0,
        "extra": {"cache_write_input_tokens": 0},
    }:
        metrics = steps[1].get("metrics")
        out.append(f"요약 스텝의 토큰이 응답 스텝과 같은 규칙이 아니다: {metrics!r}")
    windows = [
        (row["start"], row["end"])
        for row in spans.from_atif(written, "0" * 32, floor=0.0)
        if row["type"] == "llm"
    ]
    # A summary has an unknown start, so it has zero width at its end.
    want_windows = [(1000.0, 1020.0), (1010.0, 1010.0), (1020.0, 1040.0), (1030.0, 1030.0)]
    if windows != [*want_windows, (1040.0, 1040.0)]:
        out.append(f"요약 span 의 창이 끝의 폭 0 이 아니거나 응답 창이 바뀌었다: {windows!r}")
    # Without a readable time it goes last rather than losing its tokens. Upstream raises on this
    # line, so the adapter is bypassed.
    unread = atif_dump.session_summaries([{"type": "compaction", "timestamp": "?", "summary": "N"}])
    built = atif_dump.from_pi(events[:1], "pi", summaries=unread) or {}
    if [step.get("message") for step in built.get("steps", [])] != ["", "N"]:
        out.append(f"시각을 모르는 요약이 마지막 응답 뒤에 남지 않았다: {built.get('steps')!r}")
    return out


def _check_compactions(root: Path) -> list[str]:
    """Whether the number of `compaction` entries goes to `metadata.summarization_count`, which
    Studio reads as compactions. Without a session file the field is absent, not 0."""
    out: list[str] = []
    logs = root / "compactions"
    sessions = logs / "pi" / "sessions"
    sessions.mkdir(parents=True)
    event = {"type": "message_end", "message": {"role": "assistant", "timestamp": 1, "content": []}}
    (logs / "pi.txt").write_text(json.dumps(event) + "\n")
    hooked = {"summary": "H", "fromHook": True}
    rows = [
        {"type": "compaction", "timestamp": "1970-01-01T00:00:02Z", "summary": "S"},
        {"type": "compaction", "timestamp": "1970-01-01T00:00:03Z", **hooked},
        {"type": "branch_summary", "timestamp": "1970-01-01T00:00:04Z", "summary": "B"},
    ]
    (sessions / "s.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows))
    (sessions / "t.jsonl").write_text(json.dumps(rows[0]) + "\n")
    context = AgentContext()
    PiPackageAgent(logs_dir=logs, model_name=MODEL, agent_source="/x").populate_context_post_run(
        context
    )
    if context.metadata != {"summarization_count": 3}:
        out.append(f"세션 파일들의 compaction 수가 metadata 에 적히지 않았다: {context.metadata!r}")
    result = json.dumps({"agent_result": context.model_dump(mode="json")})
    counters = parse_trial_counters(result)
    if counters.compactions != 3:
        out.append(f"Studio 가 적힌 수를 compactions 로 읽지 못한다: {counters}")

    shutil.rmtree(logs / "pi")
    context = AgentContext()
    PiPackageAgent(logs_dir=logs, model_name=MODEL, agent_source="/x").populate_context_post_run(
        context
    )
    if context.metadata:
        out.append(f"세션 파일이 없는데 compaction 수를 적었다: {context.metadata!r}")
    return out


def _check_halt_depth(logs: Path) -> list[str]:
    """Whether upstream's run command starts `pi` as a child of the shell, the basis for cleanup
    depth 1. A launcher in between would silently put `pi` out of reach."""
    captured: list[str] = []

    class _RunEnv:
        default_user = "root"

        async def exec(self, command=None, **_kw):
            captured.append(command or "")
            return ExecResult(stdout="", return_code=0)

    agent = PiPackageAgent(logs_dir=logs, model_name=MODEL, agent_source="/does/not/matter")
    agent._agent_root = str(DEFAULT_AGENT_DIR)
    key = "ANTHROPIC_API_KEY"
    had_key = os.environ.get(key)
    os.environ.setdefault(key, "not-a-real-key")
    try:
        asyncio.run(agent.run(instruction="x", environment=_RunEnv(), context=AgentContext()))
    except Exception as exc:  # noqa: BLE001 - record what blocked it as is
        return [f"상류 run 을 돌리지 못했다: {type(exc).__name__}: {exc}"]
    finally:
        if had_key is None:
            os.environ.pop(key, None)

    if not captured:
        return ["상류 run 이 아무 명령도 보내지 않았다"]
    if agent.HALT_TREE_DEPTH != 1:
        return [f"이 시험은 깊이 1 을 전제한다. 지금 값: {agent.HALT_TREE_DEPTH}"]

    # Drops the lines `marked_command` wraps around upstream's command.
    body = [line for line in captured[-1].splitlines()[1:] if line]
    body = [line for line in body if not line.startswith(("__studio_status=", "exit $"))]
    head = body[-1].split("|")[0]
    # Sourcing nvm creates no process, and pipeline sections after `mkdir -p ... &&` are still
    # children of the shell.
    head = head.split(";")[-1].split("&&")[-1].strip()
    if not head.startswith("pi "):
        return [f"상류 명령의 첫 구간이 pi 직접 호출이 아니다: {head!r}"]
    return []


def main() -> int:
    failures: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        source = root / "pi-package"
        source.mkdir()
        (source / "package.json").write_text(json.dumps({"name": "x"}))
        logs = root / "logs"
        logs.mkdir()

        installed = _installed(str(source), logs)
        failures.extend(_check_order(installed))
        failures.extend(_check_request_tools_order(installed))
        failures.extend(_check_request_tools_extension())
        failures.extend(_check_ownership(installed, "npm install --prefix"))
        failures.extend(_check_ref_pinning(root / "origin", logs))
        home = root / "home"
        home.mkdir()
        failures.extend(_check_models_json(str(source), logs, home))
        failures.extend(_check_models_json_limits(str(source), logs, home))
        failures.extend(_check_models_json_cost(str(source), logs, home))
        failures.extend(_check_models_json_reasoning(str(source), logs, home))
        failures.extend(_check_mcp_config_dir(str(source), logs, home))
        failures.extend(_check_unprefixed_model(str(source), logs))
        failures.extend(_check_preflight())
        failures.extend(_check_official_key(logs))
        failures.extend(_check_gateway_key_stays_pi(logs))
        failures.extend(_check_upstream_untouched(logs))
        failures.extend(_check_dash_instruction(logs))
        failures.extend(_check_atif_survives_upstream_failure(logs))
        failures.extend(_check_halt_depth(logs))
        failures.extend(_check_request_tools_atif(logs))
        failures.extend(_check_call_ends(logs))
        failures.extend(_check_session_summaries(logs))
        failures.extend(_check_compactions(root))
    failures.extend(_check_request_messages_extension())

    for line in failures:
        print(f"FAIL: {line}")
    if failures:
        return 1
    # Items skipped for lack of node are not reported as checked.
    lines = "기록 확장의 줄, " if shutil.which("node") else ""
    print(
        "OK: pi 설치 우선, 소유자 이전, 의존 설치 후 등록, 커밋 고정, "
        "게이트웨이 models.json 의 한도와 단가, MCP 과제의 설정 폴더, studio kwargs 의 preflight, "
        "공식 endpoint 키, "
        "접두사 없는 이름, "
        "상류 usage·run 유지, - 로 시작하는 지시문 앞의 --, 상류 실패에도 ATIF, 정리 깊이의 근거, "
        f"기록 확장의 등록 순서와 실패 허용과 이미지 적재, {lines}그 줄의 ATIF 옮기기, "
        "세션 줄 시각의 호출 끝, 세션 파일의 요약 호출, compaction 수"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
