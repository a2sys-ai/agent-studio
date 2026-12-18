#!/usr/bin/env python3
"""Offline regression tests for the patch that gives task pods an owner.

An owner across namespaces or with an empty uid makes k8s delete the running pod at once.

SKIP (exit 0) when kubernetes is not installed.
Run: python3 agents/test_task_pod_owner.py
"""

import inspect
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    import kubernetes  # noqa: F401
except ImportError as exc:  # pragma: no cover - harbor[gke] not installed in the dev environment
    print(f"SKIP: harbor[gke] 가 없습니다 ({exc})")
    sys.exit(0)

# Importing the plugin applies the patch as `--plugin` does; outside the try so it fails, not skips.
import plugins.progress  # noqa: F401
from kubernetes import client as k8s_client

from agents import task_pod_owner

NAMESPACE = "bench"
POD_NAME = "run-20260814-150406-00b27c-qvhh4"
POD_UID = "ce819a93-2385-42e9-a921-cd40164581bc"

# Literal on purpose: they pin the contract with `_SELF_FIELDS` in backend `providers/k8s/jobs.py`.
ENV = {
    "K8S_POD_NAME": POD_NAME,
    "K8S_POD_UID": POD_UID,
    "K8S_POD_NAMESPACE": NAMESPACE,
}

# Literal for the same reason: `STUDIO_RUN_ID_ENV` in backend `services/bench.py`.
RUN_ID_ENV = "HARBOR_STUDIO_RUN_ID"
RUN_ID = "run-20260814-150406-00b27c"


def _pod(labels):
    """A create request body shaped like the one harbor builds."""
    return k8s_client.V1Pod(
        api_version="v1",
        kind="Pod",
        metadata=k8s_client.V1ObjectMeta(
            name="hf-model-inference--zu9jnhc--env",
            namespace=NAMESPACE,
            labels=labels,
        ),
        spec=k8s_client.V1PodSpec(containers=[]),
    )


def _create(pod, namespace=NAMESPACE, env=ENV):
    """Calls the patched path once and returns the (namespace, body) list the original received."""
    seen = []

    def _sentinel(self, namespace, body, **kwargs):
        seen.append((namespace, body))
        return body

    original = task_pod_owner._ORIGINAL_CREATE_POD
    task_pod_owner._ORIGINAL_CREATE_POD = _sentinel
    saved = {key: os.environ.get(key) for key in (*ENV, RUN_ID_ENV)}
    try:
        for key in saved:
            os.environ.pop(key, None)
        os.environ.update(env)
        k8s_client.CoreV1Api.create_namespaced_pod(None, namespace=namespace, body=pod)
    finally:
        task_pod_owner._ORIGINAL_CREATE_POD = original
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
    return seen


def _owners(body):
    return body.metadata.owner_references or []


