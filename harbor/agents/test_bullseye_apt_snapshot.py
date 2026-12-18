#!/usr/bin/env python3
"""Offline regression tests for the patch pinning the Debian 11 apt repository.

A failed rewrite must raise, or grading hits the 404 and scores 0. The environment is a real
`GKEEnvironment`; only the original `start` and `exec` are stand-ins.

SKIP (exit 0) when harbor[gke] is not installed.
Run: python3 agents/test_bullseye_apt_snapshot.py
"""

import asyncio
import os
import subprocess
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

# Importing the plugin applies the patch.
import plugins.progress  # noqa: F401
from harbor.environments.base import ExecResult
from harbor.environments.gke import GKEEnvironment
from harbor.models.task.config import EnvironmentConfig
from harbor.models.trial.paths import TrialPaths

from agents import bullseye_apt_snapshot, task_image_record

STARTUP = "8e58263747da7dc688ad470688fb72825c4ba2c1c40443fa0f52963645bbd999"
ALPINE_SSH = "60b7050b0e0aa51641208cf65766743d340e59575db2c4d2f8628240846c2a28"

_OLD = "http://snapshot.debian.org/archive/debian/20251020T000000Z"
_OLD_SECURITY = "http://snapshot.debian.org/archive/debian-security/20251020T000000Z"
_NEW = "deb [check-valid-until=no] http://snapshot.debian.org/archive/debian/20260831T000000Z"
_NEW_SECURITY = (
    "deb [check-valid-until=no] http://snapshot.debian.org/archive/debian-security/20260831T000000Z"
)

# /etc/apt/sources.list as shipped in alexgshaw/qemu-startup:20251031 and
# alexgshaw/qemu-alpine-ssh:20251031.
IMAGE_SOURCES = (
    f"# deb {_OLD} bullseye main\n"
    "deb http://deb.debian.org/debian bullseye main\n"
    f"# deb {_OLD_SECURITY} bullseye-security main\n"
    "deb http://deb.debian.org/debian-security bullseye-security main\n"
    f"# deb {_OLD} bullseye-updates main\n"
    "deb http://deb.debian.org/debian bullseye-updates main\n"
)

_ARCHIVE = "deb [check-valid-until=no] http://archive.debian.org/debian"
_ARCHIVE_SECURITY = "deb [check-valid-until=no] http://archive.debian.org/debian-security"

PINNED_SOURCES = (
    f"# deb {_OLD} bullseye main\n"
    f"{_NEW} bullseye main\n"
    f"# deb {_OLD_SECURITY} bullseye-security main\n"
    f"{_NEW_SECURITY} bullseye-security main\n"
    f"# deb {_OLD} bullseye-updates main\n"
    f"{_NEW} bullseye-updates main\n"
)

FALLBACK = (
    f"{_ARCHIVE} bullseye main\n"
    f"{_ARCHIVE_SECURITY} bullseye-security main\n"
    f"{_ARCHIVE} bullseye-updates main\n"
)

PREFERENCES = 'Package: *\nPin: origin "archive.debian.org"\nPin-Priority: 400\n'


def _environment(org, name, digest, tmp):
    """An environment laid out like a harbor registry task (`PackageTaskId.get_local_path`)."""
    env_dir = Path(tmp) / org / name / digest / "environment"
    env_dir.mkdir(parents=True, exist_ok=True)
    (env_dir / "Dockerfile").write_text("FROM scratch\n")
    return GKEEnvironment(
        environment_dir=env_dir,
        environment_name=name,
        session_id="offline-check",
        trial_paths=TrialPaths(trial_dir=Path(tmp) / "trial"),
        task_env_config=EnvironmentConfig(),
        cluster_name="devops-dev",
        region="asia-northeast3",
        namespace="bench",
        registry_location="asia-northeast3",
        registry_name="agent-studio",
        project_id="example-project",
    )


def _start(org, name, digest, return_code=0):
    """Calls the patched `start` once; (force_build the original received, exec commands,
    exception)."""
    started = []
    commands = []

    async def _original(self, force_build):
        started.append(force_build)

    env = _environment(org, name, digest, tempfile.mkdtemp())

    async def _exec(command, **kwargs):
        commands.append(command)
        return ExecResult(stdout="out", stderr="err", return_code=return_code)

    env.exec = _exec
    original = bullseye_apt_snapshot._ORIGINAL_START
    bullseye_apt_snapshot._ORIGINAL_START = _original
    error = None
    try:
        asyncio.run(env.start(force_build=True))
    except Exception as exc:
        error = exc
    finally:
        bullseye_apt_snapshot._ORIGINAL_START = original
    return started, commands, error


def _run_rewrite(text, fallback_text=None):
    """Returns (exit code, sources.list, fallback file, priority file)."""
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "sources.list"
        fallback = Path(tmp) / "archive-fallback.list"
        prefs = Path(tmp) / "archive-fallback.pref"
        path.write_text(text)
        if fallback_text is not None:
            fallback.write_text(fallback_text)
        command = bullseye_apt_snapshot.rewrite_command(str(path), str(fallback), str(prefs))
        proc = subprocess.run(["bash", "-c", command], capture_output=True, text=True)
        return (
            proc.returncode,
            path.read_text(),
            fallback.read_text() if fallback.exists() else None,
            prefs.read_text() if prefs.exists() else None,
        )


