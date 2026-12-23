"""Assemble one benchmark run into a k8s Job spec.

harbor is the only executor today, so this module knows harbor directly. A second executor would
move it into a folder of the same name.

It does not call harbor. harbor runs inside the Job pod; this module only builds the spec for how
to start it.
"""

import asyncio
import json
import logging
import re
from contextlib import suppress
from datetime import datetime
from enum import StrEnum
from typing import Any

import yaml
from aiohttp import ClientError
from google.api_core.exceptions import GoogleAPIError
from kubernetes_asyncio.config import ConfigException
from pydantic import BaseModel

from studio.core.config import DEMO_ENV, EPHEMERAL_ENVS, Settings, get_settings
from studio.core.errors import AppError, Conflict, NotFound, ValidationFailed
from studio.models.agent import COMMIT_SHA_PATTERN
from studio.models.run import DEFAULT_TIMEOUT_MULTIPLIER
from studio.providers import k8s, storage
from studio.providers.gcp import cloud_logging
from studio.providers.harbor.registry import repo_datasets_git_url
from studio.services import execution_clusters

logger = logging.getLogger(__name__)

# Contract with the image entrypoint: it writes HARBOR_JOB_CONFIG to this path, runs the argv it was
# given, and uploads JOBS_DIR under GCS_RESULT_PREFIX, both when the argv ends and when SIGTERM
# arrives first. This repo does not build that image here, so both sides must keep the paths
# aligned.
JOB_CONFIG_PATH = "/workspace/job.yaml"
JOBS_DIR = "/workspace/jobs"

# First argv token. `JobRequest.command` replaces the image ENTRYPOINT entirely, so without calling
# it here kubeconfig setup and the job.yaml write would be skipped. The entrypoint execs the rest of
# the argv once ready.
ENTRYPOINT_PATH = "/entrypoint.sh"

# Set on both the Job and the pod; the reaper picks targets by it. The log query also selects
# entries by this label, so it is passed to the reader (providers.gcp.cloud_logging); with a copy,
# changing one side would make the query match nothing and silently return an empty list.
RUN_ID_LABEL = "run-id"

# run_id becomes both the Job name and a label value, so it fits the narrower of the two: Job names
# are DNS-1123 (lowercase, digits, hyphens) and label values cannot exceed 63 characters. The length
# is in the pattern so one check covers both. A value that does not fit would be refused by the API
# server as a KubernetesError rather than an AppError, ending as a 500 with the reason lost.
_RUN_ID_PATTERN = re.compile(r"[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?")

# Failures that never reached the cluster. `KubernetesError` covers only API server responses
# (`KubernetesError` in providers/k8s/cluster.py), so these two pass through the adapter as is.
_CANNOT_REACH_CLUSTER = (ConfigException, ClientError)

# The API server refused because our credentials fall short. The requester cannot fix that, so it
# is not sent out as a 4xx. Both Job submission and per-run Secret creation use this account.
_OUR_CREDENTIALS_FAILED = frozenset({401, 403})

# Used when the caller gives no concurrent trial count. harbor's default is 4, which would quietly
# burn credits four times as fast; only callers who say so go wider.
CONCURRENT_TRIALS = 1

# When this name is in model_env, switches that turn on a git insteadOf rule are added to the Job
# pod's plain env (`_git_insteadof_switches`). The value is the whole credential string
# `git_credential` builds with `GIT_REWRITE_HOST`, and lives only in the per-run Secret; job.yaml
# leaves this key out (`_agent_config`).
GIT_INSTEAD_OF_KEY = "GIT_CONFIG_KEY_0"

# Address the insteadOf rule rewrites. The rule body (`git_credential`) and the switch that turns it
# on (`_git_insteadof_switches`) pair on this value; with a copy, changing one side would keep git
# from matching the rule, which shows only inside the Job pod as a clone auth error. Whatever builds
# agent repo addresses (services/runs.py) must use the same host.
GIT_REWRITE_HOST = "github.com"

# Env name holding the key of the model the grading step calls. The key goes into the run Secret
# under this name, and only the name goes into job.yaml's `verifier.env`. Dataset key names
# (`catalog.VERIFIER_JUDGES`) point here, while model and address go into `verifier.env` as values
# (`_verifier_model` in `services/runs.py`). The key is kept out of `agents[].env`
# (`_agent_config`), or the agent under evaluation would see the grading key.
VERIFIER_API_KEY_KEY = "JUDGE_API_KEY"

# Name the agent reads its trace destination from. Like the above, an agent repo convention, and
# different from the setting it comes from (`Settings.agent_trace_uri`). The value is a deployment
# location, not a secret, so it is sent in plain text. The caller (`services/runs.py`) reads the
# setting and passes it: it must be set only for agents that read this convention, which this module
# does not know.
#
# Even with a destination, spans go out only if the agent is installed with the extra that supports
# it (such as the agent SDK's `[gcs]`); otherwise it is dropped at setup with a warning and no
# spans. The agent repo has to meet that, and this module cannot check it.
AGENT_TRACE_KEY = "AGENT_TRACE"

# Names the agent reads to decide which provider and address to call. Like the above, an agent repo
# convention; the values are deployment locations, not secrets, so they are sent in plain text.
#
# The caller decides what to send (`services/runs.py`). Provider names the agent knows are a closed
# list, so user-given names cannot be sent as is, and the stored address shape differs from what
# the agent expects. If this module knew both, changing executors would reach here.
AGENT_PROVIDER_KEY = "AGENT_PROVIDER"
AGENT_BASE_URL_KEY = "AGENT_BASE_URL"

# Prompts, skills, tools, MCP servers and extensions to turn on. The value is a JSON object whose
# five keys and meaning the agent SDK defines. The caller serializes it.
AGENT_SELECTION_KEY = "AGENT_SELECTION"

# Names the agent reads its run log destination and verbosity from. Like the above, an agent repo
# convention; only the verbosity is the caller's choice.
AGENT_LOG_KEY = "AGENT_LOG"
AGENT_LOG_LEVEL_KEY = "AGENT_LOG_LEVEL"

# In-container path for the log. Only what is written under it is collected into the trial's
# `agent/` and shows in the artifact view (harbor 0.25.0 environments/islo.py), so it is a constant.
AGENT_LOG_PATH = "/logs/agent/run.jsonl"

# In-container file the SDK writes spans to. Runs with a trace bucket configured get this path as
# `AGENT_TRACE` (`_prepare` in `services/runs.py`), and the Job pod's plugin uploads the file as it
# grows. The matching file name is harbor's `spans.SDK_SPANS_FILE`.
AGENT_TRACE_FILE = "/logs/agent/spans.jsonl"

# Names that carry private index credentials. They pair with the adapter's `INDEX_USERNAME_ENV` and
# `INDEX_PASSWORD_ENV`, and its install command (`_sync_command`) maps them to uv's per-index names.
# They include a password, so they ride `model_env` into the per-run Secret.
AGENT_INDEX_USERNAME_KEY = "AGENT_INDEX_USERNAME"
AGENT_INDEX_PASSWORD_KEY = "AGENT_INDEX_PASSWORD"

# Job plugin that publishes progress. harbor attaches it right after `Job.create`
# (`attach_job_plugins` in harbor 0.25.0 cli/job_plugins.py), and the plugin hooks trials there.
# The import path must match the image's file layout (COPY in `harbor/Dockerfile`).
#
# This plugin also carries two GKE patches (`harbor/agents/prebuilt_image.py`,
# `harbor/agents/task_pod_owner.py`), since it is the only thing always attached. Dropping this
# argument loses more than progress: task pods start without an owner and task images get built
# during the run.
PROGRESS_PLUGIN = "plugins.progress:ProgressPlugin"

