from contextlib import asynccontextmanager
from datetime import UTC, datetime

import pytest
from kubernetes_asyncio.client import (
    V1ContainerState,
    V1ContainerStateRunning,
    V1ContainerStateTerminated,
    V1ContainerStateWaiting,
    V1ContainerStatus,
    V1Job,
    V1JobCondition,
    V1JobSpec,
    V1JobStatus,
    V1LabelSelector,
    V1ObjectMeta,
    V1Pod,
    V1PodCondition,
    V1PodList,
    V1PodStatus,
    V1PodTemplateSpec,
)
from kubernetes_asyncio.client.rest import ApiException

from studio.core.config import Settings
from studio.providers.k8s import (
    JobAlreadyExists,
    JobNotFound,
    JobPhase,
    JobRequest,
    KubernetesError,
    StorageClaim,
    jobs,
)

NAMESPACE = "benchmarks"
SERVICE_ACCOUNT = "harbor-runner"


@pytest.fixture(autouse=True)
def settings(monkeypatch):
    """namespace and ServiceAccount come from deployment settings, not arguments."""
    # A claim in the shell without its mount path would stop Settings from loading.
    monkeypatch.delenv("K8S_JOB_STORAGE_CLAIM", raising=False)
    fixed = Settings(
        _env_file=None,
        k8s_namespace=NAMESPACE,
        k8s_job_service_account=SERVICE_ACCOUNT,
    )
    monkeypatch.setattr(jobs, "get_settings", lambda: fixed)
    return fixed


class FakeBatchApi:
    """Mimics only the BatchV1Api methods this provider actually calls."""

    def __init__(self, job: V1Job | None = None, error: ApiException | None = None) -> None:
        self.job = job
        self.error = error
        self.created: V1Job | None = None
        self.namespace: str | None = None
        self.deleted: dict | None = None

    async def create_namespaced_job(self, namespace, body):
        self._maybe_fail()
        self.namespace = namespace
        self.created = body
        # The real API server fills in the uid of created objects, and the per-run Secret points at
        # it through ownerReference.
        body.metadata.uid = body.metadata.uid or JOB_UID
        return body

    async def read_namespaced_job(self, name, namespace):
        self._maybe_fail()
        self.namespace = namespace
        return self.job

    async def delete_namespaced_job(self, name, namespace, **kwargs):
        self._maybe_fail()
        self.deleted = {"name": name, "namespace": namespace, **kwargs}

    def _maybe_fail(self):
        if self.error is not None:
            raise self.error


class FakeCoreApi:
    """Mimics only the two CoreV1Api methods needed to read logs."""

    def __init__(self, pods: list[V1Pod], log: str = "", status: int = 200) -> None:
        self.pods = pods
        self.log = log
        self.status = status
        self.namespace: str | None = None
        self.listed_with: str | None = None
        self.read_with: dict | None = None

    async def list_namespaced_pod(self, namespace, label_selector=None):
        self.namespace = namespace
        self.listed_with = label_selector
        # Recording the selector but returning everything would let a wrong label pass.
        key, _, value = (label_selector or "").partition("=")
        return V1PodList(
            items=[pod for pod in self.pods if (pod.metadata.labels or {}).get(key) == value]
        )

    async def read_namespaced_pod_log(self, name, namespace, **kwargs):
        self.read_with = {"name": name, "namespace": namespace, **kwargs}
        # With _preload_content=False the library returns the response with the body untouched.
        assert kwargs.get("_preload_content") is False, "로그는 원문으로 읽어야 한다"
        return FakeResponse(self.status, self.log)

    # The per-run Secret. Tests fill secret_error to mimic a failure.
    #
    # BaseException because cancellation is included too: submit_job catches `except
    # BaseException` to cover CancelledError, and typing Exception here would deny that.
    secret_created: tuple | None = None
    secret_error: BaseException | None = None

    async def create_namespaced_secret(self, namespace, body):
        if self.secret_error is not None:
            raise self.secret_error
        self.secret_created = (namespace, body)
        return body


class FakeResponse:
    """Only what this provider uses from an aiohttp response; the body is unparsed raw text."""

    def __init__(self, status: int, body: str) -> None:
        self.status = status
        self._body = body

    async def text(self) -> str:
        return self._body


def use_batch(monkeypatch, api: FakeBatchApi) -> FakeBatchApi:
    @asynccontextmanager
    async def fake(server=None):
        yield api

    monkeypatch.setattr(jobs.cluster, "batch_api", fake)
    return api


def use_core(monkeypatch, api: FakeCoreApi) -> FakeCoreApi:
    @asynccontextmanager
    async def fake(server=None):
        yield api

    monkeypatch.setattr(jobs.cluster, "core_api", fake)
    return api


CREATED_AT = datetime(2026, 8, 2, 10, 0, tzinfo=UTC)

# The current Job's uid, and the uid of a previous Job that ran under the same name.
JOB_UID = "9c1f0e2a-this-job"
STALE_UID = "1a2b3c4d-previous-job"


