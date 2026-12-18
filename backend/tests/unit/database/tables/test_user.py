import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from studio.database.base import build_session_factory
from studio.database.tables import Role, User


async def _create_schema(engine):
    from studio.database.base import Base

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


async def test_new_user_defaults_to_member(sqlite_engine):
    await _create_schema(sqlite_engine)

    async with build_session_factory(sqlite_engine)() as session:
        session.add(User(email="a@example.com", name="A"))
        await session.commit()
        role = await session.scalar(text("select role from users"))

    assert role == Role.MEMBER.value


async def test_email_is_unique(sqlite_engine):
    await _create_schema(sqlite_engine)

    async with build_session_factory(sqlite_engine)() as session:
        session.add(User(email="dup@example.com", name="One"))
        session.add(User(email="dup@example.com", name="Two"))

        with pytest.raises(IntegrityError):
            await session.commit()


async def test_role_column_survives_the_sqlite_dialect(sqlite_engine):
    """On sqlite an Enum renders as VARCHAR + CHECK; check the dialect convention holds."""
    await _create_schema(sqlite_engine)

    async with sqlite_engine.connect() as conn:
        columns = await conn.run_sync(lambda c: inspect(c).get_columns("users"))

    names = {c["name"] for c in columns}
    assert {"id", "email", "name", "picture_url", "role", "created_at", "last_login_at"} <= names


async def test_role_rejects_an_unknown_value(sqlite_engine):
    """Fill created_at so NOT NULL cannot fail and only the value check remains."""
    await _create_schema(sqlite_engine)

    async with build_session_factory(sqlite_engine)() as session:
        with pytest.raises(IntegrityError):
            await session.execute(
                text(
                    "insert into users (email, name, role, created_at)"
                    " values ('x@example.com', 'X', 'wizard', '2026-01-01 00:00:00')"
                )
            )
            await session.commit()


async def test_role_rejects_the_enum_member_name(sqlite_engine):
    """Promotion is done in SQL. Inserting 'OWNER' makes later reads raise LookupError."""
    await _create_schema(sqlite_engine)

    async with build_session_factory(sqlite_engine)() as session:
        with pytest.raises(IntegrityError):
            await session.execute(
                text(
                    "insert into users (email, name, role, created_at)"
                    " values ('y@example.com', 'Y', 'OWNER', '2026-01-01 00:00:00')"
                )
            )
            await session.commit()


@pytest.mark.parametrize(
    ("role", "expected"),
    [(Role.OWNER, True), (Role.ADMIN, True), (Role.MEMBER, False), (Role.VIEWER, False)],
)
def test_owner_and_admin_are_both_admin(role, expected):
    assert role.is_admin is expected


async def test_admin_role_is_stored(sqlite_engine):
    await _create_schema(sqlite_engine)

    async with build_session_factory(sqlite_engine)() as session:
        session.add(User(email="a@example.com", name="A", role=Role.ADMIN))
        await session.commit()
        role = await session.scalar(text("select role from users"))

    assert role == "admin"
