from urllib.parse import quote

import httpx

from studio.core.metrics import MeteredAsyncClient

NPM_URL = "https://registry.npmjs.org"
PYPI_URL = "https://pypi.org/pypi"


class PackageIndexError(Exception):
    pass


class PackageIndexClient:
    def __init__(
        self, *, transport: httpx.AsyncBaseTransport | None = None, timeout: float = 10.0
    ) -> None:
        self._http = MeteredAsyncClient("package_index", transport=transport, timeout=timeout)

    async def __aenter__(self) -> "PackageIndexClient":
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._http.aclose()

    async def npm_latest(self, package: str) -> str:
        """A scope's `/` is one path segment here, so it is encoded."""
        body = await self._get(f"{NPM_URL}/{quote(package, safe='@')}/latest")
        try:
            return body["version"]
        except (KeyError, TypeError) as exc:
            raise PackageIndexError(f"unexpected npm payload for {package}: {exc!r}") from exc

    async def pypi_latest(self, package: str) -> str:
        """The release PyPI reports as latest, which excludes pre-releases."""
        body = await self._get(f"{PYPI_URL}/{quote(package)}/json")
        try:
            return body["info"]["version"]
        except (KeyError, TypeError) as exc:
            raise PackageIndexError(f"unexpected PyPI payload for {package}: {exc!r}") from exc

    async def _get(self, url: str):
        try:
            response = await self._http.get(url)
        except httpx.HTTPError as exc:
            raise PackageIndexError(f"{url} unreachable: {exc}") from exc
        if response.status_code != httpx.codes.OK:
            raise PackageIndexError(f"HTTP {response.status_code} on {url}")
        try:
            return response.json()
        except ValueError as exc:
            raise PackageIndexError(f"{url} did not return JSON") from exc