def a_pod(
    name: str,
    *,
    job: str = "run-abc123",
    uid: str = JOB_UID,
    created: datetime = CREATED_AT,
    deleting: bool = False,
    phase: str = "Running",
) -> V1Pod:
    """A pod created by the Job controller, with the labels the selector matches.

    It carries both the name label and the uid label. A Job recreated under the same name has pods
    with the same name and a different uid, so which one selects makes the difference here.
    """
    return V1Pod(
        metadata=V1ObjectMeta(
            name=name,
            labels={jobs.JOB_NAME_LABEL: job, jobs.CONTROLLER_UID_LABEL: uid},
            creation_timestamp=created,
            # k8s sets this only on pods being deleted.
            deletion_timestamp=datetime(2026, 8, 2, 12, 0, tzinfo=UTC) if deleting else None,
        ),
        status=V1PodStatus(phase=phase),
    )


def a_request(**overrides) -> JobRequest:
    return JobRequest(
        **{
            "name": "run-abc123",
            "image": "harbor:1.2.3",
            "command": ["harbor", "run", "--agent", "acp"],
            **overrides,
        }
    )


async def submitted_job(monkeypatch, **overrides) -> V1Job:
    """Return the submitted V1Job; every test that checks the assembled result uses this."""
    api = use_batch(monkeypatch, FakeBatchApi())
    await jobs.submit_job(a_request(**overrides))
    return api.created


# ── namespace: the caller picks it, else the deployment setting applies ───────


async def test_the_configured_namespace_is_used_when_the_caller_omits_it(monkeypatch):
    api = use_batch(monkeypatch, FakeBatchApi())

    await jobs.submit_job(a_request())

    assert api.namespace == NAMESPACE


async def test_a_job_can_be_sent_to_another_namespace(monkeypatch):
    """The caller chooses the namespace; the k8s API takes it on every call."""
    api = use_batch(monkeypatch, FakeBatchApi())

    await jobs.submit_job(a_request(), namespace="scratch")

    assert api.namespace == "scratch"
    # The API server rejects requests whose path and manifest disagree.
    assert api.created.metadata.namespace == "scratch"


async def test_status_can_be_read_from_another_namespace(monkeypatch):
    api = use_batch(monkeypatch, FakeBatchApi(job=V1Job(metadata=V1ObjectMeta(name="run-abc123"))))

    await jobs.get_job_status("run-abc123", namespace="scratch")

    assert api.namespace == "scratch"


async def test_logs_can_be_read_from_another_namespace(monkeypatch):
    """Listing pods and reading the log must use the same namespace, or the pod is not found."""
    use_batch(monkeypatch, FakeBatchApi(job=a_job(V1JobStatus(active=1))))
    api = use_core(monkeypatch, FakeCoreApi([a_pod("run-abc123-x7k2p")]))

    await jobs.read_job_logs("run-abc123", namespace="scratch")

    assert api.namespace == "scratch"
    assert api.read_with["namespace"] == "scratch"


async def test_a_job_in_another_namespace_can_be_deleted(monkeypatch):
    api = use_batch(monkeypatch, FakeBatchApi())

    await jobs.delete_job("run-abc123", namespace="scratch")

    assert api.deleted["namespace"] == "scratch"


# ── Submission: how a JobRequest maps to a V1Job ──────────────────────────────


async def test_the_job_takes_its_name_and_namespace(monkeypatch):
    job = await submitted_job(monkeypatch)

    assert job.metadata.name == "run-abc123"
    assert job.metadata.namespace == NAMESPACE


async def test_labels_reach_both_the_job_and_its_pod(monkeypatch):
    """The reaper selects pods by label; labels only on the Job would not match the pods."""
    job = await submitted_job(monkeypatch, labels={"app": "sandbox", "run": "abc123"})

    assert job.metadata.labels == {"app": "sandbox", "run": "abc123"}
    assert job.spec.template.metadata.labels == {"app": "sandbox", "run": "abc123"}


async def test_annotations_reach_the_pod_and_stop_there(monkeypatch):
    """Readers of the annotation look at the pod; also putting it on the Job only adds an unread
    value."""
    job = await submitted_job(monkeypatch, pod_annotations={"example.com/keep": "true"})

    assert job.spec.template.metadata.annotations == {"example.com/keep": "true"}
    assert job.metadata.annotations is None


async def test_annotations_take_the_same_empty_shape_as_labels(monkeypatch):
    """If the two maps in one metadata were empty in different shapes, whoever adds the next map
    would not know which to follow. Match labels, which came first."""
    job = await submitted_job(monkeypatch)
    metadata = job.spec.template.metadata

    assert metadata.annotations == metadata.labels == {}


async def test_the_container_runs_the_given_image_and_command(monkeypatch):
    job = await submitted_job(monkeypatch)
    container = job.spec.template.spec.containers[0]

    assert container.image == "harbor:1.2.3"
    assert container.command == ["harbor", "run", "--agent", "acp"]


