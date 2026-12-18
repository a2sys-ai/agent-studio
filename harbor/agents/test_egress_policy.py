#!/usr/bin/env python3
"""Offline regression tests for the patch applying per-phase network policies to GKE task pods.

Advertising hostnames or IPv6 would make harbor accept tasks it cannot enforce. The environment
is a real `GKEEnvironment`; only the parts that reach the cluster are stand-ins.

SKIP (exit 0) when harbor[gke] is not installed.
Run: PYTHONPATH=../backend/src python3 agents/test_egress_policy.py
"""

import asyncio
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    import harbor  # noqa: F401
    import kubernetes  # noqa: F401
except ImportError as exc:  # pragma: no cover - harbor[gke] not installed in the dev environment
    print(f"SKIP: harbor[gke] 가 없습니다 ({exc})")
    sys.exit(0)

# Importing the plugin applies the patch; outside the try so it fails, not skips.
import plugins.progress  # noqa: F401
from harbor.environments.base import ExecResult
from harbor.environments.gke import GKEEnvironment
from harbor.models.task.config import EnvironmentConfig, NetworkMode, NetworkPolicy
from harbor.models.trial.paths import TrialPaths
from harbor.trial.trial import Trial
from kubernetes import client as k8s_client

from agents import egress_policy
from agents.egress_network_policy import LABEL, EgressPolicy
from agents.egress_network_policy import NetworkMode as EgressMode

NO_NETWORK = NetworkPolicy(network_mode=NetworkMode.NO_NETWORK)


def _environment(tmp, *, baseline=None, phases=(), session_id="abs-module-cache-flags__abc"):
    env_dir = Path(tmp) / "environment"
    env_dir.mkdir(parents=True, exist_ok=True)
    (env_dir / "Dockerfile").write_text("FROM scratch\n")
    return GKEEnvironment(
        environment_dir=env_dir,
        environment_name="abs-module-cache-flags",
        session_id=session_id,
        trial_paths=TrialPaths(trial_dir=Path(tmp) / "trial"),
        task_env_config=EnvironmentConfig(),
        cluster_name="devops-dev",
        region="asia-northeast3",
        namespace="bench",
        registry_location="asia-northeast3",
        registry_name="agent-studio",
        project_id="example-project",
        network_policy=baseline,
        phase_network_policies=list(phases),
    )


def _rejected(**kwargs) -> bool:
    try:
        _environment(tempfile.mkdtemp(), **kwargs)
    except ValueError:
        return True
    return False


def _created_pod(env, aliases=""):
    """The pod created when the spec harbor's `start` completed goes to the patched `_create_pod`.

    `aliases` is the `HOST_ALIASES_ENV` value the backend puts on the Job pod.
    """
    seen = []

    async def _create(self, pod):
        seen.append(pod)

    pod = k8s_client.V1Pod(
        metadata=k8s_client.V1ObjectMeta(
            name=env.pod_name, labels={"app": "sandbox", "session": "s"}
        ),
        spec=k8s_client.V1PodSpec(containers=[]),
    )
    saved = egress_policy._ORIGINAL_CREATE_POD
    saved_env = os.environ.pop(egress_policy.HOST_ALIASES_ENV, None)
    egress_policy._ORIGINAL_CREATE_POD = _create
    if aliases:
        os.environ[egress_policy.HOST_ALIASES_ENV] = aliases
    try:
        asyncio.run(env._create_pod(pod))
    finally:
        egress_policy._ORIGINAL_CREATE_POD = saved
        os.environ.pop(egress_policy.HOST_ALIASES_ENV, None)
        if saved_env is not None:
            os.environ[egress_policy.HOST_ALIASES_ENV] = saved_env
    [created] = seen
    return created


def _created_labels(env) -> dict:
    return dict(_created_pod(env).metadata.labels)


