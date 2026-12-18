"""Submits Kubernetes Jobs and reads their results.

The names re-exported here are the whole provider surface; there is no need to import the inner
modules.

    from studio.providers import k8s

    status = await k8s.submit_job(
        k8s.JobRequest(
            name=f"run-{run_id}",
            image="harbor:1.2.3",
            command=["harbor", "run", "--agent", "acp"],
            env={"RUN_ID": run_id},
            env_from_secrets=["openrouter"],
            labels={"app": "sandbox", "run": run_id},
        )
    )

The Job functions take `namespace` as a keyword argument and default to `Settings.k8s_namespace`.
The default only saves typing for the common case; the caller decides where things go.

Every function also takes `server`. Given an `ApiServer` it connects to that API server, otherwise
to the cluster the server runs in.

    await k8s.get_job_status(name, namespace="scratch")

Job pods run as `Settings.k8s_job_service_account`. Callers that do not need its permissions pick
another ServiceAccount with `JobRequest.service_account_name`.

This package knows nothing about harbor. What to run arrives as `command`, and building that argv
is the caller's job.
"""

from studio.providers.k8s.cluster import (
    ApiServer,
    JobAlreadyExists,
    JobNotFound,
    KubernetesError,
)
from studio.providers.k8s.jobs import (
    KEEP_THROUGH_SCALE_DOWN,
    JobPhase,
    JobRequest,
    JobStatus,
    StorageClaim,
    delete_job,
    get_job_status,
    job_pod_exit_reason,
    job_pod_waiting_reason,
    read_job_logs,
    submit_job,
)
from studio.providers.k8s.secrets import (
    create_secret,
    delete_secret,
    own_secret,
)

__all__ = [
    "ApiServer",
    "KEEP_THROUGH_SCALE_DOWN",
    "JobAlreadyExists",
    "JobNotFound",
    "JobPhase",
    "JobRequest",
    "JobStatus",
    "KubernetesError",
    "StorageClaim",
    "create_secret",
    "delete_job",
    "delete_secret",
    "get_job_status",
    "job_pod_exit_reason",
    "job_pod_waiting_reason",
    "own_secret",
    "read_job_logs",
    "submit_job",
]