async def test_the_container_name_does_not_copy_the_job_name(monkeypatch):
    """Job names allow dots, but the API server rejects them in container names."""
    job = await submitted_job(monkeypatch, name="run.2d0570")

    assert "." not in job.spec.template.spec.containers[0].name


async def test_plain_environment_variables_are_passed_through(monkeypatch):
    job = await submitted_job(monkeypatch, env={"RUN_ID": "abc123", "GCS_BUCKET": "results"})
    container = job.spec.template.spec.containers[0]

    # Only plain values. The same list holds entries filled by the downward API, which are
    # references, so their `value` is empty.
    assert {var.name: var.value for var in container.env if var.value is not None} == {
        "RUN_ID": "abc123",
        "GCS_BUCKET": "results",
    }


async def test_the_pod_learns_its_own_identity(monkeypatch):
    """A Job pod needs its own name and uid to set owners on the objects it creates.

    The uid exists only after creation, so plain env at submission cannot carry it; the downward
    API is the only way. Without these three entries the harbor adapter cannot set owners on task
    pods, which then outlive the Job.
    """
    job = await submitted_job(monkeypatch)
    container = job.spec.template.spec.containers[0]

    assert {
        var.name: var.value_from.field_ref.field_path
        for var in container.env
        if var.value_from is not None
    } == {
        "K8S_POD_NAME": "metadata.name",
        "K8S_POD_UID": "metadata.uid",
        "K8S_POD_NAMESPACE": "metadata.namespace",
    }


async def test_secrets_are_referenced_instead_of_being_read(monkeypatch):
    """The app must not hold key values, so they stay out of logs and memory."""
    job = await submitted_job(monkeypatch, env_from_secrets=["openrouter", "gcs"])
    container = job.spec.template.spec.containers[0]

    assert [source.secret_ref.name for source in container.env_from] == ["openrouter", "gcs"]


async def test_no_init_command_means_no_init_container(monkeypatch):
    job = await submitted_job(monkeypatch)

    assert job.spec.template.spec.init_containers is None


async def test_an_init_command_runs_first_with_its_own_secrets(monkeypatch):
    """Secrets given only to the init container are not in the main container's env; image,
    resources and working folder are the same."""
    job = await submitted_job(
        monkeypatch,
        env={"RUN_ID": "abc123"},
        env_from_secrets=["run"],
        init_command=["node", "prepare.js"],
        init_env_from_secrets=["run", "git"],
        cpu="2",
        memory="4Gi",
        scratch_mount_path="/workspace",
    )
    pod = job.spec.template.spec
    [init] = pod.init_containers
    [main] = pod.containers

    assert init.name != main.name and init.image == main.image
    assert init.command == ["node", "prepare.js"]
    assert [s.secret_ref.name for s in init.env_from] == ["run", "git"]
    assert [s.secret_ref.name for s in main.env_from] == ["run"]
    assert init.env == main.env and init.resources == main.resources
    assert init.volume_mounts == main.volume_mounts


async def test_cpu_and_memory_are_requested_and_capped_at_the_same_value(monkeypatch):
    """Equal requests and limits mean Guaranteed QoS, so the pod is not evicted under pressure."""
    job = await submitted_job(monkeypatch, cpu="2", memory="4Gi")
    resources = job.spec.template.spec.containers[0].resources

    assert resources.requests == {"cpu": "2", "memory": "4Gi"}
    assert resources.limits == {"cpu": "2", "memory": "4Gi"}


async def test_disk_is_requested_and_capped_like_cpu_and_memory(monkeypatch):
    job = await submitted_job(monkeypatch, cpu="2", memory="4Gi", ephemeral_storage="10Gi")
    resources = job.spec.template.spec.containers[0].resources

    assert resources.requests == {"cpu": "2", "memory": "4Gi", "ephemeral-storage": "10Gi"}
    assert resources.limits == resources.requests


async def test_a_caller_that_names_no_disk_leaves_it_to_the_cluster(monkeypatch):
    job = await submitted_job(monkeypatch)
    resources = job.spec.template.spec.containers[0].resources

    assert "ephemeral-storage" not in resources.requests
    assert "ephemeral-storage" not in resources.limits


async def test_the_caller_decides_how_long_the_pod_gets_to_shut_down(monkeypatch):
    """Only the caller knows what needs cleaning up; this package does not."""
    job = await submitted_job(monkeypatch, termination_grace_period_seconds=120)

    assert job.spec.template.spec.termination_grace_period_seconds == 120


async def test_a_caller_that_says_nothing_keeps_the_kubernetes_default(monkeypatch):
    """Pods of callers that never passed this value must not quietly get another lifetime."""
    job = await submitted_job(monkeypatch)

    assert job.spec.template.spec.termination_grace_period_seconds == 30


async def test_the_caller_can_cap_how_long_the_whole_job_may_run(monkeypatch):
    """The 72-hour cap of workflow Jobs; beyond it k8s marks the Job Failed with
    DeadlineExceeded."""
    job = await submitted_job(monkeypatch, active_deadline_seconds=259200)

    assert job.spec.active_deadline_seconds == 259200