def _apply(env, policy, exit_codes, *, apply_fails=False):
    """Calls `_apply_network_policy` on stand-ins.

    Returns (apply arguments, exec commands, uploaded files, probe results). Integers in
    `exit_codes` are printed `nc` exit codes; an `ExecResult` is an exec whose output was lost.
    """
    commands, uploads, calls, results = [], [], [], []
    codes = iter(exit_codes)

    async def _exec(command, cwd=None, env=None, timeout_sec=None, user=None):
        commands.append(command)
        if "nc -w" not in command:
            return ExecResult(return_code=0)
        code = next(codes)
        if isinstance(code, ExecResult):
            return code
        line = f"{egress_policy._PROBE_EXIT_PREFIX}{code}{egress_policy._PROBE_EXIT_END}"
        return ExecResult(stdout=f"{line}\n", return_code=0)

    async def _upload(source, target):
        uploads.append((source, target))

    async def _ensure_client():
        pass

    async def _fake_apply(api, namespace, pod, policy, *, probe):
        calls.append((api, namespace, pod, policy))
        try:
            results.append(await probe())
        except RuntimeError as exc:
            results.append(exc)
        if apply_fails:
            raise RuntimeError("apply 실패")

    env.exec, env.upload_file, env._ensure_client = _exec, _upload, _ensure_client
    env._core_api = SimpleNamespace(api_client="api-client")
    saved = egress_policy.apply
    egress_policy.apply = _fake_apply
    try:
        asyncio.run(env._apply_network_policy(policy))
    except RuntimeError:
        pass
    finally:
        egress_policy.apply = saved
    return calls, commands, uploads, results


