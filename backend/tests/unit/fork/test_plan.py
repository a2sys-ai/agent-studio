"""Applies replacements to decide the conversation fed to the harness and the calls to rerun, on
real harness output (fixtures)."""

import pytest
from fakes import steps

from studio.fork import (
    AppendUserMessage,
    EditToolCall,
    EditToolResult,
    ForkPlanError,
    ForkPoint,
    ForkSpec,
    Overrides,
    load_trajectory,
    plan_fork,
)

# (fixture, fork point step_id, calls whose result changes). terminus-2 works per step.
CASES = [
    ("terminus-2-failure", 5, None),
    ("mini-swe-agent-success", 6, "call_9be6cdecc"),
]


def _spec(step_id, edits=(), overrides=None):
    point = ForkPoint(rollout_id="rollout-1", part=0, step_id=step_id)
    return ForkSpec(forked_from=point, edits=tuple(edits), overrides=overrides or Overrides())


def _call_id(trajectory, step_id, prefix):
    step = next(s for s in trajectory if s.ref.step_id == step_id)
    if prefix is None:
        return None
    return next(c.tool_call_id for c in step.tool_calls if c.tool_call_id.startswith(prefix))


def _calls_through(trajectory, step_id):
    return [c.tool_call_id for s in trajectory if s.ref.step_id <= step_id for c in s.tool_calls]


FIXTURES = [
    "terminus-2-success",
    "terminus-2-failure",
    "mini-swe-agent-success",
    "mini-swe-agent-failure",
]


@pytest.mark.parametrize("name", FIXTURES)
def test_every_step_of_every_fixture_can_be_a_fork_point(name):
    """Whatever step is picked, a fork without replacements replays every call up to that step."""
    trajectory = steps(name)
    for step in trajectory:
        plan = plan_fork(trajectory, _spec(step.ref.step_id))

        assert [r.call.tool_call_id for r in plan.replay] == _calls_through(
            trajectory, step.ref.step_id
        )
        assert plan.session[-1] == step.raw


@pytest.mark.parametrize(("name", "step_id", "_prefix"), CASES)
def test_no_edit_keeps_the_point_and_replays_through_it(name, step_id, _prefix):
    trajectory = steps(name)

    plan = plan_fork(trajectory, _spec(step_id))

    assert [s["step_id"] for s in plan.session] == list(range(1, step_id + 1))
    assert [r.call.tool_call_id for r in plan.replay] == _calls_through(trajectory, step_id)
    assert plan.live == ()


@pytest.mark.parametrize(("name", "step_id", "prefix"), CASES)
def test_edit_tool_result_changes_only_the_conversation(name, step_id, prefix):
    """A changed result goes only into the conversation; rerunning the record builds the env."""
    trajectory = steps(name)
    call_id = _call_id(trajectory, step_id, prefix)

    plan = plan_fork(trajectory, _spec(step_id, [EditToolResult(call_id, "바꾼 결과")]))

    contents = [r["content"] for r in plan.session[-1]["observation"]["results"]]
    assert "바꾼 결과" in contents
    original = next(s for s in trajectory if s.ref.step_id == step_id).raw
    assert "바꾼 결과" not in [r["content"] for r in original["observation"]["results"]]
    assert [r.call.tool_call_id for r in plan.replay] == _calls_through(trajectory, step_id)


@pytest.mark.parametrize(("name", "step_id", "_prefix"), CASES)
def test_edit_tool_call_runs_the_edited_calls_instead_of_replaying_them(name, step_id, _prefix):
    trajectory = steps(name)
    step = next(s for s in trajectory if s.ref.step_id == step_id)
    first = step.tool_calls[0]
    edited = dict(first.arguments) | {next(iter(first.arguments)): "바꾼 명령"}

    plan = plan_fork(
        trajectory, _spec(step_id, [EditToolCall(first.tool_call_id, first.function_name, edited)])
    )

    assert [r.call.tool_call_id for r in plan.replay] == _calls_through(trajectory, step_id - 1)
    assert [c.tool_call_id for c in plan.live] == [c.tool_call_id for c in step.tool_calls]
    assert plan.live[0].arguments == edited
    assert "observation" not in plan.session[-1]
    assert plan.session[-1]["tool_calls"][0]["arguments"] == edited
    assert plan.session[-1]["tool_calls"][1:] == step.raw["tool_calls"][1:]


@pytest.mark.parametrize("name", ["terminus-2-failure", "mini-swe-agent-success"])
def test_append_user_message_at_the_end(name):
    trajectory = steps(name)
    last = trajectory[-1].ref.step_id

    plan = plan_fork(trajectory, _spec(last, [AppendUserMessage("테스트를 한 번 더 돌려")]))

    assert plan.session[-1] == {
        "step_id": last + 1,
        "source": "user",
        "message": "테스트를 한 번 더 돌려",
        "extra": {"fork_edit": "append_user_message"},
    }
    assert len(plan.replay) == len(_calls_through(trajectory, last))


