"""Run artifacts and spans read from local directories given as `file://` settings."""

import json

import google.auth
import pytest
from fastapi.testclient import TestClient

from api.test_runs import (
    FINISHED_RUN,
    JOB_LOG,
    JOB_RESULT,
    PROGRESS,
    SESSION_ID,
    TEST_STDOUT,
    TRACE_JSONL,
    TRIAL_ACP_SUMMARY,
    TRIAL_CTRF,
    TRIAL_DIR,
    TRIAL_LOG,
    TRIAL_RESULT,
    insert_run,
)
from studio.api import deps
from studio.api.deps import DEMO_USER
from studio.core.config import get_settings
from studio.database.tables import Role
from studio.main import create_app
from studio.providers.storage import LocalDirectory

RUN_ID = FINISHED_RUN["run_id"]
OUTSIDE_SECRET = "outside the run directory"


@pytest.fixture
def stores(monkeypatch, tmp_path):
    """A deployment whose results and spans both live in local directories."""
    results = tmp_path / "results"
    spans = tmp_path / "spans"
    results.mkdir()
    spans.mkdir()
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("ENV", "local")
    monkeypatch.setenv("GITHUB_TOKEN", "")
    monkeypatch.setenv("HARBOR_RESULTS_URI", f"file://{results}")
    monkeypatch.setenv("AGENT_TRACE_URI", f"file://{spans}")
    monkeypatch.setattr(deps, "DEMO_USER", DEMO_USER.model_copy(update={"role": Role.MEMBER}))

    # A server without GCS has no Google credentials either.
    def no_credentials(*_args, **_kwargs):
        raise AssertionError("local reads must not look for Google credentials")

    monkeypatch.setattr(google.auth, "default", no_credentials)
    get_settings.cache_clear()
    yield results, spans
    get_settings.cache_clear()


def _write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content if isinstance(content, str) else json.dumps(content))


def _run_directory(results):
    """A finished run laid out under `results` as the runner writes it to GCS."""
    source = results / RUN_ID
    jobs = source / "jobs" / RUN_ID
    _write(jobs / "result.json", JOB_RESULT)
    _write(jobs / "job.log", JOB_LOG)
    _write(jobs / "progress.json", PROGRESS)
    trial = jobs / TRIAL_DIR
    _write(trial / "result.json", TRIAL_RESULT)
    _write(trial / "config.json", {"trial_name": TRIAL_DIR})
    _write(trial / "trial.log", TRIAL_LOG)
    _write(trial / "verifier/ctrf.json", TRIAL_CTRF)
    _write(trial / "verifier/test-stdout.txt", TEST_STDOUT)
    _write(trial / "agent/acp-summary.json", TRIAL_ACP_SUMMARY)
    return source


def _insert(client, source):
    return insert_run(client.app, source_uri=f"file://{source}/")


def test_the_server_opens_local_stores_for_file_settings(stores):
    with TestClient(create_app()) as client:
        assert isinstance(client.app.state.gcs, LocalDirectory)
        assert isinstance(client.app.state.trace_gcs, LocalDirectory)
        assert client.app.state.trace_source_uri == f"file://{stores[1]}"


def test_run_artifacts_are_read_from_the_results_directory(stores):
    results, _ = stores
    source = _run_directory(results)
    with TestClient(create_app()) as client:
        id = _insert(client, source)
        query = {"task": "terminal-bench/fix-git"}

        listed = client.get(f"/api/runs/{id}/results")
        log = client.get(f"/api/runs/{id}/log")
        progress = client.get(f"/api/runs/{id}/progress")
        files = client.get(f"/api/runs/{id}/problems/files", params=query)
        raw = client.get(f"/api/runs/{id}/problems/raw", params={**query, "path": "trial.log"})

    assert listed.status_code == 200, listed.text
    resolved = {row["trial_name"]: row["resolved"] for row in listed.json()}
    assert resolved[TRIAL_DIR] is True
    assert resolved["regex-log__8i9dHSu"] is False
    assert log.status_code == 200
    assert log.json()["content"] == JOB_LOG
    assert progress.status_code == 200
    assert progress.json()["total"] == PROGRESS["total"]
    assert files.status_code == 200
    by_path = {file["path"]: file["size"] for file in files.json()}
    assert by_path["trial.log"] == len(TRIAL_LOG)
    assert "verifier/test-stdout.txt" in by_path
    assert raw.status_code == 200
    assert raw.json()["content"] == TRIAL_LOG


