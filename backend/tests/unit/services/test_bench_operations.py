"""The surface the layers above bench see.

This file guards one thing: services/runs.py and the routers above it do not know harbor, k8s or
Cloud Logging. bench uses those three and passes only domain types upward.
"""

import threading

import pytest
from kubernetes_asyncio.config import ConfigException

from studio.core.config import IN_CLUSTER, Settings
from studio.core.errors import AppError, Conflict, NotFound, ValidationFailed
from studio.services import bench, execution_clusters

RUN = "run-abc"
PROD = "agent-studio-prod"
PROD_CLUSTER = {
    "name": PROD,
    "endpoint": "gke-prod.us-central1.gke.goog",
    "max_workflow_runs": 50,
    "harbor_gke_project": "example-agent-studio-prod",
    "harbor_gke_region": "us-central1",
    "harbor_gke_cluster": "agent-studio-prod",
    "max_total_concurrent_trials": 100,
}


@pytest.fixture(autouse=True)
def settings(monkeypatch):
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    fixed = Settings(
        _env_file=None,
        gcp_project="example-project-dev",
        k8s_namespace="bench",
        k8s_job_service_account="harbor-runner",
        harbor_job_image="ar/harbor-runner:t",
        harbor_agent="studio_agents.ap:ApAgent",
        harbor_results_uri="gs://b/runs",
        harbor_gke_project="p",
        harbor_gke_cluster="c",
        harbor_gke_region="r",
        harbor_task_namespace="bench",
        harbor_gke_registry_location="r",
        harbor_gke_registry="reg",
        execution_clusters=[PROD_CLUSTER],
    )
    monkeypatch.setattr(bench, "get_settings", lambda: fixed)
    return fixed


class Calls:
    """Record how bench called the adapters.

    Only the functions bench actually calls are swapped, not whole modules; replacing a module
    would mean mimicking every type and exception the adapter exposes, breaking as that list grows.
    """

    def __init__(self, monkeypatch, *, phase="running", missing=False):
        self.submitted = None
        self.deleted = None
        self.servers: list[tuple[str, str | None]] = []

        def status(name):
            if missing:
                raise bench.k8s.JobNotFound("gone", status=404)
            return bench.k8s.JobStatus(name=name, phase=phase, uid="uid-1")

        async def submit_job(request, *, namespace=None, server=None):
            self.servers.append(("submit_job", _host(server)))
            self.submitted = (request, namespace)
            return status(request.name)

        async def get_job_status(name, *, namespace=None, server=None):
            self.servers.append(("get_job_status", _host(server)))
            return status(name)

        async def delete_job(name, *, namespace=None, server=None):
            self.servers.append(("delete_job", _host(server)))
            if missing:
                raise bench.k8s.JobNotFound("gone", status=404)
            self.deleted = (name, namespace)

        monkeypatch.setattr(bench.k8s, "submit_job", submit_job)
        monkeypatch.setattr(bench.k8s, "get_job_status", get_job_status)
        monkeypatch.setattr(bench.k8s, "delete_job", delete_job)


def _host(server):
    return None if server is None else server.host


def start_kwargs(**over):
    base = {
        "cluster": IN_CLUSTER,
        "run_id": RUN,
        "agent": "oracle",
        "model": "none",
        "dataset": "hello-world",
        "dataset_version": "1.0",
        "task_names": ["hello-world"],
    }
    return base | over


async def test_start_returns_a_domain_type_not_a_k8s_one(monkeypatch):
    """If callers received JobStatus, k8s would leak out of this layer."""
    Calls(monkeypatch)

    run = await bench.start(**start_kwargs())

    assert isinstance(run, bench.BenchRun)
    assert run.run_id == RUN


async def test_start_submits_to_the_configured_namespace(monkeypatch):
    """The namespace comes from deployment settings, not the caller; the layers above need not
    know it."""
    calls = Calls(monkeypatch)

    await bench.start(**start_kwargs())

    request, namespace = calls.submitted
    assert namespace == "bench"
    assert request.name == RUN


