"""Run task pods on any Kubernetes cluster, without gcloud.

Extends harbor's `GKEEnvironment` and replaces only the places it calls gcloud:

- `preflight` requires neither the gcloud CLI nor a kubeconfig file.
- The project lookup (`_get_default_project`) returns an empty project instead of asking gcloud.
- The API client comes from the runner pod's ServiceAccount (`load_incluster_config`), not from a
  kubeconfig written by `gcloud container clusters get-credentials`.
- Task images are never looked up in or built with Artifact Registry and Cloud Build. A task must
  declare `docker_image`, and `force_build` is refused.

The runner's patches replace methods on `GKEEnvironment` itself, so overrides here call `super()`
to keep them.
"""

from __future__ import annotations

import os

from harbor.environments.gke import GKEEnvironment, KubernetesClientManager
from kubernetes import config as k8s_config

from agents import prebuilt_image
from agents.task_pod_owner import POD_NAME_ENV, POD_NAMESPACE_ENV, POD_UID_ENV

# The API server's Service address, set in every container. Egress checks connect here because a
# task pod reaches it without internet access unless a NetworkPolicy blocks egress.
SERVICE_HOST_ENV = "KUBERNETES_SERVICE_HOST"
SERVICE_PORT_ENV = "KUBERNETES_SERVICE_PORT"


class _InClusterClientManager(KubernetesClientManager):
    """harbor's client manager, configured from the pod's ServiceAccount instead of gcloud, with its
    own singleton so configurations never mix."""

    _instance = None

    def _init_client(self, cluster_name: str, region: str, project_id: str) -> None:
        if self._initialized:
            return
        k8s_config.load_incluster_config()
        self._initialized = True
        self._cluster_name = cluster_name
        self._region = region
        self._project_id = project_id


class KubernetesEnvironment(GKEEnvironment):
    """A task pod in `namespace` of the cluster the runner pod runs in."""

    def __init__(self, *args, namespace: str, **kwargs) -> None:
        super().__init__(
            *args,
            cluster_name="",
            region="",
            namespace=namespace,
            registry_location="",
            registry_name="",
            **kwargs,
        )

    @classmethod
    def preflight(cls) -> None:
        """Nothing to check before the job starts. The client is configured when a trial starts."""

    def _get_default_project(self) -> str:
        return ""

    async def _ensure_client(self) -> None:
        if self._client_manager is None:
            self._client_manager = await _InClusterClientManager.get_instance()
        if self._core_api is None:
            self._core_api = await self._client_manager.get_client(
                self.cluster_name, self.region, self.project_id
            )

    @property
    def egress_probe_target(self) -> tuple[str, int]:
        """Where `agents.egress_policy` connects from the task pod to confirm a policy applies."""
        host = os.environ.get(SERVICE_HOST_ENV, "")
        port = os.environ.get(SERVICE_PORT_ENV, "")
        if not host or not port.isdigit():
            raise ValueError(
                f"{SERVICE_HOST_ENV} and {SERVICE_PORT_ENV} are not set, so the runner cannot "
                "confirm a network policy is enforced. Run the runner as a pod in the cluster."
            )
        return host, int(port)

    def _validate_definition(self) -> None:
        """The task pod runs the declared image, so no Dockerfile is needed. `start` refuses a
        task without the declaration."""

    def _get_image_url(self) -> str:
        if not self.task_env_config.docker_image:
            raise ValueError(_MISSING_IMAGE.format(task=self.environment_name))
        return prebuilt_image.image_url(self)

    async def _image_exists(self) -> bool:
        return True

    async def _build_and_push_image(self) -> None:
        raise RuntimeError(_NO_BUILD.format(task=self.environment_name))

    async def start(self, force_build: bool) -> None:
        """Refuse what this environment cannot run before any pod exists, then start as on GKE."""
        if force_build:
            raise RuntimeError(_NO_BUILD.format(task=self.environment_name))
        if not self.task_env_config.docker_image:
            raise ValueError(_MISSING_IMAGE.format(task=self.environment_name))
        self._check_runner_namespace()
        await super().start(force_build)

    def _check_runner_namespace(self) -> None:
        """The task pod's owner is the runner pod, and an owner must be in the same namespace.

        Without the owner, a task pod outlives a cancelled run.
        """
        missing = [
            name
            for name in (POD_NAME_ENV, POD_UID_ENV, POD_NAMESPACE_ENV)
            if not os.environ.get(name)
        ]
        if missing:
            raise RuntimeError(
                f"{', '.join(missing)} not set. The runner pod must pass its name, uid and "
                "namespace through the downward API so task pods are deleted with it."
            )
        runner_namespace = os.environ[POD_NAMESPACE_ENV]
        if runner_namespace != self.namespace:
            raise RuntimeError(
                f"Task namespace {self.namespace!r} differs from the runner pod's namespace "
                f"{runner_namespace!r}. A task pod can only be owned by a pod in its own "
                "namespace, so it would not be deleted when the run is cancelled. Run the runner "
                "in the task namespace."
            )


_MISSING_IMAGE = (
    "Task {task!r} does not declare [environment] docker_image. The kubernetes environment runs "
    "only prebuilt images, because building one needs Cloud Build and gcloud."
)
_NO_BUILD = (
    "force_build is not supported by the kubernetes environment (task {task!r}): building an "
    "image needs Cloud Build and gcloud. Declare [environment] docker_image and turn force_build "
    "off."
)
