import asyncio
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update

from demo_data import DEMO_EXPERIMENT
from studio.api import deps
from studio.api.deps import DEMO_USER
from studio.core.config import DEMO_USER_EMAIL, get_settings
from studio.database.tables import (
    Agent,
    CompareReport,
    Experiment,
    ExperimentAgent,
    Role,
    Run,
    RunKind,
    RunStatus,
    RunVariant,
    TaskSet,
)
from studio.main import create_app
from studio.services import experiments as experiments_service


@pytest.fixture(autouse=True)
def _demo_env(monkeypatch):
    """demo passes without login as DEMO_USER, and the seed adds one experiment."""
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("ENV", "demo")
    # A viewer cannot create or edit Experiments, so the writing tests run as a member.
    monkeypatch.setattr(deps, "DEMO_USER", DEMO_USER.model_copy(update={"role": Role.MEMBER}))
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _create(client: TestClient, **overrides):
    return client.post("/api/experiments", json={"name": "router-lab"} | overrides)


def _demo_id(client: TestClient) -> str:
    listed = client.get("/api/experiments").json()
    return next(e["id"] for e in listed if e["name"] == DEMO_EXPERIMENT["name"])


def _count(app, table) -> int:
    async def _run() -> int:
        async with app.state.session_factory() as session:
            return await session.scalar(select(func.count()).select_from(table))

    return asyncio.run(_run())


def test_create_sets_the_owner_and_notifies_by_dm():
    with TestClient(create_app()) as client:
        created = _create(client, description="라우터가 비용을 줄이는지 본다")

    assert created.status_code == 201
    body = created.json()
    assert body["name"] == "router-lab"
    assert body["description"] == "라우터가 비용을 줄이는지 본다"
    assert body["owner"] == DEMO_USER_EMAIL
    assert body["notify"] is True
    assert body["slack_channel"] is None


def test_names_clash_ignoring_case():
    with TestClient(create_app()) as client:
        assert _create(client).status_code == 201
        clash = _create(client, name="Router-Lab")

    assert clash.status_code == 409


def test_a_clash_the_first_check_misses_is_still_409(monkeypatch):
    """Concurrent requests pass the pre-check SELECT together; the unique constraint then
    rejects one, also as 409."""

    async def _always_free(*args, **kwargs):
        return None

    monkeypatch.setattr(experiments_service, "_check_name_free", _always_free)
    with TestClient(create_app()) as client:
        assert _create(client).status_code == 201
        clash = _create(client, name="Router-Lab")
        renamed = client.patch(f"/api/experiments/{_demo_id(client)}", json={"name": "ROUTER-LAB"})

    assert clash.status_code == 409
    assert renamed.status_code == 409


def test_list_and_read():
    with TestClient(create_app()) as client:
        created = _create(client).json()
        listed = client.get("/api/experiments").json()
        read = client.get(f"/api/experiments/{created['id']}")
        missing = client.get("/api/experiments/00000000-0000-4000-8000-000000000000")

    assert {e["name"] for e in listed} == {"router-lab", DEMO_EXPERIMENT["name"]}
    assert read.json() == created
    assert missing.status_code == 404


def test_update_keeps_its_own_name_and_refuses_another():
    with TestClient(create_app()) as client:
        created = _create(client).json()
        recased = client.patch(
            f"/api/experiments/{created['id']}",
            json={"name": "ROUTER-lab", "notify": True, "slack_channel": "#router"},
        )
        taken = client.patch(
            f"/api/experiments/{created['id']}", json={"name": DEMO_EXPERIMENT["name"]}
        )

    assert recased.status_code == 200
    assert recased.json()["name"] == "ROUTER-lab"
    assert recased.json()["slack_channel"] == "#router"
    assert taken.status_code == 409


def test_a_blank_name_is_refused_on_create_and_update():
    with TestClient(create_app()) as client:
        created = _create(client).json()
        blank_create = _create(client, name="   ")
        blank_update = client.patch(f"/api/experiments/{created['id']}", json={"name": "  "})

    assert blank_create.status_code == 422
    assert blank_update.status_code == 422


