"""A looked-up version is recorded exactly like one the user typed. Passing `latest` to the install
step without recording it would let a restarted deployment install another version, leaving no way
to tell which version two runs used.
"""

import logging
import re
from typing import Literal

from studio.core.errors import BadGateway
from studio.models.run import AGENT_VERSION_PATTERN
from studio.providers.github import GitHubClient, GitHubError
from studio.providers.package_index import PackageIndexClient, PackageIndexError

logger = logging.getLogger(__name__)

# Where each runtime's version is looked up; names match the packages the harbor adapter and runner
# install. prime-agent ships only versioned tarballs, so it is not listed.
SOURCES: dict[str, tuple[Literal["npm", "pypi", "github"], str]] = {
    "claude-code": ("npm", "@anthropic-ai/claude-code"),
    "codex": ("npm", "@openai/codex"),
    "openclaw": ("npm", "openclaw"),
    "mini-swe-agent": ("pypi", "mini-swe-agent"),
    "openhands": ("pypi", "openhands-ai"),
    "hermes": ("github", "NousResearch/hermes-agent"),
}

LATEST_VERSION_UNAVAILABLE = (
    "Could not find the latest version of {runtime}. Enter the Version directly."
)
# Same limit as a user-typed version. The stored field and the install command assume this shape.
VERSION_MAX = 100


async def latest_version(
    runtime: str, *, packages: PackageIndexClient, github: GitHubClient
) -> str:
    index, name = SOURCES[runtime]
    try:
        if index == "npm":
            version = await packages.npm_latest(name)
        elif index == "pypi":
            version = await packages.pypi_latest(name)
        else:
            version = await github.latest_release(name)
    except (PackageIndexError, GitHubError) as exc:
        logger.warning("latest version lookup failed for %s: %s", runtime, exc)
        raise BadGateway(
            LATEST_VERSION_UNAVAILABLE.format(runtime=runtime),
            code="latest_version_unavailable",
            params={"runtime": runtime},
        ) from exc
    usable = (
        isinstance(version, str)
        and len(version) <= VERSION_MAX
        and re.fullmatch(AGENT_VERSION_PATTERN, version)
    )
    if not usable:
        logger.warning("latest version of %s is not usable: %r", runtime, version)
        raise BadGateway(
            LATEST_VERSION_UNAVAILABLE.format(runtime=runtime),
            code="latest_version_unavailable",
            params={"runtime": runtime},
        )
    return version
