"""DB and fake executor for the rollout tests."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from studio.database.base import Base
from studio.database.tables import Rollout
from studio.fork import ForkSpec
from studio.services.rollout_records import ForkRejected

FIXTURES = Path(__file__).parents[4] / "backend" / "tests" / "unit" / "fork" / "fixtures"


class FakeExecutor:
    """Reads a rollout's record location from the fixture name and records the forks it starts."""

    def __init__(self) -> None:
        self.started: list[tuple[Rollout, ForkSpec, Rollout]] = []
        self.reject: ForkRejected | None = None

    async def trajectory(self, db: AsyncSession, rollout: Rollout) -> list[dict[str, Any]]:
        return json.loads((FIXTURES / f"{rollout.record_uri}.json").read_text())

    async def start(
        self, db: AsyncSession, rollout: Rollout, spec: ForkSpec, parent: Rollout
    ) -> None:
        if self.reject is not None:
            raise self.reject
        self.started.append((rollout, spec, parent))


@pytest.fixture
async def sessions(tmp_path) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'rollouts.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


@pytest.fixture
async def db(sessions) -> AsyncIterator[AsyncSession]:
    async with sessions() as session:
        yield session


@pytest.fixture
def executor() -> FakeExecutor:
    return FakeExecutor()
