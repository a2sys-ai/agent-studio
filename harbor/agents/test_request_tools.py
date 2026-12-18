#!/usr/bin/env python3
"""Offline regression tests for per-call tools records of claude-code, codex and openclaw.

Bodies hold the whole conversation, so the scripts write only per-call lines and keep no bodies.
Upstream `run` runs on a fake environment, so an upstream change to a replaced piece fails here.

Script checks run with node; without node only those checks are a SKIP. The receiver process check
reads `/proc`, so on platforms without it (macOS) only that check is a SKIP.

SKIP (exit 0) when harbor is not installed.
Run: python3 agents/test_request_tools.py
"""

import asyncio
import contextlib
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

try:
    import harbor  # noqa: F401
except ImportError as exc:  # pragma: no cover - harbor not installed in the dev environment
    print(f"SKIP: harbor 가 없습니다 ({exc})")
    sys.exit(0)

import spans  # noqa: E402
from harbor.agents.installed.claude_code import ClaudeCode  # noqa: E402
from harbor.agents.installed.codex import Codex  # noqa: E402
from harbor.agents.installed.openclaw import OpenClaw  # noqa: E402
from harbor.environments.base import ExecResult  # noqa: E402
from harbor.models.agent.context import AgentContext  # noqa: E402

from agents import claude_code_agent, codex_agent, openclaw_agent  # noqa: E402

SAMPLES = HERE.parent / "samples"
SCRIPTS = HERE / "request_tools"
GATEWAY = {"OPENAI_API_KEY": "sk-not-a-real-key", "OPENAI_BASE_URL": "https://gateway.invalid/v1"}
# Text found only in bodies. Seeing it in lines or passed-through output means a body leaked.
SECRET = "BODY-ONLY-PROMPT-TEXT"


class _Capabilities:
    mounted = False


class _StubEnv:
    """Mimics only what the adapter calls and records exec commands, env and uploaded files."""

    default_user = "root"
    capabilities = _Capabilities()

    def __init__(self, cancel: str | None = None, fail: str | None = None) -> None:
        self.execs: list[tuple[str, dict]] = []
        self.uploads: list[str] = []
        # Commands containing this piece raise a cancel, mimicking a timeout.
        self._cancel = cancel
        # Commands containing this piece exit with code 1.
        self._fail = fail

    async def exec(self, command=None, env=None, **_kw):
        self.execs.append((command or "", dict(env or {})))
        if self._cancel and self._cancel in (command or ""):
            raise asyncio.CancelledError
        failed = bool(self._fail and self._fail in (command or ""))
        # Upstream `Codex._ensure_agent_owned_dir` asks for uid/gid; answer as a shell would.
        if "CODEX_RUNTIME_ID" in (command or ""):
            return ExecResult(stdout="\nCODEX_RUNTIME_ID 0 0\n", return_code=0)
        return ExecResult(stdout="", return_code=1 if failed else 0)

    async def upload_file(self, source_path, target_path):
        self.uploads.append(str(target_path))

    async def upload_dir(self, source_dir, target_dir):
        self.uploads.append(str(target_dir))


def _run(agent, env: _StubEnv) -> None:
    with contextlib.suppress(asyncio.CancelledError):
        asyncio.run(agent.run("fix it", env, AgentContext()))


