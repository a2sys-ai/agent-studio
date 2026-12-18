"""Who can do what to which resource. Decides, per action, who is allowed."""

import enum
from collections.abc import Collection
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from studio.core.errors import Forbidden, ValidationFailed
from studio.database.tables import (
    Experiment,
    ExperimentEditor,
    Role,
    User,
    Visibility,
)
from studio.models.access import Action, EditorRead
from studio.models.auth import SignedInUser


class _Who(enum.Flag):
    ADMIN = enum.auto()
    OWNER = enum.auto()
    EDITOR = enum.auto()
    # Anyone signed in who can see a Public resource.
    ANYONE = enum.auto()


_OWNING = _Who.ADMIN | _Who.OWNER
_READS = frozenset({Action.VIEW, Action.VIEW_PRIVATE_RUNS})
_GRANTS: dict[Action, _Who] = {
    Action.VIEW: _OWNING | _Who.EDITOR | _Who.ANYONE,
    Action.VIEW_PRIVATE_RUNS: _OWNING | _Who.EDITOR,
    Action.RUN: _OWNING | _Who.EDITOR | _Who.ANYONE,
    Action.EDIT: _OWNING | _Who.EDITOR,
    Action.DELETE_RUN: _OWNING | _Who.EDITOR,
    Action.SET_CREDENTIAL: _OWNING,
    Action.DELETE: _OWNING,
    Action.MANAGE_ACCESS: _OWNING,
    Action.TRANSFER: _OWNING,
}

# Actions a token request cannot take, even as admin.
_NOT_BY_TOKEN = frozenset({Action.TRANSFER})

MAX_EDITORS = 50
TOO_MANY_EDITORS = f"Up to {MAX_EDITORS} Editors can be added. Remove another user first."

# Reason given to someone who can see a resource but not take the action, including whom to ask.
REASONS: dict[Action, str] = {
    Action.RUN: "Only the Owner and Editors can run. Ask the Owner.",
    Action.EDIT: "Only the Owner and Editors can edit. Ask the Owner.",
    Action.DELETE_RUN: "Only the submitter, the Owner and Editors can delete a run. Ask the Owner.",
    Action.SET_CREDENTIAL: "Only the Owner can change the credential. Ask the Owner.",
    Action.DELETE: "Only the Owner can delete this. Ask the Owner.",
    Action.MANAGE_ACCESS: "Only the Owner can change Access and Editors. Ask the Owner.",
    Action.TRANSFER: "Only the Owner can transfer ownership to another user. Ask the Owner.",
}
# The error code of each refusal, so the screen can show its own text for the action.
REASON_CODES: dict[Action, str] = {
    Action.RUN: "only_editors_run",
    Action.EDIT: "only_editors_edit",
    Action.DELETE_RUN: "only_editors_delete_run",
    Action.SET_CREDENTIAL: "only_owner_sets_credential",
    Action.DELETE: "only_owner_deletes",
    Action.MANAGE_ACCESS: "only_owner_manages_access",
    Action.TRANSFER: "only_owner_transfers",
}
TOKEN_CANNOT_TRANSFER = (
    "The Owner cannot be changed with an API token. Sign in to the app and change it there."
)
ALREADY_OWNER = "This user is already the Owner. Select another user."
OWNER_NOT_SIGNED_IN = "This account has never signed in. Ask the account's user to sign in first."
OWNER_IS_VIEWER = "A Viewer cannot become the Owner. Select a user whose role is Member or higher."


@dataclass(frozen=True)
class Subject:
    """The resource being judged. `editors` is the Editors table and the resource's key in it."""

    owner_email: str
    visibility: Visibility
    # None for resources without Editors (Toolkit, Component).
    editors: tuple[type, Any] | None
    # Whether any member can run the resource when it is Public (Agent, Workflow).
    open_run: bool = False


def experiment(row: Experiment) -> Subject:
    return Subject(row.owner, row.visibility, (ExperimentEditor, row.id))


def created(created_by: str) -> Subject:
    """Toolkits and Components: no Access or Editors; creator and admins edit and delete them."""
    return Subject(created_by, Visibility.PUBLIC, None)


def is_admin(user: SignedInUser) -> bool:
    return user.role.is_admin


def can_write(role: Role | None) -> bool:
    """Viewers and accounts without a users row are read-only."""
    return role is not None and role is not Role.VIEWER


def _passes(user: SignedInUser, subject: Subject, action: Action, *, editor: bool) -> bool:
    if action not in _READS and not can_write(user.role):
        return False
    if user.via_token and action in _NOT_BY_TOKEN:
        return False
    grants = _GRANTS[action]
    if _Who.ADMIN in grants and is_admin(user):
        return True
    if _Who.OWNER in grants and subject.owner_email == user.email:
        return True
    public = subject.visibility is Visibility.PUBLIC and (
        action is not Action.RUN or subject.open_run
    )
    if _Who.ANYONE in grants and public:
        return True
    return _Who.EDITOR in grants and editor


