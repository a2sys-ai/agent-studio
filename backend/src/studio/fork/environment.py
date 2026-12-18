"""The environment a fork runs in: run commands, read and write files.

Only the three operations the fork engine uses. Names follow common sandbox APIs (`exit_code`,
`TimeoutError`). A nonzero exit is returned, not raised.

The implementation owns command lifetime: with `halt`, cancellation stops the command inside the
environment and confirms it, for commands that must not outlive a disconnect.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

DEFAULT_SIGNALS = ("TERM", "KILL")


@dataclass(frozen=True)
class Halt:
    """What to stop on cancellation: `depth` levels below the receiving shell, with `signals`."""

    depth: int = 1
    # Must end with KILL so targets are gone before the check.
    signals: tuple[str, ...] = DEFAULT_SIGNALS


class HaltError(RuntimeError):
    """A cancelled command could not be stopped, or its stop could not be confirmed.

    A `RuntimeError` so the runner does not take it as "the agent finished" and start verifying.
    """


@dataclass(frozen=True)
class ExecResult:
    """Result of one command."""

    exit_code: int
    stdout: str
    stderr: str


class Environment(Protocol):
    """One execution environment that runs commands and reads and writes files."""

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
        """Run a command: a string through the shell, a list as argv.

        Raises `TimeoutError` after `timeout`.

        With `halt`, cancellation stops the command and confirms it; `HaltError` if it cannot.
        """
        ...

    async def read_file(self, path: str) -> bytes:
        """Read a file's content; raises `FileNotFoundError` if it does not exist."""
        ...

    async def write_file(self, path: str, content: str | bytes) -> None:
        """Write a file, overwriting any existing one."""
        ...
