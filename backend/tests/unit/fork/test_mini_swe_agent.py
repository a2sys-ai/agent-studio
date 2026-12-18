"""mini-swe-agent module: common fork tests, restoring original messages, replay comparison, ATIF
conversion and refusals.

The resume script runs with real mini-swe-agent; only the model call is faked
(`mini_fake/sitecustomize.py`).
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import importlib.metadata
import io
import json
import os
import runpy
import subprocess
import sys
import traceback
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import common
import pytest

pytest.importorskip("minisweagent")
from fakes import FIXTURES, steps

from studio.fork import ForkPoint, ForkSpec, ToolCall, load_trajectory, plan_fork, replay
from studio.fork.environment import ExecResult, Halt
from studio.fork.harnesses import MODULES, HarnessRejected, OriginalRollout
from studio.fork.harnesses.mini_swe_agent import (
    BASH_TOOL,
    BASH_TOOL_RESPONSE_API,
    MODEL_CLASS,
    MODEL_EOF,
    MODEL_MODULE,
    NATIVE_TOOLS,
    READ_BASHRC,
    RECORD,
    RUN_ENV,
    SYSTEM_PACKAGES,
    TESTED_VERSIONS,
    TEXT_MODELS,
    MiniSweAgentModule,
    _replace_calls,
    _steps,
    model_install_command,
    requested_tools,
    response_id,
    served_model,
    system_install,
    to_atif,
)
from studio.fork.spec import AgentSetup, AppendUserMessage, EditToolCall
from studio.fork.trajectory import Step, StepRef

FAKE = Path(__file__).parent / "mini_fake"
HARNESSES = Path(__file__).parents[3] / "src/studio/fork/harnesses"
EXECUTE = Path(__file__).parents[3] / "src/studio/fork/harnesses/mini_swe_agent_execute.py"
# The fixture's config text was erased, so real classes cannot take it; tests run with this config.
TEST_CONFIG = {
    "agent": {
        "system_template": "system",
        "instance_template": "{{task}}",
        "step_limit": 0,
        "cost_limit": 0.0,
        "output_path": "out/mini-swe-agent.trajectory.json",
        "mode": "yolo",
        "confirm_exit": False,
    },
    "agent_type": "minisweagent.agents.interactive.InteractiveAgent",
    "model": {
        "model_name": "recorded/model",
        "model_kwargs": {"extra_headers": {"X-Session-ID": "원래 trial"}},
        "cost_tracking": "ignore_errors",
        "observation_template": "{{ output.output }}",
    },
    "model_type": "minisweagent.models.litellm_model.LitellmModel",
    "environment": {"cwd": "", "env": {}, "timeout": 30},
    "environment_type": "minisweagent.environments.local.LocalEnvironment",
}


def native(fixture: str) -> dict[str, Any]:
    record = json.loads((FIXTURES / f"{fixture}.native.json").read_text())[0]
    record["info"]["config"] = copy.deepcopy(TEST_CONFIG)
    record["info"]["mini_version"] = next(iter(TESTED_VERSIONS))
    return record


def original_rollout(
    root: Path, fixture: str, record: dict[str, Any] | None = None
) -> OriginalRollout:
    files = root / "original-files"
    files.mkdir(parents=True, exist_ok=True)
    (files / RECORD).write_text(json.dumps(record or native(fixture), ensure_ascii=False))
    parts = json.loads((FIXTURES / f"{fixture}.json").read_text())
    return OriginalRollout(
        trajectory=tuple(parts),
        agent=AgentSetup(
            name="mini-swe-agent", version="2.4.6", ref=None, model="recorded/model", kwargs={}
        ),
        metadata={},
        files=files,
    )


class LocalEnvironment:
    """Uses one directory on this machine as the environment; only the resume script really runs.

    Install commands are only recorded; replay commands return empty output with exit code 0.
    """

    def __init__(self, root: Path, record: Path, *, in_process: bool = False) -> None:
        self.root = root
        self.record = record
        # Runs the resume script in this process to save a ~3 second import; the real process
        # path is covered by
        # `test_a_fork_of_a_trial_on_our_model_class_sends_no_provider_specific_fields`.
        self.in_process = in_process
        self.commands: list[str] = []
        self.halts: dict[str, Halt | None] = {}
        self.envs: dict[str, dict[str, str] | None] = {}
        # Exposes the modules the skipped install commands would write.
        self.python_path: list[str] = []

    def _path(self, path: str) -> Path:
        return self.root / path.lstrip("/")

    async def exec(
        self, command, *, cwd=None, env=None, user=None, timeout=None, halt=None
    ) -> ExecResult:
        self.commands.append(command)
        self.halts[command] = halt
        self.envs[command] = env
        if "execute.py" in command:
            output = command.split()[-1]
            await self.write_file(output, json.dumps({"output": "", "returncode": 0}))
            return ExecResult(exit_code=0, stdout="", stderr="")
        if "resume.py" not in command:
            return ExecResult(exit_code=0, stdout="", stderr="")
        script, payload = command.split()[-2:]
        if self.in_process:
            return await asyncio.to_thread(
                self._resume_here, self._path(script), self._path(payload), env or {}
            )
        environment = (
            os.environ
            | (env or {})
            | {
                "PYTHONPATH": os.pathsep.join([str(FAKE), *self.python_path]),
                "MINI_FAKE_RECORD": str(self.record),
            }
        )
        done = subprocess.run(
            [sys.executable, str(self._path(script)), str(self._path(payload))],
            cwd=self.root,
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )
        return ExecResult(exit_code=done.returncode, stdout=done.stdout, stderr=done.stderr)

    def _resume_here(self, script: Path, payload: Path, env: dict[str, str]) -> ExecResult:
        """Calls the script's `main` in this process with a new python's env, paths and fake model,
        then restores everything."""
        from minisweagent.models import litellm_model

        saved_env, saved_path, saved_cwd = dict(os.environ), list(sys.path), os.getcwd()
        saved_query = litellm_model.LitellmModel.query
        out, err = io.StringIO(), io.StringIO()
        code = 0
        os.environ.update(env | {"MINI_FAKE_RECORD": str(self.record)})
        sys.path[:0] = self.python_path
        os.chdir(self.root)
        try:
            runpy.run_path(str(FAKE / "sitecustomize.py"))
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                runpy.run_path(str(script), run_name="resume")["main"](str(payload))
        except SystemExit as stop:
            code = stop.code if isinstance(stop.code, int) else 1
        except Exception:
            traceback.print_exc(file=err)
            code = 1
        finally:
            litellm_model.LitellmModel.query = saved_query
            os.chdir(saved_cwd)
            sys.path[:] = saved_path
            os.environ.clear()
            os.environ.update(saved_env)
        return ExecResult(exit_code=code, stdout=out.getvalue(), stderr=err.getvalue())

    async def read_file(self, path: str) -> bytes:
        target = self._path(path)
        if not target.is_file():
            raise FileNotFoundError(path)
        return target.read_bytes()

    async def write_file(self, path: str, content: str | bytes) -> None:
        target = self._path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content.encode() if isinstance(content, str) else content)


class MiniKit:
    def __init__(self, fixture: str, point: int, tmp_path: Path) -> None:
        self.trajectory = steps(fixture)
        self.part = 0
        self.point = point
        self.original = original_rollout(tmp_path, fixture)
        self._record = tmp_path / "llm.jsonl"
        self._root = tmp_path / "container"
        self._first = 0

    def module(self, logs_dir: Path, original: OriginalRollout | None = None) -> MiniSweAgentModule:
        self._first = len(self._calls())
        return MiniSweAgentModule(original or self.original, logs_dir)

    def environment(self) -> LocalEnvironment:
        self.last = LocalEnvironment(self._root, self._record, in_process=True)
        return self.last

    def _calls(self) -> list[dict[str, Any]]:
        if not self._record.is_file():
            return []
        return [json.loads(line) for line in self._record.read_text().splitlines()]

    def received(self) -> list[dict[str, Any]]:
        """Messages the model received: tool results as user text,
        responses as text and call args."""
        received = []
        for message in self._calls()[self._first]["messages"]:
            role = message["role"]
            if role == "assistant":
                calls = [c["function"]["arguments"] for c in message.get("tool_calls") or []]
                content = "\n".join([message.get("content") or "", *calls])
                received.append({"role": "assistant", "content": content})
            else:
                role = "user" if role == "tool" else role
                received.append({"role": role, "content": message["content"]})
        return received

    def model(self) -> str:
        return self._calls()[-1]["model"]

    def observation(self, step: dict[str, Any]) -> str:
        """One tool message per call, so the last thing the model receives is the last result."""
        return step["observation"]["results"][-1]["content"]

    def edited(self, call: ToolCall, command: str) -> dict[str, Any]:
        return {"command": f"echo {command}"}

    def responses(self, session: Sequence[Step]) -> int:
        return sum(s.source == "agent" for s in session)

    def last_point(self, trajectory: Sequence[Step]) -> StepRef:
        return trajectory[-1].ref


# (fixture, fork point). Step 6 of success has two calls and two observations.
POINTS = [("mini-swe-agent-success", 6), ("mini-swe-agent-failure", 5)]


@pytest.mark.parametrize(("fixture", "point"), POINTS)
@pytest.mark.parametrize("check", common.CHECKS, ids=lambda check: check.__name__)
async def test_common_fork(fixture, point, check, tmp_path):
    await check(MiniKit(fixture, point, tmp_path), tmp_path)


@pytest.mark.parametrize("fixture", ["mini-swe-agent-success", "mini-swe-agent-failure"])
def test_atif_steps_map_back_to_the_recorded_messages(fixture):
    """Each ATIF step maps to one group of original messages, and
    observations match the next ones."""
    record = json.loads((FIXTURES / f"{fixture}.native.json").read_text())[0]
    groups = _steps(record["messages"])
    trajectory = steps(fixture)

    assert len(groups) == len(trajectory)
    for group, step in zip(groups, trajectory, strict=True):
        observed = [record["messages"][i]["content"] for i in group[1:]]
        assert observed == [r.content for r in step.results]


@pytest.mark.parametrize("fixture", ["mini-swe-agent-success", "mini-swe-agent-failure"])
def test_atif_conversion_matches_harbor(fixture):
    """Same ATIF as harbor 0.25.0 `convert_mini_swe_agent_to_atif`, apart from the fields we add."""
    harbor = pytest.importorskip("harbor.agents.installed.mini_swe_agent")
    record = json.loads((FIXTURES / f"{fixture}.native.json").read_text())[0]

    ours = to_atif(record, session_id="s")
    ours["agent"].pop("tool_definitions", None)
    for step in ours["steps"]:
        step.pop("extra", None)
        for result in (step.get("observation") or {}).get("results", []):
            result.pop("source_call_id", None)
            result.pop("extra", None)
    theirs = harbor.convert_mini_swe_agent_to_atif(record, "s").to_json_dict()

    assert ours == theirs


def test_the_tools_each_model_class_sends_are_the_ones_mini_swe_agent_sends():
    """The class table and the copied tool definitions match mini-swe-agent's, plus our
    `MODEL_CLASS`, which sends `LitellmModel`'s tools."""
    pytest.importorskip("minisweagent")
    import ast
    import importlib.util

    from minisweagent.models import _MODEL_CLASS_MAPPING
    from minisweagent.models.utils import actions_toolcall, actions_toolcall_response

    assert actions_toolcall.BASH_TOOL == BASH_TOOL
    assert actions_toolcall_response.BASH_TOOL_RESPONSE_API == BASH_TOOL_RESPONSE_API
    named = {path for path in _MODEL_CLASS_MAPPING.values() if ".test_models." not in path}
    assert named == (set(NATIVE_TOOLS) - {MODEL_CLASS}) | TEXT_MODELS
    ours = _canonical_model()
    assert ours.__mro__[1].__module__ + ".LitellmModel" == f"{_MINI_LITELLM}.LitellmModel"
    assert "_query" not in vars(ours)
    assert NATIVE_TOOLS[MODEL_CLASS] is BASH_TOOL
    for path in named:
        # Read the source instead of importing; the portkey class looks
        # for a separately installed package on import.
        module, name = path.rsplit(".", 1)
        source = Path(importlib.util.find_spec(module).origin).read_text()
        found = next(
            node
            for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.ClassDef) and node.name == name
        )
        query = next(
            ast.get_source_segment(source, node)
            for node in found.body
            if isinstance(node, ast.FunctionDef) and node.name == "_query"
        )
        if path in TEXT_MODELS:
            assert "tools" not in query, path
        elif NATIVE_TOOLS[path] is BASH_TOOL:
            assert "[BASH_TOOL]" in query, path
        else:
            assert "[BASH_TOOL_RESPONSE_API]" in query, path