def main() -> int:
    failures: list[str] = []

    # Without the replacement, the checks below would create a pod on the API.
    if k8s_client.CoreV1Api.create_namespaced_pod is not task_pod_owner.create_namespaced_pod:
        print("FAIL: create_namespaced_pod 이 교체되지 않음. 이후 검사는 실물을 부르므로 중단한다.")
        return 1

    # The names the module reads match the names the backend plants.
    declared = {
        task_pod_owner.POD_NAME_ENV,
        task_pod_owner.POD_UID_ENV,
        task_pod_owner.POD_NAMESPACE_ENV,
    }
    if declared != set(ENV):
        failures.append(f"읽는 env 이름이 심는 쪽과 다름: {sorted(declared)} != {sorted(ENV)}")

    task_pod = {
        "app": "sandbox",
        "session": "hf-model-inference--zu9jnhc--env",
        "environment": "hf-model-inference",
    }

    # harbor must shorten the `environment` label to 63 characters, or k8s rejects the pod. Reads
    # the source, since another patch wraps `GKEEnvironment.start`.
    from harbor.environments import gke

    sanitized_label = '"environment": _sanitize_kubernetes_resource_name('
    if inspect.getsource(gke).count(sanitized_label) != 2:
        failures.append(f"harbor 가 두 자리에서 {sanitized_label!r} 로 라벨을 넣지 않음")
    long_name = "automationbench__operations-trello-basecamp-slack-compliance-followup"
    fitted = gke._sanitize_kubernetes_resource_name(long_name)
    if not (len(fitted) <= 63 and fitted[-1].isalnum()):
        failures.append(f"harbor 가 긴 이름을 63자 이하로 줄이지 않음: {fitted!r}")

    seen = _create(_pod(task_pod))
    if len(seen) != 1:
        failures.append(f"원본에 정확히 한 번 위임하지 않음: {len(seen)}회")
    else:
        namespace, body = seen[0]
        if namespace != NAMESPACE:
            failures.append(f"원본에 네임스페이스를 그대로 넘기지 않음: {namespace!r}")
        owners = _owners(body)
        if len(owners) != 1:
            failures.append(f"주인이 하나가 아님: {owners!r}")
        else:
            owner = owners[0]
            wrong = [
                f"{field}={getattr(owner, field)!r}"
                for field, want in (
                    ("kind", "Pod"),
                    ("api_version", "v1"),
                    ("name", POD_NAME),
                    ("uid", POD_UID),
                    ("block_owner_deletion", False),
                )
                if getattr(owner, field) != want
            ]
            if wrong:
                failures.append(f"주인 필드가 틀림: {', '.join(wrong)}")

    seen = _create(_pod(task_pod), namespace="other")
    if _owners(seen[0][1]):
        failures.append("네임스페이스가 다른데 주인을 붙였음")

    # Even one of the three downward API values missing means no owner.
    for missing in ENV:
        env = {key: value for key, value in ENV.items() if key != missing}
        seen = _create(_pod(task_pod), env=env)
        if _owners(seen[0][1]):
            failures.append(f"{missing} 가 없는데 주인을 붙였음")

    seen = _create(_pod({"app": "harbor-runner"}))
    if _owners(seen[0][1]):
        failures.append("task pod 이 아닌데 주인을 붙였음")

    # Labels pass through unchanged, or the NetworkPolicy `podSelector` would miss the pod.
    labels = {**task_pod, "agent-studio/egress-pod": long_name}
    seen = _create(_pod(dict(labels)))
    if seen[0][1].metadata.labels != labels:
        failures.append(f"task pod 의 라벨을 바꿨음: {seen[0][1].metadata.labels!r}")

    if task_pod_owner.RUN_ID_ENV != RUN_ID_ENV:
        failures.append(f"읽는 Run id env 이름이 심는 쪽과 다름: {task_pod_owner.RUN_ID_ENV!r}")
    seen = _create(_pod(dict(task_pod)), env={**ENV, RUN_ID_ENV: RUN_ID})
    if seen[0][1].metadata.labels != {**task_pod, "studio_run": RUN_ID}:
        failures.append(f"Run 라벨이 없거나 다른 라벨이 바뀜: {seen[0][1].metadata.labels!r}")

    seen = _create(_pod(dict(task_pod)), env={RUN_ID_ENV: RUN_ID})
    if seen[0][1].metadata.labels.get("studio_run") != RUN_ID:
        failures.append("주인을 못 붙이는 환경에서 Run 라벨도 빠졌음")

    seen = _create(_pod({"app": "harbor-runner"}), env={**ENV, RUN_ID_ENV: RUN_ID})
    if "studio_run" in seen[0][1].metadata.labels:
        failures.append("task pod 이 아닌데 Run 라벨을 붙였음")

    for line in failures:
        print(f"FAIL: {line}")
    if failures:
        return 1
    print(
        "OK: 주인 부착, 네임스페이스 가드, env 가드, 대상 한정, 라벨 보존, 상류 라벨, Run 라벨, "
        "교체"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