# harbor retry settings that rerun trials which ended in agent setup (JobConfig's `retry`). Setup
# happens before the agent starts, so a rerun does not give the agent another chance; most failures
# are public apt mirrors in setup commands stalling or answering wrongly.
#
# Targets are chosen by exception name (`_should_retry_exception` in harbor 0.25.0
# `trial/queue.py`). `AgentSetupError` comes from an adapter patch that renames the other setup
# exceptions (`harbor/agents/agent_setup_error.py`); listing `NonZeroAgentExitCodeError` without
# that patch would also rerun trials whose agent failed mid-run.
#
# While rerunning, the trial keeps its concurrency slot (`TrialQueue._run_trial`). The wait between
# attempts is harbor's default (`RetryConfig` `min_wait_sec` 1 second, `wait_multiplier` 1.0).
SETUP_RETRY = {
    "max_retries": 2,
    "include_exceptions": ["AgentSetupTimeoutError", "AgentSetupError"],
}

# A run cannot work with any of these empty. Settings leave the defaults empty so the app can start,
# not to allow runs. Env var names are the field names in upper case.
#
# gcp_project is used when reading logs, not when submitting. It is listed here because a missing
# value would otherwise surface only when reading logs after the run, with the credits already
# spent.
#
# jobs.py, not this module, puts k8s_job_service_account into the spec. Missing, None goes through
# and the Job pod runs as the namespace's default SA, which can neither write to GCS nor create task
# pods: submission succeeds and the failure happens inside the cluster.
REQUIRED_SETTINGS = (
    "gcp_project",
    "k8s_job_service_account",
    "harbor_job_image",
    # Not read here; the caller (services/runs.py) passes it as `agent`. An empty string would keep
    # harbor from finding the adapter and fail inside the Job pod.
    "harbor_agent",
    "harbor_results_uri",
    "harbor_gke_project",
    "harbor_gke_cluster",
    "harbor_gke_region",
    "harbor_task_namespace",
    "harbor_gke_registry_location",
    "harbor_gke_registry",
)

# What a `kubernetes` deployment needs to submit a Run. It has no GCP project or GKE cluster:
# task pods run in the server's own cluster and logs are read from the Job's pod.
KUBERNETES_REQUIRED_SETTINGS = (
    "k8s_job_service_account",
    "harbor_job_image",
    "harbor_agent",
    "harbor_results_uri",
    "harbor_task_namespace",
)

# The runner's environment class for `kubernetes`. Harbor has no generic Kubernetes type, so
# job.yaml names the class by import path.
KUBERNETES_ENVIRONMENT_IMPORT_PATH = "agents.kubernetes_environment:KubernetesEnvironment"


def required_settings(settings: Settings) -> tuple[str, ...]:
    """The settings a Run needs in the deployment's `harbor_environment`."""
    if settings.harbor_environment == "kubernetes":
        return KUBERNETES_REQUIRED_SETTINGS
    return REQUIRED_SETTINGS


class BenchNotConfigured(AppError):
    """Settings a benchmark run needs were not provided. A server-side problem, so 500.

    `code` is separate because the default `internal_error` is the same value as a server bug, and
    the receiver could not tell "the deployment needs a value" from "the code broke". Missing env
    var names go to the log, not the response (`_app_error` in errors.py puts the message in the
    body as is).
    """

    code = "not_configured"


class BenchUpstreamError(AppError):
    """The execution platform or log store failed; neither our fault nor the request's.

    Without this, the failure would rise as a non-AppError exception into the catch-all
    (`_unhandled` in errors.py) and the response would be a 500 `internal_error` with the reason
    lost, so clients could not tell a retryable failure from a server bug.

    `status_code` keeps the upstream 5xx: 503 is worth retrying, 500 is not. Upstream 4xx never
    comes here: it is a failure of our credentials or manifest, not the requester's, so each caller
    folds it by its own rule (`_translated`, `_upstream_status`).
    """

    code = "upstream_error"

    def __init__(self, message: str, *, status_code: int = 502) -> None:
        super().__init__(message)
        self.status_code = status_code


class BenchPhase(StrEnum):
    """States a run can be in.

    Does not re-export k8s's JobPhase: then services/runs.py and the routers above it would speak
    k8s, and changing the execution platform would change the API responses.
    """

    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


# Maps k8s states to this layer's. 1:1 today, but nothing relies on the values being equal; a
# missing value shows at once as a KeyError.
_PHASE_BY_JOB_PHASE = {
    k8s.JobPhase.PENDING: BenchPhase.PENDING,
    k8s.JobPhase.RUNNING: BenchPhase.RUNNING,
    k8s.JobPhase.SUCCEEDED: BenchPhase.SUCCEEDED,
    k8s.JobPhase.FAILED: BenchPhase.FAILED,
}


class BenchRun(BaseModel):
    """Current state of one run, the only type this layer hands up.

    The receiver is services/runs.py, which owns the run resource and turns this into the response
    types of models/run.py. Handing k8s types up would make that conversion know k8s.

    A `phase` of SUCCEEDED does not mean the benchmark passed: harbor exits 0 even when trials
    error. Grading lives in the artifacts (result.json), which this layer does not read;
    `sync_status` in services/runs.py judges that.
    """

    run_id: str
    phase: BenchPhase
    started_at: datetime | None = None
    finished_at: datetime | None = None
    # Reason the execution platform gave for FAILED, such as BackoffLimitExceeded or
    # DeadlineExceeded.
    reason: str | None = None


