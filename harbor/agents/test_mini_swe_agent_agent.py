#!/usr/bin/env python3
"""Offline regression tests for MiniSweAgentAgent's tool result correction.

The sample (`samples/mini-swe-agent/agent/`) is a real trial's original dump, turned into ATIF by
upstream before the adapter's correction runs. Fork `to_atif` must yield the same steps.

SKIP (exit 0) when harbor is not installed.
Run: python3 agents/test_mini_swe_agent_agent.py
"""

import asyncio
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

try:
    import harbor  # noqa: F401
except ImportError as exc:  # pragma: no cover - harbor not installed in the dev environment
    print(f"SKIP: harbor 가 없습니다 ({exc})")
    sys.exit(0)

import spans  # noqa: E402
from harbor.agents.factory import AgentFactory  # noqa: E402
from harbor.agents.installed.mini_swe_agent import MiniSweAgent  # noqa: E402
from harbor.environments.base import ExecResult  # noqa: E402
from harbor.models.agent.context import AgentContext  # noqa: E402
from harbor.models.trial.config import AgentConfig  # noqa: E402

from agents import mini_swe_agent_agent  # noqa: E402
from agents.mini_swe_agent_agent import DUMP_FILE, MiniSweAgentAgent  # noqa: E402
from studio.fork.harnesses import request_messages  # noqa: E402
from studio.fork.harnesses.mini_swe_agent import (  # noqa: E402
    BASH_TOOL,
    MODEL_CLASS,
    model_install_command,
    to_atif,
)
from studio.services.runs import RUNTIMES, _agent_kwargs  # noqa: E402

SAMPLE = HERE.parent / "samples" / "mini-swe-agent" / "agent" / DUMP_FILE
TRACE = "0" * 32


def _converted(dump: dict | None = None) -> tuple[dict, AgentContext]:
    """ATIF and context after passing the original dump (the sample
    by default) through post-run processing."""
    with tempfile.TemporaryDirectory() as tmp:
        if dump is None:
            shutil.copy(SAMPLE, Path(tmp) / DUMP_FILE)
        else:
            (Path(tmp) / DUMP_FILE).write_text(json.dumps(dump), encoding="utf-8")
        agent = MiniSweAgentAgent(logs_dir=Path(tmp), model_name="openai/z-ai/glm-5.2")
        context = AgentContext()
        agent.populate_context_post_run(context)
        trajectory = json.loads((Path(tmp) / spans.TRAJECTORY_FILE).read_text(encoding="utf-8"))
    return trajectory, context


def _results(trajectory: dict) -> list[dict]:
    return [
        result
        for step in trajectory.get("steps") or []
        for result in ((step.get("observation") or {}).get("results") or [])
    ]


def _call(call_id: str) -> dict:
    return {"id": call_id, "type": "function", "function": {"name": "bash", "arguments": "{}"}}


def _tool(call_id: str, content: str, returncode: int) -> dict:
    return {
        "role": "tool",
        "tool_call_id": call_id,
        "content": content,
        "extra": {"returncode": returncode},
    }


def _dump(*messages: dict) -> dict:
    """An original dump prefixed with system and first user messages; upstream
    attaches user messages from the second on as results."""
    head = [{"role": "system", "content": "s"}, {"role": "user", "content": "task"}]
    return {"info": {}, "messages": head + list(messages)}


def _pairs(dump: dict) -> list[tuple]:
    """(joined call id, `ok`) in ATIF result order; results that
    could not be joined have id None."""
    trajectory, _ = _converted(dump)
    return [
        (result.get("source_call_id"), ((result.get("extra") or {}).get("studio") or {}).get("ok"))
        for result in _results(trajectory)
    ]


class _RecordingEnv:
    """Records the commands upstream `install` and `run` send."""

    default_user = None

    class capabilities:  # noqa: N801 - attribute name upstream reads
        mounted = True

    def __init__(self) -> None:
        self.commands: list[str] = []
        self.envs: list[dict[str, str]] = []

    async def exec(self, command=None, env=None, **_kw):
        self.commands.append(command or "")
        self.envs.append(dict(env or {}))
        return ExecResult(stdout="", stderr="", return_code=0)


