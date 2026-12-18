import uuid
from typing import Annotated, Literal

from pydantic import BaseModel, Field, model_validator

from studio.models.run import MAX_REPEATS

# Most compare groups allowed, the same as the screen's Add group limit.
MAX_GROUPS = 6

# Fewest repeats that allow a difference verdict. A display policy, not statistical sufficiency.
MIN_RUNS_FOR_INTERVAL = 5

# Run condition axes; each is a set of fields that move together (`AXIS_FIELDS` in services).
ConditionAxis = Literal["model", "agent", "harness", "agent_options", "config"]

# Condition status against the base group. Without a record, sameness is unknown.
ConditionStatus = Literal["match", "differs", "unknown"]

# Why a group's totals are withheld: results unreadable, no planned list, or no finished Run.
WithheldReason = Literal["fetch_failed", "plan_unknown", "no_runs"]

# Metrics observed per trial: cost from trial results, the rest from `runs.trial_metrics`. The
# order is the Summary tab's row order.
TrialMetric = Literal[
    "cost_usd",
    "tokens_input",
    "tokens_output",
    "cache_hit_rate",
    "tool_calls",
    "llm_calls",
    "input_per_call",
]


class CompareGroupInput(BaseModel):
    """One compare group, holding Runs of a single batch only."""

    name: str = Field(min_length=1, max_length=200)
    # A group holds at most as many Runs as one batch (`MAX_REPEATS` in `models/run.py`).
    run_ids: list[uuid.UUID] = Field(min_length=1, max_length=MAX_REPEATS)


def check_runs_unique(groups: list[CompareGroupInput]) -> None:
    """A Run belongs to one group only. Compare reports take their setup by the same rule."""
    run_ids = [run_id for group in groups for run_id in group.run_ids]
    if len(run_ids) != len(set(run_ids)):
        raise ValueError("a run can belong to only one group")


class CompareRequest(BaseModel):
    groups: list[CompareGroupInput] = Field(min_length=2, max_length=MAX_GROUPS)

    @model_validator(mode="after")
    def _check_groups(self) -> "CompareRequest":
        check_runs_unique(self.groups)
        return self


class CompareExportRequest(CompareRequest):
    """A compare to export as the Summary table. Rows follow `groups`, and the difference columns
    are against `baseline`, an index into `groups`; null leaves them empty."""

    baseline: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _baseline_in_range(self) -> "CompareExportRequest":
        if self.baseline is not None and self.baseline >= len(self.groups):
            raise ValueError("baseline must point at one of the groups")
        return self


class StatsRequest(BaseModel):
    """Fills every Summary row with each group's own values.

    Kept apart from `CompareRequest` so unchecked Runs do not change the compare's common Tasks
    and intervals. The group count is not capped; it is the number of Run sets in Summary.
    """

    groups: list[CompareGroupInput] = Field(min_length=1)

    @model_validator(mode="after")
    def _check_groups(self) -> "StatsRequest":
        check_runs_unique(self.groups)
        return self


class MetricValue(BaseModel):
    """One group metric. null when no value can be given; the observed count stays."""

    value: float | None
    # Attempts with an observed value and planned attempts; the denominator differs per metric.
    observed: int
    planned: int


class MetricDelta(BaseModel):
    """Difference against the base group, computed only over Tasks both groups observed."""

    value: float | None
    tasks: int
    # Bonferroni-corrected bootstrap interval. `limited` gives the difference without an interval.
    low: float | None = None
    high: float | None = None
    level: float | None = None
    verdict: Literal["better", "worse", "uncertain", "limited"] | None = None
    # Both groups' success rates over the Tasks behind a cost difference, so cost is not read alone.
    # For success rate, set only when Tasks with every trial ungraded in one group were left out.
    scope_success: float | None = None
    scope_base_success: float | None = None


class RunScore(BaseModel):
    """One point on the repeat stability tab: a Run's success rate within the compared Tasks."""

    id: uuid.UUID
    run_id: str
    run_name: str | None
    success_rate: float | None


class TrialMetricValue(BaseModel):
    """One trial metric's group value: per-Task means averaged with equal weight per Task."""

    metric: TrialMetric
    value: MetricValue


