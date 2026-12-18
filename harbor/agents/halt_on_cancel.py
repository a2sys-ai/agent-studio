"""Halt a cancelled agent command inside the task container and confirm it stopped.

harbor 0.25.0 only cancels the agent coroutine and closes the exec websocket, so after a timeout
the agent kept calling the model and running tools while the verifier ran in the same container.
Upstream leaves this to adapters; every runtime in the task container inherits this class.

## What it halts

Only the processes driving the agent, so no new model requests or tool runs come out. Services the
agent started stay, since some tasks grade against them (`terminal-bench/git-multibranch`), and
running tool commands get no signal.

## How processes are chosen

Not by name. The receiving shell writes its PID to `PID_PATH`, and cleanup follows its descendants
`HALT_TREE_DEPTH` levels down. Each adapter sets the depth from its command's shape, since paths
like nvm's `pi` are unknown when the command is built.

## Which signals are sent

TERM then KILL by default. An agent whose TERM cleanup would reap its services picks STOP then KILL
with `HALT_SIGNALS`, as `prime-agent` does.
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

from harbor.environments.base import BaseEnvironment

from agents.halt import HALT_TIMEOUT_SEC, PID_PATH, halt_command, marked_command
from studio.fork.environment import DEFAULT_SIGNALS, HaltError

# Shared with `ForkEnvironment`, so it lives in `agents.halt`; re-exported here.
__all__ = [
    "DEFAULT_SIGNALS",
    "PID_PATH",
    "AgentHaltError",
    "HaltOnCancel",
    "halt_command",
    "marked_command",
]


class AgentHaltError(HaltError):
    """A cancelled agent command could not be halted, or the halt could not be confirmed.

    Not an exception `SingleStepTrial._run_agent` catches, so grading never starts (harbor 0.25.0).
    """


class HaltOnCancel:
    """Shared adapter procedure that halts the agent command on cancel and confirms it.

    Adapters put this class first in their bases and set `HALT_TREE_DEPTH`. It wraps
    `exec_as_agent`, which every run command passes through, rather than `run`.
    """

    # The default 1 means "what the shell calls is the agent".
    HALT_TREE_DEPTH = 1

    # The last must be KILL, so targets are gone before the check.
    HALT_SIGNALS: tuple[str, ...] = DEFAULT_SIGNALS

    async def exec_as_agent(
        self,
        environment: BaseEnvironment,
        command: str,
        env: dict[str, str] | None = None,
        cwd: str | None = None,
        timeout_sec: int | None = None,
    ) -> Any:
        """Make the command leave its PID and token, and on cancel halt starting from that PID."""
        # Tells whether the PID cleanup reads belongs to this command.
        token = uuid.uuid4().hex
        try:
            return await super().exec_as_agent(  # type: ignore[misc]
                environment,
                command=marked_command(command, token),
                env=env,
                cwd=cwd,
                timeout_sec=timeout_sec,
            )
        except asyncio.CancelledError:
            # A failed cleanup propagates `AgentHaltError` instead of the cancel, to block grading.
            await self._halt(environment, token)
            raise

    async def _halt(self, environment: BaseEnvironment, token: str) -> None:
        """Run the cleanup command in the container, raising `AgentHaltError` if it fails.

        Calls `environment.exec` directly, since `exec_as_root` raises an error harbor swallows,
        and logs the result to `trial.log`, the only record of what was halted.

        Runs as root from a PID file the agent can write, so a tampering agent could misdirect it;
        this fixes a fault, not evasion.
        """
        result = await environment.exec(
            command=halt_command(self.HALT_TREE_DEPTH, token, self.HALT_SIGNALS),
            user="root",
            timeout_sec=HALT_TIMEOUT_SEC,
        )
        self.logger.info(
            "halt (exit %s): %s",
            result.return_code,
            " ".join((result.stdout or "").split()) or (result.stderr or ""),
        )
        if result.return_code != 0:
            raise AgentHaltError(
                "cancelled agent command may still be running "
                f"(exit {result.return_code}): {result.stderr or result.stdout}"
            )
