#!/usr/bin/env python3
"""Offline regression tests for the patch that records the task pod image digest.

It must stack on `bullseye_apt_snapshot`, which also wraps `GKEEnvironment.start`. The
environment is a real `GKEEnvironment`; only the inner `start` and the pod lookup are stand-ins.

SKIP (exit 0) when harbor[gke] is not installed.
Run: python3 agents/test_task_image_record.py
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
import start_environment
from harbor.environments.gke import GKEEnvironment
from harbor.models.task.config import EnvironmentConfig
from harbor.models.trial.paths import TrialPaths

from agents import bullseye_apt_snapshot, task_image_record

DIGEST = "sha256:" + "b" * 64


class _Api:
    """Mimics only `read_namespaced_pod`, raising `error` when set."""

    def __init__(self, image_id=None, error=None):
        self.image_id = image_id
        self.error = error
        self.calls = []

    def read_namespaced_pod(self, name, namespace):
        self.calls.append((name, namespace))
        if self.error:
            raise self.error
        statuses = [
            SimpleNamespace(name="sidecar", image_id="other@" + "sha256:" + "c" * 64),
            SimpleNamespace(name="main", image_id=self.image_id),
        ]
        return SimpleNamespace(status=SimpleNamespace(container_statuses=statuses))


def _environment(tmp: Path, session_id: str, api: _Api) -> GKEEnvironment:
    env_dir = tmp / "environment"
    env_dir.mkdir(parents=True, exist_ok=True)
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


def _start(env: GKEEnvironment) -> list[bool]:
    """Calls the patched `start` once and returns whether the inner `start` was called."""
    seen: list[bool] = []

    async def _below(self, force_build):
        seen.append(force_build)

    previous = task_image_record._previous_start
    task_image_record._previous_start = _below
    try:
        asyncio.run(env.start(force_build=False))
    finally:
        task_image_record._previous_start = previous
    return seen


def _record(tmp: Path) -> dict:
    return json.loads((tmp / "trial" / start_environment.FILE_NAME).read_text())


def main() -> int:
    failures: list[str] = []

    if GKEEnvironment.start is not task_image_record.start:
        print("FAIL: start 가 교체되지 않음. 이후 검사는 실물을 부르므로 중단한다.")
        return 1
    if task_image_record._previous_start is not bullseye_apt_snapshot.start:
        failures.append(
            f"apt snapshot 패치 위에 얹히지 않았다: {task_image_record._previous_start!r}"
        )

    with tempfile.TemporaryDirectory() as raw:
        tmp = Path(raw)
        api = _Api(image_id=f"docker.io/alexgshaw/hello-world@{DIGEST}")
        env = _environment(tmp, "hello-world__abc__env", api)
        if _start(env) != [False]:
            failures.append("아래 start 를 그대로 부르지 않았다")
        entry = _record(tmp)[start_environment.ENVIRONMENTS].get("hello-world__abc__env", {})
        if entry.get("digest") != DIGEST:
            failures.append(f"task 컨테이너의 digest 가 남지 않았다: {entry!r}")
        if entry.get("image") != "alexgshaw/hello-world:20251031":
            failures.append(f"pod 이 띄운 좌표가 남지 않았다: {entry!r}")
        if api.calls != [(env.pod_name, "bench")]:
            failures.append(f"pod 조회 인자가 다르다: {api.calls!r}")

        broken = _environment(
            tmp, "hello-world__abc__verifier__trial", _Api(error=RuntimeError("403"))
        )
        try:
            _start(broken)
        except Exception as exc:  # noqa: BLE001 - any exception is a failure
            failures.append(f"pod 조회 실패가 시작을 멈췄다: {exc!r}")
        environments = _record(tmp)[start_environment.ENVIRONMENTS]
        failed = environments.get("hello-world__abc__verifier__trial", {})
        if failed.get("digest") is not None or "403" not in (failed.get("reason") or ""):
            failures.append(f"조회 실패가 빈칸과 이유로 남지 않았다: {failed!r}")
        if environments.get("hello-world__abc__env", {}).get("digest") != DIGEST:
            failures.append("verifier 환경 기록이 agent 환경 기록을 지웠다")

        tag_only = _environment(tmp, "tag-only__env", _Api(image_id=DIGEST))
        _start(tag_only)
        odd = _record(tmp)[start_environment.ENVIRONMENTS].get("tag-only__env", {})
        if odd.get("digest") is not None or odd.get("image_id") != DIGEST or not odd.get("reason"):
            failures.append(f"모르는 imageID 모양은 원문과 이유로 남아야 한다: {odd!r}")

    task_image_record.install()
    if task_image_record._previous_start is task_image_record.start:
        failures.append("두 번째 install 이 자기 자신을 원본으로 잡았다")

    for line in failures:
        print(f"FAIL: {line}")
    if failures:
        return 1
    print(
        "OK: 다른 start 패치 위에 얹힘, digest와 좌표 기록, 조회 실패에도 시작, "
        "환경별 보존, 모르는 모양, 재설치"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