@pytest.mark.parametrize(
    ("job_phase", "expected"),
    [
        ("pending", bench.BenchPhase.PENDING),
        ("running", bench.BenchPhase.RUNNING),
        ("succeeded", bench.BenchPhase.SUCCEEDED),
        ("failed", bench.BenchPhase.FAILED),
    ],
)
async def test_get_maps_every_k8s_phase_to_a_bench_phase(monkeypatch, job_phase, expected):
    """A missing status would reach callers as is and leak k8s vocabulary."""
    Calls(monkeypatch, phase=job_phase)

    assert (await bench.get(RUN, IN_CLUSTER)).phase is expected


async def test_get_raises_not_found_when_the_run_is_gone(monkeypatch):
    """The adapter raises JobNotFound; catching it would make callers know k8s exceptions."""

    Calls(monkeypatch, missing=True)

    with pytest.raises(NotFound, match=RUN):
        await bench.get(RUN, IN_CLUSTER)


async def test_read_logs_goes_to_cloud_logging_for_this_run(monkeypatch):
    """A finished run's pod log is gone, and Cloud Logging holds the lasting copy."""
    seen = {}

    def fake_read(run_id, *, run_id_label, namespace=None, limit=None):
        seen["args"] = (run_id, run_id_label, namespace, limit)
        return ["첫째", "둘째"]

    monkeypatch.setattr(bench.cloud_logging, "read_run_logs", fake_read)

    assert await bench.read_logs(RUN, limit=5) == ["첫째", "둘째"]
    # The label name is passed from bench. If the reader kept its own copy and only the writer
    # changed, the query would match nothing and quietly return an empty list.
    assert seen["args"] == (RUN, bench.RUN_ID_LABEL, "bench", 5)


async def test_stop_deletes_the_job(monkeypatch):
    calls = Calls(monkeypatch)

    await bench.stop(RUN, IN_CLUSTER)

    assert calls.deleted == (RUN, "bench")


async def test_stop_raises_not_found_when_the_run_is_gone(monkeypatch):
    Calls(monkeypatch, missing=True)

    with pytest.raises(NotFound, match=RUN):
        await bench.stop(RUN, IN_CLUSTER)


def test_bench_phase_values_are_the_strings_the_api_puts_on_the_wire():
    """A StrEnum, so this value goes into responses as is, and it is the string the frontend reads.

    Pinned with literals: comparing against the constants would pass whatever the values became,
    letting the API contract drift while this test passes.
    """
    assert [phase.value for phase in bench.BenchPhase] == [
        "pending",
        "running",
        "succeeded",
        "failed",
    ]


def test_every_k8s_phase_has_a_bench_phase():
    """A status added to the adapter would make get() die with KeyError; catch that here.

    The layers above must know only BenchPhase, so a value missing from the mapping breaches the
    boundary.
    """
    assert set(bench.k8s.JobPhase) == set(bench._PHASE_BY_JOB_PHASE)


async def test_start_raises_conflict_when_the_run_id_is_taken(monkeypatch):
    """The adapter raises JobAlreadyExists; passed up as is, callers would catch a k8s exception.

    get and stop translate to NotFound, so leaving start out would breach the boundary in one place.
    """

    async def taken(request, *, namespace=None, server=None):
        raise bench.k8s.JobAlreadyExists("dup", status=409)

    monkeypatch.setattr(bench.k8s, "submit_job", taken)

    with pytest.raises(Conflict, match=RUN):
        await bench.start(**start_kwargs())


async def test_read_logs_does_not_block_the_event_loop(monkeypatch):
    """cloud_logging calls a synchronous GCP client. Run on the loop, it would stall every other
    request for the round trip, and uvicorn runs without --workers, so there is only one loop.

    The check is that the call happens off the loop's thread.
    """
    seen = {}

    def fake_read(run_id, *, run_id_label, namespace=None, limit=None):
        seen["thread"] = threading.current_thread().ident
        return []

    monkeypatch.setattr(bench.cloud_logging, "read_run_logs", fake_read)

    await bench.read_logs(RUN)

    assert seen["thread"] != threading.current_thread().ident


