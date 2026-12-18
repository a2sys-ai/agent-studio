"""Rollout API requests and responses."""

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from studio.database.tables import Rollout, RolloutStatus


class StepPoint(BaseModel):
    """Fork point: the last step kept (inclusive), as (ATIF part, step id)."""

    part: int = Field(ge=0)
    step_id: int = Field(ge=1)


class ToolCallReplacement(BaseModel):
    function_name: str
    arguments: dict[str, Any]


class EditToolResult(BaseModel):
    type: Literal["edit_tool_result"]
    # None edits a step-level result (a terminus-2 step with one screen for several commands).
    tool_call_id: str | None = None
    replacement: str


class EditToolCall(BaseModel):
    type: Literal["edit_tool_call"]
    tool_call_id: str
    # None removes the call; an id not in the step adds a new call.
    replacement: ToolCallReplacement | None


class AppendUserMessage(BaseModel):
    type: Literal["append_user_message"]
    content: str


Edit = Annotated[EditToolResult | EditToolCall | AppendUserMessage, Field(discriminator="type")]


class AgentRefIn(BaseModel):
    kind: str
    ref: str


class Overrides(BaseModel):
    # Matches the `Rollout.model` column; an empty string would mean no override.
    model: str | None = Field(default=None, min_length=1, max_length=200)
    agent: AgentRefIn | None = None


class ReplayOptions(BaseModel):
    # When false, mismatches are recorded and replay goes on; when true, it stops at the first.
    strict: bool = False


class ForkRequest(BaseModel):
    """Fork spec without the original rollout id, which the path gives."""

    forked_from: StepPoint
    edits: list[Edit] = []
    overrides: Overrides = Overrides()
    replay: ReplayOptions = ReplayOptions()


class ToolCallOut(BaseModel):
    tool_call_id: str
    function_name: str
    arguments: dict[str, Any]


class ToolResultOut(BaseModel):
    # None means a step-level result not tied to a known call (terminus-2's screen).
    call_id: str | None
    content: Any


class StepOut(BaseModel):
    """One ATIF step, with ATIF's field names."""

    part: int
    step_id: int
    source: str
    message: Any
    tool_calls: list[ToolCallOut]
    results: list[ToolResultOut]
    # Step copied from an earlier rollout (ATIF `is_copied_context`).
    copied: bool


class ForkedFrom(BaseModel):
    rollout_id: uuid.UUID
    part: int
    step_id: int


class ReplayResult(BaseModel):
    status: str | None
    mismatch_count: int | None
    mismatches: list[dict[str, Any]] | None


class Failure(BaseModel):
    kind: str
    message: str | None


class TemplateDifferenceOut(BaseModel):
    item: str
    original: str | None
    fork: str | None


class RolloutOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    forked_from: ForkedFrom | None
    harness: str
    model: str
    status: RolloutStatus
    edit_kind: str | None
    spec: dict[str, Any] | None
    replay: ReplayResult | None
    failure: Failure | None
    # Start condition differences from the original rollout
    # (`rollout_records.TemplateDifference`); None when there is no record to compare.
    template_differences: list[TemplateDifferenceOut] | None
    reward: float | None
    labels: dict[str, str]
    created_by: str
    created_at: datetime
    finished_at: datetime | None

    @classmethod
    def of(cls, rollout: Rollout) -> "RolloutOut":
        forked_from = None
        if rollout.forked_from_id is not None:
            forked_from = ForkedFrom(
                rollout_id=rollout.forked_from_id,
                part=rollout.forked_from_part or 0,
                step_id=rollout.forked_from_step_id or 0,
            )
        replay = None
        if rollout.replay_status is not None:
            replay = ReplayResult(
                status=rollout.replay_status,
                mismatch_count=rollout.mismatch_count,
                mismatches=rollout.mismatches,
            )
        failure = None
        if rollout.failure_kind is not None:
            failure = Failure(kind=rollout.failure_kind, message=rollout.failure_message)
        return cls(
            id=rollout.id,
            forked_from=forked_from,
            harness=rollout.harness,
            model=rollout.model,
            status=rollout.status,
            edit_kind=rollout.edit_kind,
            spec=rollout.spec,
            replay=replay,
            failure=failure,
            template_differences=(
                None
                if rollout.template_differences is None
                else [TemplateDifferenceOut(**d) for d in rollout.template_differences]
            ),
            reward=rollout.reward,
            labels=rollout.labels,
            created_by=rollout.created_by,
            created_at=rollout.created_at,
            finished_at=rollout.finished_at,
        )
