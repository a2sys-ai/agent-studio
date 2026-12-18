import asyncio
from uuid import UUID, uuid4

import pytest

from studio.database.tables import (
    Agent,
    ExperimentAgent,
    Rollout,
    RolloutStatus,
    Run,
    RunStatus,
    RunVariant,
)
from studio.services import bench
from studio.services.rollouts import LABEL_RUN

from .workflow_helpers import MEMBER, OTHER, OWNER, VIEWER, register, signed_in

THIRD = {**MEMBER, "email": "third@example.com", "name": "Third"}
READER = {**VIEWER, "email": "reader@example.com", "name": "Reader"}


@pytest.fixture(autouse=True)
def _no_cluster(monkeypatch):
    async def purge(_run_id, _cluster):
        return None

    monkeypatch.setattr(bench, "purge", purge)


@pytest.fixture
def client():
    client = signed_in(MEMBER)
    register(client.app, MEMBER, OTHER, OWNER, THIRD, READER)
    yield client
    client.__exit__(None, None, None)


def _experiment(client, name="router-lab", **extra) -> str:
    return client.post("/api/experiments", json={"name": name} | extra).json()["id"]


def _run(app, experiment_id: str, run_by: str) -> str:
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
                status=RunStatus.COMPLETED,
                resolved=0,
                done=1,
                cost_usd=0.0,
                run_by=run_by,
            )
            session.add(run)
            await session.commit()
            return str(run.id)

    return asyncio.run(_insert())


def _listed(client) -> set[str]:
    return {row["id"] for row in client.get("/api/runs").json()}


def test_runs_of_a_private_experiment_are_hidden_from_other_members(client):
    experiment = _experiment(client)
    run = _run(client.app, experiment, MEMBER["email"])
    client.patch(f"/api/experiments/{experiment}", json={"visibility": "private"})
    third, admin = signed_in(THIRD, client.app), signed_in(OWNER, client.app)

    assert third.get(f"/api/runs/{run}").status_code == 404
    assert third.patch(f"/api/runs/{run}", json={"tags": ["x"]}).status_code == 404
    assert third.delete(f"/api/runs/{run}").status_code == 404
    assert run not in _listed(third)
    assert run in _listed(client) and run in _listed(admin)
    assert admin.get(f"/api/runs/{run}").status_code == 200


def test_a_public_run_is_read_by_everyone_and_changed_by_its_people(client):
    experiment = _experiment(client)
    run = _run(client.app, experiment, MEMBER["email"])
    client.put(f"/api/experiments/{experiment}/editors", json={"emails": [OTHER["email"]]})
    other, third = signed_in(OTHER, client.app), signed_in(THIRD, client.app)

    assert third.get(f"/api/runs/{run}").status_code == 200
    assert run in _listed(third)
    assert third.patch(f"/api/runs/{run}", json={"tags": ["x"]}).status_code == 403
    assert third.post(f"/api/runs/{run}/stop").status_code == 403
    assert third.delete(f"/api/runs/{run}").status_code == 403
    assert other.patch(f"/api/runs/{run}", json={"tags": ["x"]}).status_code == 200
    assert other.delete(f"/api/runs/{run}").status_code == 204


def test_the_person_who_submitted_a_run_deletes_it_after_losing_the_editor_seat(client):
    experiment = _experiment(client)
    theirs = _run(client.app, experiment, THIRD["email"])
    reader_run = _run(client.app, experiment, READER["email"])
    third, reader = signed_in(THIRD, client.app), signed_in(READER, client.app)

    assert reader.delete(f"/api/runs/{reader_run}").status_code == 403
    assert third.patch(f"/api/runs/{theirs}", json={"tags": ["x"]}).status_code == 403
    assert third.delete(f"/api/runs/{theirs}").status_code == 204