@pytest.mark.parametrize(
    ("message", "wanted"),
    [
        (
            {"role": "assistant", "extra": {"response": {"model": "lp/slimwise-p50"}}},
            "lp/slimwise-p50",
        ),
        ({"object": "response", "model": "lp/slimwise-p0"}, "lp/slimwise-p0"),
        ({"role": "assistant", "extra": {"response": {}}}, "lp/router-length"),
        ({"role": "assistant", "extra": {"response": {"model": ""}}}, "lp/router-length"),
        ({"role": "assistant"}, "lp/router-length"),
    ],
)
def test_the_step_model_is_the_model_that_answered(message, wanted):
    """The model the router picked comes in the response's
    `model`; without it, the config's model."""
    assert served_model(message, "lp/router-length") == wanted


_MINI_LITELLM = "minisweagent.models.litellm_model"


def _canonical_model() -> type:
    """Our model class, imported by its top-level module name as in the container."""
    pytest.importorskip("minisweagent")
    sys.path.insert(0, str(HARNESSES))
    try:
        module = __import__(MODEL_MODULE)
    finally:
        sys.path.remove(str(HARNESSES))
    return module.CanonicalLitellmModel


def test_our_model_class_sends_the_messages_without_provider_specific_fields():
    """Only `provider_specific_fields` is dropped from the copy that is sent; the record stays."""
    pytest.importorskip("minisweagent")
    from minisweagent.models.litellm_model import LitellmModel

    messages = [
        {"role": "system", "content": "s"},
        {
            "role": "assistant",
            "content": "a",
            "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "bash"}}],
            "provider_specific_fields": {"router": "x"},
            "extra": {"actions": []},
        },
        {"role": "tool", "tool_call_id": "c1", "content": "out"},
    ]
    kept = copy.deepcopy(messages)
    sent = _canonical_model()(model_name="openai/m")._prepare_messages_for_api(messages)

    assert messages == kept
    without = [{k: v for k, v in m.items() if k != "provider_specific_fields"} for m in kept]
    assert sent == LitellmModel(model_name="openai/m")._prepare_messages_for_api(without)
    assert all("provider_specific_fields" not in m for m in sent)


