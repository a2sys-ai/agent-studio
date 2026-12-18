import pytest

from studio.core.errors import BadGateway
from studio.providers.github import GitHubError
from studio.providers.package_index import PackageIndexError
from studio.services import latest_versions
from studio.services.runs import RUNTIMES


class _Packages:
    def __init__(self, answer: str | Exception = "2.1.50") -> None:
        self.answer = answer
        self.asked: list[tuple[str, str]] = []

    async def _reply(self, index: str, package: str) -> str:
        self.asked.append((index, package))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer

    async def npm_latest(self, package: str) -> str:
        return await self._reply("npm", package)

    async def pypi_latest(self, package: str) -> str:
        return await self._reply("pypi", package)


class _GitHub:
    def __init__(self, answer: str | Exception = "v0.23.1") -> None:
        self.answer = answer
        self.asked: list[str] = []

    async def latest_release(self, repo: str) -> str:
        self.asked.append(repo)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def test_every_versioned_runtime_but_prime_agent_has_a_source():
    versioned = {name for name, runtime in RUNTIMES.items() if runtime.takes_version}
    assert set(latest_versions.SOURCES) == versioned - {"prime-agent"}


@pytest.mark.parametrize(
    ("runtime", "asked"),
    [
        ("claude-code", ("npm", "@anthropic-ai/claude-code")),
        ("codex", ("npm", "@openai/codex")),
        ("openclaw", ("npm", "openclaw")),
        ("mini-swe-agent", ("pypi", "mini-swe-agent")),
        ("openhands", ("pypi", "openhands-ai")),
    ],
)
async def test_package_runtimes_ask_their_index(runtime, asked):
    packages = _Packages()
    version = await latest_versions.latest_version(runtime, packages=packages, github=_GitHub())
    assert version == "2.1.50"
    assert packages.asked == [asked]


async def test_hermes_asks_the_latest_github_release():
    github = _GitHub()
    version = await latest_versions.latest_version("hermes", packages=_Packages(), github=github)
    assert version == "v0.23.1"
    assert github.asked == ["NousResearch/hermes-agent"]


@pytest.mark.parametrize(
    ("packages", "github"),
    [
        (_Packages(PackageIndexError("down")), _GitHub()),
        (_Packages(""), _GitHub()),
        (_Packages("2.1 beta"), _GitHub()),
        (_Packages("9" * 101), _GitHub()),
    ],
)
async def test_a_failed_lookup_or_an_unusable_version_is_a_bad_gateway(packages, github):
    with pytest.raises(BadGateway, match="latest version of codex"):
        await latest_versions.latest_version("codex", packages=packages, github=github)


async def test_a_github_failure_is_a_bad_gateway():
    with pytest.raises(BadGateway, match="latest version of hermes"):
        await latest_versions.latest_version(
            "hermes", packages=_Packages(), github=_GitHub(GitHubError("down"))
        )