def _build_job_request(
    *,
    run_id: str,
    agent: str,
    model: str,
    dataset: str,
    dataset_version: str,
    task_names: list[str],
    agent_kwargs: dict[str, Any] | None = None,
    agent_source: str | None = None,
    agent_ref: str | None = None,
    n_concurrent_trials: int = CONCURRENT_TRIALS,
    model_env: dict[str, str] | None = None,
    agent_provider: str = "",
    api_base: str = "",
    agent_env: dict[str, str] | None = None,
    trace_uri: str = "",
    agent_log: bool = False,
    log_level: str = "",
    selection: str = "",
    model_keys_in_agent_env: bool = True,
    spans_from_dump: bool = False,
    model_pricing: dict[str, float] | None = None,
    served_models: dict[str, dict[str, Any]] | None = None,
    agent_ref_kind: str = "",
    model_host: str = "",
    model_host_ips: list[str] | None = None,
    timeout_multiplier: float = DEFAULT_TIMEOUT_MULTIPLIER,
    verifier_env: dict[str, str] | None = None,
    in_house_dataset: bool = False,
    cluster: str,
) -> k8s.JobRequest:
    """One Job to hold this run; k8s.submit_job submits it.

    `cluster` names the execution cluster the Job goes to; the GKE location for task pods is that
    cluster's (`execution_clusters.target`).

    `agent` and `agent_kwargs` are the harbor adapter's contract and are passed through without
    interpreting key names; interpreting them would make this module change with the adapter.
    """
    # Request checks come before settings checks. In the other order a bad request would be refused
    # as missing settings (500), hiding that the fix belongs to the request.
    #
    # An empty list passed to harbor runs the whole dataset; swebench-verified has 500 tasks.
    if not task_names:
        raise ValidationFailed("no task to run: task_names is empty")
    if not _RUN_ID_PATTERN.fullmatch(run_id):
        raise ValidationFailed(
            f"invalid run id: {run_id!r} is not 1-63 characters of lowercase letters, digits, "
            "and hyphens starting and ending with a letter or digit"
        )
    # 0 or a negative value passed to harbor fails inside the pod and shows only as phase=failed. No
    # upper bound: how much to spend is cost policy, not something this module knows.
    if n_concurrent_trials < 1:
        raise ValidationFailed(
            f"invalid n_concurrent_trials: {n_concurrent_trials} is not at least 1"
        )
    settings = _configured_settings()
    target = execution_clusters.target(settings, cluster)
    return k8s.JobRequest(
        name=run_id,
        image=settings.harbor_job_image,
        command=_argv(),
        env={
            "HARBOR_JOB_CONFIG": _job_config(
                run_id,
                dataset,
                dataset_version,
                task_names,
                n_concurrent_trials,
                agent=agent,
                model=model,
                agent_kwargs=agent_kwargs or {},
                agent_source=agent_source,
                agent_ref=agent_ref,
                model_env=model_env or {},
                agent_provider=agent_provider,
                api_base=api_base,
                agent_env=agent_env or {},
                trace_uri=trace_uri,
                agent_log=agent_log,
                log_level=log_level,
                selection=selection,
                model_keys_in_agent_env=model_keys_in_agent_env,
                model_host_ips=model_host_ips or [],
                timeout_multiplier=timeout_multiplier,
                verifier_env=verifier_env or {},
                in_house_dataset=in_house_dataset,
                target=target,
            ),
            "GCS_RESULT_PREFIX": _result_prefix(settings, run_id),
            # Where this run's spans go. The plugin in the Job pod turns agent dumps in trial
            # artifacts into span lines and uploads them here (`harbor/plugins/progress.py`).
            #
            # Not `agents[].env`, because the reader is not the agent process. That channel is the
            # agent SDK's own convention (`AGENT_TRACE`); this one is read by our plugin. Both point
            # at the same bucket through different channels.
            #
            # Runs whose SDK writes to a file (`AGENT_TRACE`) also get this value, since the same
            # plugin uploads it. Set together with a `trace_uri` pointing at GCS, spans would be
            # doubled.
            "GCS_SPAN_PREFIX": _span_prefix(settings) if spans_from_dump else "",
            # Token prices for cost. The same plugin reads them per span (`priced` in
            # `harbor/spans.py`), and adapters that write trial cost from session totals read them
            # per trial. When empty, the cost the agent wrote is kept as is. The caller decides.
            PRICING_ENV: json.dumps(model_pricing) if model_pricing else "",
            # Table to find the model that actually served each call and its price. The same plugin
            # looks it up by the span's model name (`priced` in `harbor/spans.py`). When empty,
            # every span uses the single price above.
            SERVED_MODELS_ENV: json.dumps(served_models) if served_models else "",
            # The runner's entrypoint skips its gcloud steps when this is `kubernetes`.
            "HARBOR_ENVIRONMENT": settings.harbor_environment,
            **_gke_cluster_env(settings, target),
            # harbor/agents/prebuilt_image.py reads it straight from os.environ. Not GKEEnvironment
            # constructor kwargs (environment.kwargs above), because those are bound to harbor's
            # constructor argument names and cannot be extended freely.
            "HARBOR_TASK_IMAGE_REGISTRY_MIRROR": settings.harbor_task_image_registry_mirror,
            **_task_build_env(settings),
            # Harness version kind and runner image reference, recorded by the runner in the start
            # environment's `agent` layer (`record_agent` in `harbor/start_environment.py`). The pod
            # does not know its own image, so it is passed in. For terminus-2 the harness is the
            # harbor code in this image, so this is the harness version.
            "HARBOR_RUNNER_IMAGE": settings.harbor_job_image,
            "HARBOR_AGENT_REF_KIND": agent_ref_kind,
            # Model host names paired with IPs. A harbor patch adds them as `hostAliases` to task
            # pods of network-restricted tasks (`_create_pod` in `harbor/agents/egress_policy.py`).
            # Those pods cannot resolve names with DNS blocked; `_agent_config` below puts the IPs
            # in the allowlist.
            TASK_HOST_ALIASES_ENV: _host_aliases(model_host, model_host_ips or []),
            STUDIO_RUN_ID_ENV: run_id,
            **_git_insteadof_switches(model_env or {}),
        },
        labels={RUN_ID_LABEL: run_id},
        # On eviction, the artifacts harbor uploads in one go at the end (harbor/entrypoint.sh) are
        # cut off mid-upload.
        pod_annotations=k8s.KEEP_THROUGH_SCALE_DOWN,
        # Name of the Secret holding model keys. start() creates it, named after the run id. Not
        # referenced when absent, since referencing a missing Secret keeps the pod from starting.
        env_from_secrets=[run_id] if model_env else [],
        # OOMKilled (exit 137) was observed at the provider default of 1Gi. The harbor runtime adds
        # gcloud and the websocket buffers that copy agent binaries into the task container.
        memory="2Gi",
        # Unset, the cluster attaches 1Gi. harbor downloads the dataset's task files into this pod's
        # `/root/.cache/harbor`, and 600 AutomationBench tasks (1.5GB) went past that and were
        # evicted. That run peaked at about 2GB, so this doubles it.
        ephemeral_storage="4Gi",
        # Time for a stopped run to upload artifacts to GCS. Deleting the Job sends SIGTERM to this
        # pod's PID 1, which is `harbor/entrypoint.sh`, not harbor; the entrypoint uploads the
        # artifacts so far and exits. Past this window SIGKILL lands and the upload is lost, so
        # shrinking it means checking the entrypoint's `UPLOAD_BUDGET_SEC` too. The budget is now
        # 90 + 5 seconds, and the rest is margin for gcloud start and exit.
        #
        # harbor itself turns SIGTERM into KeyboardInterrupt and cleans up environments in each
        # trial's finally (`_handle_sigterm` in harbor 0.25.0 cli/jobs.py). The signal never reaches
        # harbor, though: the container runtime sends it to PID 1 only, and the entrypoint runs
        # harbor as a child, so that handling does not run on this path.
        #
        # So task pod cleanup does not rely on this value; the ownerReference on task pods handles
        # it (`_owner` in `harbor/agents/task_pod_owner`).
        termination_grace_period_seconds=120,
        storage=_job_storage(settings),
    )


def _job_storage(settings: Settings) -> k8s.StorageClaim | None:
    """The volume a `file://` results or span directory lives on, when the deployment has one."""
    if not settings.k8s_job_storage_claim:
        return None
    return k8s.StorageClaim(
        claim_name=settings.k8s_job_storage_claim,
        mount_path=settings.k8s_job_storage_mount_path,
    )


