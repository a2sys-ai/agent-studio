from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import MagicMock

import aiohttp
import pytest
from kubernetes_asyncio import client
from kubernetes_asyncio.client.rest import ApiException
from kubernetes_asyncio.config import ConfigException

from studio.providers import k8s
from studio.providers.k8s import JobAlreadyExists, JobNotFound, KubernetesError, cluster


def _no_service_account(**kwargs):
    raise ConfigException("not running in a cluster")


async def _unexpected_kubeconfig(**kwargs):
    raise AssertionError("kubeconfig must not be read when in-cluster credentials exist")


async def _noop() -> None:
    return None


async def test_in_cluster_credentials_are_used_when_available(monkeypatch):
    loaded = []
    monkeypatch.setattr(cluster.config, "load_incluster_config", lambda **kw: loaded.append("sa"))
    monkeypatch.setattr(cluster.config, "load_kube_config", _unexpected_kubeconfig)

    await cluster.load_cluster_config()

    assert loaded == ["sa"]


async def test_kubeconfig_is_read_outside_the_cluster(monkeypatch):
    """There is no ServiceAccount locally; without the fallback developers cannot reach a
    cluster."""
    loaded = []

    async def _kubeconfig(**kwargs):
        loaded.append("kubeconfig")

    monkeypatch.setattr(cluster.config, "load_incluster_config", _no_service_account)
    monkeypatch.setattr(cluster.config, "load_kube_config", _kubeconfig)

    await cluster.load_cluster_config()

    assert loaded == ["kubeconfig"]


async def test_the_api_handles_are_typed_and_close_their_session(monkeypatch):
    """An unclosed session leaves an aiohttp connection behind for every Job submitted."""
    monkeypatch.setattr(cluster, "load_cluster_config", _noop)

    async with cluster.batch_api() as batch:
        assert isinstance(batch, client.BatchV1Api)
        session = batch.api_client.rest_client.pool_manager
    assert session.closed

    async with cluster.core_api() as core:
        assert isinstance(core, client.CoreV1Api)
        session = core.api_client.rest_client.pool_manager
    assert session.closed


@cluster.translates_api_errors
async def _failing_call(status: int):
    raise ApiException(status=status, reason="from the api server")


@cluster.translates_api_errors
async def _passing_call():
    return "done"


async def test_a_missing_object_becomes_job_not_found():
    with pytest.raises(JobNotFound):
        await _failing_call(404)


async def test_a_duplicate_name_becomes_job_already_exists():
    with pytest.raises(JobAlreadyExists):
        await _failing_call(409)


async def test_other_api_failures_keep_the_status_code():
    """Callers need the status code to decide whether the failure is worth retrying."""
    with pytest.raises(KubernetesError) as raised:
        await _failing_call(503)

    assert raised.value.status == 503


async def test_job_not_found_is_a_kubernetes_error():
    """Callers must be able to catch it in one line without knowing each exception."""
    with pytest.raises(KubernetesError):
        await _failing_call(404)


async def test_successful_calls_pass_through_untouched():
    assert await _passing_call() == "done"


@cluster.translates_api_errors
async def _rejected_call():
    raise ApiException(status=400, reason="Bad Request")


async def test_the_api_message_is_kept_as_detail_not_in_the_text():
    """The rejection reason goes only into detail. The message reaches the bench response, so it
    carries no cluster internals."""

    @cluster.translates_api_errors
    async def rejected():
        exc = ApiException(status=400, reason="Bad Request")
        exc.body = '{"message": "ephemeral-storage is higher than the Autopilot maximum of 10Gi"}'
        raise exc

    with pytest.raises(cluster.KubernetesError) as caught:
        await rejected()
    assert str(caught.value) == "400 Bad Request"
    assert caught.value.detail == "ephemeral-storage is higher than the Autopilot maximum of 10Gi"
    with pytest.raises(cluster.KubernetesError) as plain:
        await _rejected_call()
    assert plain.value.detail is None


async def _token() -> str:
    return "t0k"


@pytest.fixture
def default_config(monkeypatch):
    """Another test may have changed the global default by reading a kubeconfig, so pin it."""
    monkeypatch.setattr(
        client.Configuration, "_default", client.Configuration(host="http://default.test")
    )


async def test_without_a_server_the_in_cluster_config_is_loaded(monkeypatch, default_config):
    loaded = []

    async def _load() -> None:
        loaded.append("loaded")

    monkeypatch.setattr(cluster, "load_cluster_config", _load)

    async with cluster.core_api() as core:
        assert core.api_client.configuration.host == "http://default.test"

    assert loaded == ["loaded"]


