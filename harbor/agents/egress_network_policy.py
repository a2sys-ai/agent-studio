"""Enforce one pod's egress with a Kubernetes NetworkPolicy.

Each pod gets one NetworkPolicy selecting only it. Policies selecting a pod are a union, so the
isolation floor is computed into this one object. public deletes the object.

The Kubernetes API cannot tell when nodes applied the rules, so `apply` returns only after
`probe`, a connection attempt from inside the pod, confirms it.
"""

from __future__ import annotations

import asyncio
import ipaddress
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import StrEnum

from kubernetes import client as k8s

# Pod label the policy selects, set at pod creation via `pod_labels`; adding it later would also
# need pods patch permission.
LABEL = "agent-studio/egress-pod"

# Past this the policy counts as not enforced, so no phase starts unblocked.
CONFIRM_TIMEOUT_SEC = 10.0
_PROBE_INTERVAL_SEC = 0.2


class NetworkMode(StrEnum):
    """Same values as harbor's `NetworkMode`, so task declarations carry over unchanged."""

    PUBLIC = "public"
    NO_NETWORK = "no-network"
    ALLOWLIST = "allowlist"


@dataclass(frozen=True)
class EgressPolicy:
    """Egress policy of one pod.

    `allowed_hosts` takes harbor's allow entry kinds as is (hostname, `*.` wildcard, IPv4 and
    IPv6 addresses and CIDRs). Only IPv4 addresses and IPv4 CIDRs are enforced through
    NetworkPolicy; `apply` rejects the rest.
    """

    mode: NetworkMode = NetworkMode.PUBLIC
    allowed_hosts: tuple[str, ...] = ()


class EgressPolicyNotEnforced(RuntimeError):
    """`probe` could not confirm the policy took effect; the phase must not start."""


def pod_labels(pod: str) -> dict[str, str]:
    """Labels to set at pod creation; the policy's `podSelector` uses them to select only that pod.

    Names over the 63-character label limit raise ValueError up front.
    """
    if len(pod) > 63:
        raise ValueError(f"pod 이름이 라벨 값 한도(63자)를 넘는다: {pod!r}")
    return {LABEL: pod}


def policy_name(pod: str) -> str:
    """Name of the pod's NetworkPolicy, one per pod."""
    return f"egress-{pod}"


def ipv4_blocks(hosts: tuple[str, ...]) -> list[str]:
    """Allow entries as `ipBlock.cidr`; ValueError for anything but IPv4 addresses and CIDRs.

    Public so callers (the harbor GKE patch) can reject a policy up front with the same rule.
    """
    blocks = []
    for host in hosts:
        try:
            network = ipaddress.ip_network(host, strict=True)
        except ValueError:
            raise ValueError(f"NetworkPolicy 로 집행할 수 없는 허용 항목: {host!r}") from None
        if network.version != 4:
            raise ValueError(f"NetworkPolicy 로 집행할 수 없는 허용 항목: {host!r}")
        blocks.append(str(network))
    return blocks


def _spec(pod: str, policy: EgressPolicy) -> dict:
    """no-network is an Egress policy with no allow rule; allowlist opens all ports of each entry.

    harbor's allow entries have no port and mean "allow this host", so ports are not narrowed.
    No rule opens DNS (53) by itself, since DNS queries would leave a channel to the outside.
    """
    spec: dict = {
        "podSelector": {"matchLabels": pod_labels(pod)},
        "policyTypes": ["Egress"],
    }
    # An empty allowlist gets no rule, since a rule with empty `to` matches every destination.
    blocks = ipv4_blocks(policy.allowed_hosts) if policy.mode == NetworkMode.ALLOWLIST else []
    if blocks:
        spec["egress"] = [{"to": [{"ipBlock": {"cidr": block}} for block in blocks]}]
    return spec


async def apply(
    api: k8s.ApiClient,
    namespace: str,
    pod: str,
    policy: EgressPolicy,
    *,
    probe: Callable[[], Awaitable[bool]],
) -> None:
    """Apply the policy to the pod and return after `probe` confirms it took effect.

    `api` is a synchronous client called through `asyncio.to_thread`, as the harbor GKE
    environment calls it.

    `probe` returns True if a connection to a should-be-blocked destination got through. It must
    be open before a restricted policy applies, so only switches from or to public are accepted.
    """
    networking = k8s.NetworkingV1Api(api)
    name = policy_name(pod)
    if policy.mode == NetworkMode.PUBLIC:
        try:
            await asyncio.to_thread(networking.delete_namespaced_network_policy, name, namespace)
        except k8s.ApiException as exc:
            if exc.status != 404:
                raise
        await _confirm(probe, reachable=True, pod=pod, policy=policy)
        return

    spec = _spec(pod, policy)
    if not await probe():
        raise EgressPolicyNotEnforced(
            f"{pod}: 정책을 걸기 전부터 시도 목적지가 막혀 있어 반영을 확인할 수 없다"
        )
    owner = await asyncio.to_thread(k8s.CoreV1Api(api).read_namespaced_pod, pod, namespace)
    body = {
        "apiVersion": "networking.k8s.io/v1",
        "kind": "NetworkPolicy",
        "metadata": {
            "name": name,
            # Deleted with the pod. Both are always in the same namespace, so the policy is never
            # deleted early for lack of a visible owner.
            "ownerReferences": [
                {
                    "apiVersion": "v1",
                    "kind": "Pod",
                    "name": pod,
                    "uid": owner.metadata.uid,
                    "blockOwnerDeletion": False,
                }
            ],
        },
        "spec": spec,
    }
    try:
        await asyncio.to_thread(networking.create_namespaced_network_policy, namespace, body)
    except k8s.ApiException as exc:
        if exc.status != 409:
            raise
        # Deleting and recreating would lift the block in between, so the spec is replaced.
        patch = [{"op": "replace", "path": "/spec", "value": spec}]
        await asyncio.to_thread(networking.patch_namespaced_network_policy, name, namespace, patch)
    await _confirm(probe, reachable=False, pod=pod, policy=policy)


async def _confirm(
    probe: Callable[[], Awaitable[bool]], *, reachable: bool, pod: str, policy: EgressPolicy
) -> None:
    """Repeat `probe` until it returns `reachable`; raise past the time limit."""
    deadline = time.monotonic() + CONFIRM_TIMEOUT_SEC
    while await probe() != reachable:
        if time.monotonic() >= deadline:
            state = "열리지" if reachable else "막히지"
            raise EgressPolicyNotEnforced(
                f"{pod}: {policy.mode} 를 건 뒤 {CONFIRM_TIMEOUT_SEC}초 안에 "
                f"시도 목적지가 {state} 않았다"
            )
        await asyncio.sleep(_PROBE_INTERVAL_SEC)