async def start(
    *,
    run_id: str,
    agent: str,
    model: str,
    dataset: str,
    dataset_version: str,
    task_names: list[str],
    agent_kwargs: dict[str, Any] | None = None,
    agent_source: str | None = None,
    agent_ref: str | None = None,
    n_concurrent_trials: int = CONCURRENT_TRIALS,
    model_env: dict[str, str] | None = None,
    agent_provider: str = "",
    api_base: str = "",
    agent_env: dict[str, str] | None = None,
    trace_uri: str = "",
    agent_log: bool = False,
    log_level: str = "",
    selection: str = "",
    model_keys_in_agent_env: bool = True,
    spans_from_dump: bool = False,
    model_pricing: dict[str, float] | None = None,
    served_models: dict[str, dict[str, Any]] | None = None,
    agent_ref_kind: str = "",
    model_host: str = "",
    model_host_ips: list[str] | None = None,
    timeout_multiplier: float = DEFAULT_TIMEOUT_MULTIPLIER,
    verifier_env: dict[str, str] | None = None,
    in_house_dataset: bool = False,
    cluster: str,
) -> BenchRun:
    """Start a run; Conflict if the same run_id exists.

    `cluster` names the execution cluster. The Secret and Job are created there, and later reads,
    stops and cleanup pass the same name (`get`, `stop`, `purge`, `discard`).

    Running the same run twice would burn credits again and overwrite the earlier results; this
    relies on run names being unique within the namespace.

    Without `n_concurrent_trials`, trials run one at a time. Going wider cuts wall-clock time and
    raises the credit burn rate by as much.

    `agent_source` and `agent_ref` are given for agents harbor does not ship: the agent repo's
    location and version, which the adapter named by `agent` takes and puts into the task container.
    Without them, `agent` picks a built-in harbor agent by name (as for oracle).

    `model_env` holds the secrets this run uses (e.g. {"OPENROUTER_API_KEY": ...}). They differ per
    person, so they come here rather than from settings, and the agent decides which names it looks
    for. They ride in a per-run Secret that lives as long as the Job; job.yaml gets names, not
    values.

    When `model_keys_in_agent_env` is false, the names stay out of job.yaml too. That is for agents
    running in the Job pod rather than the task container, whose process reads the env the Secret
    created directly.

    `trace_uri` is given only to agents that read the agent repo convention. An empty value means
    leave the name out of job.yaml.

    `agent_env` holds names and values passed as is to harnesses that take non-secret values, such
    as model limits, as env. The caller decides what to pass (`services/model_limits.py`).

    `selection` is a JSON object of names to turn on for this run. An empty string means leave the
    name out of job.yaml, and the agent runs with everything in its repo turned on.

    `agent_provider` and `api_base` follow the same convention: the provider name the agent knows,
    and the address to call when that name needs one. Both are used as is, so the caller sends them
    in the form the agent takes.

    `log_level` follows the same convention. Empty means leave it to the agent, not turn it off.
    `agent_log` says whether to send the run log destination (`AGENT_LOG`), even with no verbosity
    chosen; without it the SDK writes no log and Trace cannot show hook events.

    `spans_from_dump` says whether the Job pod's plugin builds spans from this run's trial
    artifacts. Not together with a `trace_uri` pointing at GCS: both paths write to the same place,
    so the run's tokens and cost would be counted twice. Give both when `trace_uri` is
    `AGENT_TRACE_FILE`: the SDK writes only that file, and the plugin alone uploads it.

    `agent_ref_kind` is what decides this run's harness version (`commit`, `package`,
    `runner_image`); the runner records the version of that kind in the start environment record
    (`harbor/start_environment.py`). Nothing is recorded when empty.

    `verifier_env` holds non-secret values such as the name and address of the model the grading
    step calls. That model's key goes into `model_env` as `VERIFIER_API_KEY_KEY`, and job.yaml gets
    `verifier.env` only when that key is present.

    `in_house_dataset` says whether the dataset comes from the deployment's own dataset repo. If so,
    job.yaml points at that repo by the version's commit (`_dataset_config`).
    """
    request = _build_job_request(
        run_id=run_id,
        agent=agent,
        model=model,
        dataset=dataset,
        dataset_version=dataset_version,
        task_names=task_names,
        agent_kwargs=agent_kwargs,
        agent_source=agent_source,
        agent_ref=agent_ref,
        n_concurrent_trials=n_concurrent_trials,
        model_env=model_env,
        agent_provider=agent_provider,
        api_base=api_base,
        agent_env=agent_env,
        trace_uri=trace_uri,
        agent_log=agent_log,
        log_level=log_level,
        selection=selection,
        model_keys_in_agent_env=model_keys_in_agent_env,
        spans_from_dump=spans_from_dump,
        model_pricing=model_pricing,
        served_models=served_models,
        agent_ref_kind=agent_ref_kind,
        model_host=model_host,
        model_host_ips=model_host_ips,
        timeout_multiplier=timeout_multiplier,
        verifier_env=verifier_env,
        in_house_dataset=in_house_dataset,
        cluster=cluster,
    )
    namespace = _namespace()
    server = _server(cluster)
    if model_env:
        # The Secret must exist before the Job. Otherwise the pod waits on a missing Secret, and if
        # creating the Secret then fails, a Job is left that can never start: neither Complete nor
        # Failed, so no TTL or backoff applies and nothing reclaims it.
        await _created_secret(run_id, model_env, namespace, server)

    try:
        status = await k8s.submit_job(request, namespace=namespace, server=server)
    except k8s.JobAlreadyExists as exc:
        await _discard_secret(run_id, model_env, namespace, server)
        raise Conflict(f"run already exists: {run_id}") from exc
    except BaseException as exc:
        # Catches cancellation too: a Secret without its Job would be left holding keys with no
        # owner.
        await _discard_secret(run_id, model_env, namespace, server)
        raise _translated(exc) if isinstance(exc, k8s.KubernetesError) else exc from exc

    if model_env:
        # The owner can be set only after the Job exists, since ownerReference needs the owner's
        # uid. Once set, the Secret goes with the Job when its TTL removes it, so the normal path
        # has no cleanup code.
        try:
            await k8s.own_secret(
                run_id, owner_uid=status.uid or "", namespace=namespace, server=server
            )
        except BaseException as exc:
            # A Secret with no owner outlives the Job, so both are rolled back.
            await _discard_run(run_id, namespace, server)
            raise _translated(exc) if isinstance(exc, k8s.KubernetesError) else exc from exc

    return _to_run(status)


async def _created_secret(
    run_id: str, model_env: dict[str, str], namespace: str, server: k8s.ApiServer | None
) -> None:
    """Secret holding this run's keys, named after the run id so the Job can reference it."""
    try:
        await k8s.create_secret(
            run_id, model_env, labels={RUN_ID_LABEL: run_id}, namespace=namespace, server=server
        )
    except k8s.KubernetesError as exc:
        raise _translated(exc) from exc


async def _discard_secret(
    run_id: str,
    model_env: dict[str, str] | None,
    namespace: str,
    server: k8s.ApiServer | None,
) -> None:
    """Compensation; failures are swallowed, since the original failure is what the caller acts
    on."""
    if not model_env:
        return
    with suppress(Exception):
        await k8s.delete_secret(run_id, namespace=namespace, server=server)


async def discard(run_id: str, cluster: str) -> None:
    """Roll back a run that was submitted but could not be recorded.

    Unlike `stop`, quiet for runs that do not exist: the caller already holds a failure, and a
    second one here must not hide its reason.

    `cluster` is the name chosen at submission; the row was not saved, so it cannot be read from
    there.
    """
    await _discard_run(run_id, _namespace(), _server(cluster))


async def _discard_run(run_id: str, namespace: str, server: k8s.ApiServer | None) -> None:
    """Roll back the Job and Secret together, swallowing failures of either."""
    with suppress(Exception):
        await k8s.delete_job(run_id, namespace=namespace, server=server)
    with suppress(Exception):
        await k8s.delete_secret(run_id, namespace=namespace, server=server)


