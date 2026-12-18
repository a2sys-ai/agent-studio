from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field, field_validator

from studio.models.access import Action, EditorRead
from studio.models.workflow import StoredVisibility, VisibilityName


class ExperimentCreate(BaseModel):
    """New Experiment. The server fills the owner from the session user."""

    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=2000)
    notify: bool = True
    slack_channel: str | None = Field(default=None, min_length=1, max_length=80)

    @field_validator("name")
    @classmethod
    def _trimmed(cls, value: str) -> str:
        """Names that differ only in surrounding spaces are the same name; untrimmed they would
        pass the duplicate check."""
        stripped = value.strip()
        if not stripped:
            raise ValueError("name must not be blank")
        return stripped


class ExperimentUpdate(BaseModel):
    """Experiment settings. Fields not sent are left unchanged."""

    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    notify: bool | None = None
    slack_channel: str | None = Field(default=None, min_length=1, max_length=80)
    # Only the owner and admins can change it.
    visibility: VisibilityName | None = None

    @field_validator("name")
    @classmethod
    def _trimmed(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        if not stripped:
            raise ValueError("name must not be blank")
        return stripped


class ExperimentRead(BaseModel):
    id: UUID
    name: str
    description: str
    # Owner email. Same value as `owner_email`, kept under the old name too.
    owner: str
    owner_email: str
    visibility: StoredVisibility
    editors: list[EditorRead]
    # Actions the requesting user can take on this Experiment.
    can: list[Action]
    notify: bool
    slack_channel: str | None
    created_at: datetime
