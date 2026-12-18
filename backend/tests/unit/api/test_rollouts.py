"""Forking from benchmark trials: registering trials, submitting fork runs, moving results, and
leaving them out of aggregates.

The rollout layer's own rules are covered in `tests/unit/rollouts`; these check where benchmark
runs connect to it.
"""

import asyncio
import hashlib
import json
from pathlib import Path
from uuid import UUID

import httpx
import httpx2
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from api.test_runs import (
    COMMIT_SHA,
    EVAL_KEY,
    GATEWAY_IP,
    PROD,
    PROD_CLUSTER,
    START,
    TRACE_PREFIX,
    TRACE_SOURCE_URI,
    _app,
    _archive,
    _deepswe_registry,
    _FakeCredentials,
    _local,  # noqa: F401 shares the environment pin
    _submit_app,
    builtin_agent,
    cap_total_trials,
    gateway_host,  # noqa: F401 used by the restricted-task fork tests
    insert_run,
    registered_agent,
    store_api_key,
    stub_bench_purge,
    stub_bench_start,
)
from studio.api.deps import DEMO_USER
from studio.api.runs import get_gcs_client
from studio.core.config import IN_CLUSTER, ExecutionCluster, get_settings
from studio.database.tables import (
    Agent,
    Rollout,
    RolloutStatus,
    Run,
    RunKind,
    RunStatus,
    RunVariant,
    User,
)
from studio.models.run import RunSelection, RunStart
from studio.providers.gcp.gcs import GCSClient
from studio.providers.gcp.span_usage import SpanUsageReader
from studio.providers.storage import LocalDirectory
from studio.services import rollout_records, rollouts
from studio.services import runs as runs_service
from studio.services.runs import MODEL_HOST_OFFICIAL, TASK_NETWORK_UNKNOWN

BUCKET = "example-agent-studio-runs-dev"
TRIAL = "fix-git__HFUuhU4"
# The ATIF of a real mini-swe-agent trial with its text removed, shared with the sandbox tests.
TRAJECTORY = json.loads(
    (
        Path(__file__).parents[4]
        / "backend"
        / "tests"
        / "unit"
        / "fork"
        / "fixtures"
        / "mini-swe-agent-failure.json"
    ).read_text()
)[0]
FORK = {"forked_from": {"part": 0, "step_id": 5}, "edits": []}


def _trial_result(trial: str, reward: float) -> dict:
    return {
        "task_name": "terminal-bench/fix-git",
        "task_id": {"org": "terminal-bench", "name": "fix-git", "ref": "sha256:ab"},
        "trial_name": trial,
        "verifier_result": {"rewards": {"reward": reward}},
        "exception_info": None,
    }


def _job_result(trial: str) -> dict:
    return {
        "stats": {
            "n_errored_trials": 0,
            "evals": {EVAL_KEY: {"reward_stats": {"reward": {"1.0": [trial]}}}},
        }
    }


class Store:
    """An object store mimicking the GCS JSON API; paths are object names within the bucket."""

    def __init__(self) -> None:
        self.objects: dict[str, str] = {}

    def put(self, name: str, content: dict | str) -> None:
        self.objects[name] = content if isinstance(content, str) else json.dumps(content)

    def handler(self, request: httpx2.Request) -> httpx2.Response:
        listing = f"/storage/v1/b/{BUCKET}/o"
        if request.url.path == listing:
            prefix = request.url.params.get("prefix", "")
            items = [
                {"name": name, "size": len(body)}
                for name, body in self.objects.items()
                if name.startswith(prefix)
            ]
            return httpx2.Response(200, json={"items": items})
        name = request.url.path.removeprefix(f"{listing}/")
        if name in self.objects:
            return httpx2.Response(200, text=self.objects[name])
        return httpx2.Response(404, json={"error": {"code": 404}})

    def client(self) -> GCSClient:
        return GCSClient(
            BUCKET, credentials=_FakeCredentials(), transport=httpx2.MockTransport(self.handler)
        )


def _object(source_uri: str, run_id: str, name: str) -> str:
    return f"{source_uri.removeprefix(f'gs://{BUCKET}/')}jobs/{run_id}/{name}"


@pytest.fixture
def store() -> Store:
    return Store()


@pytest.fixture
def small_capacity(monkeypatch):
    """10 slots. Settings are fixed before the app is built; clearing the cache afterwards would
    leave stored keys undecryptable."""
    cap_total_trials(monkeypatch, 10)


@pytest.fixture
def client(store, monkeypatch):
    app = _submit_app()

    async def gcs():
        async with store.client() as client:
            yield client

    app.dependency_overrides[get_gcs_client] = gcs
    with TestClient(app) as client:
        yield client


def _original_run(client, store, **overrides) -> str:
    """A finished run with one trial that ran on mini-swe-agent."""
    agent = registered_agent(client)
    run_id = "ap-original"
    source_uri = f"gs://{BUCKET}/runs/{run_id}/"
    id = insert_run(
        client.app,
        **{
            "run_id": run_id,
            "agent_id": UUID(agent["id"]),
            "agent_git_sha": COMMIT_SHA,
            "model": START["model"],
            "benchmark": START["dataset"],
            "subset": START["dataset_version"],
            "source_uri": source_uri,
            **overrides,
        },
    )
    store.put(_object(source_uri, run_id, f"{TRIAL}/result.json"), _trial_result(TRIAL, 0.0))
    store.put(_object(source_uri, run_id, f"{TRIAL}/agent/trajectory.json"), TRAJECTORY)
    return id


def _rollout(client, run: str) -> dict:
    response = client.post(f"/api/runs/{run}/rollout", params={"trial": TRIAL})
    assert response.status_code == 200, response.text
    return response.json()


def _fork_run(app) -> Run:
    """A submitted fork run, with its result path pointed at the test store since local settings
    have no bucket."""

    async def read():
        async with app.state.session_factory() as session:
            run = (await session.scalars(select(Run).where(Run.kind == RunKind.FORK))).one()
            run.source_uri = f"gs://{BUCKET}/runs/{run.run_id}/"
            await session.commit()
            return run

    return asyncio.run(read())


def _rows(app, query):
    async def read():
        async with app.state.session_factory() as session:
            return list(await session.scalars(query))

    return asyncio.run(read())


def test_a_trial_is_registered_once_as_a_rollout(client, store):
    run = _original_run(client, store)

    first = _rollout(client, run)
    again = _rollout(client, run)

    assert again["id"] == first["id"]
    assert (first["harness"], first["status"], first["reward"]) == (
        "mini-swe-agent",
        "completed",
        0.0,
    )
    assert first["labels"] == {
        rollouts.LABEL_RUN: run,
        rollouts.LABEL_TRIAL: TRIAL,
        rollouts.LABEL_TASK: "terminal-bench/fix-git",
    }


@pytest.mark.parametrize("other", [TRIAL, "other__abc"], ids=["same trial", "another trial"])
def test_a_registration_that_lands_meanwhile_is_kept(client, store, monkeypatch, other):
    """While the record is read, another request registers a trial of the same run and commits.
    For the same trial its rollout is returned; for another trial that pair is not deleted."""
    run = _original_run(client, store)
    read_trial = rollouts._read_trial
    meanwhile: list[str] = []

    async def racing(gcs, source, trial, name):
        if not meanwhile:
            async with client.app.state.session_factory() as session:
                row = await session.get(Run, UUID(run))
                rival = await rollout_records.register(
                    session,
                    harness="mini-swe-agent",
                    model=START["model"],
                    record_uri="gs://elsewhere/",
                    labels={},
                    created_by="rival@example.com",
                    reward=None,
                )
                row.trial_rollouts = {other: str(rival.id)}
                await session.commit()
                meanwhile.append(str(rival.id))
        return await read_trial(gcs, source, trial, name)

    monkeypatch.setattr(rollouts, "_read_trial", racing)

    registered = _rollout(client, run)

    [row] = _rows(client.app, select(Run).where(Run.id == UUID(run)))
    rows = _rows(client.app, select(Rollout))
    if other == TRIAL:
        assert registered["id"] == meanwhile[0]
        assert len(rows) == 1
    else:
        assert row.trial_rollouts == {other: meanwhile[0], TRIAL: registered["id"]}
        assert len(rows) == 2


def test_a_trial_rollout_is_only_looked_up_by_get(client, store):
    run = _original_run(client, store)

    before = client.get(f"/api/runs/{run}/rollout", params={"trial": TRIAL})
    registered = _rollout(client, run)
    after = client.get(f"/api/runs/{run}/rollout", params={"trial": TRIAL})

    assert before.status_code == 404
    assert after.json()["id"] == registered["id"]


def test_a_trial_without_a_trajectory_cannot_be_forked(client, store):
    run = _original_run(client, store)
    store.objects = {k: v for k, v in store.objects.items() if "trajectory" not in k}

    response = client.post(f"/api/runs/{run}/rollout", params={"trial": TRIAL})

    assert response.status_code == 404


def test_a_fork_submits_one_fork_run_per_idempotency_key(client, store, monkeypatch):
    calls = stub_bench_start(monkeypatch)
    run = _original_run(client, store)
    parent = _rollout(client, run)
    url = f"/api/rollouts/{parent['id']}/forks"

    first = client.post(url, json=FORK, headers={"Idempotency-Key": "k"})
    again = client.post(url, json=FORK, headers={"Idempotency-Key": "k"})

    assert (first.status_code, again.status_code) == (201, 200)
    assert again.json()["id"] == first.json()["id"]
    assert len(calls) == 1
    job = calls[0]
    assert job["agent"] == rollouts.FORK_AGENT
    assert job["task_names"] == ["terminal-bench/fix-git"]
    assert job["n_concurrent_trials"] == 1
    spec = json.loads(job["agent_kwargs"]["fork_spec"])
    assert spec["forked_from"] == {"rollout_id": parent["id"], "part": 0, "step_id": 5}
    assert (
        job["agent_kwargs"]["original"]
        == f"gs://{BUCKET}/runs/ap-original/jobs/ap-original/{TRIAL}/"
    )
    [fork_run] = _rows(client.app, select(Run).where(Run.kind == RunKind.FORK))
    assert fork_run.rollout_id is not None and str(fork_run.rollout_id) == first.json()["id"]


def test_a_fork_runs_on_the_cluster_of_the_account_that_asked_for_it(client, store, monkeypatch):
    """The original run ran in-cluster; the fork goes to the cluster of the requesting account
    (`rollout.created_by`)."""
    calls = stub_bench_start(monkeypatch)
    settings = get_settings()
    monkeypatch.setattr(settings, "execution_clusters", [ExecutionCluster(**PROD_CLUSTER)])
    monkeypatch.setattr(settings, "default_execution_cluster", IN_CLUSTER)

    async def choose_prod():
        async with client.app.state.session_factory() as session:
            user = await session.scalar(select(User).where(User.email == DEMO_USER.email))
            if user is None:
                user = User(email=DEMO_USER.email, name="Demo")
                session.add(user)
            user.cluster = PROD
            await session.commit()

    asyncio.run(choose_prod())
    run = _original_run(client, store)
    parent = _rollout(client, run)

    child = client.post(f"/api/rollouts/{parent['id']}/forks", json=FORK)

    assert child.status_code == 201, child.text
    assert [call["cluster"] for call in calls] == [PROD]
    [fork_run] = _rows(client.app, select(Run).where(Run.kind == RunKind.FORK))
    assert fork_run.cluster == PROD


def test_a_fork_of_a_repo_dataset_trial_filters_by_the_task_id_name(client, store, monkeypatch):
    """task.toml's `[task] name` differs from the name harbor filters by. Submission filters by the
    task id's name, and the rollout's task label keeps `task_name` as is."""
    calls = stub_bench_start(monkeypatch)
    run = _original_run(client, store)
    pr_key = "AA-Factory_aafactory-prototype_17-a1978cb7"
    store.put(
        _object(f"gs://{BUCKET}/runs/ap-original/", "ap-original", f"{TRIAL}/result.json"),
        {
            **_trial_result(TRIAL, 0.0),
            "task_name": f"review-bench/{pr_key}",
            "task_id": {"git_url": "https://g/a", "path": f"datasets/reviewbench/{pr_key}"},
        },
    )
    parent = _rollout(client, run)

    child = client.post(f"/api/rollouts/{parent['id']}/forks", json=FORK)

    assert child.status_code == 201, child.text
    assert calls[0]["task_names"] == [pr_key]
    assert child.json()["labels"][rollouts.LABEL_TASK] == f"review-bench/{pr_key}"