async def test_a_job_without_a_cap_has_no_deadline(monkeypatch):
    job = await submitted_job(monkeypatch)

    assert job.spec.active_deadline_seconds is None


async def test_a_scratch_path_mounts_an_empty_dir_there(monkeypatch):
    """The working folder sits on a node ephemeral volume, not the container's writable layer, and
    goes with the pod."""
    job = await submitted_job(monkeypatch, scratch_mount_path="/workspace")
    pod = job.spec.template.spec
    container = pod.containers[0]

    assert [volume.name for volume in pod.volumes] == [jobs.SCRATCH_VOLUME]
    assert pod.volumes[0].empty_dir is not None
    assert [(mount.name, mount.mount_path) for mount in container.volume_mounts] == [
        (jobs.SCRATCH_VOLUME, "/workspace")
    ]


async def test_no_scratch_path_means_no_volume(monkeypatch):
    job = await submitted_job(monkeypatch)
    pod = job.spec.template.spec

    assert pod.volumes is None
    assert pod.containers[0].volume_mounts is None


async def test_a_storage_claim_is_mounted_read_write_beside_the_scratch_volume(monkeypatch):
    """What the main container writes there outlives the pod; the init container does not see it."""
    job = await submitted_job(
        monkeypatch,
        scratch_mount_path="/workspace",
        storage=StorageClaim(claim_name="results", mount_path="/var/lib/agent-studio"),
        init_command=["prepare"],
    )
    pod = job.spec.template.spec

    assert [volume.name for volume in pod.volumes] == [jobs.SCRATCH_VOLUME, jobs.STORAGE_VOLUME]
    claim = pod.volumes[1].persistent_volume_claim
    assert (claim.claim_name, claim.read_only) == ("results", None)
    assert [(mount.name, mount.mount_path) for mount in pod.containers[0].volume_mounts] == [
        (jobs.SCRATCH_VOLUME, "/workspace"),
        (jobs.STORAGE_VOLUME, "/var/lib/agent-studio"),
    ]
    assert [mount.name for mount in pod.init_containers[0].volume_mounts] == [jobs.SCRATCH_VOLUME]


async def test_the_pod_runs_as_the_configured_service_account(monkeypatch):
    job = await submitted_job(monkeypatch)

    assert job.spec.template.spec.service_account_name == SERVICE_ACCOUNT
    assert job.spec.template.spec.automount_service_account_token is None


async def test_a_caller_can_run_the_pod_under_another_account_without_its_token(monkeypatch):
    job = await submitted_job(
        monkeypatch, service_account_name="default", automount_service_account_token=False
    )

    assert job.spec.template.spec.service_account_name == "default"
    assert job.spec.template.spec.automount_service_account_token is False


async def test_a_failed_job_is_never_retried(monkeypatch):
    """A retry would burn OpenRouter credits again and overwrite the result."""
    job = await submitted_job(monkeypatch)

    assert job.spec.backoff_limit == 0
    assert job.spec.template.spec.restart_policy == "Never"


async def test_finished_jobs_are_collected_after_a_while(monkeypatch):
    """Without a TTL, finished Jobs pile up in the namespace forever."""
    job = await submitted_job(monkeypatch)

    assert job.spec.ttl_seconds_after_finished == jobs.TTL_AFTER_FINISHED_SECONDS


async def test_submitting_reports_the_job_as_pending(monkeypatch):
    use_batch(monkeypatch, FakeBatchApi())

    status = await jobs.submit_job(a_request())

    assert status.name == "run-abc123"
    assert status.phase is JobPhase.PENDING


async def test_a_duplicate_name_is_reported_as_such(monkeypatch):
    use_batch(monkeypatch, FakeBatchApi(error=ApiException(status=409, reason="Conflict")))

    with pytest.raises(JobAlreadyExists):
        await jobs.submit_job(a_request())


# ── Status: how V1JobStatus folds into four states ────────────────────────────


def a_job(status: V1JobStatus, *, uid: str = JOB_UID) -> V1Job:
    """A Job created by k8s; the selector matches by uid, not name."""
    return V1Job(
        metadata=V1ObjectMeta(name="run-abc123", uid=uid),
        spec=V1JobSpec(
            selector=V1LabelSelector(match_labels={jobs.CONTROLLER_UID_LABEL: uid}),
            template=V1PodTemplateSpec(),
        ),
        status=status,
    )


async def status_of(monkeypatch, job_status: V1JobStatus, pod_phase: str | None = None):
    """Set up a Job and, if given, one pod it created, then read the status."""
    use_batch(monkeypatch, FakeBatchApi(job=a_job(job_status)))
    pods = [] if pod_phase is None else [a_pod("run-abc123-x7k2p", phase=pod_phase)]
    use_core(monkeypatch, FakeCoreApi(pods=pods))
    return await jobs.get_job_status("run-abc123")