async def test_with_a_server_the_client_points_at_its_host_with_its_token(
    monkeypatch, default_config
):
    async def _unexpected() -> None:
        raise AssertionError("the in-cluster config must not be loaded for another API server")

    monkeypatch.setattr(cluster, "load_cluster_config", _unexpected)

    async with cluster.core_api(cluster.ApiServer(host="gke-x.gke.goog", token=_token)) as core:
        conf = core.api_client.configuration
        assert conf.host == "https://gke-x.gke.goog"
        assert await conf.get_api_key_with_prefix("BearerToken") == "Bearer t0k"
        session = core.api_client.rest_client.pool_manager
    assert session.closed


async def test_a_failing_server_token_surfaces_from_the_connection(monkeypatch, default_config):
    """When no token can be obtained, `ClientError` propagates and becomes "cluster unreachable"."""

    class _TokenUnavailable(aiohttp.ClientError):
        pass

    async def _failing_token() -> str:
        raise _TokenUnavailable("no google token")

    sessions = []

    class _RecordingApiClient(client.ApiClient):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            sessions.append(self)

    monkeypatch.setattr(cluster.client, "ApiClient", _RecordingApiClient)

    with pytest.raises(_TokenUnavailable):
        async with cluster.core_api(cluster.ApiServer(host="gke-x.gke.goog", token=_failing_token)):
            pytest.fail("the connection must not open without a token")

    assert all(api.rest_client.pool_manager.closed for api in sessions)


async def test_a_server_token_does_not_leak_into_the_default_configuration(default_config):
    async with cluster.batch_api(cluster.ApiServer(host="gke-x.gke.goog", token=_token)):
        pass

    assert "BearerToken" not in client.Configuration.get_default_copy().api_key


class _Api:
    """A fake API returning each called method's value from `returns`, or an empty MagicMock."""

    def __init__(self, returns: dict) -> None:
        self._returns = returns

    def __getattr__(self, name):
        async def call(*args, **kwargs):
            return self._returns.get(name, MagicMock())

        return call


class _LogResponse:
    status = 200

    async def text(self) -> str:
        return "last line\n"


_JOB = client.V1Job(
    metadata=client.V1ObjectMeta(name="j", uid="u"),
    spec=client.V1JobSpec(
        selector=client.V1LabelSelector(match_labels={"job": "j"}),
        template=client.V1PodTemplateSpec(),
    ),
    status=client.V1JobStatus(active=1),
)
_POD = client.V1Pod(
    metadata=client.V1ObjectMeta(name="p", creation_timestamp=1, deletion_timestamp=None),
    spec=client.V1PodSpec(containers=[]),
    status=client.V1PodStatus(phase="Running"),
)
_STATEFUL_SET = client.V1StatefulSet(
    metadata=client.V1ObjectMeta(name="s", uid="u"),
    spec=client.V1StatefulSetSpec(
        service_name="s",
        selector=client.V1LabelSelector(match_labels={"app": "s"}),
        template=client.V1PodTemplateSpec(),
    ),
    status=client.V1StatefulSetStatus(replicas=1, ready_replicas=0),
)
_RETURNS = {
    "create_namespaced_job": _JOB,
    "read_namespaced_job": _JOB,
    "list_namespaced_pod": SimpleNamespace(items=[_POD]),
    "read_namespaced_pod_log": _LogResponse(),
    "create_namespaced_stateful_set": _STATEFUL_SET,
    "read_namespaced_stateful_set": _STATEFUL_SET,
}

_JOB_REQUEST = k8s.JobRequest(name="j", image="i", command=["c"])
_CALLS = {
    "submit_job": lambda **kw: k8s.submit_job(_JOB_REQUEST, **kw),
    "get_job_status": lambda **kw: k8s.get_job_status("j", **kw),
    "read_job_logs": lambda **kw: k8s.read_job_logs("j", **kw),
    "delete_job": lambda **kw: k8s.delete_job("j", **kw),
    "create_secret": lambda **kw: k8s.create_secret("s", {"k": "v"}, **kw),
    "own_secret": lambda **kw: k8s.own_secret("s", owner_uid="u", **kw),
    "delete_secret": lambda **kw: k8s.delete_secret("s", **kw),
}


@pytest.fixture
def servers_seen(monkeypatch) -> list:
    """Record the server passed each time an API handle is opened."""
    seen: list = []
    api = _Api(_RETURNS)

    def fake(kind: str):
        @asynccontextmanager
        async def opened(server=None):
            seen.append((kind, server))
            yield api

        return opened

    for kind in ("batch_api", "core_api", "apps_api"):
        monkeypatch.setattr(cluster, kind, fake(kind))
    return seen


@pytest.mark.parametrize("name", sorted(_CALLS))
async def test_every_public_function_passes_server_down(name, servers_seen):
    server = cluster.ApiServer(host="gke-x.gke.goog", token=_token)

    await _CALLS[name](server=server)

    assert servers_seen
    assert all(given is server for _, given in servers_seen)


@pytest.mark.parametrize("name", sorted(_CALLS))
async def test_without_a_server_every_function_asks_for_the_in_cluster_one(name, servers_seen):
    await _CALLS[name]()

    assert servers_seen
    assert all(given is None for _, given in servers_seen)
