#!/usr/bin/env python3
"""Offline regression tests for the patch that records task pod exits.

The record must exist before the inner `stop` deletes the pod, or OOM cannot be told apart. The
environment is a real `GKEEnvironment`; only the inner `stop`, the pod lookup and `exec` are
stand-ins.

SKIP (exit 0) when harbor[gke] is not installed.
Run: python3 agents/test_pod_exit_record.py
"""

import asyncio
import json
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

# Importing the plugin applies the patch as `--plugin` does.
import plugins.progress  # noqa: F401
from harbor.environments.base import ExecResult
from harbor.environments.gke import GKEEnvironment
from harbor.models.task.config import EnvironmentConfig
from harbor.models.trial.paths import TrialPaths
from kubernetes.client.rest import ApiException

from agents import pod_exit_record


def _pod(phase, reason=None, container_reason=None, message=None):
    """Only the fields of the `read_namespaced_pod` result that the patch reads."""
    terminated = SimpleNamespace(reason=container_reason) if container_reason else None
    statuses = [
        SimpleNamespace(name="sidecar", state=SimpleNamespace(terminated=None)),
        SimpleNamespace(name="main", state=SimpleNamespace(terminated=terminated)),
    ]
    return SimpleNamespace(
        status=SimpleNamespace(
            phase=phase, reason=reason, message=message, container_statuses=statuses
        )
    )


class _Api:
    """Mimics only `read_namespaced_pod`, raising `error` when set."""

    def __init__(self, pod=None, error=None):
        self.pod = pod
        self.error = error
        self.calls = []

    def read_namespaced_pod(self, name, namespace):
        self.calls.append((name, namespace))
        if self.error:
            raise self.error
        return self.pod


def _environment(tmp: Path, session_id: str, api: _Api, *, compose: bool = False) -> GKEEnvironment:
    env_dir = tmp / ("compose" if compose else "environment")
    env_dir.mkdir(parents=True, exist_ok=True)
    if compose:
        (env_dir / "docker-compose.yaml").write_text("services:\n  main:\n    image: busybox\n")
    else:
        (env_dir / "Dockerfile").write_text("FROM scratch\n")
    env = GKEEnvironment(
        environment_dir=env_dir,
        environment_name="hello-world",
        session_id=session_id,
        trial_paths=TrialPaths(trial_dir=tmp / "trial"),
        task_env_config=EnvironmentConfig(docker_image="alexgshaw/hello-world:20251031"),
        cluster_name="devops-dev",
        region="asia-northeast3",
        namespace="bench",
        registry_location="asia-northeast3",
        registry_name="agent-studio",
        project_id="example-project",
    )
    env._core_api = api
    return env


def _stop(env: GKEEnvironment) -> list:
    """Calls the patched `stop` once and returns the `delete` the inner `stop` received, noting a
    record still missing when the inner `stop` is called."""
    seen: list = []
    path = Path(env.trial_paths.trial_dir) / pod_exit_record.FILE_NAME

    async def _below(self, delete):
        seen.append(delete)
        recorded = json.loads(path.read_text()) if path.exists() else {}
        if self.session_id not in recorded:
            seen.append("아래 stop 이 불릴 때 기록이 없었다")

    previous = pod_exit_record._previous_stop
    pod_exit_record._previous_stop = _below
    try:
        asyncio.run(env.stop(delete=True))
    finally:
        pod_exit_record._previous_stop = previous
    return seen


def _record(tmp: Path) -> dict:
    return json.loads((tmp / "trial" / pod_exit_record.FILE_NAME).read_text())