def _wiring() -> list[str]:
    failures = []

    # claude-code: env goes only on the agent command, and extraction runs after it, even on cancel.
    for cancel in (None, claude_code_agent.AGENT_COMMAND):
        with tempfile.TemporaryDirectory() as tmp:
            agent = claude_code_agent.ClaudeCodeAgent(
                logs_dir=Path(tmp), model_name="anthropic/claude-sonnet-4-5", extra_env=GATEWAY
            )
            env = _StubEnv(cancel)
            _run(agent, env)
        label = "취소된 실행" if cancel else "실행"
        bodies = f"file:{claude_code_agent.REQUEST_BODIES_DIR}"
        marked = [
            e.get("OTEL_LOG_RAW_API_BODIES")
            for c, e in env.execs
            if claude_code_agent.AGENT_COMMAND in c
        ]
        if marked != [bodies]:
            failures.append(f"claude-code {label}의 에이전트 명령 env 가 {marked!r} 다")
        if any(
            "OTEL_LOG_RAW_API_BODIES" in e
            for c, e in env.execs
            if claude_code_agent.AGENT_COMMAND not in c
        ):
            failures.append(
                f"claude-code {label}에서 에이전트 명령이 아닌 명령에도 body 기록을 켠다"
            )
        agent_at = max(
            i for i, (c, _) in enumerate(env.execs) if claude_code_agent.AGENT_COMMAND in c
        )
        extract = (
            f"node {claude_code_agent.REQUEST_TOOLS_REMOTE} {claude_code_agent.REQUEST_BODIES_DIR} "
        )
        if not any(extract in c for c, _ in env.execs[agent_at + 1 :]):
            failures.append(f"claude-code {label} 뒤에 body 에서 tools 를 뽑지 않는다")

    # codex: a gateway adds provider, filter and RUST_LOG. Without the address upstream stays.
    for extra_env, recorded in ((GATEWAY, True), ({"OPENAI_API_KEY": "sk-not-a-real-key"}, False)):
        with tempfile.TemporaryDirectory() as tmp:
            agent = codex_agent.CodexAgent(
                logs_dir=Path(tmp), model_name="openai/z-ai/glm-5.2", extra_env=extra_env
            )
            env = _StubEnv()
            _run(agent, env)
        command, cmd_env = next((c, e) for c, e in env.execs if "codex exec " in c)
        flags = [
            '-c \'model_providers.agent_studio={name="agent_studio",'
            'base_url="https://gateway.invalid/v1",env_key="OPENAI_API_KEY",'
            'wire_api="responses",supports_websockets=false}\' -c model_provider=agent_studio ',
            f"2> >(node {codex_agent.REQUEST_TOOLS_REMOTE} "
            f"/logs/agent/{codex_agent.REQUEST_TOOLS_FILE})"
            " </dev/null | tee ",
        ]
        if recorded:
            missing = [flag for flag in flags if flag not in command]
            if missing or "2>&1" in command or cmd_env.get("RUST_LOG") != codex_agent.RUST_LOG:
                failures.append(f"codex 명령이 요청 줄을 거르는 모양이 아니다: {command!r}")
            checked = subprocess.run(["bash", "-n", "-c", command], capture_output=True, text=True)
            if checked.returncode != 0:
                failures.append(f"codex 명령이 bash 문법에 맞지 않는다: {checked.stderr}")
        elif (
            any(flag in command for flag in flags)
            or codex_agent.MERGED_STDERR not in command
            or "RUST_LOG" in cmd_env
        ):
            failures.append(f"게이트웨이 주소가 없는데 codex 명령을 바꾼다: {command!r}")

    # openclaw: with the plugin received, the receiver starts before the agent command and stops
    # after, and the settings turn on export. Without it neither happens and upstream stays as is.
    for installed in (True, False):
        with tempfile.TemporaryDirectory() as tmp:
            agent = openclaw_agent.OpenClawAgent(
                logs_dir=Path(tmp), model_name="openai/z-ai/glm-5.2", extra_env=GATEWAY
            )
            agent._otel_installed = installed
            env = _StubEnv()
            _run(agent, env)
            config = json.loads((Path(tmp) / agent._UPLOAD_CONFIG_FILENAME).read_text())
        commands = [c for c, _ in env.execs]
        agent_at = next(i for i, c in enumerate(commands) if openclaw_agent.AGENT_COMMAND in c)
        start = f"nohup node {openclaw_agent.REQUEST_TOOLS_REMOTE} {openclaw_agent.OTLP_PORT} "
        wrapped = start in commands[agent_at - 1] and "kill " in commands[agent_at + 1]
        otel = config.get("diagnostics", {}).get("otel", {})
        exported = (
            otel.get("endpoint") == f"http://127.0.0.1:{openclaw_agent.OTLP_PORT}"
            and otel.get("captureContent") is True
            and config.get("plugins", {}).get("entries", {}).get("diagnostics-otel")
            == {"enabled": True}
        )
        if installed and not (wrapped and exported):
            failures.append(
                "플러그인을 받은 openclaw 가 수신기와 내보내기를 켜지 않는다: "
                f"{commands[agent_at - 1 : agent_at + 2]!r} {config!r}"
            )
        if not installed and (any(start in c for c in commands) or "diagnostics" in config):
            failures.append(
                f"플러그인을 받지 못한 openclaw 가 수신기나 내보내기를 켠다: {config!r}"
            )

    # Install stage: scripts are uploaded, and openclaw gets the plugin of the same version.
    for module, upstream, remote in (
        (claude_code_agent, ClaudeCode, claude_code_agent.REQUEST_TOOLS_REMOTE),
        (codex_agent, Codex, codex_agent.REQUEST_TOOLS_REMOTE),
        (openclaw_agent, OpenClaw, openclaw_agent.REQUEST_TOOLS_REMOTE),
    ):
        cls = next(
            v
            for k, v in vars(module).items()
            if isinstance(v, type) and issubclass(v, upstream) and v is not upstream
        )
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(upstream, "install", mock.AsyncMock()),
        ):
            agent = cls(logs_dir=Path(tmp), model_name="openai/z-ai/glm-5.2", version="2026.8.1")
            env = _StubEnv()
            asyncio.run(agent.install(env))
        if remote not in env.uploads:
            failures.append(f"{cls.__name__} 가 설치 때 {remote} 를 올리지 않는다")
        if cls is openclaw_agent.OpenClawAgent and not any(
            "plugins install --accept-capabilities @openclaw/diagnostics-otel@2026.8.1" in c
            for c, _ in env.execs
        ):
            failures.append("openclaw 가 설치 때 같은 판의 diagnostics-otel 을 받지 않는다")
        if cls is openclaw_agent.OpenClawAgent and not agent._otel_installed:
            failures.append("openclaw 가 플러그인을 받은 뒤 받았다고 적지 않는다")
    return failures


