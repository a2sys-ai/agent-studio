"""Reads finished runs' logs from Cloud Logging, the copy that stays after the Job's pods are
reclaimed (`providers.k8s.read_job_logs` reads live pods)."""

import json
import logging

from google.cloud import logging as gcl

from studio.core.config import get_settings
from studio.core.errors import AppError

logger = logging.getLogger(__name__)

# GKE adds this prefix when copying pod labels to log entry labels. Without it no entry matches.
POD_LABEL_PREFIX = "k8s-pod/"

# Entries fetched at once. Long-running runs can have very many.
DEFAULT_LIMIT = 200


class LoggingNotConfigured(AppError):
    """No project to query was injected. A server-side problem, so 500, with its own `code` so the
    receiver can tell missing configuration from a server bug."""

    code = "not_configured"


def _quoted(value: str) -> str:
    """One string literal for the query, escaped so a quote in the value cannot become syntax.

    An opened literal could drop the label clause, since this language binds OR tighter than AND.
    Backslashes are doubled before quotes; the other order would double the escaping backslashes.
    """
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _build_filter(run_id: str, *, run_id_label: str, namespace: str | None = None) -> str:
    """Query selecting only this run's container logs.

    Without narrowing `resource.type`, entries from other resources with the same label mix in.
    """
    settings = get_settings()
    ns = namespace if namespace is not None else settings.k8s_namespace
    return " AND ".join(
        (
            'resource.type="k8s_container"',
            f"resource.labels.namespace_name={_quoted(ns)}",
            f'labels."{POD_LABEL_PREFIX}{run_id_label}"={_quoted(run_id)}',
        )
    )


def read_run_logs(
    run_id: str, *, run_id_label: str, namespace: str | None = None, limit: int | None = None
) -> list[str]:
    """Log lines this run left, oldest first. Without `limit`, DEFAULT_LIMIT entries are fetched.

    `run_id_label` has no default: whoever labels the Job decides it, and a copy here could drift
    and match nothing.
    """
    entries = _client().list_entries(
        filter_=_build_filter(run_id, run_id_label=run_id_label, namespace=namespace),
        order_by=gcl.DESCENDING,
        max_results=limit if limit is not None else DEFAULT_LIMIT,
    )
    return [_line(entry.payload) for entry in reversed(list(entries))]


def _line(payload: object) -> str:
    """One log entry as one line.

    GKE uploads one-line JSON output as jsonPayload, which arrives as a dict, so it is dumped back
    to one JSON line rather than Python notation. `ensure_ascii` is off to keep non-ASCII readable.
    """
    if isinstance(payload, dict):
        return json.dumps(payload, ensure_ascii=False)
    return str(payload)


def _client() -> gcl.Client:
    """A new client per call; reuse gains little at this rate. An empty project is refused, since
    the client would fall back to the ADC default project and silently return nothing."""
    project = get_settings().gcp_project
    if not project:
        # The missing setting matters to whoever fixes the deployment, so it goes to the log, not
        # the response body.
        logger.error("cannot read logs: GCP_PROJECT not set")
        raise LoggingNotConfigured("cannot read logs.")
    return gcl.Client(project=project)
