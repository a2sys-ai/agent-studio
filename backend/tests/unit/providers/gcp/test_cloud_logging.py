import logging

import pytest

from studio.core.config import Settings
from studio.providers.gcp import cloud_logging


@pytest.fixture(autouse=True)
def settings(monkeypatch):
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    fixed = Settings(_env_file=None, gcp_project="example-project-dev", k8s_namespace="bench")
    monkeypatch.setattr(cloud_logging, "get_settings", lambda: fixed)
    return fixed


def test_filter_selects_one_runs_container_logs():
    """Select by the label on the Job pod. GKE moves pod labels under the k8s-pod/ prefix,
    so without the prefix nothing matches.
    """
    f = cloud_logging._build_filter("run-abc", run_id_label="run-id")

    assert 'resource.type="k8s_container"' in f
    assert 'resource.labels.namespace_name="bench"' in f
    assert 'labels."k8s-pod/run-id"="run-abc"' in f


def test_filter_uses_the_label_the_caller_names():
    """The label name is decided by whoever sets it on the Job; a copy here would silently drift."""
    f = cloud_logging._build_filter("run-abc", run_id_label="bench-run")

    assert 'labels."k8s-pod/bench-run"="run-abc"' in f


def test_filter_scopes_to_the_namespace_the_job_went_to():
    """If the Job went to another namespace, read that namespace's logs."""
    f = cloud_logging._build_filter("r", run_id_label="run-id", namespace="other")

    assert 'namespace_name="other"' in f


def test_a_run_id_that_carries_a_quote_stays_inside_the_literal():
    """Unescaped quotes would open the literal and let what follows read as syntax.

    Cloud Logging binds OR tighter than AND, so such a query becomes
    `type AND namespace AND (label OR injected)`, voiding the label clause and matching every
    container log in the namespace. run_id comes from the request and is not validated here.
    """
    f = cloud_logging._build_filter('a" OR severity>=DEFAULT', run_id_label="run-id")

    assert 'labels."k8s-pod/run-id"="a\\" OR severity>=DEFAULT"' in f
    assert f.count(" AND ") == 2
    assert " OR " not in f.replace('"a\\" OR severity>=DEFAULT"', "")


def test_a_run_id_ending_in_a_backslash_does_not_eat_the_closing_quote():
    """Without doubling backslashes first, a trailing backslash would escape the closing quote."""
    f = cloud_logging._build_filter("a\\", run_id_label="run-id")

    assert f.endswith('="a\\\\"')


def test_reads_entries_newest_last_so_output_reads_like_a_log(monkeypatch):
    """Entries are fetched newest first, but logs read naturally in time order."""

    class Entry:
        def __init__(self, payload):
            self.payload = payload

    class FakeClient:
        def __init__(self):
            self.filter_ = None

        def list_entries(self, filter_=None, order_by=None, max_results=None):
            self.filter_ = filter_
            return [Entry("셋째"), Entry("둘째"), Entry("첫째")]

    fake = FakeClient()
    monkeypatch.setattr(cloud_logging, "_client", lambda: fake)

    logs = cloud_logging.read_run_logs("run-abc", run_id_label="run-id")

    assert logs == ["첫째", "둘째", "셋째"]
    assert 'labels."k8s-pod/run-id"="run-abc"' in fake.filter_


def test_a_json_log_line_comes_back_as_json_not_a_python_repr(monkeypatch):
    """GKE lifts a one-line JSON container log into jsonPayload and the library returns a dict
    (google/cloud/logging_v2/StructEntry.payload). str() would give a single-quoted Python repr
    that readers cannot parse again; the pod log path (jobs.read_job_logs) avoids the same loss.
    """

    class Entry:
        def __init__(self, payload):
            self.payload = payload

    class FakeClient:
        def list_entries(self, filter_=None, order_by=None, max_results=None):
            return [Entry({"level": "info", "msg": "다 됐다"})]

    monkeypatch.setattr(cloud_logging, "_client", lambda: FakeClient())

    logs = cloud_logging.read_run_logs("run-abc", run_id_label="run-id")

    assert logs == ['{"level": "info", "msg": "다 됐다"}']


def test_unconfigured_project_is_refused(monkeypatch, caplog):
    """Without a project the client falls back to the ADC default, which is the wrong one locally.

    The missing env var name goes to the log, not the response: the handler puts AppError messages
    into the body as is (`_app_error` in errors.py), so it would reach the client.
    """
    monkeypatch.setattr(cloud_logging, "get_settings", lambda: Settings(_env_file=None))

    with (
        pytest.raises(cloud_logging.LoggingNotConfigured) as caught,
        caplog.at_level(logging.ERROR),
    ):
        cloud_logging.read_run_logs("run-abc", run_id_label="run-id")

    assert "GCP_PROJECT" not in str(caught.value)
    assert "GCP_PROJECT" in caplog.text
