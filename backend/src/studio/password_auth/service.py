import logging
import math
from datetime import UTC, datetime, timedelta

from fastapi import Request
from fastapi.responses import Response
from sqlalchemy import delete, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from studio.core.errors import (
    AppError,
    Conflict,
    Forbidden,
    NotFound,
    Unauthorized,
    ValidationFailed,
)
from studio.database.tables import Role, User
from studio.models.user import UserRead
from studio.password_auth.hashing import (
    PASSWORD_RULE_CODES,
    check_password_rules,
    hash_password,
    verify_against_decoy,
    verify_password,
)
from studio.password_auth.tables import PasswordCredential, PasswordLoginAttempt
from studio.services.auth import GITHUB_EMAIL_DOMAIN

logger = logging.getLogger(__name__)

MAX_FAILURES = 5
FAILURE_WINDOW = timedelta(minutes=15)
LOCK_DURATION = timedelta(minutes=15)
MAX_EMAIL_LENGTH = 320

SIGN_IN_REFUSED = "The email or password is incorrect. Check them and try again."
LOCKED = (
    "Too many failed sign-in attempts. Try again in 15 minutes, or ask an Admin to reset the "
    "password."
)
WRONG_CURRENT_PASSWORD = "The current password is incorrect. Check it and try again."
NOT_A_PASSWORD_ACCOUNT = (
    "This account does not sign in with a password. Manage sign-in with the Google or "
    "GitHub account used to sign in."
)
USE_CHANGE_PASSWORD = "Use Change password in User Settings to change the password of this account."
NOT_A_PASSWORD_TARGET = (
    "This user signs in with another method, so there is no password to reset. Ask the "
    "user to manage sign-in with that method."
)
USER_NOT_FOUND = "No user has this email. Check the email in the Users list."
EMAIL_TAKEN = "A user with this email already exists. Use a different email."
EMAIL_INVALID = (
    f"Use an email address of up to {MAX_EMAIL_LENGTH} characters in the format name@example.com"
)
NAME_INVALID = "Enter a name of 1 to 200 characters."
# The same words whichever sign-in method holds the email, so sign-up does not tell which emails
# have accounts.
SIGN_UP_REFUSED = (
    "Could not create an account with these details. Sign in, or use a different email."
)
MAX_NAME_LENGTH = 200


class TooManyAttempts(AppError):
    status_code = 429
    code = "too_many_attempts"

    def __init__(self, message: str, retry_after: int) -> None:
        super().__init__(message)
        self.retry_after = retry_after


async def too_many_attempts(request: Request, exc: TooManyAttempts) -> Response:
    response = await request.app.exception_handlers[AppError](request, exc)
    response.headers["Retry-After"] = str(exc.retry_after)
    return response


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _retry_after(locked_until: datetime, now: datetime) -> int:
    return max(1, math.ceil((locked_until - now).total_seconds()))


def _raise_if_locked(attempt: PasswordLoginAttempt | None, now: datetime) -> None:
    if attempt is not None and attempt.locked_until is not None and attempt.locked_until > now:
        raise TooManyAttempts(LOCKED, _retry_after(attempt.locked_until, now))


async def _lock_attempt(session: AsyncSession, email: str) -> PasswordLoginAttempt | None:
    return (
        await session.execute(
            select(PasswordLoginAttempt)
            .where(PasswordLoginAttempt.email == email)
            .with_for_update()
        )
    ).scalar_one_or_none()


async def _attempt_row(session: AsyncSession, email: str, now: datetime) -> PasswordLoginAttempt:
    """The locked row for this email, created when absent, so concurrent requests for the same
    email, with or without an account, are counted one at a time."""
    attempt = await _lock_attempt(session, email)
    if attempt is not None:
        return attempt
    try:
        async with session.begin_nested():
            session.add(PasswordLoginAttempt(email=email, failed_count=0, window_start=now))
    except IntegrityError:
        pass
    attempt = await _lock_attempt(session, email)
    if attempt is None:
        raise RuntimeError(f"no sign-in attempt row for {email!r} after insert")
    return attempt


