from datetime import datetime
from enum import StrEnum
from typing import Literal

from kubernetes_asyncio.client import (
    V1Container,
    V1EmptyDirVolumeSource,
    V1EnvFromSource,
    V1EnvVar,
    V1EnvVarSource,
    V1Job,
    V1JobCondition,
    V1JobSpec,
    V1JobStatus,
    V1ObjectFieldSelector,
    V1ObjectMeta,
    V1PersistentVolumeClaimVolumeSource,
    V1Pod,
    V1PodSpec,
    V1PodTemplateSpec,
    V1ResourceRequirements,
    V1SecretEnvSource,
    V1Volume,
    V1VolumeMount,
)
from pydantic import BaseModel, Field

from studio.core.config import get_settings
from studio.providers.k8s import cluster

# Finished Jobs are kept this long, leaving time to read logs, then k8s reclaims them. Pod
# stdout stays in Cloud Logging after that.
TTL_AFTER_FINISHED_SECONDS = 3600

# Label the Job controller puts on the pods it creates. Used to find the pod to read logs from.
JOB_NAME_LABEL = "job-name"

# Label the Job uses to select its pods. The value is the Job object's uid.
CONTROLLER_UID_LABEL = "batch.kubernetes.io/controller-uid"

# Waiting for node assignment and pulling images are both this phase; k8s does not split them.
POD_PHASE_PENDING = "Pending"

# Container names are stricter than Job names, so the API server rejects a dot the Job accepts.
# The pod has a single main container, so the name distinguishes nothing and is fixed.
CONTAINER_NAME = "job"
INIT_CONTAINER_NAME = "prepare"

# Values pointing a Job pod at itself, so processes inside can set the pod as owner of objects
# they create. ownerReference needs the owner's uid, which exists only after creation, so it
# cannot go in as a plain env at submit time; the downward API is the only channel. The pod,
# not the Job, is the owner because the Job's uid cannot be embedded in its own spec, and every
# event that should reclaim them (stop, deadline, OOM, eviction) ends in this pod's removal.
# The names stay literal, not constants, because the reader runs in another container image
# (`harbor/agents/task_pod_owner`). Its sys.path holds only harbor and the adapter folder, so it
# cannot import this backend package; only the strings connect the two.
_SELF_FIELDS = {
    "K8S_POD_NAME": "metadata.name",
    "K8S_POD_UID": "metadata.uid",
    # ownerReference holds only when owner and dependent share a namespace. Otherwise k8s cannot
    # find the owner and deletes the dependent at once. The reader needs its own namespace to
    # check that.
    "K8S_POD_NAMESPACE": "metadata.namespace",
}

# Text the log lookup returns with 400 while the container does not exist yet. The status code
# alone does not tell this apart from a truly bad request.
_CONTAINER_NOT_STARTED = "is waiting to start"

# Name of the emptyDir that scratch_mount_path points to. It links volume and mount inside the
# pod, so nothing outside uses it; only tests read it when checking the assembled spec.
SCRATCH_VOLUME = "scratch"

# Name of the volume that `JobRequest.storage` attaches; it ties the pod's volume to its mount.
STORAGE_VOLUME = "storage"

# Keeps working pods out of node scale-down. Without it, a pod is classed as movable just for
# having a controller (Job, StatefulSet), and the autoscaler looks only at requests, not whether
# the pod is busy. Jobs do not retry (`backoff_limit=0`), so an evicted run ends as failed.
#
# On GKE Autopilot this protects a pod for at most 7 days. Beyond that, and paths such as
# priority eviction or node auto-repair, are not blocked by it.
KEEP_THROUGH_SCALE_DOWN = {"cluster-autoscaler.kubernetes.io/safe-to-evict": "false"}


class StorageClaim(BaseModel):
    """An existing PersistentVolumeClaim in the Job's namespace, mounted read-write at a path."""

    claim_name: str
    mount_path: str


