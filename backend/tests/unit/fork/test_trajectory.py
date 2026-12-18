"""Reads ATIF as a list of steps, checking pairing and parts on real harness output (fixtures)."""

import pytest
from fakes import steps

from studio.fork import StepRef, TrajectoryError, load_trajectory


def test_mini_swe_agent_results_pair_with_calls_by_order():
    """The mini-swe-agent fixture has one result per call but an empty `source_call_id`."""
    step = next(s for s in steps("mini-swe-agent-success") if s.ref == StepRef(0, 3))

    assert len(step.tool_calls) == 2
    assert [r.call_id for r in step.results] == [c.tool_call_id for c in step.tool_calls]


def test_terminus_2_screen_after_several_commands_is_a_step_level_result():
    """terminus-2 keeps one screen for a step with several commands, owned by no single call."""
    step = next(s for s in steps("terminus-2-failure") if s.ref == StepRef(0, 2))

    assert len(step.tool_calls) == 2
    assert [r.call_id for r in step.results] == [None]


def test_terminus_2_single_command_result_keeps_its_call():
    step = next(s for s in steps("terminus-2-failure") if s.ref == StepRef(0, 3))

    assert [r.call_id for r in step.results] == ["call_1_1"]


def test_parts_restart_step_ids_and_mark_copied_context():
    """terminus-2 splits into parts on summarization and restarts step_id across them."""
    first = {"steps": [{"step_id": 1, "source": "user"}, {"step_id": 2, "source": "agent"}]}
    second = {
        "steps": [
            {"step_id": 1, "source": "user", "is_copied_context": True},
            {"step_id": 2, "source": "agent"},
        ]
    }

    loaded = load_trajectory([first, second])

    assert [s.ref for s in loaded] == [StepRef(0, 1), StepRef(0, 2), StepRef(1, 1), StepRef(1, 2)]
    assert [s.copied for s in loaded] == [False, False, True, False]


@pytest.mark.parametrize(
    "parts",
    [
        [{"steps": []}],
        [{"steps": [{"step_id": "1", "source": "user"}]}],
        [{"steps": [{"step_id": 1, "source": "tool"}]}],
    ],
)
def test_a_shape_fork_cannot_read_is_refused(parts):
    with pytest.raises(TrajectoryError):
        load_trajectory(parts)
