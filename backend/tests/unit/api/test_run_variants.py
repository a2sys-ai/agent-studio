import asyncio
import io
import json
import re
import zipfile
import zoneinfo
from datetime import UTC, datetime
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from api.test_runs import (
    BUILTIN_START,
    EVAL_KEY,
    FINISHED_RUN,
    RUNNER_POD_LOG,
    SECOND_TRIAL_DIR,
    START,
    TRIAL_DIR,
    EndedRunnerPod,
    _app,
    _archive,
    _both_trials_handler,
    _FakeCredentials,
    _gcs_handler,
    _gcs_transport,
    _harbor_environment,
    _local,  # noqa: F401  apply the autouse fixture in this file too.
    _object_path,
    _stop_gcs,
    _submit_app,
    builtin_agent,
    registered_agent,
    stub_bench_get,
    stub_bench_purge,
    stub_bench_start,
    stub_bench_stop,
)
from run_variants import new_variant_id
from studio.core.errors import BadGateway
from studio.database.tables import KeySource, Run, RunKind, RunStatus, RunVariant
from studio.main import create_app
from studio.models.run import MAX_REPEATS
from studio.providers.gcp.gcs import GCSClient
from studio.services import bench
from studio.services import runs as runs_service
from studio.services.run_bundle import MAX_TRIALS
from studio.services.xlsx import MEDIA_TYPE as XLSX


def insert_repeats(app, count: int, **overrides) -> tuple[str, list[str]]:
    async def _insert() -> tuple[str, list[str]]:
        async with app.state.session_factory() as session:
            variant_id = await new_variant_id(session)
            # Repeat names follow the form the submission path stores (` · #k`).
            run_name = overrides.pop("run_name", None)
            runs = [
                Run(
                    **(FINISHED_RUN | {"run_id": f"repeat-{index}"} | overrides),
                    run_name=runs_service._repeat_name(run_name, index, count, variant=None),
                )
                for index in range(1, count + 1)
            ]
            for run in runs:
                run.variant_id = variant_id
                session.add(run)
                # Creation order is the repeat number; equal timestamps keep the order stable.
                await session.flush()
            await session.commit()
            return str(variant_id), [str(run.id) for run in runs]

    return asyncio.run(_insert())


def test_run_stop_stops_every_running_repeat(monkeypatch):
    stopped = stub_bench_stop(monkeypatch)
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.RUNNING)

    with TestClient(_app(_stop_gcs)) as client:
        variant, ids = insert_repeats(client.app, 3, status=RunStatus.RUNNING, finished_at=None)

        async def _finish_third() -> None:
            async with client.app.state.session_factory() as session:
                run = await session.get(Run, UUID(ids[2]))
                run.status = RunStatus.COMPLETED
                await session.commit()

        asyncio.run(_finish_third())

        response = client.post(f"/api/run-variants/{variant}/stop")
        statuses = {
            run["id"]: run["status"] for run in client.get("/api/runs").json() if run["id"] in ids
        }

    assert response.status_code == 200, response.text
    assert statuses == {ids[0]: "stopped", ids[1]: "stopped", ids[2]: "completed"}
    assert sorted(stopped) == ["repeat-1", "repeat-2"]


def test_run_stop_keeps_the_repeats_stopped_before_a_later_one_fails(monkeypatch):
    stub_bench_get(monkeypatch, phase=bench.BenchPhase.RUNNING)
    stopped: list[str] = []

    async def fake_stop(run_id, cluster):
        if run_id == "repeat-2":
            raise BadGateway("cluster unreachable")
        stopped.append(run_id)

    monkeypatch.setattr(bench, "stop", fake_stop)

    with TestClient(_app(_stop_gcs), raise_server_exceptions=False) as client:
        variant, ids = insert_repeats(client.app, 2, status=RunStatus.RUNNING, finished_at=None)

        response = client.post(f"/api/run-variants/{variant}/stop")
        statuses = {
            run["id"]: run["status"] for run in client.get("/api/runs").json() if run["id"] in ids
        }

    assert response.status_code >= 500
    assert stopped == ["repeat-1"]
    assert statuses == {ids[0]: "stopped", ids[1]: "running"}


