from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, computed_field

from studio.models.catalog import VERIFIER_MODEL_DATASETS, takes_reward_check

# Run records and lists refer to sets by this name, so no spaces or slashes. Not `\w`, which in
# pydantic accepts Unicode letters that the screen's ASCII-only regex rejects.
NAME_PATTERN = r"^[A-Za-z0-9_.-]+$"

TaskName = Annotated[str, Field(min_length=1, max_length=300)]


class TaskSetCreate(BaseModel):
    """A new set sent by the Datasets screen. It starts unlocked."""

    name: str = Field(pattern=NAME_PATTERN, min_length=1, max_length=200)
    description: str = Field(default="", max_length=2000)
    dataset: str = Field(min_length=1, max_length=200)
    dataset_version: str | None = Field(default=None, max_length=200)
    # An empty set cannot run, so it is refused at creation. Checking only at lock time would leave
    # an empty set in the list, looking selectable.
    task_names: list[TaskName] = Field(min_length=1)
    # When off, the set is created hidden, visible only to admins.
    published: bool = True


class TaskSetUpdate(BaseModel):
    """Edits to a set. None means unchanged.

    `update` in `services/task_sets.py` decides what a locked set accepts. Dataset and version are
    not here: changing them makes a different set.
    """

    name: str | None = Field(default=None, pattern=NAME_PATTERN, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    task_names: list[TaskName] | None = Field(default=None, min_length=1)
    # No third value for a two-state field: accepting false would do nothing and return 200, and
    # the caller would think the set was unlocked.
    locked: Literal[True] | None = Field(default=None)
    # Reversible, so unlike `locked` it accepts false.
    archived: bool | None = Field(default=None)
    # Can change after locking.
    published: bool | None = Field(default=None)


class TaskSetExperiment(BaseModel):
    """One Experiment that runs on this set belong to."""

    id: UUID
    name: str


class TaskSetSummary(BaseModel):
    """One row in the left tree. Task names are left out, since a set can hold hundreds."""

    # `experiments` is not on the row; the API fills it. The response schema marks it as always
    # present.
    model_config = ConfigDict(
        from_attributes=True, json_schema_serialization_defaults_required=True
    )

    id: UUID
    name: str
    description: str
    dataset: str
    dataset_version: str | None
    task_count: int
    locked: bool
    archived: bool
    published: bool
    # Number of runs on this set. Deletable only at 0.
    run_count: int
    # Experiments those runs belong to, by name.
    experiments: list[TaskSetExperiment] = []
    creator: str
    created_at: datetime

    @computed_field
    @property
    def takes_verifier_model(self) -> bool:
        """Whether the set's dataset calls a model in its verifier step, kept on the set so the
        answer holds after the dataset leaves the registry list.

        A submission that omits the verifier model gets the `verifier_model` setting.
        """
        return self.dataset in VERIFIER_MODEL_DATASETS

    @computed_field
    @property
    def takes_reward_check(self) -> bool:
        return takes_reward_check(self.dataset, self.dataset_version)


class TaskSetRead(TaskSetSummary):
    """Everything about one set. The right panel needs the name list to draw tasks."""

    task_names: list[str]