class JobRequest(BaseModel):
    """One Job to submit. Takes only values a caller who does not know the k8s schema can fill.

    Where to create it (namespace) is not here; all four operations take it as a keyword
    argument. What to run and where to put it are separate axes, and lookups and deletes need the
    same value.
    """

    # Must be unique in the namespace, or JobAlreadyExists. Callers derive it from the run id so
    # the same run is not started twice.
    name: str
    image: str
    # argv that replaces the container's ENTRYPOINT entirely. To use the image's default, pass
    # its entry point too.
    command: list[str]
    # Plain environment variables. No secrets here.
    env: dict[str, str] = Field(default_factory=dict)
    # Every key of these Secrets goes in as an environment variable. kubelet injects the values
    # directly, bypassing the app, so they never land in this process's memory or logs.
    env_from_secrets: list[str] = Field(default_factory=list)
    # When set, this argv runs first as an init container with the same image. The main container
    # starts only after it exits 0. None means no init container.
    init_command: list[str] | None = None
    # Secrets for the init container only; the main container's process cannot read them from its
    # environment. The init container does not get env_from_secrets, so list both where needed.
    init_env_from_secrets: list[str] = Field(default_factory=list)
    # Put on both the Job and the pod. Lookups and the reaper select targets by these.
    labels: dict[str, str] = Field(default_factory=dict)
    # Unlike labels on both, these go only on the pod template, because the pod reads them.
    pod_annotations: dict[str, str] = Field(default_factory=dict)
    # k8s quantity notation, applied to both requests and limits.
    cpu: str = "500m"
    memory: str = "1Gi"
    # Ephemeral disk shared by the container writable layer and emptyDir. Applied to both
    # requests and limits like cpu and memory. None leaves it out, so the cluster default applies.
    ephemeral_storage: str | None = None
    # Time a pod gets between SIGTERM and SIGKILL when the Job is deleted. Processes that do not
    # finish cleanup in this window are killed. The default matches k8s, so callers that omit it
    # see no change. How much is needed is up to the caller, who knows what the pod cleans up;
    # this package does not.
    termination_grace_period_seconds: int = 30
    # Run limit for the whole Job, in seconds. Past it, k8s deletes the pod and reports
    # Failed (DeadlineExceeded). None sets none, so callers that omit it run until done.
    active_deadline_seconds: int | None = None
    # Mounts an emptyDir at this path, putting the work folder on a node ephemeral volume rather
    # than the container writable layer. It goes away with the pod. None means no volume.
    scratch_mount_path: str | None = None
    # Mounts this claim in the main container so what it writes outlives the pod. None means
    # no such volume.
    storage: StorageClaim | None = None
    # ServiceAccount the pod runs as. None means the `k8s_job_service_account` setting.
    service_account_name: str | None = None
    # None leaves it out of the pod spec, so the ServiceAccount's setting applies.
    automount_service_account_token: bool | None = None


# Conditions that mark the end. k8s also sets FailureTarget and SuccessCriteriaMet to True, but
# those are ignored.
type JobConditionType = Literal["Complete", "Failed"]


class JobPhase(StrEnum):
    """States a Job can be in. k8s counters and condition arrays fold into these four."""

    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class JobStatus(BaseModel):
    name: str
    # The created Job's k8s uid, needed for ownerReferences on Secrets. Lookups fill it too, so it
    # tells apart Jobs that reused a name.
    uid: str | None = None
    phase: JobPhase
    started_at: datetime | None = None
    finished_at: datetime | None = None
    # The reason k8s gave when FAILED, such as BackoffLimitExceeded or DeadlineExceeded.
    reason: str | None = None


@cluster.translates_api_errors
async def submit_job(
    request: JobRequest, *, namespace: str | None = None, server: cluster.ApiServer | None = None
) -> JobStatus:
    """Create the Job and return the state of what was just created.

    The returned state is almost always PENDING; scheduling happens after this call.

    Only the Job is created. `secrets.create_secret` creates the Secrets it references, and the
    composing caller (`services/bench.py`) decides their order and compensation on failure.
    Handling both resources here would hide that order inside the provider.

    The returned `JobStatus.uid` belongs to the created Job. It is needed for ownerReferences on
    Secrets and exists only after creation.
    """

    namespace = _namespace(namespace)
    async with cluster.batch_api(server) as batch:
        created = await batch.create_namespaced_job(namespace, _build_job(request, namespace))
    return _to_status(created)