# Task text containing `-c mini` and `--exit-immediately`; an edit spilling into the text shows up.
TASK = "fix it: mini-swe-agent -c mini --exit-immediately"


def _mini_argv(config_specs: list[str] | None, session_id: str | None) -> list[str]:
    """The mini-swe-agent command upstream `run` produced, split
    into arguments the way a shell splits it."""
    env = _RecordingEnv()
    with tempfile.TemporaryDirectory() as tmp:
        agent = MiniSweAgentAgent(
            logs_dir=Path(tmp), model_name="openai/gpt-5", config_specs=config_specs
        )
        agent.session_id = session_id
        asyncio.run(agent.run(TASK, env, AgentContext()))
    [line] = [
        line
        for command in env.commands
        for line in command.splitlines()
        if mini_swe_agent_agent.RUN_COMMAND in line
    ]
    argv = shlex.split(line)
    return argv[argv.index("mini-swe-agent") : argv.index("--exit-immediately") + 1]


def _config_specs() -> list[str]:
    failures = []
    specs = ["swebench", "agent.step_limit=100", "model.model_kwargs.temperature=0"]
    os.environ.setdefault("OPENAI_API_KEY", "not-a-real-key")
    header = "model.model_kwargs.extra_headers.X-Session-ID=s"
    custom = "/tmp/mswea-config/custom.yaml"
    timeout = "model.model_kwargs.timeout=3600"
    # harbor 0.25.0 `MiniSweAgent.run` always starts with `-c mini` and the litellm timeout.
    cases = (("s", ["mini", timeout, custom, header]), (None, ["mini", timeout, custom]))
    for session_id, upstream in cases:
        expected = [*upstream, *specs]
        argv = _mini_argv(specs, session_id)
        if _given(argv) != expected:
            failures.append(f"session_id={session_id!r}: -c 목록이 {_given(argv)!r} 다")
        if argv[-3:] != ["--environment-class", "local", "--exit-immediately"]:
            failures.append(f"session_id={session_id!r}: 끝이 {argv[-3:]!r} 다")
        if f"--task={TASK}" not in argv:
            failures.append(f"session_id={session_id!r}: 과제 문장이 바뀌었다")
        plain = _mini_argv(None, session_id)
        if _given(plain) != upstream or "--environment-class" in plain:
            failures.append(f"session_id={session_id!r}: 목록 없이도 명령이 바뀌었다: {plain!r}")
    return failures


def _bashrc() -> list[str]:
    """Only the run command reads `.bashrc` before `mini-swe-agent --yolo`, and that prefix exits 0
    even with a home directory that has no `.bashrc`. Children mini-swe-agent starts with `/bin/sh`
    inherit the environment."""
    failures = []
    os.environ.setdefault("OPENAI_API_KEY", "not-a-real-key")
    env = _RecordingEnv()
    with tempfile.TemporaryDirectory() as tmp:
        agent = MiniSweAgentAgent(logs_dir=Path(tmp), model_name="openai/gpt-5")
        asyncio.run(agent.install(env))
        installs = list(env.commands)
        asyncio.run(agent.run(TASK, env, AgentContext()))
    read = mini_swe_agent_agent.READ_BASHRC
    run_lines = [
        line
        for command in env.commands[len(installs) :]
        for line in command.splitlines()
        if mini_swe_agent_agent.RUN_COMMAND in line
    ]
    if len(run_lines) != 1 or not (
        read in run_lines[0]
        and run_lines[0].index(read) < run_lines[0].index(mini_swe_agent_agent.RUN_COMMAND)
    ):
        failures.append(f"실행 명령의 앞에서 .bashrc 를 읽지 않는다: {run_lines!r}")
    if any(read in command for command in installs):
        failures.append("설치 명령도 .bashrc 를 읽는다")

    # Single quotes make the child sh expand it, not the parent
    # bash; without export it is empty and fails.
    probe = "sh -c 'echo $STUDIO_BASHRC_PROBE'"
    with tempfile.TemporaryDirectory() as home:
        # Only the prefix, so its own exit code is seen.
        bare = subprocess.run(
            ["bash", "-c", read.rstrip().rstrip(";")],
            env={"HOME": home, "PATH": os.environ["PATH"]},
            capture_output=True,
            text=True,
        )
        if bare.returncode != 0 or bare.stdout.strip():
            failures.append(
                f".bashrc 가 없는 HOME 에서 {bare.returncode} 로 끝난다: {bare.stderr!r}"
            )
        Path(home, ".bashrc").write_text("export STUDIO_BASHRC_PROBE=testbed\n", encoding="utf-8")
        given = subprocess.run(
            ["bash", "-c", read + probe],
            env={"HOME": home, "PATH": os.environ["PATH"]},
            capture_output=True,
            text=True,
        )
        if given.stdout.strip() != "testbed":
            failures.append(f"자식 sh 가 .bashrc 의 환경을 물려받지 않는다: {given.stdout!r}")
    return failures


