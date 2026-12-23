"""Run task pods on any Kubernetes cluster, without gcloud.

Extends harbor's `GKEEnvironment` and replaces only the places it calls gcloud:

- `preflight` requires neither the gcloud CLI nor a kubeconfig file.
- The project lookup (`_get_default_project`) returns an empty project instead of asking gcloud.
- The API client comes from the runner pod's ServiceAccount (`load_incluster_config`), not from a
  kubeconfig written by `gcloud container clusters get-credentials`.
- Task images are never looked up in or built with Artifact Registry and Cloud Build. A task runs
  the `docker_image` it declares. A task without one is built from its `environment/Dockerfile` by
  BuildKit at `BUILDKIT_ADDRESS_ENV` and kept in the registry at `BUILD_REGISTRY_ENV`, when both are
  set (the Compose install sets them); otherwise it is refused. `force_build` is refused.

The runner's patches replace methods on `GKEEnvironment` itself, so overrides here call `super()`
to keep them.
"""

from __future__ import annotations

import asyncio
import os
import time
import urllib.error
import urllib.request

from harbor.environments.gke import GKEEnvironment, KubernetesClientManager
from kubernetes import config as k8s_config

from agents import prebuilt_image
from agents.task_pod_owner import POD_NAME_ENV, POD_NAMESPACE_ENV, POD_UID_ENV

# The API server's Service address, set in every container. Egress checks connect here because a
# task pod reaches it without internet access unless a NetworkPolicy blocks egress.
SERVICE_HOST_ENV = "KUBERNETES_SERVICE_HOST"
SERVICE_PORT_ENV = "KUBERNETES_SERVICE_PORT"

# Where tasks without a declared image are built (`tcp://host:port` of buildkitd) and the registry
# (`host:port`, plain HTTP) the image is pushed to and the cluster pulls from.
BUILDKIT_ADDRESS_ENV = "HARBOR_TASK_BUILDKIT_ADDRESS"
BUILD_REGISTRY_ENV = "HARBOR_TASK_BUILD_REGISTRY"
# One repository for every built image. The tag is harbor's `environment_id`, a hash of
# `environment/`, so tasks with the same environment share one image and a changed one gets a new
# tag.
BUILT_REPOSITORY = "tasks"
# Lines of buildctl's output kept in the error of a failed build.
_BUILD_OUTPUT_TAIL = 30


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

    def _builder(self) -> tuple[str, str] | None:
        """buildkitd address and registry for tasks without a declared image, or None if unset."""
        address = os.environ.get(BUILDKIT_ADDRESS_ENV, "").strip()
        registry = os.environ.get(BUILD_REGISTRY_ENV, "").strip().rstrip("/")
        return (address, registry) if address and registry else None

    def _get_image_url(self) -> str:
        if self.task_env_config.docker_image:
            return prebuilt_image.image_url(self)
        builder = self._builder()
        if builder is None:
            raise ValueError(_MISSING_IMAGE.format(task=self.environment_name))
        return f"{builder[1]}/{BUILT_REPOSITORY}:{self.environment_id}"

    async def _image_exists(self) -> bool:
        """A declared image is the cluster's to pull. A built one is looked up in the registry."""
        if self.task_env_config.docker_image:
            return True
        return await asyncio.to_thread(_manifest_exists, self._get_image_url())

    async def _build_and_push_image(self) -> None:
        """Build `environment/` with BuildKit for the node's own platform and push it."""
        builder = self._builder()
        if builder is None:
            raise RuntimeError(_NO_BUILD.format(task=self.environment_name))
        image = self._get_image_url()
        context = str(self.environment_dir)
        argv = [
            "buildctl",
            "--addr",
            builder[0],
            "build",
            "--frontend",
            "dockerfile.v0",
            "--local",
            f"context={context}",
            "--local",
            f"dockerfile={context}",
            "--output",
            f"type=image,name={image},push=true,registry.insecure=true",
        ]
        self.logger.info(f"Building task image {image}")
        started = time.monotonic()
        process = await asyncio.create_subprocess_exec(
            *argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT
        )
        try:
            output, _ = await process.communicate()
        finally:
            # harbor bounds `start` by the task's build_timeout_sec and cancels it when that runs
            # out; the build must not outlive the trial.
            if process.returncode is None:
                process.kill()
                await process.wait()
        if process.returncode != 0:
            tail = "\n".join(output.decode(errors="replace").splitlines()[-_BUILD_OUTPUT_TAIL:])
            raise RuntimeError(f"{_BUILD_FAILED.format(task=self.environment_name)}\n\n{tail}")
        self.logger.info(f"Built task image {image} in {time.monotonic() - started:.0f}s")

    async def start(self, force_build: bool) -> None:
        """Refuse what this environment cannot run before any pod exists, then start as on GKE."""
        if force_build:
            raise RuntimeError(_NO_BUILD.format(task=self.environment_name))
        if not self.task_env_config.docker_image:
            # Only a task with a Dockerfile can be built, so only its error asks for builds.
            if self._compose_mode:
                raise ValueError(_COMPOSE_NOT_BUILT.format(task=self.environment_name))
            if not self._environment_definition_path.exists():
                raise ValueError(_NOTHING_TO_BUILD.format(task=self.environment_name))
            if self._builder() is None:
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


def _manifest_exists(image: str) -> bool:
    """Whether the plain HTTP registry has `image` (`host:port/repository:tag`). Any answer other
    than a manifest reads as missing, so the image is built again."""
    host, _, path = image.partition("/")
    repository, _, tag = path.rpartition(":")
    request = urllib.request.Request(
        f"http://{host}/v2/{repository}/manifests/{tag}", method="HEAD"
    )
    request.add_header("Accept", prebuilt_image._MANIFEST_ACCEPT)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return 200 <= response.status < 300
    except (urllib.error.URLError, OSError):
        return False


_MISSING_IMAGE = (
    "Task {task!r} comes without a prebuilt environment, and this install is not set up to build "
    "one. Choose another dataset, or ask an administrator to turn on task image builds."
)
_NO_BUILD = (
    "force_build is not supported by the kubernetes environment (task {task!r}). Turn force_build "
    "off."
)
_NOTHING_TO_BUILD = (
    "Task {task!r} comes with no environment to start, so it cannot run here. Choose another "
    "dataset."
)
_COMPOSE_NOT_BUILT = (
    "This install cannot build the environment of task {task!r}. Choose another dataset."
)
_BUILD_FAILED = (
    "Could not prepare the environment of task {task!r}. Try the Run again; if it fails again, "
    "choose another dataset."
)