def test_trace_reads_the_span_files_in_the_span_directory(stores):
    results, spans = stores
    source = _run_directory(results)
    _write(spans / f"{SESSION_ID}-0000000000000001.jsonl", TRACE_JSONL)
    _write(spans / "another-trace-0000000000000001.jsonl", "not json\n")
    with TestClient(create_app()) as client:
        id = _insert(client, source)

        response = client.get(f"/api/runs/{id}/trace", params={"trial": TRIAL_DIR})

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["trace_id"] == SESSION_ID
    assert [node["span_id"] for node in body["nodes"]] == ["turn0001", "llm00001"]


def test_a_symlink_out_of_the_run_directory_is_not_served(stores, tmp_path):
    results, _ = stores
    source = _run_directory(results)
    outside = tmp_path / "secret.txt"
    outside.write_text(OUTSIDE_SECRET)
    link = source / "jobs" / RUN_ID / TRIAL_DIR / "leak.txt"
    link.symlink_to(outside)
    with TestClient(create_app()) as client:
        id = _insert(client, source)
        query = {"task": "terminal-bench/fix-git"}

        files = client.get(f"/api/runs/{id}/problems/files", params=query)
        raw = client.get(f"/api/runs/{id}/problems/raw", params={**query, "path": "leak.txt"})

    assert "leak.txt" not in {file["path"] for file in files.json()}
    assert OUTSIDE_SECRET not in raw.text
    assert raw.status_code == 404


def test_a_fixed_artifact_name_that_links_out_is_not_served(stores, tmp_path):
    """The run log is read by name, without the listing in front, so the read itself refuses."""
    results, _ = stores
    source = _run_directory(results)
    outside = tmp_path / "secret.txt"
    outside.write_text(OUTSIDE_SECRET)
    log = source / "jobs" / RUN_ID / "job.log"
    log.unlink()
    log.symlink_to(outside)
    with TestClient(create_app()) as client:
        id = _insert(client, source)

        response = client.get(f"/api/runs/{id}/log")

    assert response.status_code == 404
    assert OUTSIDE_SECRET not in response.text


def test_a_source_uri_outside_the_results_directory_is_404(stores, tmp_path):
    source = _run_directory(tmp_path / "not-results")
    with TestClient(create_app()) as client:
        id = _insert(client, source)

        response = client.get(f"/api/runs/{id}/log")

    assert response.status_code == 404
    assert JOB_LOG not in response.text


def test_a_missing_artifact_is_404_and_a_missing_trial_lists_empty(stores):
    """A run still going has written nothing yet. It reads as empty, not as an error."""
    results, _ = stores
    source = results / RUN_ID
    _write(source / "jobs" / RUN_ID / "result.json", JOB_RESULT)
    with TestClient(create_app()) as client:
        id = _insert(client, source)

        log = client.get(f"/api/runs/{id}/log")
        files = client.get(
            f"/api/runs/{id}/problems/files", params={"task": "terminal-bench/fix-git"}
        )

    assert log.status_code == 404
    assert files.status_code == 200
    assert files.json() == []


def test_local_reads_succeed_without_google_credentials(stores):
    """The fixture makes `google.auth.default` fail, as on a server with no GCS."""
    results, _ = stores
    source = _run_directory(results)
    with TestClient(create_app()) as client:
        id = _insert(client, source)

        response = client.get(f"/api/runs/{id}/log")

    assert response.status_code == 200
    assert response.json()["content"] == JOB_LOG


def test_spans_can_stay_on_gcs_while_results_are_local(monkeypatch, stores):
    monkeypatch.setenv("AGENT_TRACE_URI", "gcs://example-agent-traces/spans")
    get_settings.cache_clear()
    with TestClient(create_app()) as client:
        assert isinstance(client.app.state.gcs, LocalDirectory)
        assert not isinstance(client.app.state.trace_gcs, LocalDirectory)
        assert client.app.state.trace_source_uri == "gs://example-agent-traces/spans"