def test_our_model_class_records_the_tools_mini_swe_agent_sends():
    """Normal runs and forks record sent tools for calls of trials run on our class too."""
    assert requested_tools({"info": {"config": {"model_type": MODEL_CLASS}}}) == (
        {"request_tool_format": "native", "request_tools": ["bash"]},
        [BASH_TOOL],
    )


def test_the_install_command_writes_the_model_module_where_mini_swe_agent_imports_from(tmp_path):
    """Writes the module source unchanged into the site-packages the mini-swe-agent tool's python
    reports. `uv` and that python are fakes."""
    site = tmp_path / "site-packages"
    site.mkdir()
    tools = tmp_path / "tools"
    python = tools / "mini-swe-agent/bin/python"
    python.parent.mkdir(parents=True)
    python.write_text(f"#!/bin/sh\necho {site}\n")
    python.chmod(0o755)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "uv").write_text(f"#!/bin/sh\necho {tools}\n")
    (bin_dir / "uv").chmod(0o755)

    subprocess.run(
        ["/bin/bash", "-c", f"set -eu; {model_install_command()}"],
        env={"PATH": f"{bin_dir}:/usr/bin:/bin"},
        check=True,
    )

    source = (HARNESSES / f"{MODEL_MODULE}.py").read_text()
    assert (site / f"{MODEL_MODULE}.py").read_text() == source
    assert MODEL_EOF not in source


async def test_a_fork_of_a_trial_on_our_model_class_sends_no_provider_specific_fields(tmp_path):
    """Even when the original record's responses have
    `provider_specific_fields`, resumed calls do not."""
    pytest.importorskip("minisweagent")
    record = native("mini-swe-agent-failure")
    record["info"]["config"]["model_type"] = MODEL_CLASS
    for message in record["messages"]:
        if message.get("role") == "assistant":
            message["provider_specific_fields"] = {"router": "x"}
    module = MiniSweAgentModule(
        original_rollout(tmp_path, "mini-swe-agent-failure", record), tmp_path / "logs"
    )
    plan = _plan("mini-swe-agent-failure", 5)
    module.check(plan, None)
    environment = LocalEnvironment(tmp_path / "container", tmp_path / "llm.jsonl")
    environment.python_path.append(str(HARNESSES))
    await module.install(environment, None)
    await module.resume(environment, plan, "과제 지시문", None)

    assert any(model_install_command() in command for command in environment.commands)
    [call] = [json.loads(line) for line in (tmp_path / "llm.jsonl").read_text().splitlines()]
    assert any(m["role"] == "assistant" for m in call["messages"])
    assert all("provider_specific_fields" not in m for m in call["messages"])


