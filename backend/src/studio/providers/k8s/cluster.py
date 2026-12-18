import json
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine
from contextlib import asynccontextmanager
from dataclasses import dataclass
from functools import wraps
from typing import Any

from kubernetes_asyncio import client, config
from kubernetes_asyncio.client.rest import ApiException
from kubernetes_asyncio.config import ConfigException


@dataclass(frozen=True)
class ApiServer:
    """The API server of a cluster other than the one the server runs in."""

    host: str  # Host name only; connects over https.
    token: Callable[[], Awaitable[str]]  # Returns a valid bearer token on every call.


class KubernetesError(Exception):
    """A Kubernetes API call failed. Parent of the exceptions below.

    Only failures returned by the API server become this. Failing to pick connection settings or
    to reach the cluster surfaces as kubernetes_asyncio's ConfigException or aiohttp's ClientError.
    """

    def __init__(self, message: str, *, status: int, detail: str | None = None) -> None:
        super().__init__(message)
        # Lets callers tell a retryable failure (5xx) from a bad request (4xx).
        self.status = status
        # The response body's message (such as a GKE Warden rejection reason). It may hold cluster
        # internals like ServiceAccount names, so it stays out of str() and goes only to logs.
        self.detail = detail


class JobNotFound(KubernetesError):
    """No Job by that name. It was deleted or reclaimed by its TTL."""


class JobAlreadyExists(KubernetesError):
    """A Job by that name already exists. Job names are unique within a namespace."""


_ERROR_BY_STATUS = {404: JobNotFound, 409: JobAlreadyExists}


def error_for(status: int, message: str, detail: str | None = None) -> KubernetesError:
    """The exception for a status code; the only place status codes become exceptions."""
    return _ERROR_BY_STATUS.get(status, KubernetesError)(message, status=status, detail=detail)


async def load_cluster_config() -> None:
    """Pick connection settings: the ServiceAccount inside a pod, `~/.kube/config` outside.

    `config.load_config()` prefers a kubeconfig, which in a pod would point at the wrong cluster.
    Settings are re-read on every call so in-cluster tokens refresh.
    """
    try:
        config.load_incluster_config()
    except ConfigException:
        await config.load_kube_config()


@asynccontextmanager
async def _connected(server: ApiServer | None = None) -> AsyncIterator[client.ApiClient]:
    """Set up connection settings and open an HTTP session, closed when the block exits.

    With `server`, a separate configuration carries that API server's token, fetched once, and the
    global configuration is left alone. A new session per call keeps this usable from anywhere.
    """
    if server is None:
        await load_cluster_config()
        configuration = None
    else:
        configuration = client.Configuration(host=f"https://{server.host}")
        configuration.api_key["BearerToken"] = await server.token()
        configuration.api_key_prefix["BearerToken"] = "Bearer"
    async with client.ApiClient(configuration) as api:
        yield api


@asynccontextmanager
async def batch_api(server: ApiServer | None = None) -> AsyncIterator[client.BatchV1Api]:
    """API for Jobs."""
    async with _connected(server) as api:
        yield client.BatchV1Api(api)


@asynccontextmanager
async def core_api(server: ApiServer | None = None) -> AsyncIterator[client.CoreV1Api]:
    """API for Pods. A Job's logs live in the pods it creates, not in the Job."""
    async with _connected(server) as api:
        yield client.CoreV1Api(api)


@asynccontextmanager
async def apps_api(server: ApiServer | None = None) -> AsyncIterator[client.AppsV1Api]:
    """API for StatefulSets."""
    async with _connected(server) as api:
        yield client.AppsV1Api(api)


def translates_api_errors[**P, T](
    fn: Callable[P, Coroutine[Any, Any, T]],
) -> Callable[P, Coroutine[Any, Any, T]]:
    """Turn `ApiException` into named exceptions, so the Kubernetes client does not leak out of the
    provider."""

    @wraps(fn)
    async def translated(*args: P.args, **kwargs: P.kwargs) -> T:
        try:
            return await fn(*args, **kwargs)
        except ApiException as exc:
            raise error_for(exc.status, f"{exc.status} {exc.reason}", _detail(exc)) from exc

    return translated


def _detail(exc: ApiException) -> str | None:
    """The response body's message. The reason alone, like "400 Bad Request", does not say what
    blocked the call."""
    try:
        return json.loads(exc.body).get("message") if exc.body else None
    except (ValueError, AttributeError):
        return None
