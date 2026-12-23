#!/usr/bin/env python3
"""Offline regression tests for `KubernetesEnvironment`.

The Kubernetes API is faked at the client methods harbor calls; the exec connection is faked
below `agents.detached_exec`. A fake gcloud on PATH records any call.

Skips (exit 0) when harbor[gke] is not installed.
Run: PYTHONPATH=../backend/src python3 agents/test_kubernetes_environment.py
"""

import asyncio
import contextlib
import json
import logging
import os
import shutil
import socket
import stat
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    import harbor  # noqa: F401
    import kubernetes  # noqa: F401
except ImportError as exc:  # pragma: no cover - harbor[gke] missing in this environment
    print(f"SKIP: harbor[gke] is not installed ({exc})")
    sys.exit(0)

# The plugin import installs the patches, as harbor's `--plugin` does in the runner.
import plugins.progress  # noqa: F401
from harbor.environments.base import ExecResult
from harbor.environments.factory import EnvironmentFactory
from harbor.environments.gke import GKEEnvironment, KubernetesClientManager
from harbor.models.task.config import EnvironmentConfig, NetworkMode, NetworkPolicy
from harbor.models.trial.config import EnvironmentConfig as TrialEnvironmentConfig
from harbor.models.trial.paths import TrialPaths
from kubernetes import client as k8s_client
from kubernetes.client.rest import ApiException

from agents import detached_exec, egress_policy, kubernetes_environment, task_pod_owner
from agents import egress_network_policy as shared_egress
from agents.egress_network_policy import EgressPolicyNotEnforced
from agents.kubernetes_environment import KubernetesEnvironment

IMPORT_PATH = "agents.kubernetes_environment:KubernetesEnvironment"
NAMESPACE = "bench"
IMAGE = "alexgshaw/hello-world:20251031"
DIGEST = "sha256:" + "a" * 64
SERVICE_HOST = "10.96.0.1"
RUNNER = {"K8S_POD_NAME": "runner-abc", "K8S_POD_UID": "uid-runner", "K8S_POD_NAMESPACE": NAMESPACE}
CLUSTER = {"KUBERNETES_SERVICE_HOST": SERVICE_HOST, "KUBERNETES_SERVICE_PORT": "443"}
NO_NETWORK = NetworkPolicy(network_mode=NetworkMode.NO_NETWORK)

failures: list[str] = []


@contextlib.contextmanager
def _environ(**values):
    """Set (or, with None, remove) environment variables for the block."""
    saved = {name: os.environ.get(name) for name in values}
    for name, value in values.items():
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value
    try:
        yield
    finally:
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


@contextlib.contextmanager
def _replaced(owner, **attrs):
    saved = {name: getattr(owner, name) for name in attrs}
    for name, value in attrs.items():
        setattr(owner, name, value)
    try:
        yield
    finally:
        for name, value in saved.items():
            setattr(owner, name, value)


def _path_without_gcloud() -> str:
    return os.pathsep.join(
        d for d in os.environ.get("PATH", "").split(os.pathsep) if not (Path(d) / "gcloud").exists()
    )


def _fake_gcloud(tmp: Path) -> tuple[str, Path]:
    """A PATH whose gcloud records its argv. Any gcloud the code runs is this one."""
    bin_dir = tmp / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    log = tmp / "gcloud.log"
    log.write_text("")
    script = bin_dir / "gcloud"
    script.write_text(f'#!/bin/sh\necho "gcloud $*" >> {log}\nexit 1\n')
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return f"{bin_dir}{os.pathsep}{_path_without_gcloud()}", log