def _given(argv: list[str]) -> list[str]:
    return [argv[i + 1] for i, arg in enumerate(argv) if arg == "-c"]


def _requested() -> list[str]:
    """llm span tools and session definitions per model class, and agreement with fork `to_atif`.
    The sample's erased `model_type` is set to check four classes."""
    failures = []
    keys = (spans.EXTRA_REQUEST_TOOL_FORMAT, spans.EXTRA_REQUEST_TOOLS)
    models = "minisweagent.models."
    cases = {
        f"{models}litellm_model.LitellmModel": (
            {"request_tool_format": "native", "request_tools": ["bash"]},
            [BASH_TOOL],
        ),
        f"{models}litellm_response_model.LitellmResponseModel": (
            {"request_tool_format": "native", "request_tools": ["bash"]},
            [BASH_TOOL],
        ),
        f"{models}litellm_textbased_model.LitellmTextbasedModel": (
            {"request_tool_format": "text"},
            None,
        ),
        "my_models.Custom": ({}, None),
    }
    for model_type, (expected, definitions) in cases.items():
        dump = json.loads(SAMPLE.read_text(encoding="utf-8"))
        dump["info"]["config"]["model_type"] = model_type
        trajectory, _ = _converted(dump)
        attrs = [
            {k: v for k, v in json.loads(row["attrs"]).items() if k in keys}
            for row in spans.from_atif(trajectory, TRACE, floor=0.0)
            if row["type"] == "llm"
        ]
        if not attrs or any(a != expected for a in attrs):
            failures.append(f"{model_type}: llm span 의 tools 가 {attrs[:1]!r} 다 ({expected!r})")
        if trajectory["agent"].get("tool_definitions") != definitions:
            failures.append(
                f"{model_type}: 세션 정의가 {trajectory['agent'].get('tool_definitions')!r} 다"
            )
        forked = to_atif(dump, session_id="s")
        if forked["steps"] != trajectory["steps"]:
            failures.append(f"{model_type}: fork 의 `to_atif` 가 다른 스텝을 낸다")
        if forked["agent"].get("tool_definitions") != definitions:
            failures.append(f"{model_type}: fork 의 `to_atif` 가 다른 세션 정의를 낸다")
    return failures