def _lines(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def _claude_script(node: str) -> list[str]:
    tool = {"name": "Bash", "description": "run", "input_schema": {"type": "object"}}
    with tempfile.TemporaryDirectory() as tmp:
        bodies, output = Path(tmp) / "bodies", Path(tmp) / "out.jsonl"
        bodies.mkdir()
        index = [
            {"request_file": "a.request.json", "response_file": "a.response.json"},
            {"request_file": "b.request.json", "response_file": "b.response.json"},
        ]
        (bodies / "index.jsonl").write_text("".join(json.dumps(i) + "\n" for i in index))
        for name in ("a", "b"):
            request = {
                "system": SECRET,
                "messages": [{"role": "user", "content": SECRET}],
                "tools": [tool],
            }
            (bodies / f"{name}.request.json").write_text(json.dumps(request))
        (bodies / "a.response.json").write_text(
            json.dumps(
                {"content": [{"type": "text", "text": SECRET}, {"type": "tool_use", "id": "t1"}]}
            )
        )
        (bodies / "b.response.json").write_text("")
        # A retried request. Not in `index.jsonl`, so it does not become a line.
        (bodies / "r.request.json").write_text(json.dumps({"tools": []}))
        subprocess.run(
            [node, str(SCRIPTS / "claude_code.mjs"), str(bodies), str(output)], check=True
        )
        lines, text, left = _lines(output), output.read_text(), bodies.exists()
    # Lines carry only messages after the previous line, so body text appears once.
    sent = [{"role": "system", "content": SECRET}, {"role": "user", "content": SECRET}]
    expected = [
        {
            "calls": ["t1"],
            "tools": ["Bash"],
            "definitions": [tool],
            "input": sent,
            "input_continues": False,
        },
        {"calls": [], "tools": ["Bash"], "input": [], "input_continues": True},
    ]
    failures = []
    if lines != expected:
        failures.append(f"claude-code 스크립트의 줄이 {lines!r} 다")
    if text.count(SECRET) != 2 or left:
        failures.append("claude-code 스크립트가 body 를 남긴다")
    return failures


def _codex_script(node: str) -> list[str]:
    tool = {"type": "function", "name": "exec_command", "parameters": {"type": "object"}}
    search = {"type": "web_search"}

    def request(items: list[dict]) -> str:
        body = {
            "input": [{"type": "message", "role": "user", "content": SECRET}, *items],
            "tools": [tool, search],
        }
        return (
            "2026-11-03T00:00:00Z TRACE codex_http_client::transport: POST to "
            f"https://gateway.invalid/v1/responses: {json.dumps(body)}"
        )

    call = {"type": "function_call", "call_id": "c1", "name": "exec_command", "arguments": "{}"}
    output_item = {"type": "function_call_output", "call_id": "c1", "output": "ok"}
    stderr = "\n".join(
        [
            request([]),
            "ERROR codex_core: kept",
            request([call, output_item]),
            "2026-11-03T00:00:00Z TRACE codex_http_client::transport: POST to "
            f"https://gateway.invalid/v1/responses/compact: {json.dumps({'input': SECRET})}",
            # Some versions print other lines for the same target; those are not passed either.
            f"2026-11-03T00:00:00Z TRACE codex_http_client::transport: response body {SECRET}",
        ]
    )
    with tempfile.TemporaryDirectory() as tmp:
        output = Path(tmp) / "out.jsonl"
        ran = subprocess.run(
            [node, str(SCRIPTS / "codex.mjs"), str(output)],
            input=stderr + "\n",
            capture_output=True,
            text=True,
            check=True,
        )
        lines, text = _lines(output), output.read_text()
    # Body text appears once, and `/responses/compact` body lines are not kept.
    expected = [
        {
            "calls": ["c1"],
            "tools": ["exec_command", "web_search"],
            "definitions": [tool, search],
            "input": [{"role": "user", "content": SECRET}],
            "input_continues": False,
        },
        {
            "calls": [],
            "tools": ["exec_command", "web_search"],
            "input": [
                {
                    "role": "assistant",
                    "tool_calls": [
                        {"id": "c1", "function": {"name": "exec_command", "arguments": "{}"}}
                    ],
                },
                {"role": "tool", "tool_call_id": "c1", "content": "ok"},
            ],
            "input_continues": True,
        },
    ]
    failures = []
    if lines != expected:
        failures.append(f"codex 필터의 줄이 {lines!r} 다")
    if ran.stdout != "ERROR codex_core: kept\n":
        failures.append(f"codex 필터가 넘긴 출력이 {ran.stdout!r} 다")
    if text.count(SECRET) != 1:
        failures.append("codex 필터의 줄에 body 가 실린다")

    # On cancel the filter gets TERM too and must write the last pending request's line first.
    with tempfile.TemporaryDirectory() as tmp:
        output = Path(tmp) / "out.jsonl"
        filter_ = subprocess.Popen(
            [node, str(SCRIPTS / "codex.mjs"), str(output)],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            text=True,
        )
        filter_.stdin.write(request([]) + "\n")
        filter_.stdin.flush()
        time.sleep(1)
        filter_.terminate()
        filter_.wait(timeout=10)
        filter_.stdin.close()
        lines = _lines(output)
    if lines != [expected[0] | {"calls": []}]:
        failures.append(f"TERM 을 받은 codex 필터의 줄이 {lines!r} 다")
    failures.extend(_codex_threads(node, tool))
    return failures


def _codex_threads(node: str, tool: dict) -> list[str]:
    """Even with two threads' requests interleaved, lines pair with the previous request of the same
    thread, and definitions are written when they change per thread."""
    spawn = {"type": "namespace", "name": "multi_agent_v1"}

    def threaded(thread: str, items: list[dict], tools: list[dict]) -> str:
        body = {"input": items, "tools": tools, "client_metadata": {"thread_id": thread}}
        return (
            "2026-11-03T00:00:00Z TRACE codex_http_client::transport: POST to "
            f"https://gateway.invalid/v1/responses: {json.dumps(body)}"
        )

    a_call = {"type": "function_call", "call_id": "a1"}
    b_call = {"type": "function_call", "call_id": "b1"}
    stderr = "\n".join(
        [
            threaded("A", [], [tool, spawn]),
            threaded("B", [], [tool]),
            threaded("A", [a_call], [tool, spawn]),
            threaded("B", [b_call], [tool]),
        ]
    )
    with tempfile.TemporaryDirectory() as tmp:
        output = Path(tmp) / "out.jsonl"
        subprocess.run(
            [node, str(SCRIPTS / "codex.mjs"), str(output)],
            input=stderr + "\n",
            capture_output=True,
            text=True,
            check=True,
        )
        # Sent messages are checked by `_codex_script` and `test_request_messages.py`.
        lines = [
            {k: v for k, v in line.items() if k not in ("input", "input_continues")}
            for line in _lines(output)
        ]
    a_tools, b_tools = ["exec_command", "multi_agent_v1"], ["exec_command"]
    expected = [
        {"calls": ["a1"], "tools": a_tools, "definitions": [tool, spawn], "thread": "A"},
        {"calls": ["b1"], "tools": b_tools, "definitions": [tool], "thread": "B"},
        {"calls": [], "tools": a_tools, "thread": "A"},
        {"calls": [], "tools": b_tools, "thread": "B"},
    ]
    if lines != expected:
        return [f"thread 둘이 엇갈린 codex 필터의 줄이 {lines!r} 다"]
    return []


def _pb_varint(value: int) -> bytes:
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        out.append(byte | (0x80 if value else 0))
        if not value:
            return bytes(out)


def _pb(field: int, data: bytes | str) -> bytes:
    data = data.encode() if isinstance(data, str) else data
    return _pb_varint(field << 3 | 2) + _pb_varint(len(data)) + data


def _span(name: str, start: int, attrs: dict) -> bytes:
    body = _pb(5, name) + _pb_varint(7 << 3 | 1) + start.to_bytes(8, "little")
    for key, value in attrs.items():
        any_value = (
            _pb_varint(3 << 3) + _pb_varint(value) if isinstance(value, int) else _pb(1, value)
        )
        body += _pb(9, _pb(1, key) + _pb(2, any_value))
    return body


def _openclaw_script(node: str) -> list[str]:
    tool = {"type": "function", "name": "exec", "parameters": {"type": "object"}}

    def call(ids: list[str], tools) -> dict:
        parts = [{"type": "text", "content": SECRET}] + [
            {"type": "tool_call", "id": i} for i in ids
        ]
        attrs = {
            "gen_ai.input.messages": SECRET,
            "gen_ai.output.messages": json.dumps([{"role": "assistant", "parts": parts}]),
        }
        if tools is not None:
            attrs["gen_ai.tool.definitions"] = json.dumps(tools)
        return attrs

    cut = [tool, {"truncated": True, "omittedItems": 3}]
    # A valid schema holding a value named `truncated`, not the plugin's marker.
    lookalike = {**tool, "parameters": {"type": "object", "default": {"truncated": True}}}
    # A response cut mid-text. The JSON is broken but the earlier tool call ids survive.
    cut_output = (
        '[{"role":"assistant","parts":[{"type":"tool_call","name":"exec","id":"o6",'
        '"arguments":{"command":"' + SECRET + "...(truncated)"
    )
    spans_ = [
        _span("openclaw.model.call", 2, call(["o2"], [tool])),
        _span("openclaw.model.call", 1, call(["o1"], [tool])),
        _span("openclaw.tool.execution", 3, {"input.value": SECRET}),
        _span("openclaw.model.call", 4, call(["o3"], cut)),
        _span(
            "openclaw.model.call",
            5,
            {**call([], None), "openclaw.model_call.prompt.tool_definitions_count": 0},
        ),
        _span("openclaw.model.call", 6, {**call([], [tool]), "gen_ai.output.messages": cut_output}),
        _span("openclaw.model.call", 7, call(["o7"], [lookalike])),
    ]
    body = _pb(1, _pb(2, b"".join(_pb(2, span) for span in spans_)))
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    with tempfile.TemporaryDirectory() as tmp:
        output = Path(tmp) / "out.jsonl"
        receiver = subprocess.Popen(
            [node, str(SCRIPTS / "openclaw.mjs"), str(port), str(output)], cwd=tmp
        )
        try:
            for _ in range(50):
                try:
                    request = urllib.request.Request(
                        f"http://127.0.0.1:{port}/v1/traces",
                        data=body,
                        headers={"Content-Type": "application/x-protobuf"},
                    )
                    status = urllib.request.urlopen(request, timeout=5).status
                    break
                except OSError:
                    time.sleep(0.1)
            else:
                return ["openclaw 수신기가 뜨지 않는다"]
        finally:
            receiver.terminate()
            receiver.wait()
        lines, text, files = (
            _lines(output),
            output.read_text(),
            sorted(p.name for p in Path(tmp).iterdir()),
        )
    expected = [
        {"calls": ["o1"], "tools": ["exec"], "definitions": [tool]},
        {"calls": ["o2"], "tools": ["exec"]},
        {"calls": ["o3"]},
        {"calls": [], "tools": [], "definitions": []},
        {"calls": ["o6"], "tools": ["exec"], "definitions": [tool]},
        {"calls": ["o7"], "tools": ["exec"], "definitions": [lookalike]},
    ]
    failures = []
    if status != 200 or lines != expected:
        failures.append(f"openclaw 수신기의 줄이 {lines!r} 다 (응답 {status})")
    if SECRET in text or files != ["out.jsonl"]:
        failures.append(f"openclaw 수신기가 body 를 남긴다: {files!r}")
    return failures


def _paired(module, runtime: str) -> list[str]:
    """Builds lines from the call ids of the sample's three tool steps and runs post-run processing.
    A step whose calls span two lines stays empty."""
    with tempfile.TemporaryDirectory() as tmp:
        shutil.copytree(SAMPLES / runtime / "agent", tmp, dirs_exist_ok=True)
        trajectory = json.loads((Path(tmp) / spans.TRAJECTORY_FILE).read_text(encoding="utf-8"))
        agent_steps = [s for s in trajectory["steps"] if s.get("source") == "agent"]
        split = next(i for i, s in enumerate(agent_steps) if len(s.get("tool_calls") or []) > 1)
        first, second = [
            i for i, s in enumerate(agent_steps) if s.get("tool_calls") and i != split
        ][:2]

        def ids(index: int) -> list[str]:
            return [c["tool_call_id"] for c in agent_steps[index]["tool_calls"]]

        tool = {"name": "first", "description": "d", "parameters": {"type": "object"}}
        lines = [
            {"calls": ids(first), "tools": ["first"], "definitions": [tool]},
            {"calls": ids(second), "tools": ["first", "second"]},
            {"calls": ids(split)[:1], "tools": ["x"]},
            {"calls": ids(split)[1:], "tools": ["y"]},
        ]
        path = Path(tmp) / module.REQUEST_TOOLS_FILE
        path.write_text("".join(json.dumps(line) + "\n" for line in lines))
        cls = next(
            v
            for k, v in vars(module).items()
            if isinstance(v, type) and k.endswith("Agent") and v.__module__ == module.__name__
        )
        agent = cls(logs_dir=Path(tmp), model_name="openai/z-ai/glm-5.2")
        agent.populate_context_post_run(AgentContext())
        patched = json.loads((Path(tmp) / spans.TRAJECTORY_FILE).read_text(encoding="utf-8"))
    # Each agent step yields one llm span, in order.
    rows = [r for r in spans.from_atif(patched, "0" * 32, floor=0.0) if r["type"] == "llm"]
    got = [json.loads(r["attrs"]).get(spans.EXTRA_REQUEST_TOOLS) for r in rows]
    expected: list = [None] * len(agent_steps)
    expected[first], expected[second] = ["first"], ["first", "second"]
    failures = []
    if got != expected:
        failures.append(f"{runtime} 샘플 llm span 의 request_tools 가 {got!r} 다 ({expected!r})")
    definitions = patched["agent"].get("tool_definitions")
    if definitions != [{"type": "function", "function": tool}]:
        failures.append(
            f"{runtime} 의 agent.tool_definitions 가 첫 줄의 정의가 아니다: {definitions!r}"
        )
    return failures


def _first_unpaired() -> list[str]:
    """Even when the first call called no tool and has no pair, the definitions it sent are the
    session definitions."""
    first = {"name": "first", "parameters": {"type": "object"}}
    later = {"name": "later", "parameters": {"type": "object"}}
    with tempfile.TemporaryDirectory() as tmp:
        shutil.copytree(SAMPLES / "claude-code" / "agent", tmp, dirs_exist_ok=True)
        trajectory = json.loads((Path(tmp) / spans.TRAJECTORY_FILE).read_text(encoding="utf-8"))
        agent_steps = [s for s in trajectory["steps"] if s.get("source") == "agent"]
        index = next(i for i, s in enumerate(agent_steps) if len(s.get("tool_calls") or []) == 1)
        call = agent_steps[index]["tool_calls"][0]["tool_call_id"]
        lines = [
            {"calls": [], "tools": ["first"], "definitions": [first]},
            {"calls": [call], "tools": ["later"], "definitions": [later]},
        ]
        path = Path(tmp) / claude_code_agent.REQUEST_TOOLS_FILE
        path.write_text("".join(json.dumps(line) + "\n" for line in lines))
        agent = claude_code_agent.ClaudeCodeAgent(logs_dir=Path(tmp), model_name="anthropic/x")
        agent.populate_context_post_run(AgentContext())
        patched = json.loads((Path(tmp) / spans.TRAJECTORY_FILE).read_text(encoding="utf-8"))
    step = [s for s in patched["steps"] if s.get("source") == "agent"][index]
    failures = []
    session = patched["agent"].get("tool_definitions")
    if session != [{"type": "function", "function": first}]:
        failures.append(f"짝 없는 첫 호출의 정의가 세션 정의가 아니다: {session!r}")
    changed = (step.get("extra") or {}).get(spans.EXTRA_NAMESPACE, {}).get("tool_definitions")
    if changed != [{"type": "function", "function": later}]:
        failures.append(f"정의가 바뀐 첫 짝 스텝에 바뀐 정의가 없다: {changed!r}")
    return failures


def _patched_claude(lines: list[dict], session: list | None = None) -> tuple[dict, list[dict]]:
    """ATIF of the claude-code sample with lines added, after post-run processing, and its steps."""
    with tempfile.TemporaryDirectory() as tmp:
        shutil.copytree(SAMPLES / "claude-code" / "agent", tmp, dirs_exist_ok=True)
        path = Path(tmp) / spans.TRAJECTORY_FILE
        if session is not None:
            trajectory = json.loads(path.read_text(encoding="utf-8"))
            trajectory["agent"]["tool_definitions"] = session
            path.write_text(json.dumps(trajectory), encoding="utf-8")
        requests = Path(tmp) / claude_code_agent.REQUEST_TOOLS_FILE
        requests.write_text("".join(json.dumps(line) + "\n" for line in lines))
        agent = claude_code_agent.ClaudeCodeAgent(logs_dir=Path(tmp), model_name="anthropic/x")
        agent.populate_context_post_run(AgentContext())
        patched = json.loads(path.read_text(encoding="utf-8"))
    return patched, [s for s in patched["steps"] if s.get("source") == "agent"]


def _partial_and_unknown_first() -> list[str]:
    """A line is used even when only some of a step's call ids are in it, and when the first line
    does not know the tools, the ATIF session definitions stay."""
    sample = json.loads((SAMPLES / "claude-code" / "agent" / spans.TRAJECTORY_FILE).read_text())
    steps = [s for s in sample["steps"] if s.get("source") == "agent"]
    multi = next(i for i, s in enumerate(steps) if len(s.get("tool_calls") or []) > 1)
    ids = [c["tool_call_id"] for c in steps[multi]["tool_calls"]]
    known = [{"type": "function", "function": {"name": "known"}}]
    later = {"name": "later", "parameters": {"type": "object"}}
    lines = [{"calls": []}, {"calls": ids[:1], "tools": ["later"], "definitions": [later]}]
    patched, agent_steps = _patched_claude(lines, session=known)
    failures = []
    requested = (agent_steps[multi].get("extra") or {}).get(spans.EXTRA_NAMESPACE, {})
    if requested.get(spans.EXTRA_REQUEST_TOOLS) != ["later"]:
        failures.append(f"일부 id 만 줄에 있는 스텝이 비었다: {requested!r}")
    single = next(i for i, s in enumerate(steps) if len(s.get("tool_calls") or []) == 1)
    lines = [
        {"calls": []},
        {
            "calls": [steps[single]["tool_calls"][0]["tool_call_id"]],
            "tools": ["later"],
            "definitions": [later],
        },
    ]
    patched, _ = _patched_claude(lines, session=known)
    session = patched["agent"].get("tool_definitions")
    if session != known:
        failures.append(f"첫 줄이 tools 를 모르는데 세션 정의가 바뀌었다: {session!r}")
    # A later call's definitions are not promoted when the first line's cannot be converted.
    lines[0] = {"calls": [], "tools": ["web_search"], "definitions": [{"type": "web_search"}]}
    patched, _ = _patched_claude(lines)
    promoted = patched["agent"].get("tool_definitions")
    if promoted is not None:
        failures.append(f"첫 정의를 옮기지 못했는데 세션 정의가 실렸다: {promoted!r}")
    return failures


def _receiver_process() -> list[str]:
    """Runs the start command in a real bash to check that the PID file points to node and that
    stopping halts it. The fake node execs into `sleep`, so the name tells which process it is."""
    if not Path("/proc").is_dir():
        print("SKIP: /proc 이 없어 수신기 프로세스를 보지 못했다")
        return []
    failures = []
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        (home / ".nvm").mkdir()
        (home / ".nvm" / "nvm.sh").write_text("nvm() { :; }\n")
        (home / "bin").mkdir()
        node = home / "bin" / "node"
        node.write_text("#!/bin/sh\nexec sleep 30\n")
        node.chmod(0o755)
        shell_env = {"HOME": tmp, "PATH": f"{tmp}/bin:/usr/bin:/bin"}
        pid_file = home / "receiver.pid"
        with mock.patch.object(openclaw_agent, "RECEIVER_PID", str(pid_file)):
            start = openclaw_agent._receiver_command(True)
            stop = openclaw_agent._receiver_command(False)
        subprocess.run(["bash", "-c", start], env=shell_env, check=True, timeout=10)
        pid = int(pid_file.read_text())
        try:
            name = b""
            for _ in range(50):
                with contextlib.suppress(OSError):
                    name = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")[0]
                if name == b"sleep":
                    break
                time.sleep(0.1)
            if name != b"sleep":
                failures.append(f"수신기 PID 파일이 node 가 아닌 {name!r} 를 가리킨다")
            subprocess.run(["bash", "-c", stop], env=shell_env, timeout=10)
            for _ in range(30):
                stat = Path(f"/proc/{pid}/stat")
                if not stat.exists() or stat.read_text().split(") ")[1].startswith("Z"):
                    break
                time.sleep(0.1)
            else:
                failures.append("내리기 명령 뒤에도 수신기가 살아 있다")
            if pid_file.exists():
                failures.append("내리기 명령이 PID 파일을 지우지 않는다")
        finally:
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, 9)
    return failures