class _Cluster:
    """The API server as far as this environment uses it: pods in one namespace."""

    def __init__(self) -> None:
        self.created: list = []
        self.deleted: list[str] = []
        self.policies: list[dict] = []
        self.incluster_loads = 0

    def create_pod(self, api, namespace, body, **kwargs):
        self.created.append((namespace, body))
        return body

    def read_pod(self, name, namespace, **kwargs):
        if name in self.deleted or not any(b.metadata.name == name for _, b in self.created):
            raise ApiException(status=404, reason="Not Found")
        main = SimpleNamespace(
            name="main",
            ready=True,
            image_id=f"docker.io/{IMAGE.split(':')[0]}@{DIGEST}",
            state=SimpleNamespace(terminated=None, waiting=None),
        )
        return SimpleNamespace(
            metadata=SimpleNamespace(uid="uid-task"),
            status=SimpleNamespace(
                phase="Running", reason=None, message=None, container_statuses=[main]
            ),
        )

    def delete_pod(self, name, namespace, **kwargs):
        self.deleted.append(name)

    def create_policy(self, namespace, body, **kwargs):
        self.policies.append(body)

    def load_incluster(self, *args, **kwargs):
        self.incluster_loads += 1

    @contextlib.contextmanager
    def serving(self):
        """Route the client calls here. Pod creation keeps the runner's own patch on top."""
        manager = kubernetes_environment._InClusterClientManager
        with (
            _replaced(task_pod_owner, _ORIGINAL_CREATE_POD=self.create_pod),
            _replaced(
                k8s_client.CoreV1Api,
                read_namespaced_pod=self.read_pod,
                delete_namespaced_pod=self.delete_pod,
            ),
            _replaced(
                k8s_client.NetworkingV1Api,
                create_namespaced_network_policy=self.create_policy,
            ),
            _replaced(kubernetes_environment.k8s_config, load_incluster_config=self.load_incluster),
            _replaced(manager, _instance=None),
        ):
            yield


class _Pod:
    """The task container behind the exec connection, below `agents.detached_exec`.

    `cut` names commands whose first exec is cut without an end marker (exit 0, as the API server
    reports a dropped stream); the reattached exec then returns `exit_codes[command]`. `probe` is
    the `nc` exit code the egress check prints, as a list consumed one per probe (last repeats).
    """

    def __init__(self, *, cut=(), exit_codes=None, probe=(0,)) -> None:
        self.cut = set(cut)
        self.exit_codes = exit_codes or {}
        self.probe = list(probe)
        self.commands: list[str] = []
        self.execs = 0

    async def __call__(self, environment, command, cwd=None, env=None, timeout_sec=None, user=None):
        self.execs += 1
        inner = (env or {}).get(detached_exec._COMMAND_ENV, command)
        token = command.split(detached_exec._DIR_PREFIX, 1)[1].split()[0].strip("'")
        if inner in self.cut:
            self.cut.discard(inner)
            self.commands.append(inner)
            return ExecResult(stdout="", stderr=None, return_code=0)
        if inner not in self.commands:
            self.commands.append(inner)
        stdout, code = "", self.exit_codes.get(inner, 0)
        if egress_policy._PROBE_EXIT_PREFIX in inner:
            value = self.probe.pop(0) if len(self.probe) > 1 else self.probe[0]
            stdout = f"{egress_policy._PROBE_EXIT_PREFIX}{value}{egress_policy._PROBE_EXIT_END}"
        elif "memory.events" in inner:
            stdout = "oom 0\noom_kill 0"
        return ExecResult(
            stdout=f"{stdout}\n{detached_exec._DONE} {token} {code}\n", stderr=None, return_code=0
        )


def _task_dir(tmp: Path, *, compose: bool = False, dockerfile: bool = False) -> Path:
    env_dir = tmp / "environment"
    env_dir.mkdir(parents=True, exist_ok=True)
    if compose:
        (env_dir / "docker-compose.yaml").write_text("services:\n  main:\n    build: .\n")
    if dockerfile:
        (env_dir / "Dockerfile").write_text("FROM python:3.11-slim\n")
    return env_dir