async def test_a_job_whose_pod_object_does_not_exist_yet_is_pending(monkeypatch):
    status = await status_of(monkeypatch, V1JobStatus())

    assert status.phase is JobPhase.PENDING


async def test_a_job_waiting_for_a_node_is_pending(monkeypatch):
    """A Job's active also counts pods not yet started (V1JobStatus.active docs). k8s defines node
    assignment and image pull as the Pod's Pending phase, so only the pod knows that span."""
    status = await status_of(monkeypatch, V1JobStatus(active=1), pod_phase="Pending")

    assert status.phase is JobPhase.PENDING


async def test_a_job_whose_container_is_up_is_running(monkeypatch):
    status = await status_of(monkeypatch, V1JobStatus(active=1), pod_phase="Running")

    assert status.phase is JobPhase.RUNNING


async def test_a_job_counted_active_but_with_no_pod_yet_is_pending(monkeypatch):
    """The instant after active rises but before the pod object shows; nothing runs, so PENDING."""
    status = await status_of(monkeypatch, V1JobStatus(active=1))

    assert status.phase is JobPhase.PENDING


async def test_a_finished_job_is_decided_without_reading_its_pod(monkeypatch):
    """Finished Jobs are decided by conditions alone; another pod lookup only adds a call."""
    use_batch(
        monkeypatch,
        FakeBatchApi(
            job=a_job(
                V1JobStatus(
                    succeeded=1, conditions=[V1JobCondition(type="Complete", status="True")]
                )
            )
        ),
    )
    core = use_core(monkeypatch, FakeCoreApi(pods=[]))

    status = await jobs.get_job_status("run-abc123")

    assert status.phase is JobPhase.SUCCEEDED
    assert core.namespace is None


async def test_a_completed_job_is_succeeded(monkeypatch):
    status = await status_of(
        monkeypatch,
        V1JobStatus(
            succeeded=1,
            conditions=[V1JobCondition(type="Complete", status="True")],
        ),
    )

    assert status.phase is JobPhase.SUCCEEDED


async def test_a_failed_job_carries_the_reason_kubernetes_gave(monkeypatch):
    status = await status_of(
        monkeypatch,
        V1JobStatus(
            failed=1,
            conditions=[
                V1JobCondition(type="Failed", status="True", reason="BackoffLimitExceeded")
            ],
        ),
    )

    assert status.phase is JobPhase.FAILED
    assert status.reason == "BackoffLimitExceeded"


async def test_a_condition_that_is_not_active_does_not_decide_the_phase(monkeypatch):
    """k8s keeps conditions with status="False" in the array too; checking only the type
    misjudges."""
    status = await status_of(
        monkeypatch,
        V1JobStatus(active=1, conditions=[V1JobCondition(type="Failed", status="False")]),
        pod_phase="Running",
    )

    assert status.phase is JobPhase.RUNNING


async def test_start_and_finish_times_are_reported(monkeypatch):
    started = datetime(2026, 8, 2, 10, 0, tzinfo=UTC)
    finished = datetime(2026, 8, 2, 10, 30, tzinfo=UTC)

    status = await status_of(
        monkeypatch,
        V1JobStatus(
            start_time=started,
            completion_time=finished,
            conditions=[V1JobCondition(type="Complete", status="True")],
        ),
    )

    assert status.started_at == started
    assert status.finished_at == finished


async def test_a_failed_job_also_reports_when_it_stopped(monkeypatch):
    """completion_time is set only on success, yet failed runs also need an end time."""
    stopped = datetime(2026, 8, 2, 10, 30, tzinfo=UTC)

    status = await status_of(
        monkeypatch,
        V1JobStatus(
            failed=1,
            conditions=[
                V1JobCondition(
                    type="Failed",
                    status="True",
                    reason="DeadlineExceeded",
                    last_transition_time=stopped,
                )
            ],
        ),
    )

    assert status.finished_at == stopped


async def test_asking_for_a_job_that_is_gone_raises(monkeypatch):
    use_batch(monkeypatch, FakeBatchApi(error=ApiException(status=404, reason="Not Found")))

    with pytest.raises(JobNotFound):
        await jobs.get_job_status("run-abc123")


# ── A Job recreated under the same name must not pick the previous run's pod ───
#
# Background deletion removes the Job first and cleans up pods later; that gap was measured at 0.5
# seconds. Meanwhile the old pod stays without a deletion mark, so selecting by name picks it.


async def test_logs_are_not_read_from_a_previous_job_of_the_same_name(monkeypatch):
    use_batch(monkeypatch, FakeBatchApi(job=a_job(V1JobStatus(active=1))))
    core = use_core(
        monkeypatch,
        FakeCoreApi(
            # A previous run's pod, not yet marked for deletion, with the same name label.
            pods=[a_pod("run-abc123-old99", uid=STALE_UID, phase="Running")],
            log="이전 실행의 로그",
        ),
    )

    with pytest.raises(JobNotFound):
        await jobs.read_job_logs("run-abc123")

    assert core.read_with is None


