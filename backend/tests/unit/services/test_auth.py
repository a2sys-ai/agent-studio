from dataclasses import replace

import pytest
from sqlalchemy import func, select, text

from studio.core.errors import Unauthorized
from studio.database.base import Base, build_session_factory
from studio.database.tables import Agent, Experiment, Role, TaskSet, User
from studio.providers.github import GitHubUser
from studio.providers.google import GoogleProfile
from studio.services.auth import GITHUB_EMAIL_DOMAIN, sign_in, sign_in_github

DOMAIN = "example.com"
VERIFIED = GoogleProfile(
    email="user@example.com",
    subject="108",
    email_verified=True,
    name="User",
    picture_url="https://p/1",
    hosted_domain="example.com",
)


async def _factory(engine):
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    return build_session_factory(engine)


async def test_first_login_creates_the_user(sqlite_engine):
    factory = await _factory(sqlite_engine)

    async with factory() as session:
        user = await sign_in(session, VERIFIED, allowed_domain=DOMAIN)
        await session.commit()

    assert user.email == "user@example.com"
    assert user.role is Role.ADMIN
    assert user.last_login_at is not None


async def test_second_login_reuses_the_row_and_keeps_the_role(sqlite_engine):
    factory = await _factory(sqlite_engine)

    async with factory() as session:
        first = await sign_in(session, VERIFIED, allowed_domain=DOMAIN)
        first.role = Role.OWNER
        await session.commit()
        first_login_at = first.last_login_at

    async with factory() as session:
        again = await sign_in(
            session, replace(VERIFIED, name="Renamed User"), allowed_domain=DOMAIN
        )
        await session.commit()
        rows = (await session.execute(select(User))).scalars().all()

    assert len(rows) == 1
    # If re-login overwrote a role promoted in SQL, manual promotion would be pointless.
    assert again.role is Role.OWNER
    assert again.name == "Renamed User"
    assert again.last_login_at >= first_login_at


async def test_outside_domain_is_rejected(sqlite_engine):
    factory = await _factory(sqlite_engine)
    outsider = replace(VERIFIED, email="someone@gmail.com")

    async with factory() as session:
        with pytest.raises(Unauthorized):
            await sign_in(session, outsider, allowed_domain=DOMAIN)

        assert await session.scalar(text("select count(*) from users")) == 0


async def test_unverified_email_is_rejected(sqlite_engine):
    factory = await _factory(sqlite_engine)

    async with factory() as session:
        with pytest.raises(Unauthorized):
            await sign_in(session, replace(VERIFIED, email_verified=False), allowed_domain=DOMAIN)


async def test_domain_check_is_case_insensitive(sqlite_engine):
    factory = await _factory(sqlite_engine)

    async with factory() as session:
        user = await sign_in(
            session, replace(VERIFIED, email="User@EXAMPLE.com"), allowed_domain=DOMAIN
        )
        await session.commit()

    # Without lowercasing email, the same person would become two rows.
    assert user.email == "user@example.com"


async def test_consumer_account_on_a_group_address_is_rejected(sqlite_engine):
    """email_verified only means "this address can receive mail".

    A personal Google account registered with a group or alias address passes the suffix check;
    hd tells whether it is a Workspace account.
    """
    factory = await _factory(sqlite_engine)
    outsider = replace(VERIFIED, email="dev-team@example.com", hosted_domain=None)

    async with factory() as session:
        with pytest.raises(Unauthorized):
            await sign_in(session, outsider, allowed_domain=DOMAIN)


async def test_workspace_account_of_another_domain_is_rejected(sqlite_engine):
    factory = await _factory(sqlite_engine)
    other = replace(VERIFIED, hosted_domain="evil.com")

    async with factory() as session:
        with pytest.raises(Unauthorized):
            await sign_in(session, other, allowed_domain=DOMAIN)


async def test_first_login_records_the_google_account(sqlite_engine):
    factory = await _factory(sqlite_engine)

    async with factory() as session:
        user = await sign_in(session, VERIFIED, allowed_domain=DOMAIN)
        await session.commit()

    assert (user.sign_in_method, user.account_id, user.account_name) == ("google", "108", None)


async def _insert_like_an_old_pod(factory, email: str) -> None:
    """During a deploy, old pods insert rows without knowing sign_in_method."""
    async with factory() as session:
        await session.execute(
            text(
                "insert into users (email, name, role, dataset_admin, created_at)"
                " values (:email, 'User', 'member', false, '2026-12-07')"
            ),
            {"email": email},
        )
        await session.commit()


async def test_a_row_an_old_pod_inserts_is_recorded_as_google(sqlite_engine):
    factory = await _factory(sqlite_engine)
    await _insert_like_an_old_pod(factory, "user@example.com")

    async with factory() as session:
        method = await session.scalar(select(User.sign_in_method))

    assert method == "google"


async def test_a_github_user_an_old_pod_recorded_as_google_signs_in_as_github(sqlite_engine):
    factory = await _factory(sqlite_engine)
    await _insert_like_an_old_pod(factory, f"41000001@{GITHUB_EMAIL_DOMAIN}")

    async with factory() as session:
        user = await sign_in_github(session, GitHubUser(id=41000001, login="github-user"))
        await session.commit()

    assert (user.sign_in_method, user.account_id) == ("github", "41000001")


async def test_a_google_user_without_an_account_id_gets_the_sub_on_sign_in(sqlite_engine):
    """The migration leaves account_id empty for Google users; the next login fills it."""
    factory = await _factory(sqlite_engine)
    async with factory() as session:
        session.add(User(email="user@example.com", name="User", sign_in_method="google"))
        await session.commit()

    async with factory() as session:
        await sign_in(session, VERIFIED, allowed_domain=DOMAIN)
        await session.commit()
        rows = (await session.execute(select(User))).scalars().all()

    assert [(row.email, row.account_id) for row in rows] == [("user@example.com", "108")]