def _create(tmp: Path, *, image: str | None = IMAGE, phases=(), compose=False, dockerfile=False):
    """Build the environment the way harbor does from the server's job.yaml block."""
    config = TrialEnvironmentConfig.model_validate(
        {"import_path": IMPORT_PATH, "kwargs": {"namespace": NAMESPACE}}
    )
    trial_dir = tmp / "hello-world__k8s01"
    return EnvironmentFactory.create_environment_from_config(
        config,
        environment_dir=_task_dir(tmp, compose=compose, dockerfile=dockerfile),
        environment_name="hello-world",
        session_id=f"{trial_dir.name}__env",
        trial_paths=TrialPaths(trial_dir=trial_dir),
        task_env_config=EnvironmentConfig(docker_image=image),
        logger=logging.getLogger("k8s-env-test"),
        phase_network_policies=list(phases),
    )


async def _noop(*args, **kwargs):
    return None


def _quiet(env) -> None:
    """Skip the stream-level calls the fake pod cannot answer: the exec readiness ping and tar
    transfers. They open their own websocket and run no gcloud."""
    env._wait_for_container_exec_ready = _noop
    env.upload_file = _noop
    env.upload_dir = _noop


def _check_preflight() -> None:
    with (
        tempfile.TemporaryDirectory() as tmp,
        _environ(
            PATH=_path_without_gcloud(),
            HOME=tmp,
            KUBECONFIG=str(Path(tmp) / "missing-kubeconfig"),
        ),
    ):
        if shutil.which("gcloud"):
            failures.append("test setup: gcloud is still on PATH")
        try:
            EnvironmentFactory.run_preflight(type=None, import_path=IMPORT_PATH)
        except BaseException as exc:  # noqa: BLE001 - SystemExit is what GKE raises
            failures.append(f"preflight failed without gcloud and kubeconfig: {exc!r}")
        gke_refused = False
        try:
            GKEEnvironment.preflight()
        except SystemExit:
            gke_refused = True
        if not gke_refused:
            failures.append("test setup: GKEEnvironment.preflight passed without gcloud")


def _check_factory() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        path, log = _fake_gcloud(Path(tmp))
        with _environ(PATH=path, GCP_PROJECT=None, GOOGLE_CLOUD_PROJECT=None):
            env = _create(Path(tmp))
        if type(env) is not KubernetesEnvironment or env.namespace != NAMESPACE:
            failures.append(f"factory built {type(env).__name__} in {env.namespace!r}")
        if log.read_text():
            failures.append(f"building the environment ran gcloud: {log.read_text()}")


def _trial(
    tmp: Path,
    cluster: _Cluster,
    pod: _Pod,
    *,
    image=IMAGE,
    force_build=False,
    compose=False,
    dockerfile=False,
    **environ,
):
    """Run start, one exec, and stop. Returns (env, exec result or the exception, gcloud log)."""
    path, log = _fake_gcloud(tmp)
    # No builder unless the caller passes BUILDER, whatever the shell running this has set.
    environ = {
        **RUNNER,
        **CLUSTER,
        **dict.fromkeys(BUILDER),
        "PATH": environ.pop("PATH", path),
        **environ,
    }
    outcome = None
    with (
        _environ(**environ),
        cluster.serving(),
        _replaced(detached_exec, _ORIGINAL_EXEC=pod, RETRY_INTERVAL_SEC=0),
    ):
        env = _create(tmp, image=image, compose=compose, dockerfile=dockerfile)
        _quiet(env)

        async def run():
            try:
                await env.start(force_build=force_build)
                return await env.exec("agent-run")
            finally:
                await env.stop(delete=True)

        try:
            outcome = asyncio.run(run())
        except Exception as exc:  # noqa: BLE001 - the caller checks which one
            outcome = exc
    return env, outcome, log.read_text()