def test_a_repeat_run_stop_finds_failed_keeps_its_runner_log_from_the_next_sync(monkeypatch):
    _harbor_environment(monkeypatch, "kubernetes")

    async def failed_just_now(run_id: str, cluster: str) -> bench.BenchRun:
        now = datetime.now(UTC)
        return bench.BenchRun(
            run_id=run_id, phase=bench.BenchPhase.FAILED, started_at=now, finished_at=now
        )

    monkeypatch.setattr(bench, "get", failed_just_now)
    stub_bench_stop(monkeypatch)
    pod = EndedRunnerPod(monkeypatch, log=RUNNER_POD_LOG, exit_reason="Error (exit code 1)")

    async def sync_once(app) -> None:
        async with GCSClient(
            "example-agent-studio-runs-dev",
            credentials=_FakeCredentials(),
            transport=_gcs_transport(_stop_gcs),
        ) as gcs:
            await runs_service.sync_unfinished_once(
                app.state.session_factory, gcs=gcs, usage_reader=None
            )

    with TestClient(_app(_stop_gcs)) as client:
        variant, ids = insert_repeats(client.app, 1, status=RunStatus.RUNNING, finished_at=None)
        stop = client.post(f"/api/run-variants/{variant}/stop")
        asyncio.run(sync_once(client.app))
        pod.delete_job()
        response = client.get(f"/api/runs/{ids[0]}/log")

    assert stop.status_code == 200, stop.text
    assert [run["status"] for run in stop.json()] == ["failed"]
    assert response.status_code == 200
    assert response.json()["source"] == "kept"
    assert response.json()["content"] == RUNNER_POD_LOG


def test_run_stop_with_nothing_running_is_409(monkeypatch):
    stopped = stub_bench_stop(monkeypatch)

    with TestClient(_app(_stop_gcs)) as client:
        variant, _ = insert_repeats(client.app, 2)

        response = client.post(f"/api/run-variants/{variant}/stop")

    assert response.status_code == 409
    assert stopped == []


def test_run_tag_edit_changes_the_tags_of_every_repeat():
    with TestClient(create_app()) as client:
        variant, ids = insert_repeats(client.app, 3, tags=["old"])

        response = client.patch(f"/api/run-variants/{variant}", json={"tags": ["a", "b"]})
        tags = {
            run["id"]: run["tags"] for run in client.get("/api/runs").json() if run["id"] in ids
        }

    assert response.status_code == 200, response.text
    assert tags == dict.fromkeys(ids, ["a", "b"])


def test_run_delete_takes_every_repeat_and_fork_and_leaves_the_artifacts(monkeypatch):
    purged = stub_bench_purge(monkeypatch)
    gcs_calls: list[str] = []

    def recording_gcs(request: httpx.Request) -> httpx.Response:
        gcs_calls.append(f"{request.method} {request.url.path}")
        return httpx.Response(404)

    with TestClient(_app(recording_gcs)) as client:
        variant, ids = insert_repeats(client.app, 3)

        async def _add_fork() -> None:
            async with client.app.state.session_factory() as session:
                fork = Run(**(FINISHED_RUN | {"run_id": "fork-of-repeat-1", "kind": RunKind.FORK}))
                fork.variant_id = UUID(variant)
                session.add(fork)
                await session.commit()

        asyncio.run(_add_fork())

        response = client.delete(f"/api/run-variants/{variant}")
        left = [run["id"] for run in client.get("/api/runs").json()]

        async def _variant():
            async with client.app.state.session_factory() as session:
                return await session.get(RunVariant, UUID(variant))

        gone_variant = asyncio.run(_variant()) is None

    assert response.status_code == 204, response.text
    assert not set(ids) & set(left)
    assert sorted(purged) == ["fork-of-repeat-1", "repeat-1", "repeat-2", "repeat-3"]
    assert gone_variant
    assert not [call for call in gcs_calls if call.startswith("DELETE")]