async def test_upstream_failure_keeps_its_cause_instead_of_a_scrubbed_500(monkeypatch):
    """The adapter gives 5xx as KubernetesError, which is not an AppError and would fall into the
    catch-all as a 500 with its reason erased (`_unhandled` in errors.py), indistinguishable from a
    server bug for the client.

    KubernetesError keeps status so callers can judge whether the failure is worth retrying; that
    judgment is made here.
    """

    async def upstream(request, *, namespace=None, server=None):
        raise bench.k8s.KubernetesError("503 Service Unavailable", status=503)

    monkeypatch.setattr(bench.k8s, "submit_job", upstream)

    with pytest.raises(bench.BenchUpstreamError) as caught:
        await bench.start(**start_kwargs())
    assert caught.value.status_code == 503
    assert isinstance(caught.value, AppError)


async def test_a_rejected_manifest_is_the_requests_fault_not_the_servers(monkeypatch):
    """When the API server rejects with 4xx the fix is on the request side; a 500 would hide
    that."""

    async def rejected(request, *, namespace=None, server=None):
        raise bench.k8s.KubernetesError("422 Unprocessable Entity", status=422)

    monkeypatch.setattr(bench.k8s, "submit_job", rejected)

    with pytest.raises(ValidationFailed):
        await bench.start(**start_kwargs())


@pytest.mark.parametrize("status", [401, 403])
async def test_our_own_cluster_credentials_are_not_the_requests_fault(monkeypatch, status):
    """401 and 403 mean our own credentials fall short, so there is nothing for the requester to
    fix.

    A 422 would erase from the response that the fix is in the deployment. Since this layer also
    creates Secrets, not every 4xx is a manifest rejection. Matches the log store path
    (`_upstream_status`), which folds 4xx for the same reason.
    """

    async def denied(request, *, namespace=None, server=None):
        raise bench.k8s.KubernetesError(f"{status} Forbidden", status=status)

    monkeypatch.setattr(bench.k8s, "submit_job", denied)

    with pytest.raises(bench.BenchUpstreamError) as caught:
        await bench.start(**start_kwargs())
    assert caught.value.status_code == 502


async def test_get_and_stop_translate_upstream_failures_too(monkeypatch):
    """With translation only in start, the other three would quietly return 500."""

    async def upstream(name, *, namespace=None, server=None):
        raise bench.k8s.KubernetesError("500", status=500)

    monkeypatch.setattr(bench.k8s, "get_job_status", upstream)
    monkeypatch.setattr(bench.k8s, "delete_job", upstream)

    for call in (bench.get(RUN, IN_CLUSTER), bench.stop(RUN, IN_CLUSTER)):
        with pytest.raises(bench.BenchUpstreamError):
            await call


async def test_read_logs_translates_cloud_logging_failures(monkeypatch):
    """google.api_core errors are not AppError either; an IAM error would become a bare 500."""
    from google.api_core import exceptions as gexc

    def denied(run_id, *, run_id_label, namespace=None, limit=None):
        raise gexc.PermissionDenied("no logging access")

    monkeypatch.setattr(bench.cloud_logging, "read_run_logs", denied)

    with pytest.raises(bench.BenchUpstreamError, match="no logging access"):
        await bench.read_logs(RUN)


async def test_our_own_logging_permission_gap_is_not_the_requesters_fault(monkeypatch):
    """PermissionDenied.code is 403. `_app_error` in `errors.py` sends it as the response status,
    so without folding, the server service account's missing IAM would read as the requester's
    permission problem.
    """
    from google.api_core import exceptions as gexc

    def denied(run_id, *, run_id_label, namespace=None, limit=None):
        raise gexc.PermissionDenied("no logging access")

    monkeypatch.setattr(bench.cloud_logging, "read_run_logs", denied)

    with pytest.raises(bench.BenchUpstreamError) as caught:
        await bench.read_logs(RUN)
    assert caught.value.status_code == 502


async def test_a_logging_outage_keeps_its_retryable_status(monkeypatch):
    """5xx is not folded: 503 versus 500 is the only basis for whether a retry is worthwhile."""
    from google.api_core import exceptions as gexc

    def down(run_id, *, run_id_label, namespace=None, limit=None):
        raise gexc.ServiceUnavailable("logging is down")

    monkeypatch.setattr(bench.cloud_logging, "read_run_logs", down)

    with pytest.raises(bench.BenchUpstreamError) as caught:
        await bench.read_logs(RUN)
    assert caught.value.status_code == 503


