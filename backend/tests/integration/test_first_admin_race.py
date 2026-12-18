"""Users who sign in together on a new installation get one admin. sqlite serializes writers, so
only Postgres shows the race."""

import asyncio
from dataclasses import replace

import pytest
from sqlalchemy import func, select

from studio.database.base import Base, build_session_factory
from studio.database.tables import Experiment, User
from studio.providers.google import GoogleProfile
from studio.services import auth

pytestmark = pytest.mark.integration

USERS = 6
PROFILE = GoogleProfile(
    email="user0@example.com",
    subject="100",
    email_verified=True,
    name="User",
    picture_url=None,
    hosted_domain=None,
)


@pytest.fixture
async def factory(postgres_engine):
    try:
        async with postgres_engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        yield build_session_factory(postgres_engine)
    finally:
        async with postgres_engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)


async def test_users_signing_in_together_get_one_admin(factory, monkeypatch):
    # Every sign-in finds no admin before any of them claims the mark, so all of them race for it.
    barrier = asyncio.Barrier(USERS)
    an_admin_exists = auth._an_admin_exists

    async def check_together(session):
        found = await an_admin_exists(session)
        await asyncio.wait_for(barrier.wait(), timeout=10)
        return found

    monkeypatch.setattr(auth, "_an_admin_exists", check_together)

    async def sign_in(number: int) -> None:
        profile = replace(PROFILE, email=f"user{number}@example.com", subject=str(100 + number))
        async with factory() as session:
            await auth.sign_in(session, profile, allowed_domain="")
            await session.commit()

    async with asyncio.TaskGroup() as group:
        for number in range(USERS):
            group.create_task(sign_in(number))

    async with factory() as session:
        roles = (await session.scalars(select(User.role))).all()
        samples = await session.scalar(select(func.count()).select_from(Experiment))
    assert sorted(role.value for role in roles) == ["admin"] + ["member"] * (USERS - 1)
    assert samples == 1