@cluster.translates_api_errors
async def get_job_status(
    name: str, *, namespace: str | None = None, server: cluster.ApiServer | None = None
) -> JobStatus:
    """The current state of one Job. JobNotFound if missing.

    A finished Job is judged by its conditions alone. The pod is read only while it still runs.
    """
    namespace = _namespace(namespace)
    async with cluster.batch_api(server) as batch:
        job = await batch.read_namespaced_job(name, namespace)

    status = _to_status(job)
    if status.phase is not JobPhase.RUNNING:
        return status
    if await _job_pod_is_pending(job, namespace, server):
        return status.model_copy(update={"phase": JobPhase.PENDING})
    return status


@cluster.translates_api_errors
async def read_job_logs(
    name: str,
    *,
    namespace: str | None = None,
    tail_lines: int | None = None,
    server: cluster.ApiServer | None = None,
) -> str:
    """The stdout of the pod the Job created.

    Raises JobNotFound when the Job is missing, its pod is not up yet, or its container has not
    started. An empty string would not tell "not started yet" from "printed nothing";
    get_job_status tells which one it is.

    Without `tail_lines` it reads the whole log, which can be large for a long run.
    """
    namespace = _namespace(namespace)
    # The pod is picked by this Job's uid rather than its name, so the Job is read first.
    async with cluster.batch_api(server) as batch:
        job = await batch.read_namespaced_job(name, namespace)

    async with cluster.core_api(server) as core:
        pod = await _newest_pod(core, job, namespace)
        if pod is None:
            raise cluster.JobNotFound(f"job {name} has no pod yet", status=404)

        # The client tries json.loads on every body, so a log holding one JSON line would come
        # back as a Python repr, and a log reading `null` as None. Preloading is off to keep text.
        response = await core.read_namespaced_pod_log(
            pod.metadata.name, namespace, tail_lines=tail_lines, _preload_content=False
        )
        # Without preloading the client does not check the status either, so it is checked here.
        body = await response.text()
        if response.status == 400 and _CONTAINER_NOT_STARTED in body:
            raise cluster.JobNotFound(f"job {name} has no running container yet", status=404)
        if not 200 <= response.status <= 299:
            # Uses the same status mapping as cluster, so a 404 here raises the same error as
            # anywhere else in this provider.
            raise cluster.error_for(response.status, f"{response.status} {body}")
        return body


@cluster.translates_api_errors
async def job_pod_waiting_reason(
    name: str, *, namespace: str | None = None, server: cluster.ApiServer | None = None
) -> str | None:
    """Why the Job's pod has not started its container yet, such as `ErrImagePull: <message>`.

    None when the Job has no pod, or its pod is scheduled and no container waits. A Job that does
    not exist is JobNotFound. A pod the scheduler cannot place gives the `PodScheduled` condition's
    reason, such as `Unschedulable`. Init containers come before the main one: while one waits,
    the main container only waits on it.
    """
    namespace = _namespace(namespace)
    async with cluster.batch_api(server) as batch:
        job = await batch.read_namespaced_job(name, namespace)
    async with cluster.core_api(server) as core:
        pod = await _newest_pod(core, job, namespace)
    if pod is None or pod.status is None:
        return None
    for condition in pod.status.conditions or []:
        if condition.type == "PodScheduled" and condition.status == "False" and condition.reason:
            return _reason(condition.reason, condition.message)
    statuses = [*(pod.status.init_container_statuses or []), *(pod.status.container_statuses or [])]
    for status in statuses:
        waiting = status.state.waiting if status.state else None
        if waiting is not None and waiting.reason:
            return _reason(waiting.reason, waiting.message)
    return None


@cluster.translates_api_errors
async def job_pod_exit_reason(
    name: str, *, namespace: str | None = None, server: cluster.ApiServer | None = None
) -> str | None:
    """Why the Job's pod's container ended with an error, such as `StartError (exit code 128):
    <message>`, or why the kubelet evicted the pod, such as `Evicted: Pod ephemeral local storage
    usage exceeds the total limit of containers 4Gi.`

    None when the Job has no pod or no container ended with a nonzero exit code. A Job that does
    not exist is JobNotFound. An init container that finished its work exits 0 and is passed over.
    An evicted pod's container may show no exit code at all, so the pod's own reason comes first.
    """
    namespace = _namespace(namespace)
    async with cluster.batch_api(server) as batch:
        job = await batch.read_namespaced_job(name, namespace)
    async with cluster.core_api(server) as core:
        pod = await _newest_pod(core, job, namespace)
    if pod is None or pod.status is None:
        return None
    if pod.status.reason == EVICTED:
        return _reason(EVICTED, pod.status.message)
    statuses = [*(pod.status.init_container_statuses or []), *(pod.status.container_statuses or [])]
    for status in statuses:
        ended = status.state.terminated if status.state else None
        if ended is not None and ended.exit_code != 0:
            code = f"exit code {ended.exit_code}"
            reason = f"{ended.reason} ({code})" if ended.reason else code
            return _reason(reason, ended.message)
    return None