async def test_a_transport_failure_with_no_status_falls_back_to_bad_gateway(monkeypatch):
    """Transport failures have no code, as with Unknown.code and RetryError."""
    from google.api_core import exceptions as gexc

    def broken(run_id, *, run_id_label, namespace=None, limit=None):
        raise gexc.Unknown("connection reset")

    monkeypatch.setattr(bench.cloud_logging, "read_run_logs", broken)

    with pytest.raises(bench.BenchUpstreamError) as caught:
        await bench.read_logs(RUN)
    assert caught.value.status_code == 502


# ── Per-run Secret assembly: this layer decides order and compensation ────────


class SecretCalls:
    """Mimics the secrets provider, recording what bench called and in what order."""

    def __init__(self, monkeypatch, *, create_error=None, own_error=None):
        self.order: list[str] = []
        self.created: tuple | None = None
        self.owned: tuple | None = None
        self.deleted: str | None = None
        self.servers: list[tuple[str, str | None]] = []

        async def create_secret(name, data, *, labels=None, namespace=None, server=None):
            self.servers.append(("create_secret", _host(server)))
            self.order.append("create_secret")
            if create_error:
                raise create_error
            self.created = (name, data, labels, namespace)

        async def own_secret(name, *, owner_uid, namespace=None, server=None):
            self.servers.append(("own_secret", _host(server)))
            self.order.append("own_secret")
            if own_error:
                raise own_error
            self.owned = (name, owner_uid, namespace)

        async def delete_secret(name, *, namespace=None, server=None):
            self.servers.append(("delete_secret", _host(server)))
            self.order.append("delete_secret")
            self.deleted = name

        monkeypatch.setattr(bench.k8s, "create_secret", create_secret)
        monkeypatch.setattr(bench.k8s, "own_secret", own_secret)
        monkeypatch.setattr(bench.k8s, "delete_secret", delete_secret)


def _submit_order(monkeypatch, calls: SecretCalls):
    """Record in the same list when submit_job was called."""
    original = bench.k8s.submit_job

    async def submit_job(request, *, namespace=None, server=None):
        calls.order.append("submit_job")
        return await original(request, namespace=namespace, server=server)

    monkeypatch.setattr(bench.k8s, "submit_job", submit_job)


async def test_the_secret_exists_before_the_job_that_reads_it(monkeypatch):
    """If the Job came first, its pod would wait to start while referencing a missing Secret.

    Creating the Secret first removes that window, so the Job is always created complete.
    """
    Calls(monkeypatch)
    calls = SecretCalls(monkeypatch)
    _submit_order(monkeypatch, calls)

    await bench.start(**start_kwargs(model_env={"OPENROUTER_API_KEY": "sk"}))

    assert calls.order == ["create_secret", "submit_job", "own_secret"]


async def test_the_job_owns_the_secret_so_k8s_reclaims_it(monkeypatch):
    """The owner can be attached only after the Job exists, since ownerReference needs its uid.

    Without it, the Secret holding the key would outlive the Job once TTL removes it.
    """
    Calls(monkeypatch)
    calls = SecretCalls(monkeypatch)

    await bench.start(**start_kwargs(model_env={"OPENROUTER_API_KEY": "sk"}))

    name, data, labels, _ = calls.created
    assert (name, data) == (RUN, {"OPENROUTER_API_KEY": "sk"})
    assert labels == {bench.RUN_ID_LABEL: RUN}
    assert calls.owned[:2] == (RUN, "uid-1")


async def test_no_model_env_touches_no_secret(monkeypatch):
    """Runs that call no model, like oracle, need no Secret."""
    Calls(monkeypatch)
    calls = SecretCalls(monkeypatch)

    await bench.start(**start_kwargs())

    assert calls.order == []


