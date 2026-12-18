#!/usr/bin/env python3
"""Offline regression tests for the function that moves raw conversations out of `result.json`.

Does not import harbor. Run: python3 test_agent_messages.py
"""

import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import agent_messages

MESSAGES = [{"role": "user", "content": "지시문"}, {"role": "assistant", "content": "{}"}]


def _check_moved(root: Path) -> list[str]:
    metadata = {"n_episodes": 1, agent_messages.KEY: MESSAGES}
    failure = agent_messages.move_out(root / "moved", metadata)
    out: list[str] = []
    if failure:
        out.append(f"옮기기가 실패를 알림: {failure}")
    written = json.loads((root / "moved" / agent_messages.FILE_NAME).read_text())
    if written != MESSAGES:
        out.append(f"파일 내용이 {written!r}")
    if metadata != {"n_episodes": 1}:
        out.append(f"metadata 에 원문이 남음: {metadata!r}")
    return out


def _check_failure_keeps_messages(root: Path) -> list[str]:
    # A file at the `agent` path blocks writing beneath it.
    trial = root / "blocked"
    trial.mkdir()
    (trial / "agent").write_text("")
    metadata = {agent_messages.KEY: MESSAGES}
    failure = agent_messages.move_out(trial, metadata)
    out: list[str] = []
    if not failure:
        out.append("쓰기 실패를 알리지 않음")
    if metadata != {agent_messages.KEY: MESSAGES}:
        out.append(f"실패했는데 원문이 빠짐: {metadata!r}")
    return out


def _check_nothing_to_move(root: Path) -> list[str]:
    out: list[str] = []
    for metadata in (None, {}, {"n_episodes": 1}):
        if agent_messages.move_out(root / "none", metadata):
            out.append(f"원문이 없는데 실패를 알림: {metadata!r}")
    if (root / "none").exists():
        out.append("원문이 없는데 파일을 씀")
    return out


def main() -> int:
    failures: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        failures.extend(_check_moved(root))
        failures.extend(_check_failure_keeps_messages(root))
        failures.extend(_check_nothing_to_move(root))
    for line in failures:
        print(f"FAIL: {line}")
    if failures:
        return 1
    print("OK: 원문 옮기기, 실패 때 원문 유지, 원문 없는 runtime")
    return 0


if __name__ == "__main__":
    sys.exit(main())
