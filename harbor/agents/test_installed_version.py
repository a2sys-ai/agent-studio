#!/usr/bin/env python3
"""Offline regression tests for the installed agent version check patch.

A submitted `latest` must be recorded as the installed version, or fork cannot reinstall it. Built
on a real `MiniSweAgent` with only install and environment replaced by stand-ins.

SKIP (exit 0) when harbor is not installed.
Run: python3 agents/test_installed_version.py
"""

import asyncio
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    import harbor  # noqa: F401
except ImportError as exc:  # pragma: no cover - harbor not installed in the dev environment
    print(f"SKIP: harbor 가 없습니다 ({exc})")
    sys.exit(0)

# Importing the plugin applies the patch as `--plugin` does; outside the try so it fails, not skips.
import plugins.progress  # noqa: F401
from harbor.agents.installed.base import BaseInstalledAgent
from harbor.agents.installed.mini_swe_agent import MiniSweAgent
from harbor.environments.base import ExecResult

from agents import installed_version


class _Environment:
    """Records commands and answers only the version check command with `answer`."""

    def __init__(self, version_command: str, answer: ExecResult | Exception) -> None:
        self.version_command = version_command
        self.answer = answer
        self.asked = 0

    async def exec(self, command: str, **kwargs) -> ExecResult:
        if command != self.version_command:
            return ExecResult(stdout="", stderr="", return_code=0)
        self.asked += 1
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


async def _no_install(self, environment) -> None:
    return None


def _setup(version: str | None, answer: ExecResult | Exception) -> tuple[str | None, int]:
    """Sets up a MiniSweAgent without install; returns (recorded version, version check count)."""
    with tempfile.TemporaryDirectory() as logs:
        agent = MiniSweAgent(logs_dir=Path(logs), model_name="openai/gpt-x", version=version)
        environment = _Environment(agent.get_version_command(), answer)
        asyncio.run(agent.setup(environment))
        return agent.to_agent_info().version, environment.asked


def main() -> int:
    failures: list[str] = []
    MiniSweAgent.install = _no_install  # type: ignore[method-assign]
    printed = ExecResult(stdout="mini-swe-agent, version 2.4.6\n", stderr="", return_code=0)

    version, asked = _setup("latest", printed)
    if (version, asked) != ("2.4.6", 1):
        failures.append(f"latest 로 받으면 확인한 2.4.6 이 실려야 한다: {(version, asked)}")

    failed = ExecResult(stdout="", stderr="not found", return_code=127)
    for answer in (failed, ConnectionError("pod 이 사라졌다")):
        version, _ = _setup("latest", answer)
        if version != "latest":
            failures.append(f"확인이 {answer!r} 로 실패하면 받은 판을 둬야 한다: {version}")

    version, asked = _setup(None, printed)
    if (version, asked) != ("2.4.6", 1):
        failures.append(f"판을 받지 않으면 확인은 한 번이다: {(version, asked)}")

    # A second layer taking itself as the original would recurse forever.
    installed_version.install()
    if BaseInstalledAgent.setup is not installed_version.setup:
        failures.append("패치가 걸려 있지 않다")
    version, asked = _setup("latest", printed)
    if asked != 1:
        failures.append(f"두 번 걸면 확인이 {asked} 번 나간다")

    for line in failures:
        print(f"FAIL: {line}")
    if failures:
        return 1
    print("OK: 받은 판 대신 확인한 판, 확인 실패 시 받은 판 유지, 원래 확인과 겹치지 않음, 한 겹")
    return 0


if __name__ == "__main__":
    sys.exit(main())
