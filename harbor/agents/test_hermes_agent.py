#!/usr/bin/env python3
"""Offline regression tests for HermesAgent's install and destination.

Upstream `Hermes.install` and `Hermes.run` run as is and their commands are checked, so a change
in the `--model` and `--provider` pieces upstream fails here. The request tools samples are hermes
v2026.9.24 trials run locally in docker.

SKIP (exit 0) when harbor is not installed.
Run: python3 agents/test_hermes_agent.py
"""

import asyncio
import itertools
import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    import harbor  # noqa: F401
except ImportError as exc:  # pragma: no cover - harbor not installed in the dev environment
    print(f"SKIP: harbor 가 없습니다 ({exc})")
    sys.exit(0)

import spans  # noqa: E402
import yaml
from harbor.agents.factory import AgentFactory
from harbor.agents.installed.hermes import Hermes
from harbor.environments.base import ExecResult
from harbor.models.agent.context import AgentContext
from harbor.models.trajectories import Trajectory
from harbor.models.trial.config import AgentConfig

from agents import hermes_agent  # noqa: E402
from agents.hermes_agent import (
    AGENT_LOG_FILE,
    BASE_URL_ENV,
    EXPORT_TIMEOUT_SEC,
    KEY_ENV,
    REQUEST_TOOLS_DIR,
    REQUEST_TOOLS_FILE,
    REQUEST_TOOLS_HOME,
    REQUEST_TOOLS_NAME,
    REQUEST_TOOLS_PLUGIN,
    HermesAgent,
)
from studio.providers.llm.openai_compatible import ModelLimits
from studio.services import model_limits
from studio.services.runs import RUNTIMES, _agent_kwargs

# A trimmed v2026.9.24 `hermes sessions export` line: no message usage, totals in the head.
SESSION_EXPORT = {
    "source": "oneshot",
    "input_tokens": 100,
    "output_tokens": 20,
    "cache_read_tokens": 1000,
    "cache_write_tokens": 5,
    "messages": [
        {"role": "user", "content": "fix it"},
        {"role": "assistant", "content": "done", "finish_reason": "stop"},
    ],
}

VERSION = "v2026.9.24"
BASE_URL = "https://gateway.invalid/v1"


class _StubEnv:
    """Mimics only what the adapter calls and records exec commands."""

    default_user = "root"

    def __init__(self) -> None:
        self.commands: list[str] = []
        self.timeouts: dict[str, int | None] = {}
        # Env received per command and uploaded directories (upload location → source).
        self.envs: dict[str, dict[str, str]] = {}
        self.uploaded_dirs: dict[str, Path] = {}

    async def exec(self, command=None, env=None, timeout_sec=None, **_kw):
        self.commands.append(command or "")
        self.timeouts[command or ""] = timeout_sec
        self.envs[command or ""] = dict(env or {})
        return ExecResult(stdout="", return_code=0)

    async def upload_dir(self, source_dir, target_dir):
        self.uploaded_dirs[str(target_dir)] = Path(source_dir)


STUB_ENVS: list[_StubEnv] = []


def _ran(environ: dict[str, str], **kwargs) -> list[str]:
    """Runs upstream `install` and `run` with the key and address kept in the Job pod env."""
    with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, environ, clear=False):
        if BASE_URL_ENV not in environ:
            os.environ.pop(BASE_URL_ENV, None)
        agent = HermesAgent(
            logs_dir=Path(tmp), model_name="openai/z-ai/glm-5.2", version=VERSION, **kwargs
        )
        env = _StubEnv()
        STUB_ENVS.append(env)
        asyncio.run(agent.install(env))
        asyncio.run(agent.run("fix it", env, AgentContext()))
    return env.commands


def _config(commands: list[str]) -> dict:
    """The contents of the config.yaml `run` wrote."""
    written = next(c for c in commands if "config.yaml << 'EOF'" in c)
    return yaml.safe_load(written.split("<< 'EOF'\n", 1)[1].rsplit("EOF", 1)[0])


def _chat(commands: list[str]) -> str:
    return next(c for c in commands if "hermes --yolo chat" in c)


# Upstream makes no step for the second assistant message, which has neither text nor tool calls.
PER_CALL_SESSION = {
    "id": "20260929_122952_5119d2",
    "source": "oneshot",
    "input_tokens": 30,
    "output_tokens": 12,
    "cache_read_tokens": 300,
    "cache_write_tokens": 8,
    "messages": [
        {"role": "user", "content": "fix it"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": "c1", "function": {"name": "terminal", "arguments": '{"command": "ls"}'}}
            ],
        },
        {"role": "tool", "tool_call_id": "c1", "content": "a.txt"},
        {"role": "assistant", "content": ""},
        {"role": "assistant", "content": "DONE"},
    ],
}

# The shape of v2026.9.24 `agent.log`. Lines of other sessions are filtered.
PER_CALL_LOG = "\n".join(
    [
        "2026-09-29 12:30:18,141 INFO [20260929_122952_5119d2] agent.conversation_loop: "
        "API call #1: model=m provider=custom in=100 out=5 total=105 latency=3.1s id=gen-1",
        "2026-09-29 12:30:18,500 INFO [other_session] agent.conversation_loop: "
        "API call #1: model=m provider=custom in=999 out=9 total=1008 latency=1.0s id=gen-x",
        "2026-09-29 12:30:19,457 INFO [20260929_122952_5119d2] agent.conversation_loop: "
        "API call #2: model=m provider=custom in=110 out=3 total=113 latency=1.2s "
        "cache=100/110 (91%) id=gen-2",
        "2026-09-29 12:30:20,457 INFO [20260929_122952_5119d2] agent.conversation_loop: "
        "API call #3: model=m provider=custom in=220 out=4 total=224 latency=1.2s "
        "cache=200/220 (91%) write=8 id=gen-3",
    ]
)


CONTEXTS: list[AgentContext] = []


def _converted(session: dict, log: str | None) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / "hermes-session.jsonl").write_text(json.dumps(session) + "\n")
        if log is not None:
            (Path(tmp) / AGENT_LOG_FILE).write_text(log)
        agent = HermesAgent(logs_dir=Path(tmp), model_name="openai/z-ai/glm-5.2", version=VERSION)
        context = AgentContext()
        CONTEXTS.append(context)
        agent.populate_context_post_run(context)
        return json.loads((Path(tmp) / "trajectory.json").read_text())


def _per_call_usage() -> list[str]:
    failures = []
    steps = [
        s for s in _converted(PER_CALL_SESSION, PER_CALL_LOG)["steps"] if s["source"] == "agent"
    ]
    got = [
        (m.get("prompt_tokens"), m.get("completion_tokens"), m.get("cached_tokens"))
        for m in (s.get("metrics") or {} for s in steps)
    ]
    # The first step is call 1; the second step is the sum of the stepless call 2 and call 3.
    if got != [(100, 5, None), (330, 7, 300)]:
        failures.append(f"호출마다 토큰을 step 에 붙이지 않는다: {got}")
    # `in` includes cache writes, so span cost subtracts them from the input share.
    written = [((s.get("metrics") or {}).get("extra") or {}) for s in steps]
    if written != [{}, {"cache_creation_input_tokens": 8}]:
        failures.append(f"캐시 쓰기를 `cache_creation_input_tokens` 로 적지 않는다: {written}")
    # Upstream moves only input and output, so cache tokens must be filled here.
    reported = (
        CONTEXTS[-1].n_input_tokens,
        CONTEXTS[-1].n_output_tokens,
        CONTEXTS[-1].n_cache_tokens,
    )
    if reported != (430, 12, 300):
        failures.append(f"호출 합계를 실행 토큰으로 옮기지 않는다: {reported}")

    mismatched = {**PER_CALL_SESSION, "cache_read_tokens": 1}
    steps = [s for s in _converted(mismatched, PER_CALL_LOG)["steps"] if s["source"] == "agent"]
    if any(s.get("metrics") for s in steps):
        failures.append("캐시 합이 세션과 어긋나는데 step 에 토큰을 붙인다")
    mismatched = {**PER_CALL_SESSION, "cache_write_tokens": 1}
    steps = [s for s in _converted(mismatched, PER_CALL_LOG)["steps"] if s["source"] == "agent"]
    if any(s.get("metrics") for s in steps):
        failures.append("캐시 쓰기 합이 세션과 어긋나는데 step 에 토큰을 붙인다")
    return failures