def main() -> int:
    failures: list[str] = []

    if GKEEnvironment.stop is not pod_exit_record.stop:
        print("FAIL: stop 이 교체되지 않음. 이후 검사는 실물을 부르므로 중단한다.")
        return 1

    agent = "trial__env"
    events = ExecResult(stdout="low 0\nhigh 0\nmax 3\noom 1\noom_kill 1\n", return_code=0)

    def entry(phase, reason=None, container_reason=None, message=None, oom_kills=None):
        return {
            "phase": phase,
            "reason": reason,
            "container_reason": container_reason,
            "message": message,
            "oom_kills": oom_kills,
            "error": None,
        }

    # Eviction message of a Job with a 50Mi ephemeral storage limit.
    disk = "Pod ephemeral local storage usage exceeds the total limit of containers 50Mi. "
    cases = [
        (
            _pod("Failed", reason="Evicted", message=disk),
            events,
            entry("Failed", reason="Evicted", message=disk),
            False,
        ),
        (
            _pod("Failed", container_reason="OOMKilled"),
            events,
            entry("Failed", container_reason="OOMKilled"),
            False,
        ),
        (_pod("Running"), events, entry("Running", oom_kills=1), True),
        (
            _pod("Running"),
            ExecResult(stdout="oom 0\noom_kill 0\n", return_code=0),
            entry("Running", oom_kills=0),
            True,
        ),
        # A missing file or a failed command is not written as 0.
        (_pod("Running"), ExecResult(stderr="No such file", return_code=1), entry("Running"), True),
        (_pod("Running"), RuntimeError("exec lost"), entry("Running"), True),
    ]
    with tempfile.TemporaryDirectory() as raw:
        tmp = Path(raw)
        for pod, answer, want, asks in cases:
            api = _Api(pod=pod)
            env = _environment(tmp, agent, api)
            commands: list[str] = []

            async def _exec(command, *args, answer=answer, commands=commands, **kwargs):
                commands.append(command)
                if isinstance(answer, Exception):
                    raise answer
                return answer

            env.exec = _exec
            seen = _stop(env)
            if bool(commands) != asks:
                failures.append(f"{want}: 컨테이너 명령을 보낸 여부가 다르다: {commands!r}")
            if seen != [True]:
                failures.append(f"{want}: 아래 stop 앞에 기록하지 않았다: {seen!r}")
            got = _record(tmp).get(agent)
            if got != want:
                failures.append(f"{want}: 기록이 다르다: {got!r}")
            if api.calls != [(env.pod_name, "bench")]:
                failures.append(f"{want}: pod 조회 인자가 다르다: {api.calls!r}")

        broken = _environment(tmp, agent, _Api(error=ApiException(status=404, reason="Not Found")))
        try:
            seen = _stop(broken)
        except Exception as exc:  # noqa: BLE001 - any exception is a failure
            failures.append(f"pod 조회 실패가 정리를 멈췄다: {exc!r}")
            seen = []
        if seen != [True]:
            failures.append(f"pod 조회가 실패하자 아래 stop 을 제대로 부르지 않았다: {seen!r}")
        failed = _record(tmp).get(agent, {})
        if failed.get("phase") is not None or "404" not in (failed.get("error") or ""):
            failures.append(f"조회 실패가 빈칸과 이유로 남지 않았다: {failed!r}")
        if "triage.md" not in (failed.get("error") or ""):
            failures.append(f"404 조회 실패에 판정 절차 문서 경로가 없다: {failed!r}")

        api = _Api(pod=_pod("Running"))
        compose = _environment(tmp, agent, api, compose=True)
        if not compose._compose_mode:
            failures.append("시험이 compose 환경을 세우지 못했다")
        if _stop(compose) != [True]:
            failures.append("compose 환경에서 아래 stop 앞에 기록하지 않았다")
        if api.calls:
            failures.append(f"compose 환경의 pod 을 읽었다: {api.calls!r}")
        entry = _record(tmp).get(agent, {})
        if entry.get("phase") is not None or "compose" not in (entry.get("error") or ""):
            failures.append(f"compose 환경이 빈칸과 이유로 남지 않았다: {entry!r}")
        if "triage.md" in (entry.get("error") or ""):
            failures.append(f"compose 환경의 이유에 판정 절차 문서 경로가 붙었다: {entry!r}")

        api = _Api(pod=_pod("Running"))
        verifier = _environment(tmp, "trial__verifier__t", api)
        before = _record(tmp)
        if _stop(verifier)[:1] != [True]:
            failures.append("verifier 환경에서 아래 stop 을 부르지 않았다")
        if api.calls:
            failures.append(f"verifier 환경의 pod 을 읽었다: {api.calls!r}")
        if _record(tmp) != before:
            failures.append("verifier 환경이 기록을 바꿨다")

    pod_exit_record.install()
    if pod_exit_record._previous_stop is pod_exit_record.stop:
        failures.append("두 번째 install 이 자기 자신을 원본으로 잡았다")

    for line in failures:
        print(f"FAIL: {line}")
    if failures:
        return 1
    print(
        "OK: 지우기 전 기록, Evicted 와 그 문구, OOMKilled, Running 의 oom_kill, "
        "조회 실패에도 정리, compose 는 이유만, verifier 제외, 재설치"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
