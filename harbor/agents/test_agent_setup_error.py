#!/usr/bin/env python3
"""Offline regression tests for the patch that renames setup stage exceptions.

Retrying an error raised while the agent ran would give an agent that already worked another
try. Only the original `_setup_agent` is a stand-in.

SKIP (exit 0) when harbor is not installed.
Run: python3 agents/test_agent_setup_error.py
"""

import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    import harbor  # noqa: F401
except ImportError as exc:  # pragma: no cover - harbor not installed in the dev environment
    print(f"SKIP: harbor 가 없습니다 ({exc})")
    sys.exit(0)

# Importing the plugin applies the patch as `--plugin` does.
import plugins.progress  # noqa: F401
from harbor.agents.installed.base import NonZeroAgentExitCodeError
from harbor.models.job.config import RetryConfig
from harbor.trial.errors import AgentSetupTimeoutError
from harbor.trial.queue import TrialQueue
from harbor.trial.trial import Trial

from agents import agent_setup_error
from agents.agent_setup_error import AgentSetupError
from studio.services.bench import SETUP_RETRY

MESSAGE = "Command failed (exit 100): apt-get update && apt-get install -y curl"


def _raised(error: BaseException | None) -> BaseException | None:
    """Makes the original raise `error`, calls the patched path once and returns what escapes."""

    async def _sentinel(self):
        if error is not None:
            raise error

    original = agent_setup_error._ORIGINAL_SETUP_AGENT
    agent_setup_error._ORIGINAL_SETUP_AGENT = _sentinel
    try:
        asyncio.run(Trial._setup_agent(object()))
    except BaseException as exc:  # also catch cancellation and return it
        return exc
    finally:
        agent_setup_error._ORIGINAL_SETUP_AGENT = original
    return None


def main() -> int:
    failures = []

    if Trial._setup_agent is not agent_setup_error.setup_agent:
        failures.append("플러그인 import 뒤 Trial._setup_agent 가 패치가 아님")

    cause = NonZeroAgentExitCodeError(MESSAGE)
    raised = _raised(cause)
    if not isinstance(raised, AgentSetupError):
        failures.append(f"준비 명령 실패가 {type(raised).__name__} 로 나옴")
    elif str(raised) != MESSAGE or raised.__cause__ is not cause:
        failures.append(f"메시지나 원인이 바뀜: {raised!r}, cause={raised.__cause__!r}")

    for error in (AgentSetupTimeoutError("timed out"), asyncio.CancelledError()):
        if type(raised := _raised(error)) is not type(error):
            failures.append(f"{type(error).__name__} 가 {type(raised).__name__} 로 나옴")

    if (raised := _raised(None)) is not None:
        failures.append(f"성공한 준비가 {raised!r} 를 냄")

    queue = TrialQueue(1, retry_config=RetryConfig.model_validate(SETUP_RETRY))
    expected = {
        AgentSetupError.__name__: True,
        AgentSetupTimeoutError.__name__: True,
        NonZeroAgentExitCodeError.__name__: False,
        "AgentTimeoutError": False,
    }
    for name, retry in expected.items():
        if queue._should_retry_exception(name) is not retry:
            failures.append(f"Studio 재시도 설정이 {name} 를 {'고르지 않음' if retry else '고름'}")

    for line in failures:
        print(f"FAIL: {line}")
    if failures:
        return 1
    print("OK: 패치 설치, 준비 실패의 이름 변경과 메시지 보존, 시간 초과와 취소 통과, 재시도 대상")
    return 0


if __name__ == "__main__":
    sys.exit(main())