async def allowed(
    session: AsyncSession, user: SignedInUser, subject: Subject, action: Action
) -> bool:
    if _passes(user, subject, action, editor=False):
        return True
    if _Who.EDITOR not in _GRANTS[action] or subject.editors is None:
        return False
    table, key = subject.editors
    editor = await session.get(table, (key, user.email)) is not None
    return _passes(user, subject, action, editor=editor)


async def editors_of(
    session: AsyncSession, table: type, keys: list[Any]
) -> dict[Any, list[EditorRead]]:
    """Editors per resource key, ordered by email."""
    key_column = _key_column(table)
    rows = await session.execute(
        select(key_column, table.email, func.coalesce(User.name, ""), table.added_at)
        .outerjoin(User, User.email == table.email)
        .where(key_column.in_(keys))
        .order_by(table.email)
    )
    out: dict[Any, list[EditorRead]] = {}
    for key, email, name, added_at in rows:
        out.setdefault(key, []).append(EditorRead(email=email, name=name, added_at=added_at))
    return out


def _key_column(table: type) -> Any:
    return next(c for c in table.__table__.primary_key.columns if c.name != "email")


def can(user: SignedInUser, subject: Subject, editors: Collection[str]) -> list[Action]:
    """Actions the user can take on this resource. The screen enables buttons from it."""
    editor = user.email in editors
    return [action for action in Action if _passes(user, subject, action, editor=editor)]


async def require(
    session: AsyncSession,
    user: SignedInUser,
    subject: Subject,
    action: Action,
    refusal: Exception | None = None,
) -> None:
    """Without `refusal`, raises 403 with the action's `REASONS` entry."""
    if user.via_token and action in _NOT_BY_TOKEN:
        raise Forbidden(TOKEN_CANNOT_TRANSFER, code="no_token_for_owner")
    if not await allowed(session, user, subject, action):
        raise refusal or Forbidden(REASONS[action], code=REASON_CODES[action])


async def checked_editors(session: AsyncSession, owner_email: str, emails: list[str]) -> list[str]:
    """Emails allowed as Editors, lowercased and sorted. 422 if any one is not allowed."""
    wanted = sorted({email.strip().lower() for email in emails})
    if len(wanted) > MAX_EDITORS:
        raise ValidationFailed(TOO_MANY_EDITORS, code="too_many_editors")
    roles = dict(
        (await session.execute(select(User.email, User.role).where(User.email.in_(wanted)))).all()
    )
    for email in wanted:
        if email == owner_email:
            raise ValidationFailed(
                f"{email}: The Owner does not need to be added to Editors.",
                code="editor_is_owner",
                params={"email": email},
            )
        if email not in roles:
            raise ValidationFailed(
                f"{email}: This account has never signed in. "
                "Ask the account's user to sign in first.",
                code="editor_never_signed_in",
                params={"email": email},
            )
        if not can_write(roles[email]):
            raise ValidationFailed(
                f"{email}: A Viewer cannot edit. Change their role first.",
                code="editor_is_viewer",
                params={"email": email},
            )
    return wanted


async def set_editors(
    session: AsyncSession, user: SignedInUser, subject: Subject, emails: list[str]
) -> None:
    """Replace Editors with the given list. Callers lock the resource row and check permission."""
    wanted = await checked_editors(session, subject.owner_email, emails)
    table, key = subject.editors
    key_column = _key_column(table)
    rows = await session.scalars(select(table).where(key_column == key))
    current = {row.email: row for row in rows}
    for email, row in current.items():
        if email not in wanted:
            await session.delete(row)
    for email in wanted:
        if email not in current:
            session.add(table(**{key_column.name: key, "email": email, "added_by": user.email}))
    await session.flush()


async def checked_new_owner(session: AsyncSession, subject: Subject, email: str) -> str:
    """The email, lowercased, if it can become owner. 422 otherwise."""
    wanted = email.strip().lower()
    if wanted == subject.owner_email:
        raise ValidationFailed(ALREADY_OWNER, code="already_owner")
    role = await session.scalar(select(User.role).where(User.email == wanted))
    if role is None:
        raise ValidationFailed(OWNER_NOT_SIGNED_IN, code="owner_never_signed_in")
    if not can_write(role):
        raise ValidationFailed(OWNER_IS_VIEWER, code="owner_is_viewer")
    return wanted


async def swap_owner_into_editors(
    session: AsyncSession, user: SignedInUser, subject: Subject, new_owner: str
) -> None:
    """Add the previous owner to Editors and remove the new one. `subject` is the old value."""
    table, key = subject.editors
    key_name = _key_column(table).name
    joined = await session.get(table, (key, new_owner))
    if joined is not None:
        await session.delete(joined)
    if await session.get(table, (key, subject.owner_email)) is None:
        session.add(table(**{key_name: key, "email": subject.owner_email, "added_by": user.email}))
    await session.flush()