def test_run_delete_of_an_unknown_run_is_404(monkeypatch):
    purged = stub_bench_purge(monkeypatch)

    with TestClient(create_app()) as client:
        response = client.delete(f"/api/run-variants/{uuid4()}")

    assert response.status_code == 404
    assert response.json()["code"] == "variant_not_found"
    assert purged == []


def test_add_repeat_queues_one_more_repeat_of_the_same_batch_and_condition(monkeypatch):
    """Add repeat adds one more queued repeat with the same `batch_id` and conditions, so Compare
    takes the group as one."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = registered_agent(client)
        batch = client.post(
            "/api/runs/batch",
            json={
                **START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "repeats": 3,
                "group_name": "sweep-oct",
            },
        ).json()
        variant = batch["runs"][0]["variant_id"]

        response = client.post(f"/api/run-variants/{variant}/repeats")

    assert response.status_code == 201, response.text
    added = response.json()
    assert added["status"] == "queued"
    assert added["variant_id"] == variant
    assert added["batch_id"] == batch["batch_id"]
    assert added["group_name"] == "sweep-oct"
    assert added["run_name"] == "gemini-flash-fix-git · #4"
    # The same Job except for the run identifier.
    varied = [{key: value for key, value in call.items() if key != "run_id"} for call in calls]
    assert len(varied) == 4
    assert varied[3] == varied[0]


def test_add_repeat_keeps_the_agent_options_of_the_run(monkeypatch):
    """Repeats resubmit with the recorded options; dropping them would split conditions within a
    group."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = builtin_agent(client, "terminus-2")
        batch = client.post(
            "/api/runs/batch",
            json={
                **BUILTIN_START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "agent_options": {"reasoning_effort": "low", "max_turns": 0},
                "repeats": 1,
            },
        ).json()

        response = client.post(f"/api/run-variants/{batch['runs'][0]['variant_id']}/repeats")
        detail = client.get(f"/api/runs/{response.json()['id']}")

    assert response.status_code == 201, response.text
    assert calls[1]["agent_kwargs"] == calls[0]["agent_kwargs"]
    assert detail.json()["agent_options"] == {"reasoning_effort": "low", "max_turns": 0}


def test_add_repeat_to_a_run_of_one_puts_both_repeats_in_one_batch(monkeypatch):
    """A Run started alone gets a new `batch_id` shared by both repeats; otherwise Compare would
    not take that Run as one group."""
    stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = registered_agent(client)
        first = client.post(
            "/api/runs",
            json={**START, "agent_id": agent["id"], "experiment_id": agent["experiment_id"]},
        ).json()

        added = client.post(f"/api/run-variants/{first['variant_id']}/repeats").json()
        first_now = client.get(f"/api/runs/{first['id']}").json()

    assert first["batch_id"] is None
    assert added["batch_id"] is not None
    assert first_now["batch_id"] == added["batch_id"]
    assert added["variant_id"] == first["variant_id"]


