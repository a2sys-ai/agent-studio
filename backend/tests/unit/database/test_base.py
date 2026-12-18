import asyncio
import tempfile
from pathlib import Path

from sqlalchemy import text

from studio.core.config import build_local_database_url
from studio.database.base import (
    bootstrap,
    build_engine,
    build_session_factory,
    discard_local_database,
)

UNREACHABLE_POSTGRES_URL = "postgresql+asyncpg://studio:pw@127.0.0.1:1/nowhere"


async def _create_probe(engine):
    async with engine.begin() as conn:
        await conn.execute(text("create table probe (id integer primary key)"))


async def test_local_database_survives_connection_churn(sqlite_engine):
    await _create_probe(sqlite_engine)
    async with sqlite_engine.begin() as conn:
        await conn.execute(text("insert into probe values (1)"))

    async with sqlite_engine.connect() as conn:
        assert await conn.scalar(text("select count(*) from probe")) == 1


async def test_concurrent_sessions_do_not_share_a_transaction(sqlite_engine):
    """A single shared connection would let one request's rollback erase another's commit."""
    await _create_probe(sqlite_engine)
    session_factory = build_session_factory(sqlite_engine)

    committing, rolling_back = session_factory(), session_factory()
    await committing.execute(text("insert into probe values (1)"))
    await rolling_back.rollback()
    await committing.commit()
    await committing.close()
    await rolling_back.close()

    async with session_factory() as session:
        assert await session.scalar(text("select count(*) from probe")) == 1


async def test_concurrent_writes_all_succeed(sqlite_engine):
    """Shared-cache in-memory fails at once on table locks; WAL serializes and passes."""
    await _create_probe(sqlite_engine)
    session_factory = build_session_factory(sqlite_engine)

    async def write(value: int) -> None:
        async with session_factory() as session:
            await session.execute(text("insert into probe values (:v)"), {"v": value})
            await session.commit()

    results = await asyncio.gather(*(write(i) for i in range(8)), return_exceptions=True)

    assert [r for r in results if isinstance(r, BaseException)] == []


async def test_bootstrap_seeds_the_local_database(sqlite_engine):
    async def seed(session):
        await session.execute(text("create table probe (id integer primary key)"))
        await session.execute(text("insert into probe values (1)"))

    await bootstrap(sqlite_engine, seed=seed)

    async with build_session_factory(sqlite_engine)() as session:
        assert await session.scalar(text("select count(*) from probe")) == 1


async def test_postgres_engine_takes_the_pool_size_it_is_given():
    """This sets the connections a process holds, the basis for sharing an instance's slots."""
    engine = build_engine(UNREACHABLE_POSTGRES_URL, pool_size=2, max_overflow=3)
    try:
        assert engine.pool.size() == 2
        assert engine.pool._max_overflow == 3
    finally:
        await engine.dispose()


async def test_sqlite_engine_ignores_the_pool_size():
    """sqlite's pool is set by the URL; SQLAlchemy rejects some combinations of these arguments."""
    engine = build_engine(build_local_database_url(), pool_size=2, max_overflow=3)
    try:
        await _create_probe(engine)
    finally:
        await engine.dispose()
        discard_local_database(engine)


async def test_bootstrap_does_not_touch_a_postgres_database():
    """On Postgres the schema belongs to alembic; running it here breaks startup without a DB."""
    seeded = []

    async def seed(_session):
        seeded.append(True)

    engine = build_engine(UNREACHABLE_POSTGRES_URL)
    try:
        await bootstrap(engine, seed=seed)
    finally:
        await engine.dispose()

    assert seeded == []


async def test_discard_removes_the_database_and_its_wal_files():
    engine = build_engine(build_local_database_url())
    await _create_probe(engine)
    await engine.dispose()

    path = Path(engine.url.database)
    assert path.exists()

    discard_local_database(engine)

    assert not path.exists()
    assert not Path(f"{path}-wal").exists()
    assert not Path(f"{path}-shm").exists()


def test_discard_leaves_databases_it_did_not_create():
    """Never delete the data of someone whose DATABASE_URL points at a real sqlite file."""
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "precious.db"
        path.write_bytes(b"")
        engine = build_engine(f"sqlite+aiosqlite:///{path}")

        discard_local_database(engine)

        assert path.exists()