def test_a_fork_of_a_trial_without_a_task_id_is_refused(client, store, monkeypatch):
    calls = stub_bench_start(monkeypatch)
    run = _original_run(client, store)
    parent = _rollout(client, run)
    result = _object(f"gs://{BUCKET}/runs/ap-original/", "ap-original", f"{TRIAL}/result.json")
    store.put(result, {k: v for k, v in _trial_result(TRIAL, 0.0).items() if k != "task_id"})

    response = client.post(f"/api/rollouts/{parent['id']}/forks", json=FORK)

    assert (response.status_code, response.json()["code"]) == (422, "unknown_origin")
    assert calls == []


def test_a_fork_run_joins_the_run_variant_of_the_original(client, store, monkeypatch):
    """Forks follow the original Run group; scores are split by kind and left out of the original
    Run's aggregate."""
    stub_bench_start(monkeypatch)
    run = _original_run(client, store)
    parent = _rollout(client, run)

    client.post(f"/api/rollouts/{parent['id']}/forks", json=FORK, headers={"Idempotency-Key": "v"})

    [original] = _rows(client.app, select(Run).where(Run.id == UUID(run)))
    [fork_run] = _rows(client.app, select(Run).where(Run.kind == RunKind.FORK))
    assert fork_run.variant_id == original.variant_id


INHERITED = {
    "experiment_id": UUID(int=2),
    "agent_id": UUID(int=1),
    "commit_sha": COMMIT_SHA,
    "agent_version": "2.1.0",
    "dataset": "terminal-bench",
    "dataset_version": "2.0",
    "agent_log_level": "debug",
    "harness_selection": RunSelection(prompts=["a"]),
    "config_specs": ["swebench", "agent.step_limit=100"],
    "agent_options": {"reasoning_effort": "low", "max_turns": 0},
    "timeout_multiplier": 2.5,
    "verifier_model": "openrouter/anthropic/claude-opus-5",
}
CHOSEN_BY_THE_FORK = {"run_name", "model", "task_names", "n_concurrent_trials"}
LEFT_DEFAULT = {"tags", "task_set_id", "key_source"}


def _source(runtime: str) -> Run:
    """An original run with a non-default value in every inherited field."""
    return Run(
        run_id="ap-original",
        run_name="original",
        variant=RunVariant(experiment_id=INHERITED["experiment_id"]),
        agent_id=INHERITED["agent_id"],
        registered=Agent(runtime=runtime),
        agent_git_sha=INHERITED["commit_sha"],
        agent_ref=INHERITED["agent_version"],
        benchmark=INHERITED["dataset"],
        subset=INHERITED["dataset_version"],
        agent_log_level=INHERITED["agent_log_level"],
        harness_selection={"prompts": ["a"]},
        config_specs=INHERITED["config_specs"],
        agent_options=INHERITED["agent_options"],
        timeout_multiplier=INHERITED["timeout_multiplier"],
        verifier_model=INHERITED["verifier_model"],
    )


def test_every_run_start_field_is_classified_for_the_fork():
    """Adding a field to `RunStart` means deciding whether forks inherit it; undecided fields
    silently fall back to defaults in forks."""
    groups = [INHERITED.keys(), CHOSEN_BY_THE_FORK, LEFT_DEFAULT]
    assert sum(len(group) for group in groups) == len(set().union(*groups))
    assert set().union(*groups) == RunStart.model_fields.keys()


def test_a_fork_of_a_run_without_a_recorded_multiplier_uses_the_default():
    """Runs submitted before the multiplier column have a null multiplier. A fork cannot carry that
    null, so it runs with the default 1.0."""
    source = _source("pi")
    source.timeout_multiplier = None

    payload = rollouts.fork_run_start(source, model="openrouter/other", task="t")

    assert payload.timeout_multiplier == 1.0


@pytest.mark.parametrize(
    "runtime,absent",
    [
        # Runtimes fetched from a repo take a commit, installed runtimes a version; the other is
        # left empty.
        ("pi", "agent_version"),
        ("mini-swe-agent", "commit_sha"),
    ],
)
def test_a_fork_run_carries_every_inherited_field(runtime, absent):
    payload = rollouts.fork_run_start(
        _source(runtime), model="openrouter/other", task="terminal-bench/fix-git"
    )

    carried = {name: getattr(payload, name) for name in INHERITED}
    assert carried == {**INHERITED, absent: None}
    for name in LEFT_DEFAULT:
        default = RunStart.model_fields[name].get_default(call_default_factory=True)
        assert getattr(payload, name) == default, name
    assert (payload.model, payload.task_names, payload.n_concurrent_trials) == (
        "openrouter/other",
        ["terminal-bench/fix-git"],
        1,
    )


def test_a_run_without_a_registered_agent_cannot_be_forked(client, store, monkeypatch):
    """Runs from a manifest have an empty agent_id when their Agent cannot be found."""
    calls = stub_bench_start(monkeypatch)
    run = _original_run(client, store, agent_id=None)
    parent = _rollout(client, run)

    response = client.post(f"/api/rollouts/{parent['id']}/forks", json=FORK)

    assert (response.status_code, response.json()["code"]) == (422, "agent_missing")
    assert calls == []


def test_a_fork_is_refused_once_the_agent_is_archived_in_the_experiment(client, store, monkeypatch):
    """Forks pass the submission check too; they do not run through a link archived in the
    original run's experiment."""
    calls = stub_bench_start(monkeypatch)
    run = _original_run(client, store)
    parent = _rollout(client, run)
    original = client.get(f"/api/runs/{run}").json()
    _archive(client.app, original["experiment_id"], original["agent_id"])

    response = client.post(f"/api/rollouts/{parent['id']}/forks", json=FORK)

    assert response.status_code == 422
    assert response.json()["message"] == runs_service.ARCHIVED_AGENT
    assert calls == []


def test_a_long_original_run_name_is_cut_to_fit_the_fork_run_name(client, store, monkeypatch):
    stub_bench_start(monkeypatch)
    run = _original_run(client, store, run_name="x" * 300)
    parent = _rollout(client, run)

    response = client.post(f"/api/rollouts/{parent['id']}/forks", json=FORK)

    assert response.status_code == 201
    [fork_run] = _rows(client.app, select(Run).where(Run.kind == RunKind.FORK))
    assert fork_run.run_name == ("fork of " + "x" * 300)[:300]


def test_a_model_override_reaches_the_fork_agent_as_the_harbor_model_name(
    client, store, monkeypatch
):
    calls = stub_bench_start(monkeypatch)
    run = _original_run(client, store)
    parent = _rollout(client, run)

    created = client.post(
        f"/api/rollouts/{parent['id']}/forks",
        json={**FORK, "overrides": {"model": START["model"]}},
    )

    assert created.status_code == 201
    assert created.json()["edit_kind"] == "override_model"
    spec = json.loads(calls[0]["agent_kwargs"]["fork_spec"])
    assert spec["overrides"]["model"] == calls[0]["model"]


def _terminus_original_run(client, store) -> str:
    """A finished run with one trial that ran on terminus-2, a runtime that takes model limits as
    kwargs."""
    agent = builtin_agent(client, "terminus-2")
    return _original_run(client, store, agent_id=UUID(agent["id"]), agent_git_sha=None)


def test_a_model_override_carries_the_new_models_limits_to_the_fork_agent(
    client, store, monkeypatch
):
    """The original trial's harness settings hold the original model's limits. A fork that changed
    the model must get the new model's limits to run with its window."""
    calls = stub_bench_start(monkeypatch)
    parent = _rollout(client, _terminus_original_run(client, store))

    created = client.post(
        f"/api/rollouts/{parent['id']}/forks",
        json={**FORK, "overrides": {"model": START["model"]}},
    )

    assert created.status_code == 201, created.text
    model_kwargs = json.loads(calls[0]["agent_kwargs"]["model_kwargs"])
    # START's model gets the 1048576 window from the OpenRouter list.
    assert model_kwargs == {"model_info": {"max_input_tokens": 1048576}}


def test_a_fork_that_keeps_the_model_keeps_the_original_harness_settings(
    client, store, monkeypatch
):
    """A fork that kept the model must continue with the same settings as the original trial."""
    calls = stub_bench_start(monkeypatch)
    parent = _rollout(client, _terminus_original_run(client, store))

    created = client.post(f"/api/rollouts/{parent['id']}/forks", json=FORK)

    assert created.status_code == 201, created.text
    assert "model_kwargs" not in calls[0]["agent_kwargs"]


def test_a_fork_needs_room_for_its_trial_and_its_runner(small_capacity, client, store, monkeypatch):
    """A fork run also uses one trial pod and one runner pod. Without room it is rejected with the
    reason and no rollout is left."""
    calls = stub_bench_start(monkeypatch)
    run = _original_run(client, store)
    parent = _rollout(client, run)
    insert_run(client.app, run_id="ap-running", status=RunStatus.RUNNING, n_concurrent_trials=8)
    # Under a cap of 10, a running run uses 9 slots (8 trials, 1 runner), so the one left cannot
    # start a fork.

    response = client.post(f"/api/rollouts/{parent['id']}/forks", json=FORK)

    assert response.status_code == 422
    assert response.json()["code"] == "over_capacity"
    assert calls == []
    assert client.get(f"/api/rollouts/{parent['id']}/forks").json() == []


def test_strict_is_refused_for_a_harness_that_cannot_compare(client, store, monkeypatch):
    stub_bench_start(monkeypatch)
    run = _original_run(client, store)
    store.put(
        _object(
            f"gs://{BUCKET}/runs/ap-original/", "ap-original", f"{TRIAL}/agent/trajectory.json"
        ),
        {**TRAJECTORY, "agent": {**TRAJECTORY["agent"], "name": "terminus-2"}},
    )
    parent = _rollout(client, run)

    response = client.post(
        f"/api/rollouts/{parent['id']}/forks", json={**FORK, "replay": {"strict": True}}
    )

    assert response.status_code == 422
    assert response.json()["code"] == "strict_unsupported"


def test_a_finished_fork_run_fills_its_rollout(client, store, monkeypatch):
    stub_bench_start(monkeypatch)
    run = _original_run(client, store)
    parent = _rollout(client, run)
    child = client.post(f"/api/rollouts/{parent['id']}/forks", json=FORK).json()
    fork_run = _fork_run(client.app)
    fork_trial = "fix-git__Zx9Yw8v"
    store.put(_object(fork_run.source_uri, fork_run.run_id, "result.json"), _job_result(fork_trial))
    store.put(
        _object(fork_run.source_uri, fork_run.run_id, f"{fork_trial}/result.json"),
        _trial_result(fork_trial, 1.0),
    )
    record = {"replay": {"status": "diverged", "mismatches": [{"step_id": 3}]}, "error": None}
    store.put(_object(fork_run.source_uri, fork_run.run_id, f"{fork_trial}/fork.json"), record)

    async def finish_and_sync(status):
        async with client.app.state.session_factory() as session:
            row = await session.get(Run, fork_run.id)
            row.status = status
            await session.commit()
        async with store.client() as gcs:
            await rollouts.sync_forks_once(client.app.state.session_factory, gcs=gcs)

    asyncio.run(finish_and_sync(RunStatus.RUNNING))
    running = client.get(f"/api/rollouts/{child['id']}").json()
    asyncio.run(finish_and_sync(RunStatus.COMPLETED))
    done = client.get(f"/api/rollouts/{child['id']}").json()

    assert running["status"] == "running"
    assert done["status"] == "completed"
    assert (done["reward"], done["replay"]["status"], done["replay"]["mismatch_count"]) == (
        1.0,
        "diverged",
        1,
    )
    assert done["labels"][rollouts.LABEL_TRIAL] == fork_trial
    [settled] = _rows(client.app, select(Run).where(Run.id == fork_run.id))
    # Forking again from that trial uses this rollout.
    assert settled.trial_rollouts == {fork_trial: child["id"]}


