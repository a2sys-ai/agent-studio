"""A test `GCSClient` that runs through its real connection pool.

`MockTransport` bypasses the pool, so it cannot show slot leaks. This keeps the httpcore2 pool and
swaps the socket for an in-memory stream that answers by request path and yields between chunks
so concurrent reads interleave.
"""

import asyncio
from collections.abc import Callable
from urllib.parse import parse_qs, unquote, urlsplit

import httpcore2
import httpx2

from studio.providers.gcp.gcs import GCSClient

# Bytes per read. Must be below the 64 KiB of `read_chunks` so one response spans several reads.
READ_SIZE = 4 * 1024

# Takes (path, query) and returns (status, body). The path is decoded.
Respond = Callable[[str, dict[str, str]], tuple[int, bytes]]


class _Credentials:
    valid = True
    token = "t-1"

    def refresh(self, _request: object) -> None:
        pass


class _RoutedStream(httpcore2.AsyncNetworkStream):
    def __init__(self, respond: Respond) -> None:
        self._respond = respond
        self._received = b""
        self._pending = b""

    async def write(self, buffer: bytes, timeout: float | None = None) -> None:
        self._received += buffer
        head, found, rest = self._received.partition(b"\r\n\r\n")
        if not found:
            return
        self._received = rest
        target = urlsplit(head.split(b"\r\n", 1)[0].split(b" ")[1].decode())
        query = {key: values[0] for key, values in parse_qs(target.query).items()}
        status, body = self._respond(unquote(target.path), query)
        self._pending = b"HTTP/1.1 %d X\r\nContent-Length: %d\r\n\r\n%b" % (status, len(body), body)

    async def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        await asyncio.sleep(0)
        size = min(max_bytes, READ_SIZE)
        chunk, self._pending = self._pending[:size], self._pending[size:]
        return chunk

    async def aclose(self) -> None:
        pass

    async def start_tls(self, *_args: object, **_kwargs: object) -> "_RoutedStream":
        return self


class _RoutedBackend(httpcore2.AsyncNetworkBackend):
    def __init__(self, respond: Respond) -> None:
        self._respond = respond

    async def connect_tcp(self, *_args: object, **_kwargs: object) -> _RoutedStream:
        return _RoutedStream(self._respond)

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(seconds)


def pooled_gcs(bucket: str, respond: Respond, *, max_connections: int) -> GCSClient:
    """A `GCSClient` whose pool holds `max_connections`, with `GCSClient`'s default pool wait.

    A short wait would raise PoolTimeout on a slow CI from ordinary waiting, hiding real leaks.
    """
    transport = httpx2.AsyncHTTPTransport()
    transport._pool = httpcore2.AsyncConnectionPool(
        max_connections=max_connections, network_backend=_RoutedBackend(respond)
    )
    return GCSClient(bucket, credentials=_Credentials(), transport=transport)


def pool_of(gcs: GCSClient) -> httpcore2.AsyncConnectionPool:
    return gcs._http._transport._pool