def test_submitting_a_run_needs_run_permission_on_the_experiment(client):
    experiment = _experiment(client)
    hidden = _experiment(client, name="hidden-lab")
    client.patch(f"/api/experiments/{hidden}", json={"visibility": "private"})
    third = signed_in(THIRD, client.app)
    body = {
        "agent_id": experiment,
        "model": "openrouter/google/gemini-2.5-flash-lite",
        "dataset": "terminal-bench",
        "dataset_version": "2.0",
        "task_names": ["fix-git"],
        "n_concurrent_trials": 1,
    }

    assert third.post("/api/runs", json=body | {"experiment_id": experiment}).status_code == 403
    assert third.post("/api/runs", json=body | {"experiment_id": hidden}).status_code == 404


def test_a_run_group_follows_its_experiment(client):
    experiment = _experiment(client)
    run = _run(client.app, experiment, THIRD["email"])
    group = client.get(f"/api/runs/{run}").json()["variant_id"]
    third = signed_in(THIRD, client.app)

    assert third.patch(f"/api/run-variants/{group}", json={"tags": ["x"]}).status_code == 403
    assert third.post(f"/api/run-variants/{group}/stop").status_code == 403
    assert third.delete(f"/api/run-variants/{group}").status_code == 204


def test_a_viewer_of_a_public_experiment_passes_the_run_group_bundle_guard(client):
    experiment = _experiment(client)
    run = _run(client.app, experiment, THIRD["email"])
    group = client.get(f"/api/runs/{run}").json()["variant_id"]
    third = signed_in(THIRD, client.app)

    assert third.get(f"/api/run-variants/{group}/bundle").status_code != 403


def test_the_run_group_bundle_of_a_private_experiment_is_hidden_from_outsiders(client):
    _, run = _private(client)
    group = client.get(f"/api/runs/{run}").json()["variant_id"]
    third = signed_in(THIRD, client.app)

    assert third.get(f"/api/run-variants/{group}/bundle").status_code == 404


def _private(client, name="hidden-lab") -> tuple[str, str]:
    experiment = _experiment(client, name=name)
    run = _run(client.app, experiment, MEMBER["email"])
    client.patch(f"/api/experiments/{experiment}", json={"visibility": "private"})
    return experiment, run


def test_agent_links_follow_the_experiment(client):
    public = _experiment(client)
    hidden, _ = _private(client)
    third = signed_in(THIRD, client.app)

    assert third.get(f"/api/experiments/{public}/agents").status_code == 200
    assert (
        third.post(f"/api/experiments/{public}/agents/{public}").status_code,
        third.delete(f"/api/experiments/{public}/agents/{public}").status_code,
        third.get(f"/api/experiments/{hidden}/agents").status_code,
        third.post(f"/api/experiments/{hidden}/agents/{hidden}").status_code,
    ) == (403, 403, 404, 404)


def _link(app, name: str, *experiment_ids: str) -> None:
    async def _insert() -> None:
        async with app.state.session_factory() as session:
            agent = Agent(name=name, runtime="terminus-2", creator="user")
            session.add(agent)
            await session.flush()
            for experiment_id in experiment_ids:
                session.add(ExperimentAgent(experiment_id=UUID(experiment_id), agent_id=agent.id))
            await session.commit()

    asyncio.run(_insert())


def test_the_agent_list_shows_only_links_to_experiments_one_can_see(client):
    public = _experiment(client)
    hidden, _ = _private(client)
    _link(client.app, "hidden-only", hidden)
    _link(client.app, "both", public, hidden)

    listed = {a["name"]: a["links"] for a in signed_in(THIRD, client.app).get("/api/agents").json()}

    assert "hidden-only" not in listed
    assert [link["experiment_id"] for link in listed["both"]] == [public]


def test_a_malformed_id_is_a_validation_error_not_a_crash(client):
    for url in (
        "/api/runs/not-a-uuid",
        "/api/run-variants/not-a-uuid/stop",
        "/api/experiments/not-a-uuid/agents",
    ):
        get = client.post if url.endswith("/stop") else client.get
        assert get(url).status_code == 422, url


