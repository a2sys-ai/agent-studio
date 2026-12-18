"""Patch that edits task pod creation requests: sets the Job pod as owner and adds the Run label.

harbor creates task pods without an `ownerReference`, so if harbor dies before cleanup (OOM,
eviction, a stuck exec) the pod keeps holding the node. With the Job pod as owner, k8s garbage
collection reaps it. The Job pod, not the Job, because only the pod knows its own uid at start
(downward API).

The k8s client is patched rather than harbor's 200-line `GKEEnvironment.start`, and in the
creation request rather than after, so no orphan window remains. Only pods labeled `app=sandbox`
are touched, which covers task pods and compose DinD pods.
"""

from __future__ import annotations

import os
from typing import Any

try:
    from kubernetes import client as k8s_client
except ImportError:  # pragma: no cover - harbor installed without `[gke]`
    # Without `[gke]` no task pods are created, so there is nothing to own.
    k8s_client = None

# Duplicated from backend `providers/k8s/jobs.py`, which the Job container cannot import.
POD_NAME_ENV = "K8S_POD_NAME"
POD_UID_ENV = "K8S_POD_UID"
POD_NAMESPACE_ENV = "K8S_POD_NAMESPACE"

# Must match `STUDIO_RUN_ID_ENV` in backend `services/bench.py`.
RUN_ID_ENV = "HARBOR_STUDIO_RUN_ID"
# Label selecting a Run's task pods (e.g. `deploy/helm/uninstall.sh`).
RUN_LABEL_KEY = "studio_run"

_TASK_POD_LABEL_KEY = "app"
_TASK_POD_LABEL_VALUE = "sandbox"

_ORIGINAL_CREATE_POD = None if k8s_client is None else k8s_client.CoreV1Api.create_namespaced_pod


def _owner(namespace: str) -> Any:
    """Owner for pods created in this namespace. None if one cannot be attached.

    None outside a Job, or across namespaces: k8s deletes a dependent at once when its owner is
    not in the same namespace.
    """
    name = os.environ.get(POD_NAME_ENV, "")
    uid = os.environ.get(POD_UID_ENV, "")
    own_namespace = os.environ.get(POD_NAMESPACE_ENV, "")
    if not (name and uid and own_namespace) or own_namespace != namespace:
        return None
    return k8s_client.V1OwnerReference(
        api_version="v1",
        kind="Pod",
        name=name,
        uid=uid,
        # Blocking would delay the Job pod's deletion until this pod is gone.
        block_owner_deletion=False,
    )


def _is_task_pod(body: Any) -> bool:
    """Whether this request creates a task pod."""
    labels = getattr(getattr(body, "metadata", None), "labels", None) or {}
    return labels.get(_TASK_POD_LABEL_KEY) == _TASK_POD_LABEL_VALUE


def create_namespaced_pod(self, namespace: str, body: Any, **kwargs: Any) -> Any:
    """For task pods, create with owner and Run label attached. Others pass through unchanged."""
    if _is_task_pod(body):
        owner = _owner(namespace)
        if owner is not None:
            body.metadata.owner_references = [owner]
        run_id = os.environ.get(RUN_ID_ENV, "")
        if run_id:
            body.metadata.labels = {**body.metadata.labels, RUN_LABEL_KEY: run_id}
    return _ORIGINAL_CREATE_POD(self, namespace=namespace, body=body, **kwargs)


def install() -> None:
    """Apply the patch. Called when the progress plugin (`plugins/progress.py`) is imported."""
    if k8s_client is None:
        return
    k8s_client.CoreV1Api.create_namespaced_pod = create_namespaced_pod
