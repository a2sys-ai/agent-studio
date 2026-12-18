import logging
from datetime import UTC, datetime

from fastapi import FastAPI
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from studio.database.tables import ApiToken, Role, User
from studio.password_auth.hashing import check_password_rules, hash_password, verify_password
from studio.password_auth.service import MAX_EMAIL_LENGTH, is_email_address
from studio.password_auth.settings import PasswordAuthSettings
from studio.password_auth.tables import PasswordCredential, PasswordLoginAttempt
from studio.services.install_sample import create_install_sample

logger = logging.getLogger(__name__)


class InitialAdminError(RuntimeError):
    pass


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


async def apply_initial_admin(app: FastAPI) -> None:
    """Reapply the configured password only when it changed since last applied, or a restart would
    undo a password changed on screen."""
    settings = PasswordAuthSettings()
    email = (settings.initial_admin_email or "").strip().lower()
    password = settings.initial_admin_password or ""
    if not email and not password:
        return
    if not email or not password:
        raise InitialAdminError(
            "INITIAL_ADMIN_EMAIL and INITIAL_ADMIN_PASSWORD must be set together."
        )
    if not is_email_address(email):
        raise InitialAdminError(
            "INITIAL_ADMIN_EMAIL is not an email address. "
            f"Use the form name@example.com, at most {MAX_EMAIL_LENGTH} characters."
        )
    reason = check_password_rules(password, email)
    if reason is not None:
        raise InitialAdminError(f"INITIAL_ADMIN_PASSWORD is not accepted. {reason}")

    password_hash = await hash_password(password)
    for _ in range(2):
        async with app.state.session_factory() as session:
            try:
                await _apply(session, email, password, password_hash)
                await session.commit()
                return
            except IntegrityError:
                # Another replica created the account first. Look again and apply on top of it.
                await session.rollback()
    raise InitialAdminError(f"Could not create the initial admin account for {email}.")


async def _apply(session: AsyncSession, email: str, password: str, password_hash: str) -> None:
    user = await session.scalar(select(User).where(User.email == email))
    if user is None:
        user = User(
            email=email,
            name=email.split("@")[0][:200],
            role=Role.ADMIN,
            sign_in_method="password",
            sessions_valid_after=_now(),
        )
        session.add(user)
        await session.flush()
        # account_id is the row id, so a Google or GitHub sign-in with the same email is refused
        # instead of taking this row over.
        user.account_id = str(user.id)
        session.add(
            PasswordCredential(
                user_id=user.id, password_hash=password_hash, initial_hash=password_hash
            )
        )
        await session.execute(
            delete(PasswordLoginAttempt).where(PasswordLoginAttempt.email == email)
        )
        # In the same transaction, so a replica that loses the race to create the admin also
        # rolls back its sample.
        await create_install_sample(session, email)
        logger.info("created the initial admin account %s", email)
        return

    if user.sign_in_method != "password":
        raise InitialAdminError(
            f"INITIAL_ADMIN_EMAIL {email} already belongs to a {user.sign_in_method} account. "
            "Use a different email."
        )

    # Lock the attempt row before the credential, as sign_in does, so a sign-in racing this
    # reapply either finishes before it or sees the new password.
    await session.execute(
        select(PasswordLoginAttempt).where(PasswordLoginAttempt.email == email).with_for_update()
    )
    credential = await session.get(PasswordCredential, user.id, with_for_update=True)
    if credential is None:
        session.add(
            PasswordCredential(
                user_id=user.id, password_hash=password_hash, initial_hash=password_hash
            )
        )
    elif credential.initial_hash is not None and await verify_password(
        credential.initial_hash, password
    ):
        return
    else:
        credential.password_hash = password_hash
        credential.initial_hash = password_hash
        credential.changed_at = _now()

    await session.execute(delete(PasswordLoginAttempt).where(PasswordLoginAttempt.email == email))
    user.role = Role.ADMIN
    user.sessions_valid_after = _now()
    await session.execute(delete(ApiToken).where(ApiToken.user_email == email))
    logger.info("applied INITIAL_ADMIN_PASSWORD to %s", email)
