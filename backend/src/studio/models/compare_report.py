from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from studio.models.compare import MAX_GROUPS, CompareGroupInput, TrialMetric, check_runs_unique

# The metric a report leads with: success rate or a trial metric.
PrimaryMetric = Literal["success_rate"] | TrialMetric

# By task's Task filter: all Tasks, Tasks whose result differs across Runs, or across repeats.
TaskFilter = Literal["all", "runs", "repeats"]

BASE_GROUP_OUT_OF_RANGE = (
    "The Baseline must be one of the report's groups. Choose the Baseline group again."
)

Groups = list[CompareGroupInput]


class CompareReportCreate(BaseModel):
    """A compare-screen setup and the description people added. Results are not stored; they are
    recalculated on open."""

    # The Compare screen's Experiment, even when groups hold other experiments' Runs.
    experiment_id: UUID
    title: str = Field(min_length=1, max_length=200)
    question: str = Field(default="", max_length=2000)
    primary_metric: PrimaryMetric
    groups: Groups = Field(min_length=2, max_length=MAX_GROUPS)
    # Index of the base group: compare results order `contrasts` by group, so it is an index, not
    # a name. null saves without a Baseline.
    base_group: int | None = Field(ge=0)
    description: str = Field(default="", max_length=20000)
    task_filter: TaskFilter = "runs"

    @model_validator(mode="after")
    def _check_groups(self) -> "CompareReportCreate":
        check_runs_unique(self.groups)
        if self.base_group is not None and self.base_group >= len(self.groups):
            raise ValueError(BASE_GROUP_OUT_OF_RANGE)
        return self


class CompareReportUpdate(BaseModel):
    """Edits to a report; fields not sent stay. A null `base_group` clears the Baseline.

    Changing only `groups` can leave `base_group` outside them, so `update` in
    `services/compare_reports.py` checks the combination.
    """

    title: str | None = Field(default=None, min_length=1, max_length=200)
    question: str | None = Field(default=None, max_length=2000)
    primary_metric: PrimaryMetric | None = None
    groups: Groups | None = Field(default=None, min_length=2, max_length=MAX_GROUPS)
    base_group: int | None = Field(default=None, ge=0)
    description: str | None = Field(default=None, max_length=20000)
    task_filter: TaskFilter | None = None

    @model_validator(mode="after")
    def _check_groups(self) -> "CompareReportUpdate":
        if self.groups is not None:
            check_runs_unique(self.groups)
        return self


class CompareReportRead(BaseModel):
    """One report. The screen recalculates it by calling the compare API with `groups`."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    experiment_id: UUID
    title: str
    question: str
    primary_metric: PrimaryMetric
    groups: Groups
    base_group: int | None
    description: str
    task_filter: TaskFilter
    creator: str
    created_at: datetime
    updated_at: datetime