def test_add_repeat_is_refused_once_the_agent_is_archived_in_the_experiment(monkeypatch):
    """Repeats pass the submission check too; if archived links could grow Runs, archive would be
    just a label."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = registered_agent(client)
        first = client.post(
            "/api/runs",
            json={**START, "agent_id": agent["id"], "experiment_id": agent["experiment_id"]},
        ).json()
        _archive(client.app, agent["experiment_id"], agent["id"])

        response = client.post(f"/api/run-variants/{first['variant_id']}/repeats")

    assert response.status_code == 422
    assert response.json()["message"] == runs_service.ARCHIVED_AGENT
    assert len(calls) == 1


def test_add_repeat_to_a_run_of_ten_repeats_is_422(monkeypatch):
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = registered_agent(client)
        batch = client.post(
            "/api/runs/batch",
            json={
                **START,
                "agent_id": agent["id"],
                "experiment_id": agent["experiment_id"],
                "repeats": MAX_REPEATS,
                "group_name": "full",
            },
        ).json()

        response = client.post(f"/api/run-variants/{batch['runs'][0]['variant_id']}/repeats")

    assert response.status_code == 422
    assert response.json()["message"] == runs_service.REPEATS_FULL
    assert len(calls) == MAX_REPEATS


def test_add_repeat_to_a_run_recorded_with_a_global_key_is_422(monkeypatch):
    """Runs a database kept from before global keys left the release can still be recorded with
    one. Their repeat cannot be submitted, so it is refused with the reason and nothing starts."""
    calls = stub_bench_start(monkeypatch)

    with TestClient(_submit_app()) as client:
        agent = registered_agent(client)
        first = client.post(
            "/api/runs",
            json={**START, "agent_id": agent["id"], "experiment_id": agent["experiment_id"]},
        ).json()

        async def record_global_key() -> None:
            async with client.app.state.session_factory() as session:
                run = await session.get(Run, UUID(first["id"]))
                run.key_source = KeySource.GLOBAL
                await session.commit()

        asyncio.run(record_global_key())
        response = client.post(f"/api/run-variants/{first['variant_id']}/repeats")

    assert response.status_code == 422
    reasons = response.json()["params"]["reasons"]
    assert response.json()["code"] == "repeat_not_reproducible"
    assert "key_source" in reasons
    assert response.json()["message"] == runs_service.REPEAT_NOT_REPRODUCIBLE.format(
        reasons=reasons
    )
    assert len(calls) == 1


def test_add_repeat_to_a_run_left_with_only_a_fork_is_404(monkeypatch):
    calls = stub_bench_start(monkeypatch)
    stub_bench_purge(monkeypatch)

    with TestClient(_submit_app()) as client:
        variant, ids = insert_repeats(client.app, 1)

        async def _add_fork() -> None:
            async with client.app.state.session_factory() as session:
                fork = Run(**(FINISHED_RUN | {"run_id": "fork-of-repeat-1", "kind": RunKind.FORK}))
                fork.variant_id = UUID(variant)
                session.add(fork)
                await session.commit()

        asyncio.run(_add_fork())
        client.delete(f"/api/runs/{ids[0]}")

        response = client.post(f"/api/run-variants/{variant}/repeats")

    assert response.status_code == 404
    assert calls == []


@pytest.mark.parametrize("download", ["bundle", "problems.xlsx"])
def test_a_download_of_a_run_left_with_only_a_fork_is_404(monkeypatch, download):
    stub_bench_purge(monkeypatch)

    with TestClient(_submit_app()) as client:
        variant, ids = insert_repeats(client.app, 1)

        async def _add_fork() -> None:
            async with client.app.state.session_factory() as session:
                fork = Run(**(FINISHED_RUN | {"run_id": "fork-of-repeat-1", "kind": RunKind.FORK}))
                fork.variant_id = UUID(variant)
                session.add(fork)
                await session.commit()

        asyncio.run(_add_fork())
        assert client.delete(f"/api/runs/{ids[0]}").status_code == 204

        async def _group_left() -> RunVariant | None:
            async with client.app.state.session_factory() as session:
                return await session.get(RunVariant, UUID(variant))

        # The group stays, so the 404 comes from the download, not the access check.
        assert asyncio.run(_group_left()) is not None
        response = client.get(f"/api/run-variants/{variant}/{download}")

    assert response.status_code == 404
    assert response.json()["code"] == "variant_not_found"


def _every_repeat(handler):
    """Each repeat has its own run_id and artifact path; make them all read the same artifacts."""

    def read(request: httpx.Request) -> httpx.Response:
        path = re.sub(r"jobs/repeat-\d+/", f"jobs/{FINISHED_RUN['run_id']}/", request.url.path)
        return handler(httpx.Request(request.method, request.url.copy_with(path=path)))

    return read


def test_a_run_bundle_puts_every_repeat_in_one_zip_under_its_own_number():
    with TestClient(_app(handler=_every_repeat(_both_trials_handler))) as client:
        variant, ids = insert_repeats(client.app, 2, run_name="야간 회귀")

        response = client.get(f"/api/run-variants/{variant}/bundle")

    assert response.status_code == 200, response.text
    archive = zipfile.ZipFile(io.BytesIO(response.content))
    names = set(archive.namelist())
    for number, id in enumerate(ids, start=1):
        assert {
            f"repeat-{number}/manifest.json",
            f"repeat-{number}/{TRIAL_DIR}/spans.json",
            f"repeat-{number}/{SECOND_TRIAL_DIR}/spans.json",
        } <= names
        manifest = json.loads(archive.read(f"repeat-{number}/manifest.json"))
        assert manifest["run"]["id"] == id
        assert [trial["trial"] for trial in manifest["trials"]] == [TRIAL_DIR, SECOND_TRIAL_DIR]
    assert response.headers["content-disposition"] == (
        "attachment; filename*=UTF-8''%EC%95%BC%EA%B0%84%20%ED%9A%8C%EA%B7%80.zip"
    )


def test_a_run_bundle_keeps_the_other_repeats_when_one_has_no_artifacts():
    every = _every_repeat(_both_trials_handler)

    def handler(request: httpx.Request) -> httpx.Response:
        # With one more repeat still running, result.json does not exist yet.
        if "jobs/repeat-2/" in request.url.path:
            return httpx.Response(404)
        return every(request)

    with TestClient(_app(handler=handler)) as client:
        variant, ids = insert_repeats(client.app, 2)

        response = client.get(f"/api/run-variants/{variant}/bundle")

    assert response.status_code == 200, response.text
    archive = zipfile.ZipFile(io.BytesIO(response.content))
    assert f"repeat-1/{TRIAL_DIR}/spans.json" in archive.namelist()
    assert json.loads(archive.read("manifest.json")) == {"omitted": ["repeat-2/"]}
    manifest = json.loads(archive.read("repeat-2/manifest.json"))
    assert manifest["run"]["id"] == ids[1]
    assert manifest["trials"] == []


def test_a_run_bundle_over_the_trial_limit_across_repeats_is_422():
    half = MAX_TRIALS // 2 + 1
    many = {
        "stats": {
            "n_errored_trials": 0,
            "evals": {
                EVAL_KEY: {
                    "reward_stats": {
                        "reward": {"1.0": [f"fix-git__{index:03}" for index in range(half)]}
                    },
                    "exception_stats": {},
                }
            },
        }
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == _object_path("result.json"):
            return httpx.Response(200, json=many)
        return _gcs_handler(request)

    with TestClient(_app(handler=_every_repeat(handler))) as client:
        # One repeat is under the limit; together they exceed it.
        variant, _ids = insert_repeats(client.app, 2)

        response = client.get(f"/api/run-variants/{variant}/bundle")

    assert response.status_code == 422
    assert f"{half * 2} trials across its repeats" in response.json()["message"]


def test_a_run_bundle_of_an_unknown_run_is_404():
    with TestClient(_app()) as client:
        response = client.get(f"/api/run-variants/{uuid4()}/bundle")

    assert response.status_code == 404
    assert response.json()["code"] == "variant_not_found"


def _sheets(response):
    return load_workbook(io.BytesIO(response.content)).worksheets


def _rows(sheet):
    return [[cell.value for cell in row] for row in sheet.iter_rows()]


def test_the_export_has_the_problems_sheet_then_the_repeats_sheet():
    with TestClient(_app(handler=_every_repeat(_gcs_handler))) as client:
        variant, _ids = insert_repeats(
            client.app, 2, run_name="nightly", task_names=["regex-log", "fix-git"]
        )

        response = client.get(
            f"/api/run-variants/{variant}/problems.xlsx", params={"tz": "Asia/Seoul"}
        )

    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == XLSX
    assert response.headers["content-disposition"] == (
        "attachment; filename*=UTF-8''nightly%20problems.xlsx"
    )
    problems, repeats = _sheets(response)
    assert problems.title == "Problems × repeats"
    assert _rows(problems) == [
        ["Task", "#1", "#2", "Solved", "Failure causes"],
        ["regex-log", "failed", "failed", 0, "unclassified ×2"],
        ["fix-git", "resolved", "resolved", 2, None],
    ]
    assert problems["D2"].data_type == "n"
    assert repeats.title == "Repeats"
    rows = _rows(repeats)
    assert rows[0] == ["#", "Status", "Score", "Success", "Cost", "Duration", "Started"]
    assert [row[:2] for row in rows[1:]] == [[1, "completed"], [2, "completed"]]
    # 2026-07-12 14:28 UTC is 23:28 in Seoul.
    assert rows[1][2:] == [3, 0.3, 1.25, 42, datetime(2026, 7, 12, 23, 28)]
    assert [cell.data_type for cell in repeats[2][2:6]] == ["n"] * 4


def test_the_task_filter_keeps_the_problem_rows_and_every_repeat():
    with TestClient(_app(handler=_every_repeat(_gcs_handler))) as client:
        variant, _ids = insert_repeats(client.app, 2, task_names=["regex-log", "fix-git"])

        solved = client.get(
            f"/api/run-variants/{variant}/problems.xlsx", params={"task_filter": "solved"}
        )

    assert solved.status_code == 200, solved.text
    assert solved.headers["content-disposition"].endswith("problems%20%28solved%29.xlsx")
    problems, repeats = _sheets(solved)
    assert [row[0] for row in _rows(problems)] == ["Task", "fix-git"]
    assert [row[0] for row in _rows(repeats)] == ["#", 1, 2]


def test_an_export_of_an_unknown_run_is_404():
    with TestClient(_app()) as client:
        response = client.get(f"/api/run-variants/{uuid4()}/problems.xlsx")

    assert response.status_code == 404


def test_the_time_zone_resolves_without_the_os_time_zone_data():
    # Slim images and Windows may have no system time zone data: the `tzdata` dependency is used.
    tzpath = zoneinfo.TZPATH
    zoneinfo.reset_tzpath(to=[])
    zoneinfo.ZoneInfo.clear_cache()
    try:
        with TestClient(_app(handler=_every_repeat(_gcs_handler))) as client:
            variant, _ids = insert_repeats(client.app, 1)

            response = client.get(
                f"/api/run-variants/{variant}/problems.xlsx", params={"tz": "Asia/Seoul"}
            )
    finally:
        zoneinfo.reset_tzpath(to=tzpath)
        zoneinfo.ZoneInfo.clear_cache()

    assert response.status_code == 200, response.text
    # 2026-07-12 14:28 UTC is 23:28 in Seoul.
    assert _sheets(response)[1]["G2"].value == datetime(2026, 7, 12, 23, 28)


def test_an_export_refuses_an_unknown_time_zone_and_task_filter():
    with TestClient(_app()) as client:
        variant, _ids = insert_repeats(client.app, 1)

        zone = client.get(f"/api/run-variants/{variant}/problems.xlsx", params={"tz": "Mars/Base"})
        task_filter = client.get(
            f"/api/run-variants/{variant}/problems.xlsx", params={"task_filter": "sometimes"}
        )

    assert zone.status_code == 422
    assert "Unknown time zone: Mars/Base" in zone.json()["message"]
    assert task_filter.status_code == 422