async def test_a_previous_pod_does_not_make_a_new_job_look_running(monkeypatch):
    use_batch(monkeypatch, FakeBatchApi(job=a_job(V1JobStatus(active=1))))
    use_core(
        monkeypatch, FakeCoreApi(pods=[a_pod("run-abc123-old99", uid=STALE_UID, phase="Running")])
    )

    status = await jobs.get_job_status("run-abc123")

    assert status.phase is JobPhase.PENDING


async def test_pods_are_selected_by_controller_uid(monkeypatch):
    """Pods are listed by the Job's controller-uid, since a name label would also match a
    previous Job of the same name."""
    use_batch(monkeypatch, FakeBatchApi(job=a_job(V1JobStatus(active=1))))
    core = use_core(monkeypatch, FakeCoreApi(pods=[a_pod("run-abc123-x7k2p")]))

    await jobs.read_job_logs("run-abc123")

    assert core.listed_with == f"{jobs.CONTROLLER_UID_LABEL}={JOB_UID}"


# ── Logs: from the Job name through the pod to the log ────────────────────────


async def test_a_json_log_line_is_returned_verbatim(monkeypatch):
    """The client tries json.loads on a log body. A parsed one-line JSON log would come back
    as a Python repr with its quotes changed."""
    use_batch(monkeypatch, FakeBatchApi(job=a_job(V1JobStatus(active=1))))
    use_core(
        monkeypatch,
        FakeCoreApi([a_pod("run-abc123-x7k2p")], log='{"level":"info","msg":"hello"}\n'),
    )

    assert await jobs.read_job_logs("run-abc123") == '{"level":"info","msg":"hello"}\n'


async def test_a_pod_that_vanishes_while_reading_is_reported_as_missing(monkeypatch):
    """A pod that disappears between listing and reading answers 404, which is always
    JobNotFound in this provider, so callers need no special case for logs."""
    use_batch(monkeypatch, FakeBatchApi(job=a_job(V1JobStatus(active=1))))
    use_core(
        monkeypatch,
        FakeCoreApi([a_pod("run-abc123-x7k2p")], log='pods "x" not found', status=404),
    )

    with pytest.raises(JobNotFound):
        await jobs.read_job_logs("run-abc123")


async def test_a_log_that_reads_as_null_is_still_text(monkeypatch):
    """Parsed, it would become None and break the `str` return type."""
    use_batch(monkeypatch, FakeBatchApi(job=a_job(V1JobStatus(active=1))))
    use_core(monkeypatch, FakeCoreApi([a_pod("run-abc123-x7k2p")], log="null\n"))

    assert await jobs.read_job_logs("run-abc123") == "null\n"


async def test_logs_come_from_the_pod_the_job_created(monkeypatch):
    """A Job has no log of its own. Callers should not need to know about the two steps."""
    use_batch(monkeypatch, FakeBatchApi(job=a_job(V1JobStatus(active=1))))
    api = use_core(
        monkeypatch,
        FakeCoreApi(
            [a_pod("run-abc123-x7k2p"), a_pod("run-zzz999-q1w2e", job="run-zzz999")], log="hello"
        ),
    )

    assert await jobs.read_job_logs("run-abc123") == "hello"
    assert api.listed_with == f"{jobs.CONTROLLER_UID_LABEL}={JOB_UID}"
    assert api.read_with["name"] == "run-abc123-x7k2p"


async def test_only_the_tail_is_read_when_asked(monkeypatch):
    use_batch(monkeypatch, FakeBatchApi(job=a_job(V1JobStatus(active=1))))
    api = use_core(monkeypatch, FakeCoreApi([a_pod("run-abc123-x7k2p")]))

    await jobs.read_job_logs("run-abc123", tail_lines=100)

    assert api.read_with["tail_lines"] == 100


async def test_reading_logs_before_a_pod_exists_raises(monkeypatch):
    """An empty string would not tell "not up yet" from "printed nothing"."""
    use_batch(monkeypatch, FakeBatchApi(job=a_job(V1JobStatus(active=1))))
    use_core(monkeypatch, FakeCoreApi([]))

    with pytest.raises(JobNotFound):
        await jobs.read_job_logs("run-abc123")


async def test_the_newest_pod_is_read_when_a_job_name_has_more_than_one(monkeypatch):
    """Resubmitting under the same name shows both pods, and the list is not in creation order."""
    use_batch(monkeypatch, FakeBatchApi(job=a_job(V1JobStatus(active=1))))
    api = use_core(
        monkeypatch,
        FakeCoreApi(
            [
                a_pod("run-abc123-aaaaa", created=datetime(2026, 8, 2, 10, 0, tzinfo=UTC)),
                a_pod("run-abc123-zzzzz", created=datetime(2026, 8, 2, 11, 0, tzinfo=UTC)),
            ]
        ),
    )

    await jobs.read_job_logs("run-abc123")

    assert api.read_with["name"] == "run-abc123-zzzzz"


