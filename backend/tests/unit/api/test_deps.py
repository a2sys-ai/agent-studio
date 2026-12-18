from types import SimpleNamespace

import pytest
from sqlalchemy import text

from studio.api.deps import SignedInUser, get_session, require_dataset_admin, require_member
from studio.core.errors import Forbidden
from studio.database.base import build_session_factory
from studio.database.tables import Role


async def _probe_request(engine):
    """A DB with one probe table, and a request stub holding it."""
    async with engine.begin() as conn:
        await conn.execute(text("create table probe (id integer primary key)"))

    session_factory = build_session_factory(engine)
    state = SimpleNamespace(session_factory=session_factory)
    return session_factory, SimpleNamespace(app=SimpleNamespace(state=state))


async def _count(session_factory):
    async with session_factory() as session:
        return await session.scalar(text("select count(*) from probe"))


async def test_session_commits_when_the_request_succeeds(sqlite_engine):
    session_factory, request = await _probe_request(sqlite_engine)

    sessions = get_session(request)
    session = await anext(sessions)
    await session.execute(text("insert into probe values (1)"))

    with pytest.raises(StopAsyncIteration):
        await anext(sessions)

    assert await _count(session_factory) == 1


async def test_session_rolls_back_when_the_request_raises(sqlite_engine):
    session_factory, request = await _probe_request(sqlite_engine)

    sessions = get_session(request)
    session = await anext(sessions)
    await session.execute(text("insert into probe values (1)"))

    with pytest.raises(RuntimeError):
        await sessions.athrow(RuntimeError("boom"))

    assert await _count(session_factory) == 0


def _user(role: Role) -> SignedInUser:
    return SignedInUser(email="user@example.com", name="User", role=role)


def test_a_viewer_cannot_write():
    with pytest.raises(Forbidden):
        require_member(_user(Role.VIEWER))


@pytest.mark.parametrize("role", [Role.MEMBER, Role.OWNER])
def test_members_and_owners_pass_through(role):
    assert require_member(_user(role)).role is role


@pytest.mark.parametrize("role", [Role.MEMBER, Role.VIEWER])
def test_only_an_admin_manages_datasets(role):
    with pytest.raises(Forbidden):
        require_dataset_admin(_user(role))
    assert require_dataset_admin(_user(Role.ADMIN)).role is Role.ADMIN
    assert require_dataset_admin(_user(Role.OWNER)).role is Role.OWNER