async def test_a_failed_job_takes_its_secret_with_it(monkeypatch):
    """A Secret without its Job would leave the key-holding Secret ownerless; roll it back."""
    calls = SecretCalls(monkeypatch)

    async def rejected(request, *, namespace=None, server=None):
        raise bench.k8s.KubernetesError("422", status=422)

    monkeypatch.setattr(bench.k8s, "submit_job", rejected)

    with pytest.raises(ValidationFailed):
        await bench.start(**start_kwargs(model_env={"OPENROUTER_API_KEY": "sk"}))

    assert calls.deleted == RUN


async def test_a_failed_ownership_undoes_both(monkeypatch):
    """Without an owner the Secret is orphaned once the Job goes; roll both back."""
    jobs = Calls(monkeypatch)
    calls = SecretCalls(monkeypatch, own_error=bench.k8s.KubernetesError("403", status=403))

    with pytest.raises(bench.BenchUpstreamError):
        await bench.start(**start_kwargs(model_env={"OPENROUTER_API_KEY": "sk"}))

    assert jobs.deleted == (RUN, "bench")
    assert calls.deleted == RUN


async def test_purge_deletes_the_job_and_the_secret(monkeypatch):
    """Deletion clears both left in the cluster; clearing one would leave traces of the deleted
    run."""
    calls = Calls(monkeypatch)
    secrets = SecretCalls(monkeypatch)

    await bench.purge(RUN, IN_CLUSTER)

    assert calls.deleted == (RUN, "bench")
    assert secrets.deleted == RUN


async def test_purge_skips_a_job_that_is_already_gone(monkeypatch):
    """The Job being already gone through TTL is normal; treating that as failure would block
    deleting the row."""
    Calls(monkeypatch, missing=True)
    secrets = SecretCalls(monkeypatch)

    await bench.purge(RUN, IN_CLUSTER)

    assert secrets.deleted == RUN


async def test_purge_surfaces_a_cluster_failure(monkeypatch):
    """Mistaking it for deleted would leave the Secret with the model key; only 404 reads as
    gone."""
    Calls(monkeypatch)

    async def forbidden(name, *, namespace=None, server=None):
        raise bench.k8s.KubernetesError("secrets is forbidden", status=403)

    monkeypatch.setattr(bench.k8s, "delete_secret", forbidden)

    with pytest.raises(bench.BenchUpstreamError) as caught:
        await bench.purge(RUN, IN_CLUSTER)
    assert caught.value.status_code == 502


async def test_purge_translates_a_cluster_it_cannot_reach(monkeypatch):
    """Missing connection info or a failure to connect is not a KubernetesError; untranslated it
    would become a 500 with its reason erased."""

    async def unreachable(name, *, namespace=None, server=None):
        raise ConfigException("no kubeconfig")

    monkeypatch.setattr(bench.k8s, "delete_job", unreachable)

    with pytest.raises(bench.BenchUpstreamError) as caught:
        await bench.purge(RUN, IN_CLUSTER)
    assert caught.value.status_code == 503


async def test_purge_leaves_the_cluster_alone_in_demo(monkeypatch):
    """Preview deployments cannot create Jobs, so all history is seed fixtures. Trying to clean up
    would send a 403 out as 502 and block deletion on screen."""
    monkeypatch.setattr(bench, "get_settings", lambda: Settings(_env_file=None, env="demo"))
    calls = Calls(monkeypatch)
    secrets = SecretCalls(monkeypatch)

    await bench.purge(RUN, IN_CLUSTER)

    assert calls.deleted is None
    assert secrets.order == []


async def test_a_submission_to_another_cluster_creates_the_secret_and_job_there(monkeypatch):
    jobs = Calls(monkeypatch)
    secrets = SecretCalls(monkeypatch)

    await bench.start(**start_kwargs(cluster=PROD, model_env={"OPENROUTER_API_KEY": "sk"}))

    host = PROD_CLUSTER["endpoint"]
    assert jobs.servers == [("submit_job", host)]
    assert secrets.servers == [("create_secret", host), ("own_secret", host)]


async def test_an_in_cluster_submission_and_its_later_calls_name_no_server(monkeypatch):
    jobs = Calls(monkeypatch)
    secrets = SecretCalls(monkeypatch)

    await bench.start(**start_kwargs(model_env={"OPENROUTER_API_KEY": "sk"}))
    await bench.get(RUN, IN_CLUSTER)
    await bench.stop(RUN, IN_CLUSTER)
    await bench.purge(RUN, IN_CLUSTER)
    await bench.discard(RUN, IN_CLUSTER)

    assert {host for _, host in jobs.servers + secrets.servers} == {None}