# `pod.status.reason` of a pod the kubelet evicted (`Evicted` in the kubelet's eviction manager).
EVICTED = "Evicted"


def _reason(reason: str, message: str | None) -> str:
    return f"{reason}: {message}" if message else reason


@cluster.translates_api_errors
async def delete_job(
    name: str, *, namespace: str | None = None, server: cluster.ApiServer | None = None
) -> None:
    """Delete the Job together with the pods it created."""
    namespace = _namespace(namespace)
    async with cluster.batch_api(server) as batch:
        # Without Background only the Job goes away, and its pods stay as orphans holding nodes.
        await batch.delete_namespaced_job(name, namespace, propagation_policy="Background")


def _namespace(given: str | None) -> str:
    """The namespace the caller chose, or the deployment setting's.

    Most calls use one namespace, so callers are not made to pass it every time. Both facts are
    needed: it differs per deployment, and callers can choose another.
    """
    return given if given is not None else get_settings().k8s_namespace


async def _newest_pod(core, job: V1Job, namespace: str) -> V1Pod | None:
    """The pod this Job created that is worth reading. Reuses the open session."""
    pods = await core.list_namespaced_pod(namespace, label_selector=_pod_selector(job))
    return _newest_live_pod(pods.items)


def _pod_selector(job: V1Job) -> str:
    """The selector the Job uses to pick its pods, bound by uid rather than name.

    Selecting by name lets a Job recreated with the same name pick up the previous run's pods.
    Background deletion removes the Job first and cleans pods up later, and in between the old
    pods remain without even a deletion mark, so a deletion-mark check does not filter them. How
    long that gap lasts is not guaranteed, so nothing relies on it.

    Uses the selector k8s set, so it follows any label name change.
    """
    return ",".join(
        f"{key}={value}" for key, value in sorted(job.spec.selector.match_labels.items())
    )


async def _job_pod_is_pending(job: V1Job, namespace: str, server: cluster.ApiServer | None) -> bool:
    """Whether this Job's pod has not started yet. No visible pod also counts as not started.

    The Job's `active` counts "pending and running pods" together (V1JobStatus.active docs), so it
    alone does not tell waiting for a node from actually running. k8s defines both node
    assignment wait and image pulls as the Pod's Pending phase.
    https://kubernetes.io/docs/concepts/workloads/pods/pod-lifecycle/#pod-phase
    """
    async with cluster.core_api(server) as core:
        pod = await _newest_pod(core, job, namespace)
    return pod is None or pod.status is None or pod.status.phase == POD_PHASE_PENDING


def _newest_live_pod(pods: list[V1Pod]) -> V1Pod | None:
    """The most recent live pod, or None if there is none.

    The list comes in name order, not creation order, and pod name suffixes are random, so taking
    the first is taking any. Resubmitting with the same name, or a pod evicted and replaced, shows
    two pods under one Job name. A pod being deleted is about to go away and is not a candidate.
    """
    live = [pod for pod in pods if pod.metadata.deletion_timestamp is None]
    if not live:
        return None
    return max(live, key=lambda pod: pod.metadata.creation_timestamp)


def _build_job(request: JobRequest, namespace: str) -> V1Job:
    return V1Job(
        metadata=V1ObjectMeta(
            name=request.name,
            # The API server rejects the request if this differs from the path's namespace.
            namespace=namespace,
            labels=request.labels,
        ),
        spec=job_spec(request),
    )