def test_a_fork_trial_registered_before_the_sync_is_its_fork_and_still_settles(
    client, store, monkeypatch
):
    """Opening a finished fork run's trial before the periodic job does not create a new rollout."""
    stub_bench_start(monkeypatch)
    run = _original_run(client, store)
    parent = _rollout(client, run)
    child = client.post(f"/api/rollouts/{parent['id']}/forks", json=FORK).json()
    fork_run = _fork_run(client.app)
    fork_trial = "fix-git__Zx9Yw8v"
    store.put(_object(fork_run.source_uri, fork_run.run_id, "result.json"), _job_result(fork_trial))
    store.put(
        _object(fork_run.source_uri, fork_run.run_id, f"{fork_trial}/result.json"),
        _trial_result(fork_trial, 1.0),
    )
    store.put(
        _object(fork_run.source_uri, fork_run.run_id, f"{fork_trial}/fork.json"),
        {"replay": {"status": "matched", "mismatches": []}, "error": None},
    )

    async def finish():
        async with client.app.state.session_factory() as session:
            row = await session.get(Run, fork_run.id)
            row.status = RunStatus.COMPLETED
            await session.commit()

    async def sync():
        async with store.client() as gcs:
            await rollouts.sync_forks_once(client.app.state.session_factory, gcs=gcs)

    asyncio.run(finish())
    found = client.get(f"/api/runs/{fork_run.id}/rollout", params={"trial": fork_trial})
    opened = client.post(f"/api/runs/{fork_run.id}/rollout", params={"trial": fork_trial})
    asyncio.run(sync())

    assert found.json()["id"] == opened.json()["id"] == child["id"]
    assert client.get(f"/api/rollouts/{child['id']}").json()["status"] == "completed"
    assert len(_rows(client.app, select(Rollout))) == 2


def test_a_run_without_a_record_location_has_no_trial_to_register(client, store):
    run = _original_run(client, store, source_uri=None)

    response = client.post(f"/api/runs/{run}/rollout", params={"trial": TRIAL})

    assert response.status_code == 404


@pytest.mark.parametrize(
    ("status", "exception", "failure"),
    [
        (
            RunStatus.COMPLETED,
            {"exception_type": "AgentTimeoutError", "exception_message": "timed out after 900s"},
            {"kind": "timeout", "message": "AgentTimeoutError: timed out after 900s"},
        ),
        (
            RunStatus.COMPLETED,
            {"exception_type": "RewardFileNotFoundError", "exception_message": "no reward"},
            {"kind": "verifier", "message": "RewardFileNotFoundError: no reward"},
        ),
        (RunStatus.STOPPED, None, {"kind": "run", "message": "The run ended as stopped"}),
    ],
    ids=["agent timeout", "verifier", "stopped run"],
)
def test_a_fork_that_ended_after_its_replay_without_finishing_fails_its_rollout(
    client, store, monkeypatch, status, exception, failure
):
    """The fork record is written right after replay and knows nothing of harness timeouts, grading
    failures or stops. harbor swallows a timeout and moves on to grading, so the score remains but
    the rollout is failed with the reason."""
    stub_bench_start(monkeypatch)
    run = _original_run(client, store)
    parent = _rollout(client, run)
    child = client.post(f"/api/rollouts/{parent['id']}/forks", json=FORK).json()
    fork_run = _fork_run(client.app)
    fork_trial = "fix-git__Zx9Yw8v"
    store.put(_object(fork_run.source_uri, fork_run.run_id, "result.json"), _job_result(fork_trial))
    store.put(
        _object(fork_run.source_uri, fork_run.run_id, f"{fork_trial}/result.json"),
        {**_trial_result(fork_trial, 1.0), "exception_info": exception},
    )
    store.put(
        _object(fork_run.source_uri, fork_run.run_id, f"{fork_trial}/fork.json"),
        {"replay": {"status": "matched", "mismatches": []}, "error": None},
    )

    async def finish_and_sync():
        async with client.app.state.session_factory() as session:
            row = await session.get(Run, fork_run.id)
            row.status = status
            await session.commit()
        async with store.client() as gcs:
            await rollouts.sync_forks_once(client.app.state.session_factory, gcs=gcs)

    asyncio.run(finish_and_sync())

    done = client.get(f"/api/rollouts/{child['id']}").json()
    assert (done["status"], done["failure"], done["reward"]) == ("failed", failure, 1.0)


DIGEST_A = "sha256:" + "a" * 64
DIGEST_B = "sha256:" + "b" * 64


def _start_environment(trial: str, verifier_digest: str, runner: str) -> dict:
    """A record written with the environment keys harbor builds (`<task>__<random>__env`,
    `...__verifier__<key>`)."""
    return {
        "environments": {
            f"{trial}__env": {"image": "task:1", "digest": DIGEST_A},
            f"{trial}__verifier__main": {"image": "verifier:1", "digest": verifier_digest},
        },
        "agent": {"kind": "runner_image", "ref": runner, "reason": None},
    }


@pytest.mark.parametrize("original_recorded", [True, False], ids=["recorded", "before #353"])
def test_a_settled_fork_carries_its_template_differences(
    client, store, monkeypatch, original_recorded
):
    """Compare the original and fork start environment records after the trial ends. The grading
    environment appears only after the agent ends, so it shows only then. Roles are matched even
    when the random part of trial names differs."""
    stub_bench_start(monkeypatch)
    run = _original_run(client, store)
    if original_recorded:
        store.put(
            _object(
                f"gs://{BUCKET}/runs/ap-original/", "ap-original", f"{TRIAL}/start-environment.json"
            ),
            _start_environment(TRIAL, DIGEST_A, "harbor-runner:abc"),
        )
    parent = _rollout(client, run)
    child = client.post(f"/api/rollouts/{parent['id']}/forks", json=FORK).json()
    fork_run = _fork_run(client.app)
    fork_trial = "fix-git__Zx9Yw8v"
    store.put(_object(fork_run.source_uri, fork_run.run_id, "result.json"), _job_result(fork_trial))
    store.put(
        _object(fork_run.source_uri, fork_run.run_id, f"{fork_trial}/result.json"),
        _trial_result(fork_trial, 1.0),
    )
    harness = {"kind": "runner_image", "ref": "harbor-runner:def"}
    store.put(
        _object(fork_run.source_uri, fork_run.run_id, f"{fork_trial}/fork.json"),
        {
            "replay": {"status": "matched", "mismatches": []},
            "error": None,
            "harness": {"name": "terminus-2", "ref": harness},
        },
    )
    store.put(
        _object(fork_run.source_uri, fork_run.run_id, f"{fork_trial}/start-environment.json"),
        _start_environment(fork_trial, DIGEST_B, "fork-agent-runner"),
    )

    async def finish_and_sync():
        async with client.app.state.session_factory() as session:
            row = await session.get(Run, fork_run.id)
            row.status = RunStatus.COMPLETED
            await session.commit()
        async with store.client() as gcs:
            await rollouts.sync_forks_once(client.app.state.session_factory, gcs=gcs)

    asyncio.run(finish_and_sync())

    done = client.get(f"/api/rollouts/{child['id']}").json()
    if not original_recorded:
        assert done["template_differences"] is None
        return
    assert done["template_differences"] == [
        {"item": "image:verifier__main", "original": DIGEST_A, "fork": DIGEST_B},
        {
            "item": "harness",
            "original": "runner_image harbor-runner:abc",
            "fork": "runner_image harbor-runner:def",
        },
    ]


def _verifier_key(trial: str, key: str) -> str:
    """Build the grading environment key by the same rule as harbor 0.25.0
    `Trial._separate_verifier_session_id`."""
    raw = f"{trial}__verifier__{key}"
    safe = "".join(c if c.isalnum() or c in "-._" else "_" for c in raw)
    if len(safe) <= 63:
        return safe
    suffix = f"__{hashlib.sha1(safe.encode()).hexdigest()[:8]}"
    return f"{safe[: 63 - len(suffix)].rstrip('-._')}{suffix}"


@pytest.mark.parametrize(
    ("task", "key"),
    [
        ("vmax$fix-git", "default"),
        ("a-task-name-long-enough-that-harbor-cuts-the-trial-name-itself", "default"),
    ],
    ids=["character harbor replaces", "cut inside the trial name"],
)
def test_template_roles_follow_how_harbor_names_verifier_environments(task, key):
    """The same grading environment matches as the same role even with different trial names, so
    no difference shows."""

    def record(trial: str) -> dict:
        return {
            "environments": {
                f"{trial}__env": {"digest": DIGEST_A},
                _verifier_key(trial, key): {"digest": DIGEST_A},
            }
        }

    original_trial, fork_trial = f"{task}__aB3dE5f", f"{task}__xY7zQ1w"

    differences = rollouts.template_differences(
        record(original_trial),
        record(fork_trial),
        original_trial=original_trial,
        fork_trial=fork_trial,
        original_harness={"kind": "package", "ref": "2.4.6"},
        fork_harness={"kind": "package", "ref": "2.4.6"},
    )

    assert differences == []


def test_template_roles_match_harbor_keys_and_hashed_verifier_keys():
    original = {
        "environments": {
            "fix-git__aB3dE5f__env": {"digest": DIGEST_A},
            "fix-git__aB3dE5f__verifier__a-long-verifier-key-that-harbor-cut__1a2b3c4d": {
                "digest": DIGEST_A
            },
        },
        "agent": {"kind": "package", "ref": "2.4.6"},
    }
    forked = {
        "environments": {
            "fix-git__xY7zQ1w__env": {"digest": DIGEST_A},
            "fix-git__xY7zQ1w__verifier__a-long-verifier-key-that-harbor-cut__9f8e7d6c": {
                "digest": DIGEST_A
            },
        }
    }

    same = rollouts.template_differences(
        original,
        forked,
        original_trial="fix-git__aB3dE5f",
        fork_trial="fix-git__xY7zQ1w",
        original_harness={"kind": "package", "ref": "2.4.6"},
        fork_harness={"kind": "package", "ref": "2.4.6"},
    )
    unrecorded = rollouts.template_differences(
        original,
        {},
        original_trial="fix-git__aB3dE5f",
        fork_trial="fix-git__xY7zQ1w",
        original_harness={"kind": "package", "ref": "2.4.6"},
        fork_harness=None,
    )

    assert same == []
    assert [(d.item, d.fork) for d in unrecorded] == [
        ("image:env", None),
        ("image:verifier", None),
        ("harness", None),
    ]


@pytest.mark.parametrize("parent_is_a_fork", [True, False], ids=["fork parent", "original parent"])
def test_the_parent_harness_ref_comes_from_its_fork_record_when_it_is_a_fork(
    store, parent_is_a_fork
):
    """A rollout continued by a fork has the fork agent's version (empty) in its start environment
    record; the real version is in that rollout's fork record."""
    trial_dir = "runs/r/jobs/r/fix-git__aB3dE5f/"
    start_environment = {"agent": {"kind": "package", "ref": None, "reason": "모름"}}
    if parent_is_a_fork:
        store.put(
            f"{trial_dir}fork.json",
            {"harness": {"name": "mini-swe-agent", "ref": {"kind": "package", "ref": "2.4.6"}}},
        )

    async def read():
        async with store.client() as gcs:
            return await rollouts._harness_ref(gcs, f"gs://{BUCKET}/{trial_dir}", start_environment)

    want = {"kind": "package", "ref": "2.4.6"} if parent_is_a_fork else start_environment["agent"]
    assert asyncio.run(read()) == want


@pytest.mark.parametrize(
    "fork_record", ["[1]", '{"harness": "x"}'], ids=["not an object", "harness not an object"]
)
def test_a_parent_fork_record_that_is_not_an_object_reads_as_no_record(store, fork_record):
    """A fork record that is JSON but not an object, or whose `harness` field is malformed, counts
    as missing like a broken record, and the start environment record's version is used."""
    trial_dir = "runs/r/jobs/r/fix-git__aB3dE5f/"
    start_environment = {"agent": {"kind": "package", "ref": "2.4.6", "reason": None}}
    store.put(f"{trial_dir}fork.json", fork_record)

    async def read():
        async with store.client() as gcs:
            return await rollouts._harness_ref(gcs, f"gs://{BUCKET}/{trial_dir}", start_environment)

    assert asyncio.run(read()) == start_environment["agent"]


