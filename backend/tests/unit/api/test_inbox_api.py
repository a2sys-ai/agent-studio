import asyncio

import pytest
from fastapi.testclient import TestClient

from run_variants import fresh_variant
from studio.core.config import DEMO_USER_EMAIL, get_settings
from studio.database.tables import Run, RunStatus
from studio.main import create_app
from studio.services import bench, inbox, notifications


@pytest.fixture(autouse=True)
def _demo_env(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("ENV", "demo")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _record(client, email: str, title: str = "router-lab"):
    async def run():
        async with client.app.state.session_factory() as session:
            await inbox.record(
                session,
                user_email=email,
                status="stuck",
                title=title,
                body="slimwise-p50 실행이 멈췄습니다.",
                link="/experiments/e1/runs/v1/repeats/r1",
            )
            await session.commit()

    asyncio.run(run())


def test_get_inbox():
    with TestClient(create_app()) as client:
        _record(client, DEMO_USER_EMAIL)
        response = client.get("/api/me/inbox")

    body = response.json()
    assert response.status_code == 200
    assert body["unread"] == 1
    assert body["items"][0]["status"] == "stuck"
    assert body["items"][0]["title"] == "router-lab"


def test_mark_seen_204():
    with TestClient(create_app()) as client:
        _record(client, DEMO_USER_EMAIL)
        seen = client.post("/api/me/inbox/seen")
        after = client.get("/api/me/inbox")

    assert seen.status_code == 204
    assert after.json()["unread"] == 0
    assert len(after.json()["items"]) == 1


def test_inbox_scoped_to_me():
    with TestClient(create_app()) as client:
        _record(client, "someone-else@example.com", title="theirs")
        response = client.get("/api/me/inbox")

    assert response.json() == {"items": [], "unread": 0}


def test_inbox_requires_login(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://studio:pw@10.0.0.1:5432/studio_dev")
    get_settings.cache_clear()

    with TestClient(create_app()) as client:
        assert client.get("/api/me/inbox").status_code == 401
        assert client.post("/api/me/inbox/seen").status_code == 401


def test_a_key_problem_run_stops_without_slack_and_leaves_an_inbox_item(monkeypatch):
    """With no external channel at all, the sweep stops a run held by a key problem and the inbox
    keeps it."""
    stopped: list[str] = []

    async def get(run_id: str, cluster: str) -> bench.BenchRun:
        return bench.BenchRun(run_id=run_id, phase=bench.BenchPhase.RUNNING)

    async def stop(run_id: str, cluster: str) -> None:
        stopped.append(run_id)

    monkeypatch.setattr(bench, "get", get)
    monkeypatch.setattr(bench, "stop", stop)
    run = Run(
        run_id="run-key-budget",
        run_name="key-budget-run",
        agent="my-agent",
        agent_ref="main",
        model="openrouter/google/gemini-2.5-flash",
        benchmark="swebench-verified",
        subset="lite",
        status=RunStatus.RUNNING,
        resolved=0,
        done=0,
        cost_usd=0.0,
        run_by=DEMO_USER_EMAIL,
        trial_causes={"a": {"task": "a", "cause": "provider_error", "key_problem": "key_budget"}},
        variant=fresh_variant(),
    )

    async def sweep(factory):
        async with factory() as session:
            session.add(run)
            await session.commit()
        return await notifications.sweep_once(factory, gcs=None, usage_reader=None)

    with TestClient(create_app()) as client:
        assert asyncio.run(sweep(client.app.state.session_factory)) == 1
        body = client.get("/api/me/inbox").json()

    assert stopped == ["run-key-budget"]
    assert body["unread"] == 1
    assert body["items"][0]["status"] == "stuck"
    assert "key-budget-run" in body["items"][0]["body"]
