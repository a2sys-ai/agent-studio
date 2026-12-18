"""Applying and checking per-pod NetworkPolicy. The k8s API is faked; the tests check the policy
object's shape and the order of `probe` checks."""

import os
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from kubernetes import client as k8s

from agents import egress_network_policy as egress_policy
from agents.egress_network_policy import (
    EgressPolicy,
    EgressPolicyNotEnforced,
    NetworkMode,
    apply,
    pod_labels,
    policy_name,
)

POD = "abs-module-cache-flags-xyz"


class FakeCluster:
    """Records NetworkPolicy and pod lookups. With `existing`, create ends in 409."""

    def __init__(self, *, existing=False, missing_on_delete=False):
        self.calls = []
        self.existing = existing
        self.missing_on_delete = missing_on_delete

    def networking(self, _api):
        cluster = self

        class Networking:
            def create_namespaced_network_policy(self, namespace, body):
                cluster.calls.append(("create", namespace, body))
                if cluster.existing:
                    raise k8s.ApiException(status=409)

            def patch_namespaced_network_policy(self, name, namespace, body):
                cluster.calls.append(("patch", name, namespace, body))

            def delete_namespaced_network_policy(self, name, namespace):
                cluster.calls.append(("delete", name, namespace))
                if cluster.missing_on_delete:
                    raise k8s.ApiException(status=404)

        return Networking()

    def core(self, _api):
        cluster = self

        class Core:
            def read_namespaced_pod(self, name, namespace):
                cluster.calls.append(("read_pod", name, namespace))
                return SimpleNamespace(metadata=SimpleNamespace(uid="pod-uid-1"))

        return Core()


@pytest.fixture
def cluster(monkeypatch):
    fake = FakeCluster()
    monkeypatch.setattr(egress_policy.k8s, "NetworkingV1Api", fake.networking)
    monkeypatch.setattr(egress_policy.k8s, "CoreV1Api", fake.core)
    monkeypatch.setattr(egress_policy, "_PROBE_INTERVAL_SEC", 0)
    return fake


def probe_sequence(*results):
    """A `probe` that returns results in turn and then keeps returning the last one."""
    seen = []

    async def probe():
        value = results[min(len(seen), len(results) - 1)]
        seen.append(value)
        return value

    probe.seen = seen
    return probe


async def test_no_network_creates_one_policy_that_selects_only_this_pod(cluster):
    probe = probe_sequence(True, True, False)

    await apply(None, "bench", POD, EgressPolicy(NetworkMode.NO_NETWORK), probe=probe)

    (create,) = [c for c in cluster.calls if c[0] == "create"]
    body = create[2]
    assert create[1] == "bench"
    assert body["metadata"]["name"] == policy_name(POD)
    assert body["spec"] == {
        "podSelector": {"matchLabels": pod_labels(POD)},
        "policyTypes": ["Egress"],
    }
    # no-network means no allow rule. Even in an empty list, a rule without `to` opens everything.
    assert "egress" not in body["spec"]
    (owner,) = body["metadata"]["ownerReferences"]
    assert (owner["kind"], owner["name"], owner["uid"]) == ("Pod", POD, "pod-uid-1")
    # See it open before applying, then repeat until it is blocked.
    assert probe.seen == [True, True, False]


async def test_allowlist_opens_every_port_of_each_ipv4_entry_and_nothing_else(cluster):
    policy = EgressPolicy(NetworkMode.ALLOWLIST, ("34.117.108.149", "10.0.0.0/8"))

    await apply(None, "bench", POD, policy, probe=probe_sequence(True, False))

    (create,) = [c for c in cluster.calls if c[0] == "create"]
    # harbor's allow entries have no port and mean "allow this host". No DNS rule either.
    assert create[2]["spec"]["egress"] == [
        {"to": [{"ipBlock": {"cidr": "34.117.108.149/32"}}, {"ipBlock": {"cidr": "10.0.0.0/8"}}]}
    ]


async def test_an_allowlist_with_no_entries_blocks_like_no_network(cluster):
    await apply(
        None,
        "bench",
        POD,
        EgressPolicy(NetworkMode.ALLOWLIST, ()),
        probe=probe_sequence(True, False),
    )

    (create,) = [c for c in cluster.calls if c[0] == "create"]
    # A rule with an empty `to` matches every destination, so only no rule blocks everything.
    assert "egress" not in create[2]["spec"]


def test_a_pod_name_longer_than_a_label_value_is_rejected():
    # Label values are limited to 63 characters; past that the API server rejects pod creation.
    assert pod_labels("p" * 63) == {egress_policy.LABEL: "p" * 63}
    with pytest.raises(ValueError, match="63자"):
        pod_labels("p" * 64)


@pytest.mark.parametrize("host", ["api.openai.com", "*.example.com", "2001:db8::1", "10.0.0.1/8"])
async def test_entries_networkpolicy_cannot_enforce_are_rejected_before_any_call(cluster, host):
    probe = probe_sequence(True)

    with pytest.raises(ValueError, match="집행할 수 없는"):
        await apply(None, "bench", POD, EgressPolicy(NetworkMode.ALLOWLIST, (host,)), probe=probe)

    assert cluster.calls == []
    assert probe.seen == []


async def test_an_existing_policy_has_its_spec_replaced_not_deleted(cluster):
    cluster.existing = True

    await apply(
        None, "bench", POD, EgressPolicy(NetworkMode.NO_NETWORK), probe=probe_sequence(True, False)
    )

    kinds = [c[0] for c in cluster.calls]
    # Deleting and recreating would lift the block in between.
    assert "delete" not in kinds
    (patch,) = [c for c in cluster.calls if c[0] == "patch"]
    assert patch[1:3] == (policy_name(POD), "bench")
    assert patch[3] == [
        {
            "op": "replace",
            "path": "/spec",
            "value": {"podSelector": {"matchLabels": pod_labels(POD)}, "policyTypes": ["Egress"]},
        }
    ]


async def test_public_deletes_the_policy_and_waits_until_the_target_opens(cluster):
    cluster.missing_on_delete = True
    probe = probe_sequence(False, False, True)

    await apply(None, "bench", POD, EgressPolicy(NetworkMode.PUBLIC), probe=probe)

    # A pod no policy selects is public. Already missing gives the same result.
    assert cluster.calls == [("delete", policy_name(POD), "bench")]
    assert probe.seen == [False, False, True]


async def test_a_target_already_closed_before_the_policy_cannot_confirm_anything(cluster):
    with pytest.raises(EgressPolicyNotEnforced, match="걸기 전부터"):
        await apply(
            None, "bench", POD, EgressPolicy(NetworkMode.NO_NETWORK), probe=probe_sequence(False)
        )

    assert [c[0] for c in cluster.calls] == []


async def test_a_policy_never_seen_enforced_raises_instead_of_starting_the_phase(
    cluster, monkeypatch
):
    monkeypatch.setattr(egress_policy, "CONFIRM_TIMEOUT_SEC", 0)

    with pytest.raises(EgressPolicyNotEnforced, match="막히지 않았다"):
        await apply(
            None, "bench", POD, EgressPolicy(NetworkMode.NO_NETWORK), probe=probe_sequence(True)
        )


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q", "-o", "asyncio_mode=auto"]))
