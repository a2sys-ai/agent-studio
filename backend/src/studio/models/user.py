from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict

from studio.database.tables import Role
from studio.models.auth import SignInMethod


class UserMatch(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    email: str
    name: str
    # Viewers cannot be Editors or owners, so the screen blocks that choice.
    role: Role


class UserSearchResult(BaseModel):
    items: list[UserMatch]
    # Total matches. `items` holds the first few of them.
    total: int


class UserAccountName(BaseModel):
    """The sign-in account name a screen shows instead of the email."""

    email: str
    account_name: str


class UserRead(BaseModel):
    email: str
    name: str
    role: Role
    sign_in_method: SignInMethod
    # GitHub login shown instead of the email. Null for Google users and users without a login yet.
    account_name: str | None = None
    last_login_at: datetime | None = None
    # Null when unset, meaning the deployment's default cluster.
    cluster: str | None = None


class UserUpdate(BaseModel):
    """Changes only the given fields. `owner`, the old value of `admin`, is not accepted.

    `cluster` set to null clears it; leaving it out keeps it."""

    role: Literal["admin", "member", "viewer"] | None = None
    cluster: str | None = None