def job_spec(request: JobRequest) -> V1JobSpec:
    """The spec for one Job run."""
    settings = get_settings()
    scratch = request.scratch_mount_path is not None
    resources = {"cpu": request.cpu, "memory": request.memory}
    if request.ephemeral_storage is not None:
        resources["ephemeral-storage"] = request.ephemeral_storage

    def container(container_name: str, command: list[str], secrets: list[str]) -> V1Container:
        return V1Container(
            name=container_name,
            image=request.image,
            command=command,
            env=[
                *(V1EnvVar(name=key, value=value) for key, value in request.env.items()),
                *(
                    V1EnvVar(
                        name=name,
                        value_from=V1EnvVarSource(field_ref=V1ObjectFieldSelector(field_path=path)),
                    )
                    for name, path in _SELF_FIELDS.items()
                ),
            ],
            env_from=[
                V1EnvFromSource(secret_ref=V1SecretEnvSource(name=secret)) for secret in secrets
            ],
            # Equal requests and limits give Guaranteed QoS, so long benchmark pods are not the
            # first evicted when the node is busy.
            resources=V1ResourceRequirements(requests=resources, limits=resources),
            volume_mounts=(
                [V1VolumeMount(name=SCRATCH_VOLUME, mount_path=request.scratch_mount_path)]
                if scratch
                else None
            ),
        )

    main = container(CONTAINER_NAME, request.command, request.env_from_secrets)
    volumes = (
        [V1Volume(name=SCRATCH_VOLUME, empty_dir=V1EmptyDirVolumeSource())] if scratch else None
    )
    if request.storage is not None:
        main.volume_mounts = [
            *(main.volume_mounts or []),
            V1VolumeMount(name=STORAGE_VOLUME, mount_path=request.storage.mount_path),
        ]
        volumes = [
            *(volumes or []),
            V1Volume(
                name=STORAGE_VOLUME,
                persistent_volume_claim=V1PersistentVolumeClaimVolumeSource(
                    claim_name=request.storage.claim_name
                ),
            ),
        ]
    init = (
        [container(INIT_CONTAINER_NAME, request.init_command, request.init_env_from_secrets)]
        if request.init_command is not None
        else None
    )
    return V1JobSpec(
        # No retries. A rerun would spend model credits again and overwrite the earlier attempt's
        # results.
        backoff_limit=0,
        ttl_seconds_after_finished=TTL_AFTER_FINISHED_SECONDS,
        active_deadline_seconds=request.active_deadline_seconds,
        template=V1PodTemplateSpec(
            # The reaper selects pods, not Jobs, by label, so labels go here too.
            metadata=V1ObjectMeta(labels=request.labels, annotations=request.pod_annotations),
            spec=V1PodSpec(
                init_containers=init,
                containers=[main],
                restart_policy="Never",
                service_account_name=(
                    request.service_account_name
                    if request.service_account_name is not None
                    else settings.k8s_job_service_account
                ),
                automount_service_account_token=request.automount_service_account_token,
                termination_grace_period_seconds=request.termination_grace_period_seconds,
                volumes=volumes,
            ),
        ),
    )


def _to_status(job: V1Job) -> JobStatus:
    status = job.status or V1JobStatus()
    complete = _active_condition(status, "Complete")
    failure = _active_condition(status, "Failed")
    return JobStatus(
        name=job.metadata.name,
        uid=job.metadata.uid,
        phase=_phase(complete, failure, status.active),
        started_at=status.start_time,
        # completion_time is set only on success. For failure, the condition's transition time is
        # the end.
        finished_at=status.completion_time or (failure.last_transition_time if failure else None),
        reason=failure.reason if failure else None,
    )


def _phase(
    complete: V1JobCondition | None, failure: V1JobCondition | None, active: int | None
) -> JobPhase:
    """The caller does the lookup; this only judges. Taking no status object means this function
    never looks for conditions again, and the conditions it gets always belong to that status."""
    if complete:
        return JobPhase.SUCCEEDED
    if failure:
        return JobPhase.FAILED
    if active:
        return JobPhase.RUNNING
    return JobPhase.PENDING


def _active_condition(status: V1JobStatus, wanted: JobConditionType) -> V1JobCondition | None:
    """Pick only conditions currently in effect.

    k8s does not remove conditions; it sets their status to "False". Looking only at type would
    read past conditions as true.
    """
    for condition in status.conditions or []:
        if condition.type == wanted and condition.status == "True":
            return condition
    return None
