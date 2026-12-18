from collections.abc import AsyncIterator
from dataclasses import dataclass
from urllib.parse import quote

import httpx2

from studio.core.metrics import MeteredHttpx2Client
from studio.providers.gcp.adc import bearer_token

API_BASE_URL = "https://storage.googleapis.com"

# Run artifacts are only read, so no write scope is requested at all.
READ_SCOPE = "https://www.googleapis.com/auth/devstorage.read_only"


class GCSError(Exception):
    """GCS refused, or credentials could not be obtained."""


class GCSNotFound(GCSError):
    """The object does not exist."""


class GCSDenied(GCSError):
    """The address is outside the place reads are allowed: another bucket, or a local path
    that escapes its directory. It may be a path a request planted, so it is not read."""


@dataclass(frozen=True)
class GCSObject:
    """One listed object. `name` is the path relative to the queried source_uri.

    `contentType` is not kept: files such as `trial.log` and `agent/acp-events.jsonl` arrive as
    `application/octet-stream`, so it cannot tell text apart.
    """

    name: str
    size: int


class GCSClient:
    """Read-only access to artifacts in one bucket.

    Calls the JSON API with httpx2 (see `MeteredHttpx2Client`) instead of the SDK, and loads ADC
    credentials on the first call. The bucket is fixed at construction, so a source_uri from a
    request cannot point reads at another bucket.
    """

    def __init__(
        self,
        bucket: str,
        *,
        credentials: object | None = None,
        transport: httpx2.AsyncBaseTransport | None = None,
        timeout: float = 10.0,
    ) -> None:
        self._bucket = bucket
        self._credentials = credentials
        self._http = MeteredHttpx2Client(
            "gcs", base_url=API_BASE_URL, transport=transport, timeout=timeout
        )

    async def __aenter__(self) -> "GCSClient":
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._http.aclose()

    async def read_text(self, source_uri: str, name: str) -> str:
        """Body of the object `name` in the source_uri directory. Another bucket is not read."""
        path, uri = self._object_paths(source_uri, name)
        token = await self._token()
        try:
            response = await self._http.get(
                path,
                params={"alt": "media"},
                headers={"Authorization": f"Bearer {token}"},
            )
        except httpx2.HTTPError as exc:
            raise GCSError(f"gcs unreachable: {type(exc).__name__}: {exc}") from exc

        _check_read_response(response, uri)
        return response.text

    async def read_chunks(self, source_uri: str, name: str) -> AsyncIterator[bytes]:
        """Read raw bundle content in fixed-size chunks, never the whole object in memory."""
        path, uri = self._object_paths(source_uri, name)
        token = await self._token()
        try:
            async with self._http.stream(
                "GET",
                path,
                params={"alt": "media"},
                headers={"Authorization": f"Bearer {token}"},
            ) as response:
                _check_read_response(response, uri)
                async for chunk in response.aiter_bytes(64 * 1024):
                    yield chunk
        except httpx2.HTTPError as exc:
            raise GCSError(f"gcs unreachable: {type(exc).__name__}: {exc}") from exc

    async def list_objects(self, source_uri: str, name: str = "") -> list[GCSObject]:
        """Objects under source_uri whose names start with `name`. Another bucket is not read.

        Follows next-page tokens to get the whole list, and fails rather than looping forever when
        the same token repeats.
        """
        bucket, prefix = _split(source_uri)
        if bucket != self._bucket:
            raise GCSDenied(f"{bucket} is not the results bucket")
        full = f"{prefix}{name}"
        auth_token = await self._token()
        page_token: str | None = ""
        seen_tokens: set[str] = set()
        found: list[GCSObject] = []
        while page_token is not None:
            params = {"prefix": full, "fields": "items(name,size),nextPageToken"}
            if page_token:
                params["pageToken"] = page_token
            try:
                response = await self._http.get(
                    f"/storage/v1/b/{quote(bucket, safe='')}/o",
                    params=params,
                    headers={"Authorization": f"Bearer {auth_token}"},
                )
            except httpx2.HTTPError as exc:
                raise GCSError(f"gcs unreachable: {type(exc).__name__}: {exc}") from exc

            if response.status_code != httpx2.codes.OK:
                raise GCSError(f"HTTP {response.status_code} listing gs://{bucket}/{full}")
            body = response.json()
            found.extend(
                GCSObject(name=item["name"].removeprefix(prefix), size=int(item["size"]))
                for item in body.get("items", [])
            )
            page_token = body.get("nextPageToken") or None
            if page_token is not None and page_token in seen_tokens:
                raise GCSError(f"repeated page token listing gs://{bucket}/{full}")
            if page_token is not None:
                seen_tokens.add(page_token)
        return found

    def _object_paths(self, source_uri: str, name: str) -> tuple[str, str]:
        """HTTP path of an allowed object, and the gs:// URI shown in errors."""
        bucket, prefix = _split(source_uri)
        if bucket != self._bucket:
            raise GCSDenied(f"{bucket} is not the results bucket")
        object_name = f"{prefix}{name}"
        # The object name's `/` must be encoded as part of a single path segment.
        return (
            f"/storage/v1/b/{quote(bucket, safe='')}/o/{quote(object_name, safe='')}",
            f"gs://{bucket}/{object_name}",
        )

    async def _token(self) -> str:
        self._credentials, token = await bearer_token(self._credentials, READ_SCOPE, GCSError)
        return token


def _check_read_response(response: httpx2.Response, uri: str) -> None:
    """Tell an object read's 404 apart from other failures."""
    if response.status_code == httpx2.codes.NOT_FOUND:
        raise GCSNotFound(uri)
    if response.status_code != httpx2.codes.OK:
        raise GCSError(f"HTTP {response.status_code} on {uri}")


def _split(source_uri: str) -> tuple[str, str]:
    """gs://bucket/dir/ to (bucket, dir/).

    A different scheme is treated like a bucket outside the allowed one: both are bad values
    planted by the request, and reporting them as GCS being unreliable (502) would misdiagnose.
    """
    if not source_uri.startswith("gs://"):
        raise GCSDenied(f"not a gs:// uri: {source_uri}")
    bucket, _, prefix = source_uri.removeprefix("gs://").partition("/")
    if prefix and not prefix.endswith("/"):
        prefix += "/"
    return bucket, prefix