def _check_trial() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        cluster = _Cluster()
        pod = _Pod(cut={"agent-run"}, exit_codes={"agent-run": 7})
        env, outcome, gcloud = _trial(tmp, cluster, pod)
        if isinstance(outcome, Exception):
            failures.append(f"trial failed: {outcome!r}")
            return
        if gcloud:
            failures.append(f"the trial ran gcloud: {gcloud}")
        if outcome.return_code != 7:
            failures.append(f"exec after a cut returned {outcome.return_code}, not the command's 7")
        if pod.execs < 2:
            failures.append("the cut exec was not reattached")
        if cluster.incluster_loads != 1:
            failures.append(f"in-cluster config loaded {cluster.incluster_loads} times, not once")
        if KubernetesClientManager._instance is not None:
            failures.append("the GKE client manager (gcloud kubeconfig) was created")
        if len(cluster.created) != 1:
            failures.append(f"{len(cluster.created)} pods created, not 1")
            return
        namespace, body = cluster.created[0]
        image = body.spec.containers[0].image
        if namespace != NAMESPACE or image != IMAGE:
            failures.append(
                f"task pod is {image!r} in {namespace!r}, not {IMAGE!r} in {NAMESPACE!r}"
            )
        owners = body.metadata.owner_references or []
        if len(owners) != 1 or (owners[0].kind, owners[0].name, owners[0].uid) != (
            "Pod",
            RUNNER["K8S_POD_NAME"],
            RUNNER["K8S_POD_UID"],
        ):
            failures.append(f"task pod owners are not the runner pod alone: {owners}")
        trial_dir = Path(env.trial_paths.trial_dir)
        started = trial_dir / "start-environment.json"
        exited = trial_dir / "pod-exit.json"
        if not started.exists():
            failures.append("start did not write start-environment.json")
        else:
            entry = json.loads(started.read_text()).get("environments", {}).get(env.session_id, {})
            if entry.get("image") != IMAGE or entry.get("digest") != DIGEST:
                failures.append(f"start-environment.json entry is wrong: {entry}")
        if not exited.exists():
            failures.append("stop did not write pod-exit.json")
        else:
            entry = json.loads(exited.read_text()).get(env.session_id, {})
            if entry.get("phase") != "Running" or entry.get("oom_kills") != 0:
                failures.append(f"pod-exit.json entry is wrong: {entry}")
        if cluster.deleted != [env.pod_name]:
            failures.append(f"stop deleted {cluster.deleted}, not the task pod")


def _check_mirror() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        cluster = _Cluster()
        mirror = "registry.example.com/dockerhub"
        _, outcome, gcloud = _trial(
            Path(tmp), cluster, _Pod(), HARBOR_TASK_IMAGE_REGISTRY_MIRROR=mirror
        )
        image = cluster.created[0][1].spec.containers[0].image if cluster.created else None
        if isinstance(outcome, Exception) or image != f"{mirror}/{IMAGE}" or gcloud:
            failures.append(f"mirror rewrite changed: {image!r}, {outcome!r}, gcloud={gcloud!r}")


BUILDER = {
    "HARBOR_TASK_BUILDKIT_ADDRESS": "tcp://buildkitd:1234",
    "HARBOR_TASK_BUILD_REGISTRY": "192.0.2.10:5000",
}


def _fake_buildctl(tmp: Path, exit_code: int) -> tuple[str, Path]:
    """A PATH (with the fake gcloud) whose buildctl records its argv and exits with `exit_code`."""
    path, _ = _fake_gcloud(tmp)
    log = tmp / "buildctl.log"
    log.write_text("")
    script = tmp / "bin" / "buildctl"
    script.write_text(f'#!/bin/sh\necho "$*" >> {log}\necho "step failed"\nexit {exit_code}\n')
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return path, log


def _built_trial(tmp: Path, *, cached: bool, exit_code: int = 0):
    """A task without `docker_image` but with a Dockerfile, under the local builder settings.
    Returns (cluster, outcome, buildctl argv lines, manifest lookups)."""
    cluster = _Cluster()
    path, log = _fake_buildctl(tmp, exit_code)
    lookups: list[str] = []

    def manifest_exists(image):
        lookups.append(image)
        return cached

    with _replaced(kubernetes_environment, _manifest_exists=manifest_exists):
        env, outcome, _ = _trial(
            tmp, cluster, _Pod(), image=None, dockerfile=True, PATH=path, **BUILDER
        )
    return env, cluster, outcome, log.read_text().splitlines(), lookups