@pytest.mark.parametrize(
    "other",
    [
        {"replay": {"mismatches": 3}},
        {"error": {"kind": "infra", "message": "a\x00b"}},
        {"replay": {"mismatches": [{"actual": float("nan")}]}},
    ],
    ids=["mismatches number", "message with nul", "mismatch not a number"],
)
def test_a_parent_fork_record_with_another_field_wrong_still_gives_its_harness_ref(store, other):
    """The version is read only from the `harness` field; the fork agent also reads the original
    rollout's harness from it."""
    trial_dir = "runs/r/jobs/r/fix-git__aB3dE5f/"
    ref = {"kind": "package", "ref": "2.4.6"}
    store.put(f"{trial_dir}fork.json", {**other, "harness": {"name": "mini-swe-agent", "ref": ref}})

    async def read():
        async with store.client() as gcs:
            return await rollouts._harness_ref(
                gcs, f"gs://{BUCKET}/{trial_dir}", {"agent": {"kind": "package", "ref": None}}
            )

    assert asyncio.run(read()) == ref


def test_a_fork_run_that_never_ran_a_trial_fails_its_rollout(client, store, monkeypatch):
    stub_bench_start(monkeypatch)
    run = _original_run(client, store)
    parent = _rollout(client, run)
    child = client.post(f"/api/rollouts/{parent['id']}/forks", json=FORK).json()
    fork_run = _fork_run(client.app)

    async def fail_and_sync():
        async with client.app.state.session_factory() as session:
            row = await session.get(Run, fork_run.id)
            row.status = RunStatus.FAILED
            await session.commit()
        async with store.client() as gcs:
            await rollouts.sync_forks_once(client.app.state.session_factory, gcs=gcs)

    asyncio.run(fail_and_sync())

    got = client.get(f"/api/rollouts/{child['id']}").json()
    assert got["status"] == "failed"
    assert got["failure"] == {"kind": "run", "message": "The run ended as failed"}
    [rollout] = _rows(client.app, select(Rollout).where(Rollout.id == fork_run.rollout_id))
    assert rollout.status is RolloutStatus.FAILED


def test_a_fork_whose_run_was_deleted_before_it_finished_fails(client, store, monkeypatch):
    """Deleting a run does not know about rollouts; the cleanup cycle fails rollouts left without a
    run. Otherwise the screen would see a queued fork and ask again forever."""
    stub_bench_start(monkeypatch)
    stub_bench_purge(monkeypatch)
    run = _original_run(client, store)
    parent = _rollout(client, run)
    child = client.post(f"/api/rollouts/{parent['id']}/forks", json=FORK).json()
    fork_run = _fork_run(client.app)

    assert client.delete(f"/api/runs/{fork_run.id}").status_code == 204

    async def sync():
        async with store.client() as gcs:
            await rollouts.sync_forks_once(client.app.state.session_factory, gcs=gcs)

    asyncio.run(sync())

    got = client.get(f"/api/rollouts/{child['id']}").json()
    assert got["status"] == "failed"
    assert got["failure"] == {"kind": "run", "message": rollouts.RUN_DELETED}
    assert client.get(f"/api/rollouts/{parent['id']}").json()["status"] == "completed"


@pytest.mark.parametrize("model", ["", "m" * 201], ids=["empty", "too long"])
def test_a_model_override_must_fit_the_rollout_column(client, store, monkeypatch, model):
    """An empty string means unchanged yet would count as a model change, and one longer than the
    column causes a 500 in the DB."""
    stub_bench_start(monkeypatch)
    run = _original_run(client, store)
    parent = _rollout(client, run)

    response = client.post(
        f"/api/rollouts/{parent['id']}/forks", json=FORK | {"overrides": {"model": model}}
    )

    assert response.status_code == 422


@pytest.mark.parametrize(
    ("broken", "fork_record"),
    [("result.json", "{"), ("fork.json", "{"), ("fork.json", "[1]"), ("fork.json", "[]")],
    ids=["result.json", "fork.json", "fork.json not an object", "fork.json empty list"],
)
def test_a_fork_run_with_a_broken_record_settles_once_as_failed(
    client, store, monkeypatch, broken, fork_record
):
    """A broken file stays broken on rereads, so it is finalized as failed and the periodic job
    does not pick it again.

    A fork record that is JSON but not an object is broken too.
    """
    stub_bench_start(monkeypatch)
    run = _original_run(client, store)
    parent = _rollout(client, run)
    child = client.post(f"/api/rollouts/{parent['id']}/forks", json=FORK).json()
    fork_run = _fork_run(client.app)
    fork_trial = "fix-git__Zx9Yw8v"
    job = _object(fork_run.source_uri, fork_run.run_id, "result.json")
    store.put(job, "{" if broken == "result.json" else json.dumps(_job_result(fork_trial)))
    store.put(
        _object(fork_run.source_uri, fork_run.run_id, f"{fork_trial}/result.json"),
        _trial_result(fork_trial, 1.0),
    )
    store.put(_object(fork_run.source_uri, fork_run.run_id, f"{fork_trial}/fork.json"), fork_record)

    async def finish_and_sync():
        async with client.app.state.session_factory() as session:
            row = await session.get(Run, fork_run.id)
            row.status = RunStatus.COMPLETED
            await session.commit()
        async with store.client() as gcs:
            await rollouts.sync_forks_once(client.app.state.session_factory, gcs=gcs)

    asyncio.run(finish_and_sync())

    assert client.get(f"/api/rollouts/{child['id']}").json()["status"] == "failed"
    [settled] = _rows(client.app, select(Run).where(Run.id == fork_run.id))
    assert settled.trial_rollouts is not None


FORK_TRIAL = "fix-git__Zx9Yw8v"
GOOD_RECORD = {
    "replay": {"status": "matched", "mismatches": []},
    "error": None,
    "harness": {"name": "terminus-2", "ref": {"kind": "runner_image", "ref": "harbor-runner:def"}},
}
GOOD_ORIGINAL = _start_environment(TRIAL, DIGEST_A, "harbor-runner:abc")
GOOD_FORKED = _start_environment(FORK_TRIAL, DIGEST_B, "fork-agent-runner")
# Without a fork record there is no fork side to compare the harness version with.
COMPARED = [
    {"item": "image:verifier__main", "original": DIGEST_A, "fork": DIGEST_B},
    {"item": "harness", "original": "runner_image harbor-runner:abc", "fork": None},
]
COMPARED_WITH_NOTHING = [
    {"item": "image:env", "original": DIGEST_A, "fork": None},
    {"item": "image:verifier__main", "original": DIGEST_A, "fork": None},
    {
        "item": "harness",
        "original": "runner_image harbor-runner:abc",
        "fork": "runner_image harbor-runner:def",
    },
]
COMPARED_IN_FULL = [
    {"item": "image:verifier__main", "original": DIGEST_A, "fork": DIGEST_B},
    {
        "item": "harness",
        "original": "runner_image harbor-runner:abc",
        "fork": "runner_image harbor-runner:def",
    },
]
COMPARED_WITHOUT_AGENT = [
    {"item": "image:verifier__main", "original": DIGEST_A, "fork": DIGEST_B},
    {"item": "harness", "original": None, "fork": "runner_image harbor-runner:def"},
]
WRONG_SHAPES = {
    # A wrong fork record is failed like an unreadable one.
    "fork.json harness text": ({"harness": "x"}, {}, {}, "failed", COMPARED),
    "fork.json harness list": ({"harness": [1]}, {}, {}, "failed", COMPARED),
    "fork.json harness ref text": ({"harness": {"ref": "x"}}, {}, {}, "failed", COMPARED),
    "fork.json ref without kind": ({"harness": {"ref": {"ref": "x"}}}, {}, {}, "failed", COMPARED),
    "fork.json replay text": ({"replay": "x"}, {}, {}, "failed", COMPARED),
    "fork.json mismatches number": ({"replay": {"mismatches": 3}}, {}, {}, "failed", COMPARED),
    "fork.json mismatches zero": ({"replay": {"mismatches": 0}}, {}, {}, "failed", COMPARED),
    "fork.json mismatches false": ({"replay": {"mismatches": False}}, {}, {}, "failed", COMPARED),
    "fork.json mismatch number": (
        {"replay": {"status": "matched", "mismatches": [1]}},
        {},
        {},
        "failed",
        COMPARED,
    ),
    "fork.json status number": ({"replay": {"status": 1}}, {}, {}, "failed", COMPARED),
    "fork.json error text": ({"error": "x"}, {}, {}, "failed", COMPARED),
    "fork.json error kind number": ({"error": {"kind": 1}}, {}, {}, "failed", COMPARED),
    "fork.json error without message": ({"error": {"kind": "infra"}}, {}, {}, "failed", COMPARED),
    "fork.json replay empty list": ({"replay": []}, {}, {}, "failed", COMPARED),
    # A number with more digits than Python's int conversion limit raises `ValueError`, not
    # `JSONDecodeError`.
    "fork.json status huge number": (
        '{"replay": {"status": ' + "1" * 5000 + "}}",
        {},
        {},
        "failed",
        COMPARED,
    ),
    "fork.json harness ref number": (
        {"harness": {"ref": {"kind": "package", "ref": 123}}},
        {},
        {},
        "failed",
        COMPARED,
    ),
    # Postgres text and jsonb cannot hold NUL characters.
    "fork.json message with nul": (
        {"error": {"kind": "infra", "message": "a\x00b"}},
        {},
        {},
        "failed",
        COMPARED,
    ),
    "fork.json message with lone surrogate": (
        '{"error": {"kind": "infra", "message": "\\ud800"}}',
        {},
        {},
        "failed",
        COMPARED,
    ),
    "fork.json mismatch with nul": (
        {"replay": {"status": "diverged", "mismatches": [{"tool_call_id": "a\x00b"}]}},
        {},
        {},
        "failed",
        COMPARED,
    ),
    "fork.json mismatch too large": (
        '{"replay": {"status": "diverged", "mismatches": [{"actual": 1e400}]}}',
        {},
        {},
        "failed",
        COMPARED,
    ),
    # jsonb cannot hold non-standard numbers like `NaN`.
    "fork.json mismatch not a number": (
        '{"replay": {"status": "diverged", "mismatches": [{"actual": NaN}]}}',
        {},
        {},
        "failed",
        COMPARED,
    ),
    # Values nested past Python's recursion limit cannot be read, raising `RecursionError`.
    "fork.json nested too deep": (
        '{"x": ' + "[" * 100_000 + "]" * 100_000 + "}",
        {},
        {},
        "failed",
        COMPARED,
    ),
    # The rollout's `replay_status` and `failure_kind` columns are 20 characters; Postgres rejects
    # longer text.
    "fork.json status too long": ({"replay": {"status": "s" * 21}}, {}, {}, "failed", COMPARED),
    "fork.json error kind too long": (
        {"error": {"kind": "k" * 21, "message": None}},
        {},
        {},
        "failed",
        COMPARED,
    ),
    # A wrong original start environment record is not compared, as if it were missing.
    "original start environment list": ({}, [1], {}, "completed", None),
    "original environments list": ({}, {"environments": [1]}, {}, "completed", None),
    "original environments empty list": ({}, {"environments": []}, {}, "completed", None),
    # When only the original trial's `agent` is wrong, its version counts as unknown and
    # environments are still compared.
    "original agent text": ({}, {"agent": "x"}, {}, "completed", COMPARED_WITHOUT_AGENT),
    "original agent without kind": (
        {},
        {"agent": {"ref": "x"}},
        {},
        "completed",
        COMPARED_WITHOUT_AGENT,
    ),
    # The fork trial's `agent` is not read; the harness version comes from the fork record.
    "fork agent text": ({}, {}, {"agent": "x"}, "completed", COMPARED_IN_FULL),
    # A wrong one from the fork trial is compared as an empty record, as if missing.
    "fork start environment list": ({}, {}, [1], "completed", COMPARED_WITH_NOTHING),
    "fork environment entry text": (
        {},
        {},
        {"environments": {f"{FORK_TRIAL}__env": "x"}},
        "completed",
        COMPARED_WITH_NOTHING,
    ),
    "fork digest with nul": (
        {},
        {},
        {"environments": {f"{FORK_TRIAL}__env": {"digest": "a\x00b"}}},
        "completed",
        COMPARED_WITH_NOTHING,
    ),
    "fork environment key with nul": (
        {},
        {},
        {"environments": {"a\x00b": {"digest": DIGEST_B}}},
        "completed",
        COMPARED_WITH_NOTHING,
    ),
    "fork digest number": (
        {},
        {},
        {"environments": {f"{FORK_TRIAL}__env": {"digest": 1}}},
        "completed",
        COMPARED_WITH_NOTHING,
    ),
}