async def test_a_rejected_job_takes_its_secret_back_on_the_same_cluster(monkeypatch):
    secrets = SecretCalls(monkeypatch)

    async def rejected(request, *, namespace=None, server=None):
        raise bench.k8s.KubernetesError("422", status=422)

    monkeypatch.setattr(bench.k8s, "submit_job", rejected)

    with pytest.raises(ValidationFailed):
        await bench.start(**start_kwargs(cluster=PROD, model_env={"OPENROUTER_API_KEY": "sk"}))

    assert secrets.servers[-1] == ("delete_secret", PROD_CLUSTER["endpoint"])


async def test_discard_goes_to_the_cluster_it_is_given(monkeypatch):
    jobs = Calls(monkeypatch)
    secrets = SecretCalls(monkeypatch)

    await bench.discard(RUN, PROD)

    host = PROD_CLUSTER["endpoint"]
    assert jobs.servers == [("delete_job", host)]
    assert secrets.servers == [("delete_secret", host)]


async def test_get_stop_and_purge_go_to_the_cluster_they_are_given(monkeypatch):
    jobs = Calls(monkeypatch)
    secrets = SecretCalls(monkeypatch)

    await bench.get(RUN, PROD)
    await bench.stop(RUN, PROD)
    await bench.purge(RUN, PROD)

    assert {host for _, host in jobs.servers + secrets.servers} == {PROD_CLUSTER["endpoint"]}


@pytest.mark.parametrize("call", [bench.get, bench.stop, bench.purge])
async def test_a_cluster_the_deployment_no_longer_offers_is_unreachable(monkeypatch, call):
    """It did not confirm the Job is gone; the same 503 as an unreachable cluster."""
    Calls(monkeypatch)
    SecretCalls(monkeypatch)

    with pytest.raises(bench.BenchUpstreamError) as caught:
        await call(RUN, "removed-cluster")

    assert caught.value.status_code == 503
    assert isinstance(caught.value.__cause__, execution_clusters.UnknownCluster)


@pytest.fixture
def kubernetes(monkeypatch, settings):
    configured = settings.model_copy(
        update={"harbor_environment": "kubernetes", "execution_clusters": []}
    )
    monkeypatch.setattr(bench, "get_settings", lambda: configured)
    return configured


