"""Rollout HTTP routes, with stand-ins for the session, caller and executor dependencies."""

from __future__ import annotations

import httpx
import pytest
from fastapi import FastAPI, Request

from studio.api.deps import get_session
from studio.api.rollouts import _caller, _executor, router
from studio.core.errors import register_error_handlers
from studio.services import rollout_records as service
from studio.services.rollout_records import ForkRejected


@pytest.fixture
def app(sessions, executor) -> FastAPI:
    async def session():
        async with sessions() as db:
            try:
                yield db
            except Exception:
                await db.rollback()
                raise
            await db.commit()

    def caller(request: Request) -> str:
        return request.headers.get("X-Caller", "a@example.com")

    app = FastAPI()
    app.include_router(router, prefix="/api/rollouts")
    app.dependency_overrides = {get_session: session, _caller: caller, _executor: lambda: executor}
    register_error_handlers(app)
    return app


@pytest.fixture
async def client(app):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


@pytest.fixture
async def parent(sessions):
    async with sessions() as db:
        rollout = await service.register(
            db,
            harness="mini-swe-agent",
            model="recorded/model",
            record_uri="mini-swe-agent-failure",
            labels={},
            created_by="a@example.com",
            reward=0.0,
        )
        await db.commit()
    return rollout


FORK = {
    "forked_from": {"part": 0, "step_id": 5},
    "edits": [{"type": "append_user_message", "content": "read the test first"}],
}


async def test_a_fork_is_created_once_per_idempotency_key(client, parent, executor):
    url = f"/api/rollouts/{parent.id}/forks"

    first = await client.post(url, json=FORK, headers={"Idempotency-Key": "k"})
    again = await client.post(url, json=FORK, headers={"Idempotency-Key": "k"})

    assert (first.status_code, again.status_code) == (201, 200)
    assert again.json()["id"] == first.json()["id"]
    body = first.json()
    assert body["forked_from"] == {"rollout_id": str(parent.id), "part": 0, "step_id": 5}
    assert (body["status"], body["edit_kind"]) == ("queued", "append_user_message")
    assert len(executor.started) == 1


async def test_forks_are_listed_under_the_parent_and_by_edit_kind(client, parent):
    created = (await client.post(f"/api/rollouts/{parent.id}/forks", json=FORK)).json()

    forks = (await client.get(f"/api/rollouts/{parent.id}/forks")).json()
    by_kind = (
        await client.get("/api/rollouts", params={"edit_kind": "append_user_message"})
    ).json()
    other = (await client.get("/api/rollouts", params={"edit_kind": "edit_tool_call"})).json()
    one = (await client.get(f"/api/rollouts/{created['id']}")).json()

    assert [f["id"] for f in forks] == [created["id"]]
    assert [f["id"] for f in by_kind] == [created["id"]]
    assert other == []
    assert one["spec"]["edits"] == FORK["edits"]


async def test_a_rejected_fork_leaves_nothing_behind(client, parent, executor):
    executor.reject = ForkRejected("자리가 없다", code="over_capacity")

    response = await client.post(f"/api/rollouts/{parent.id}/forks", json=FORK)

    assert response.status_code == 422
    assert response.json()["code"] == "over_capacity"
    assert (await client.get(f"/api/rollouts/{parent.id}/forks")).json() == []


async def test_an_unknown_edit_is_refused_by_the_schema(client, parent):
    response = await client.post(
        f"/api/rollouts/{parent.id}/forks",
        json={**FORK, "edits": [{"type": "rename_tool"}]},
    )

    assert response.status_code == 422


async def test_an_unknown_rollout_is_not_found(client):
    response = await client.get("/api/rollouts/00000000-0000-0000-0000-000000000000")

    assert response.status_code == 404


async def test_a_step_of_the_record_is_read_with_its_calls_and_results(client, parent):
    response = await client.get(f"/api/rollouts/{parent.id}/steps/0/5")
    missing = await client.get(f"/api/rollouts/{parent.id}/steps/0/999")

    assert response.status_code == 200
    body = response.json()
    assert (body["part"], body["step_id"], body["source"]) == (0, 5, "agent")
    assert [c["function_name"] for c in body["tool_calls"]] == ["bash"]
    assert body["results"][0]["call_id"] == body["tool_calls"][0]["tool_call_id"]
    assert missing.status_code == 404


async def test_a_record_that_is_not_a_trajectory_is_unreadable(client, executor, parent):
    async def broken(db, rollout):
        return [{"schema_version": "ATIF-v1.4"}]

    executor.trajectory = broken

    response = await client.get(f"/api/rollouts/{parent.id}/steps/0/5")

    assert (response.status_code, response.json()["code"]) == (422, "record_unreadable")


async def test_a_fork_without_a_record_yet_has_no_steps_to_read_or_fork_from(client, parent):
    child = (await client.post(f"/api/rollouts/{parent.id}/forks", json=FORK)).json()

    step = await client.get(f"/api/rollouts/{child['id']}/steps/0/5")
    again = await client.post(f"/api/rollouts/{child['id']}/forks", json=FORK)

    assert (step.status_code, step.json()["code"]) == (404, "not_found")
    assert (again.status_code, again.json()["code"]) == (404, "not_found")