async def _record_failure(
    session: AsyncSession, email: str, attempt: PasswordLoginAttempt, now: datetime
) -> None:
    # Rows whose window and lock are both over carry nothing, and dropping them keeps arbitrary
    # emails from growing the table. Rows other requests hold are skipped so two failures cannot
    # wait on each other's rows.
    expired = (
        select(PasswordLoginAttempt.email)
        .where(
            PasswordLoginAttempt.email != email,
            PasswordLoginAttempt.window_start < now - FAILURE_WINDOW,
            or_(
                PasswordLoginAttempt.locked_until.is_(None),
                PasswordLoginAttempt.locked_until <= now,
            ),
        )
        .with_for_update(skip_locked=True)
    )
    await session.execute(
        delete(PasswordLoginAttempt).where(PasswordLoginAttempt.email.in_(expired)),
        execution_options={"synchronize_session": False},
    )
    if now - attempt.window_start > FAILURE_WINDOW:
        attempt.window_start = now
        attempt.failed_count = 0
    attempt.failed_count += 1
    if attempt.failed_count >= MAX_FAILURES:
        attempt.locked_until = now + LOCK_DURATION


async def sign_in(session: AsyncSession, email: str, password: str) -> User:
    """Refuses without saying whether the email or the password was wrong, and counts failures per
    normalized email whether or not an account exists, so the lock cannot be used to find accounts.
    A failed attempt is committed before raising, because the request session rolls back on an
    exception and would erase the count."""
    email = email.strip().lower()
    if len(email) > MAX_EMAIL_LENGTH:
        # No account can have this email, and a row for it would not fit the table.
        await verify_against_decoy(password)
        raise Unauthorized(SIGN_IN_REFUSED, code="sign_in_refused")
    now = _now()
    attempt = await _attempt_row(session, email, now)
    _raise_if_locked(attempt, now)

    row = (
        await session.execute(
            select(User, PasswordCredential)
            .join(PasswordCredential, PasswordCredential.user_id == User.id)
            .where(User.email == email, User.sign_in_method == "password")
            .with_for_update(of=PasswordCredential)
        )
    ).first()
    if row is None:
        await verify_against_decoy(password)
        accepted = False
    else:
        user, credential = row
        accepted = await verify_password(credential.password_hash, password)

    if not accepted:
        await _record_failure(session, email, attempt, now)
        await session.commit()
        logger.warning("password sign-in refused for %r", email)
        _raise_if_locked(attempt, now)
        raise Unauthorized(SIGN_IN_REFUSED, code="sign_in_refused")

    await session.delete(attempt)
    user.last_login_at = _now()
    await session.flush()
    return user


def is_email_address(email: str) -> bool:
    local, at, domain = email.partition("@")
    return not (
        not (local and domain and at)
        or "@" in domain
        or len(email) > MAX_EMAIL_LENGTH
        or any(c.isspace() or not c.isprintable() for c in email)
    )


def _field_error(field: str, message: str, code: str) -> ValidationFailed:
    """A 422 whose `detail` has the shape of a request validation error, so the screen puts the
    message under the named field. The item's `type` is the error code, as the screen picks the
    field's text by it."""
    return ValidationFailed(
        message,
        detail=[{"loc": ["body", field], "msg": message, "type": code}],
        code=code,
    )


def _require_valid_password(field: str, password: str, email: str) -> None:
    reason = check_password_rules(password, email)
    if reason is not None:
        raise _field_error(field, reason, PASSWORD_RULE_CODES[reason])


async def password_changed_at(session: AsyncSession, email: str) -> datetime:
    changed_at = await session.scalar(
        select(PasswordCredential.changed_at)
        .join(User, User.id == PasswordCredential.user_id)
        .where(User.email == email, User.sign_in_method == "password")
    )
    if changed_at is None:
        raise Forbidden(NOT_A_PASSWORD_ACCOUNT, code="not_a_password_account")
    return changed_at


async def change_password(session: AsyncSession, email: str, current: str, new: str) -> datetime:
    """Counts a wrong current password like a wrong sign-in, so a stolen session cannot be used to
    guess the password without limit. Returns the time every other session becomes invalid."""
    _require_valid_password("new_password", new, email)
    new_hash = await hash_password(new)
    now = _now()
    attempt = await _attempt_row(session, email, now)
    _raise_if_locked(attempt, now)
    row = (
        await session.execute(
            select(User, PasswordCredential)
            .join(PasswordCredential, PasswordCredential.user_id == User.id)
            .where(User.email == email, User.sign_in_method == "password")
            .with_for_update(of=PasswordCredential)
        )
    ).first()
    if row is None:
        raise Forbidden(NOT_A_PASSWORD_ACCOUNT, code="not_a_password_account")
    user, credential = row
    if not await verify_password(credential.password_hash, current):
        await _record_failure(session, email, attempt, now)
        await session.commit()
        logger.warning("password change refused for %r", email)
        _raise_if_locked(attempt, now)
        raise _field_error("current_password", WRONG_CURRENT_PASSWORD, "wrong_current_password")
    # Not the `now` taken before the locks: a sign-in that held them wrote its time after that,
    # and its session has to end here too.
    changed_at = _now()
    credential.password_hash = new_hash
    credential.changed_at = changed_at
    user.sessions_valid_after = changed_at
    await session.delete(attempt)
    await session.flush()
    return changed_at


