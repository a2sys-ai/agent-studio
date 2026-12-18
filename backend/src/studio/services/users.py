from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from studio.core.config import Settings
from studio.core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from studio.database.base import naive_utcnow
from studio.database.tables import ApiKey, ApiToken, DeletedAccount, Role, User
from studio.models.auth import SignedInUser
from studio.models.user import (
    UserAccountName,
    UserMatch,
    UserRead,
    UserSearchResult,
    UserUpdate,
)
from studio.services import access, execution_clusters

SEARCH_LIMIT = 8
SEARCH_MIN = 2
ADMIN_ONLY = "Only an Admin can change roles. Ask an Admin."
LIST_ADMIN_ONLY = (
    "Only an Admin can see the user list. The role of this account is shown in the user menu."
)
TOKEN_CANNOT_MANAGE_USERS = (
    "A role cannot be changed with an API token. Sign in to the app and change it there."
)
USER_NOT_FOUND = "The user could not be found. Reload the list and try again."
LAST_ADMIN = "The last Admin's role cannot be changed. Make another user an Admin first."
DELETE_ADMIN_ONLY = "Only an Admin can delete users. Ask an Admin."
CANNOT_DELETE_YOURSELF = "An account cannot delete itself. Ask another Admin to delete it."
CANNOT_DELETE_LAST_ADMIN = "The last Admin cannot be deleted. Make another user an Admin first."
_ADMIN_ROLES = (Role.ADMIN, Role.OWNER)


async def search(session: AsyncSession, query: str) -> UserSearchResult:
    """Users whose name or email contains `query`, case-insensitively."""
    needle = query.strip().lower()
    if len(needle) < SEARCH_MIN:
        return UserSearchResult(items=[], total=0)
    matches = func.lower(User.name).contains(needle, autoescape=True) | func.lower(
        User.email
    ).contains(needle, autoescape=True)
    total = await session.scalar(select(func.count()).select_from(User).where(matches))
    rows = await session.scalars(
        select(User).where(matches).order_by(User.name, User.email).limit(SEARCH_LIMIT)
    )
    return UserSearchResult(items=[UserMatch.model_validate(row) for row in rows], total=total or 0)


async def account_names(session: AsyncSession) -> list[UserAccountName]:
    """GitHub users' logins by email.

    A GitHub email is built from the numeric id, so screens show the login. Any signed-in user
    may read it: a GitHub id and its login are public on GitHub too."""
    rows = await session.execute(
        select(User.email, User.account_name)
        .where(User.sign_in_method == "github", User.account_name.is_not(None))
        .order_by(User.email)
    )
    return [UserAccountName(email=email, account_name=name) for email, name in rows]


def _read(row: User) -> UserRead:
    return UserRead(
        email=row.email,
        name=row.name,
        role=row.role,
        sign_in_method=row.sign_in_method,
        account_name=row.account_name,
        last_login_at=row.last_login_at,
        cluster=row.cluster,
    )


async def list_users(session: AsyncSession, viewer: SignedInUser) -> list[UserRead]:
    """Every user who has signed in."""
    if not access.is_admin(viewer):
        raise Forbidden(LIST_ADMIN_ONLY, code="user_list_admin_only")
    rows = await session.scalars(select(User).order_by(User.name, User.email))
    return [_read(row) for row in rows]


async def update_user(
    session: AsyncSession, viewer: SignedInUser, email: str, patch: UserUpdate, settings: Settings
) -> UserRead:
    if viewer.via_token:
        raise Forbidden(TOKEN_CANNOT_MANAGE_USERS, code="no_token_for_roles")
    if not access.is_admin(viewer):
        raise Forbidden(ADMIN_ONLY, code="role_admin_only")
    if patch.cluster is not None and patch.cluster not in execution_clusters.names(settings):
        raise ValidationFailed(
            execution_clusters.UNKNOWN_CLUSTER_CHOICE, code="unknown_cluster_choice"
        )
    # Lock every admin row so two requests demoting different admins at once still leave one.
    admins = list(
        await session.scalars(select(User).where(User.role.in_(_ADMIN_ROLES)).with_for_update())
    )
    row = await session.scalar(
        select(User).where(User.email == email.strip().lower()).with_for_update()
    )
    if row is None:
        raise NotFound(USER_NOT_FOUND, code="no_such_user")
    role = Role(patch.role) if patch.role is not None else row.role
    if row.role.is_admin and not role.is_admin and len(admins) == 1:
        raise Conflict(LAST_ADMIN, code="last_admin")
    row.role = role
    if "cluster" in patch.model_fields_set:
        row.cluster = patch.cluster
    await session.flush()
    return _read(row)


async def delete_user(session: AsyncSession, viewer: SignedInUser, email: str) -> None:
    """Delete the account, its API keys and personal API tokens, and sign it out everywhere.

    Experiments, Agents and Runs it created stay, still naming it as creator. They refer to users
    by email, so an account made again with the same email owns them again.
    """
    if not access.is_admin(viewer):
        raise Forbidden(DELETE_ADMIN_ONLY, code="delete_user_admin_only")
    email = email.strip().lower()
    if email == viewer.email:
        raise Conflict(CANNOT_DELETE_YOURSELF, code="cannot_delete_yourself")
    # Lock every admin row, as update_user does, so two admins deleting each other at once still
    # leave one.
    admins = list(
        await session.scalars(select(User).where(User.role.in_(_ADMIN_ROLES)).with_for_update())
    )
    row = await session.scalar(select(User).where(User.email == email).with_for_update())
    if row is None:
        raise NotFound(USER_NOT_FOUND, code="no_such_user")
    if row.role.is_admin and len(admins) == 1:
        raise Conflict(CANNOT_DELETE_LAST_ADMIN, code="cannot_delete_last_admin")
    await session.execute(delete(ApiKey).where(ApiKey.user_email == email))
    await session.execute(delete(ApiToken).where(ApiToken.user_email == email))
    # The password credential goes with the row (ON DELETE CASCADE).
    await session.delete(row)
    deleted = await session.get(DeletedAccount, email, with_for_update=True)
    if deleted is None:
        session.add(DeletedAccount(email=email))
    else:
        deleted.deleted_at = naive_utcnow()
    await session.flush()