def main() -> int:
    failures: list[str] = []

    # Without the replacement the checks would reach the API server. `task_image_record` stacks on
    # top, so being beneath it counts as applied.
    if bullseye_apt_snapshot.start not in (
        GKEEnvironment.start,
        task_image_record._previous_start,
    ):
        print("FAIL: GKEEnvironment.start 가 교체되지 않음. 이후 검사는 실물을 부르므로 중단한다.")
        return 1

    for name, digest in (("qemu-startup", STARTUP), ("qemu-alpine-ssh", ALPINE_SSH)):
        started, commands, error = _start("terminal-bench", name, digest)
        if started != [True]:
            failures.append(f"{name}: 원본 start 가 force_build=True 로 한 번 불려야 함: {started}")
        if commands != [bullseye_apt_snapshot.rewrite_command(bullseye_apt_snapshot.SOURCES_LIST)]:
            failures.append(f"{name}: 주소 변경 명령이 한 번 나가야 함: {commands!r}")
        if error is not None:
            failures.append(f"{name}: 예외가 나면 안 됨: {error!r}")

    untouched = [
        ("terminal-bench", "qemu-startup", ALPINE_SSH, "이름은 맞고 digest 가 다른 판"),
        ("terminal-bench", "qemu-startup", "0" * 64, "같은 이름의 다른 판"),
        ("other-org", "qemu-startup", STARTUP, "org 가 다른 dataset"),
        ("terminal-bench", "fix-git", STARTUP, "digest 는 맞고 이름이 다른 task"),
        ("terminal-bench", "regex-chess", "e" * 64, "다른 task"),
    ]
    for org, name, digest, label in untouched:
        started, commands, error = _start(org, name, digest)
        if started != [True]:
            failures.append(f"{label}: 원본 start 가 force_build=True 로 한 번 불려야 함 {started}")
        if commands:
            failures.append(f"{label}: exec 가 나가면 안 됨: {commands!r}")
        if error is not None:
            failures.append(f"{label}: 예외가 나면 안 됨: {error!r}")

    started, commands, error = _start("terminal-bench", "qemu-startup", STARTUP, return_code=1)
    if not isinstance(error, RuntimeError):
        failures.append(f"주소 변경이 실패하면 RuntimeError 여야 함: {error!r}")
    elif "out" not in str(error) or "err" not in str(error):
        failures.append(f"예외 메시지에 stdout 과 stderr 가 있어야 함: {error}")

    code, text, fallback, prefs = _run_rewrite(IMAGE_SOURCES)
    if code != 0 or text != PINNED_SOURCES:
        failures.append(f"이미지 sources.list 변경 결과가 다름 (코드 {code}):\n{text}")
    if fallback != FALLBACK:
        failures.append(f"archive 예비 줄이 다름:\n{fallback}")
    if prefs != PREFERENCES:
        failures.append(f"archive 우선순위 설정이 다름: {prefs!r}")

    code, text, fallback, prefs = _run_rewrite(PINNED_SOURCES, FALLBACK)
    if code != 0 or text != PINNED_SOURCES or fallback != FALLBACK or prefs != PREFERENCES:
        failures.append(f"다시 돌리면 그대로여야 함 (코드 {code}):\n{text}{fallback}")

    code, text, fallback, _ = _run_rewrite(IMAGE_SOURCES.rstrip("\n"))
    if code != 0 or text.splitlines() != PINNED_SOURCES.splitlines():
        failures.append(f"마지막 줄에 줄바꿈이 없는 파일의 변경 결과가 다름 (코드 {code}):\n{text}")
    if fallback is None or fallback.splitlines() != FALLBACK.splitlines():
        failures.append(f"마지막 줄에 줄바꿈이 없는 파일의 예비 줄이 다름:\n{fallback}")

    code, _, fallback, _ = _run_rewrite(PINNED_SOURCES, f"{_ARCHIVE} bullseye main\n")
    if code != 0 or fallback != FALLBACK:
        failures.append(f"예비 파일에 일부 줄만 있으면 다시 써야 함 (코드 {code}):\n{fallback}")

    code, _, _, _ = _run_rewrite("deb http://mirror.example.org/debian bullseye main\n")
    if code == 0:
        failures.append("바꿀 줄이 없는 파일에서 0 으로 끝나면 안 됨")

    other_date = (
        "deb [check-valid-until=no] http://snapshot.debian.org/archive/debian/20250101T000000Z"
    )
    code, _, _, _ = _run_rewrite(f"{other_date} bullseye main\n")
    if code == 0:
        failures.append("archive 줄을 만들지 못한 파일에서 0 으로 끝나면 안 됨")

    code, _, _, _ = _run_rewrite(
        f"{_ARCHIVE} bullseye main\n{_ARCHIVE_SECURITY} bullseye-security main\n"
    )
    if code == 0:
        failures.append("snapshot 줄 없이 archive 줄만 있는 파일에서 0 으로 끝나면 안 됨")

    for line in failures:
        print(f"FAIL: {line}")
    if failures:
        return 1
    print("OK: 교체 확인, 대상 두 task 주소 변경, 다른 판과 task 무변경, 실패 시 예외, 명령 결과")
    return 0


if __name__ == "__main__":
    sys.exit(main())
