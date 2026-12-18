import httpx
import pytest

from studio.providers.package_index import PackageIndexClient, PackageIndexError


def _client(handler) -> PackageIndexClient:
    return PackageIndexClient(transport=httpx.MockTransport(handler))


async def test_npm_latest_escapes_the_scope_slash_and_reads_the_version():
    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://registry.npmjs.org/@anthropic-ai%2Fclaude-code/latest"
        return httpx.Response(200, json={"name": "@anthropic-ai/claude-code", "version": "2.1.50"})

    async with _client(handler) as packages:
        assert await packages.npm_latest("@anthropic-ai/claude-code") == "2.1.50"


async def test_pypi_latest_reads_info_version():
    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://pypi.org/pypi/openhands-ai/json"
        return httpx.Response(200, json={"info": {"version": "1.4.0"}, "releases": {}})

    async with _client(handler) as packages:
        assert await packages.pypi_latest("openhands-ai") == "1.4.0"


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(404, json={}),
        httpx.Response(503, text="down"),
        httpx.Response(200, json={"name": "x"}),
        httpx.Response(200, text="not json"),
    ],
)
async def test_a_failed_or_odd_answer_is_a_package_index_error(response):
    async with _client(lambda _: response) as packages:
        with pytest.raises(PackageIndexError):
            await packages.npm_latest("openclaw")
        with pytest.raises(PackageIndexError):
            await packages.pypi_latest("mini-swe-agent")


async def test_an_unreachable_index_is_a_package_index_error():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route", request=request)

    async with _client(handler) as packages:
        with pytest.raises(PackageIndexError):
            await packages.npm_latest("openclaw")