async def test_a_pod_that_is_being_deleted_is_not_read(monkeypatch):
    """A pod being deleted is about to disappear, so being newer must not get it picked."""
    use_batch(monkeypatch, FakeBatchApi(job=a_job(V1JobStatus(active=1))))
    api = use_core(
        monkeypatch,
        FakeCoreApi(
            [
                a_pod(
                    "run-abc123-gone",
                    created=datetime(2026, 8, 2, 11, 0, tzinfo=UTC),
                    deleting=True,
                ),
                a_pod("run-abc123-live", created=datetime(2026, 8, 2, 10, 0, tzinfo=UTC)),
            ]
        ),
    )

    await jobs.read_job_logs("run-abc123")

    assert api.read_with["name"] == "run-abc123-live"


async def test_a_container_that_has_not_started_raises_the_same_as_no_pod(monkeypatch):
    """A pod whose container has not started gets a 400 from the API server. For the caller
    it is the same fact: there is no log yet."""
    use_batch(monkeypatch, FakeBatchApi(job=a_job(V1JobStatus(active=1))))
    use_core(
        monkeypatch,
        FakeCoreApi(
            [a_pod("run-abc123-x7k2p")],
            log='container "job" in pod "run-abc123-x7k2p" is waiting to start: PodInitializing',
            status=400,
        ),
    )

    with pytest.raises(JobNotFound):
        await jobs.read_job_logs("run-abc123")


async def test_another_bad_request_is_not_disguised_as_a_missing_pod(monkeypatch):
    """Mapping every 400 would make a truly bad request look like "not up yet"."""
    use_batch(monkeypatch, FakeBatchApi(job=a_job(V1JobStatus(active=1))))
    use_core(
        monkeypatch,
        FakeCoreApi(
            [a_pod("run-abc123-x7k2p")],
            log="invalid value for tailLines",
            status=400,
        ),
    )

    with pytest.raises(KubernetesError) as raised:
        await jobs.read_job_logs("run-abc123")

    assert not isinstance(raised.value, JobNotFound)


def a_container(
    name: str,
    *,
    waiting: V1ContainerStateWaiting | None = None,
    terminated: V1ContainerStateTerminated | None = None,
) -> V1ContainerStatus:
    if waiting:
        state = V1ContainerState(waiting=waiting)
    elif terminated:
        state = V1ContainerState(terminated=terminated)
    else:
        state = V1ContainerState(running=V1ContainerStateRunning())
    return V1ContainerStatus(
        name=name, image="runner:1", image_id="", ready=False, restart_count=0, state=state
    )


def waiting_pod(*, init: list | None = None, main: list | None = None) -> V1Pod:
    pod = a_pod("run-abc123-x7k2p", phase="Pending")
    pod.status.init_container_statuses = init
    pod.status.container_statuses = main
    return pod


async def waiting_reason_of(monkeypatch, pods: list[V1Pod]) -> str | None:
    use_batch(monkeypatch, FakeBatchApi(job=a_job(V1JobStatus(active=1))))
    use_core(monkeypatch, FakeCoreApi(pods))
    return await jobs.job_pod_waiting_reason("run-abc123")


async def test_a_container_that_cannot_pull_its_image_says_why(monkeypatch):
    pull = V1ContainerStateWaiting(
        reason="ErrImagePull", message='failed to pull image "runner:missing": not found'
    )
    pod = waiting_pod(main=[a_container(jobs.CONTAINER_NAME, waiting=pull)])

    reason = await waiting_reason_of(monkeypatch, [pod])

    assert reason == 'ErrImagePull: failed to pull image "runner:missing": not found'


async def test_a_waiting_init_container_is_the_reason_rather_than_the_main_one(monkeypatch):
    """While the init container waits, the main one only says PodInitializing."""
    pod = waiting_pod(
        init=[
            a_container(
                jobs.INIT_CONTAINER_NAME, waiting=V1ContainerStateWaiting(reason="ImagePullBackOff")
            )
        ],
        main=[
            a_container(
                jobs.CONTAINER_NAME, waiting=V1ContainerStateWaiting(reason="PodInitializing")
            )
        ],
    )

    assert await waiting_reason_of(monkeypatch, [pod]) == "ImagePullBackOff"


async def test_a_pod_the_scheduler_cannot_place_says_why(monkeypatch):
    """Such a pod has no container status yet, and its log reads as empty rather than missing."""
    pod = waiting_pod()
    pod.status.conditions = [
        V1PodCondition(
            type="PodScheduled",
            status="False",
            reason="Unschedulable",
            message="0/1 nodes are available: 1 Insufficient cpu.",
        )
    ]

    reason = await waiting_reason_of(monkeypatch, [pod])

    assert reason == "Unschedulable: 0/1 nodes are available: 1 Insufficient cpu."


async def test_a_running_container_has_no_waiting_reason(monkeypatch):
    pod = waiting_pod(main=[a_container(jobs.CONTAINER_NAME)])

    assert await waiting_reason_of(monkeypatch, [pod]) is None


