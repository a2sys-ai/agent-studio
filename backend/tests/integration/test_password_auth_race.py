"""Replicas that start together create one first admin. sqlite serializes writers, so only Postgres
shows the race."""

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select, text

from studio.core.errors import AppError, Unauthorized
from studio.database.base import Base, build_session_factory
from studio.database.tables import User
from studio.password_auth import service
from studio.password_auth.bootstrap import apply_initial_admin
from studio.password_auth.hashing import hash_password
from studio.password_auth.service import sign_in
from studio.password_auth.settings import PasswordAuthSettings
from studio.password_auth.tables import PasswordCredential, PasswordLoginAttempt

pytestmark = pytest.mark.integration

EMAIL = "race@example.com"
PW = "burst test password"


@pytest.fixture
async def factory(postgres_engine):
    try:
        async with postgres_engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        yield build_session_factory(postgres_engine)
    finally:
        async with postgres_engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)


async def test_replicas_starting_together_create_one_first_admin(factory, monkeypatch):
    monkeypatch.setitem(PasswordAuthSettings.model_config, "env_file", None)
    monkeypatch.setenv("INITIAL_ADMIN_EMAIL", EMAIL)
    monkeypatch.setenv("INITIAL_ADMIN_PASSWORD", "race condition password")
    app = SimpleNamespace(state=SimpleNamespace(session_factory=factory))

    await asyncio.gather(*(apply_initial_admin(app) for _ in range(6)))

    async with factory() as session:
        users = await session.scalar(
            select(func.count()).select_from(User).where(User.email == EMAIL)
        )
        credentials = await session.scalar(select(func.count()).select_from(PasswordCredential))
    assert (users, credentials) == (1, 1)


async def test_concurrent_wrong_passwords_for_an_unknown_email_are_all_counted(factory):
    async def fail():
        async with factory() as session:
            with pytest.raises(AppError):
                await sign_in(session, "nobody@example.com", "wrong password!")

    await asyncio.gather(*(fail() for _ in range(5)))

    async with factory() as session:
        attempts = (await session.scalars(select(PasswordLoginAttempt))).all()
    assert [(a.email, a.failed_count) for a in attempts] == [("nobody@example.com", 5)]
    assert attempts[0].locked_until is not None


async def test_failures_on_two_expired_rows_do_not_deadlock(factory):
    old = datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=30)
    async with factory() as session:
        for name in ("a@example.com", "b@example.com"):
            session.add(PasswordLoginAttempt(email=name, failed_count=1, window_start=old))
        await session.commit()

    async def fail(email):
        async with factory() as session:
            with pytest.raises(Unauthorized):
                await sign_in(session, email, "wrong password!")

    await asyncio.gather(fail("a@example.com"), fail("b@example.com"))


async def test_a_burst_of_wrong_passwords_checks_the_password_only_five_times(factory, monkeypatch):
    email = "burst@example.com"
    async with factory() as session:
        user = User(email=email, name="B", sign_in_method="password", account_id="b")
        session.add(user)
        await session.flush()
        session.add(PasswordCredential(user_id=user.id, password_hash=await hash_password(PW)))
        await session.commit()

    checks = 0
    real = service.verify_password

    async def counted(*args):
        nonlocal checks
        checks += 1
        return await real(*args)

    monkeypatch.setattr(service, "verify_password", counted)

    async def attempt():
        async with factory() as session:
            try:
                await sign_in(session, email, "wrong password!")
            except AppError as exc:
                return exc.status_code

    codes = await asyncio.gather(*(attempt() for _ in range(20)))

    assert checks == service.MAX_FAILURES
    assert sorted(codes) == [401] * 4 + [429] * 16


