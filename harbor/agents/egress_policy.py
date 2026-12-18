"""Patch that makes GKE task pods enforce the network policy a task declares per phase.

harbor 0.25.0's GKE environment advertises no network capabilities in direct mode, so tasks that
declare `no-network` phases are rejected. This patch advertises no-network and IPv4 allowlists
with phase switching, enforces each switch with the shared module
(`agents.egress_network_policy`) and confirms it with a probe from the pod.
Only a public baseline is accepted, because policies are applied at phase switches, not at start.

The policy label and the model host's `hostAliases` are set when the pod is created, since
labeling later needs pods patch permission and DNS is blocked under an allowlist.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import shlex

from harbor.environments.capabilities import EnvironmentCapabilities
from harbor.environments.gke import GKEEnvironment
from harbor.models.task.config import NetworkMode as HarborNetworkMode
from harbor.models.task.config import NetworkPolicy

try:
    from kubernetes import client as _k8s_client
except ImportError:  # pragma: no cover - harbor installed without `[gke]`
    # The progress plugin must still import without `[gke]`.
    _k8s_client = None

# Not guarded: swallowing a broken import would silently reject network tasks as unsupported.
if _k8s_client is not None:
    from agents.egress_network_policy import (
        EgressPolicy,
        NetworkMode,
        apply,
        ipv4_blocks,
        pod_labels,
    )

# Uploaded because the task image's tools are unknown; the name `busybox` makes it read its first
# argument as the command.
BUSYBOX_SOURCE = "/bin/busybox"
_BUSYBOX_IN_POD = "/tmp/.agent-studio/busybox"

# On the node, so the probe does not depend on external services.
_PROBE_TARGET = ("169.254.169.254", 80)


def probe_target(env) -> tuple[str, int]:
    """The address the egress check connects to, or the environment's `egress_probe_target`."""
    return getattr(env, "egress_probe_target", None) or _PROBE_TARGET


# Model host name and IP pairs (`[{"ip": ..., "hostnames": [...]}]`) from the backend.
HOST_ALIASES_ENV = "HARBOR_TASK_HOST_ALIASES"

_REACHABLE, _BLOCKED = 0, 1

# Only this line decides: harbor's exec returns 1 on API errors, which must not read as blocked.
_PROBE_EXIT_PREFIX = "egress-probe-exit="
# A line cut mid-number (`127` arriving as `1`) must not read as blocked.
_PROBE_EXIT_END = "."
_PROBE_EXIT_LINE = re.compile(rf"{re.escape(_PROBE_EXIT_PREFIX)}(\d+){re.escape(_PROBE_EXIT_END)}")

# Another trial's download can stall the event loop up to 5 times (harbor's `download_dir`
# retries), so 6 leaves one attempt after that.
_PROBE_ATTEMPTS = 6

_ORIGINAL_CAPABILITIES = GKEEnvironment.capabilities
_ORIGINAL_VALIDATE = GKEEnvironment._validate_network_policy_support
_ORIGINAL_CREATE_POD = GKEEnvironment._create_pod
_ORIGINAL_APPLY_NETWORK_POLICY = GKEEnvironment._apply_network_policy


def capabilities(self) -> EnvironmentCapabilities:
    """Add network capabilities in direct mode only. Compose mode stays as harbor defines it."""
    original = _ORIGINAL_CAPABILITIES.fget(self)
    if self._compose_mode:
        return original
    return original.model_copy(
        update={
            "disable_internet": True,
            "network_allowlist": True,
            "network_allowlist_ipv4_addresses": True,
            "network_allowlist_ipv4_cidrs": True,
            "dynamic_network_policy": True,
        }
    )


def _validate_network_policy_support(self) -> None:
    """Reject declarations this patch cannot enforce in direct mode, then run harbor's check.

    Allow entries covering the probe destination are rejected, since enforcement could not be
    confirmed.
    """
    if self._compose_mode:
        _ORIGINAL_VALIDATE(self)
        return
    if self._network_policy.network_mode != HarborNetworkMode.PUBLIC:
        raise ValueError(
            f"network_mode={self._network_policy.network_mode.value!r} as the environment "
            "baseline is not supported by gke environment. Only phase policies are enforced; "
            "change the baseline to public or reject the task."
        )
    _ORIGINAL_VALIDATE(self)
    restricted = [
        policy
        for policy in self._phase_network_policies
        if policy.network_mode != HarborNetworkMode.PUBLIC
    ]
    if not restricted:
        return
    host = probe_target(self)[0]
    target = ipaddress.ip_address(host)
    for policy in restricted:
        if policy.network_mode != HarborNetworkMode.ALLOWLIST:
            continue
        # Fails unenforceable entries here rather than at a phase switch.
        for block in ipv4_blocks(tuple(policy.allowed_hosts)):
            if target in ipaddress.ip_network(block):
                raise ValueError(
                    f"allowed host {block!r} covers {host}, which the environment "
                    "uses to confirm the policy is enforced; reject the task."
                )