def _served_models() -> list[str]:
    """In a router run's dump, each call's handling model stays as the span's `served_model` and a
    cost at that model's price."""
    failures = []
    dump = json.loads(SAMPLE.read_text(encoding="utf-8"))
    dump["info"]["config"]["model"]["model_name"] = "litellm_proxy/router-length"
    calls = [m for m in dump["messages"] if m.get("role") == "assistant"]
    picked = ["litellm_proxy/slimwise-p0", "litellm_proxy/slimwise-p50"]
    for index, message in enumerate(calls):
        message["extra"]["response"]["model"] = picked[index % 2]
    del calls[-1]["extra"]["response"]["model"]
    wanted = [picked[i % 2] for i in range(len(calls) - 1)] + ["litellm_proxy/router-length"]

    trajectory, _ = _converted(dump)
    got = [s.get("model_name") for s in trajectory["steps"] if s.get("source") == "agent"]
    if got != wanted:
        failures.append(f"스텝 모델이 응답 모델을 따르지 않는다: {got!r}")
    forked = to_atif(dump, session_id="s")
    if [s.get("model_name") for s in forked["steps"] if s.get("source") == "agent"] != wanted:
        failures.append("fork 의 `to_atif` 스텝 모델이 일반 run 과 다르다")

    p0 = {"input": 1e-6, "output": 2e-6, "cache_read": 1e-7}
    p50 = {"input": 3e-6, "output": 4e-6, "cache_read": 3e-7}
    served = {
        "slimwise-p0": {"model": "lab/slimwise-p0", "pricing": p0},
        "slimwise-p50": {"model": "lab/slimwise-p50", "pricing": p50},
    }
    rows = spans.priced(spans.from_atif(trajectory, TRACE, floor=0.0), None, served)
    llm = [json.loads(row["attrs"]) for row in rows if row["type"] == "llm"]
    seen = [attrs.get(spans.SERVED_MODEL) for attrs in llm]
    expected = [f"lab/{name.rsplit('/', 1)[-1]}" for name in wanted[:-1]] + [None]
    if seen != expected:
        failures.append(f"span 의 served_model 이 {seen!r} 다")
    for attrs, name in zip(llm, wanted, strict=True):
        usage = attrs.get("usage") or {}
        rate = {"litellm_proxy/slimwise-p0": p0, "litellm_proxy/slimwise-p50": p50}.get(name)
        if rate is None or not usage.get("input"):
            continue
        cached = min(usage.get("cache_read") or 0, usage["input"])
        cost = (
            (usage["input"] - cached) * rate["input"]
            + cached * rate["cache_read"]
            + (usage.get("output") or 0) * rate["output"]
        )
        if abs((usage.get("cost") or 0) - cost) > 1e-12:
            failures.append(f"{name} span 의 비용이 그 모델 단가가 아니다: {usage.get('cost')!r}")
            break
    return failures


def _response_ids() -> list[str]:
    """Each call's response `id` stays as the llm span's
    `response_id`, and fork `to_atif` matches."""
    failures = []
    dump = json.loads(SAMPLE.read_text(encoding="utf-8"))
    calls = [m for m in dump["messages"] if m.get("role") == "assistant"]
    for index, message in enumerate(calls):
        message["extra"]["response"]["id"] = f"chatcmpl-{index}"
    del calls[1]["extra"]["response"]["id"]
    wanted = [f"chatcmpl-{i}" for i in range(len(calls))]
    wanted[1] = None

    trajectory, _ = _converted(dump)
    got = [
        json.loads(row["attrs"]).get(spans.EXTRA_RESPONSE_ID)
        for row in spans.from_atif(trajectory, TRACE, floor=0.0)
        if row["type"] == "llm"
    ]
    if got != wanted:
        failures.append(f"llm span 의 응답 id 가 {got!r} 다 ({wanted!r})")
    forked = to_atif(dump, session_id="s")
    ours = [
        ((s.get("extra") or {}).get("studio") or {}).get("response_id")
        for s in forked["steps"]
        if s.get("source") == "agent"
    ]
    if ours != wanted:
        failures.append(f"fork 의 `to_atif` 응답 id 가 일반 run 과 다르다: {ours!r}")
    return failures


