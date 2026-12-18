#!/usr/bin/env python3
"""Offline regression tests for the task pod readiness wait limit patch.

The environment is a real `GKEEnvironment` so a renamed `task_env_config` or `build_timeout_sec`
fails here. Only the original call is a stand-in.

SKIP (exit 0) when harbor[gke] is not installed.
Run: python3 agents/test_pod_ready_timeout.py
"""

import asyncio
import inspect
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    import harbor  # noqa: F401
    import kubernetes  # noqa: F401
except ImportError as exc:  # pragma: no cover - harbor[gke] not installed in the dev environment
    print(f"SKIP: harbor[gke] 가 없습니다 ({exc})")
    sys.exit(0)

# Importing the plugin applies the patch as `--plugin` does; outside the try so it fails, not skips.
import plugins.progress  # noqa: F401
from harbor.environments.gke import GKEEnvironment
from harbor.models.task.config import EnvironmentConfig
from harbor.models.trial.paths import TrialPaths

from agents import pod_ready_timeout


def _environment(build_timeout_sec, tmp):
    """A real `GKEEnvironment`, with kwargs shaped like what agent-studio passes in `_job_config`.

    harbor's `_validate_definition` requires the `Dockerfile`.
    """
    env_dir = Path(tmp) / "environment"
    env_dir.mkdir(parents=True, exist_ok=True)
    (env_dir / "Dockerfile").write_text("FROM scratch\n")
    return GKEEnvironment(
        environment_dir=env_dir,
        environment_name="mteb-retrieve",
        session_id="offline-check",
        trial_paths=TrialPaths(trial_dir=Path(tmp) / "trial"),
        task_env_config=EnvironmentConfig(build_timeout_sec=build_timeout_sec),
        cluster_name="devops-dev",
        region="asia-northeast3",
        namespace="bench",
        registry_location="asia-northeast3",
        registry_name="agent-studio",
        project_id="example-project",
    )


def _wait(build_timeout_sec, *args):
    """Calls the patched path once and returns the limits the original received; empty `args`
    calls without arguments, like the compose path."""
    seen = []

    async def _sentinel(self, timeout_sec=300):
        seen.append(timeout_sec)

    env = _environment(build_timeout_sec, tempfile.mkdtemp())
    original = pod_ready_timeout._ORIGINAL_WAIT_FOR_POD_READY
    pod_ready_timeout._ORIGINAL_WAIT_FOR_POD_READY = _sentinel
    try:
        asyncio.run(env._wait_for_pod_ready(*args))
    finally:
        pod_ready_timeout._ORIGINAL_WAIT_FOR_POD_READY = original
    return seen


def main() -> int:
    failures: list[str] = []

    # Without the replacement, the checks below would reach the API server.
    if GKEEnvironment._wait_for_pod_ready is not pod_ready_timeout.wait_for_pod_ready:
        print("FAIL: _wait_for_pod_ready 가 교체되지 않음. 이후 검사는 실물을 부르므로 중단한다.")
        return 1

    cases = [
        # (build_timeout_sec, value harbor passes, value the original must get, description)
        (600.0, 300, 600, "가속기 없는 task 는 선언값으로 올라간다"),
        (600.0, 1200, 1200, "가속기 task 의 1200초는 줄지 않는다"),
        (120.0, 300, 300, "선언이 짧으면 harbor 값을 그대로 쓴다"),
        (600.5, 300, 601, "소수 선언은 올림한다"),
    ]
    for declared, given, want, label in cases:
        seen = _wait(declared, given)
        if seen != [want]:
            failures.append(f"{label}: build_timeout_sec={declared}, 넘긴 값={given} → {seen!r}")
        elif not isinstance(seen[0], int):
            failures.append(f"{label}: 원본에 정수가 아닌 값을 넘김: {seen[0]!r}")

    # The compose path relies on the wrapper default matching the original's.
    harbor_default = (
        inspect.signature(pod_ready_timeout._ORIGINAL_WAIT_FOR_POD_READY)
        .parameters["timeout_sec"]
        .default
    )
    wrapper_default = (
        inspect.signature(pod_ready_timeout.wait_for_pod_ready).parameters["timeout_sec"].default
    )
    if wrapper_default != harbor_default:
        failures.append(f"기본값 불일치: 래퍼 {wrapper_default!r}, harbor {harbor_default!r}")

    seen = _wait(600.0)
    if seen != [600]:
        failures.append(f"인자 없이 부르면 선언값으로 올라가야 함: {seen!r}")

    for line in failures:
        print(f"FAIL: {line}")
    if failures:
        return 1
    print("OK: 선언값 반영, harbor 값 하한, 올림, 기본값 일치, 인자 없는 호출, 교체 확인")
    return 0


if __name__ == "__main__":
    sys.exit(main())