def _server(cluster: str) -> k8s.ApiServer | None:
    """API server of the cluster stored on the row. Reads, stops and cleanup go by this name, not by
    settings.

    `execution_clusters.UnknownCluster` when the deployment no longer offers that name. That does
    not confirm the Job is gone, so callers treat it like an unreachable cluster (`_unreachable`).
    """
    return execution_clusters.target(get_settings(), cluster).server


async def get(run_id: str, cluster: str) -> BenchRun:
    """Current state of one run. `cluster` is the name stored on the run row."""
    try:
        status = await k8s.get_job_status(run_id, namespace=_namespace(), server=_server(cluster))
    except execution_clusters.UnknownCluster as exc:
        raise _unreachable(exc) from exc
    except k8s.JobNotFound as exc:
        raise NotFound(f"no such run: {run_id}") from exc
    except k8s.KubernetesError as exc:
        raise _translated(exc) from exc
    return _to_run(status)


async def read_logs(run_id: str, *, limit: int | None = None) -> list[str]:
    """The log lines the run left, oldest first.

    It reads Cloud Logging rather than the pod log: once the Job's TTL removes a finished run's
    pod, its pod log is gone, and Cloud Logging keeps the lasting copy.

    Without `limit`, cloud_logging decides how many lines to return; copying its default here
    could let the two drift apart. The label name is this module's value, so it is passed from here.

    The call runs in a thread because cloud_logging uses a synchronous GCP client. Calling it
    directly would block the event loop for the round trip and stall every other request, and the
    Dockerfile starts uvicorn without --workers, so there is only one loop.

    A `kubernetes` deployment has no Cloud Logging, so it reads the Job's pod log instead. That
    log is gone once the Job's TTL removes the pod.
    """
    if get_settings().harbor_environment == "kubernetes":
        return await _read_pod_logs(run_id, limit=limit)
    try:
        return await asyncio.to_thread(
            cloud_logging.read_run_logs,
            run_id,
            run_id_label=RUN_ID_LABEL,
            namespace=_namespace(),
            limit=limit,
        )
    except GoogleAPIError as exc:
        # google.api_core errors are not AppError. Untranslated, an IAM error or a 503 would hit
        # the catch-all and turn into a 500 with no reason.
        raise BenchUpstreamError(
            f"cannot read logs: {exc}", status_code=_upstream_status(exc)
        ) from exc


async def _read_pod_logs(run_id: str, *, limit: int | None) -> list[str]:
    """The log lines of the run's Job pod, oldest first. `limit` keeps only the last lines.

    Without `limit` it keeps as many as Cloud Logging returns, so both environments answer alike.
    """
    tail_lines = limit if limit is not None else cloud_logging.DEFAULT_LIMIT
    try:
        body = await k8s.read_job_logs(run_id, namespace=_namespace(), tail_lines=tail_lines)
    except k8s.JobNotFound as exc:
        raise NotFound(f"no logs for run: {run_id}") from exc
    except k8s.KubernetesError as exc:
        raise _translated(exc) from exc
    except _CANNOT_REACH_CLUSTER as exc:
        raise _unreachable(exc) from exc
    # The kubelet counts lines by "\n" only. `splitlines` would also split on "\r" from progress
    # bars and return more lines than `limit`.
    return body.removesuffix("\n").split("\n") if body else []


def reads_pod_logs() -> bool:
    """Whether `read_logs` reads the runner pod's own log, which exists only while the Job does."""
    return get_settings().harbor_environment == "kubernetes"


async def pod_waiting_reason(run_id: str) -> str | None:
    """Why the run's pod has not started its container, or None when nothing is waiting.

    `read_logs` answers NotFound alike for a missing Job, a missing pod and a container that has
    not started, so the pod's status is read on its own to tell the last one apart.
    """
    try:
        return await k8s.job_pod_waiting_reason(run_id, namespace=_namespace())
    except k8s.JobNotFound:
        return None
    except k8s.KubernetesError as exc:
        raise _translated(exc) from exc
    except _CANNOT_REACH_CLUSTER as exc:
        raise _unreachable(exc) from exc


async def pod_exit_reason(run_id: str) -> str | None:
    """Why the run's pod's container ended with an error, or None when it did not or the Job is
    gone. A container that could not start logs nothing, so this is the only reason it leaves."""
    try:
        return await k8s.job_pod_exit_reason(run_id, namespace=_namespace())
    except k8s.JobNotFound:
        return None
    except k8s.KubernetesError as exc:
        raise _translated(exc) from exc
    except _CANNOT_REACH_CLUSTER as exc:
        raise _unreachable(exc) from exc


async def stop(run_id: str, cluster: str) -> None:
    """Stop a run; the Job and its pod go away. `cluster` is the name stored on the run row.

    `harbor/entrypoint.sh` catches the SIGTERM the Job pod receives and uploads the artifacts so far
    to GCS. The Job must hold enough time for that upload, which is
    `termination_grace_period_seconds` in `_build_job_request`; shrinking it lets SIGKILL land
    mid-upload and the stopped run leaves no artifacts.

    The Job does not own task pods, so they are not deleted with it; the ownerReference on task pods
    handles them. It is set only when running on the image with the adapter and the two namespaces
    match; the full conditions are in `_owner` in `harbor/agents/task_pod_owner`.
    """
    try:
        await k8s.delete_job(run_id, namespace=_namespace(), server=_server(cluster))
    except k8s.JobNotFound as exc:
        raise NotFound(f"no such run: {run_id}") from exc
    except k8s.KubernetesError as exc:
        raise _translated(exc) from exc
    except (*_CANNOT_REACH_CLUSTER, execution_clusters.UnknownCluster) as exc:
        raise _unreachable(exc) from exc


async def purge(run_id: str, cluster: str) -> None:
    """Clear what this run left on the cluster, skipping what is already gone. `cluster` is the name
    stored on the run row.

    The Secret usually goes with its owner Job (`start`); what is cleared here is left by runs whose
    owner setting could not be rolled back.

    The demo (preview) deployment leaves the cluster alone: it has no permission to create Jobs, so
    it starts no Runs, and trying to clean up would turn 403 into 502 and block the
    deletion itself.
    """
    if get_settings().env == DEMO_ENV:
        return
    with suppress(NotFound):
        # A missing Job is normal: if the TTL already reclaimed it, there is nothing to stop.
        await stop(run_id, cluster)
    try:
        await k8s.delete_secret(run_id, namespace=_namespace(), server=_server(cluster))
    except k8s.KubernetesError as exc:
        # delete_secret swallows only 404; permission errors and outages rise so they are not
        # mistaken for success.
        raise _translated(exc) from exc
    except (*_CANNOT_REACH_CLUSTER, execution_clusters.UnknownCluster) as exc:
        raise _unreachable(exc) from exc


def _namespace() -> str:
    """Namespace runs go to, decided by deployment settings rather than the caller."""
    return get_settings().k8s_namespace