async def create_user(
    session: AsyncSession, email: str, name: str, role: Role, password: str
) -> UserRead:
    email = email.strip().lower()
    name = name.strip()
    if not is_email_address(email):
        raise _field_error("email", EMAIL_INVALID, "email_invalid")
    if not name or len(name) > MAX_NAME_LENGTH:
        raise _field_error("name", NAME_INVALID, "name_invalid")
    _require_valid_password("password", password, email)
    password_hash = await hash_password(password)
    user = User(
        email=email,
        name=name,
        role=role,
        sign_in_method="password",
        sessions_valid_after=_now(),
    )
    try:
        async with session.begin_nested():
            session.add(user)
            await session.flush()
            # The row id is the account id, so a Google or GitHub sign-in with this email is
            # refused instead of taking the row over.
            user.account_id = str(user.id)
            session.add(PasswordCredential(user_id=user.id, password_hash=password_hash))
    except IntegrityError:
        raise Conflict(EMAIL_TAKEN, code="email_taken") from None
    await session.execute(delete(PasswordLoginAttempt).where(PasswordLoginAttempt.email == email))
    await session.flush()
    return UserRead.model_validate(user, from_attributes=True)


def _email_domain_error(domain: str) -> ValidationFailed:
    """A 422 on the email field that names the allowed domain, so the screen can say it."""
    message = f"Sign up with an email address at {domain}. Other domains cannot sign up here."
    return ValidationFailed(
        message,
        detail=[
            {
                "loc": ["body", "email"],
                "msg": message,
                "type": "email_domain",
                "ctx": {"domain": domain},
            }
        ],
        code="email_domain",
        params={"domain": domain},
    )


async def sign_up(
    session: AsyncSession, email: str, name: str, password: str, *, allowed_domain: str = ""
) -> User:
    """A member account made by the rules of `create_user`, marked as signed in now.

    `ALLOWED_EMAIL_DOMAIN` limits sign-up as it limits Google sign-in, so an install that keeps
    outsiders out with it is not opened by sign-up."""
    domain = allowed_domain.strip().lower()
    normalized = email.strip().lower()
    if domain and is_email_address(normalized) and not normalized.endswith(f"@{domain}"):
        raise _email_domain_error(domain)
    # GitHub accounts are stored under `<id>@users.noreply.github.com`, and GitHub ids are public,
    # so taking one of these addresses would lock that GitHub user out.
    if email.strip().lower().endswith("@" + GITHUB_EMAIL_DOMAIN):
        raise Conflict(SIGN_UP_REFUSED, code="sign_up_refused")
    try:
        created = await create_user(session, email, name, Role.MEMBER, password)
    except Conflict:
        raise Conflict(SIGN_UP_REFUSED, code="sign_up_refused") from None
    user = await session.scalar(select(User).where(User.email == created.email))
    user.last_login_at = _now()
    await session.flush()
    logger.info("created the self sign-up account %s", user.email)
    return user


async def reset_password(
    session: AsyncSession, admin_email: str, email: str, password: str
) -> None:
    """The user's API tokens stay."""
    email = email.strip().lower()
    if email == admin_email:
        raise Conflict(USE_CHANGE_PASSWORD, code="use_change_password")
    user = await session.scalar(select(User).where(User.email == email))
    if user is None:
        raise NotFound(USER_NOT_FOUND, code="user_not_found")
    if user.sign_in_method != "password":
        raise Conflict(NOT_A_PASSWORD_TARGET, code="not_a_password_target")
    _require_valid_password("password", password, email)
    password_hash = await hash_password(password)
    # Same order as sign_in: attempt row, then credential.
    attempt = await _lock_attempt(session, email)
    credential = await session.get(PasswordCredential, user.id, with_for_update=True)
    # Taken once the locks are won: a sign-in that held them wrote its time first, and its
    # session has to end here too.
    now = _now()
    if credential is None:
        session.add(PasswordCredential(user_id=user.id, password_hash=password_hash))
    else:
        credential.password_hash = password_hash
        credential.changed_at = now
    user.sessions_valid_after = now
    if attempt is not None:
        await session.delete(attempt)
    await session.flush()