@pytest.mark.parametrize("model_type", [None, ["x"], {"a": 1}, "my_models.Custom"])
def test_an_unknown_model_class_records_no_tools(model_type):
    """An unknown or non-string class records nothing and does not blow up on unhashable values."""
    assert requested_tools({"info": {"config": {"model_type": model_type}}}) == ({}, None)


@pytest.mark.parametrize("fixture", ["mini-swe-agent-success", "mini-swe-agent-failure"])
def test_tool_results_carry_their_call_and_whether_it_succeeded(fixture):
    """Each tool result carries its tool message's call id and success decided by exit code.

    Trace joins results to calls only by `source_call_id`.
    """
    record = json.loads((FIXTURES / f"{fixture}.native.json").read_text())[0]
    tools = [m for m in record["messages"] if m.get("role") == "tool"]

    results = [
        r
        for step in to_atif(record, session_id="s")["steps"]
        for r in (step.get("observation") or {}).get("results", [])
        if "source_call_id" in r
    ]

    assert [r["source_call_id"] for r in results] == [m["tool_call_id"] for m in tools]
    assert all(isinstance(r["extra"]["studio"]["ok"], bool) for r in results)


@pytest.mark.parametrize("fixture", ["mini-swe-agent-success", "mini-swe-agent-failure"])
def test_each_agent_step_carries_the_id_of_its_response(fixture):
    """Each agent step carries its call response's `id` as `response_id`, as the normal adapter
    does."""
    record = json.loads((FIXTURES / f"{fixture}.native.json").read_text())[0]
    calls = [m for m in record["messages"] if m.get("role") == "assistant"]

    steps = [s for s in to_atif(record, session_id="s")["steps"] if s["source"] == "agent"]

    assert [s["extra"]["studio"]["response_id"] for s in steps] == [
        m["extra"]["response"]["id"] for m in calls
    ]


@pytest.mark.parametrize(
    "message",
    [
        {"role": "assistant", "extra": {"response": {"id": ""}}},
        {"role": "assistant", "extra": {"response": {"id": 7}}},
        {"role": "assistant", "extra": {}},
        # A Responses API id is a value LiteLLM wrapped, so it does not match the serving span.
        {"object": "response", "id": "resp_bGl0ZWxsbQ=="},
    ],
)
def test_a_response_without_a_usable_id_carries_none(message):
    assert response_id(message) is None


def test_copied_messages_are_marked_and_left_out_of_the_totals():
    record = json.loads((FIXTURES / "mini-swe-agent-failure.native.json").read_text())[0]
    whole = to_atif(record, session_id="s")
    prefix = _steps(record["messages"])[4][-1] + 1

    forked = to_atif(record, session_id="s", copied=prefix)

    assert [s.get("is_copied_context") for s in forked["steps"][:5]] == [True] * 5
    assert not any(s.get("is_copied_context") for s in forked["steps"][5:])
    assert all("metrics" not in s for s in forked["steps"][:5])
    later = sum(s.get("metrics", {}).get("completion_tokens", 0) for s in whole["steps"][5:])
    assert forked["final_metrics"]["total_completion_tokens"] == later


def test_an_unedited_call_whose_recorded_arguments_are_not_json_is_kept():
    """harbor's conversion keeps non-JSON arguments as raw commands;
    restoring compares by the same rule."""
    kept = {"id": "a", "type": "function", "function": {"name": "bash", "arguments": "ls -la"}}
    message = {"role": "assistant", "tool_calls": [kept]}

    call = {"tool_call_id": "a", "function_name": "bash", "arguments": {"command": "ls -la"}}

    _replace_calls(message, [call])

    assert message["tool_calls"] == [kept]
    assert message["extra"]["actions"] == [{"command": "ls -la", "tool_call_id": "a"}]


async def test_replay_runs_the_recorded_command_with_the_recorded_environment(tmp_path):
    """Runs the command with the original environment class and
    config, and the original harness env."""
    record = native("mini-swe-agent-failure")
    record["info"]["config"]["environment"] = {"cwd": "/app", "env": {"PAGER": "cat"}, "timeout": 7}
    module = MiniSweAgentModule(
        original_rollout(tmp_path, "mini-swe-agent-failure", record), tmp_path
    )
    environment = LocalEnvironment(tmp_path / "container", tmp_path / "llm.jsonl")
    await module.install(environment, None)
    call = steps("mini-swe-agent-failure")[2].tool_calls[0]

    outcome = await module.tools.execute(call)

    payload = json.loads((tmp_path / "container/tmp/agent-studio-fork/call.json").read_text())
    assert payload == {
        "environment_type": "minisweagent.environments.local.LocalEnvironment",
        "environment": {"cwd": "/app", "env": {"PAGER": "cat"}, "timeout": 7},
        "command": call.arguments["command"],
    }
    [launched] = [c for c in environment.commands if "execute.py" in c]
    assert environment.envs[launched] == RUN_ENV
    assert (outcome.exit_code, outcome.output) == (0, "")