def _per_call_reasoning() -> list[str]:
    failures = []
    # The stepless second call's reasoning does not go onto the next step, even without `agent.log`.
    messages = [dict(m) for m in PER_CALL_SESSION["messages"]]
    replies = [m for m in messages if m["role"] == "assistant"]
    for reply, thought in zip(replies, ["look first", "no step", "answer now"], strict=True):
        reply["reasoning_content"] = thought
    session = {**PER_CALL_SESSION, "messages": messages}
    trajectory = _converted(session, None)
    got = [s.get("reasoning_content") for s in trajectory["steps"] if s["source"] == "agent"]
    if got != ["look first", "answer now"]:
        failures.append(f"메시지의 추론을 그 step 에 싣지 않는다: {got!r}")
    shown = [
        output.get("reasoning") if isinstance(output, dict) else None
        for row in spans.from_atif(trajectory, "0" * 32, floor=0.0)
        if row["type"] == "llm"
        for output in [json.loads(row["output"] or "null")]
    ]
    if shown != got:
        failures.append(f"llm span 출력에 추론이 없다: {shown!r}")

    # If upstream builds steps by another rule and the counts disagree, none is carried.
    upstream = Hermes._convert_hermes_session_to_atif

    def dropped(self, jsonl_text, session_id):
        trajectory = upstream(self, jsonl_text, session_id)
        trajectory.steps = trajectory.steps[:-1]
        return trajectory

    with mock.patch.object(Hermes, "_convert_hermes_session_to_atif", dropped):
        steps = _converted(session, None)["steps"]
    if any(s.get("reasoning_content") for s in steps):
        failures.append("step 수가 어긋나는데 추론을 싣는다")
    return failures


SAMPLE = Path(__file__).resolve().parent.parent / "samples" / "hermes" / "agent"


def _plain_first_success(logs_dir: Path) -> None:
    """Changes the content of the first tool result with exit code 0 in the sample session to
    non-JSON text."""
    path = logs_dir / "hermes-session.jsonl"
    session = json.loads(path.read_text(encoding="utf-8"))
    message = next(
        m
        for m in session["messages"]
        if m.get("role") == "tool" and '"exit_code": 0' in (m.get("content") or "")
    )
    message["content"] = "plain text"
    path.write_text(json.dumps(session) + "\n", encoding="utf-8")


def _tool_oks(edit=None) -> tuple[Counter, AgentContext]:
    """The distribution of `ok` on tool spans built by passing the sample through the adapter's
    post-run processing, and the context at that time."""
    with tempfile.TemporaryDirectory() as tmp:
        shutil.copytree(SAMPLE, tmp, dirs_exist_ok=True)
        if edit is not None:
            edit(Path(tmp))
        context = AgentContext()
        agent = HermesAgent(logs_dir=Path(tmp), model_name="openai/z-ai/glm-5.2", version=VERSION)
        agent.populate_context_post_run(context)
        trajectory = json.loads((Path(tmp) / spans.TRAJECTORY_FILE).read_text(encoding="utf-8"))
    rows = spans.from_atif(trajectory, "0" * 32, floor=0.0)
    return Counter((row["name"], row["ok"]) for row in rows if row["type"] == "tool"), context


def _fill_tokens(self, context: AgentContext) -> None:
    context.n_input_tokens = 123


def _tool_ok() -> list[str]:
    failures = []
    # terminal 18 (16 with 0, one each with 2 and 124), execute_code 2 (0, 1); read_file 2 and
    # write_file 4 have no exit code.
    sample = Counter({("terminal", True): 16, ("terminal", False): 2})
    sample += Counter({("execute_code", True): 1, ("execute_code", False): 1})
    sample += Counter({("read_file", None): 2, ("write_file", None): 4})
    plain = sample - Counter({("terminal", True): 1}) + Counter({("terminal", None): 1})
    for label, edit, expected in (
        ("샘플", None, sample),
        ("JSON 이 아닌 결과", _plain_first_success, plain),
    ):
        oks, _ = _tool_oks(edit)
        if oks != expected:
            failures.append(f"{label}의 tool span ok 분포가 {dict(oks)!r} 다 ({dict(expected)!r})")
    with (
        mock.patch.object(Hermes, "populate_context_post_run", _fill_tokens),
        mock.patch.object(hermes_agent, "_oks", side_effect=ValueError("boom")),
    ):
        _, context = _tool_oks()
    if context.n_input_tokens != 123:
        failures.append(f"보정이 실패하면 상류의 토큰이 {context.n_input_tokens!r} 로 바뀐다")
    return failures


def _request_tools_install() -> list[str]:
    """Whether the plugin is uploaded, enabled in the settings, its name equals the manifest, and
    the file name the plugin writes equals the name the adapter reads."""
    failures = []
    commands = _ran({KEY_ENV: "sk-not-a-real-key", BASE_URL_ENV: BASE_URL})
    env = STUB_ENVS[-1]
    if env.uploaded_dirs.get(REQUEST_TOOLS_DIR) != REQUEST_TOOLS_PLUGIN:
        failures.append(f"기록 플러그인을 올리지 않는다: {env.uploaded_dirs!r}")
    placed = [c for c in commands if REQUEST_TOOLS_HOME in c]
    if not placed or REQUEST_TOOLS_DIR not in placed[0] or "|| echo" not in placed[0]:
        failures.append(f"기록 플러그인을 실패를 넘기며 두지 않는다: {placed!r}")
    else:
        failures.extend(_placed_files(placed[0]))
    # A mismatch would only leave the trace's tools silently empty.
    from agents import hermes_request_tools as plugin

    if f"/logs/agent/{REQUEST_TOOLS_FILE}" != plugin.OUTPUT:
        failures.append(
            f"플러그인이 {plugin.OUTPUT!r} 에 쓰는데 어댑터는 {REQUEST_TOOLS_FILE!r} 를 읽는다"
        )
    manifest = yaml.safe_load((REQUEST_TOOLS_PLUGIN / "plugin.yaml").read_text(encoding="utf-8"))
    if (
        not REQUEST_TOOLS_HOME.endswith(f"/{manifest.get('name')}")
        or manifest.get("name") != REQUEST_TOOLS_NAME
    ):
        failures.append(f"플러그인 이름과 두는 자리가 어긋난다: {manifest!r}")
    for label, ran in (("게이트웨이", commands), ("공식 endpoint", _ran({KEY_ENV: "sk-x"}))):
        if (_config(ran).get("plugins") or {}).get("enabled") != [REQUEST_TOOLS_NAME]:
            failures.append(f"{label} 설정에서 기록 플러그인을 켜지 않는다: {_config(ran)!r}")
    # Even if upstream writes `plugins.enabled`, the name is added without erasing that list.
    upstream = Hermes._build_config_yaml
    with mock.patch.object(
        Hermes,
        "_build_config_yaml",
        staticmethod(
            lambda model, *args, **kwargs: yaml.dump(
                {**yaml.safe_load(upstream(model, *args, **kwargs)), "plugins": {"enabled": ["x"]}}
            )
        ),
    ):
        merged = _config(_ran({KEY_ENV: "sk-x"}))
    if (merged.get("plugins") or {}).get("enabled") != ["x", REQUEST_TOOLS_NAME]:
        failures.append(f"상류 설정의 plugins.enabled 를 지운다: {merged.get('plugins')!r}")
    chat_env = env.envs.get(_chat(commands)) or {}
    # Upstream `Hermes.run` sets `HERMES_HOME` to the literal `/tmp/hermes`.
    home = chat_env.get("HERMES_HOME")
    if not home or not REQUEST_TOOLS_HOME.startswith(f"{home}/plugins/"):
        failures.append(f"플러그인 자리가 hermes chat 의 HERMES_HOME({home!r}) 아래가 아니다")
    dockerfile = (Path(__file__).resolve().parent.parent / "Dockerfile").read_text()
    if (
        "COPY agents/hermes_request_tools /opt/adapter/agents/hermes_request_tools"
        not in dockerfile
    ):
        failures.append("이미지에 기록 플러그인 디렉터리를 싣지 않는다")
    return failures


