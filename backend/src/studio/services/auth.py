import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import get_args

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from studio.core.errors import Unauthorized
from studio.database.tables import DeletedAccount, InstallMark, Role, User
from studio.models.auth import SignInMethod
from studio.providers.github import GitHubUser
from studio.providers.google import GoogleProfile
from studio.services.install_sample import create_install_sample

logger = logging.getLogger(__name__)

SIGN_IN_REFUSED = "This account cannot sign in."
# Identity of GitHub sign-in users. The id survives a login rename, so ownership stays intact.
GITHUB_EMAIL_DOMAIN = "users.noreply.github.com"
FIRST_ADMIN_MARK = "first_admin"


def sign_in_method(user: User) -> SignInMethod:
    method = user.sign_in_method
    return method if method in get_args(SignInMethod) else "google"


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _refuse(check: str, email: str) -> Unauthorized:
    logger.warning("sign-in refused by %s check: %s", check, email)
    return Unauthorized(SIGN_IN_REFUSED)


async def sign_in(session: AsyncSession, profile: GoogleProfile, *, allowed_domain: str) -> User:
    """Sign in with a profile Google verified, creating or updating the user.

    The response does not say why sign-in was refused, so it does not reveal which accounts exist.
    The failed check (`email_verified`, `domain`, `hd`) and the email are logged as warnings by this
    module's logger.
    """
    domain = allowed_domain.strip().lower()
    email = profile.email.strip().lower()

    if not profile.email_verified:
        raise _refuse("email_verified", email)
    if domain and not email.endswith(f"@{domain}"):
        raise _refuse("domain", email)
    # hd says the account belongs to a Workspace. email_verified only means the address receives
    # mail, so a personal account registered with a group or alias address passes the suffix check.
    if domain and (profile.hosted_domain or "").strip().lower() != domain:
        raise _refuse("hd", email)

    account = _Account("google", profile.subject, email, profile.name, profile.picture_url, None)
    return await _sign_in_account(session, account)


async def sign_in_github(session: AsyncSession, account: GitHubUser) -> User:
    """Sign in a GitHub-verified account as a user separate from any Google user."""
    signed_in = _Account(
        "github",
        str(account.id),
        f"{account.id}@{GITHUB_EMAIL_DOMAIN}",
        account.name or account.login,
        account.avatar_url,
        account.login,
    )
    return await _sign_in_account(session, signed_in)


@dataclass(frozen=True, slots=True)
class _Account:
    method: SignInMethod
    account_id: str
    email: str
    name: str
    picture_url: str | None
    account_name: str | None


async def _sign_in_account(session: AsyncSession, account: _Account) -> User:
    user = await session.scalar(
        select(User).where(
            User.sign_in_method == account.method, User.account_id == account.account_id
        )
    )
    created = False
    if user is None:
        # Users whose account_id is still empty are found by email.
        user = await session.scalar(select(User).where(User.email == account.email))
        if user is None:
            # Member by the model default, unless _promote_first_admin makes this user the admin.
            user = User(email=account.email)
            # Cookies issued before an admin deleted this email's account stay refused.
            deleted = await session.get(DeletedAccount, account.email)
            if deleted is not None:
                user.sessions_valid_after = deleted.deleted_at
            session.add(user)
            created = True
        elif user.account_id is not None:
            # Another account uses the same email, as when Workspace reassigns an address.
            raise _refuse("account_id", account.email)
        user.sign_in_method = account.method
        user.account_id = account.account_id

    # The role is left alone so a role promoted by SQL is not overwritten on sign-in.
    user.name = account.name
    user.picture_url = account.picture_url
    user.account_name = account.account_name
    user.last_login_at = _now()
    await session.flush()
    if created:
        await _promote_first_admin(session, user)
    return user


async def _promote_first_admin(session: AsyncSession, user: User) -> None:
    """Make a new user the admin of an installation that has none, once per database.
    Concurrent first sign-ins all insert the same mark; its primary key lets only one through."""
    if await _an_admin_exists(session):
        return
    try:
        async with session.begin_nested():
            session.add(InstallMark(name=FIRST_ADMIN_MARK))
            await session.flush()
    except IntegrityError:
        return
    user.role = Role.ADMIN
    await session.flush()
    await create_install_sample(session, user.email)
    logger.info("made the first signed-in user %s the admin", user.email)


async def _an_admin_exists(session: AsyncSession) -> bool:
    admins = select(User.id).where(User.role.in_([role for role in Role if role.is_admin]))
    return await session.scalar(admins.limit(1)) is not None