def _no_cloud_logging(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("kubernetes has no Cloud Logging")

    monkeypatch.setattr(bench.cloud_logging, "read_run_logs", forbidden)


async def test_kubernetes_read_logs_reads_the_job_pod_log(monkeypatch, kubernetes):
    """Without a GCP project Cloud Logging fails with LoggingNotConfigured."""
    _no_cloud_logging(monkeypatch)
    seen = {}

    async def fake_read(name, *, namespace=None, tail_lines=None, server=None):
        seen["args"] = (name, namespace, tail_lines, server)
        return "first\nsecond\nthird\n"

    monkeypatch.setattr(bench.k8s, "read_job_logs", fake_read)

    assert await bench.read_logs(RUN) == ["first", "second", "third"]
    # Without a limit it reads as many lines as Cloud Logging would return, not the whole log.
    assert seen["args"] == (RUN, "bench", bench.cloud_logging.DEFAULT_LIMIT, None)


async def test_kubernetes_read_logs_asks_the_pod_for_the_last_lines_only(monkeypatch, kubernetes):
    _no_cloud_logging(monkeypatch)
    seen = {}

    async def fake_read(name, *, namespace=None, tail_lines=None, server=None):
        seen["tail_lines"] = tail_lines
        return "second\nthird\n"

    monkeypatch.setattr(bench.k8s, "read_job_logs", fake_read)

    assert await bench.read_logs(RUN, limit=2) == ["second", "third"]
    assert seen["tail_lines"] == 2


async def test_kubernetes_read_logs_splits_only_where_the_pod_log_counts_lines(
    monkeypatch, kubernetes
):
    """Progress bars write "\r". The kubelet's `tail_lines` counts by "\n" only."""
    _no_cloud_logging(monkeypatch)

    async def fake_read(name, *, namespace=None, tail_lines=None, server=None):
        return "Downloading 10%\r20%\r30%\ndone\n"

    monkeypatch.setattr(bench.k8s, "read_job_logs", fake_read)

    assert await bench.read_logs(RUN, limit=2) == ["Downloading 10%\r20%\r30%", "done"]


async def test_kubernetes_read_logs_of_an_empty_pod_log_is_empty(monkeypatch, kubernetes):
    _no_cloud_logging(monkeypatch)

    async def fake_read(name, *, namespace=None, tail_lines=None, server=None):
        return ""

    monkeypatch.setattr(bench.k8s, "read_job_logs", fake_read)

    assert await bench.read_logs(RUN) == []


async def test_kubernetes_read_logs_of_a_run_without_a_pod_is_not_found(monkeypatch, kubernetes):
    _no_cloud_logging(monkeypatch)

    async def no_pod(name, *, namespace=None, tail_lines=None, server=None):
        raise bench.k8s.JobNotFound("no pod", status=404)

    monkeypatch.setattr(bench.k8s, "read_job_logs", no_pod)

    with pytest.raises(NotFound, match=RUN):
        await bench.read_logs(RUN)


async def test_kubernetes_read_logs_translates_a_cluster_failure(monkeypatch, kubernetes):
    _no_cloud_logging(monkeypatch)

    async def down(name, *, namespace=None, tail_lines=None, server=None):
        raise bench.k8s.KubernetesError("api server down", status=503)

    monkeypatch.setattr(bench.k8s, "read_job_logs", down)

    with pytest.raises(bench.BenchUpstreamError) as caught:
        await bench.read_logs(RUN)
    assert caught.value.status_code == 503


async def test_the_waiting_reason_of_a_run_without_a_job_is_none(monkeypatch, kubernetes):
    async def gone(name, *, namespace=None, server=None):
        raise bench.k8s.JobNotFound(f"job {name} not found", status=404)

    monkeypatch.setattr(bench.k8s, "job_pod_waiting_reason", gone)

    assert await bench.pod_waiting_reason(RUN) is None


async def test_the_exit_reason_of_a_run_without_a_job_is_none(monkeypatch, kubernetes):
    async def gone(name, *, namespace=None, server=None):
        raise bench.k8s.JobNotFound(f"job {name} not found", status=404)

    monkeypatch.setattr(bench.k8s, "job_pod_exit_reason", gone)

    assert await bench.pod_exit_reason(RUN) is None


async def test_the_exit_reason_comes_from_the_job_pod(monkeypatch, kubernetes):
    seen = {}

    async def ended(name, *, namespace=None, server=None):
        seen["args"] = (name, namespace)
        return "Error (exit code 1)"

    monkeypatch.setattr(bench.k8s, "job_pod_exit_reason", ended)

    assert await bench.pod_exit_reason(RUN) == "Error (exit code 1)"
    assert seen["args"] == (RUN, "bench")


async def test_the_waiting_reason_says_when_the_server_may_not_read_pods(monkeypatch, kubernetes):
    """A Role without `pods list` is the deployment's to fix, so it is a 502, not a 422."""

    async def forbidden(name, *, namespace=None, server=None):
        raise bench.k8s.KubernetesError("pods is forbidden", status=403)

    monkeypatch.setattr(bench.k8s, "job_pod_waiting_reason", forbidden)

    with pytest.raises(bench.BenchUpstreamError) as caught:
        await bench.pod_waiting_reason(RUN)
    assert caught.value.status_code == 502


async def test_the_waiting_reason_of_an_unreachable_cluster_is_503(monkeypatch, kubernetes):
    async def unreachable(name, *, namespace=None, server=None):
        raise ConfigException("no kubeconfig")

    monkeypatch.setattr(bench.k8s, "job_pod_waiting_reason", unreachable)

    with pytest.raises(bench.BenchUpstreamError) as caught:
        await bench.pod_waiting_reason(RUN)
    assert caught.value.status_code == 503