def _placed_files(command: str) -> list[str]:
    """Runs the placing command in a shell and checks `plugin.yaml` and `__init__.py` land directly
    under the plugin location, where hermes finds the manifest."""
    line = next(c for c in command.splitlines() if REQUEST_TOOLS_HOME in c)
    with tempfile.TemporaryDirectory() as tmp:
        source = Path(tmp) / "uploaded"
        shutil.copytree(REQUEST_TOOLS_PLUGIN, source, ignore=shutil.ignore_patterns("__pycache__"))
        target = Path(tmp) / "plugins" / REQUEST_TOOLS_NAME
        script = line.replace(REQUEST_TOOLS_DIR, str(source)).replace(
            REQUEST_TOOLS_HOME, str(target)
        )
        ran = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=False)
        found = sorted(path.name for path in target.iterdir()) if target.is_dir() else []
    if ran.returncode != 0 or not {"plugin.yaml", "__init__.py"} <= set(found):
        return [
            f"두는 명령이 플러그인 자리 바로 아래에 파일을 두지 않았다: {found!r} {ran.stderr!r}"
        ]
    return []


def _request_tools_plugin() -> list[str]:
    """Whether the plugin writes the last request's tools per successful call, carrying definitions
    only when they change per session."""
    from agents import hermes_request_tools as plugin

    terminal = {"type": "function", "function": {"name": "terminal", "parameters": {}}}
    todo = {"type": "function", "function": {"name": "todo", "parameters": {}}}
    hooks: dict[str, list] = {}

    class _Ctx:
        def register_hook(self, name, callback):
            hooks.setdefault(name, []).append(callback)

        def register_middleware(self, kind, callback):
            hooks.setdefault(kind, []).append(callback)

    failures = []
    with tempfile.TemporaryDirectory() as tmp:
        output = Path(tmp) / REQUEST_TOOLS_FILE
        with (
            mock.patch.object(plugin, "OUTPUT", str(output)),
            mock.patch.object(plugin, "_sent", {}),
            mock.patch.object(plugin, "_written", {}),
            # A clock advancing 1 second per call. The first call's first attempt is 100-101 and its
            # retry 102-103.
            mock.patch.object(plugin, "time", SimpleNamespace(time=itertools.count(100).__next__)),
        ):
            plugin.register(_Ctx())

            def call(name, session, n):
                returned = [h(session_id=session, api_call_count=n, extra=1) for h in hooks[name]]
                if returned != [None]:
                    failures.append(f"{name} 훅이 값을 돌려준다")

            def execute(session, n, request, response_id=None):
                # As hermes's `_run_execution_chain` calls it.
                kept = json.dumps(request)
                passed = []
                response = object() if response_id is None else SimpleNamespace(id=response_id)

                def next_call(*args):
                    passed.append(args)
                    return response

                returned = [
                    h(request=request, next_call=next_call, session_id=session, api_call_count=n)
                    for h in hooks["llm_execution"]
                ]
                if returned != [response] or passed != [()] or kept != json.dumps(request):
                    failures.append(
                        "실행 middleware 가 요청을 바꾸거나 응답을 그대로 넘기지 않는다"
                    )

            def body(*tools):
                return {"model": "m", "tools": list(tools)}

            execute("s1", 1, body(terminal), "chatcmpl-first")
            # A retry of the same call. What remains is the last request and its response's id.
            execute("s1", 1, body(terminal, todo), "chatcmpl-retry")
            call("post_api_request", "s1", 1)
            # An empty string id is not written.
            execute("s1", 2, body(terminal, todo), "")
            call("post_api_request", "s1", 2)
            # Another session counts definitions separately.
            execute("s2", 1, body(terminal, todo))
            call("post_api_request", "s2", 1)
            # Without a tools key, no tools were sent.
            execute("s1", 3, {"model": "m"})
            call("post_api_request", "s1", 3)
            # Non-dict requests and requests without a response are not written.
            execute("s1", 4, None)
            call("post_api_request", "s1", 4)
            execute("s1", 5, body(terminal))
            call("post_api_request", "s1", 6)
            # A failed write raises no exception, and that line's definitions are carried again on
            # the next line.
            with mock.patch.object(plugin, "OUTPUT", str(Path(tmp) / "missing" / "x.jsonl")):
                execute("s3", 1, body(todo))
                call("post_api_request", "s3", 1)
            execute("s3", 2, body(todo))
            call("post_api_request", "s3", 2)
            # Chat completions `function.name`, else the Responses shape's outer `name`.
            shapes = [
                {"type": "function", "name": "responses"},
                {"type": "function", "function": {"parameters": {}}, "name": "outer"},
                "not-a-dict",
            ]
            execute("s4", 1, body(*shapes))
            call("post_api_request", "s4", 1)
            # If tools is not an array the shape is unknown, so that call is not written.
            execute("s5", 1, {"tools": {"a": 1}})
            call("post_api_request", "s5", 1)
            # Two sessions requesting with the same number keep their own tools.
            execute("s6", 1, body(terminal))
            execute("s7", 1, body(todo))
            call("post_api_request", "s6", 1)
            call("post_api_request", "s7", 1)
        lines = [json.loads(line) for line in output.read_text().splitlines()]
    # Each line has its call's window, and a retried call has the window of its last attempt that
    # got a response.
    windows = [(line.pop("start", None), line.pop("end", None)) for line in lines]
    if windows[0] != (102, 103) or any(
        not (isinstance(a, int) and isinstance(b, int) and a < b) for a, b in windows
    ):
        failures.append(f"기록 플러그인의 호출 구간이 다르다: {windows!r}")
    expected = [
        {
            "session_id": "s1",
            "api_call_count": 1,
            "tools": ["terminal", "todo"],
            "response_id": "chatcmpl-retry",
            "definitions": [terminal, todo],
        },
        {"session_id": "s1", "api_call_count": 2, "tools": ["terminal", "todo"]},
        {
            "session_id": "s2",
            "api_call_count": 1,
            "tools": ["terminal", "todo"],
            "definitions": [terminal, todo],
        },
        {"session_id": "s1", "api_call_count": 3, "tools": [], "definitions": []},
        {"session_id": "s3", "api_call_count": 2, "tools": ["todo"], "definitions": [todo]},
        {
            "session_id": "s4",
            "api_call_count": 1,
            "tools": ["responses", "outer", None],
            "definitions": shapes,
        },
        {"session_id": "s6", "api_call_count": 1, "tools": ["terminal"], "definitions": [terminal]},
        {"session_id": "s7", "api_call_count": 1, "tools": ["todo"], "definitions": [todo]},
    ]
    if lines != expected:
        failures.append(f"기록 플러그인의 줄이 다르다: {lines!r}")
    return failures


