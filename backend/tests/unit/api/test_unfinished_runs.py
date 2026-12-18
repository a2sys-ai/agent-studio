import asyncio
from uuid import UUID, uuid4

import pytest

from studio.database.tables import Run, RunStatus, RunVariant

from .workflow_helpers import MEMBER, OTHER, OWNER, register, signed_in


@pytest.fixture
def client():
    client = signed_in(MEMBER)
    register(client.app, MEMBER, OTHER, OWNER)
    yield client
    client.__exit__(None, None, None)


def _experiment(client, name: str) -> str:
    return client.post("/api/experiments", json={"name": name}).json()["id"]


def _run(app, experiment_id: str, status: RunStatus) -> str:
    async def _insert() -> str:
        async with app.state.session_factory() as session:
            run = Run(
                run_id=f"run-{uuid4().hex[:12]}",
                variant=RunVariant(experiment_id=UUID(experiment_id)),
                agent="terminus-2",
                agent_ref="main",
                model="openrouter/upstage/solar-pro4",
                benchmark="terminal-bench",
                subset="head",
                status=status,
                resolved=0,
                done=0,
                cost_usd=0.0,
                run_by=MEMBER["email"],
            )
            session.add(run)
            await session.commit()
            return str(run.id)

    return asyncio.run(_insert())


def _unfinished(client, experiment_id: str) -> set[str]:
    response = client.get("/api/runs/unfinished", params={"experiment_id": experiment_id})
    assert response.status_code == 200
    return {row["id"] for row in response.json()}


def test_only_queued_and_running_runs_of_the_experiment_are_returned(client):
    experiment, other_experiment = _experiment(client, "router-lab"), _experiment(client, "other")
    queued = _run(client.app, experiment, RunStatus.QUEUED)
    running = _run(client.app, experiment, RunStatus.RUNNING)
    for finished in (RunStatus.COMPLETED, RunStatus.FAILED, RunStatus.STOPPED):
        _run(client.app, experiment, finished)
    _run(client.app, other_experiment, RunStatus.RUNNING)

    assert _unfinished(client, experiment) == {queued, running}


def test_rows_have_the_same_shape_as_the_run_list(client):
    experiment = _experiment(client, "router-lab")
    run = _run(client.app, experiment, RunStatus.RUNNING)

    listed = {row["id"]: row for row in client.get("/api/runs").json()}
    rows = client.get("/api/runs/unfinished", params={"experiment_id": experiment}).json()

    assert rows == [listed[run]]


def test_runs_of_a_private_experiment_are_hidden_from_other_members(client):
    experiment = _experiment(client, "router-lab")
    run = _run(client.app, experiment, RunStatus.RUNNING)
    client.patch(f"/api/experiments/{experiment}", json={"visibility": "private"})
    other, admin = signed_in(OTHER, client.app), signed_in(OWNER, client.app)

    assert _unfinished(other, experiment) == set()
    assert _unfinished(client, experiment) == {run}
    assert _unfinished(admin, experiment) == {run}


def test_the_run_list_without_parameters_still_returns_every_visible_run(client):
    experiment = _experiment(client, "router-lab")
    runs = {_run(client.app, experiment, status) for status in RunStatus}

    # The list also holds the seeded history.
    assert runs <= {row["id"] for row in client.get("/api/runs").json()}


def test_an_experiment_id_that_is_not_a_uuid_is_rejected(client):
    assert client.get("/api/runs/unfinished", params={"experiment_id": "x"}).status_code == 422
    assert client.get("/api/runs/unfinished").status_code == 422