def test_delete_refuses_while_a_run_is_unfinished():
    with TestClient(create_app()) as client:
        demo = _demo_id(client)

        async def _start_one() -> None:
            async with client.app.state.session_factory() as session:
                run_id = await session.scalar(select(Run.id).limit(1))
                await session.execute(
                    update(Run).where(Run.id == run_id).values(status=RunStatus.RUNNING)
                )
                await session.commit()

        asyncio.run(_start_one())
        before = {t.__name__: _count(client.app, t) for t in (Run, RunVariant, Agent)}
        refused = client.delete(f"/api/experiments/{demo}")
        still = client.get(f"/api/experiments/{demo}")
        after = {t.__name__: _count(client.app, t) for t in (Run, RunVariant, Agent)}

    assert refused.status_code == 409
    assert still.status_code == 200
    assert after == before


def test_delete_removes_its_runs_agents_and_reports():
    with TestClient(create_app()) as client:
        demo = _demo_id(client)
        assert _count(client.app, Run) > 0

        async def _add_report() -> None:
            async with client.app.state.session_factory() as session:
                session.add(
                    CompareReport(
                        experiment_id=UUID(demo),
                        title="t",
                        primary_metric="success",
                        groups=[],
                        base_group=0,
                        creator="User",
                    )
                )
                await session.commit()

        async def _add_fork() -> None:
            """A fork run in the original run's Run group; it must go with the experiment."""
            async with client.app.state.session_factory() as session:
                original = await session.scalar(select(Run).limit(1))
                session.add(
                    Run(
                        run_id="fork-of-demo",
                        kind=RunKind.FORK,
                        variant_id=original.variant_id,
                        agent=original.agent,
                        agent_ref=original.agent_ref,
                        model=original.model,
                        benchmark=original.benchmark,
                        subset=original.subset,
                        status=RunStatus.COMPLETED,
                        resolved=0,
                        done=1,
                        cost_usd=0,
                    )
                )
                await session.commit()

        asyncio.run(_add_report())
        asyncio.run(_add_fork())
        deleted = client.delete(f"/api/experiments/{demo}")
        counts = {
            t.__name__: _count(client.app, t)
            for t in (Run, RunVariant, Agent, ExperimentAgent, CompareReport)
        }
        experiments = _count(client.app, Experiment)

    assert deleted.status_code == 204
    assert counts == {
        "Run": 0,
        "RunVariant": 0,
        "Agent": 0,
        "ExperimentAgent": 0,
        "CompareReport": 0,
    }
    assert experiments == 0


def test_delete_keeps_an_agent_another_experiment_uses():
    """An agent also linked to another experiment stays; an agent linked nowhere is deleted."""
    with TestClient(create_app()) as client:
        demo = _demo_id(client)
        other = _create(client).json()["id"]
        agents = client.get(f"/api/experiments/{demo}/agents").json()
        shared = agents[0]["id"]
        added = client.post(f"/api/experiments/{other}/agents/{shared}")

        deleted = client.delete(f"/api/experiments/{demo}")

        async def _left() -> set[UUID]:
            async with client.app.state.session_factory() as session:
                return set(await session.scalars(select(Agent.id)))

        left = asyncio.run(_left())
        listed = [agent["id"] for agent in client.get(f"/api/experiments/{other}/agents").json()]

    assert added.status_code == 201, added.text
    assert deleted.status_code == 204
    assert left == {UUID(shared)}
    assert listed == [shared]


def _add_variant(
    app,
    experiment_id: str,
    statuses: list[RunStatus],
    *,
    task_set_id: UUID | None = None,
    task_names: list[str] | None = None,
    kind: RunKind = RunKind.BENCHMARK,
    ungraded_trials: int | None = None,
) -> list[str]:
    """One Run group with one repeat per status, on a dataset name the seed runs do not use."""

    async def _run() -> list[str]:
        async with app.state.session_factory() as session:
            variant = RunVariant(experiment_id=UUID(experiment_id))
            runs = [
                Run(
                    run_id=f"cand-{uuid4().hex[:12]}",
                    kind=kind,
                    variant=variant,
                    agent="agent-prototype",
                    agent_ref="main",
                    model="openrouter/google/gemini-2.5-flash-lite",
                    benchmark="cand-bench",
                    subset="1.0",
                    task_set_id=task_set_id,
                    task_names=task_names,
                    status=status,
                    ungraded_trials=ungraded_trials,
                    resolved=1,
                    done=2,
                    cost_usd=0,
                )
                for index, status in enumerate(statuses)
            ]
            session.add_all(runs)
            await session.commit()
            return [str(run.id) for run in runs]

    return asyncio.run(_run())