REQUEST_TOOLS_SAMPLE = Path(__file__).resolve().parent / "request_tools_samples" / "hermes"


def _sample_trajectory(drop_line: bool = False) -> dict:
    """ATIF built by passing the sample through the adapter's post-run processing. With `drop_line`,
    one record line is removed."""
    with tempfile.TemporaryDirectory() as tmp:
        for name in ("hermes-session.jsonl", REQUEST_TOOLS_FILE):
            shutil.copy(REQUEST_TOOLS_SAMPLE / name, tmp)
        if drop_line:
            path = Path(tmp) / REQUEST_TOOLS_FILE
            path.write_text("".join(path.read_text().splitlines(keepends=True)[:-1]))
        agent = HermesAgent(logs_dir=Path(tmp), model_name="openai/z-ai/glm-5.2", version=VERSION)
        agent.populate_context_post_run(AgentContext())
        return json.loads((Path(tmp) / spans.TRAJECTORY_FILE).read_text(encoding="utf-8"))


def _step_names(trajectory: dict) -> list:
    return [
        ((step.get("extra") or {}).get("studio") or {}).get("request_tools")
        for step in trajectory["steps"]
        if isinstance(step, dict) and step.get("source") == "agent"
    ]


def _request_tools_two_sessions() -> list[str]:
    """Whether lines attach to their own session's steps with two exported sessions numbered from 1
    per session."""
    sessions = [
        {"id": sid, "messages": [{"role": "assistant", "content": f"{sid}-{n}"} for n in (1, 2)]}
        for sid in ("s1", "s2")
    ]
    # Alternating sessions must not carry definitions into each other.
    first = {"type": "function", "function": {"name": "s1"}}
    second = {"type": "function", "function": {"name": "s2"}}
    lines = [
        {"session_id": "s1", "api_call_count": 1, "tools": ["s1-1"], "definitions": [first]},
        {"session_id": "s2", "api_call_count": 1, "tools": ["s2-1"], "definitions": [second]},
        {"session_id": "s2", "api_call_count": 2, "tools": ["s2-2"]},
        {"session_id": "s1", "api_call_count": 2, "tools": ["s1-2"]},
    ]
    steps = [{"source": "agent", "message": f"{s['id']}-{n}"} for s in sessions for n in (1, 2)]
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        session_path = root / "hermes-session.jsonl"
        session_path.write_text("".join(json.dumps(s) + "\n" for s in sessions))
        lines_path = root / REQUEST_TOOLS_FILE
        lines_path.write_text("".join(json.dumps(line) + "\n" for line in lines))
        path = root / spans.TRAJECTORY_FILE
        path.write_text(json.dumps({"agent": {}, "steps": steps}))
        trajectory = hermes_agent._with_requests(path, session_path, lines_path) or {}
    got = _step_names(trajectory) if trajectory else None
    if got != [["s1-1"], ["s1-2"], ["s2-1"], ["s2-2"]]:
        return [f"세션 둘의 줄이 제 세션 스텝에 붙지 않는다: {got!r}"]
    changed = [
        ((step.get("extra") or {}).get("studio") or {}).get("tool_definitions")
        for step in trajectory["steps"]
    ]
    if trajectory["agent"].get("tool_definitions") != [first] or changed != [
        None,
        None,
        [second],
        None,
    ]:
        return [f"세션 둘의 정의가 다른 세션 스텝으로 넘어갔다: {changed!r}"]
    return []


def _request_tools_skipped_message() -> list[str]:
    """Whether lines of assistant messages without a step are dropped, lines within a session are
    matched in number order, and lines with non-integer numbers are filtered."""
    messages = [
        {"role": "assistant", "content": "one"},
        {"role": "assistant", "content": ""},
        {"role": "assistant", "content": "three"},
    ]
    lines = [
        {"session_id": "s1", "api_call_count": 3, "tools": ["call-3"]},
        {"session_id": "s1", "api_call_count": 1, "tools": ["call-1"]},
        {"session_id": "s1", "api_call_count": "2", "tools": ["not-a-number"]},
        {"session_id": "s1", "api_call_count": 2, "tools": ["call-2"]},
    ]
    steps = [{"source": "agent", "message": "one"}, {"source": "agent", "message": "three"}]
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        session_path = root / "hermes-session.jsonl"
        session_path.write_text(json.dumps({"id": "s1", "messages": messages}) + "\n")
        lines_path = root / REQUEST_TOOLS_FILE
        lines_path.write_text("".join(json.dumps(line) + "\n" for line in lines))
        path = root / spans.TRAJECTORY_FILE
        path.write_text(json.dumps({"agent": {}, "steps": steps}))
        try:
            trajectory = hermes_agent._with_requests(path, session_path, lines_path)
        except Exception as exc:  # noqa: BLE001 - record what blocked it as is
            return [f"step 없는 메시지가 낀 입력에서 예외가 났다: {type(exc).__name__}: {exc}"]
    got = _step_names(trajectory) if trajectory else None
    if got != [["call-1"], ["call-3"]]:
        return [f"step 없는 메시지·번호 순서·글자 번호 처리가 다르다: {got!r}"]
    return []