def _check_built_image() -> None:
    """Missing from the registry: built once, pushed, and the pod runs the built image."""
    with tempfile.TemporaryDirectory() as tmp:
        env, cluster, outcome, builds, lookups = _built_trial(Path(tmp), cached=False)
        expected = f"192.0.2.10:5000/tasks:{env.environment_id}"
        image = cluster.created[0][1].spec.containers[0].image if cluster.created else None
        if isinstance(outcome, Exception) or image != expected:
            failures.append(f"built task pod runs {image!r}, not {expected!r}: {outcome!r}")
        if lookups != [expected]:
            failures.append(f"registry lookups were {lookups}, not one for {expected!r}")
        if len(builds) != 1:
            failures.append(f"buildctl ran {len(builds)} times, not once: {builds}")
        elif (
            "--addr tcp://buildkitd:1234 build --frontend dockerfile.v0" not in builds[0]
            or f"type=image,name={expected},push=true,registry.insecure=true" not in builds[0]
            or f"context={env.environment_dir} " not in builds[0]
        ):
            failures.append(f"buildctl argv changed: {builds[0]}")


def _check_cached_image() -> None:
    """Already in the registry: no build, and the pod runs it."""
    with tempfile.TemporaryDirectory() as tmp:
        env, cluster, outcome, builds, _ = _built_trial(Path(tmp), cached=True)
        image = cluster.created[0][1].spec.containers[0].image if cluster.created else None
        if isinstance(outcome, Exception) or image != f"192.0.2.10:5000/tasks:{env.environment_id}":
            failures.append(f"cached image not used: {image!r}, {outcome!r}")
        if builds:
            failures.append(f"a cached image was built again: {builds}")


def _check_manifest_lookup() -> None:
    """The registry lookup asks for the tag's manifest: found on 200, missing on 404 and when
    nothing answers, so a missing image is built rather than failing the trial."""
    asked: list[tuple[str, str]] = []

    class Registry(BaseHTTPRequestHandler):
        def do_HEAD(self) -> None:
            asked.append((self.path, self.headers.get("Accept", "")))
            self.send_response(200 if self.path == "/v2/tasks/manifests/present" else 404)
            self.end_headers()

        def log_message(self, *args) -> None:
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Registry) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        address = f"127.0.0.1:{server.server_address[1]}"
        found = kubernetes_environment._manifest_exists(f"{address}/tasks:present")
        missing = kubernetes_environment._manifest_exists(f"{address}/tasks:absent")
        server.shutdown()
    # Bound but not listening, so the port refuses and no other process can take it meanwhile.
    with contextlib.closing(socket.socket()) as unused:
        unused.bind(("127.0.0.1", 0))
        closed = f"127.0.0.1:{unused.getsockname()[1]}"
        refused = kubernetes_environment._manifest_exists(f"{closed}/tasks:present")
    if (found, missing, refused) != (True, False, False):
        failures.append(f"manifest lookup: 200, 404, refused gave {(found, missing, refused)}")
    paths = [path for path, _ in asked]
    if paths != ["/v2/tasks/manifests/present", "/v2/tasks/manifests/absent"]:
        failures.append(f"manifest lookup asked for {paths}")
    wanted = kubernetes_environment.prebuilt_image._MANIFEST_ACCEPT
    if any(accept != wanted for _, accept in asked):
        failures.append(f"manifest lookup sent another Accept header: {asked}")


def _check_failed_build() -> None:
    """A failed build ends the trial before any pod, with buildctl's last lines after the
    user-facing reason."""
    with tempfile.TemporaryDirectory() as tmp:
        _, cluster, outcome, _, _ = _built_trial(Path(tmp), cached=False, exit_code=1)
        text = str(outcome)
        if not isinstance(outcome, RuntimeError) or not text.startswith(
            "Could not prepare the environment of task 'hello-world'."
        ):
            failures.append(f"failed build raised {outcome!r}")
        elif "step failed" not in text:
            failures.append(f"failed build dropped buildctl's output: {text!r}")
        if cluster.created:
            failures.append("a task pod was created after a failed build")