def _receiver_lifecycle() -> list[str]:
    """Start and stop of the openclaw receiver, stop on cancel, and a failed install's record."""
    failures = _receiver_process()

    # The receiver stops even when a timeout cancels the agent command.
    with tempfile.TemporaryDirectory() as tmp:
        agent = openclaw_agent.OpenClawAgent(
            logs_dir=Path(tmp), model_name="openai/z-ai/glm-5.2", extra_env=GATEWAY
        )
        agent._otel_installed = True
        env = _StubEnv(cancel=openclaw_agent.AGENT_COMMAND)
        _run(agent, env)
    commands = [c for c, _ in env.execs]
    agent_at = next(i for i, c in enumerate(commands) if openclaw_agent.AGENT_COMMAND in c)
    if not any(f'kill "$(cat {openclaw_agent.RECEIVER_PID})"' in c for c in commands[agent_at:]):
        failures.append("취소된 openclaw 실행이 수신기를 내리지 않는다")
    # Only for the agent command; one per exec would collide on the port and the PID file.
    started = sum(f"nohup node {openclaw_agent.REQUEST_TOOLS_REMOTE} " in c for c in commands)
    if started != 1:
        failures.append(f"openclaw 실행 하나에 수신기를 {started} 번 띄운다")

    # A failed receiver start does not stop the run.
    with tempfile.TemporaryDirectory() as tmp:
        agent = openclaw_agent.OpenClawAgent(
            logs_dir=Path(tmp), model_name="openai/z-ai/glm-5.2", extra_env=GATEWAY
        )
        agent._otel_installed = True
        env = _StubEnv(fail="nohup node")
        try:
            _run(agent, env)
        except Exception as exc:
            failures.append(f"수신기 띄우기 실패가 실행을 멈춘다: {type(exc).__name__}: {exc}")
    if not any(openclaw_agent.AGENT_COMMAND in c for c, _ in env.execs):
        failures.append("수신기 띄우기가 실패하자 에이전트 명령을 돌리지 않는다")

    # A failed plugin install is recorded as not received.
    with (
        tempfile.TemporaryDirectory() as tmp,
        mock.patch.object(OpenClaw, "install", mock.AsyncMock()),
    ):
        agent = openclaw_agent.OpenClawAgent(logs_dir=Path(tmp), model_name="openai/z-ai/glm-5.2")
        asyncio.run(agent.install(_StubEnv(fail="openclaw plugins install")))
    if agent._otel_installed:
        failures.append("플러그인 설치가 실패했는데 받은 것으로 적는다")
    return failures