def _with_requests_on(sessions: list, lines: list, trajectory: dict) -> dict | None:
    """Writes three files to a temporary directory and calls `_with_requests`."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        session_path = root / "hermes-session.jsonl"
        session_path.write_text("".join(json.dumps(s) + "\n" for s in sessions))
        lines_path = root / REQUEST_TOOLS_FILE
        lines_path.write_text("".join(json.dumps(line) + "\n" for line in lines))
        path = root / spans.TRAJECTORY_FILE
        path.write_text(json.dumps(trajectory))
        return hermes_agent._with_requests(path, session_path, lines_path)


def _request_tools_session_order() -> list[str]:
    """Whether exported sessions are matched in their order even when it differs from lexical order,
    lines of unexported sessions are filtered, and nothing is carried when the step count disagrees
    with the messages."""
    sessions = [
        {"id": sid, "messages": [{"role": "assistant", "content": f"{sid}-{n}"} for n in (1, 2)]}
        for sid in ("b", "a")
    ]
    lines = [
        {"session_id": sid, "api_call_count": n, "tools": [f"{sid}-{n}"]}
        for sid in ("a", "other", "b")
        for n in (1, 2)
    ]
    steps = [{"source": "agent", "message": f"{s['id']}-{n}"} for s in sessions for n in (1, 2)]
    failures = []
    try:
        trajectory = _with_requests_on(sessions, lines, {"agent": {}, "steps": steps})
    except Exception as exc:  # noqa: BLE001 - record what blocked it as is
        trajectory = None
        failures.append(f"내보내지 않은 세션의 줄에서 예외가 났다: {type(exc).__name__}: {exc}")
    got = _step_names(trajectory) if trajectory else None
    if not failures and got != [["b-1"], ["b-2"], ["a-1"], ["a-2"]]:
        failures.append(f"내보낸 세션 순서나 세션 거르기가 다르다: {got!r}")
    try:
        short = _with_requests_on(sessions, lines, {"agent": {}, "steps": steps[:3]})
    except Exception as exc:  # noqa: BLE001
        failures.append(f"step 수가 어긋난 입력에서 예외가 났다: {type(exc).__name__}: {exc}")
    else:
        if short is not None:
            failures.append("step 수가 메시지와 어긋났는데 tools 를 실었다")
    return failures


def _request_tools_response_ids() -> list[str]:
    """Whether a line's `response_id` is carried on that step's llm span paired the same way as
    tools."""
    sessions = [
        {"id": "s1", "messages": [{"role": "assistant", "content": f"m{n}"} for n in (1, 2)]}
    ]
    lines = [
        {"session_id": "s1", "api_call_count": 1, "tools": ["a"], "response_id": "chatcmpl-1"},
        {"session_id": "s1", "api_call_count": 2, "tools": ["b"]},
    ]
    steps = [{"source": "agent", "message": f"m{n}"} for n in (1, 2)]
    written = _with_requests_on(sessions, lines, {"agent": {}, "steps": steps})
    got = [
        {k: v for k, v in json.loads(row["attrs"]).items() if k in ("request_tools", "response_id")}
        for row in spans.from_atif(written or {}, "0" * 32, floor=0.0)
        if row["type"] == "llm"
    ]
    expected = [{"request_tools": ["a"], "response_id": "chatcmpl-1"}, {"request_tools": ["b"]}]
    if got != expected:
        return [f"줄의 응답 id 가 그 스텝에 실리지 않았다: {got!r}"]
    return []


def _request_tools_windows() -> list[str]:
    """Whether a line's `start` and `end` become that step's llm span window. Upstream ATIF has no
    times."""
    sessions = [
        {"id": "s1", "messages": [{"role": "assistant", "content": f"m{n}"} for n in (1, 2)]}
    ]
    lines = [
        {"session_id": "s1", "api_call_count": 1, "tools": ["a"], "start": 100.0, "end": 103.5},
        {"session_id": "s1", "api_call_count": 2, "tools": ["b"]},
    ]
    steps = [{"source": "agent", "message": f"m{n}"} for n in (1, 2)]
    written = _with_requests_on(sessions, lines, {"agent": {}, "steps": steps})
    got = [
        (row["start"], row["end"])
        for row in spans.from_atif(written or {}, "0" * 32, floor=0.0)
        if row["type"] == "llm"
    ]
    # The second call without a window stays at the trial start (`floor`) with zero width, as now.
    if got != [(100.0, 103.5), (0.0, 0.0)]:
        return [f"줄의 호출 구간이 그 스텝에 실리지 않았다: {got!r}"]
    return []


def _request_tools_duplicate_number() -> list[str]:
    """Whether duplicate numbers within a session prevent carrying even when line counts match."""
    sessions = [
        {"id": "s1", "messages": [{"role": "assistant", "content": f"m{n}"} for n in (1, 2, 3)]}
    ]
    lines = [{"session_id": "s1", "api_call_count": n, "tools": [f"call-{n}"]} for n in (1, 1, 3)]
    steps = [{"source": "agent", "message": f"m{n}"} for n in (1, 2, 3)]
    with mock.patch.object(hermes_agent.atif_dump.logger, "warning") as warned:
        written = _with_requests_on(sessions, lines, {"agent": {}, "steps": steps})
    if written is not None:
        return ["세션 안에서 번호가 겹쳤는데 tools 를 실었다"]
    if warned.call_count != 1 or "번호가 겹쳐" not in warned.call_args.args[0]:
        return [f"번호가 겹쳐 싣지 않은 이유를 남기지 않았다: {warned.call_args_list!r}"]
    return []


def _request_tools_per_session_count() -> list[str]:
    """Whether nothing is carried when a session's line count differs from its message count, even
    when the totals match."""
    sessions = [
        {"id": "s1", "messages": [{"role": "assistant", "content": f"s1-{n}"} for n in (1, 2)]},
        {"id": "s2", "messages": [{"role": "assistant", "content": "s2-1"}]},
    ]
    lines = [
        {"session_id": "s1", "api_call_count": 1, "tools": ["s1-1"]},
        {"session_id": "s2", "api_call_count": 1, "tools": ["s2-1"]},
        {"session_id": "s2", "api_call_count": 2, "tools": ["s2-2"]},
    ]
    steps = ["not-a-step"] + [{"source": "agent", "message": m} for m in ("s1-1", "s1-2", "s2-1")]
    try:
        trajectory = _with_requests_on(sessions, lines, {"agent": {}, "steps": steps})
    except Exception as exc:  # noqa: BLE001 - record what blocked it as is
        return [f"dict 가 아닌 스텝이 섞인 ATIF 에서 예외가 났다: {type(exc).__name__}: {exc}"]
    if trajectory is not None:
        return ["세션별 줄 수가 어긋났는데 tools 를 실었다"]
    with mock.patch.object(hermes_agent.atif_dump.logger, "warning") as warned:
        _with_requests_on(sessions, lines, {"agent": {}, "steps": steps})
    if warned.call_count != 1 or "세션별 기록 줄 수" not in warned.call_args.args[0]:
        return [f"세션별 줄 수로 싣지 않은 이유를 남기지 않았다: {warned.call_args_list!r}"]
    with mock.patch.object(hermes_agent.atif_dump.logger, "warning") as warned:
        _with_requests_on(sessions[1:], lines[1:2], {"agent": {}, "steps": steps[1:]})
    if warned.call_count != 1 or "ATIF agent 스텝" not in warned.call_args.args[0]:
        return [f"스텝 수로 싣지 않은 이유를 남기지 않았다: {warned.call_args_list!r}"]
    # With matching line counts and only non-dict steps mixed in, lines go onto the remaining steps.
    try:
        mixed = _with_requests_on(
            sessions[1:], lines[1:2], {"agent": {}, "steps": [steps[0], steps[3]]}
        )
    except Exception as exc:  # noqa: BLE001
        return [f"dict 가 아닌 스텝이 섞인 ATIF 에서 예외가 났다: {type(exc).__name__}: {exc}"]
    if _step_names(mixed or {"steps": []}) != [["s2-1"]]:
        return [f"dict 가 아닌 스텝이 섞인 ATIF 에서 싣지 못했다: {mixed!r}"]
    return []


def _request_tools_odd_messages() -> list[str]:
    """Whether lines still attach to the remaining messages when an exported session's `messages` is
    null or a message is not a dict."""
    sessions = [
        {"id": "s0", "messages": None},
        {"id": "s1", "messages": ["not-a-dict", {"role": "assistant", "content": "one"}]},
    ]
    lines = [{"session_id": "s1", "api_call_count": 1, "tools": ["terminal"]}]
    steps = [{"source": "agent", "message": "one"}]
    try:
        trajectory = _with_requests_on(sessions, lines, {"agent": {}, "steps": steps})
    except Exception as exc:  # noqa: BLE001 - record what blocked it as is
        return [f"비거나 dict 가 아닌 메시지에서 예외가 났다: {type(exc).__name__}: {exc}"]
    got = _step_names(trajectory) if trajectory else None
    if got != [["terminal"]]:
        return [f"비거나 dict 가 아닌 메시지가 낀 세션에서 줄을 대지 못했다: {got!r}"]
    return []


def _request_tools_agent_field() -> list[str]:
    """Whether session definitions go into `agent.tool_definitions` even when the ATIF `agent` field
    is missing or not a dict."""
    definition = {"type": "function", "function": {"name": "terminal"}}
    sessions = [{"id": "s1", "messages": [{"role": "assistant", "content": "one"}]}]
    lines = [
        {
            "session_id": "s1",
            "api_call_count": 1,
            "tools": ["terminal"],
            "definitions": [definition],
        }
    ]
    steps = [{"source": "agent", "message": "one"}]
    failures = []
    for label, trajectory in (
        ("없을", {"steps": steps}),
        ("글자일", {"agent": "x", "steps": steps}),
    ):
        written = _with_requests_on(sessions, lines, trajectory) or {}
        agent = written.get("agent")
        if not isinstance(agent, dict) or agent.get("tool_definitions") != [definition]:
            failures.append(f"agent 칸이 {label} 때 세션 정의를 싣지 않았다: {agent!r}")
    return failures


def _request_tools_written_order() -> list[str]:
    """Whether definitions continue in the order lines were written and are then matched by number.

    Written as 2 (A), 3 (B), 1 (none), call 1's definitions are B.
    """
    first = {"type": "function", "function": {"name": "a"}}
    second = {"type": "function", "function": {"name": "b"}}
    messages = [{"role": "assistant", "content": f"m{n}"} for n in (1, 2, 3)]
    lines = [
        {"session_id": "s1", "api_call_count": 2, "tools": ["a"], "definitions": [first]},
        {"session_id": "s1", "api_call_count": 3, "tools": ["b"], "definitions": [second]},
        {"session_id": "s1", "api_call_count": 1, "tools": ["b"]},
    ]
    steps = [{"source": "agent", "message": f"m{n}"} for n in (1, 2, 3)]
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        session_path = root / "hermes-session.jsonl"
        session_path.write_text(json.dumps({"id": "s1", "messages": messages}) + "\n")
        lines_path = root / REQUEST_TOOLS_FILE
        lines_path.write_text("".join(json.dumps(line) + "\n" for line in lines))
        path = root / spans.TRAJECTORY_FILE
        path.write_text(json.dumps({"agent": {}, "steps": steps}))
        trajectory = hermes_agent._with_requests(path, session_path, lines_path) or {}
    if not trajectory:
        return ["쓰인 순서와 번호가 어긋난 입력에서 아무것도 싣지 않았다"]
    changed = [
        ((step.get("extra") or {}).get("studio") or {}).get("tool_definitions")
        for step in trajectory["steps"]
    ]
    session = trajectory["agent"].get("tool_definitions")
    if session != [second] or changed != [None, [first], [second]]:
        return [f"정의를 쓰인 순서로 이어 가지 않았다: {session!r}, {changed!r}"]
    return []


def _request_tools_sample() -> list[str]:
    """Whether, passing the sample through the adapter's post-run processing, the names and
    definitions carried on each step equal the tools of the request hermes actually sent in that
    call.

    `sent-requests.jsonl` comes from the same run's `HERMES_DUMP_REQUESTS` dump. The definitions
    must not contain the hook copy's `"<… depth limit>"` text.
    """
    import hashlib

    trajectory = _sample_trajectory()
    names = _step_names(trajectory)
    sent = [
        json.loads(line)
        for line in (REQUEST_TOOLS_SAMPLE / "sent-requests.jsonl").read_text().splitlines()
    ]
    # A retry comes again with the same number, and what remains is the last request.
    payloads: dict[int, dict] = {}
    for line in (REQUEST_TOOLS_SAMPLE / "hook-payloads.jsonl").read_text().splitlines():
        payload = json.loads(line)
        payloads[payload["api_call_count"]] = payload
    # This sample has a step for every call and no retries.
    failures = []
    if names != [row["names"] for row in sent]:
        failures.append(f"표본의 스텝 이름이 실제로 보낸 요청과 다르다: {names!r}")
    if names != [payloads[n]["tools"] for n in sorted(payloads)]:
        failures.append(f"표본의 스텝 이름이 같은 호출의 훅 payload 와 다르다: {names!r}")
    over = [index for index, row in enumerate(sent) if row["body_chars"] > 50000]
    if not over:
        failures.append("표본에 50000자를 넘는 요청이 없어 훅 상한을 보지 못한다")
    elif any(names[index] != sent[index]["names"] for index in over):
        failures.append(f"50000자를 넘는 호출 {over!r} 의 이름 목록이 잘렸다")

    # On each step, the definitions at that point (changed definitions over the session definitions)
    # must equal the tools sent.
    def digest(tools: list) -> str:
        text = json.dumps(tools, ensure_ascii=False, sort_keys=True)
        return hashlib.sha256(text.encode()).hexdigest()

    current = trajectory["agent"].get("tool_definitions")
    steps = [step for step in trajectory["steps"] if step.get("source") == "agent"]
    for index, (step, row) in enumerate(zip(steps, sent, strict=True)):
        current = ((step.get("extra") or {}).get("studio") or {}).get("tool_definitions", current)
        if current is None or digest(current) != row["tools_sha256"]:
            failures.append(f"표본 스텝 {index + 1} 의 정의가 실제로 보낸 tools 와 다르다")
            break
    if current is not None and "depth limit" in json.dumps(trajectory["agent"]["tool_definitions"]):
        failures.append("표본의 세션 정의에 훅 사본의 depth limit 글자가 남았다")
    if trajectory["agent"].get("tool_definitions") != sent[0]["tools"]:
        failures.append("표본의 세션 정의가 첫 호출에서 보낸 tools 와 다르다")
    failures += _request_tools_two_sessions()
    failures += _request_tools_skipped_message()
    failures += _request_tools_written_order()
    failures += _request_tools_session_order()
    failures += _request_tools_agent_field()
    failures += _request_tools_odd_messages()
    failures += _request_tools_duplicate_number()
    failures += _request_tools_response_ids()
    failures += _request_tools_windows()
    failures += _request_tools_per_session_count()
    short = _sample_trajectory(drop_line=True)
    if any(_step_names(short)) or short["agent"].get("tool_definitions"):
        failures.append("기록 줄 수가 어긋났는데 스텝에 이름이나 세션 정의를 실었다")
    return failures


SUBAGENT_SAMPLE = REQUEST_TOOLS_SAMPLE / "subagents"


def _subagent_export() -> list[str]:
    """Runs the export command in a shell and checks that sub-sessions are exported separately after
    the parent with the `subagent` source, and that their output is not mixed into the stdout from
    which upstream reads the session id. `hermes` is replaced with a shell function that writes the
    received source to the output file and also prints it to stdout."""
    commands = _ran({KEY_ENV: "sk-not-a-real-key", BASE_URL_ENV: BASE_URL})
    marked = next(c for c in commands if "hermes sessions export " in c)
    command = marked.split("\n", 1)[1].rsplit("\n__studio_status=", 1)[0]
    stub = (
        'hermes() { out="$3"; source="$5"; echo "{\\"id\\": \\"$source-1\\"}" >> "$out"; '
        'echo "Exported 1 sessions from $source"; }'
    )
    with tempfile.TemporaryDirectory() as tmp:
        script = f"{stub}\n{command.replace('/logs/agent', tmp)}"
        ran = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=False)
        exported = Path(tmp) / hermes_agent.SUBAGENT_SESSIONS_FILE
        subagents = exported.read_text() if exported.exists() else None
    failures = []
    native = Hermes._extract_native_session_id(ran.stdout)
    if native != "oneshot-1" or "subagent" in ran.stdout:
        failures.append(f"export 명령의 stdout 에 하위 세션 export 가 섞인다: {ran.stdout!r}")
    if subagents != '{"id": "subagent-1"}\n':
        failures.append(f"하위 세션을 subagent source 로 꺼내지 않는다: {subagents!r}")
    if command.find("--source subagent") < command.find("--source oneshot"):
        failures.append(f"하위 세션을 부모보다 먼저 꺼낸다: {command!r}")
    return failures


def _subagent_sample() -> list[str]:
    """Checks with the local trial sample (`request_tools_samples/hermes/subagents/`) that two
    sub-sessions are carried in the parent ATIF's `subagent_trajectories`, the launching
    `delegate_task` results point to them, and each sub step carries that session's call tokens,
    response id and tool result ok. It also checks that the parent steps are unchanged compared with
    no sub-session files, and that the reported tokens equal the sum of all calls (parent and subs)
    in `agent.log`."""

    def converted(with_subagents: bool) -> tuple[dict, AgentContext]:
        with tempfile.TemporaryDirectory() as tmp:
            shutil.copytree(SUBAGENT_SAMPLE, tmp, dirs_exist_ok=True)
            if not with_subagents:
                (Path(tmp) / hermes_agent.SUBAGENT_SESSIONS_FILE).unlink()
            agent = HermesAgent(
                logs_dir=Path(tmp), model_name="openai/example/glm-5.3-flash", version=VERSION
            )
            context = AgentContext()
            agent.populate_context_post_run(context)
            path = Path(tmp) / spans.TRAJECTORY_FILE
            return json.loads(path.read_text(encoding="utf-8")), context

    (trajectory, context), (alone, _) = converted(True), converted(False)
    failures = []
    log = (SUBAGENT_SAMPLE / AGENT_LOG_FILE).read_text()
    sessions = {match["session"] for match in hermes_agent._API_CALL.finditer(log)}
    every = hermes_agent._call_usage(log, sessions)
    expected = (
        sum(call["in"] for call in every),
        sum(call["out"] for call in every),
        sum(call.get("cache", 0) for call in every),
    )
    got = (context.n_input_tokens, context.n_output_tokens, context.n_cache_tokens)
    if got != expected:
        failures.append(f"보고 토큰이 {got!r} 다. agent.log 의 모든 호출 합은 {expected!r}")
    try:
        Trajectory.model_validate(trajectory)
    except ValueError as exc:
        failures.append(f"하위 세션을 실은 ATIF 가 규격 검사를 지나지 않는다: {exc}")
    children = [
        json.loads(line)
        for line in (SUBAGENT_SAMPLE / hermes_agent.SUBAGENT_SESSIONS_FILE).read_text().splitlines()
    ]
    ids = sorted(child["id"] for child in children)
    subs = trajectory.get("subagent_trajectories") or []
    if sorted(sub.get("trajectory_id") for sub in subs) != ids:
        failures.append(f"하위 trajectory 가 {[s.get('trajectory_id') for s in subs]!r} 다")
    delegated = [
        result
        for step in trajectory["steps"]
        for result in (step.get("observation") or {}).get("results") or []
        if result.get("subagent_trajectory_ref")
    ]
    refs = sorted(ref["trajectory_id"] for r in delegated for ref in r["subagent_trajectory_ref"])
    calls = {
        message["tool_call_id"]
        for line in (SUBAGENT_SAMPLE / "hermes-session.jsonl").read_text().splitlines()
        for message in json.loads(line)["messages"]
        if message.get("tool_name") == hermes_agent.DELEGATE_TOOL
    }
    if refs != ids or {r["source_call_id"] for r in delegated} != calls:
        pairs = [(r["source_call_id"], r["subagent_trajectory_ref"]) for r in delegated]
        failures.append(f"delegate_task 결과의 참조가 {pairs!r} 다")
    lines = [
        json.loads(line) for line in (SUBAGENT_SAMPLE / REQUEST_TOOLS_FILE).read_text().splitlines()
    ]
    for sub in subs:
        sid = sub.get("trajectory_id")
        steps = [step for step in sub["steps"] if step["source"] == "agent"]
        tokens = [(step.get("metrics") or {}).get("prompt_tokens") for step in steps]
        expected_tokens = [call["in"] for call in hermes_agent._call_usage(log, {sid})]
        if tokens != expected_tokens:
            failures.append(f"{sid} 의 스텝 토큰이 {tokens!r} 다 ({expected_tokens!r})")
        response_ids = [
            ((step.get("extra") or {}).get("studio") or {}).get("response_id") for step in steps
        ]
        expected_ids = [
            line["response_id"]
            for line in sorted(lines, key=lambda line: line["api_call_count"])
            if line["session_id"] == sid
        ]
        if response_ids != expected_ids:
            failures.append(f"{sid} 의 응답 id 가 {response_ids!r} 다 ({expected_ids!r})")
        oks = [
            ((result.get("extra") or {}).get("studio") or {}).get("ok")
            for step in steps
            for result in (step.get("observation") or {}).get("results") or []
        ]
        if oks != [True]:
            failures.append(f"{sid} 의 tool 결과 ok 가 {oks!r} 다")
    unchanged = [
        {key: value for key, value in step.items() if key != "observation"}
        for step in trajectory["steps"]
    ] == [
        {key: value for key, value in step.items() if key != "observation"}
        for step in alone["steps"]
    ]
    if not unchanged or "subagent_trajectories" in alone:
        failures.append("하위 세션을 실으며 부모 스텝이 바뀌었다")
    return failures


def _subagent_session(sid: str, parent: str | None, started: float, delegates=()) -> dict:
    """A session ending after one tool call. `delegates` are (call id, result time) pairs, and that
    many `delegate_task` calls are made in turn."""
    messages: list[dict] = [{"role": "user", "content": f"{sid} goal", "timestamp": started}]
    for call_id, finished in delegates:
        messages.append(
            {
                "role": "assistant",
                "content": "",
                "timestamp": started,
                "tool_calls": [
                    {
                        "id": call_id,
                        "function": {"name": hermes_agent.DELEGATE_TOOL, "arguments": "{}"},
                    }
                ],
            }
        )
        messages.append(
            {
                "role": "tool",
                "tool_name": hermes_agent.DELEGATE_TOOL,
                "tool_call_id": call_id,
                "content": "{}",
                "timestamp": finished,
            }
        )
    messages.append({"role": "assistant", "content": f"{sid} done", "timestamp": started})
    return {"id": sid, "parent_session_id": parent, "started_at": started, "messages": messages}


def _subagent_linking() -> list[str]:
    """Checks that a sub-session links to the first `delegate_task` that finished after it started,
    sessions a sub launched are carried inside that sub, sessions with an unknown parent are
    dropped, and sessions with no following call are carried without a reference. The two
    `delegate_task` calls finish at 10 and 20 seconds, and subs start at 5 seconds (first call), 15
    seconds (second call) and 25 seconds (no call)."""
    root = _subagent_session("root", None, 0.0, [("d1", 10.0), ("d2", 20.0)])
    children = [
        _subagent_session("late", "root", 25.0),
        _subagent_session("second", "root", 15.0),
        _subagent_session("first", "root", 5.0, [("g1", 9.0)]),
        _subagent_session("grand", "first", 6.0),
        _subagent_session("orphan", "missing", 1.0),
    ]
    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / "hermes-session.jsonl").write_text(json.dumps(root) + "\n")
        (Path(tmp) / hermes_agent.SUBAGENT_SESSIONS_FILE).write_text(
            "".join(json.dumps(child) + "\n" for child in children)
        )
        agent = HermesAgent(logs_dir=Path(tmp), model_name="openai/z-ai/glm-5.2", version=VERSION)
        agent.populate_context_post_run(AgentContext())
        trajectory = json.loads((Path(tmp) / spans.TRAJECTORY_FILE).read_text(encoding="utf-8"))

    def refs(node: dict) -> dict:
        return {
            result["source_call_id"]: [
                ref["trajectory_id"] for ref in result["subagent_trajectory_ref"]
            ]
            for step in node["steps"]
            for result in (step.get("observation") or {}).get("results") or []
            if result.get("subagent_trajectory_ref")
        }

    subs = {sub["trajectory_id"]: sub for sub in trajectory.get("subagent_trajectories") or []}
    failures = []
    if list(subs) != ["first", "second", "late"]:
        failures.append(
            f"부모에 실린 하위가 시작 순서의 first, second, late 가 아니다: {list(subs)!r}"
        )
    if refs(trajectory) != {"d1": ["first"], "d2": ["second"]}:
        failures.append(f"delegate_task 별 참조가 {refs(trajectory)!r} 다")
    first = subs.get("first") or {"steps": []}
    grand = [sub["trajectory_id"] for sub in first.get("subagent_trajectories") or []]
    if grand != ["grand"] or refs(first) != {"g1": ["grand"]}:
        failures.append(f"하위가 띄운 세션이 그 하위 안에 실리지 않는다: {grand!r} {refs(first)!r}")
    if (
        trajectory.get("schema_version") != "ATIF-v1.7"
        or first.get("schema_version") != "ATIF-v1.7"
    ):
        failures.append("하위를 실은 trajectory 의 schema_version 이 ATIF-v1.7 이 아니다")
    try:
        Trajectory.model_validate(trajectory)
    except ValueError as exc:
        failures.append(f"하위를 실은 ATIF 가 규격 검사를 지나지 않는다: {exc}")
    return failures


def _preflight() -> list[str]:
    """Runs harbor's pre-job check (`AgentFactory.run_preflight`) with the kwargs Studio carries for
    this runtime. That check validates kwargs against the adapter's `options_model` and rejects
    unknown names."""
    runtime = RUNTIMES["hermes"]
    limits = runtime.limit_binding.apply(ModelLimits(context_window=90112, max_output_tokens=None))
    payload = SimpleNamespace(agent_version=VERSION, config_specs=None, agent_options=None)
    kwargs = _agent_kwargs(runtime, None, payload, limits.kwargs) or {}

    def preflight(given: dict) -> None:
        config = AgentConfig(name=runtime.agent, model_name="openai/z-ai/glm-5.2", kwargs=given)
        AgentFactory.run_preflight(config, skip_credential_checks=True)

    failures = []
    if set(kwargs) != {"version", "context_window"}:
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

    gateway = _ran({KEY_ENV: "sk-not-a-real-key", BASE_URL_ENV: BASE_URL})
    install = next(c for c in gateway if "install.sh" in c)
    if f"hermes-agent/{VERSION}/scripts/install.sh" not in install:
        failures.append(f"설치 스크립트를 {VERSION} 에서 받지 않는다: {install[:160]!r}")
    # Skips the two lines `marked_command` appends.
    if not install.split("\n__studio_status=")[0].rstrip().endswith("hermes --version"):
        failures.append(f"설치를 `hermes --version` 으로 확인하지 않는다: {install[-80:]!r}")

    model = _config(gateway).get("model")
    expected = {
        "default": "z-ai/glm-5.2",
        "provider": "custom",
        "base_url": BASE_URL,
        "key_env": KEY_ENV,
    }
    if model != expected:
        failures.append(f"설정의 model 블록이 {model!r} 이다 ({expected!r} 여야 한다)")
    if "--model z-ai/glm-5.2 --provider custom" not in _chat(gateway):
        failures.append(f"hermes chat 이 설정과 다른 모델을 받는다: {_chat(gateway)[:200]!r}")

    # Without it, hermes runs gateway models with its own default window.
    bound = model_limits.HERMES.apply(ModelLimits(context_window=90112, max_output_tokens=None))
    limited = _ran({KEY_ENV: "sk-not-a-real-key", BASE_URL_ENV: BASE_URL}, **bound.kwargs)
    if (_config(limited).get("model") or {}).get("context_length") != 90112:
        failures.append(f"창 크기를 model.context_length 로 적지 않는다: {_config(limited)!r}")

    official = _ran({KEY_ENV: "sk-not-a-real-key"})
    if _config(official).get("model") != "z-ai/glm-5.2":
        failures.append(f"주소가 없는데 설정의 model 이 상류와 다르다: {_config(official)!r}")
    if "--provider custom" in _chat(official):
        failures.append("주소가 없는데 hermes chat 에 custom provider 를 넘긴다")

    export = next(c for c in gateway if "hermes sessions export " in c)
    if "--source oneshot" not in export:
        failures.append(f"세션을 oneshot 으로 거르지 않는다: {export[-120:]!r}")

    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / "hermes-session.jsonl").write_text(json.dumps(SESSION_EXPORT) + "\n")
        agent = HermesAgent(logs_dir=Path(tmp), model_name="openai/z-ai/glm-5.2", version=VERSION)
        context = AgentContext()
        agent.populate_context_post_run(context)
        got = (context.n_input_tokens, context.n_output_tokens, context.n_cache_tokens)
        if got != (1105, 20, 1000):
            failures.append(
                f"세션 합계로 토큰을 채우지 않는다: {got!r} ((1105, 20, 1000) 여야 한다)"
            )

    failures.extend(_per_call_usage())
    failures.extend(_per_call_reasoning())
    failures.extend(_tool_ok())
    failures.extend(_request_tools_install())
    failures.extend(_request_tools_plugin())
    failures.extend(_request_tools_sample())
    failures.extend(_subagent_export())
    failures.extend(_subagent_sample())
    failures.extend(_subagent_linking())

    export = next(c for c in gateway if "hermes sessions export " in c)
    copied = export.find(f"/logs/agent/{AGENT_LOG_FILE}")
    if copied < 0 or copied > export.find("hermes sessions export "):
        failures.append(f"세션을 꺼내기 전에 agent.log 를 꺼내지 않는다: {export[:200]!r}")
    # Upstream's 30 seconds cut off a session of 85 messages.
    if (STUB_ENVS[0].timeouts.get(export) or 0) < EXPORT_TIMEOUT_SEC:
        failures.append(f"세션 export 에 준 시간이 {STUB_ENVS[0].timeouts.get(export)!r} 초다")

    for line in failures:
        print(f"FAIL: {line}")
    if failures:
        return 1
    print(
        "OK: Studio kwargs 의 job 시작 검사, 판본 ref 의 설치 스크립트, "
        "주소가 있으면 custom 목적지, 없으면 model 칸과 CLI 가 상류 그대로, "
        "oneshot 세션 export, 세션 합계로 토큰, 호출마다 토큰, 메시지의 추론, 종료 코드의 tool ok, "
        "보정 실패 뒤 토큰 유지, 기록 플러그인의 설치·켜기, 기록 플러그인의 줄, "
        "표본의 이름이 같은 호출의 훅 payload 와 같음과 50000자 초과에도 온전함, "
        "줄 수가 어긋나면 싣지 않음, 세션 둘의 줄 짝짓기, 플러그인 자리가 HERMES_HOME 아래, "
        "step 없는 메시지 건너뛰기·세션 안 번호 정렬·글자 번호 거르기, 쓰인 순서의 정의, "
        "내보낸 세션 순서와 세션 거르기, step 수 가드, agent 칸 보정, 두는 명령의 자리, "
        "기록 파일 이름, 빈 messages·dict 아닌 메시지, 배열 아닌 tools, (세션, 번호) 구분, "
        "겹친 번호, 세션별 줄 수, dict 아닌 스텝, 싣지 않는 이유의 warning, 줄의 응답 id, "
        "하위 세션 export 의 순서와 stdout, 표본의 하위 세션 싣기, 하위 세션과 delegate_task 잇기"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
