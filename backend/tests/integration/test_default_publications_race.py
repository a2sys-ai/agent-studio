"""Servers listing datasets together on a new installation publish the defaults once. sqlite
serializes writers, so only Postgres shows the race."""

import asyncio
import random

import pytest
from sqlalchemy import func, select

from studio.database.base import Base, build_session_factory
from studio.database.tables import DatasetPublication, InstallMark
from studio.services import datasets

pytestmark = pytest.mark.integration

SERVERS = 6
VERSIONS = [(f"dataset-{number}", "1.0") for number in range(50)]


@pytest.fixture
async def factory(postgres_engine):
    try:
        async with postgres_engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        yield build_session_factory(postgres_engine)
    finally:
        async with postgres_engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)


async def test_servers_listing_together_publish_the_defaults_once(factory, monkeypatch):
    # Every server finds no mark before any of them inserts it, so all of them race for it.
    barrier = asyncio.Barrier(SERVERS)
    defaults_published = datasets.defaults_published

    async def check_together(session):
        found = await defaults_published(session)
        await asyncio.wait_for(barrier.wait(), timeout=10)
        return found

    monkeypatch.setattr(datasets, "defaults_published", check_together)

    async def first_list() -> None:
        # Each server sees the versions in its own order, as set iteration differs per process.
        versions = random.sample(VERSIONS, len(VERSIONS))
        async with factory() as session:
            await datasets.publish_defaults_once(session, versions)
            await session.commit()

    async with asyncio.TaskGroup() as group:
        for _ in range(SERVERS):
            group.create_task(first_list())

    async with factory() as session:
        published = await session.scalar(select(func.count()).select_from(DatasetPublication))
        marks = await session.scalar(select(func.count()).select_from(InstallMark))
    assert (published, marks) == (len(VERSIONS), 1)
