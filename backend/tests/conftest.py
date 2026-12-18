import os
import shutil
from pathlib import Path

import pytest
from sqlalchemy import text

from studio.core.config import Settings, build_local_database_url, get_settings
from studio.database.base import Base, build_engine, discard_local_database

# The local Postgres from compose.yaml. CI starts the same one.
DEFAULT_POSTGRES_URL = "postgresql+asyncpg://studio:studio@localhost:5432/studio_local"


def pytest_addoption(parser):
    parser.addoption(
        "--shard",
        help="i/n. 고른 시험을 n 몫으로 나눠 i 번째 몫만 돈다. CI 의 backend 잡이 쓴다.",
    )


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(config, items):
    """Deal the selected tests into shards in turn.

    Test time clusters in the api tests, so splitting by file or folder makes one shard long.
    trylast so the split happens after `-m` selects, which keeps the test count even per shard.
    """
    shard = config.getoption("--shard")
    if shard is None:
        return
    index, count = (int(part) for part in shard.split("/"))
    kept, dropped = [], []
    for position, item in enumerate(items):
        (kept if position % count == index - 1 else dropped).append(item)
    config.hook.pytest_deselected(items=dropped)
    items[:] = kept


def _optional_module_settings() -> list[type]:
    try:
        from studio.password_auth.settings import PasswordAuthSettings
    except ModuleNotFoundError:
        return []
    return [PasswordAuthSettings]


@pytest.fixture(autouse=True)
def _ignore_dotenv(monkeypatch):
    """Keep tests from picking up the developer's backend/.env.

    Settings reads .env even with the env vars cleared, so a test that assumes no config would
    pick up a real OAuth client and diverge between CI and local runs.
    """
    monkeypatch.setitem(Settings.model_config, "env_file", None)
    for settings_class in _optional_module_settings():
        monkeypatch.setitem(settings_class.model_config, "env_file", None)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
async def sqlite_engine():
    """A fresh local sqlite per process; the file is deleted when the test ends."""
    engine = build_engine(build_local_database_url())
    try:
        yield engine
    finally:
        await engine.dispose()
        discard_local_database(engine)


class SchemaTemplates:
    """Build each kind of sqlite file once and hand each test a copy of it.

    Copying the result file replaces rerunning the same create_all or seed per test.
    """

    def __init__(self) -> None:
        self._files: dict[str, Path] = {}

    async def copy_to(self, engine, kind: str, build) -> bool:
        """Place a copy and return True only when the engine's DB file does not exist yet.

        An existing file may be in use, so it is not overwritten and the caller runs build itself.
        """
        target = engine.url.database
        if not target or target == ":memory:" or Path(target).exists():
            return False
        if kind not in self._files:
            source = build_engine(build_local_database_url())
            try:
                await build(source)
            except BaseException:
                await source.dispose()
                discard_local_database(source)
                raise
            # WAL contents merge into the main file only once every connection is closed.
            await source.dispose()
            self._files[kind] = Path(source.url.database)
        shutil.copyfile(self._files[kind], target)
        return True

    def discard(self) -> None:
        for path in self._files.values():
            for leftover in (path, Path(f"{path}-wal"), Path(f"{path}-shm")):
                leftover.unlink(missing_ok=True)


@pytest.fixture(scope="session")
def schema_templates():
    templates = SchemaTemplates()
    yield templates
    templates.discard()


async def _create_base_tables(engine) -> None:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


@pytest.fixture
async def sqlite_schema(sqlite_engine, schema_templates):
    """A sqlite with the schema built, so table round-trip tests skip their own create_all."""
    if not await schema_templates.copy_to(sqlite_engine, "base", _create_base_tables):
        await _create_base_tables(sqlite_engine)
    return sqlite_engine


@pytest.fixture
def postgres_url() -> str:
    return os.environ.get("TEST_DATABASE_URL", DEFAULT_POSTGRES_URL)


@pytest.fixture
async def postgres_engine(postgres_url):
    """Skip when no DB is reachable, so unit runs stay green without `make db-up`.

    With `TEST_DATABASE_URL` set, as CI does, fail instead, so an unreachable DB cannot turn the
    whole integration run into green skips.
    """
    engine = build_engine(postgres_url)
    try:
        async with engine.connect() as conn:
            await conn.execute(text("select 1"))
    except Exception as exc:
        await engine.dispose()
        if "TEST_DATABASE_URL" in os.environ:
            raise
        pytest.skip(f"cannot reach Postgres ({type(exc).__name__}); run `make db-up` first")

    try:
        yield engine
    finally:
        await engine.dispose()
