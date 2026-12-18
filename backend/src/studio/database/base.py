import tempfile
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import MetaData, event
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

from studio.core.config import LOCAL_DATABASE_PREFIX

# Fix constraint names up front. Otherwise alembic autogenerate keeps changing names and the diff
# gets noisy.
NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


def naive_utcnow() -> datetime:
    """Current time for table defaults, always naive UTC. sqlite drops the timezone, so aware
    values would silently go wrong, and server_default=func.now() does not exist in sqlite."""
    return datetime.now(UTC).replace(tzinfo=None)


def _apply_sqlite_pragmas(dbapi_connection, _record) -> None:
    cursor = dbapi_connection.cursor()
    # WAL keeps reads and writes from blocking each other, and busy_timeout turns concurrent writes
    # into waits instead of failures. Both apply only to file databases.
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.execute("PRAGMA busy_timeout=5000")
    # sqlite starts each connection with foreign keys off. Match Postgres.
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.close()


def build_engine(url: str, *, pool_size: int = 5, max_overflow: int = 10) -> AsyncEngine:
    """Pool size applies to Postgres only. The sqlite pool is decided by the URL."""
    # create_async_engine opens no connection, so the app starts even when Postgres is down.
    parsed = make_url(url)
    if parsed.get_backend_name() != "sqlite":
        return create_async_engine(
            parsed, pool_pre_ping=True, pool_size=pool_size, max_overflow=max_overflow
        )

    # No pool_pre_ping for sqlite. On a failed ping SQLAlchemy drops the connection and opens a new
    # one, which for a volatile DB means an empty DB with no schema or seed.
    engine = create_async_engine(parsed)
    event.listen(engine.sync_engine, "connect", _apply_sqlite_pragmas)
    return engine


def discard_local_database(engine: AsyncEngine) -> None:
    """Delete only the file build_local_database_url created, never other sqlite files."""
    url = engine.url
    if url.get_backend_name() != "sqlite" or not url.database:
        return

    path = Path(url.database)
    if path.parent != Path(tempfile.gettempdir()) or not path.name.startswith(
        LOCAL_DATABASE_PREFIX
    ):
        return

    # WAL mode leaves -wal and -shm files next to the main file.
    for leftover in (path, Path(f"{path}-wal"), Path(f"{path}-shm")):
        leftover.unlink(missing_ok=True)


def build_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


async def create_schema(engine: AsyncEngine) -> None:
    """Create every table in Base.metadata. The result depends on it alone."""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


async def bootstrap(
    engine: AsyncEngine,
    seed: Callable[[AsyncSession], Awaitable[None]] | None = None,
) -> None:
    """Create the schema and seed data in a volatile DB.

    Postgres is left alone, since alembic migrates it in an initContainer. The branch is decided by
    the URL's dialect, not by ENV.
    """
    if engine.dialect.name != "sqlite":
        return

    await create_schema(engine)

    if seed is None:
        return
    async with build_session_factory(engine)() as session:
        await seed(session)
        await session.commit()
