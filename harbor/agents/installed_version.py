"""Patch that checks a harbor installed agent's installed version even when a version was given.

harbor 0.25.0 checks the installed version only without a `version` kwarg, but Studio always passes
one and accepts names like `latest`, so the start environment record would store that text. After
the original `setup`, the agent's own `get_version_command` runs; on failure the given version
stays. Installed for every environment.
"""

from __future__ import annotations

import logging
from typing import Any

from harbor.agents.installed.base import BaseInstalledAgent

# Looked up by name to reach job.log, as `logger` in `plugins/progress.py`.
logger = logging.getLogger("harbor.utils.logger").getChild("installed_version")

_previous_setup: Any = None


async def setup(self: BaseInstalledAgent, environment: Any) -> None:
    asked = self._version
    await _previous_setup(self, environment)
    command = self.get_version_command()
    if asked is None or not command:
        return
    try:
        result = await environment.exec(command=command)
    except Exception as exc:  # noqa: BLE001 - a failed check keeps the given version
        logger.warning(f"[installed_version] {self.name()} 판 확인 실패: {exc}")
        return
    if result.return_code == 0 and result.stdout:
        self._version = self.parse_version(result.stdout)
    else:
        logger.warning(
            f"[installed_version] {self.name()} 판 확인이 {result.return_code} 로 끝나 "
            f"받은 판 {asked!r} 를 둔다"
        )


def install() -> None:
    """Install the patch. Calling it twice still wraps only once."""
    global _previous_setup
    if BaseInstalledAgent.setup is setup:
        return
    _previous_setup = BaseInstalledAgent.setup
    BaseInstalledAgent.setup = setup  # type: ignore[method-assign]
