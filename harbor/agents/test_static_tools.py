#!/usr/bin/env python3
"""Offline regression tests for the shared function that uploads static tools to the task container.

An existing tool is not overwritten, since the task image chose its version.

SKIP (exit 0) when harbor is not installed.
Run: python3 agents/test_static_tools.py
"""

import asyncio
import os
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    import harbor  # noqa: F401
except ImportError as exc:  # pragma: no cover - harbor not installed in the dev environment
    print(f"SKIP: harbor 가 없습니다 ({exc})")
    sys.exit(0)

from agents.static_tools import STATIC_TOOLS_DIR, TASK_BIN_DIR, ensure_static_tool  # noqa: E402


class FakeEnvironment:
    """Records exec and upload_file calls in order. Only commands starting with `failing` fail."""

    def __init__(self, lookup_exit: int, failing: str | None = None) -> None:
        self.lookup_exit, self.failing, self.calls = lookup_exit, failing, []

    async def exec(self, command, user=None, **_):
        self.calls.append(("exec", command, user))
        if command.startswith("command -v"):
            return SimpleNamespace(return_code=self.lookup_exit, stdout="", stderr="")
        if self.failing and command.startswith(self.failing):
            return SimpleNamespace(return_code=1, stdout="", stderr="Read-only file system")
        return SimpleNamespace(return_code=0, stdout="", stderr="")

    async def upload_file(self, source_path, target_path):
        self.calls.append(("upload", source_path, target_path))


def main() -> int:
    failures = []
    for lookup_exit, expected in (
        (
            1,
            [
                ("exec", "command -v tmux", "root"),
                ("exec", f"mkdir -p {TASK_BIN_DIR}", "root"),
                ("upload", f"{STATIC_TOOLS_DIR}/tmux", f"{TASK_BIN_DIR}/tmux"),
                ("exec", f"chmod 755 {TASK_BIN_DIR}/tmux", "root"),
            ],
        ),
        (0, [("exec", "command -v tmux", "root")]),
    ):
        env = FakeEnvironment(lookup_exit)
        asyncio.run(ensure_static_tool(env, "tmux"))
        if env.calls != expected:
            failures.append(f"command -v 종료 {lookup_exit} 일 때 호출이 다르다: {env.calls}")
    for failing in ("mkdir", "chmod"):
        try:
            asyncio.run(ensure_static_tool(FakeEnvironment(1, failing), "tmux"))
        except RuntimeError as exc:
            if "Read-only file system" not in str(exc):
                failures.append(f"{failing} 실패 예외에 원인이 없다: {exc}")
        else:
            failures.append(f"{failing} 가 실패해도 예외 없이 지나간다")
    dockerfile = (Path(__file__).resolve().parents[1] / "Dockerfile").read_text()
    if f"COPY --from=tmux-static /out/ {STATIC_TOOLS_DIR}/" not in dockerfile:
        failures.append(f"runner 이미지가 정적 tmux 를 {STATIC_TOOLS_DIR} 에 싣지 않는다")
    for line in failures:
        print(f"FAIL: {line}")
    if failures:
        return 1
    print("OK: 없는 도구만 올리기, 준비 명령 실패의 예외, runner 이미지의 정적 도구 자리")
    return 0


if __name__ == "__main__":
    sys.exit(main())
