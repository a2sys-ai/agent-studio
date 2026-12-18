"""Read an ATIF trajectory into the list of steps the fork engine works with.

This package does not import harbor, so it reads the ATIF JSON directly; the raw step stays in
`Step.raw`.

Parts: terminus-2 splits on summarizing into `trajectory.cont-N.json`, restarting step_id at 1, so
steps are addressed as (part, step_id).

Pairing observations with calls: `source_call_id` links them when present. Without it, harbor's
converters differ: mini-swe-agent leaves one result per call in order with an empty
`source_call_id`, while terminus-2 leaves one screen result for a step with several commands. So
without pairing information, results are paired by order when their count equals the number of
calls, and otherwise kept as step-level results (`call_id` None).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any


class TrajectoryError(ValueError):
    """The trajectory has a shape the fork engine cannot read."""


@dataclass(frozen=True)
class StepRef:
    """Position of one step: part number (from 0) and the ATIF step_id within that part."""

    part: int
    step_id: int


@dataclass(frozen=True)
class ToolCall:
    """ATIF `ToolCall`, with ATIF's field names."""

    tool_call_id: str
    function_name: str
    arguments: dict[str, Any]


@dataclass(frozen=True)
class ToolResult:
    """One ATIF `ObservationResult`.

    `call_id` None means a step-level result not tied to a known call.
    """

    call_id: str | None
    content: Any


@dataclass(frozen=True)
class Step:
    ref: StepRef
    # ATIF `source`: "system", "user", "agent".
    source: str
    tool_calls: tuple[ToolCall, ...]
    # In the ATIF observation's order, which edits use to find the place in the raw step.
    results: tuple[ToolResult, ...]
    copied: bool
    raw: dict[str, Any]

    def result_of(self, call_id: str) -> ToolResult | None:
        """The result of that call, or None if it could not be paired."""
        return next((result for result in self.results if result.call_id == call_id), None)


def load_trajectory(parts: Sequence[dict[str, Any]]) -> tuple[Step, ...]:
    """Read the ATIF parts in order into one list of steps; `parts[0]` is `trajectory.json`."""
    steps: list[Step] = []
    for part, trajectory in enumerate(parts):
        raw_steps = trajectory.get("steps")
        if not isinstance(raw_steps, list) or not raw_steps:
            raise TrajectoryError(f"조각 {part} 에 스텝이 없다")
        steps.extend(_step(part, raw) for raw in raw_steps)
    return tuple(steps)


def _step(part: int, raw: dict[str, Any]) -> Step:
    step_id = raw.get("step_id")
    source = raw.get("source")
    if not isinstance(step_id, int) or source not in ("system", "user", "agent"):
        raise TrajectoryError(
            f"조각 {part} 의 스텝 모양이 다르다: step_id={step_id!r}, source={source!r}"
        )
    calls = tuple(
        ToolCall(
            tool_call_id=call["tool_call_id"],
            function_name=call["function_name"],
            arguments=call.get("arguments") or {},
        )
        for call in raw.get("tool_calls") or ()
    )
    return Step(
        ref=StepRef(part=part, step_id=step_id),
        source=source,
        tool_calls=calls,
        results=_paired(calls, (raw.get("observation") or {}).get("results") or ()),
        copied=bool(raw.get("is_copied_context")),
        raw=raw,
    )


def _paired(
    calls: tuple[ToolCall, ...], results: Sequence[dict[str, Any]]
) -> tuple[ToolResult, ...]:
    """Decide which call each observation result belongs to (see the module docstring)."""
    if any(result.get("source_call_id") for result in results):
        return tuple(
            ToolResult(result.get("source_call_id"), result.get("content")) for result in results
        )
    if calls and len(results) == len(calls):
        return tuple(
            ToolResult(call.tool_call_id, result.get("content"))
            for call, result in zip(calls, results, strict=True)
        )
    return tuple(ToolResult(None, result.get("content")) for result in results)