def _check_cancelled_build() -> None:
    """When harbor's build_timeout_sec cancels `start` mid-build, buildctl does not outlive it."""
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        path, _ = _fake_gcloud(tmp)
        pid_file = tmp / "buildctl.pid"
        script = tmp / "bin" / "buildctl"
        script.write_text(f"#!/bin/sh\necho $$ > {pid_file}\nexec sleep 30\n")
        script.chmod(script.stat().st_mode | stat.S_IEXEC)
        cluster = _Cluster()
        with (
            _environ(**RUNNER, **CLUSTER, PATH=path, **BUILDER),
            cluster.serving(),
            _replaced(kubernetes_environment, _manifest_exists=lambda image: False),
        ):
            env = _create(tmp, image=None, dockerfile=True)
            _quiet(env)

            async def run():
                async with asyncio.timeout(1):
                    await env.start(force_build=False)

            try:
                asyncio.run(run())
                failures.append("start under an expired timeout returned")
            except TimeoutError:
                pass
        pid = int(pid_file.read_text()) if pid_file.exists() else None
        alive = True
        if pid is not None:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                alive = False
        if pid is None or alive:
            failures.append(f"buildctl {pid} still runs after the start was cancelled")
        if cluster.created:
            failures.append("a task pod was created after a cancelled build")


def _check_refused(label: str, needle: str, **kwargs) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        cluster = _Cluster()
        _, outcome, gcloud = _trial(Path(tmp), cluster, _Pod(), **kwargs)
        if not isinstance(outcome, Exception) or needle not in str(outcome):
            failures.append(f"{label}: expected an error naming {needle!r}, got {outcome!r}")
        if cluster.created:
            failures.append(f"{label}: a task pod was created before the error")
        if gcloud:
            failures.append(f"{label}: gcloud ran: {gcloud}")


def _check_probe_target() -> None:
    with tempfile.TemporaryDirectory() as tmp, _environ(**CLUSTER):
        env = _create(Path(tmp), phases=[NO_NETWORK])
        k8s_target = egress_policy.probe_target(env)
    gke_target = egress_policy.probe_target(
        SimpleNamespace()  # GKEEnvironment defines no egress_probe_target
    )
    if k8s_target[0] == "169.254.169.254" or k8s_target != (SERVICE_HOST, 443):
        failures.append(f"kubernetes probe target is {k8s_target}")
    if gke_target != ("169.254.169.254", 80) or hasattr(GKEEnvironment, "egress_probe_target"):
        failures.append(f"GKE probe target changed: {gke_target}")

    # An allowlist that covers the probe target cannot be confirmed, so the task is refused.
    covering = NetworkPolicy(network_mode=NetworkMode.ALLOWLIST, allowed_hosts=["10.96.0.0/12"])
    with tempfile.TemporaryDirectory() as tmp, _environ(**CLUSTER):
        try:
            _create(Path(tmp), phases=[covering])
            failures.append("allowlist covering the API server Service was accepted")
        except ValueError as exc:
            if SERVICE_HOST not in str(exc):
                failures.append(f"covering allowlist refused for another reason: {exc}")
    # Outside a pod there is no Service address; a restricted task is refused up front.
    with (
        tempfile.TemporaryDirectory() as tmp,
        _environ(KUBERNETES_SERVICE_HOST=None, KUBERNETES_SERVICE_PORT=None),
    ):
        try:
            _create(Path(tmp), phases=[NO_NETWORK])
            failures.append("restricted task accepted without KUBERNETES_SERVICE_HOST")
        except ValueError as exc:
            if "KUBERNETES_SERVICE_HOST" not in str(exc):
                failures.append(f"missing Service address refused for another reason: {exc}")