def _execute(tmp_path: Path, command: str, timeout: int = 30) -> dict[str, Any]:
    """Runs the replay entry point with this machine's mini-swe-agent."""
    payload = tmp_path / "call.json"
    payload.write_text(
        json.dumps(
            {
                "environment_type": "minisweagent.environments.local.LocalEnvironment",
                "environment": {"cwd": str(tmp_path), "env": {}, "timeout": timeout},
                "command": command,
            }
        )
    )
    output = tmp_path / "output.json"
    subprocess.run([sys.executable, str(EXECUTE), str(payload), str(output)], check=True)
    return json.loads(output.read_text())


def test_replay_runs_a_command_the_way_mini_swe_agent_does(tmp_path):
    """stderr is merged into stdout, and output comes back unchanged even with a finish marker."""
    done = _execute(tmp_path, "printf out; printf err >&2; exit 3")
    submitted = _execute(tmp_path, "echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT; echo diff")

    assert (done["output"], done["returncode"]) == ("outerr", 3)
    assert submitted["output"] == "COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT\ndiff\n"


def test_a_replayed_command_past_its_time_limit_leaves_no_process_behind(tmp_path):
    """Like original mini-swe-agent, a timeout stops the command's whole process group."""
    done = _execute(tmp_path, "sleep 60 & echo $! > child.pid; wait", timeout=1)

    assert done["extra"]["exception_type"] == "TimeoutExpired"
    child = int((tmp_path / "child.pid").read_text())
    for _ in range(50):
        if not _running(child):
            break
        subprocess.run(["sleep", "0.1"], check=True)
    else:
        pytest.fail(f"시한이 지난 명령의 자식 {child} 가 남았다")


def _running(pid: int) -> bool:
    """Whether the process is still running; a zombie counts as finished, since a container's PID 1
    may not reap it."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    stat = Path(f"/proc/{pid}/stat")
    if stat.exists():
        return stat.read_text().rsplit(")", 1)[1].split()[0] != "Z"
    state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True)
    return bool(state.stdout.strip()) and not state.stdout.strip().startswith("Z")


def test_the_system_tools_are_the_ones_harbor_installs(tmp_path, monkeypatch):
    """Same table as the system tools harbor installed in the
    original trial; a harbor bump fails here."""
    installed = pytest.importorskip("harbor.agents.installed.mini_swe_agent")
    seen = []

    class Stop(Exception):
        pass

    async def record(self, environment, dependencies):
        seen.append(dependencies)
        raise Stop

    monkeypatch.setattr(installed.MiniSweAgent, "ensure_system_dependencies", record)
    agent = installed.MiniSweAgent(logs_dir=tmp_path, model_name="m")
    with pytest.raises(Stop):
        asyncio.run(agent.install(None))

    assert seen == [tuple(SYSTEM_PACKAGES)]
    for name, (commands, packages) in SYSTEM_PACKAGES.items():
        spec = installed.MiniSweAgent.SYSTEM_PACKAGES[name]
        assert (commands, packages) == (spec.commands, spec.packages)


def test_the_system_install_does_nothing_when_the_tools_are_there(tmp_path):
    """With every tool present the package manager is not called, and only missing tools' packages
    install. Runs in sh with fake tools on PATH."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("curl", "bash", "gcc", "make", "git", "apt-get"):
        tool = bin_dir / name
        tool.write_text(f'#!/bin/sh\necho {name} "$@" >> {tmp_path}/called\n')
        tool.chmod(0o755)
    (bin_dir / "git").unlink()

    subprocess.run(["/bin/sh", "-c", system_install()], env={"PATH": str(bin_dir)}, check=True)

    assert (tmp_path / "called").read_text().splitlines() == [
        "apt-get update",
        "apt-get install -y git",
    ]
    (tmp_path / "called").unlink()
    (bin_dir / "git").write_text("#!/bin/sh\n")
    (bin_dir / "git").chmod(0o755)

    subprocess.run(["/bin/sh", "-c", system_install()], env={"PATH": str(bin_dir)}, check=True)

    assert not (tmp_path / "called").exists()


def test_replay_compares_against_the_raw_output_and_exit_code(tmp_path):
    """The rendered observation shortens long output, so compare
    against the raw output and exit code."""
    record = native("mini-swe-agent-failure")
    tools = MiniSweAgentModule(
        original_rollout(tmp_path, "mini-swe-agent-failure", record), tmp_path
    )
    messages = record["messages"]
    tool = next(m for m in messages if m["role"] == "tool")
    call = ToolCall(tool_call_id=tool["tool_call_id"], function_name="bash", arguments={})

    outcome = tools.tools.recorded(call, None)

    assert outcome.exit_code == tool["extra"]["returncode"]
    assert outcome.output == tool["extra"]["raw_output"]
    assert MODULES["mini-swe-agent"].compares_results is True


def test_a_recorded_timeout_is_compared_as_a_timeout(tmp_path):
    record = native("mini-swe-agent-failure")
    timed_out = next(m for m in record["messages"] if (m.get("extra") or {}).get("exception_type"))
    module = MiniSweAgentModule(
        original_rollout(tmp_path, "mini-swe-agent-failure", record), tmp_path
    )
    call = ToolCall(tool_call_id=timed_out["tool_call_id"], function_name="bash", arguments={})

    outcome = module.tools.recorded(call, None)

    assert timed_out["extra"]["exception_type"] == "TimeoutExpired"
    assert outcome.timed_out is True


def test_the_session_header_of_the_original_trial_is_not_sent(tmp_path):
    kit = MiniKit("mini-swe-agent-failure", 5, tmp_path)

    asyncio.run(common.fork(kit, tmp_path))

    payload = json.loads((tmp_path / "container/tmp/agent-studio-fork/payload.json").read_text())
    assert "X-Session-ID" not in payload["config"]["model"]["model_kwargs"]["extra_headers"]


