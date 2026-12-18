"""Reruns recorded calls on a fake environment and records divergences."""

import json

import pytest
from fakes import FakeEnvironment, MiniSweAgentTools, Terminus2Tools, recorded_environment, steps

from studio.fork import (
    AgentRef,
    AgentSetup,
    Bash,
    ForkFailure,
    ForkPoint,
    ForkRecord,
    ForkSpec,
    Outcome,
    StrReplace,
    ToolCall,
    WriteFile,
    plan_fork,
    replay,
    run_call,
)
from studio.fork.environment import ExecResult

MINI = "mini-swe-agent-success"


def _plan(name, step_id, edits=(), strict=False):
    trajectory = steps(name)
    spec = ForkSpec(
        forked_from=ForkPoint(rollout_id="rollout-1", part=0, step_id=step_id),
        edits=tuple(edits),
        strict=strict,
    )
    return trajectory, spec, plan_fork(trajectory, spec)


async def test_replay_that_reproduces_the_record_matches():
    trajectory, _, plan = _plan(MINI, 9)
    environment = recorded_environment(trajectory)

    report = await replay(plan, environment, MiniSweAgentTools())

    assert report.status == "matched"
    assert report.replayed_calls == len(plan.replay)
    assert report.mismatches == ()


def _changed(trajectory, plan, index):
    """An environment whose output differs from the record only for the `index`-th replay call."""
    environment = recorded_environment(trajectory)
    command = plan.replay[index].call.arguments["command"]
    environment.results[command] = ExecResult(exit_code=0, stdout="달라진 출력", stderr="")
    return environment


async def test_lenient_replay_records_the_mismatch_and_goes_on():
    trajectory, _, plan = _plan(MINI, 9)
    environment = _changed(trajectory, plan, 2)

    report = await replay(plan, environment, MiniSweAgentTools())

    assert report.status == "diverged"
    assert [m.tool_call_id for m in report.mismatches] == [plan.replay[2].call.tool_call_id]
    assert report.mismatches[0].ref == plan.replay[2].ref
    assert len(environment.commands) == len(plan.replay)


async def test_strict_replay_stops_at_the_first_mismatch():
    trajectory, spec, plan = _plan(MINI, 9, strict=True)
    environment = _changed(trajectory, plan, 2)

    report = await replay(plan, environment, MiniSweAgentTools())

    assert plan.strict is True
    assert report.status == "failed"
    assert len(environment.commands) == 3
    record = ForkRecord.after_replay(spec, report).to_dict()
    assert record["error"]["kind"] == "replay"
    assert record["replay"]["mismatches"][0]["actual"]["exit_code"] == 0


async def test_environment_failure_is_an_infra_failure_not_a_mismatch():
    """A fork whose environment was unusable must be counted apart from a score of 0."""
    trajectory, spec, plan = _plan(MINI, 9)
    environment = recorded_environment(trajectory)
    environment.fail_on = plan.replay[1].call.arguments["command"]

    report = await replay(plan, environment, MiniSweAgentTools())

    assert report.status == "failed"
    assert report.infra is True
    assert report.mismatches == ()
    assert ForkRecord.after_replay(spec, report).error.kind == "infra"


def test_record_keeps_the_harness_setup_it_used():
    """Forking a rollout that was itself continued from a fork reads the harness setup here."""
    _, spec, _ = _plan(MINI, 9)
    harness = AgentSetup(
        name="mini-swe-agent",
        version="2.4.6",
        ref=AgentRef("package", "2.4.6"),
        model="openrouter/x",
        kwargs={"version": "2.4.6"},
    )
    record = ForkRecord(spec=spec, replay=None, error=None, harness=harness)

    assert ForkRecord.harness_of(json.loads(json.dumps(record.to_dict()))) == harness


def test_record_keeps_strict_when_replay_never_started():
    """A fork whose replay never started because the environment failed still reads back strict."""
    _, spec, _ = _plan(MINI, 9, strict=True)
    record = ForkRecord(spec=spec, replay=None, error=ForkFailure("infra", "pod 을 못 만들었다"))

    assert ForkSpec.from_dict(record.to_dict()).strict is True


async def test_calls_that_do_not_touch_the_environment_are_skipped():
    """terminus-2's `mark_task_complete` does not change the environment. Screen results are not
    compared, so the call reruns but nothing is compared."""
    _, _, plan = _plan("terminus-2-success", 5)
    environment = FakeEnvironment()

    report = await replay(plan, environment, Terminus2Tools())

    keystrokes = [r for r in plan.replay if r.call.function_name == "bash_command"]
    assert report.status == "unchecked"
    assert report.replayed_calls == len(keystrokes) == len(environment.commands)


class _ExecutingTools:
    """A harness that runs calls itself through `execute` and has no `primitives`."""

    def __init__(self, fail=None):
        self.executed = []
        self.fail = fail

    def recorded(self, call, result):
        return None

    def normalize(self, output):
        return output

    async def execute(self, call):
        if self.fail is not None:
            raise self.fail
        self.executed.append(call.tool_call_id)
        return Outcome(exit_code=0, output="")