async def _sign_in_while_the_credential_is_locked(factory):
    email = "locked-credential@example.com"
    async with factory() as session:
        user = User(email=email, name="L", sign_in_method="password", account_id="l")
        session.add(user)
        await session.flush()
        session.add(PasswordCredential(user_id=user.id, password_hash=await hash_password(PW)))
        await session.commit()
        user_id = user.id

    async with factory() as holder:
        await holder.execute(
            select(PasswordCredential)
            .where(PasswordCredential.user_id == user_id)
            .with_for_update()
        )

        async def sign_in_once():
            async with factory() as session:
                return await sign_in(session, email, PW)

        task = asyncio.create_task(sign_in_once())
        waited = False
        for _ in range(50):
            if task.done():
                break
            # A fresh session: activity is read once per transaction, so the holder would not see
            # the sign-in start waiting.
            async with factory() as probe:
                blocked = await probe.scalar(
                    text("select count(*) from pg_stat_activity where wait_event_type = 'Lock'")
                )
            if blocked:
                waited = True
                break
            await asyncio.sleep(0.1)
        released = datetime.now(UTC).replace(tzinfo=None)
        await holder.commit()
    return waited, released, await task


async def test_a_sign_in_waits_for_the_credential_lock_of_a_reapply(factory):
    waited, _, _ = await _sign_in_while_the_credential_is_locked(factory)

    assert waited


async def test_the_sign_in_time_is_taken_after_the_credential_lock_is_won(factory):
    _, released, user = await _sign_in_while_the_credential_is_locked(factory)

    assert user.last_login_at >= released


async def _reset_while_a_sign_in_holds_the_credential(factory, monkeypatch, reset):
    """A sign-in checks the password while it holds the attempt and credential locks, and `reset`
    starts in that window, so it has to wait for the sign-in to finish."""
    email = "mid-sign-in@example.com"
    async with factory() as session:
        user = User(email=email, name="M", sign_in_method="password", account_id="m")
        session.add(user)
        await session.flush()
        session.add(PasswordCredential(user_id=user.id, password_hash=await hash_password(PW)))
        await session.commit()
        user_id = user.id

    checking, finish_check = asyncio.Event(), asyncio.Event()
    real = service.verify_password

    async def held_once(*args):
        if not checking.is_set():
            checking.set()
            await finish_check.wait()
        return await real(*args)

    monkeypatch.setattr(service, "verify_password", held_once)

    async def sign_in_once():
        async with factory() as session:
            signed_in = await sign_in(session, email, PW)
            await session.commit()
            return signed_in.last_login_at

    async def reset_once():
        async with factory() as session:
            await reset(session, email)
            await session.commit()

    signing_in = asyncio.create_task(sign_in_once())
    await checking.wait()
    resetting = asyncio.create_task(reset_once())
    waited = False
    for _ in range(50):
        async with factory() as probe:
            waited = bool(
                await probe.scalar(
                    text("select count(*) from pg_stat_activity where wait_event_type = 'Lock'")
                )
            )
        if waited:
            break
        await asyncio.sleep(0.1)
    finish_check.set()
    last_login_at = await signing_in
    await resetting

    async with factory() as session:
        sessions_valid_after = await session.scalar(
            select(User.sessions_valid_after).where(User.id == user_id)
        )
    return waited, last_login_at, sessions_valid_after


async def test_a_reset_that_waits_for_a_sign_in_ends_that_sign_in(factory, monkeypatch):
    async def reset(session, email):
        await service.reset_password(session, "admin@example.com", email, "a brand new passphrase")

    waited, last_login_at, sessions_valid_after = await _reset_while_a_sign_in_holds_the_credential(
        factory, monkeypatch, reset
    )

    assert waited
    assert last_login_at < sessions_valid_after


async def test_a_change_that_waits_for_a_sign_in_ends_that_sign_in(factory, monkeypatch):
    async def change(session, email):
        await service.change_password(session, email, PW, "a brand new passphrase")

    waited, last_login_at, sessions_valid_after = await _reset_while_a_sign_in_holds_the_credential(
        factory, monkeypatch, change
    )

    assert waited
    assert last_login_at < sessions_valid_after