async def test_a_job_without_a_pod_has_no_waiting_reason(monkeypatch):
    assert await waiting_reason_of(monkeypatch, []) is None


async def test_the_waiting_reason_of_a_job_that_is_gone_raises(monkeypatch):
    use_batch(monkeypatch, FakeBatchApi(error=ApiException(status=404, reason="Not Found")))

    with pytest.raises(JobNotFound):
        await jobs.job_pod_waiting_reason("run-abc123")


START_ERROR = (
    "failed to create containerd task: failed to create shim task: OCI runtime create failed: "
    "runc create failed: unable to start container process: error during container init: "
    'exec: "/entrypoint.sh": stat /entrypoint.sh: no such file or directory'
)


def ended_pod(*, init: list | None = None, main: list | None = None) -> V1Pod:
    pod = a_pod("run-abc123-x7k2p", phase="Failed")
    pod.status.init_container_statuses = init
    pod.status.container_statuses = main
    return pod


async def exit_reason_of(monkeypatch, pods: list[V1Pod]) -> str | None:
    use_batch(monkeypatch, FakeBatchApi(job=a_job(V1JobStatus(failed=1))))
    use_core(monkeypatch, FakeCoreApi(pods))
    return await jobs.job_pod_exit_reason("run-abc123")


async def test_a_container_that_could_not_start_says_why_it_ended(monkeypatch):
    """Such a pod logs nothing, so its status is the only place the reason is."""
    ended = V1ContainerStateTerminated(exit_code=128, reason="StartError", message=START_ERROR)
    pod = ended_pod(main=[a_container(jobs.CONTAINER_NAME, terminated=ended)])

    reason = await exit_reason_of(monkeypatch, [pod])

    assert reason == f"StartError (exit code 128): {START_ERROR}"


async def test_a_container_that_exited_with_an_error_says_how(monkeypatch):
    error = V1ContainerStateTerminated(exit_code=1, reason="Error")
    pod = ended_pod(main=[a_container(jobs.CONTAINER_NAME, terminated=error)])

    assert await exit_reason_of(monkeypatch, [pod]) == "Error (exit code 1)"


async def test_a_container_that_ended_without_a_reason_gives_its_exit_code_alone(monkeypatch):
    """The API leaves `reason` out for some endings; the text must not read `None (...)`."""
    unnamed = V1ContainerStateTerminated(exit_code=137)
    pod = ended_pod(main=[a_container(jobs.CONTAINER_NAME, terminated=unnamed)])

    assert await exit_reason_of(monkeypatch, [pod]) == "exit code 137"


async def test_an_init_container_that_finished_its_work_is_not_the_exit_reason(monkeypatch):
    done = V1ContainerStateTerminated(exit_code=0, reason="Completed")
    error = V1ContainerStateTerminated(exit_code=1, reason="Error")
    pod = ended_pod(
        init=[a_container(jobs.INIT_CONTAINER_NAME, terminated=done)],
        main=[a_container(jobs.CONTAINER_NAME, terminated=error)],
    )

    assert await exit_reason_of(monkeypatch, [pod]) == "Error (exit code 1)"


EVICTION = "Pod ephemeral local storage usage exceeds the total limit of containers 4Gi. "


async def test_an_evicted_pod_gives_the_eviction_message_over_its_container_ending(monkeypatch):
    """The kubelet ends an evicted pod's container with a 1-second grace, so the container's own
    ending (137 here) does not say why; the message the kubelet put on the pod does."""
    killed = V1ContainerStateTerminated(exit_code=137, reason="Error")
    pod = ended_pod(main=[a_container(jobs.CONTAINER_NAME, terminated=killed)])
    pod.status.reason = "Evicted"
    pod.status.message = EVICTION

    assert await exit_reason_of(monkeypatch, [pod]) == f"Evicted: {EVICTION}"


async def test_an_evicted_pod_without_a_container_ending_still_says_it_was_evicted(monkeypatch):
    pod = ended_pod(main=[a_container(jobs.CONTAINER_NAME)])
    pod.status.reason = "Evicted"

    assert await exit_reason_of(monkeypatch, [pod]) == "Evicted"


async def test_a_running_container_has_no_exit_reason(monkeypatch):
    pod = ended_pod(main=[a_container(jobs.CONTAINER_NAME)])

    assert await exit_reason_of(monkeypatch, [pod]) is None


async def test_a_job_without_a_pod_has_no_exit_reason(monkeypatch):
    assert await exit_reason_of(monkeypatch, []) is None


# ── Deletion ──────────────────────────────────────────────────────────────────


async def test_deleting_a_job_takes_its_pods_with_it(monkeypatch):
    """Without Background, only the Job goes and the pod is orphaned, still holding the node."""
    api = use_batch(monkeypatch, FakeBatchApi())

    await jobs.delete_job("run-abc123")

    assert api.deleted["name"] == "run-abc123"
    assert api.deleted["namespace"] == NAMESPACE
    assert api.deleted["propagation_policy"] == "Background"