async def test_execute_replaces_primitives_when_the_harness_has_it():
    _, _, plan = _plan(MINI, 9)
    tools = _ExecutingTools()

    report = await replay(plan, FakeEnvironment(), tools)

    assert tools.executed == [r.call.tool_call_id for r in plan.replay]
    assert report.replayed_calls == len(plan.replay)


@pytest.mark.parametrize(
    "error", [ConnectionError("pod 이 사라졌다"), TimeoutError("tmux 입력이 시한을 넘겼다")]
)
async def test_execute_failure_is_an_infra_failure(error):
    """An exception from a tool map that runs calls itself is an infra failure, whatever it is."""
    _, _, plan = _plan(MINI, 9)

    report = await replay(plan, FakeEnvironment(), _ExecutingTools(fail=error))

    assert report.status == "failed"
    assert report.infra is True


class _FileTools:
    def __init__(self, primitive):
        self.primitive = primitive

    def primitives(self, call):
        return [self.primitive]

    def recorded(self, call, result):
        return None

    def normalize(self, output):
        return output


CALL = ToolCall(tool_call_id="c1", function_name="edit", arguments={})


async def test_bash_runs_where_the_harness_ran_it():
    environment = FakeEnvironment()
    bash = Bash("ls", timeout=7, cwd="/app", env={"PAGER": "cat"})

    await run_call(environment, _FileTools(bash), CALL)

    assert environment.options == [{"cwd": "/app", "env": {"PAGER": "cat"}, "timeout": 7}]


async def test_write_file_overwrites():
    environment = FakeEnvironment()
    environment.files["/app/a.py"] = b"old"

    outcome = await run_call(environment, _FileTools(WriteFile("/app/a.py", "new")), CALL)

    assert outcome.exit_code == 0
    assert environment.files["/app/a.py"] == b"new"


@pytest.mark.parametrize(
    ("text", "exit_code", "after"),
    [
        ("x = 1\n", 0, b"x = 2\n"),
        ("y = 0\n", 1, b"y = 0\n"),
        ("x = 1\nx = 1\n", 1, b"x = 1\nx = 1\n"),
    ],
)
async def test_str_replace_needs_exactly_one_match(text, exit_code, after):
    """Same rule as `str_replace` in the Anthropic text editor and the OpenHands file editor."""
    environment = FakeEnvironment()
    environment.files["/app/a.py"] = text.encode()

    outcome = await run_call(
        environment, _FileTools(StrReplace("/app/a.py", "x = 1", "x = 2")), CALL
    )

    assert outcome.exit_code == exit_code
    assert environment.files["/app/a.py"] == after


async def test_str_replace_on_a_missing_file_is_a_call_failure():
    """The file is missing because an earlier call diverged, so this is not an infra failure."""
    environment = FakeEnvironment()

    outcome = await run_call(
        environment, _FileTools(StrReplace("/app/a.py", "x = 1", "x = 2")), CALL
    )

    assert outcome.exit_code == 1
    assert environment.files == {}


async def test_str_replace_on_a_non_text_file_is_a_call_failure():
    environment = FakeEnvironment()
    environment.files["/app/a.bin"] = b"\xff\xfe"

    outcome = await run_call(environment, _FileTools(StrReplace("/app/a.bin", "x", "y")), CALL)

    assert outcome.exit_code == 1


class _TimingOutEnvironment(FakeEnvironment):
    """Raises `TimeoutError` for a command past its timeout, as the `Environment` contract says."""

    async def exec(self, command, *, cwd=None, env=None, user=None, timeout=None, halt=None):
        self.commands.append(command)
        raise TimeoutError(f"{command} 가 시한을 넘겼다")


class _TimedOutTools(_FileTools):
    def __init__(self, recorded):
        super().__init__(Bash("sleep 99", timeout=1))
        self._recorded = recorded

    def recorded(self, call, result):
        return self._recorded


async def test_a_command_past_its_timeout_is_a_call_result_not_an_infra_failure():
    outcome = await run_call(_TimingOutEnvironment(), _TimedOutTools(None), CALL)

    assert outcome.timed_out is True


@pytest.mark.parametrize(
    ("recorded", "status"),
    [
        (Outcome(exit_code=None, output=None, timed_out=True), "matched"),
        (Outcome(exit_code=0, output="done"), "diverged"),
    ],
    ids=["timed-out-before-too", "finished-before"],
)
async def test_a_timeout_matches_only_a_recorded_timeout(recorded, status):
    _, _, plan = _plan(MINI, 3)
    tools = _TimedOutTools(recorded)

    report = await replay(plan, _TimingOutEnvironment(), tools)

    assert report.status == status
    assert report.infra is False


async def test_a_recorded_timeout_does_not_match_a_command_that_finished():
    """Recorded as timed out but finished on replay: a divergence even without a recorded exit."""
    _, _, plan = _plan(MINI, 3)
    tools = _TimedOutTools(Outcome(exit_code=None, output=None, timed_out=True))

    report = await replay(plan, FakeEnvironment(), tools)

    assert report.status == "diverged"