def test_the_harness_is_launched_so_that_a_cancel_stops_it(tmp_path):
    """The harness and replay commands get halt at depth 1, like `MiniSweAgentAgent`; install does
    not."""
    kit = MiniKit("mini-swe-agent-failure", 5, tmp_path)

    asyncio.run(common.fork(kit, tmp_path))

    launched = [h for c, h in kit.last.halts.items() if "resume.py" in c or "execute.py" in c]
    assert launched and all(h == Halt(depth=1) for h in launched)
    assert all(
        h is None
        for c, h in kit.last.halts.items()
        if "resume.py" not in c and "execute.py" not in c
    )


def test_the_harness_reads_the_image_bashrc_before_it_starts(tmp_path):
    """Only the harness and replay commands read the image's `~/.bashrc` first, like the normal
    run's adapter."""
    kit = MiniKit("mini-swe-agent-failure", 5, tmp_path)

    asyncio.run(common.fork(kit, tmp_path))

    commands = list(kit.last.halts)
    launched = [c for c in commands if "resume.py" in c or "execute.py" in c]
    assert launched and all(c.startswith(READ_BASHRC) for c in launched)
    assert not any(
        READ_BASHRC in c for c in commands if "resume.py" not in c and "execute.py" not in c
    )


class _CancelledEnvironment(LocalEnvironment):
    """Starting the harness, mini-swe-agent saves one step and is then cancelled by a timeout."""

    def __init__(self, root: Path, record: Path, saved: dict[str, Any]) -> None:
        super().__init__(root, record)
        self.saved = saved

    async def exec(self, command, **kwargs) -> ExecResult:
        if "resume.py" not in command:
            return await super().exec(command, **kwargs)
        payload = json.loads(self._path(command.split()[-1]).read_text())
        output = payload["config"]["agent"]["output_path"]
        await self.write_file(output, json.dumps(self.saved))
        raise asyncio.CancelledError


async def test_a_cancelled_fork_keeps_what_mini_swe_agent_saved(tmp_path):
    """A fork stopped by a timeout still leaves the record and ATIF up to the stop, so Trace and
    tokens remain and it can be forked again."""
    record = native("mini-swe-agent-failure")
    module = MiniSweAgentModule(
        original_rollout(tmp_path, "mini-swe-agent-failure", record), tmp_path / "logs"
    )
    plan = _plan("mini-swe-agent-failure", 5)
    module.check(plan, None)
    environment = _CancelledEnvironment(tmp_path / "container", tmp_path / "llm.jsonl", record)
    await module.install(environment, None)

    with pytest.raises(asyncio.CancelledError):
        await module.resume(environment, plan, "과제 지시문", None)

    assert json.loads((tmp_path / "logs" / RECORD).read_text()) == record
    atif = json.loads((tmp_path / "logs/trajectory.json").read_text())
    assert atif["steps"][0]["is_copied_context"] is True


def _plan(fixture: str, point: int, edits=()):
    spec = ForkSpec(forked_from=ForkPoint("rollout-1", 0, point), edits=tuple(edits))
    return plan_fork(steps(fixture), spec)


@pytest.mark.parametrize(
    ("change", "match"),
    [
        (lambda r: r["info"].update(mini_version="2.0.0"), "시험하지 않은"),
        (lambda r: r.update(trajectory_format="mini-swe-agent-1.0"), "형식"),
        (lambda r: r["messages"].append({"object": "response"}), "Responses API"),
    ],
    ids=["version", "format", "responses-api"],
)
def test_a_record_this_module_cannot_resume_is_rejected(tmp_path, change, match):
    record = native("mini-swe-agent-failure")
    change(record)
    module = MiniSweAgentModule(
        original_rollout(tmp_path, "mini-swe-agent-failure", record), tmp_path
    )

    with pytest.raises(HarnessRejected, match=match):
        module.check(_plan("mini-swe-agent-failure", 5), None)


def test_an_edited_call_that_is_not_a_bash_command_is_rejected(tmp_path):
    call = steps("mini-swe-agent-failure")[4].tool_calls[0]
    edit = EditToolCall(call.tool_call_id, "python", {"code": "print(1)"})
    module = MiniSweAgentModule(original_rollout(tmp_path, "mini-swe-agent-failure"), tmp_path)

    with pytest.raises(HarnessRejected, match="bash"):
        module.check(_plan("mini-swe-agent-failure", 5, [edit]), None)


def test_a_missing_record_is_rejected(tmp_path):
    original = original_rollout(tmp_path, "mini-swe-agent-failure")
    (original.files / RECORD).unlink()

    with pytest.raises(HarnessRejected, match=RECORD):
        MiniSweAgentModule(original, tmp_path).check(_plan("mini-swe-agent-failure", 5), None)


def test_the_installed_mini_swe_agent_is_a_tested_version():
    """The version the tests run the resume script on is a version the module accepts."""
    assert importlib.metadata.version("mini-swe-agent") in TESTED_VERSIONS


def test_a_call_that_was_not_executed_is_not_compared(tmp_path):
    """mini-swe-agent fills calls after the finish command with
    returncode -1; nothing to compare."""
    record = native("mini-swe-agent-failure")
    skipped = [
        m
        for m in record["messages"]
        if m.get("role") == "tool"
        and (m.get("extra") or {}).get("exception_info")
        and not (m.get("extra") or {}).get("exception_type")
    ]
    module = MiniSweAgentModule(
        original_rollout(tmp_path, "mini-swe-agent-failure", record), tmp_path
    )
    call = ToolCall(tool_call_id=skipped[-1]["tool_call_id"], function_name="bash", arguments={})

    assert skipped[-1]["extra"]["returncode"] == -1
    assert module.tools.recorded(call, None) is None