def _translated(exc: k8s.KubernetesError) -> AppError:
    """Translate the adapter's remaining failures into this layer's exceptions.

    `KubernetesError.status` exists so the caller can tell a retryable failure (5xx) from a bad
    request (4xx); that call is made here. 5xx is an upstream outage.

    4xx splits in two. A manifest or argument we built being refused is the request's fault, so 422.
    401 and 403 mean our ServiceAccount lacks permission, which the requester cannot fix; sending
    them as 422 would hide that the fix belongs to the deployment. The log store path
    (`_upstream_status`) folds 4xx by the same rule.

    404 and 409 are caught by each caller first and never reach this function.
    """
    if exc.status in _OUR_CREDENTIALS_FAILED:
        return BenchUpstreamError(str(exc), status_code=502)
    if 400 <= exc.status < 500:
        return ValidationFailed(f"the cluster rejected this run: {exc}")
    return BenchUpstreamError(str(exc), status_code=exc.status)


def _unreachable(exc: Exception) -> AppError:
    """The cluster could not be reached. Nothing for the requester to fix, and worth retrying, so
    503.

    Untranslated, it would hit the catch-all (`_unhandled` in errors.py) and become a 500 with the
    reason lost.
    """
    return BenchUpstreamError(f"cannot reach the cluster: {exc}", status_code=503)


def _upstream_status(exc: GoogleAPIError) -> int:
    """Map a log store failure to the status used in the response.

    Only 5xx is kept as is: 503 versus 500 (retryable or not) is the only basis the caller has.

    4xx cannot be kept because it is ours, not the requester's. `PermissionDenied.code` is 403,
    meaning the server's service account lacks Logging permission, which the requester cannot fix.
    `_app_error` in `errors.py` sends this value as the response status, so without folding here the
    blame would be reversed.

    Unlike the k8s path (`_translated`), which folds 4xx into ValidationFailed: there a 4xx means a
    manifest we built was refused, which really is the request's fault.

    A missing `code` also goes to 502 like 4xx: transport failures and `Unknown` have none, and
    `Cancelled` gives 499, which an HTTP response cannot use.
    """
    status = getattr(exc, "code", None)
    if isinstance(status, int) and 500 <= status <= 599:
        return int(status)
    return 502


def _to_run(status: k8s.JobStatus) -> BenchRun:
    return BenchRun(
        run_id=status.name,
        phase=_PHASE_BY_JOB_PHASE[status.phase],
        started_at=status.started_at,
        finished_at=status.finished_at,
        reason=status.reason,
    )


def result_uri(run_id: str) -> str:
    """Directory holding this run's artifacts; the run record's `source_uri` points at it.

    The same value as `GCS_RESULT_PREFIX` in the Job. If callers rewrote the rule, a change in
    per-environment paths would update only one side, and the mismatch would show only as a 404
    after the run.

    The trailing `/` is there because the reader (`read_text` in `providers/gcp/gcs.py`) appends to
    this value as a prefix.
    """
    return f"{_result_prefix(get_settings(), run_id)}/"


# Name that carries gateway token prices to the Job pod. No import path links it to the reader,
# `PRICING_ENV` in `harbor/plugins/progress.py`; a mismatch leaves cost at the agent's values only.
PRICING_ENV = "HARBOR_MODEL_PRICING"

# Name that carries the serving model table to the Job pod. No import path links it to the reader,
# `SERVED_MODELS_ENV` in `harbor/plugins/progress.py`; a mismatch prices every call at the run
# model's price.
SERVED_MODELS_ENV = "HARBOR_SERVED_MODELS"

# Name that carries task pod `hostAliases` to the Job pod. No import path links it to the reader,
# `HOST_ALIASES_ENV` in `harbor/agents/egress_policy.py`; a mismatch leaves model names unresolved
# in restricted tasks.
TASK_HOST_ALIASES_ENV = "HARBOR_TASK_HOST_ALIASES"

# Name that carries the Run id to the Job pod. `RUN_ID_ENV` in `harbor/agents/task_pod_owner.py`
# sets it as the task pod's `studio_run` label; a mismatch empties the trial panel of the dashboard
# Monitor opens.
STUDIO_RUN_ID_ENV = "HARBOR_STUDIO_RUN_ID"


def _span_prefix(settings: Settings) -> str:
    """Where spans go. An empty string when unset, and publishing is skipped entirely.

    Not split per run: span objects sit flat right under this prefix (the agent SDK's
    `GcsExporter.object_name` rule), and the external table that reads them matches that shape.
    One more level would leave new uploads outside that pattern and the screen empty.

    Changes the scheme: `agent_trace_uri` is the SDK's `gcs://`, but the uploader is gcloud, which
    knows only `gs://`. The conversion lives here because this env's contract, like
    `GCS_RESULT_PREFIX`, is "a prefix gcloud can write to".
    """
    return settings.agent_trace_source_uri.rstrip("/")


def _result_prefix(settings: Settings, run_id: str) -> str:
    """Where this run's artifacts go.

    Without a per-run split, the next run would overwrite the previous one's artifacts. The trailing
    / is stripped from the prefix because GCS treats // literally, and paths would diverge from the
    reader's.

    Ephemeral environments insert the env name as one more level. Runs tried locally or in a demo
    still start real Jobs on the cluster and upload to the same bucket; mixed with deployed runs, it
    could not be told which runs belong to history, since those DBs go away with the process.
    """
    root = settings.harbor_results_uri.rstrip("/")
    if settings.env in EPHEMERAL_ENVS:
        root = f"{root}/{settings.env}"
    return f"{root}/{run_id}"


def is_configured() -> bool:
    """Whether this deployment can submit runs. If not, no unfinished runs appear."""
    return not _missing_settings(get_settings())


def _missing_settings(settings: Settings) -> list[str]:
    """The settings, by environment variable name, that keep this deployment from running a Run.

    A `file://` results or span directory needs the storage claim: without it the runner writes
    into its own pod, and the results and spans go with the pod.
    """
    missing = [name.upper() for name in required_settings(settings) if not getattr(settings, name)]
    local = any(
        storage.is_local(uri) for uri in (settings.harbor_results_uri, settings.agent_trace_uri)
    )
    if local and not settings.k8s_job_storage_claim:
        missing.append("K8S_JOB_STORAGE_CLAIM")
    return missing


def _configured_settings() -> Settings:
    """Settings with every value a run needs; refused before submission if any is empty.

    Partial injection is the worst case: the Job passes k8s validation and starts, the benchmark
    runs to the end burning credits, and only then do the results turn out misplaced or missing.
    """
    settings = get_settings()
    missing = _missing_settings(settings)
    if missing:
        # Which value is empty matters to whoever fixes the deployment, not to the requester. In the
        # message, `_app_error` in errors.py would put it in the response body as is.
        logger.error("bench is not configured: %s not set", ", ".join(missing))
        raise BenchNotConfigured("bench is not configured.")
    return settings


def _argv() -> list[str]:
    """The harbor command. Agent selection is not here; job.yaml does it.

    With `-a`, harbor empties `config.agents` and rebuilds it from CLI flags alone
    (`build_job_config` in harbor 0.25.0 cli/jobs.py), discarding job.yaml's `agents:` along with
    its registry_entry and env. `-m` is used only in that branch, so it is left out too.

    `--plugin` is unrelated to that branch: harbor always attaches it right after `Job.create`
    (`attach_job_plugins` in harbor 0.25.0 cli/job_plugins.py). It cannot be attached through
    job.yaml's `plugins:` key, which is deprecated and ignored (models/job/config.py in the same
    version).
    """
    return [
        ENTRYPOINT_PATH,
        "harbor",
        "run",
        "-c",
        JOB_CONFIG_PATH,
        # Without it, harbor waits for confirmation input and the Job hangs.
        "-y",
        "--jobs-dir",
        JOBS_DIR,
        "--plugin",
        PROGRESS_PLUGIN,
    ]


