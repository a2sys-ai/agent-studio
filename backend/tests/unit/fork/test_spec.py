"""JSON shape of the fork spec and the rules between its replacements."""

import pytest

from studio.fork import (
    AgentRef,
    AppendUserMessage,
    EditToolCall,
    EditToolResult,
    ForkPoint,
    ForkSpec,
    ForkSpecError,
    Overrides,
)

POINT = ForkPoint(rollout_id="rollout-1", part=0, step_id=4)


@pytest.mark.parametrize(
    "spec",
    [
        ForkSpec(forked_from=POINT),
        ForkSpec(forked_from=POINT, edits=(EditToolResult("call_1", "patched"),), strict=True),
        ForkSpec(forked_from=POINT, edits=(EditToolResult(None, "screen"),)),
        ForkSpec(
            forked_from=POINT,
            edits=(
                EditToolCall("call_1", "bash", {"command": "ls"}),
                EditToolCall("call_2", None, None),
            ),
        ),
        ForkSpec(forked_from=POINT, edits=(AppendUserMessage("다시 확인해"),)),
        ForkSpec(
            forked_from=POINT,
            overrides=Overrides(model="openrouter/x", agent=AgentRef("commit", "abc1234")),
        ),
    ],
)
def test_spec_survives_json(spec):
    """The backend writes this shape and the fork agent reads it, so a field lost on either side
    changes how the fork runs."""
    assert ForkSpec.from_dict(spec.to_dict()) == spec


def test_spec_json_uses_conventional_names():
    data = ForkSpec(forked_from=POINT, edits=(EditToolCall("call_2", None, None),)).to_dict()

    assert data == {
        "forked_from": {"rollout_id": "rollout-1", "part": 0, "step_id": 4},
        "edits": [{"type": "edit_tool_call", "tool_call_id": "call_2", "replacement": None}],
        "overrides": {"model": None, "agent": None},
        "replay": {"strict": False},
    }


@pytest.mark.parametrize(
    "edits",
    [
        (AppendUserMessage("a"), AppendUserMessage("b")),
        (EditToolCall("call_1", "bash", {}), EditToolResult("call_2", "x")),
        (EditToolResult("call_1", "x"), EditToolResult("call_1", "y")),
    ],
)
def test_conflicting_edits_are_refused(edits):
    with pytest.raises(ForkSpecError):
        ForkSpec(forked_from=POINT, edits=edits)


@pytest.mark.parametrize(
    "data",
    [
        {},
        {"forked_from": {"rollout_id": "r", "part": 0}},
        {
            "forked_from": {"rollout_id": "r", "part": 0, "step_id": 1},
            "edits": [{"type": "rewrite_everything"}],
        },
    ],
)
def test_malformed_spec_is_a_spec_error(data):
    with pytest.raises(ForkSpecError):
        ForkSpec.from_dict(data)


@pytest.mark.parametrize(
    ("spec", "kind"),
    [
        (ForkSpec(forked_from=POINT), "none"),
        (ForkSpec(forked_from=POINT, overrides=Overrides(model="m")), "override_model"),
        (
            ForkSpec(
                forked_from=POINT,
                edits=(
                    EditToolCall("call_1", "bash", {"command": "ls"}),
                    EditToolCall("call_2", None, None),
                    AppendUserMessage("go on"),
                ),
            ),
            "append_user_message+edit_tool_call",
        ),
        (
            ForkSpec(
                forked_from=POINT,
                edits=(EditToolResult("call_1", "patched"),),
                overrides=Overrides(agent=AgentRef("commit", "abc")),
            ),
            "edit_tool_result+override_agent",
        ),
    ],
)
def test_edit_kind_names_what_the_fork_changed(spec, kind):
    assert spec.edit_kind == kind