def _apply(probe: list[int]):
    """Switch a started task pod to no-network. Returns (outcome, pod, cluster)."""
    cluster = _Cluster()
    pod = _Pod(probe=probe)
    with (
        tempfile.TemporaryDirectory() as tmp,
        _environ(**RUNNER, **CLUSTER),
        cluster.serving(),
        _replaced(detached_exec, _ORIGINAL_EXEC=pod),
        _replaced(shared_egress, CONFIRM_TIMEOUT_SEC=0.3, _PROBE_INTERVAL_SEC=0.01),
    ):
        env = _create(Path(tmp), phases=[NO_NETWORK])
        _quiet(env)

        async def run():
            await env.start(force_build=False)
            try:
                await env._apply_network_policy(NO_NETWORK)
            finally:
                await env.stop(delete=True)

        try:
            outcome = asyncio.run(run())
        except Exception as exc:  # noqa: BLE001 - the caller checks which one
            outcome = exc
    return outcome, pod, cluster


def _check_enforcement() -> None:
    # Reachable before the policy, blocked after: the phase starts.
    outcome, pod, cluster = _apply([0, 1])
    probes = [c for c in pod.commands if egress_policy._PROBE_EXIT_PREFIX in c]
    if isinstance(outcome, Exception):
        failures.append(f"enforced policy was not confirmed: {outcome!r}")
    if not probes or f"{SERVICE_HOST} 443" not in probes[0] or "169.254.169.254" in probes[0]:
        failures.append(f"probe did not target the API server Service: {probes}")
    if len(cluster.policies) != 1:
        failures.append(f"{len(cluster.policies)} NetworkPolicies created, not 1")

    # Still reachable after the policy: the cluster does not enforce NetworkPolicy.
    outcome, _, _ = _apply([0])
    if not isinstance(outcome, EgressPolicyNotEnforced):
        failures.append(f"unenforced policy did not raise EgressPolicyNotEnforced: {outcome!r}")


def _check_incluster_client() -> None:
    """The client manager reads the ServiceAccount config and never runs gcloud."""
    with tempfile.TemporaryDirectory() as tmp:
        path, log = _fake_gcloud(Path(tmp))
        cluster = _Cluster()
        with _environ(PATH=path, KUBECONFIG=str(Path(tmp) / "missing")), cluster.serving():
            manager = asyncio.run(kubernetes_environment._InClusterClientManager.get_instance())
            api = asyncio.run(manager.get_client("", "", ""))
        if cluster.incluster_loads != 1 or not isinstance(api, k8s_client.CoreV1Api):
            failures.append(f"in-cluster client not configured: loads={cluster.incluster_loads}")
        if log.read_text():
            failures.append(f"client setup ran gcloud: {log.read_text()}")


def main() -> int:
    _check_preflight()
    _check_factory()
    _check_incluster_client()
    _check_trial()
    _check_mirror()
    _check_refused("undeclared image", "prebuilt environment", image=None, dockerfile=True)
    _check_refused("undeclared compose image", "cannot build", image=None, compose=True)
    _check_refused(
        "no image, no Dockerfile, no builder",
        "Task 'hello-world' comes with no environment to start, so it cannot run here. Choose "
        "another dataset.",
        image=None,
    )
    _check_refused("force_build", "force_build", force_build=True)
    _check_built_image()
    _check_cached_image()
    _check_manifest_lookup()
    _check_failed_build()
    _check_refused(
        "no image and no Dockerfile",
        "Task 'hello-world' comes with no environment to start, so it cannot run here. Choose "
        "another dataset.",
        image=None,
        **BUILDER,
    )
    _check_cancelled_build()
    _check_refused(
        "compose task without image under the builder",
        "This install cannot build the environment of task 'hello-world'.",
        image=None,
        compose=True,
        **BUILDER,
    )
    _check_refused(
        "other namespace", "differs from the runner pod's namespace", K8S_POD_NAMESPACE="runners"
    )
    _check_refused("no downward API", "K8S_POD_UID", K8S_POD_UID=None)
    _check_probe_target()
    _check_enforcement()

    for line in failures:
        print(f"FAIL: {line}")
    if failures:
        return 1
    print(
        "OK: preflight without gcloud, factory, in-cluster client, declared image, built and "
        "cached image, failed and cancelled build, refusals before the pod, owner, start and "
        "exit records, reattached exec, egress probe target"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
