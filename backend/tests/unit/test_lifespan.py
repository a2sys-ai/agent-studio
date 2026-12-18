from typing import Annotated

import pytest
from fastapi import Depends
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from conftest import TEST_ENCRYPTION_KEY
from studio import main
from studio.api.deps import get_session
from studio.core.config import get_settings
from studio.main import create_app
from studio.services import bench
from studio.services.install_sample import (
    SAMPLE_AGENT_NAME,
    SAMPLE_EXPERIMENT_NAME,
    SAMPLE_TASK_SET_NAME,
    create_dev_sample,
)

UNREACHABLE_POSTGRES_URL = "postgresql+asyncpg://studio:pw@127.0.0.1:1/nowhere"


@pytest.fixture(autouse=True)
def _isolated_settings(monkeypatch):
    # Keep tests green for developers with DATABASE_URL in .env or the shell.
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _app_with_probe():
    app = create_app()

    @app.get("/_probe", include_in_schema=False)
    async def probe(session: Annotated[AsyncSession, Depends(get_session)]) -> dict[str, int]:
        return {"value": await session.scalar(text("select 1"))}

    return app


def test_app_hands_out_sessions_backed_by_the_in_memory_database():
    with TestClient(_app_with_probe()) as client:
        assert client.get("/_probe").json() == {"value": 1}


def test_a_local_database_starts_with_the_install_sample_and_a_restart_adds_no_second(
    monkeypatch, tmp_path
):
    """`make dev` opens on the sample a new installation starts with."""
    monkeypatch.setattr(main, "create_dev_sample", create_dev_sample)
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path / 'studio.db'}")
    seen = []

    for _ in range(2):
        get_settings.cache_clear()
        with TestClient(create_app()) as client:
            experiments = client.get("/api/experiments").json()
            agents = client.get(f"/api/experiments/{experiments[0]['id']}/agents").json()
            task_sets = client.get("/api/task-sets").json()
        seen.append(
            [[item["name"] for item in listed] for listed in (experiments, agents, task_sets)]
        )

    assert seen == [[[SAMPLE_EXPERIMENT_NAME], [SAMPLE_AGENT_NAME], [SAMPLE_TASK_SET_NAME]]] * 2


def test_app_starts_without_reaching_postgres(monkeypatch):
    """/healthz does not touch the DB; a DB outage must not take the Pod down too."""
    monkeypatch.setenv("ENV", "dev")
    monkeypatch.setenv("DATABASE_URL", UNREACHABLE_POSTGRES_URL)
    # dev requires OAuth settings; this test only checks DB access.
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "123-abc.apps.googleusercontent.com")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "GOCSPX-x")
    monkeypatch.setenv("SESSION_SECRET", "s" * 32)
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://agent-studio-dev.example.com")
    monkeypatch.setenv("ENCRYPTION_KEY", TEST_ENCRYPTION_KEY)

    with TestClient(create_app()) as client:
        assert client.get("/healthz").status_code == 200


def test_app_engine_takes_the_pool_size_from_settings(monkeypatch):
    """lifespan is the one place DB_POOL_SIZE and DB_MAX_OVERFLOW reach the backend engine. Tests
    that start on sqlite would miss the two being swapped or one dropped."""
    monkeypatch.setenv("ENV", "dev")
    monkeypatch.setenv("DATABASE_URL", UNREACHABLE_POSTGRES_URL)
    monkeypatch.setenv("DB_POOL_SIZE", "2")
    monkeypatch.setenv("DB_MAX_OVERFLOW", "3")
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "123-abc.apps.googleusercontent.com")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "GOCSPX-x")
    monkeypatch.setenv("SESSION_SECRET", "s" * 32)
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://agent-studio-dev.example.com")
    monkeypatch.setenv("ENCRYPTION_KEY", TEST_ENCRYPTION_KEY)

    with TestClient(create_app()) as client:
        pool = client.app.state.engine.pool
        assert (pool.size(), pool._max_overflow) == (2, 3)


def test_the_notification_worker_runs_without_a_bot_token(monkeypatch):
    """In-app notifications are collected with or without a token."""
    monkeypatch.delenv("SLACK_BOT_TOKEN", raising=False)
    get_settings.cache_clear()
    app = create_app()

    with TestClient(app):
        assert app.state.notifier is not None


def test_the_notification_worker_is_cancelled_on_shutdown(monkeypatch):
    """Without cancelling, the task lingers and runs twice alongside the next app."""
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-test")
    get_settings.cache_clear()
    app = create_app()

    with TestClient(app):
        assert app.state.notifier is not None

    assert app.state.notifier.cancelling() > 0


def test_the_status_sync_worker_runs_only_where_runs_can_be_submitted(monkeypatch):
    """Starting it would hit a real cluster through the development machine's kubeconfig."""
    for name in bench.REQUIRED_SETTINGS:
        monkeypatch.delenv(name.upper(), raising=False)
    get_settings.cache_clear()
    app = create_app()

    with TestClient(app):
        assert app.state.status_sync is None


def test_the_status_sync_worker_runs_without_a_bot_token_and_is_cancelled_on_shutdown(
    monkeypatch,
):
    """If this stops, finished runs keep holding concurrent trial slots."""
    for name in bench.REQUIRED_SETTINGS:
        monkeypatch.setenv(name.upper(), "configured")
    monkeypatch.delenv("SLACK_BOT_TOKEN", raising=False)
    get_settings.cache_clear()
    app = create_app()

    with TestClient(app):
        assert app.state.status_sync is not None

    assert app.state.status_sync.cancelling() > 0