def _changed(good: dict, change: dict | list | str) -> str:
    """The text of `good` with a field replaced by `change`; a list or text replaces the whole
    record."""
    if isinstance(change, str):
        return change
    return json.dumps(change if isinstance(change, list) else {**good, **change})


@pytest.mark.parametrize(
    ("record", "original", "forked", "status", "differences"),
    list(WRONG_SHAPES.values()),
    ids=list(WRONG_SHAPES),
)
def test_a_record_of_the_wrong_shape_settles_the_fork_once(
    client, store, monkeypatch, record, original, forked, status, differences
):
    """A record with a malformed field stays malformed on rereads. An exception while writing the
    result would make the periodic job pick this run again forever, so finalize at once."""
    stub_bench_start(monkeypatch)
    run = _original_run(client, store)
    original_object = f"{TRIAL}/start-environment.json"
    store.put(
        _object(f"gs://{BUCKET}/runs/ap-original/", "ap-original", original_object),
        _changed(GOOD_ORIGINAL, original),
    )
    parent = _rollout(client, run)
    child = client.post(f"/api/rollouts/{parent['id']}/forks", json=FORK).json()
    fork_run = _fork_run(client.app)

    def trial_object(name: str) -> str:
        return _object(fork_run.source_uri, fork_run.run_id, f"{FORK_TRIAL}/{name}")

    store.put(_object(fork_run.source_uri, fork_run.run_id, "result.json"), _job_result(FORK_TRIAL))
    store.put(trial_object("result.json"), _trial_result(FORK_TRIAL, 1.0))
    store.put(trial_object("fork.json"), _changed(GOOD_RECORD, record))
    store.put(trial_object("start-environment.json"), _changed(GOOD_FORKED, forked))

    async def finish_and_sync():
        async with client.app.state.session_factory() as session:
            row = await session.get(Run, fork_run.id)
            row.status = RunStatus.COMPLETED
            await session.commit()
        async with store.client() as gcs:
            await rollouts.sync_forks_once(client.app.state.session_factory, gcs=gcs)

    asyncio.run(finish_and_sync())

    [settled] = _rows(client.app, select(Run).where(Run.id == fork_run.id))
    assert settled.trial_rollouts is not None
    done = client.get(f"/api/rollouts/{child['id']}").json()
    assert done["status"] == status
    assert done["template_differences"] == differences


@pytest.mark.parametrize(
    ("trajectory", "status", "code"),
    [(None, 404, "not_found"), ("{", 422, "record_unreadable")],
    ids=["missing", "not json"],
)
def test_a_step_of_a_missing_or_broken_record_is_a_client_error(
    client, store, trajectory, status, code
):
    """With 5xx the screen would keep retrying the same read."""
    run = _original_run(client, store)
    parent = _rollout(client, run)
    name = _object(
        f"gs://{BUCKET}/runs/ap-original/", "ap-original", f"{TRIAL}/agent/trajectory.json"
    )
    if trajectory is None:
        del store.objects[name]
    else:
        store.put(name, trajectory)

    response = client.get(f"/api/rollouts/{parent['id']}/steps/0/5")

    assert (response.status_code, response.json()["code"]) == (status, code)


def test_forks_are_found_by_edit_kind(client, store, monkeypatch):
    stub_bench_start(monkeypatch)
    run = _original_run(client, store)
    parent = _rollout(client, run)
    appended = client.post(
        f"/api/rollouts/{parent['id']}/forks",
        json={**FORK, "edits": [{"type": "append_user_message", "content": "go on"}]},
    ).json()
    client.post(f"/api/rollouts/{parent['id']}/forks", json=FORK)

    scoped = {"edit_kind": "append_user_message", "forked_from": parent["id"]}
    found = client.get("/api/rollouts", params=scoped).json()
    # Only admins see the full list asked without an original rollout.
    assert client.get("/api/rollouts", params={"edit_kind": "x"}).status_code == 403

    assert [r["id"] for r in found] == [appended["id"]]
    assert len(client.get(f"/api/rollouts/{parent['id']}/forks").json()) == 2


def test_a_fork_run_is_listed_with_its_kind(client, store, monkeypatch):
    stub_bench_start(monkeypatch)
    run = _original_run(client, store)
    parent = _rollout(client, run)
    child = client.post(f"/api/rollouts/{parent['id']}/forks", json=FORK).json()

    listed = {r["id"]: r for r in client.get("/api/runs").json()}

    assert listed[run]["kind"] == "benchmark"
    [fork_run] = [r for r in listed.values() if r["kind"] == "fork"]
    assert fork_run["rollout_id"] == child["id"]


REGISTRY_SEEN: list = []


def _restricted_app(store, registry_handler):
    app = _submit_app(registry_handler=registry_handler)

    async def gcs():
        async with store.client() as client:
            yield client

    app.dependency_overrides[get_gcs_client] = gcs
    return app


@pytest.fixture
def restricted_client(store, monkeypatch):
    """The original trial's task is in a package version that blocks agent step network."""
    REGISTRY_SEEN.clear()
    handler = _deepswe_registry(task="terminal-bench/fix-git", seen=REGISTRY_SEEN)
    with TestClient(_restricted_app(store, handler)) as client:
        yield client


RESTRICTED_RUN = {"benchmark": "datacurve/deep-swe-1-1", "subset": "sha256:5e1f"}


@pytest.mark.usefixtures("gateway_host")
def test_a_fork_of_a_restricted_task_opens_the_gateway_like_a_run(
    restricted_client, store, monkeypatch
):
    """Forks pass the same `_resolve_target`; without opening it the fork agent cannot reach the
    model."""
    calls = stub_bench_start(monkeypatch)
    store_api_key(restricted_client.app, "litellm", base_url="https://gateway.invalid")
    run = _original_run(restricted_client, store, model="litellm/solar-pro4", **RESTRICTED_RUN)
    parent = _rollout(restricted_client, run)

    created = restricted_client.post(f"/api/rollouts/{parent['id']}/forks", json=FORK)

    assert created.status_code == 201, created.text
    assert (calls[0]["model_host"], calls[0]["model_host_ips"]) == ("gateway.invalid", [GATEWAY_IP])


@pytest.mark.usefixtures("gateway_host")
def test_a_fork_of_a_restricted_task_refuses_a_key_at_the_official_api(
    restricted_client, store, monkeypatch
):
    """Same path as runs; the original run's openrouter key is an official address, so nothing is
    opened."""
    calls = stub_bench_start(monkeypatch)
    run = _original_run(restricted_client, store, **RESTRICTED_RUN)
    parent = _rollout(restricted_client, run)

    created = restricted_client.post(f"/api/rollouts/{parent['id']}/forks", json=FORK)

    assert created.status_code == 422, created.text
    assert created.json()["message"] == MODEL_HOST_OFFICIAL
    assert calls == []


@pytest.mark.usefixtures("gateway_host")
def test_a_fork_of_a_terminus_run_leaves_the_task_network_alone(
    restricted_client, store, monkeypatch
):
    """A fork run starts the fork agent, but the original Agent's runtime decides where the model
    is called. terminus-2 calls from the Job pod, so no allowance is added and the registry is not
    read."""
    calls = stub_bench_start(monkeypatch)
    terminus = builtin_agent(restricted_client, "terminus-2")
    run = _original_run(restricted_client, store, agent_id=UUID(terminus["id"]), **RESTRICTED_RUN)
    parent = _rollout(restricted_client, run)

    created = restricted_client.post(f"/api/rollouts/{parent['id']}/forks", json=FORK)

    assert created.status_code == 201, created.text
    assert calls[0]["model_host_ips"] is None
    assert REGISTRY_SEEN == []