def _codex_unchanged() -> list[str]:
    """The codex command stays unchanged without the gateway address or key in env, or without the
    piece merging stderr in the upstream command."""
    upstream = "codex exec --model m -- 'fix it' 2>&1 </dev/null | tee /logs/agent/codex.txt"
    cases = (
        ("주소 없음", upstream, {"OPENAI_API_KEY": GATEWAY["OPENAI_API_KEY"]}),
        ("키 없음", upstream, {"OPENAI_BASE_URL": GATEWAY["OPENAI_BASE_URL"]}),
        ("합치는 조각 없음", upstream.replace("2>&1 ", ""), dict(GATEWAY)),
    )
    failures = []
    for label, command, env in cases:
        if codex_agent._recording_requests(command, env) != (command, env):
            failures.append(f"{label}인 codex 명령을 바꾼다")
    return failures


def main() -> int:
    failures = _wiring()
    for module, runtime in (
        (claude_code_agent, "claude-code"),
        (codex_agent, "codex"),
        (openclaw_agent, "openclaw"),
    ):
        failures.extend(_paired(module, runtime))
    failures.extend(_first_unpaired())
    failures.extend(_partial_and_unknown_first())
    failures.extend(_receiver_lifecycle())
    failures.extend(_codex_unchanged())
    node = shutil.which("node")
    if node is None:
        print("SKIP: node 가 없어 추출 스크립트를 돌리지 못했다")
    else:
        failures.extend(_claude_script(node))
        failures.extend(_codex_script(node))
        failures.extend(_openclaw_script(node))

    for line in failures:
        print(f"FAIL: {line}")
    if failures:
        return 1
    scripts = "추출 스크립트 셋의 줄과 body 미보존, TERM 뒤 마지막 줄, " if node else ""
    print(
        f"OK: 세 어댑터의 body 기록 설정, {scripts}호출 id 로 스텝에 싣기, "
        "짝 없는 첫 호출의 세션 정의, 일부 id 의 짝, 첫 호출 정의 모름, 잘린 정의 제외, "
        "수신기 띄우기·내리기와 취소 뒤 내리기, 수신기는 에이전트 명령에만, 수신기 실패 뒤 계속, "
        "플러그인 설치 실패 기록, codex 를 바꾸지 않는 조건, codex 필터의 thread 별 짝"
    )
    return 0


if __name__ == "__main__":
    os.chdir(HERE.parent)
    sys.exit(main())