def _inputs() -> list[str]:
    """Each llm span carries only the new messages its call sent, and joined with the previous span
    they are all the messages sent."""
    failures = []
    dump = json.loads(SAMPLE.read_text(encoding="utf-8"))
    messages = dump["messages"]
    wanted = [
        request_messages.chat_messages(messages[:index])
        for index, message in enumerate(messages)
        if message.get("role") == "assistant"
    ]
    trajectory, _ = _converted(dump)
    rows = [row for row in spans.from_atif(trajectory, TRACE, floor=0.0) if row["type"] == "llm"]
    joined: list = []
    got = []
    for row in rows:
        prefix = json.loads(row["attrs"]).get(spans.INPUT_PREFIX_SPAN_ID)
        joined = (joined if prefix else []) + json.loads(row["input"])
        got.append(joined)
    if len(got) != len(wanted) or got != wanted:
        failures.append(f"llm span 의 messages 를 이은 값이 호출마다 보낸 것과 다르다 ({len(got)})")
    if [bool(json.loads(row["attrs"]).get(spans.INPUT_PREFIX_SPAN_ID)) for row in rows][:2] != [
        False,
        True,
    ]:
        failures.append("둘째 호출이 첫 호출의 span 을 잇지 않는다")
    return failures


def _call_windows() -> list[str]:
    """An llm span runs from its call's start (the previous tool
    result's time) until the response arrives."""
    failures = []

    def reply(call_id: str, at: float) -> dict:
        return {
            "role": "assistant",
            "content": "",
            "tool_calls": [_call(call_id)],
            "extra": {"timestamp": at},
        }

    def result(call_id: str, at: float) -> dict:
        return {**_tool(call_id, "ok", 0), "extra": {"returncode": 0, "timestamp": at}}

    dump = _dump(
        reply("c1", 100.0),
        result("c1", 101.0),
        reply("c2", 130.0),
        result("c2", 131.0),
        reply("c3", 133.0),
        result("c3", 134.0),
    )
    wanted = [(100.0, 100.0), (101.0, 130.0), (131.0, 133.0)]
    trajectory, _ = _converted(dump)
    got = [
        (row["start"], row["end"])
        for row in spans.from_atif(trajectory, TRACE, floor=0.0)
        if row["type"] == "llm"
    ]
    if got != wanted:
        failures.append(f"llm span 구간이 {got!r} 다 ({wanted!r})")
    forked = [
        (row["start"], row["end"])
        for row in spans.from_atif(to_atif(dump, session_id="s"), TRACE, floor=0.0)
        if row["type"] == "llm"
    ]
    if forked != wanted:
        failures.append(f"fork 의 `to_atif` llm span 구간이 {forked!r} 다 ({wanted!r})")
    # A copied result's time belongs to the original run, so the first new call's start is unknown.
    resumed = [
        (row["start"], row["end"])
        for row in spans.from_atif(to_atif(dump, session_id="s", copied=4), TRACE, floor=0.0)
        if row["type"] == "llm"
    ]
    if resumed != [(130.0, 130.0), (131.0, 133.0)]:
        failures.append(f"복사 뒤 첫 호출이 복사된 시각에서 시작한다: {resumed!r}")
    return failures


def _model_class() -> list[str]:
    """Install writes the module, and the run command sets a config
    picking that class after `-c mini`."""
    failures = []
    os.environ.setdefault("OPENAI_API_KEY", "not-a-real-key")
    env = _RecordingEnv()
    with tempfile.TemporaryDirectory() as tmp:
        agent = MiniSweAgentAgent(logs_dir=Path(tmp), model_name="openai/gpt-5")
        agent.session_id = "s"

        async def no_system_tools(*_a, **_kw):
            return None

        with mock.patch.object(MiniSweAgent, "ensure_system_dependencies", no_system_tools):
            asyncio.run(agent.install(env))
        asyncio.run(agent.run("task", env, AgentContext()))

    installs = [i for i, c in enumerate(env.commands) if model_install_command() in c]
    upstream = [i for i, c in enumerate(env.commands) if "uv tool install " in c]
    if not installs or not upstream or installs[0] < upstream[0]:
        failures.append(f"모듈 설치가 상류 설치 뒤에 없다: {installs!r}, {upstream!r}")
    written = [c for c in env.commands if "/tmp/mswea-config/custom.yaml" in c and "cat >" in c]
    if not written or f"model_class: {MODEL_CLASS}" not in written[0]:
        failures.append(f"설정 파일에 model_class 가 없다: {written!r}")
    [line] = [
        line for c in env.commands for line in c.splitlines() if "mini-swe-agent --yolo " in line
    ]
    argv = shlex.split(line)
    given = [argv[i + 1] for i, arg in enumerate(argv) if arg == "-c"]
    if given[:1] != ["mini"] or "/tmp/mswea-config/custom.yaml" not in given:
        failures.append(f"-c 목록이 {given!r} 다")

    with tempfile.TemporaryDirectory() as tmp:
        kept = MiniSweAgentAgent(
            logs_dir=Path(tmp), model_name="openai/gpt-5", config={"agent": {"step_limit": 5}}
        )
    if "model_class" in (kept._config_yaml or ""):
        failures.append("상류 config 를 받은 생성이 그 설정을 덮었다")
    return failures