def test_compare_reports_follow_the_experiment(client):
    public = _experiment(client)
    run, other_run = (_run(client.app, public, MEMBER["email"]) for _ in range(2))
    hidden, hidden_run = _private(client)
    url = "/api/insights/compare-reports"

    def body(experiment, *runs):
        groups = [{"name": f"g{i}", "run_ids": [run]} for i, run in enumerate(runs)]
        return {
            "experiment_id": experiment,
            "title": "t",
            "primary_metric": "success_rate",
            "groups": groups,
            "base_group": None,
        }

    saved = client.post(url, json=body(public, run, other_run))
    kept = client.post(url, json=body(hidden, run, hidden_run))
    third = signed_in(THIRD, client.app)

    assert (saved.status_code, kept.status_code) == (201, 201)
    assert third.get(f"{url}/{saved.json()['id']}").status_code == 200
    assert third.patch(f"{url}/{saved.json()['id']}", json={"title": "x"}).status_code == 403
    assert third.delete(f"{url}/{saved.json()['id']}").status_code == 403
    assert third.post(url, json=body(public, run, other_run)).status_code == 403
    assert third.get(f"{url}/{kept.json()['id']}").status_code == 404
    assert third.get(url, params={"experiment_id": hidden}).status_code == 404
    # A report in your own Experiment cannot include someone else's Private run.
    mine = _experiment(third, name="third-lab")
    own = _run(client.app, mine, THIRD["email"])
    assert third.post(url, json=body(mine, own, hidden_run)).status_code == 404


def test_hidden_runs_stay_out_of_compare_and_dashboards(client):
    public = _experiment(client)
    run = _run(client.app, public, MEMBER["email"])
    _, hidden_run = _private(client)
    third = signed_in(THIRD, client.app)

    def conditions(who, *runs):
        groups = [[run] for run in runs]
        return who.post("/api/insights/compare/conditions", json={"groups": groups}).status_code

    def compared(who, *runs):
        groups = [{"name": f"g{i}", "run_ids": [run]} for i, run in enumerate(runs)]
        return who.post("/api/insights/compare", json={"groups": groups}).status_code

    assert conditions(client, run, hidden_run) == 200
    assert conditions(third, run, hidden_run) == 404
    assert compared(third, run, hidden_run) == 404
    runs = "/api/runs"
    assert hidden_run not in {row["id"] for row in third.get(runs).json()}


def _rollout(app, run: str) -> str:
    async def _insert() -> str:
        async with app.state.session_factory() as session:
            rollout = Rollout(
                harness="example",
                model="m",
                status=RolloutStatus.COMPLETED,
                labels={LABEL_RUN: run},
                created_by=MEMBER["email"],
            )
            session.add(rollout)
            await session.commit()
            return str(rollout.id)

    return asyncio.run(_insert())


def test_rollouts_follow_the_experiment_of_their_run(client):
    public = _experiment(client)
    shown = _rollout(client.app, _run(client.app, public, MEMBER["email"]))
    _, hidden_run = _private(client)
    hidden = _rollout(client.app, hidden_run)
    third, admin = signed_in(THIRD, client.app), signed_in(OWNER, client.app)

    assert third.get(f"/api/rollouts/{shown}").status_code == 200
    assert third.get("/api/rollouts", params={"forked_from": shown}).status_code == 200
    assert third.post(f"/api/rollouts/{shown}/forks", json={}).status_code == 403
    assert third.get(f"/api/rollouts/{hidden}").status_code == 404
    assert third.get(f"/api/rollouts/{hidden}/forks").status_code == 404
    assert third.get("/api/rollouts", params={"forked_from": hidden}).status_code == 404
    assert third.get("/api/rollouts").status_code == 403
    assert admin.get(f"/api/rollouts/{hidden}").status_code == 200
    assert admin.get("/api/rollouts").status_code == 200