def _dataset_config(dataset: str, version: str, task_names: list[str], *, in_house: bool) -> dict:
    """One harbor DatasetConfig, for job.yaml's `datasets:`.

    Datasets from the deployment's own dataset repo (`in_house`) are given by `repo`, with the
    version (commit sha) after `@` in the repo address. harbor picks the entry by name from that
    repo's `registry.json` and takes the tasks at that commit (harbor 0.25.0
    `registry/client/git_repo.py`). The registry's version field is not sent: the commit decides the
    version, and that field is a human label (`registry.REPO_DATASETS_REPO`).
    """
    # Tasks come from the harbor registry. `tasks:` points at local directories in the Job pod,
    # where no such files exist.
    #
    # A version, when present, is always pinned so comparisons know which version ran. When empty
    # the key is left out; sending version: '' would make harbor look for a version named ''.
    #
    # Names with '/' are resolved by harbor as packages, and that path reads ref, not version
    # (`DatasetConfig._get_package_task_configs` in harbor 0.25.0 models/job/config.py). Sent as
    # version, the value would be silently ignored and latest picked.
    #
    # Wrapped in str() because PyYAML cannot represent objects that are not str subclasses and dies
    # with RepresenterError, an exception no handler in this app owns.
    names = [str(name) for name in task_names]
    if in_house:
        check_commit_version(dataset, version)
        repo = repo_datasets_git_url(get_settings().repo_datasets_repo)
        return {"repo": f"{repo}@{version}", "name": dataset, "task_names": names}
    return {
        "name": dataset,
        **({("ref" if "/" in dataset else "version"): version} if version else {}),
        "task_names": names,
    }


def check_commit_version(dataset: str, version: str) -> None:
    """Versions of the deployment's own datasets take only a commit sha.

    When the part after `@` is not a sha, harbor resolves it with `git ls-remote <url> <ref>`
    without a `--` before the argument (`GitRepoRegistryClient._get_resolved_sha` in harbor
    0.25.0), so a value like `--upload-pack=...` would become a git option and run a command in a
    Job pod that holds the clone token. Empty values are refused too: following the head would leave
    the version unrecorded.
    """
    if not re.fullmatch(COMMIT_SHA_PATTERN, version):
        raise ValidationFailed(
            f"The version of {dataset} must be a 40-character commit. {version!r} cannot be used; "
            "check the version and submit again.",
            code="dataset_version_not_sha",
            params={"dataset": dataset, "version": repr(version)},
        )


def git_credential(token: str | None) -> dict[str, str]:
    """Turn a PAT into a `model_env` item for cloning private repos.

    Builds only the rule body. `_git_insteadof_switches` adds the two switches that turn it on while
    assembling the Job spec. They are kept apart because the body holds the token and must go in the
    per-run Secret, while the switches are not secret and go in plain env.

    Without a token, an empty dict; building the rule with None would put a credential string with a
    literal `None` in the Secret.
    """
    if not token:
        return {}
    return {GIT_INSTEAD_OF_KEY: f"url.https://x-access-token:{token}@{GIT_REWRITE_HOST}/.insteadOf"}


def agent_index_credential(username: str, password: str) -> dict[str, str]:
    """Turn private index credentials into `model_env` items; an empty dict if either is empty.

    These go only to the Job pod. `_agent_config` drops these names from `agents[].env`, and the
    adapter passes them into the task container only for the `uv sync` exec.

    Not in `distribution.uvx`'s env, because harbor writes that env into the launcher script as
    `export` lines, and the script travels to GCS as a run artifact. Secrets take the Secret path,
    and the install command and launcher keep only the names.
    """
    if not username or not password:
        return {}
    return {AGENT_INDEX_USERNAME_KEY: username, AGENT_INDEX_PASSWORD_KEY: password}


