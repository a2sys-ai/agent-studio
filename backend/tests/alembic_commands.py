import asyncio
import io
import os
from contextlib import contextmanager
from pathlib import Path

from alembic import command
from alembic.config import Config

from studio.core.config import get_settings

MIGRATIONS = Path(__file__).parents[1] / "src" / "studio" / "database" / "migrations"


@contextmanager
def _database_url(url: str):
    """env.py reads the URL from `get_settings()`, so clear its cache to make it see this URL."""
    before = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = url
    get_settings.cache_clear()
    try:
        yield
    finally:
        if before is None:
            del os.environ["DATABASE_URL"]
        else:
            os.environ["DATABASE_URL"] = before
        get_settings.cache_clear()


def _config(**kwargs) -> Config:
    """Do not pass `alembic.ini`: env.py would reapply logging through `fileConfig` and
    disable the loggers already in this process."""
    config = Config(**kwargs)
    config.set_main_option("script_location", str(MIGRATIONS))
    return config


async def alembic(url: str, name: str, *args: str) -> str:
    """Run an alembic command (`upgrade`, `downgrade`, `current`) in-process and return its output.

    env.py runs migrations with `asyncio.run`, so call this from a thread outside the test loop.
    """
    out = io.StringIO()
    with _database_url(url):
        await asyncio.to_thread(getattr(command, name), _config(stdout=out), *args)
    return out.getvalue()


def offline_sql(revisions: str) -> str:
    """SQL from `alembic upgrade <revisions> --sql`. Offline mode, so it never touches a DB."""
    out = io.StringIO()
    with _database_url("postgresql+asyncpg://offline@localhost/offline"):
        command.upgrade(_config(output_buffer=out), revisions, sql=True)
    return out.getvalue()