def _add_task_set(app, name: str) -> UUID:
    async def _run() -> UUID:
        async with app.state.session_factory() as session:
            task_set = TaskSet(name=name, dataset="cand-bench", locked=True, creator="User")
            session.add(task_set)
            await session.commit()
            return task_set.id

    return asyncio.run(_run())


def _candidates(client: TestClient, experiment_id: str, **params) -> list[str]:
    response = client.get(f"/api/experiments/{experiment_id}/compare-candidates", params=params)
    assert response.status_code == 200
    return sorted(run["id"] for run in response.json())


def test_compare_candidates_are_runs_of_the_same_taskset_in_other_experiments():
    with TestClient(create_app()) as client:
        mine = _create(client).json()["id"]
        other = _create(client, name="other-lab").json()["id"]
        taskset = _add_task_set(client.app, "hard-10")
        elsewhere = _add_task_set(client.app, "easy-10")
        done = RunStatus.COMPLETED
        _add_variant(client.app, mine, [done], task_set_id=taskset)
        theirs = _add_variant(client.app, other, [done, RunStatus.FAILED], task_set_id=taskset)
        _add_variant(client.app, other, [done], task_set_id=elsewhere)
        _add_variant(client.app, other, [done], task_set_id=taskset, kind=RunKind.FORK)

        found = _candidates(client, mine, task_set_id=str(taskset))

    assert found == sorted(theirs)


def test_compare_candidates_drop_runs_whose_repeats_all_failed_or_stopped():
    with TestClient(create_app()) as client:
        mine = _create(client).json()["id"]
        other = _create(client, name="other-lab").json()["id"]
        taskset = _add_task_set(client.app, "hard-10")
        _add_variant(client.app, other, [RunStatus.FAILED, RunStatus.STOPPED], task_set_id=taskset)
        running = _add_variant(client.app, other, [RunStatus.RUNNING], task_set_id=taskset)

        found = _candidates(client, mine, task_set_id=str(taskset))

    assert found == running


def test_compare_candidates_keep_runs_that_failed_only_on_ungraded_trials():
    """Compare counts a repeat whose Job ran to the end with only one exception trial unscored."""
    with TestClient(create_app()) as client:
        mine = _create(client).json()["id"]
        other = _create(client, name="other-lab").json()["id"]
        taskset = _add_task_set(client.app, "hard-10")
        partial = _add_variant(
            client.app, other, [RunStatus.FAILED], task_set_id=taskset, ungraded_trials=1
        )
        _add_variant(client.app, other, [RunStatus.FAILED], task_set_id=taskset)

        found = _candidates(client, mine, task_set_id=str(taskset))

    assert found == partial


def test_compare_candidates_without_a_taskset_match_dataset_and_task_list():
    """Runs submitted without a taskset group by dataset, subset and task list, as on screen."""
    with TestClient(create_app()) as client:
        mine = _create(client).json()["id"]
        other = _create(client, name="other-lab").json()["id"]
        done = RunStatus.COMPLETED
        same = _add_variant(client.app, other, [done], task_names=["b", "a"])
        _add_variant(client.app, other, [done], task_names=["a", "c"])
        unknown = _add_variant(client.app, other, [done])
        digest = client.get(f"/api/runs/{same[0]}").json()["task_digest"]

        by_digest = _candidates(
            client, mine, benchmark="cand-bench", subset="1.0", task_digest=digest
        )
        without_list = _candidates(client, mine, benchmark="cand-bench", subset="1.0")

    assert by_digest == same
    assert without_list == unknown


def test_compare_candidates_of_an_unknown_experiment_is_404():
    with TestClient(create_app()) as client:
        response = client.get(
            "/api/experiments/00000000-0000-4000-8000-000000000000/compare-candidates",
            params={"task_set_id": "00000000-0000-4000-8000-000000000001"},
        )

    assert response.status_code == 404
