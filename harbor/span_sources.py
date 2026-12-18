"""Trials whose SDK writes spans to a file inside the task container, and their environments.

An adapter registers a trial for the duration of `run`, and the progress plugin execs into that
environment to follow the file.
"""

import copy
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from harbor.models.trial.paths import EnvironmentPaths
from spans import SDK_SPANS_FILE

# Must match the path the backend passes as `AGENT_TRACE` (`bench.AGENT_TRACE_FILE`).
SDK_SPANS_PATH = (EnvironmentPaths.agent_dir / SDK_SPANS_FILE).as_posix()

_environments: dict[str, Any] = {}


@contextmanager
def following(trial: str, environment: Any) -> Iterator[None]:
    """Read the span file of `trial` from `environment` for the duration of the block."""
    reader = _with_own_client(environment)
    _environments[trial] = reader
    try:
        yield
    finally:
        _environments.pop(trial, None)
        if reader is not environment:
            reader._core_api.api_client.close()


def _with_own_client(environment: Any) -> Any:
    """A copy of the environment with its own Kubernetes client.
    Sharing the agent's client races with `stream()`, which sends REST calls over websocket."""
    api = getattr(environment, "_core_api", None)
    if api is None:
        return environment
    from kubernetes import client

    reader = copy.copy(environment)
    reader._core_api = client.CoreV1Api(client.ApiClient(api.api_client.configuration))
    return reader


def environment_of(trial: str) -> Any | None:
    """The environment the span file of `trial` can be read from now, or None."""
    return _environments.get(trial)