def _gateway_key() -> list[str]:
    """A key from `agents[].env` never appears as text in the config file or command, where it
    would remain in the trial log; the run env name stays `OPENAI_API_KEY`."""
    key = "sk-gateway-not-a-real-key"
    env = _RecordingEnv()
    with tempfile.TemporaryDirectory() as tmp:
        agent = MiniSweAgentAgent(
            logs_dir=Path(tmp),
            model_name="litellm_proxy/z-ai/glm-5.2",
            extra_env={"OPENAI_API_KEY": key, "OPENAI_BASE_URL": "https://gateway.invalid/v1"},
        )
        asyncio.run(agent.run("task", env, AgentContext()))
    failures = []
    if any(key in command for command in env.commands):
        failures.append("키가 명령에 글자로 실렸다")
    [run_env] = [
        e for c, e in zip(env.commands, env.envs, strict=True) if "mini-swe-agent --yolo " in c
    ]
    if run_env.get("OPENAI_API_KEY") != key or "MSWEA_API_KEY" in run_env:
        failures.append(f"실행 env 의 키 이름이 {sorted(run_env)!r} 다")
    return failures


def _preflight() -> list[str]:
    """Runs harbor's job start check (`AgentFactory.run_preflight`) with the kwargs Studio sets for
    this runtime; unknown names are rejected."""
    runtime = RUNTIMES["mini-swe-agent"]
    payload = SimpleNamespace(agent_version="2.4.6", config_specs=["swebench"], agent_options=None)
    kwargs = _agent_kwargs(runtime, None, payload, {}) or {}

    def preflight(given: dict) -> None:
        config = AgentConfig(
            name=runtime.agent, model_name="litellm_proxy/z-ai/glm-5.2", kwargs=given
        )
        AgentFactory.run_preflight(config, skip_credential_checks=True)

    failures = []
    if set(kwargs) != {"version", "config_specs"}:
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
    failures.extend(_gateway_key())

    # A user message attached as a result must not take a tool message with the same content.
    same = _pairs(
        _dump(
            {"role": "assistant", "content": "", "tool_calls": [_call("A"), _call("B")]},
            {"role": "user", "content": "same"},
            _tool("A", "same", 1),
            _tool("B", "same", 0),
        )
    )
    if same != [(None, None), ("A", False), ("B", True)]:
        failures.append(f"user 결과와 내용이 같은 tool 결과의 짝이 {same!r} 다")

    # The finish signal exception applies only to -1; even right before `Submitted`, 1 is a failure.
    submitted = _pairs(
        _dump(
            {"role": "assistant", "content": "", "tool_calls": [_call("A")]},
            _tool("A", "x", 1),
            {"role": "exit", "content": "", "extra": {"exit_status": "Submitted"}},
        )
    )
    if submitted != [("A", False)]:
        failures.append(f"Submitted 앞의 returncode 1 이 {submitted!r} 다 (실패여야 한다)")

    # A non-integer `returncode` leaves `ok` empty; bool would otherwise read as 1.
    for label, extra in (("없음", {}), ("true", {"returncode": True})):
        unknown = _pairs(
            _dump(
                {"role": "assistant", "content": "", "tool_calls": [_call("A")]},
                {"role": "tool", "tool_call_id": "A", "content": "x", "extra": extra},
            )
        )
        if unknown != [("A", None)]:
            failures.append(f"returncode {label} 인 결과의 짝이 {unknown!r} 다 (ok 가 비어야 한다)")

    # A tool message upstream dropped must not take a later result with the same content.
    dropped = _pairs(
        _dump(
            _tool("A", "x", 1),
            {"role": "assistant", "content": "", "tool_calls": [_call("A")]},
            _tool("A", "x", 0),
        )
    )
    if dropped != [("A", True)]:
        failures.append(f"버려진 앞 메시지가 뒤 결과의 ok 를 바꾼다: {dropped!r}")

    # A result whose id is not a call of this step must not skip the earlier call's pair, even when
    # its content matches a later call.
    orphan = _pairs(
        _dump(
            {"role": "assistant", "content": "", "tool_calls": [_call("A"), _call("B")]},
            _tool("Z", "x", 0),
            _tool("A", "a", 1),
            _tool("B", "x", 0),
        )
    )
    if orphan != [(None, None), ("A", False), ("B", True)]:
        failures.append(f"짝 없는 결과 뒤의 짝이 {orphan!r} 다")

    # When the last step is not an agent step, upstream drops the
    # result, as with a user after a system step.
    after_system = _pairs(
        _dump(
            {"role": "assistant", "content": ""},
            {"role": "system", "content": "s2"},
            {"role": "user", "content": "x"},
            {"role": "assistant", "content": "", "tool_calls": [_call("A")]},
            _tool("A", "x", 0),
        )
    )
    if after_system != [("A", True)]:
        failures.append(f"system 스텝 뒤에 버려진 결과가 짝을 가져간다: {after_system!r}")

    # Responses API shape. Only success goes on results upstream already joined, and without
    # `output` `extra.raw_output` is used as the content.
    responses = _pairs(
        _dump(
            {
                "object": "response",
                "output": [
                    {"type": "function_call", "call_id": "R1", "name": "bash", "arguments": "{}"},
                    {"type": "function_call", "call_id": "R2", "name": "bash", "arguments": "{}"},
                ],
            },
            {
                "type": "function_call_output",
                "call_id": "R1",
                "output": "ok",
                "extra": {"returncode": 0},
            },
            {
                "type": "function_call_output",
                "call_id": "R2",
                "extra": {"returncode": 2, "raw_output": "ro"},
            },
        )
    )
    if responses != [("R1", True), ("R2", False)]:
        failures.append(f"Responses API 결과의 짝이 {responses!r} 다")

    # Any disagreement leaves every step uncorrected, so pairing criteria do not mix.
    mismatched = {
        "steps": [
            {
                "source": "agent",
                "tool_calls": [{"tool_call_id": "A"}],
                "observation": {"results": [{"content": "a"}]},
            },
            {
                "source": "agent",
                "tool_calls": [{"tool_call_id": "B"}],
                "observation": {"results": [{"content": "changed"}]},
            },
        ]
    }
    original = _dump(
        {"role": "assistant", "content": "", "tool_calls": [_call("A")]},
        _tool("A", "a", 1),
        {"role": "assistant", "content": "", "tool_calls": [_call("B")]},
        _tool("B", "b", 0),
    )
    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / spans.TRAJECTORY_FILE).write_text(json.dumps(mismatched), encoding="utf-8")
        (Path(tmp) / DUMP_FILE).write_text(json.dumps(original), encoding="utf-8")
        patched = mini_swe_agent_agent._patched(
            Path(tmp) / spans.TRAJECTORY_FILE, Path(tmp) / DUMP_FILE
        )
    # Sent messages are attached separately, so only the results are checked.
    results = [step.get("observation") for step in (patched or mismatched)["steps"]]
    if results != [step.get("observation") for step in mismatched["steps"]]:
        failures.append("내용이 어긋난 ATIF 를 일부만 고친다")

    # For a model class in the table, results stay and only steps
    # get tools; the two corrections are separate.
    original["info"] = {"config": {"model_type": "minisweagent.models.litellm_model.LitellmModel"}}
    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / spans.TRAJECTORY_FILE).write_text(json.dumps(mismatched), encoding="utf-8")
        (Path(tmp) / DUMP_FILE).write_text(json.dumps(original), encoding="utf-8")
        patched = mini_swe_agent_agent._patched(
            Path(tmp) / spans.TRAJECTORY_FILE, Path(tmp) / DUMP_FILE
        )
    agent_steps = [s for s in (patched or {}).get("steps", []) if s.get("source") == "agent"]
    if (
        not agent_steps
        or any("source_call_id" in r for r in _results(patched))
        or any(s["extra"]["studio"].get("request_tools") != ["bash"] for s in agent_steps)
    ):
        failures.append(f"결과를 맞추지 못한 ATIF 에 tools 만 싣지 않았다: {patched!r}")

    trajectory, _ = _converted()
    results = _results(trajectory)
    linked = [result for result in results if result.get("source_call_id")]
    if len(results) != 16 or len(linked) != 16:
        failures.append(
            f"결과 {len(results)}개 중 {len(linked)}개만 호출에 이어진다 (16개 모두여야 한다)"
        )

    tools = [row for row in spans.from_atif(trajectory, TRACE, floor=0.0) if row["type"] == "tool"]
    empty = [row["span_id"] for row in tools if row["output"] in (None, "null", '""')]
    if len(tools) != 16 or empty:
        failures.append(
            f"tool span {len(tools)}개 중 출력이 빈 것이 {len(empty)}개다 (16개, 0개여야 한다)"
        )

    # 15 of 16 tool messages return 0; the -1 is the finish signal before a `Submitted` exit.
    oks = Counter(row["ok"] for row in tools)
    if oks != Counter({True: 16}):
        failures.append(f"tool span 의 ok 분포가 {dict(oks)!r} 다 ({{True: 16}} 여야 한다)")

    # Without the `exit` message in the same dump, that -1 is a
    # command that could not run, not a finish signal.
    dump = json.loads(SAMPLE.read_text(encoding="utf-8"))
    dump["messages"] = [m for m in dump["messages"] if m.get("role") != "exit"]
    unsubmitted, _ = _converted(dump)
    rows = spans.from_atif(unsubmitted, TRACE, floor=0.0)
    oks = Counter(row["ok"] for row in rows if row["type"] == "tool")
    if oks != Counter({True: 15, False: 1}):
        failures.append(
            f"exit 가 없는 -1 의 ok 분포가 {dict(oks)!r} 다 ({{True: 15, False: 1}} 여야 한다)"
        )

    forked = to_atif(json.loads(SAMPLE.read_text(encoding="utf-8")), session_id="s")
    if forked["steps"] != trajectory["steps"]:
        failures.append("fork 의 `to_atif` 가 일반 run 의 보정된 ATIF 와 다른 스텝을 낸다")

    failures.extend(_requested())
    failures.extend(_config_specs())
    failures.extend(_bashrc())
    failures.extend(_served_models())
    failures.extend(_response_ids())
    failures.extend(_call_windows())
    failures.extend(_inputs())
    failures.extend(_model_class())

    with mock.patch.object(mini_swe_agent_agent, "_patched", side_effect=ValueError("boom")):
        _, context = _converted()
    if not context.n_input_tokens or context.cost_usd is None:
        failures.append(
            "보정이 실패하면 상류의 토큰과 비용이 남지 않는다: "
            f"{context.n_input_tokens!r}, {context.cost_usd!r}"
        )

    for line in failures:
        print(f"FAIL: {line}")
    if not failures:
        print("OK: test_mini_swe_agent_agent")
    return 1 if failures else 0


if __name__ == "__main__":
    os.chdir(HERE.parent)
    sys.exit(main())