def test_edit_tool_call_can_remove_a_call_from_the_point():
    """Removing a call drops it both from the fork point step and from the calls to rerun."""
    trajectory = steps("terminus-2-failure")
    step = next(s for s in trajectory if s.ref.step_id == 5)
    removed, kept = step.tool_calls

    plan = plan_fork(trajectory, _spec(5, [EditToolCall(removed.tool_call_id, None, None)]))

    assert [c["tool_call_id"] for c in plan.session[-1]["tool_calls"]] == [kept.tool_call_id]
    assert [c.tool_call_id for c in plan.live] == [kept.tool_call_id]


@pytest.mark.parametrize(("name", "step_id", "_prefix"), CASES)
def test_model_override_does_not_change_the_plan(name, step_id, _prefix):
    """The model changes when the harness starts; conversation and replay match a plain fork."""
    trajectory = steps(name)

    swapped = plan_fork(trajectory, _spec(step_id, overrides=Overrides(model="openrouter/x")))

    assert swapped == plan_fork(trajectory, _spec(step_id))


def test_copied_context_is_in_the_conversation_but_not_replayed_twice():
    """The start of a later part copies the earlier part, whose calls already ran there."""
    call = {"tool_call_id": "c1", "function_name": "bash", "arguments": {"command": "make"}}
    first = {
        "steps": [
            {"step_id": 1, "source": "user"},
            {"step_id": 2, "source": "agent", "tool_calls": [call]},
        ]
    }
    second = {
        "steps": [
            {"step_id": 1, "source": "agent", "tool_calls": [call], "is_copied_context": True},
            {"step_id": 2, "source": "agent", "tool_calls": [call | {"tool_call_id": "c2"}]},
        ]
    }
    point = ForkPoint(rollout_id="r", part=1, step_id=2)

    plan = plan_fork(load_trajectory([first, second]), ForkSpec(forked_from=point))

    assert [r.call.tool_call_id for r in plan.replay] == ["c1", "c2"]
    assert [s["step_id"] for s in plan.session] == [1, 2]
    assert plan.session[0]["is_copied_context"] is True


def test_copied_steps_of_a_forked_rollout_are_replayed():
    """The start of a forked rollout is steps copied from the original rollout. They never ran in
    this trajectory, so forking it again must rerun them to rebuild the environment."""
    call = {"tool_call_id": "c1", "function_name": "bash", "arguments": {"command": "make"}}
    forked = {
        "steps": [
            {"step_id": 1, "source": "user", "is_copied_context": True},
            {"step_id": 2, "source": "agent", "tool_calls": [call], "is_copied_context": True},
            {"step_id": 3, "source": "agent", "tool_calls": [call | {"tool_call_id": "c2"}]},
        ]
    }
    point = ForkPoint(rollout_id="r", part=0, step_id=3)

    plan = plan_fork(load_trajectory([forked]), ForkSpec(forked_from=point))

    assert [r.call.tool_call_id for r in plan.replay] == ["c1", "c2"]


def test_same_call_of_the_original_and_its_fork_is_replayed_twice():
    """Forking a fork of a fork, the same command with the same renumbered id from the original and
    the first fork reruns twice, since both ran."""
    call = {"tool_call_id": "call_0_1", "function_name": "bash", "arguments": {"command": "ls"}}
    forked = {
        "steps": [
            {"step_id": 1, "source": "agent", "tool_calls": [call], "is_copied_context": True},
            {"step_id": 2, "source": "agent", "tool_calls": [call], "is_copied_context": True},
            {"step_id": 3, "source": "agent", "tool_calls": [call | {"tool_call_id": "c3"}]},
        ]
    }
    point = ForkPoint(rollout_id="r", part=0, step_id=3)

    plan = plan_fork(load_trajectory([forked]), ForkSpec(forked_from=point))

    assert [r.ref.step_id for r in plan.replay] == [1, 2, 3]


@pytest.mark.parametrize(
    ("step_id", "edits"),
    [
        (99, []),
        (1, [EditToolResult(None, "x")]),
        (2, [EditToolResult("call_0_1", "x")]),
        (3, [EditToolCall("call_9_9", None, None)]),
    ],
)
def test_a_spec_that_does_not_fit_the_trajectory_is_refused(step_id, edits):
    """Missing point, tool edit on a user step, per-call result on a one-screen step, bad call."""
    with pytest.raises(ForkPlanError):
        plan_fork(steps("terminus-2-failure"), _spec(step_id, edits))