def _git_insteadof_switches(model_env: dict[str, str]) -> dict[str, str]:
    """The two values that turn on the insteadOf rule, sent as the Job pod's plain env.

    Private repos are cloned in the Job pod, since task containers have no git. The rule body (the
    token string) is in the per-run Secret and enters the same pod through `env_from_secrets`, so
    only the switches go here, and they are not secret.

    Not in `agents[].env`, which is the task container's exec env (`scoped_exec_env` in harbor
    0.25.0 environments/base.py): the Job pod process would not see the value, and the token would
    show in the task pod's process list instead.
    """
    if GIT_INSTEAD_OF_KEY not in model_env:
        return {}
    return {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_VALUE_0": f"https://{GIT_REWRITE_HOST}/"}


def _agent_config(
    agent: str,
    model: str,
    agent_kwargs: dict[str, Any],
    agent_source: str | None,
    agent_ref: str | None,
    model_env: dict[str, str],
    agent_provider: str,
    api_base: str,
    agent_env: dict[str, str],
    trace_uri: str,
    agent_log: bool,
    log_level: str,
    selection: str,
    model_keys_in_agent_env: bool,
    model_host_ips: list[str],
) -> dict:
    """One harbor AgentConfig, for job.yaml's `agents:`.

    Given `module:Class` in `agent`, harbor reads it as an import path
    (`AgentFactory.create_agent_from_config` in harbor 0.25.0 agents/factory.py); our adapters come
    in that form. Without `agent_source`, a built-in harbor agent is picked by name, and the
    caller's `agent_kwargs` and env still go in. When both are empty, leaving only name and model,
    it is an agent with no arguments, such as oracle.
    """
    config: dict = {"name": agent, "model_name": model}
    kwargs = dict(agent_kwargs)

    if agent_source:
        # The adapter gets only the agent repo's location. The Job pod fetches the repo into the
        # task container, where it runs in its own layout; the repo does not know harbor.
        #
        # The adapter builds the registry entry (distribution and model translation). Building it
        # here would make this module know harbor's ACP schema and change with the executor.
        kwargs["agent_source"] = agent_source
        if agent_ref:
            kwargs["agent_ref"] = agent_ref

    # Secrets are written by name only, and harbor resolves the values from the Job pod's env
    # (`resolve_env_vars` in harbor 0.25.0 utils/env.py), which comes from the per-run Secret
    # model_env creates. Only values that are entirely ${VAR} are resolved (fullmatch in the same
    # function), so composed strings cannot be used, and names are copied as is.
    #
    # Git credentials are left out. This block becomes the task container's exec env (harbor
    # overlays it with `scoped_exec_env` in environments/base.py), where nothing is cloned;
    # including it would expose the token in the task pod's process list for no use. Private index
    # credentials are left out too: the adapter reads them in the Job pod and passes them only to
    # the `uv sync` exec.
    #
    # With `model_keys_in_agent_env` false, not even names are written. That is for agents running
    # in the Job pod: the keys are already in that process's os.environ through `env_from_secrets`,
    # and writing them here would only export the same values into the task shell. The caller
    # decides where values go.
    env = (
        {
            name: f"${{{name}}}"
            for name in model_env
            if name
            not in (
                GIT_INSTEAD_OF_KEY,
                VERIFIER_API_KEY_KEY,
                AGENT_INDEX_USERNAME_KEY,
                AGENT_INDEX_PASSWORD_KEY,
            )
        }
        if model_keys_in_agent_env
        else {}
    )
    # Non-secret values such as model limits are written as is. harbor substitutes only values that
    # are entirely `${...}` and passes the rest through (`resolve_env_vars` in harbor 0.25.0
    # utils/env.py), so the Secret path is not needed. The caller knows which agent reads what; if
    # this module knew, changing executors would reach here.
    env |= agent_env
    # Which provider and address to call go the same way, and the key is left out when empty. An
    # empty string would be read as a provider name or address and fail at setup. A name with no
    # address is fine for providers whose address the agent already knows.
    if agent_provider:
        env[AGENT_PROVIDER_KEY] = agent_provider
    if api_base:
        env[AGENT_BASE_URL_KEY] = api_base
    # The trace destination goes the same way, and the key is left out when empty; an empty string
    # would be read as the destination and fail at setup.
    if trace_uri:
        env[AGENT_TRACE_KEY] = trace_uri
    # Verbosity must go with a destination; alone it has nowhere to write and no log appears. With
    # only a destination, verbosity is the agent's choice.
    if agent_log or log_level:
        env[AGENT_LOG_KEY] = AGENT_LOG_PATH
    if log_level:
        env[AGENT_LOG_LEVEL_KEY] = log_level
    # The selection goes the same way, and the key is left out when empty. An empty object on a run
    # that picked nothing would run the same but leave job.yaml looking like a run that picked a
    # selection. The caller decides what to send, since deciding what is on needs the commit's list
    # file.
    if selection:
        env[AGENT_SELECTION_KEY] = selection
    if env:
        config["env"] = env

    if kwargs:
        config["kwargs"] = kwargs
    # Entries that open the model host in tasks whose agent phase is restricted; harbor merges them
    # into the agent phase policy (`resolve_trial_network_plan` in harbor 0.25.0
    # `trial/network_policy.py`). IPs rather than names: the GKE patch takes only IPv4 in the
    # allowlist and refuses names when creating the environment (`capabilities` in
    # `harbor/agents/egress_policy.py`). The key is left out when empty.
    if model_host_ips:
        config["extra_allowed_hosts"] = list(model_host_ips)
    return config


def _host_aliases(host: str, ips: list[str]) -> str:
    """JSON of the `hostAliases` entries; an empty string when there are none, and the patch leaves
    the pod spec alone."""
    if not host or not ips:
        return ""
    return json.dumps([{"ip": ip, "hostnames": [host]} for ip in ips])


def _gke_cluster_env(settings: Settings, target: execution_clusters.Target) -> dict[str, str]:
    """The GKE coordinates the runner's entrypoint needs. A `kubernetes` deployment has none."""
    if settings.harbor_environment != "gke":
        return {}
    return {
        # Used by the entrypoint when gcloud get-credentials builds the kubeconfig. job.yaml carries
        # the same value, but harbor reads that one; the shell is not made to parse yaml.
        "HARBOR_GKE_CLUSTER": target.harbor_gke_cluster,
        "HARBOR_GKE_REGION": target.harbor_gke_region,
        "HARBOR_GKE_PROJECT": target.harbor_gke_project,
        # Project of the task image repository. The runner reads it to decide image references and
        # the build project, falling back to the cluster project above. Runs on every cluster use
        # the same repository, so it is one setting.
        "HARBOR_GKE_REGISTRY_PROJECT": settings.harbor_gke_registry_project,
    }


def _task_build_env(settings: Settings) -> dict[str, str]:
    """Where the runner builds task images: with Cloud Build on `gke`, with the deployment's own
    BuildKit on `kubernetes`."""
    if settings.harbor_environment == "kubernetes":
        return {
            "HARBOR_TASK_BUILDKIT_ADDRESS": settings.harbor_task_buildkit_address,
            "HARBOR_TASK_BUILD_REGISTRY": settings.harbor_task_build_registry,
        }
    if settings.harbor_environment != "gke":
        return {}
    return {
        "HARBOR_TASK_BUILD_SERVICE_ACCOUNT": settings.harbor_task_build_service_account,
        "HARBOR_TASK_BUILD_SOURCE_STAGING": settings.harbor_task_build_source_staging,
        "HARBOR_TASK_BUILD_BASE_MIRROR": settings.harbor_task_build_base_mirror,
    }


def _environment_config(settings: Settings, target: execution_clusters.Target) -> dict[str, Any]:
    """job.yaml's `environment`: where harbor starts each trial's task pod."""
    if settings.harbor_environment == "kubernetes":
        return {
            "import_path": KUBERNETES_ENVIRONMENT_IMPORT_PATH,
            "kwargs": {"namespace": settings.harbor_task_namespace},
        }
    return {
        "type": "gke",
        # harbor passes these kwargs straight to the environment constructor. The keys are argument
        # names of harbor's GKEEnvironment.__init__ and cannot be renamed.
        "kwargs": {
            "project_id": target.harbor_gke_project,
            "cluster_name": target.harbor_gke_cluster,
            "region": target.harbor_gke_region,
            "namespace": settings.harbor_task_namespace,
            "registry_location": settings.harbor_gke_registry_location,
            "registry_name": settings.harbor_gke_registry,
        },
    }


def _job_config(
    run_id: str,
    dataset: str,
    version: str,
    task_names: list[str],
    n_concurrent_trials: int,
    agent: str,
    model: str,
    agent_kwargs: dict[str, Any],
    agent_source: str | None,
    agent_ref: str | None,
    model_env: dict[str, str],
    agent_provider: str,
    api_base: str,
    agent_env: dict[str, str],
    trace_uri: str,
    agent_log: bool,
    log_level: str,
    selection: str,
    model_keys_in_agent_env: bool,
    model_host_ips: list[str],
    timeout_multiplier: float,
    verifier_env: dict[str, str],
    in_house_dataset: bool,
    target: execution_clusters.Target,
) -> str:
    """The harbor JobConfig, returned as content rather than written to a file.

    `JobRequest` has no configMap field, and its one volume is the deployment's results claim,
    so env is the only way to hand the pod a file of its own.
    """
    settings = get_settings()
    config = {
        "job_name": run_id,
        "jobs_dir": JOBS_DIR,
        "n_concurrent_trials": n_concurrent_trials,
        # Multiplies the agent, verifier, setup and environment build timeouts each task declares
        # (`_resolve_timeout_sec` in harbor 0.25.0 trial/trial.py). The default 1.0 is written too,
        # so job.yaml alone shows this run's multiplier.
        "timeout_multiplier": timeout_multiplier,
        "retry": SETUP_RETRY,
        "environment": _environment_config(settings, target),
        "datasets": [_dataset_config(dataset, version, task_names, in_house=in_house_dataset)],
        "agents": [
            _agent_config(
                agent,
                model,
                agent_kwargs,
                agent_source,
                agent_ref,
                model_env,
                agent_provider,
                api_base,
                agent_env,
                trace_uri,
                agent_log,
                log_level,
                selection,
                model_keys_in_agent_env,
                model_host_ips,
            )
        ],
    }
    # Sent only for tasks whose grading step calls a model. harbor overlays it on the task's
    # `[verifier.env]` and passes it to the grading script's env (`verify` in harbor 0.25.0
    # `verifier/verifier.py`). Like `agents[].env` above, keys are written by name and harbor
    # resolves them from the Job pod's env.
    if VERIFIER_API_KEY_KEY in model_env:
        config["verifier"] = {
            "env": {**verifier_env, VERIFIER_API_KEY_KEY: f"${{{VERIFIER_API_KEY_KEY}}}"}
        }
    # sort_keys off keeps the order above for human readers; harbor does not care about order.
    return yaml.safe_dump(config, sort_keys=False)
