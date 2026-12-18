"""Wrap a harbor environment as the fork engine's `Environment` (studio.fork).

The fork engine and harness modules do not know harbor and only use `Environment`'s `exec`,
`read_file` and `write_file`. This wrapper connects them to the task container harbor started.
"""

from __future__ import annotations

import asyncio
import logging
import math
import shlex
import tempfile
import uuid
from pathlib import Path, PurePosixPath

from harbor.environments.base import BaseEnvironment

from agents.halt import HALT_TIMEOUT_SEC, halt_command, marked_command
from studio.fork.environment import ExecResult, Halt, HaltError

# Prefix of the message harbor environments leave on timeout, and the exit code GKE returns with it.
_TIMED_OUT = "Command timed out after"
_GKE_TIMED_OUT_CODE = 124


class ForkEnvironment:
    def __init__(self, environment: BaseEnvironment, logger: logging.Logger | None = None) -> None:
        self._environment = environment
        self._logger = logger or logging.getLogger(__name__)

    async def exec(
        self,
        command: str | list[str],
        *,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        user: str | None = None,
        timeout: float | None = None,
        halt: Halt | None = None,
    ) -> ExecResult:
        # harbor's exec takes shell text only, so a list is quoted and joined to run as argv.
        text = command if isinstance(command, str) else shlex.join(command)
        # harbor leaves processes running on cancel, so they are halted as `HaltOnCancel` does.
        token = uuid.uuid4().hex
        if halt is not None:
            text = marked_command(text, token)
        try:
            result = await self._environment.exec(
                text,
                cwd=cwd,
                env=env,
                # harbor takes whole seconds. Round up so the wait is never shorter.
                timeout_sec=None if timeout is None else math.ceil(timeout),
                user=user,
            )
        except asyncio.CancelledError:
            if halt is not None:
                await self._halt(halt, token)
            raise
        except RuntimeError as exc:
            # harbor 0.25.0's docker environment reports a timeout as `RuntimeError`
            # (`DockerEnvironment._collect_buffered_output`, `_collect_streamed_output`), while the
            # `Environment` contract is `TimeoutError`.
            if timeout is not None and str(exc).startswith(_TIMED_OUT):
                raise TimeoutError(str(exc)) from exc
            raise
        # The GKE environment returns exit code 124 with that message (`GKEEnvironment.exec`).
        if (
            timeout is not None
            and result.return_code == _GKE_TIMED_OUT_CODE
            and (result.stderr or "").startswith(_TIMED_OUT)
        ):
            raise TimeoutError(result.stderr)
        return ExecResult(
            exit_code=result.return_code, stdout=result.stdout or "", stderr=result.stderr or ""
        )

    async def _halt(self, halt: Halt, token: str) -> None:
        """Halt and verify inside the container, as root because the run user differs per task."""
        result = await self._environment.exec(
            halt_command(halt.depth, token, halt.signals),
            user="root",
            timeout_sec=HALT_TIMEOUT_SEC,
        )
        self._logger.info(
            "halt (exit %s): %s",
            result.return_code,
            " ".join((result.stdout or "").split()) or (result.stderr or ""),
        )
        if result.return_code != 0:
            raise HaltError(
                "cancelled command may still be running "
                f"(exit {result.return_code}): {result.stderr or result.stdout}"
            )

    async def read_file(self, path: str) -> bytes:
        # How `download_file` fails on a missing file differs per environment, so check first.
        if not await self._environment.is_file(path):
            raise FileNotFoundError(path)
        with tempfile.TemporaryDirectory() as tmp:
            local = Path(tmp) / "file"
            await self._environment.download_file(path, local)
            return local.read_bytes()

    async def write_file(self, path: str, content: str | bytes) -> None:
        data = content.encode() if isinstance(content, str) else content
        parent = str(PurePosixPath(path).parent)
        await self._environment.exec(f"mkdir -p {shlex.quote(parent)}")
        with tempfile.TemporaryDirectory() as tmp:
            local = Path(tmp) / "file"
            local.write_bytes(data)
            await self._environment.upload_file(local, path)