class _ReplayingEnvironment(LocalEnvironment):
    """Really runs only the replay entry point with this machine's mini-swe-agent."""

    async def exec(self, command, **kwargs) -> ExecResult:
        if "execute.py" not in command:
            return await super().exec(command, **kwargs)
        payload, output = command.split()[-2:]
        subprocess.run(
            [sys.executable, str(EXECUTE), str(self._path(payload)), str(self._path(output))],
            check=True,
        )
        return ExecResult(exit_code=0, stdout="", stderr="")


SUBMIT = "echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT"


def _step(calls: dict[str, str], results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """An assistant message built from call ids and commands, followed by result messages."""
    tool_calls = [
        {
            "id": i,
            "type": "function",
            "function": {"name": "bash", "arguments": json.dumps({"command": c})},
        }
        for i, c in calls.items()
    ]
    return [{"role": "assistant", "content": "", "tool_calls": tool_calls}, *results]


def _result(call_id: str, *, ran: bool = True) -> dict[str, Any]:
    """A result message mini-swe-agent leaves; with `ran` false it is filled as "not executed"."""
    extra = {"raw_output": "", "returncode": 0, "exception_info": ""}
    if not ran:
        extra = {"raw_output": "", "returncode": -1, "exception_info": "action was not executed"}
    return {"role": "tool", "tool_call_id": call_id, "content": "", "extra": extra}


async def _replay(
    tmp_path: Path, steps: list[list[dict[str, Any]]], calls: list[tuple[str, str]]
) -> list[str]:
    """Replays `calls` in order with `steps` as the original record and checks the workdir files."""
    replayed = tmp_path / "replayed"
    replayed.mkdir()
    record = native("mini-swe-agent-success")
    record["info"]["config"]["environment"]["cwd"] = str(replayed)
    messages = record["messages"]
    record["messages"] = [*messages[:2], *(m for step in steps for m in step), messages[-1]]
    module = MiniSweAgentModule(
        original_rollout(tmp_path, "mini-swe-agent-success", record), tmp_path
    )
    await module.install(
        _ReplayingEnvironment(tmp_path / "container", tmp_path / "llm.jsonl"), None
    )
    tools = module.tools
    for i, command in calls:
        await tools.execute(
            ToolCall(tool_call_id=i, function_name="bash", arguments={"command": command})
        )
    return sorted(p.name for p in replayed.iterdir())


@pytest.mark.parametrize("agent_class", ["interactive", "default"])
async def test_replay_runs_only_the_calls_the_original_trial_ran(agent_class, tmp_path):
    """Calls after the finish command in its step are not replayed. Records differ by agent class,
    so the finish command is recognized by the output it reruns."""
    from minisweagent.agents.default import DefaultAgent
    from minisweagent.agents.interactive import InteractiveAgent
    from minisweagent.environments.local import LocalEnvironment
    from minisweagent.exceptions import Submitted
    from minisweagent.models.litellm_model import LitellmModel

    commands = {
        "before": "touch before",
        "submit": f"touch submit; {SUBMIT}",
        "later": "touch later",
    }
    original = tmp_path / "original"
    original.mkdir()
    agent_classes = {
        "interactive": (InteractiveAgent, {"mode": "yolo", "confirm_exit": False}),
        "default": (DefaultAgent, {}),
    }
    agent_type, more = agent_classes[agent_class]
    agent = agent_type(
        LitellmModel(model_name="recorded/model", observation_template="{{ output.output }}"),
        LocalEnvironment(cwd=str(original)),
        system_template="system",
        instance_template="{{task}}",
        **more,
    )
    actions = [{"command": c, "tool_call_id": i} for i, c in commands.items()]
    with pytest.raises(Submitted):
        agent.execute_actions({"role": "assistant", "extra": {"actions": actions}})
    assert sorted(p.name for p in original.iterdir()) == ["before", "submit"]

    replayed = await _replay(
        tmp_path,
        [_step({"later": "touch early"}, [_result("later")]), _step(commands, agent.messages)],
        [("later", "touch early"), *commands.items()],
    )

    assert replayed == ["before", "early", "submit"]


async def test_a_submit_that_happens_only_in_replay_skips_nothing(tmp_path):
    """A call with a recorded result is not the finish command even if it prints finish output on
    replay."""
    calls = {"a": f"touch a; {SUBMIT}", "b": f"touch b; {SUBMIT}", "c": "touch c"}
    results = [_result("a"), _result("b", ran=False), _result("c", ran=False)]

    replayed = await _replay(tmp_path, [_step(calls, results)], list(calls.items()))

    assert replayed == ["a", "b"]


async def test_a_submit_the_replay_does_not_reproduce_still_skips_what_the_record_marks(tmp_path):
    """Calls an interactive record marks as after the finish command are not run, even when replay
    does not print finish output."""
    calls = {"b": "touch b", "s": "touch s", "l": "touch l"}
    results = [_result("b"), _result("s", ran=False), _result("l", ran=False)]

    replayed = await _replay(tmp_path, [_step(calls, results)], list(calls.items()))

    assert replayed == ["b", "s"]


async def test_a_reused_id_skips_only_in_the_step_of_the_submit(tmp_path):
    """Even when a call added by fork reuses an earlier step's id, skipping happens only within the
    step of the replayed finish command."""
    steps = [
        _step({"s": SUBMIT, "x": "touch x"}, [_result("s", ran=False), _result("x", ran=False)]),
        _step({"t": "touch t"}, [_result("t")]),
        _step({"s": "touch s"}, [_result("s")]),
        _step({"s": SUBMIT, "t": "touch u"}, [_result("s", ran=False), _result("t", ran=False)]),
    ]

    replayed = await _replay(
        tmp_path, steps, [("s", SUBMIT), ("x", "touch x"), ("t", "touch t"), ("s", "touch s")]
    )

    assert replayed == ["s", "t"]


FINISH_OUTPUT = "COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT\n"


FINISH = {"finish": f"echo run >> count; {SUBMIT}"}


async def _fork_at_default_finish(
    tmp_path: Path, edits=(), commands: dict[str, str] = FINISH
) -> tuple[list[str], list[dict], dict[str, Any]]:
    """Forks at a step DefaultAgent finished, which has no observation. Returns how many times the
    finish command ran, the resumed model's first messages and the continued record."""
    work = tmp_path / "work"
    work.mkdir()
    record = native("mini-swe-agent-success")
    record["info"]["config"]["agent_type"] = "minisweagent.agents.default.DefaultAgent"
    record["info"]["config"]["environment"]["cwd"] = str(work)
    finish = _step(commands, [])[0] | {
        "extra": {
            "actions": [{"command": c, "tool_call_id": i} for i, c in commands.items()],
            "cost": 0.0,
            "timestamp": 0.0,
        }
    }
    messages = record["messages"]
    record["messages"] = [*messages[:2], finish, messages[-1]]
    (work / "count").write_text("run\n")
    trajectory = load_trajectory([to_atif(record, session_id="original")])
    assert "observation" not in trajectory[-1].raw
    spec = ForkSpec(
        forked_from=ForkPoint("rollout-1", 0, trajectory[-1].ref.step_id), edits=tuple(edits)
    )
    plan = plan_fork(trajectory, spec)
    original = original_rollout(tmp_path, "mini-swe-agent-success", record)
    module = MiniSweAgentModule(original, tmp_path / "logs")
    module.check(plan, None)
    llm = tmp_path / "llm.jsonl"
    environment = _ReplayingEnvironment(tmp_path / "container", llm, in_process=True)
    await module.install(environment, None)
    await replay(plan, environment, module.tools)
    await module.resume(environment, plan, "과제 지시문", None)
    calls = [json.loads(line) for line in llm.read_text().splitlines()] if llm.exists() else []
    forked = json.loads((tmp_path / "logs" / RECORD).read_text())
    count = (work / "count").read_text().splitlines()
    return count, calls[0]["messages"] if calls else [], forked


async def test_a_fork_at_a_default_finish_step_runs_its_command_only_in_replay(tmp_path):
    """A fork without edits runs the finish step's call once in replay, and the resumed conversation
    gets that output as its result."""
    count, received, _ = await _fork_at_default_finish(tmp_path)

    assert count == ["run", "run"]
    assert received[-1] == {"role": "tool", "tool_call_id": "finish", "content": FINISH_OUTPUT}


async def test_a_message_appended_at_a_default_finish_step_reaches_the_model(tmp_path):
    """A user message appended at the finish step reaches the model after that call's result."""
    count, received, _ = await _fork_at_default_finish(tmp_path, [AppendUserMessage("더 봐")])

    assert count == ["run", "run"]
    assert received[-2] == {"role": "tool", "tool_call_id": "finish", "content": FINISH_OUTPUT}
    assert received[-1] == {"role": "user", "content": "더 봐"}


async def test_a_fork_of_a_filled_finish_step_skips_what_the_submit_skipped(tmp_path):
    """Forking again at a finish step filled from replay output still skips calls after the finish
    command."""
    commands = FINISH | {"later": "touch later"}
    (tmp_path / "first").mkdir()
    *_, forked = await _fork_at_default_finish(tmp_path / "first", commands=commands)
    filled = forked["messages"][2:5]
    assert [m.get("tool_call_id") for m in filled] == [None, "finish", "later"]

    replayed = await _replay(tmp_path, [filled], list(commands.items()))

    assert replayed == ["count"]


def _costed(fixture: str, cost: float) -> dict[str, Any]:
    """A record with `cost` on every assistant message; the fixture's costs are all 0."""
    record = native(fixture)
    assistants = [m for m in record["messages"] if m["role"] == "assistant"]
    for message in assistants:
        message.setdefault("extra", {})["cost"] = cost
    record["info"]["model_stats"] = {"instance_cost": cost * len(assistants)}
    return record


@pytest.mark.parametrize(
    "limits", [{"step_limit": 3}, {"cost_limit": 1.5}], ids=["step-limit", "cost-limit"]
)
async def test_limits_carry_over_from_the_original_rollout(tmp_path, limits):
    """Three model calls costing 1.5 up to the point; limits of 3
    calls or 1.5 hit right on resuming."""
    record = _costed("mini-swe-agent-failure", 0.5)
    record["info"]["config"]["agent"] |= limits
    kit = MiniKit("mini-swe-agent-failure", 5, tmp_path)
    kit.original = original_rollout(tmp_path, "mini-swe-agent-failure", record)

    logs_dir = await common.fork(kit, tmp_path)

    assert kit._calls() == []
    finished = json.loads((logs_dir / RECORD).read_text())
    assert finished["info"]["exit_status"] == "LimitsExceeded"


def test_the_fork_cost_leaves_out_the_copied_cost():
    """Only the cost of responses copied up to the point is
    subtracted from the original run's total."""
    record = _costed("mini-swe-agent-failure", 0.5)
    prefix = _steps(record["messages"])[4][-1] + 1
    copied = sum(1 for m in record["messages"][:prefix] if m["role"] == "assistant")
    total = sum(1 for m in record["messages"] if m["role"] == "assistant")

    forked = to_atif(record, session_id="s", copied=prefix)

    assert copied == 3
    assert forked["final_metrics"]["total_cost_usd"] == pytest.approx(0.5 * (total - copied))
