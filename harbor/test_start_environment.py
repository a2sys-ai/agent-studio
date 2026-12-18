#!/usr/bin/env python3
"""Offline regression tests for the function that writes the start environment record.

Does not import harbor. Run: python3 test_start_environment.py
"""

import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import start_environment
from agents.agent_repo import record_commit

DIGEST = "sha256:" + "a" * 64


def _read(trial_dir: Path) -> dict:
    return json.loads((trial_dir / start_environment.FILE_NAME).read_text())


def _check_merge(root: Path) -> list[str]:
    out: list[str] = []
    trial = root / "merge"
    agent_env = {"trial__env": {"digest": DIGEST}}
    verifier_env = {"trial__verifier__trial": {"digest": None, "reason": "x"}}
    for values in (
        {start_environment.ENVIRONMENTS: agent_env, start_environment.AGENT: "old"},
        {start_environment.ENVIRONMENTS: verifier_env, start_environment.AGENT: "new"},
    ):
        if failure := start_environment.update(trial, values):
            out.append(f"쓰기가 실패했다: {failure}")
    record = _read(trial)
    if set(record[start_environment.ENVIRONMENTS]) != {"trial__env", "trial__verifier__trial"}:
        out.append(f"환경 기록이 합쳐지지 않았다: {record[start_environment.ENVIRONMENTS]!r}")
    if record[start_environment.AGENT] != "new":
        out.append(f"나머지 키는 덮어써야 한다: {record[start_environment.AGENT]!r}")
    if (trial / f".{start_environment.FILE_NAME}.tmp").exists():
        out.append("임시 파일이 남았다")
    return out


def _check_failure_is_returned(root: Path) -> list[str]:
    blocker = root / "not-a-directory"
    blocker.write_text("")
    failure = start_environment.update(blocker, {start_environment.AGENT: "x"})
    return [] if failure else ["쓸 수 없는 자리인데 이유를 돌려주지 않았다"]


def _check_digest() -> list[str]:
    cases = [
        (f"docker.io/alexgshaw/task@{DIGEST}", DIGEST, "containerd 모양"),
        (f"us-central1-docker.pkg.dev/p/r/t@{DIGEST}", DIGEST, "AR 좌표"),
        (DIGEST, None, "@ 없는 sha256 은 이미지 설정 id 일 수 있다"),
        ("docker.io/alexgshaw/task:20251031", None, "tag"),
        ("docker.io/x@sha256:abc", None, "길이가 맞지 않는 digest"),
        ("", None, "빈 값"),
    ]
    return [
        f"{label}: {image_id!r} → {start_environment.digest_of(image_id)!r}, 기대 {want!r}"
        for image_id, want, label in cases
        if start_environment.digest_of(image_id) != want
    ]


def _check_commit(root: Path) -> list[str]:
    out: list[str] = []
    trial = root / "commit"
    if failure := record_commit(trial / "agent", "c0ffee"):
        out.append(f"commit 쓰기가 실패했다: {failure}")
    elif _read(trial)["agent"] != {"kind": "commit", "ref": "c0ffee", "reason": None}:
        out.append(f"commit 이 trial 디렉터리 기록에 없다: {_read(trial)!r}")
    record_commit(trial / "agent", "")
    entry = _read(trial)["agent"]
    if entry["ref"] is not None or not entry["reason"]:
        out.append(f"로컬 작업트리는 빈칸과 이유여야 한다: {entry!r}")
    return out


def main() -> int:
    failures: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        failures.extend(_check_merge(root))
        failures.extend(_check_failure_is_returned(root))
        failures.extend(_check_digest())
        failures.extend(_check_commit(root))
    for line in failures:
        print(f"FAIL: {line}")
    if failures:
        return 1
    print("OK: 환경별 합치기, 실패 이유 반환, digest 꺼내기, 레포 commit 기록")
    return 0


if __name__ == "__main__":
    sys.exit(main())