async def test_a_changed_google_email_signs_in_to_the_same_user(sqlite_engine):
    """Fields like owner point at email, so users.email stays as is."""
    factory = await _factory(sqlite_engine)
    async with factory() as session:
        await sign_in(session, VERIFIED, allowed_domain=DOMAIN)
        await session.commit()

    async with factory() as session:
        renamed = replace(VERIFIED, email="renamed@example.com")
        user = await sign_in(session, renamed, allowed_domain=DOMAIN)
        await session.commit()
        count = await session.scalar(text("select count(*) from users"))

    assert (count, user.email) == (1, "user@example.com")


async def test_an_email_given_to_another_google_account_is_refused(sqlite_engine, caplog):
    """If Workspace reassigns an email to someone else, that person must not get the previous
    owner's resources."""
    factory = await _factory(sqlite_engine)
    async with factory() as session:
        await sign_in(session, VERIFIED, allowed_domain=DOMAIN)
        await session.commit()

    async with factory() as session:
        with pytest.raises(Unauthorized):
            await sign_in(session, replace(VERIFIED, subject="207"), allowed_domain=DOMAIN)

    assert "account_id" in caplog.text


async def test_an_empty_allowed_domain_lets_a_personal_account_in(sqlite_engine):
    factory = await _factory(sqlite_engine)
    personal = replace(VERIFIED, email="someone@gmail.com", hosted_domain=None)

    async with factory() as session:
        user = await sign_in(session, personal, allowed_domain="")
        await session.commit()

    assert user.email == "someone@gmail.com"


async def test_an_empty_allowed_domain_still_needs_a_verified_email(sqlite_engine):
    factory = await _factory(sqlite_engine)
    unverified = replace(VERIFIED, email="someone@gmail.com", email_verified=False)

    async with factory() as session:
        with pytest.raises(Unauthorized):
            await sign_in(session, unverified, allowed_domain="")


SECOND = replace(VERIFIED, email="second@example.com", subject="209", name="Second")


async def _roles(factory) -> dict[str, Role]:
    async with factory() as session:
        rows = (await session.execute(select(User.email, User.role))).all()
    return dict(rows)


async def _sample_counts(factory) -> tuple[int, int, int]:
    async with factory() as session:
        return tuple(
            [
                await session.scalar(select(func.count()).select_from(table))
                for table in (Experiment, Agent, TaskSet)
            ]
        )


async def test_the_first_user_to_sign_in_becomes_admin_and_the_next_a_member(sqlite_engine):
    factory = await _factory(sqlite_engine)

    for profile in (VERIFIED, SECOND):
        async with factory() as session:
            await sign_in(session, profile, allowed_domain=DOMAIN)
            await session.commit()

    assert await _roles(factory) == {
        "user@example.com": Role.ADMIN,
        "second@example.com": Role.MEMBER,
    }


async def test_the_first_github_user_becomes_admin(sqlite_engine):
    factory = await _factory(sqlite_engine)

    async with factory() as session:
        user = await sign_in_github(session, GitHubUser(id=41000001, login="github-user"))
        await session.commit()

    assert user.role is Role.ADMIN


async def test_no_user_is_promoted_when_an_admin_already_exists(sqlite_engine):
    """An installation whose admin came from INITIAL_ADMIN_EMAIL keeps new users as members."""
    factory = await _factory(sqlite_engine)
    async with factory() as session:
        session.add(
            User(email="admin@example.com", name="Admin", role=Role.ADMIN, sign_in_method="test")
        )
        await session.commit()

    async with factory() as session:
        user = await sign_in(session, VERIFIED, allowed_domain=DOMAIN)
        await session.commit()

    assert user.role is Role.MEMBER
    assert await _sample_counts(factory) == (0, 0, 0)


async def test_the_first_admin_is_promoted_only_once(sqlite_engine):
    """Once the first admin is chosen, a later user stays a member even if no admin is left."""
    factory = await _factory(sqlite_engine)
    async with factory() as session:
        first = await sign_in(session, VERIFIED, allowed_domain=DOMAIN)
        first.role = Role.MEMBER
        await session.commit()

    async with factory() as session:
        second = await sign_in(session, SECOND, allowed_domain=DOMAIN)
        await session.commit()

    assert second.role is Role.MEMBER


async def test_the_first_admin_gets_the_install_sample_once(sqlite_engine):
    factory = await _factory(sqlite_engine)

    async with factory() as session:
        await sign_in(session, VERIFIED, allowed_domain=DOMAIN)
        await session.commit()
    async with factory() as session:
        owner = await session.scalar(select(Experiment.owner))
    for profile in (VERIFIED, SECOND):
        async with factory() as session:
            await sign_in(session, profile, allowed_domain=DOMAIN)
            await session.commit()

    assert owner == "user@example.com"
    assert await _sample_counts(factory) == (1, 1, 1)


async def test_an_existing_user_is_not_promoted_when_no_admin_exists(sqlite_engine):
    """Only a sign-in that creates the user row can make the first admin."""
    factory = await _factory(sqlite_engine)
    async with factory() as session:
        session.add(User(email="user@example.com", name="User", sign_in_method="google"))
        await session.commit()

    async with factory() as session:
        user = await sign_in(session, VERIFIED, allowed_domain=DOMAIN)
        await session.commit()

    assert user.role is Role.MEMBER
    assert await _sample_counts(factory) == (0, 0, 0)