class TaskMetric(BaseModel):
    value: float | None
    observed: int


class GroupStats(BaseModel):
    """One group's totals. `GroupSummary` adds the values against the base group."""

    name: str
    run_ids: list[uuid.UUID]
    # Runs left out of the totals: still running or results unreadable.
    in_progress: list[uuid.UUID]
    fetch_failed: list[uuid.UUID]
    # Why the totals are withheld. Empty means there are values.
    withheld: list[WithheldReason]
    success_rate: MetricValue
    trial_metrics: list[TrialMetricValue]
    success_std: float | None
    runs: list[RunScore]


class Contrast(BaseModel):
    """This group against one base group. The screen takes the one for the chosen base group."""

    # Condition status per axis. The condition verdict skips axes that are allowed to differ.
    axes: dict[ConditionAxis, ConditionStatus]
    success_delta: MetricDelta
    trial_metrics: dict[TrialMetric, MetricDelta]


class GroupSummary(GroupStats):
    # In group order, the values with that group as the base. A group's own slot is null.
    contrasts: list[Contrast | None]


class TaskTrial(BaseModel):
    """A trial selectable in a Task cell. Its trace opens by Run id and trial name."""

    run_id: uuid.UUID
    run_name: str | None
    trial_name: str
    resolved: bool
    reward: float | None
    cost: float | None
    # Whether the trial is from a mean-metric dataset (`SCORE_CONFIGS` in `models/scoring.py`);
    # the screen then shows the reward instead of pass or fail.
    mean_scored: bool


class TaskToolCalls(BaseModel):
    """Calls per trial for one tool name, averaged over trials with per-name counts. Trials that
    did not call it count as 0."""

    name: str
    value: float


class TaskCell(BaseModel):
    planned: int
    resolved: int
    exceptions: int
    # Trials that ended in an exception without grading. They count in none of `planned`,
    # `resolved`, `exceptions` or `trials`; their 0.0 reward is a filled-in value.
    ungraded: int
    not_run: int
    success_rate: float
    metrics: dict[TrialMetric, TaskMetric]
    trials: list[TaskTrial]
    # Most-called names first. Trials without per-name counts are left out of both fields.
    tool_names: list[TaskToolCalls]
    tool_names_observed: int


class TaskRow(BaseModel):
    task: str
    # Whether the row is in the aggregation scope (common Tasks). Rows outside are only shown.
    in_scope: bool
    # In group order. null when the Task is not in the group's plan or the group is withheld;
    # `GroupSummary.withheld` tells the two apart.
    cells: list[TaskCell | None]


class ConditionField(BaseModel):
    name: str
    axis: ConditionAxis | None
    # In group order, the values of that group's Runs. Unrecorded values are null.
    values: list[list[str | None]]


class ConditionsRequest(BaseModel):
    """Columns of the Conditions tab. Results are not read, so it is kept apart from
    `CompareRequest`, where unchecked Runs would enter the Summary and By task totals."""

    # In column order, each column's Run ids. A column is one Run set's repeats, so the cap matches
    # `CompareGroupInput`; the column count is not capped.
    groups: list[Annotated[list[uuid.UUID], Field(min_length=1, max_length=MAX_REPEATS)]] = Field(
        min_length=1
    )
    # Index of the baseline column for axis states. null gives no axis states.
    baseline: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _baseline_in_range(self) -> "ConditionsRequest":
        if self.baseline is not None and self.baseline >= len(self.groups):
            raise ValueError("baseline must point at one of the groups")
        return self


class ConditionsResult(BaseModel):
    conditions: list[ConditionField]
    # In column order, axis states against the baseline column. null for the baseline column
    # itself and when there is no baseline.
    axes: list[dict[ConditionAxis, ConditionStatus] | None]


class CompareResult(BaseModel):
    comparable: bool
    reason: Literal["different_dataset", "no_common_task"] | None
    tasks_in_scope: int
    excluded_tasks: list[str]
    groups: list[GroupSummary]
    tasks: list[TaskRow]
    conditions: list[ConditionField]
    resamples: int
    seed: int
