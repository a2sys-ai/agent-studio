import enum
from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


# Sent as `can` in responses, so the values are a contract with the screen.
class Action(enum.Enum):
    VIEW = "view"
    # Includes private runs.
    VIEW_PRIVATE_RUNS = "view_private_runs"
    # Open a session or submit a run.
    RUN = "run"
    EDIT = "edit"
    # Change the credential name a definition points to.
    SET_CREDENTIAL = "set_credential"
    # Delete runs added by someone else.
    DELETE_RUN = "delete_run"
    DELETE = "delete"
    # Change Access and Editors.
    MANAGE_ACCESS = "manage_access"
    # Hand ownership to another user.
    TRANSFER = "transfer"


class EditorRead(BaseModel):
    email: str
    # Empty for an account with no users row.
    name: str
    added_at: datetime


class OwnerUpdate(BaseModel):
    email: str


class EditorsUpdate(BaseModel):
    """The full Editors list. Replaces the current list."""

    emails: list[str]


class ApiTokenCreate(BaseModel):
    name: str = Field(min_length=1, max_length=40, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
    expires_in_days: Literal[30, 90, 365]


class ApiTokenRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    # Last 4 characters of the plaintext.
    hint: str
    expires_at: datetime
    created_at: datetime
    last_used_at: datetime | None


class ApiTokenCreated(ApiTokenRead):
    """The create response, the only place the plaintext appears."""

    token: str