async def _create_pod(self, pod) -> None:
    """Create the task pod with the policy label, plus `hostAliases` for an allowlist phase."""
    restricted = any(
        p.network_mode != HarborNetworkMode.PUBLIC for p in self._phase_network_policies
    )
    if restricted and not self._compose_mode:
        pod.metadata.labels = {**(pod.metadata.labels or {}), **pod_labels(self.pod_name)}
        allowlist = any(
            p.network_mode == HarborNetworkMode.ALLOWLIST for p in self._phase_network_policies
        )
        aliases = os.environ.get(HOST_ALIASES_ENV, "")
        if allowlist and aliases:
            pod.spec.host_aliases = [
                *(pod.spec.host_aliases or []),
                *(_k8s_client.V1HostAlias(**alias) for alias in json.loads(aliases)),
            ]
    await _ORIGINAL_CREATE_POD(self, pod)


async def _apply_network_policy(self, network_policy: NetworkPolicy) -> None:
    """Apply the policy at a phase switch and confirm it with a probe in the pod."""
    if self._compose_mode:
        await _ORIGINAL_APPLY_NETWORK_POLICY(self, network_policy)
        return
    await self._ensure_client()
    # Removed after the check so the agent does not get tools the task image lacked.
    directory = shlex.quote(_BUSYBOX_IN_POD.rsplit("/", 1)[0])
    await self.exec(f"mkdir -p {directory}", user="root")
    await self.upload_file(BUSYBOX_SOURCE, _BUSYBOX_IN_POD)

    async def probe() -> bool:
        busybox = shlex.quote(_BUSYBOX_IN_POD)
        host, port = probe_target(self)
        command = (
            f"{busybox} timeout 3 {busybox} nc -w 1 {host} {port} </dev/null >/dev/null 2>&1; "
            f"echo {_PROBE_EXIT_PREFIX}$?{_PROBE_EXIT_END}"
        )
        for _ in range(_PROBE_ATTEMPTS):
            result = await self.exec(command, user="root", timeout_sec=10)
            code = _probe_exit_code(result.stdout)
            if code is None:
                self.logger.warning(
                    f"egress probe got no result in pod {self.pod_name}, retrying: "
                    f"exec exit {result.return_code}, {result.stderr}"
                )
                continue
            if code not in (_REACHABLE, _BLOCKED):
                raise RuntimeError(f"egress probe failed in pod {self.pod_name}: exit {code}")
            return code == _REACHABLE
        raise RuntimeError(
            f"egress probe got no result in pod {self.pod_name} after {_PROBE_ATTEMPTS} "
            f"attempts: exec exit {result.return_code}, {result.stderr}"
        )

    policy = EgressPolicy(
        NetworkMode(network_policy.network_mode.value), tuple(network_policy.allowed_hosts)
    )
    try:
        await apply(self._api.api_client, self.namespace, self.pod_name, policy, probe=probe)
    finally:
        await self.exec(f"rm -rf {directory}", user="root")


def _probe_exit_code(stdout: str | None) -> int | None:
    """The `nc` exit code the probe printed, or None when the output was cut, so it is retried."""
    for line in (stdout or "").splitlines():
        match = _PROBE_EXIT_LINE.fullmatch(line)
        if match:
            return int(match.group(1))
    return None


def install() -> None:
    """Install the patch; `plugins/progress.py` calls it on import."""
    if _k8s_client is None:
        return
    GKEEnvironment.capabilities = property(capabilities)
    GKEEnvironment._validate_network_policy_support = _validate_network_policy_support
    GKEEnvironment._create_pod = _create_pod
    GKEEnvironment._apply_network_policy = _apply_network_policy
