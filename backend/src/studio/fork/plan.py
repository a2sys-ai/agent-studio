"""Apply a fork spec to a list of steps to decide the conversation for the harness and the calls
to rerun in the environment.

| Edit | Harness conversation | Replayed calls | Newly run calls |
|---|---|---|---|
| None | Through the point | Through the point | None |
| Edit tool result | Through the point, observation edited | Through the point | None |
| Edit tool call | Through the point, calls edited, no observation | Before the point | Its calls |
| Append user message | Through the point, plus the message | Through the point | None |

The conversation uses the recorded observations, which the model originally saw; replay output
only decides mismatches. The exception is a fork-point step with no recorded observation and
unedited calls, whose result the harness fills from replay output.

The conversation holds only the part containing the point. Replay reruns the calls up to the point
across parts. At the start of a later part, a copied call whose id, name and arguments match one
from an earlier part already ran and is skipped. Copies a fork made are all rerun, since
harnesses number call ids from scratch in every run.

An appended user message gets `extra.fork_edit`, marking in ATIF which text the fork added.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from studio.fork.spec import (
    APPEND_USER_MESSAGE,
    AppendUserMessage,
    EditToolCall,
    EditToolResult,
    ForkSpec,
)
from studio.fork.trajectory import Step, StepRef, ToolCall, ToolResult


class ForkPlanError(ValueError):
    """The fork spec does not fit this trajectory."""


@dataclass(frozen=True)
class ReplayCall:
    """One recorded call to rerun and the recorded result to compare with."""

    ref: StepRef
    call: ToolCall
    recorded: ToolResult | None


@dataclass(frozen=True)
class ForkPlan:
    # Tells whether the last step of `session` is the point or an appended user message.
    point: StepRef
    # ATIF steps for the harness session: copies of the raw steps with edits applied.
    session: tuple[dict[str, Any], ...]
    replay: tuple[ReplayCall, ...]
    # Every call of an edited fork-point step; the harness module inserts their results, since the
    # observation shape differs per harness.
    live: tuple[ToolCall, ...]
    strict: bool


def plan_fork(steps: Sequence[Step], spec: ForkSpec) -> ForkPlan:
    point = spec.forked_from.ref
    index = next((i for i, step in enumerate(steps) if step.ref == point), None)
    if index is None:
        raise ForkPlanError(f"지점이 trajectory 에 없다: {point}")
    step = steps[index]
    call_edits = [edit for edit in spec.edits if isinstance(edit, EditToolCall)]
    if (
        call_edits or any(isinstance(e, EditToolResult) for e in spec.edits)
    ) and step.source != "agent":
        raise ForkPlanError(f"tool 을 바꾸는 지점은 agent 스텝이어야 한다: {point}, {step.source}")

    replay: list[ReplayCall] = []
    executed: set[str] = set()
    for s in steps[: index + 1]:
        if call_edits and s.ref == point:
            continue
        for call in s.tool_calls:
            key = json.dumps(
                [call.tool_call_id, call.function_name, call.arguments], sort_keys=True
            )
            if s.copied and s.ref.part > 0 and key in executed:
                continue
            executed.add(key)
            replay.append(ReplayCall(ref=s.ref, call=call, recorded=s.result_of(call.tool_call_id)))

    session = [copy.deepcopy(s.raw) for s in steps[: index + 1] if s.ref.part == point.part]
    last = session[-1]
    live: tuple[ToolCall, ...] = ()
    for edit in spec.edits:
        if isinstance(edit, EditToolResult):
            _replace_result(step, last, edit)
    if call_edits:
        live = _replace_calls(last, call_edits)
    for edit in spec.edits:
        if isinstance(edit, AppendUserMessage):
            session.append(
                {
                    "step_id": point.step_id + 1,
                    "source": "user",
                    "message": edit.content,
                    "extra": {"fork_edit": APPEND_USER_MESSAGE},
                }
            )
    return ForkPlan(
        point=point, session=tuple(session), replay=tuple(replay), live=live, strict=spec.strict
    )


def _replace_result(step: Step, raw: dict[str, Any], edit: EditToolResult) -> None:
    """Put the replacement text at that result in the raw observation, found by the order of
    `Step.results`."""
    places = [i for i, result in enumerate(step.results) if result.call_id == edit.tool_call_id]
    if len(places) != 1:
        raise ForkPlanError(
            f"바꿀 결과를 하나로 정할 수 없다: tool_call_id={edit.tool_call_id!r}, {len(places)}곳"
        )
    raw["observation"]["results"][places[0]]["content"] = edit.replacement


def _replace_calls(raw: dict[str, Any], edits: list[EditToolCall]) -> tuple[ToolCall, ...]:
    """Edit the calls of the fork-point step and remove its observation.

    Returns every call after editing, as the calls to run anew.
    """
    # Unedited calls keep their raw form, so fields such as ATIF `ToolCall.extra` survive.
    calls = {call["tool_call_id"]: call for call in raw.get("tool_calls") or ()}
    for edit in edits:
        if edit.removes:
            if edit.tool_call_id not in calls:
                raise ForkPlanError(f"뺄 호출이 지점 스텝에 없다: {edit.tool_call_id!r}")
            del calls[edit.tool_call_id]
        else:
            calls[edit.tool_call_id] = {
                "tool_call_id": edit.tool_call_id,
                "function_name": edit.function_name,
                "arguments": edit.arguments or {},
            }
    raw["tool_calls"] = list(calls.values())
    raw.pop("observation", None)
    return tuple(
        ToolCall(
            tool_call_id=call["tool_call_id"],
            function_name=call["function_name"],
            arguments=call.get("arguments") or {},
        )
        for call in calls.values()
    )