@pytest.mark.usefixtures("gateway_host")
def test_a_fork_that_cannot_read_the_registry_says_why_and_leaves_no_fork(store, monkeypatch):
    """The fork drawer shows the response's `message` as is. No row is left, so the same key can be
    submitted again."""
    calls = stub_bench_start(monkeypatch)

    def down(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    with TestClient(_restricted_app(store, down)) as client:
        store_api_key(client.app, "litellm", base_url="https://gateway.invalid")
        run = _original_run(client, store, model="litellm/solar-pro4", **RESTRICTED_RUN)
        parent = _rollout(client, run)

        created = client.post(
            f"/api/rollouts/{parent['id']}/forks", json=FORK, headers={"Idempotency-Key": "k"}
        )
        forks = _rows(client.app, select(Rollout).where(Rollout.forked_from_id.is_not(None)))

    assert created.status_code == 502, created.text
    assert created.json()["message"] == TASK_NETWORK_UNKNOWN
    assert forks == []
    assert calls == []


TRACE_BUCKET = "example-agent-traces"


class Traces:
    """Mimics the span store (GCS JSONL), one object per trace."""

    def __init__(self) -> None:
        self.rows: dict[str, list[dict]] = {}

    def handler(self, request: httpx2.Request) -> httpx2.Response:
        listing = f"/storage/v1/b/{TRACE_BUCKET}/o"
        names = {f"{TRACE_PREFIX}{trace}-0000000000000001.jsonl": trace for trace in self.rows}
        if request.url.path == listing:
            prefix = request.url.params.get("prefix", "")
            items = [{"name": name, "size": 1} for name in names if name.startswith(prefix)]
            return httpx2.Response(200, json={"items": items})
        trace = names.get(request.url.path.removeprefix(f"{listing}/"))
        if trace is None:
            return httpx2.Response(404, json={"error": {"code": 404}})
        body = "".join(json.dumps(row) + "\n" for row in self.rows[trace])
        return httpx2.Response(200, text=body)

    def client(self) -> GCSClient:
        return GCSClient(
            TRACE_BUCKET,
            credentials=_FakeCredentials(),
            transport=httpx2.MockTransport(self.handler),
        )


def _span(
    trace,
    span_id,
    kind,
    start,
    end,
    *,
    step=None,
    usage=None,
    tool_call_id=None,
    response_id=None,
    input=None,
) -> dict:
    attrs: dict = {}
    if response_id is not None:
        attrs["response_id"] = response_id
    if step is not None:
        attrs |= {"part": step[0], "step_id": step[1]}
    if usage is not None:
        attrs["usage"] = usage
    if tool_call_id is not None:
        attrs["tool_call_id"] = tool_call_id
    return {
        "trace_id": trace,
        "span_id": span_id,
        "parent_span_id": None if kind == "turn" else f"{trace}-turn",
        "type": kind,
        "name": kind,
        "start": start,
        "end": end,
        "ok": None,
        "input": input,
        "output": None,
        "error": None,
        "attrs": json.dumps(attrs),
    }


def _traced_trial(app, store: Store, traces: Traces, trial: str, trace: str, spans, **run) -> str:
    """A run with one trial that left spans; the trace id is read from the trial's acp summary."""
    run_id = f"ap-{trace}"
    source_uri = f"gs://{BUCKET}/runs/{run_id}/"
    id = insert_run(app, run_id=run_id, source_uri=source_uri, **run)
    store.put(
        _object(source_uri, run_id, f"{trial}/agent/acp-summary.json"),
        {"session": {"sessionId": trace}},
    )
    traces.rows[trace] = [_span(trace, *one[:4], **one[4] if len(one) > 4 else {}) for one in spans]
    return id


def _add_rollout(app, *, labels, forked_from=None, point=None, edits=()) -> UUID:
    async def add():
        async with app.state.session_factory() as session:
            rollout = Rollout(
                harness="terminus-2",
                model="z-ai/glm-5.2",
                status=RolloutStatus.COMPLETED,
                labels=labels,
                created_by="tester@example.com",
                forked_from_id=forked_from,
                forked_from_part=None if point is None else point[0],
                forked_from_step_id=None if point is None else point[1],
                spec={"edits": list(edits)},
            )
            session.add(rollout)
            await session.commit()
            return rollout.id

    return asyncio.run(add())


def _fork_trial(
    app, store, traces, *, parent: UUID, point, trial, trace, spans, edits=()
) -> tuple[str, UUID]:
    """A fork run branched from `point` of the `parent` rollout, and its rollout."""
    rollout = _add_rollout(app, labels={}, forked_from=parent, point=point, edits=edits)
    id = _traced_trial(
        app, store, traces, trial, trace, spans, kind=RunKind.FORK, rollout_id=rollout
    )
    return id, rollout


ORIGINAL_SPANS = [
    ("orig-turn", "turn", 0.0, 100.0),
    ("orig-llm-1", "llm", 1.0, 10.0, {"step": (0, 1), "usage": {"input": 100, "cost": 1.0}}),
    ("orig-llm-2", "llm", 11.0, 20.0, {"step": (0, 2), "usage": {"input": 100, "cost": 1.0}}),
    ("orig-tool-2", "tool", 20.0, 22.0, {"step": (0, 2), "tool_call_id": "call-2"}),
    ("orig-sub-before", "llm", 15.0, 18.0),
    ("orig-llm-3", "llm", 30.0, 40.0, {"step": (0, 3), "usage": {"input": 100, "cost": 1.0}}),
    ("orig-sub-after", "llm", 35.0, 38.0),
]


@pytest.fixture
def traced(store):
    traces = Traces()
    with TestClient(_app(handler=store.handler, trace_handler=traces.handler)) as client:
        original = _traced_trial(client.app, store, traces, TRIAL, "orig", ORIGINAL_SPANS)
        rollout = _add_rollout(
            client.app, labels={rollouts.LABEL_RUN: original, rollouts.LABEL_TRIAL: TRIAL}
        )
        yield client, traces, original, rollout


def _own(client, run: str, trial: str) -> list[dict]:
    response = client.get(f"/api/runs/{run}/trace", params={"trial": trial})
    assert response.status_code == 200, response.text
    return response.json()["nodes"]


def _trace(client, run: str, trial: str) -> list[dict]:
    """The order the screen draws: inherited spans before the trial's own."""
    response = client.get(f"/api/runs/{run}/trace/inherited", params={"trial": trial})
    assert response.status_code == 200, response.text
    return response.json() + _own(client, run, trial)


def test_a_fork_trace_starts_with_the_original_spans_up_to_its_point(store, traced):
    client, traces, original, parent = traced
    fork, _ = _fork_trial(
        client.app,
        store,
        traces,
        parent=parent,
        point=(0, 2),
        trial="fix-git__fork1",
        trace="fork1",
        spans=[
            ("fork1-turn", "turn", 1000.0, 1050.0),
            ("fork1-llm-3", "llm", 1001.0, 1010.0, {"step": (0, 3)}),
        ],
    )

    nodes = _trace(client, fork, "fix-git__fork1")

    origin = {"run_id": original, "trial": TRIAL}
    assert [(n["span_id"], n["inherited_from"]) for n in nodes] == [
        ("orig-turn", origin),
        ("orig-llm-1", origin),
        ("orig-llm-2", origin),
        ("orig-sub-before", origin),
        ("orig-tool-2", origin),
        ("fork1-turn", None),
        ("fork1-llm-3", None),
    ]
    # A turn spans its whole segment; cut it at the point so it does not cover the original run
    # after the branch.
    assert nodes[0]["end"] == 22.0
    # `/trace`, refetched every cycle, has no inherited spans; the screen appends what it fetched
    # once.
    assert [n["span_id"] for n in _own(client, fork, "fix-git__fork1")] == [
        "fork1-turn",
        "fork1-llm-3",
    ]


def test_a_fork_inherits_user_spans_up_to_its_point_by_their_step(store, traced):
    """ATIF user and system steps become spans that carry a step position (#1849, harbor
    `spans.py` `from_atif`), so the inherited trace cuts them by it. A user span after the point
    sits at the next step's start and is not inherited even at the same time as the point's end."""
    client, traces, original, parent = traced
    traces.rows["orig"] += [
        _span("orig", "orig-user-1", "user", 1.0, 1.0, step=(0, 1)),
        _span("orig", "orig-user-3", "user", 22.0, 22.0, step=(0, 3)),
    ]
    fork, _ = _fork_trial(
        client.app,
        store,
        traces,
        parent=parent,
        point=(0, 2),
        trial="fix-git__fork1",
        trace="fork1",
        spans=[("fork1-turn", "turn", 1000.0, 1050.0)],
    )

    nodes = _trace(client, fork, "fix-git__fork1")

    inherited = {n["span_id"] for n in nodes if n["inherited_from"]}
    assert "orig-user-1" in inherited and "orig-user-3" not in inherited


def _fork_of_a_fork(client, store, traces, root: UUID) -> tuple[str, str]:
    """A fork branched from the original's (0,2), and a fork branched again from that fork's
    (0,3)."""
    middle, middle_rollout = _fork_trial(
        client.app,
        store,
        traces,
        parent=root,
        point=(0, 2),
        trial="fix-git__fork1",
        trace="fork1",
        spans=[
            ("fork1-turn", "turn", 1000.0, 1050.0),
            ("fork1-llm-3", "llm", 1001.0, 1010.0, {"step": (0, 3)}),
            ("fork1-llm-4", "llm", 1011.0, 1020.0, {"step": (0, 4)}),
        ],
    )
    # A finished fork writes its own trial into labels (`_settle`).
    _set_labels(
        client.app,
        middle_rollout,
        {rollouts.LABEL_RUN: middle, rollouts.LABEL_TRIAL: "fix-git__fork1"},
    )
    leaf, _ = _fork_trial(
        client.app,
        store,
        traces,
        parent=middle_rollout,
        point=(0, 3),
        trial="fix-git__fork2",
        trace="fork2",
        spans=[
            ("fork2-turn", "turn", 2000.0, 2050.0),
            ("fork2-llm-4", "llm", 2001.0, 2010.0, {"step": (0, 4)}),
        ],
    )
    return middle, leaf


def test_a_fork_of_a_fork_follows_its_lineage_back_to_the_original(store, traced):
    client, traces, original, root = traced
    middle, leaf = _fork_of_a_fork(client, store, traces, root)

    nodes = _trace(client, leaf, "fix-git__fork2")

    assert [(n["span_id"], (n["inherited_from"] or {}).get("run_id")) for n in nodes] == [
        ("orig-turn", original),
        ("orig-llm-1", original),
        ("orig-llm-2", original),
        ("orig-sub-before", original),
        ("orig-tool-2", original),
        ("fork1-turn", middle),
        ("fork1-llm-3", middle),
        ("fork2-turn", None),
        ("fork2-llm-4", None),
    ]


def _set_labels(app, rollout: UUID, labels: dict[str, str]) -> None:
    async def write():
        async with app.state.session_factory() as session:
            (await session.get(Rollout, rollout)).labels = labels
            await session.commit()

    asyncio.run(write())


def test_inherited_spans_are_not_in_the_fork_usage(store, traced):
    client, traces, _original, parent = traced
    _fork_trial(
        client.app,
        store,
        traces,
        parent=parent,
        point=(0, 2),
        trial="fix-git__fork1",
        trace="fork1",
        spans=[
            ("fork1-turn", "turn", 1000.0, 1050.0),
            (
                "fork1-llm-3",
                "llm",
                1001.0,
                1010.0,
                {"step": (0, 3), "usage": {"input": 7, "cost": 0.5}},
            ),
        ],
    )

    async def usage():
        async with traces.client() as gcs:
            return await SpanUsageReader(gcs, TRACE_SOURCE_URI).sum_usage(["fork1"])

    totals = asyncio.run(usage())["fork1"]

    assert (totals["tokens_input"], totals["cost_usd"], totals["llm_calls"]) == (7, 0.5, 1)


def test_a_trace_that_is_not_a_fork_inherits_nothing(traced):
    client, _traces, original, _rollout = traced

    nodes = _trace(client, original, TRIAL)

    assert {n["inherited_from"] for n in nodes} == {None}
    assert len(nodes) == len(ORIGINAL_SPANS)


def test_a_deleted_ancestor_run_is_skipped_and_its_ancestors_still_come(store, traced):
    client, traces, original, root = traced
    middle, leaf = _fork_of_a_fork(client, store, traces, root)

    async def delete():
        async with client.app.state.session_factory() as session:
            await session.delete(await session.get(Run, UUID(middle)))
            await session.commit()

    asyncio.run(delete())

    nodes = _trace(client, leaf, "fix-git__fork2")

    assert [(n["span_id"], (n["inherited_from"] or {}).get("run_id")) for n in nodes] == [
        ("orig-turn", original),
        ("orig-llm-1", original),
        ("orig-llm-2", original),
        ("orig-sub-before", original),
        ("orig-tool-2", original),
        ("fork2-turn", None),
        ("fork2-llm-4", None),
    ]


def _bare_fork(client, store, traces, parent: UUID) -> str:
    fork, _ = _fork_trial(
        client.app,
        store,
        traces,
        parent=parent,
        point=(0, 2),
        trial="fix-git__fork1",
        trace="fork1",
        spans=[("fork1-turn", "turn", 1000.0, 1050.0)],
    )
    return fork


def test_a_fork_whose_original_trial_left_no_artifacts_shows_only_its_own_spans(store, traced):
    client, traces, _original, parent = traced
    store.objects = {k: v for k, v in store.objects.items() if f"/{TRIAL}/" not in k}

    nodes = _trace(client, _bare_fork(client, store, traces, parent), "fix-git__fork1")

    assert [n["span_id"] for n in nodes] == ["fork1-turn"]


def test_an_original_trace_without_step_points_is_not_attached(store, traced):
    """Spans uploaded before step positions existed give no place to cut."""
    client, traces, _original, parent = traced
    for row in traces.rows["orig"]:
        row["attrs"] = json.dumps({})

    nodes = _trace(client, _bare_fork(client, store, traces, parent), "fix-git__fork1")

    assert [n["span_id"] for n in nodes] == ["fork1-turn"]


def test_a_fork_from_a_later_part_keeps_every_step_of_the_earlier_parts(store, traced):
    """Branching from the later segment of a trial split by summarization inherits the whole
    earlier segment regardless of step id."""
    client, traces, _original, parent = traced
    traces.rows["orig"] = [
        _span("orig", "p0-llm-1", "llm", 1.0, 10.0, step=(0, 1)),
        _span("orig", "p0-llm-3", "llm", 11.0, 20.0, step=(0, 3)),
        _span("orig", "p1-llm-1", "llm", 21.0, 30.0, step=(1, 1)),
        _span("orig", "p1-llm-2", "llm", 31.0, 40.0, step=(1, 2)),
    ]
    fork, _ = _fork_trial(
        client.app,
        store,
        traces,
        parent=parent,
        point=(1, 1),
        trial="fix-git__fork1",
        trace="fork1",
        spans=[("fork1-turn", "turn", 1000.0, 1050.0)],
    )

    nodes = _trace(client, fork, "fix-git__fork1")

    assert [n["span_id"] for n in nodes] == ["p0-llm-1", "p0-llm-3", "p1-llm-1", "fork1-turn"]


def test_a_fork_of_a_fork_from_a_later_part_cuts_the_original_at_the_earlier_point(store, traced):
    """Branching again from the later segment of a middle fork cuts the original trial at the
    middle fork's point.

    (1,1) is the middle fork's number and (0,2) the original trial's; comparing segments too shows
    (0,2) comes first.
    """
    client, traces, original, root = traced
    middle, middle_rollout = _fork_trial(
        client.app,
        store,
        traces,
        parent=root,
        point=(0, 2),
        trial="fix-git__fork1",
        trace="fork1",
        spans=[
            ("fork1-turn", "turn", 1000.0, 1050.0),
            ("fork1-llm-3", "llm", 1001.0, 1010.0, {"step": (0, 3)}),
            ("fork1-p1-llm-1", "llm", 1011.0, 1020.0, {"step": (1, 1)}),
            ("fork1-p1-llm-2", "llm", 1021.0, 1030.0, {"step": (1, 2)}),
        ],
    )
    _set_labels(
        client.app,
        middle_rollout,
        {rollouts.LABEL_RUN: middle, rollouts.LABEL_TRIAL: "fix-git__fork1"},
    )
    leaf, _ = _fork_trial(
        client.app,
        store,
        traces,
        parent=middle_rollout,
        point=(1, 1),
        trial="fix-git__fork2",
        trace="fork2",
        spans=[("fork2-turn", "turn", 2000.0, 2050.0)],
    )

    nodes = _trace(client, leaf, "fix-git__fork2")

    assert [(n["span_id"], (n["inherited_from"] or {}).get("run_id")) for n in nodes] == [
        ("orig-turn", original),
        ("orig-llm-1", original),
        ("orig-llm-2", original),
        ("orig-sub-before", original),
        ("orig-tool-2", original),
        ("fork1-turn", middle),
        ("fork1-llm-3", middle),
        ("fork1-p1-llm-1", middle),
        ("fork2-turn", None),
    ]


EDIT_CALL = {
    "type": "edit_tool_call",
    "tool_call_id": "call-2",
    "replacement": {"function_name": "bash", "arguments": {"command": "cat a.txt"}},
}


def test_the_point_step_a_fork_edited_carries_the_edit(store, traced):
    """The changed point step is not in the fork's spans, and the attached original span predates
    the change, so the change is carried along. Adding a user message does not change the point
    step, so it is not carried."""
    client, traces, _original, parent = traced
    fork, _ = _fork_trial(
        client.app,
        store,
        traces,
        parent=parent,
        point=(0, 2),
        trial="fix-git__fork1",
        trace="fork1",
        spans=[("fork1-turn", "turn", 1000.0, 1050.0)],
        edits=[EDIT_CALL, {"type": "append_user_message", "content": "다시 해 봐"}],
    )

    nodes = _trace(client, fork, "fix-git__fork1")

    # A call change attaches only to the llm span that made the call; the tool span's result was
    # not changed.
    assert {n["span_id"]: n["fork_edits"] for n in nodes if n["fork_edits"]} == {
        "orig-llm-2": [EDIT_CALL],
    }


def test_an_edit_in_the_middle_of_the_lineage_marks_the_original_point(store, traced):
    """If a middle fork changed the original trial's point, it shows in that place in forks
    branched from that fork too."""
    client, traces, _original, root = traced
    middle, middle_rollout = _fork_trial(
        client.app,
        store,
        traces,
        parent=root,
        point=(0, 2),
        trial="fix-git__fork1",
        trace="fork1",
        spans=[
            ("fork1-turn", "turn", 1000.0, 1050.0),
            ("fork1-llm-3", "llm", 1001.0, 1010.0, {"step": (0, 3)}),
        ],
        edits=[EDIT_CALL],
    )
    _set_labels(
        client.app,
        middle_rollout,
        {rollouts.LABEL_RUN: middle, rollouts.LABEL_TRIAL: "fix-git__fork1"},
    )
    leaf, _ = _fork_trial(
        client.app,
        store,
        traces,
        parent=middle_rollout,
        point=(0, 3),
        trial="fix-git__fork2",
        trace="fork2",
        spans=[("fork2-turn", "turn", 2000.0, 2050.0)],
    )

    nodes = _trace(client, leaf, "fix-git__fork2")

    assert {n["span_id"] for n in nodes if n["fork_edits"]} == {"orig-llm-2"}


def _edited_fork(client, store, traces, parent, point, edits) -> list[dict]:
    fork, _ = _fork_trial(
        client.app,
        store,
        traces,
        parent=parent,
        point=point,
        trial="fix-git__fork1",
        trace="fork1",
        spans=[("fork1-turn", "turn", 1000.0, 1050.0)],
        edits=edits,
    )
    return _trace(client, fork, "fix-git__fork1")


def test_a_result_edit_goes_to_the_tool_span_that_returned_it(store, traced):
    client, traces, _original, parent = traced
    edit = {"type": "edit_tool_result", "tool_call_id": "call-2", "replacement": "no such file"}

    nodes = _edited_fork(client, store, traces, parent, (0, 2), [edit])

    assert {n["span_id"]: n["fork_edits"] for n in nodes if n["fork_edits"]} == {
        "orig-tool-2": [edit]
    }


def test_a_step_result_edit_without_a_tool_span_goes_to_the_llm_span(store, traced):
    """Steps with only an observation and no call (step-level results) have no tool span, so it
    attaches to the llm span."""
    client, traces, _original, parent = traced
    edit = {"type": "edit_tool_result", "tool_call_id": None, "replacement": "$ "}

    nodes = _edited_fork(client, store, traces, parent, (0, 1), [edit])

    assert {n["span_id"]: n["fork_edits"] for n in nodes if n["fork_edits"]} == {
        "orig-llm-1": [edit]
    }


def test_a_step_result_edit_goes_to_one_tool_span_of_the_step(store, traced):
    """A result change in a step with several commands and one screen is not repeated per tool
    span of that step."""
    client, traces, _original, parent = traced
    traces.rows["orig"].append(
        _span("orig", "orig-tool-2b", "tool", 21.0, 22.0, step=(0, 2), tool_call_id="call-3")
    )
    edit = {"type": "edit_tool_result", "tool_call_id": None, "replacement": "$ "}

    nodes = _edited_fork(client, store, traces, parent, (0, 2), [edit])

    assert {n["span_id"]: n["fork_edits"] for n in nodes if n["fork_edits"]} == {
        "orig-tool-2": [edit]
    }


def _fork_with_record(
    client,
    store,
    traces,
    parent,
    edits,
    steps,
    *,
    trace="fork9",
    cont=None,
    point=(0, 2),
    stored=(),
):
    """A fork branched from `point` (default (0,2)) with `edits`, and that trial's ATIF.

    The ATIF has the shape the harness module writes: steps inherited up to the point
    (`is_copied_context`), and the calls and observations the fork wrote at the point step. `cont`
    is a step of the later segment after summarization. `stored` are spans the trial uploaded
    besides the turn and the llm.
    """
    trial = f"fix-git__{trace}"
    fork, _ = _fork_trial(
        client.app,
        store,
        traces,
        parent=parent,
        point=point,
        trial=trial,
        trace=trace,
        spans=[
            (f"{trace}-turn", "turn", 1000.0, 1050.0),
            (f"{trace}-llm-3", "llm", 1001.0, 1010.0),
            *stored,
        ],
        edits=edits,
    )
    run_id = f"ap-{trace}"
    store.put(
        _object(f"gs://{BUCKET}/runs/{run_id}/", run_id, f"{trial}/agent/trajectory.json"),
        {"steps": steps},
    )
    if cont is not None:
        store.put(
            _object(
                f"gs://{BUCKET}/runs/{run_id}/", run_id, f"{trial}/agent/trajectory.cont-1.json"
            ),
            {"steps": cont},
        )
    nodes = _trace(client, fork, trial)
    return [n for n in nodes if n["fork_point"]], nodes


def _copied_point(calls, results):
    return [
        {"step_id": 1, "source": "user", "message": "fix it", "is_copied_context": True},
        {
            "step_id": 2,
            "source": "agent",
            "message": "",
            "is_copied_context": True,
            "tool_calls": calls,
            "observation": {"results": results},
        },
    ]


def test_the_point_comes_from_the_first_part_when_the_fork_was_summarized(store, traced):
    """The start of the later segment after summarization also carries `is_copied_context`.

    terminus-2 with `linear_history` on starts the later segment with steps that carry the
    post-summary conversation without calls or observations (harbor
    `Terminus2._convert_chat_messages_to_steps`). Taking such a step as the point leaves the point
    row empty.
    """
    client, traces, _original, parent = traced
    steps = _copied_point(
        [{"tool_call_id": "call-2", "function_name": "bash", "arguments": {"command": "ls"}}],
        [{"source_call_id": "call-2", "content": "a.txt"}],
    ) + [{"step_id": 3, "source": "agent", "message": "next"}]
    cont = [
        {"step_id": 1, "source": "user", "message": "summary", "is_copied_context": True},
        {"step_id": 2, "source": "agent", "message": "next", "is_copied_context": True},
        {"step_id": 3, "source": "agent", "message": "done"},
    ]

    point, _ = _fork_with_record(client, store, traces, parent, [EDIT_CALL], steps, cont=cont)

    assert [(n["kind"], n["input"], n["output"]) for n in point] == [
        ("tool", {"command": "ls"}, "a.txt")
    ]


def test_a_call_edit_shows_the_point_step_with_the_call_and_result_the_fork_used(store, traced):
    """The fork ran the changed call and continued from its result.

    The point step is recorded as inherited and has no span, so the lookup shows the point span
    again from the fork's ATIF. The inherited original spans and the change marks stay as they are,
    and the reshown span comes before the fork's own spans.
    """
    client, traces, _original, parent = traced
    steps = _copied_point(
        [
            {
                "tool_call_id": "call-2",
                "function_name": "bash",
                "arguments": {"command": "cat a.txt"},
            }
        ],
        [{"source_call_id": "call-2", "content": "hello"}],
    ) + [{"step_id": 3, "source": "agent", "message": "done"}]

    point, nodes = _fork_with_record(client, store, traces, parent, [EDIT_CALL], steps)

    assert [(n["kind"], n["name"], n["input"], n["output"], n["tool_call_id"]) for n in point] == [
        ("tool", "bash", {"command": "cat a.txt"}, "hello", "call-2")
    ]
    own = [n for n in nodes if not n["inherited_from"] and not n["fork_point"]]
    assert point[0]["end"] <= min(n["start"] for n in own)
    assert {n["span_id"]: n["fork_edits"] for n in nodes if n["fork_edits"]} == {
        "orig-llm-2": [EDIT_CALL]
    }


def test_a_result_edit_shows_the_replaced_result_at_the_point(store, traced):
    client, traces, _original, parent = traced
    edit = {"type": "edit_tool_result", "tool_call_id": "call-2", "replacement": "no such file"}
    steps = _copied_point(
        [{"tool_call_id": "call-2", "function_name": "bash", "arguments": {"command": "ls"}}],
        [{"source_call_id": "call-2", "content": "no such file"}],
    )

    point, _nodes = _fork_with_record(client, store, traces, parent, [edit], steps)

    assert [(n["name"], n["output"]) for n in point] == [("bash", "no such file")]


def test_a_removed_call_has_no_point_row_and_an_added_message_does(store, traced):
    """With every call removed, the point step has neither calls nor observations.

    The added user message is the user step after the point.
    """
    client, traces, _original, parent = traced
    removed = {"type": "edit_tool_call", "tool_call_id": "call-2", "replacement": None}
    added = {"type": "append_user_message", "content": "다른 길로"}
    steps = [
        {"step_id": 1, "source": "user", "message": "fix it", "is_copied_context": True},
        {"step_id": 2, "source": "agent", "message": "", "is_copied_context": True},
        {"step_id": 3, "source": "user", "message": "다른 길로"},
        {"step_id": 4, "source": "agent", "message": "ok"},
    ]

    point, _nodes = _fork_with_record(client, store, traces, parent, [removed, added], steps)

    assert [(n["kind"], n["input"]) for n in point] == [("user", "다른 길로")]


def test_the_added_message_is_the_one_after_the_point_not_a_later_handoff(store, traced):
    """terminus-2 with `linear_history` off keeps the summary within one segment.

    A handoff user step follows the summary system step (the summary description in
    `studio.fork.harnesses.terminus_2`), and the added message is the user step right after the
    point.
    """
    client, traces, _original, parent = traced
    added = {"type": "append_user_message", "content": "다른 길로"}
    steps = _copied_point(
        [{"tool_call_id": "call-2", "function_name": "bash", "arguments": {"command": "ls"}}],
        [{"source_call_id": "call-2", "content": "a.txt"}],
    ) + [
        {"step_id": 3, "source": "user", "message": "다른 길로"},
        {"step_id": 4, "source": "agent", "message": "ok"},
        {"step_id": 5, "source": "system", "message": "summary"},
        {"step_id": 6, "source": "user", "message": "Here are the answers"},
        {"step_id": 7, "source": "agent", "message": "done"},
    ]

    point, _nodes = _fork_with_record(client, store, traces, parent, [added], steps)

    assert [(n["kind"], n["input"]) for n in point] == [("user", "다른 길로")]


def test_an_added_message_the_trial_stored_as_a_user_span_is_not_shown_twice(store, traced):
    """When span conversion uploaded the user step after the point as a user span, that span is the
    added message (#1849). Building the point row too would show the same text twice in the trace.
    An older trial without that span still gets the point row
    (`test_the_added_message_is_the_one_after_the_point_not_a_later_handoff`)."""
    client, traces, _original, parent = traced
    added = {"type": "append_user_message", "content": "다른 길로"}
    steps = _copied_point(
        [{"tool_call_id": "call-2", "function_name": "bash", "arguments": {"command": "ls"}}],
        [{"source_call_id": "call-2", "content": "a.txt"}],
    ) + [
        {"step_id": 3, "source": "user", "message": "다른 길로"},
        {"step_id": 4, "source": "agent", "message": "ok"},
    ]
    user = ("fork9-user-3", "user", 1001.0, 1001.0, {"step": (0, 3), "input": "다른 길로"})

    point, nodes = _fork_with_record(client, store, traces, parent, [added], steps, stored=[user])

    assert point == []
    assert [(n["span_id"], n["input"]) for n in nodes if n["kind"] == "user"] == [
        ("fork9-user-3", "다른 길로")
    ]


def test_a_message_added_after_a_point_without_calls_follows_its_observation(store, traced):
    """Adding a message at a point that got a format error notice for a response without calls
    (mini-swe-agent).

    The fork puts the added text after the point's original observation (`_cut` in
    `studio.fork.harnesses.mini_swe_agent`), so the added message is the observation's last text.
    """
    client, traces, _original, parent = traced
    added = {"type": "append_user_message", "content": "다른 길로"}
    steps = _copied_point(None, [{"content": "FORMAT ERROR"}, {"content": "다른 길로"}]) + [
        {"step_id": 3, "source": "agent", "message": "ok"}
    ]

    point, _nodes = _fork_with_record(client, store, traces, parent, [added], steps)

    assert [(n["kind"], n["input"]) for n in point] == [("user", "다른 길로")]


def test_a_fork_of_a_fork_shows_the_point_values_of_the_fork_it_came_from(store, traced):
    """A fork of a fork sees the middle fork's point with the values that fork wrote.

    The middle fork's point step stays an inherited step in its record and has no span, so the
    inherited beginning gets the same point row as `/trace`.
    """
    client, traces, _original, root = traced
    middle, middle_rollout = _fork_trial(
        client.app,
        store,
        traces,
        parent=root,
        point=(0, 2),
        trial="fix-git__fork1",
        trace="fork1",
        spans=[
            ("fork1-turn", "turn", 1000.0, 1050.0),
            ("fork1-llm-3", "llm", 1001.0, 1010.0, {"step": (0, 3)}),
        ],
        edits=[EDIT_CALL],
    )
    call = {"tool_call_id": "call-2", "function_name": "bash", "arguments": {"command": "ls"}}
    name = "fix-git__fork1/agent/trajectory.json"
    steps = _copied_point([call], [{"source_call_id": "call-2", "content": "a.txt"}])
    store.put(
        _object(f"gs://{BUCKET}/runs/ap-fork1/", "ap-fork1", name),
        {"steps": [*steps, {"step_id": 3, "source": "agent", "message": "next"}]},
    )
    _set_labels(
        client.app,
        middle_rollout,
        {rollouts.LABEL_RUN: middle, rollouts.LABEL_TRIAL: "fix-git__fork1"},
    )
    leaf, _ = _fork_trial(
        client.app,
        store,
        traces,
        parent=middle_rollout,
        point=(0, 3),
        trial="fix-git__fork2",
        trace="fork2",
        spans=[
            ("fork2-turn", "turn", 2000.0, 2050.0),
            ("fork2-llm-4", "llm", 2001.0, 2010.0, {"step": (0, 4)}),
        ],
    )

    nodes = _trace(client, leaf, "fix-git__fork2")

    assert [
        (n["kind"], n["input"], n["output"], n["inherited_from"]["run_id"])
        for n in nodes
        if n["fork_point"]
    ] == [("tool", {"command": "ls"}, "a.txt", middle)]


def test_an_added_message_after_results_that_name_their_calls_is_the_loose_one(store, traced):
    """mini-swe-agent's fork ATIF puts the call id on tool results and the added user text as an
    observation without an id; after pairing by call id, the remaining observation is the added
    message."""
    client, traces, _original, parent = traced
    added = {"type": "append_user_message", "content": "다른 길로"}
    call = {"tool_call_id": "call-2", "function_name": "bash", "arguments": {"command": "ls"}}
    results = [{"source_call_id": "call-2", "content": "a.txt"}, {"content": "다른 길로"}]
    steps = [*_copied_point([call], results), {"step_id": 3, "source": "agent", "message": "ok"}]

    point, _nodes = _fork_with_record(client, store, traces, parent, [EDIT_CALL, added], steps)

    assert [(n["kind"], n["input"], n["output"]) for n in point] == [
        ("tool", {"command": "ls"}, "a.txt"),
        ("user", "다른 길로", None),
    ]


def test_point_rows_of_a_fork_of_a_fork_do_not_share_ids(store, traced):
    """When both the middle and the leaf fork change the call at the same place, there are two
    point rows.

    The screen keeps both in one list and finds place and selection by span id, so ids must not
    collide.
    """
    client, traces, _original, root = traced
    middle, middle_rollout = _fork_trial(
        client.app,
        store,
        traces,
        parent=root,
        point=(0, 2),
        trial="fix-git__fork1",
        trace="fork1",
        spans=[
            ("fork1-turn", "turn", 1000.0, 1050.0),
            ("fork1-llm-3", "llm", 1001.0, 1010.0, {"step": (0, 3)}),
        ],
        edits=[EDIT_CALL],
    )
    call = {"tool_call_id": "call-2", "function_name": "bash", "arguments": {"command": "ls"}}
    steps = _copied_point([call], [{"source_call_id": "call-2", "content": "a.txt"}])
    name = "fix-git__fork1/agent/trajectory.json"
    store.put(
        _object(f"gs://{BUCKET}/runs/ap-fork1/", "ap-fork1", name),
        {"steps": [*steps, {"step_id": 3, "source": "agent", "message": "next"}]},
    )
    _set_labels(
        client.app,
        middle_rollout,
        {rollouts.LABEL_RUN: middle, rollouts.LABEL_TRIAL: "fix-git__fork1"},
    )
    leaf_call = {**call, "tool_call_id": "call-3"}
    leaf_steps = [
        *_copied_point([call], [{"source_call_id": "call-2", "content": "a.txt"}]),
        {
            "step_id": 3,
            "source": "agent",
            "message": "",
            "is_copied_context": True,
            "tool_calls": [leaf_call],
            "observation": {"results": [{"source_call_id": "call-3", "content": "b.txt"}]},
        },
    ]

    point, nodes = _fork_with_record(
        client,
        store,
        traces,
        middle_rollout,
        [{**EDIT_CALL, "tool_call_id": "call-3"}],
        leaf_steps,
        trace="fork2",
        point=(0, 3),
    )

    rows = [n for n in nodes if n["fork_point"]]
    assert [n["output"] for n in rows] == ["a.txt", "b.txt"]
    assert len({n["span_id"] for n in rows}) == 2


def test_a_point_row_shows_whether_the_call_the_fork_ran_failed(store, traced):
    """When the harness puts success (`extra.studio.ok`) on the result, the point row shows it
    too."""
    client, traces, _original, parent = traced
    call = {"tool_call_id": "call-2", "function_name": "bash", "arguments": {"command": "false"}}
    failed = {"source_call_id": "call-2", "content": "", "extra": {"studio": {"ok": False}}}
    steps = [*_copied_point([call], [failed]), {"step_id": 3, "source": "agent", "message": "ok"}]

    point, _nodes = _fork_with_record(client, store, traces, parent, [EDIT_CALL], steps)

    assert [n["ok"] for n in point] == [False]


def test_a_step_level_observation_goes_to_the_first_call_of_the_point(store, traced):
    """Steps with several commands and one screen (terminus-2) have observations that do not point
    at calls.

    It attaches to the first call.
    """
    client, traces, _original, parent = traced
    steps = _copied_point(
        [
            {
                "tool_call_id": "a",
                "function_name": "bash_command",
                "arguments": {"keystrokes": "ls\n"},
            },
            {
                "tool_call_id": "b",
                "function_name": "bash_command",
                "arguments": {"keystrokes": "pwd\n"},
            },
        ],
        [{"content": "$ ls\na.txt\n$ pwd\n/app"}],
    )

    point, _nodes = _fork_with_record(client, store, traces, parent, [EDIT_CALL], steps)

    assert [(n["tool_call_id"], n["output"]) for n in point] == [
        ("a", "$ ls\na.txt\n$ pwd\n/app"),
        ("b", None),
    ]


def test_a_fork_without_edits_or_record_adds_no_point_rows(store, traced):
    """A fork without changes ran the same calls as the original, so the inherited point span is
    still right.

    Forks without an ATIF (still running) also skip reshowing the point and draw the trace as is.
    """
    client, traces, _original, parent = traced
    steps = _copied_point(
        [{"tool_call_id": "call-2", "function_name": "bash", "arguments": {}}],
        [{"source_call_id": "call-2", "content": "same"}],
    )
    plain, _ = _fork_with_record(client, store, traces, parent, [], steps)
    assert plain == []

    fork, _ = _fork_trial(
        client.app,
        store,
        traces,
        parent=parent,
        point=(0, 2),
        trial="fix-git__fork8",
        trace="fork8",
        spans=[("fork8-turn", "turn", 1000.0, 1050.0)],
        edits=[EDIT_CALL],
    )
    assert [n for n in _own(client, fork, "fix-git__fork8") if n["fork_point"]] == []


def test_observations_without_call_ids_pair_in_order_and_the_rest_is_the_added_message(
    store, traced
):
    """mini-swe-agent records one result per call, then the user text as an observation too.

    Observations do not point at calls, so results pair in order and the leftover observation is
    the message added after the point.
    """
    client, traces, _original, parent = traced
    added = {"type": "append_user_message", "content": "한 번 더"}
    steps = _copied_point(
        [
            {"tool_call_id": "a", "function_name": "bash", "arguments": {"command": "ls"}},
            {"tool_call_id": "b", "function_name": "bash", "arguments": {"command": "pwd"}},
        ],
        [{"content": "a.txt"}, {"content": "/app"}, {"content": "한 번 더"}],
    ) + [{"step_id": 3, "source": "agent", "message": "ok"}]

    point, _nodes = _fork_with_record(client, store, traces, parent, [EDIT_CALL, added], steps)

    assert [(n["kind"], n["tool_call_id"], n["input"], n["output"]) for n in point] == [
        ("tool", "a", {"command": "ls"}, "a.txt"),
        ("tool", "b", {"command": "pwd"}, "/app"),
        ("user", None, "한 번 더", None),
    ]


@pytest.fixture
def local_results(monkeypatch, tmp_path):
    """A deployment whose results live in a directory on the runners' storage claim."""
    results = tmp_path / "results"
    results.mkdir()
    monkeypatch.setenv("HARBOR_RESULTS_URI", f"file://{results}")
    monkeypatch.setenv("K8S_JOB_STORAGE_CLAIM", "agent-studio-results")
    monkeypatch.setenv("K8S_JOB_STORAGE_MOUNT_PATH", str(tmp_path))
    get_settings.cache_clear()
    return results


def test_a_fork_of_a_trial_in_a_local_results_directory_hands_the_runner_its_file_uri(
    local_results, monkeypatch
):
    calls = stub_bench_start(monkeypatch)
    run_id = "ap-original"
    trial_dir = local_results / run_id / "jobs" / run_id / TRIAL
    (trial_dir / "agent").mkdir(parents=True)
    (trial_dir / "result.json").write_text(json.dumps(_trial_result(TRIAL, 0.0)))
    (trial_dir / "agent" / "trajectory.json").write_text(json.dumps(TRAJECTORY))
    (trial_dir / "agent" / "trajectory.cont-1.json").write_text(json.dumps(TRAJECTORY))
    with TestClient(_submit_app()) as client:
        assert isinstance(client.app.state.gcs, LocalDirectory)
        agent = registered_agent(client)
        run = insert_run(
            client.app,
            run_id=run_id,
            agent_id=UUID(agent["id"]),
            agent_git_sha=COMMIT_SHA,
            model=START["model"],
            benchmark=START["dataset"],
            subset=START["dataset_version"],
            source_uri=f"file://{local_results / run_id}/",
        )
        parent = _rollout(client, run)

        response = client.post(f"/api/rollouts/{parent['id']}/forks", json=FORK)
        [registered] = _rows(client.app, select(Rollout).where(Rollout.id == UUID(parent["id"])))

    assert response.status_code == 201, response.text
    assert registered.record_uri == f"file://{trial_dir}/"
    [job] = calls
    assert job["agent_kwargs"]["original"] == f"file://{trial_dir}/"