def main() -> int:
    failures: list[str] = []

    if GKEEnvironment._apply_network_policy is not egress_policy._apply_network_policy:
        print("FAIL: _apply_network_policy 가 교체되지 않음. 플러그인 배선이 끊겼다.")
        return 1

    caps = _environment(tempfile.mkdtemp(), phases=[NO_NETWORK]).capabilities
    want = {
        "disable_internet": True,
        "network_allowlist": True,
        "network_allowlist_ipv4_addresses": True,
        "network_allowlist_ipv4_cidrs": True,
        "dynamic_network_policy": True,
        "network_allowlist_hostnames": False,
        "network_allowlist_wildcard_hostnames": False,
        "network_allowlist_ipv6_addresses": False,
        "network_allowlist_ipv6_cidrs": False,
    }
    got = {name: getattr(caps, name) for name in want}
    if got != want:
        failures.append(f"광고 범위가 다름: {got}")

    if not _rejected(baseline=NO_NETWORK):
        failures.append("기준 정책이 no-network 인 환경을 받았다")
    allow_host = NetworkPolicy(network_mode=NetworkMode.ALLOWLIST, allowed_hosts=["api.openai.com"])
    if not _rejected(phases=[allow_host]):
        failures.append("hostname 항목이 든 단계 정책을 받았다")
    allow_ip = NetworkPolicy(network_mode=NetworkMode.ALLOWLIST, allowed_hosts=["34.117.108.149"])
    if _rejected(phases=[NO_NETWORK, allow_ip]):
        failures.append("no-network 와 IPv4 allowlist 단계 정책을 거절했다")
    for covering in ("169.254.169.254", "169.254.0.0/16", "0.0.0.0/0"):
        policy = NetworkPolicy(network_mode=NetworkMode.ALLOWLIST, allowed_hosts=[covering])
        if not _rejected(phases=[policy]):
            failures.append(f"시도 목적지를 덮는 허용 항목 {covering} 을 받았다")

    # The shared module relies on harbor reverting to the baseline after each phase, even on
    # failure.
    switched = []

    class _Env:
        async def set_network_policy(self, policy):
            switched.append(policy.network_mode)

    async def _phases():
        for _ in range(2):
            try:
                async with Trial._phase_network_policy(
                    None, _Env(), baseline_policy=NetworkPolicy(), phase_policy=NO_NETWORK
                ):
                    raise RuntimeError("단계가 실패해도 되돌린다")
            except RuntimeError:
                pass

    asyncio.run(_phases())
    want_order = [NetworkMode.NO_NETWORK, NetworkMode.PUBLIC] * 2
    if switched != want_order:
        failures.append(f"단계 전환 순서가 다름: {switched}")

    env = _environment(tempfile.mkdtemp(), phases=[NO_NETWORK])
    labels = _created_labels(env)
    if labels.get(LABEL) != env.pod_name or labels.get("app") != "sandbox":
        failures.append(f"단계 정책이 있는 task pod 에 정책 라벨이 없다: {labels}")
    labels = _created_labels(_environment(tempfile.mkdtemp()))
    if labels != {"app": "sandbox", "session": "s"}:
        failures.append(f"선언 없는 과제의 pod 라벨이 바뀌었다: {labels}")

    # DNS is blocked, so the allowlisted model IP needs `hostAliases` to be reached by name.
    aliases = '[{"ip": "34.117.108.149", "hostnames": ["litellm.example.com"]}]'
    pod = _created_pod(_environment(tempfile.mkdtemp(), phases=[allow_ip, NO_NETWORK]), aliases)
    got = [(a.ip, a.hostnames) for a in pod.spec.host_aliases or []]
    if got != [("34.117.108.149", ["litellm.example.com"])]:
        failures.append(f"allowlist 단계가 있는 pod 에 hostAliases 가 다름: {got}")
    for phases in ([NO_NETWORK], []):
        pod = _created_pod(_environment(tempfile.mkdtemp(), phases=phases), aliases)
        if pod.spec.host_aliases is not None:
            failures.append(f"단계 정책 {phases} 의 pod 에 hostAliases 가 붙었다")
    pod = _created_pod(_environment(tempfile.mkdtemp(), phases=[allow_ip]))
    if pod.spec.host_aliases is not None:
        failures.append("이름 짝이 없는데 hostAliases 가 붙었다")

    env = _environment(tempfile.mkdtemp(), phases=[NO_NETWORK])
    calls, commands, uploads, results = _apply(env, NO_NETWORK, [0])
    if calls != [("api-client", "bench", env.pod_name, EgressPolicy(EgressMode.NO_NETWORK, ()))]:
        failures.append(f"apply 인자가 다름: {calls}")
    if uploads != [(egress_policy.BUSYBOX_SOURCE, "/tmp/.agent-studio/busybox")]:
        failures.append(f"busybox 를 올리지 않았다: {uploads}")
    probe = [c for c in commands if "nc -w" in c]
    if (
        not probe
        or "169.254.169.254 80" not in probe[0]
        or not probe[0].startswith("/tmp/.agent-studio/busybox ")
        # The verdict uses only this line.
        or not probe[0].endswith("; echo egress-probe-exit=$?.")
    ):
        failures.append(f"시도 명령이 다름: {probe}")
    if results != [True]:
        failures.append(f"종료 코드 0 이 열림이 아니다: {results}")
    _, _, _, results = _apply(env, allow_ip, [1])
    if results != [False]:
        failures.append(f"종료 코드 1 이 막힘이 아니다: {results}")
    _, _, _, results = _apply(env, NO_NETWORK, [127])
    if not (len(results) == 1 and isinstance(results[0], RuntimeError)):
        failures.append(f"종료 코드 127 이 예외가 아니다: {results}")
    # An exec whose output was lost is retried: harbor's 1 on an API error is not "blocked".
    timed_out = ExecResult(stderr="Command timed out after 10 seconds", return_code=124)
    api_error = ExecResult(stderr="Internal server error on pod p: x", return_code=1)
    # A line cut before the end marker is lost output too, as `127` may arrive as `1`.
    prefix = egress_policy._PROBE_EXIT_PREFIX
    head_only = ExecResult(stdout=prefix, return_code=124)
    mid_cut = ExecResult(stdout=f"{prefix}1", return_code=124)
    cases = (
        (timed_out, 0, True),
        (api_error, 0, True),
        (api_error, 1, False),
        (head_only, 0, True),
        (mid_cut, 0, True),
    )
    warnings: list[str] = []

    class _Logger:
        def warning(self, message):
            warnings.append(message)

    original_logger = env.logger
    env.logger = _Logger()
    try:
        for lost, code, want in cases:
            _, commands, _, results = _apply(env, NO_NETWORK, [lost, code])
            tries = [c for c in commands if "nc -w" in c]
            if results != [want] or len(tries) != 2:
                failures.append(
                    f"exec {lost.return_code} 뒤 nc {code} 의 판정이 다름: "
                    f"{results}, 시도 {len(tries)}"
                )
    finally:
        env.logger = original_logger
    if len(warnings) != len(cases) or not all("retrying" in w for w in warnings):
        failures.append(f"다시 시도한 기록이 다름: {warnings}")
    attempts = egress_policy._PROBE_ATTEMPTS
    _, commands, _, results = _apply(env, NO_NETWORK, [api_error] * attempts)
    tries = [c for c in commands if "nc -w" in c]
    if not (len(results) == 1 and isinstance(results[0], RuntimeError)) or len(tries) != attempts:
        failures.append(f"출력 없는 exec 이 {attempts}번 이어져도 예외가 아니다: {results}")
    # Leaving the tools would give the agent sh, wget and nc for the phase.
    if commands[-1] != "rm -rf /tmp/.agent-studio":
        failures.append(f"시도 도구를 지우지 않았다: {commands[-1]!r}")
    _, commands, _, _ = _apply(env, NO_NETWORK, [0], apply_fails=True)
    if commands[-1] != "rm -rf /tmp/.agent-studio":
        failures.append(f"apply 가 실패하면 시도 도구를 지우지 않았다: {commands[-1]!r}")

    # harbor cuts the pod name to 63 characters, so the longest session_id fits a label value.
    long_session = "abs-module-cache-flags__x2n6wae__verifier__" + "k" * 80
    env = _environment(tempfile.mkdtemp(), phases=[NO_NETWORK], session_id=long_session)
    labels = _created_labels(env)
    if len(labels.get(LABEL, "")) > 63:
        failures.append(f"라벨 값이 63자를 넘는다: {labels.get(LABEL)!r}")

    env = _environment(tempfile.mkdtemp(), phases=[NO_NETWORK])
    env._compose_mode = True
    seen = []

    async def _original(self, policy):
        seen.append(policy)

    saved = egress_policy._ORIGINAL_APPLY_NETWORK_POLICY
    egress_policy._ORIGINAL_APPLY_NETWORK_POLICY = _original
    try:
        asyncio.run(env._apply_network_policy(NO_NETWORK))
    finally:
        egress_policy._ORIGINAL_APPLY_NETWORK_POLICY = saved
    if seen != [NO_NETWORK]:
        failures.append(f"compose 모드에서 원본을 잇지 않았다: {seen}")

    env = _environment(tempfile.mkdtemp())
    calls = []
    saved = egress_policy._apply_network_policy

    async def _record(self, policy):
        calls.append(policy)

    GKEEnvironment._apply_network_policy = _record
    try:
        asyncio.run(env.set_network_policy(NetworkPolicy()))
    finally:
        GKEEnvironment._apply_network_policy = saved
    if calls:
        failures.append(f"같은 정책으로의 전환에서 정책을 걸었다: {calls}")

    for line in failures:
        print(f"FAIL: {line}")
    if failures:
        return 1
    print(
        "OK: 광고 범위, 거절, 전환 순서, 라벨, 모델 호스트 이름, 집행 경로, 도구 정리, 라벨 한도, "
        "compose 위임, 같은 정책 전환 확인"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
