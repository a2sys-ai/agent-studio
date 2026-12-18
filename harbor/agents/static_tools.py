"""Upload static binaries from the runner image into the task container.

Installing a missing tool with apt during setup would fail the whole trial whenever the package
mirror is down. `harbor/Dockerfile` ships the tools as static builds in `/opt/static-tools/<name>`.
"""

from __future__ import annotations

from harbor.environments.base import BaseEnvironment

# Tool location in the runner image, and the directory the task container finds on PATH.
STATIC_TOOLS_DIR = "/opt/static-tools"
TASK_BIN_DIR = "/usr/local/bin"


async def ensure_static_tool(environment: BaseEnvironment, name: str) -> None:
    """Upload the runner image's static binary when the task container has no `name`."""
    if (await environment.exec(f"command -v {name}", user="root")).return_code == 0:
        return
    target = f"{TASK_BIN_DIR}/{name}"
    await _run(environment, f"mkdir -p {TASK_BIN_DIR}")
    await environment.upload_file(f"{STATIC_TOOLS_DIR}/{name}", target)
    await _run(environment, f"chmod 755 {target}")


async def _run(environment: BaseEnvironment, command: str) -> None:
    """Run a command as root and raise on failure so the cause shows in the setup log."""
    result = await environment.exec(command, user="root")
    if result.return_code != 0:
        raise RuntimeError(
            f"Static tool setup failed: {command} exited with {result.return_code}: "
            f"stdout={result.stdout!r} stderr={result.stderr!r}"
        )
