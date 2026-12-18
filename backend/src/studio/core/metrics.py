"""Prometheus metrics, served at `/metrics` on a port other than the app's and scraped by GMP
PodMonitoring."""

import asyncio
import logging
import ssl
import time
from collections.abc import Mapping
from datetime import timedelta
from functools import lru_cache

import httpx
import httpx2
import uvicorn
from fastapi.routing import APIRoute
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    Counter,
    Gauge,
    Histogram,
    disable_created_metrics,
    generate_latest,
)
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Match, Mount, Route

from studio.database.base import naive_utcnow
from studio.database.tables import (
    Run,
    RunStatus,
)

logger = logging.getLogger(__name__)

# Turn off the paired `_created` series. Its value is a single timestamp no dashboard uses, and it
# adds a third to each scrape.
disable_created_metrics()

# Environment errors of finished runs stay visible this long, so alert rules see one run as one
# group meanwhile.
ENVIRONMENT_ERRORS_SHOWN_FOR = timedelta(hours=1)
# The value of `AnalysisCause.ENVIRONMENT_ERROR`. models imports core, so not the other way around.
ENVIRONMENT_ERROR = "environment_error"

HTTP_REQUESTS = Counter(
    "studio_http_requests_total",
    "Request count. route is the path template, so path parameters do not add labels.",
    ["method", "route", "status"],
)
HTTP_DURATION = Histogram(
    "studio_http_request_duration_seconds",
    "Time to respond. 30s is the gateway timeout, so it is the last bucket.",
    ["method", "route"],
    buckets=(0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30),
)
EXTERNAL_REQUESTS = Histogram(
    "studio_external_request_seconds",
    "Time the backend spent calling external services. "
    "outcome is the response code class or exception.",
    ["provider", "outcome"],
    buckets=(0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60),
)
# Labeled by resource (GitHub's X-RateLimit-Resource, usually core), so there is no sample before
# the first response. An unlabeled gauge would start at 0 and look exhausted.
GITHUB_RATE_LIMIT_REMAINING = Gauge(
    "studio_github_rate_limit_remaining",
    "X-RateLimit-Remaining of the last GitHub response.",
    ["resource"],
)
GITHUB_RATE_LIMIT_RESET = Gauge(
    "studio_github_rate_limit_reset_timestamp_seconds",
    "X-RateLimit-Reset of the last GitHub response (unix seconds).",
    ["resource"],
)
DB_POOL = Gauge(
    "studio_db_pool_connections",
    "SQLAlchemy pool of this process. state is checked_out, idle or overflow.",
    ["state"],
)
RUNS = Gauge("studio_runs", "Row count of the runs table by status.", ["status"])
RUN_RUNNING_SECONDS = Gauge(
    "studio_run_running_seconds",
    "Seconds since a running run started. The label goes away when it ends.",
    ["run_id", "agent"],
)
RUN_OLDEST_QUEUED_SECONDS = Gauge(
    "studio_run_oldest_queued_seconds",
    "Seconds the oldest queued run has waited. "
    "Grows when a run is submitted but its Job does not start.",
)
TRIAL_FAILURES = Counter(
    "studio_trial_failures_total",
    "Count of judged failed trials. cause is none for trials no rule could attribute.",
    ["cause"],
)
RUN_ENVIRONMENT_ERRORS = Gauge(
    "studio_run_environment_errors",
    "environment_error trial count of runs running or ended within the last hour. "
    "Read by the operations Slack alert.",
    ["run_name", "exception"],
)
LOG_RECORDS = Counter(
    "studio_log_records_total",
    "Count of WARNING or higher logs in this process. Surfaces loops that swallow exceptions "
    "and keep going, like the alert sweep. The analyst sidecar is another process, so it is not "
    "counted.",
    ["level"],
)


class LogRecordCounter(logging.Handler):
    """Counts WARNING and above per level. configure_logging attaches it to the root logger."""

    def __init__(self) -> None:
        super().__init__(level=logging.WARNING)

    def emit(self, record: logging.LogRecord) -> None:
        LOG_RECORDS.labels(record.levelname).inc()


# Other methods fold into other. h11 passes any method made of token characters, so using it as a
# label as is would let unauthenticated requests grow the series.
_KNOWN_METHODS = frozenset({"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"})


class MetricsMiddleware:
    """Counts requests and response time per route template. Plain ASGI like RequestIdMiddleware."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        started = time.perf_counter()
        # Matched before entering the app, since a Mount moves the scope's root_path as it handles
        # it.
        matched = _unreported_route_path(scope)
        # If it fails before the response starts, ServerErrorMiddleware sends a 500; record that.
        status = "500"

        async def send_with_status(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = str(message["status"])
            await send(message)

        try:
            await self.app(scope, receive, send_with_status)
        finally:
            route = matched or _route_template(scope)
            method = scope["method"] if scope["method"] in _KNOWN_METHODS else "other"
            HTTP_REQUESTS.labels(method, route, status).inc()
            HTTP_DURATION.labels(method, route).observe(time.perf_counter() - started)


def _unreported_route_path(scope) -> str | None:
    """Path of a route that does not record itself in scope["route"]: Mount and starlette Routes.

    Stops at the first matching route, like starlette, so a request an earlier APIRoute took is not
    labeled with a later Mount's name. APIRoutes record themselves and give None.
    """
    for route in scope["app"].routes:
        if route.matches(scope)[0] != Match.FULL:
            continue
        if isinstance(route, APIRoute) or not isinstance(route, Route | Mount):
            return None
        return route.path
    return None


def _route_template(scope) -> str:
    """Path template of the APIRoute the router left in scope["route"]. Requests matching no route
    are grouped as unmatched so labels do not grow."""
    route = scope.get("route")
    return route.path if route is not None else "unmatched"


def record_external(
    provider: str, started: float, response: httpx.Response | httpx2.Response | None
) -> None:
    """Record one outbound call in the histogram. Without a response (an exception), the outcome is
    exception."""
    outcome = "exception" if response is None else _outcome(response.status_code)
    EXTERNAL_REQUESTS.labels(provider, outcome).observe(time.perf_counter() - started)


@lru_cache
def ssl_context() -> ssl.SSLContext:
    """TLS settings shared by provider clients, so httpx does not re-read the CA bundle per client.
    `SSL_CERT_FILE` and `SSL_CERT_DIR` are read on the first call."""
    return httpx.create_ssl_context()


class _MeteredSend:
    """Wraps a provider client's `send` to record the time after the body is fully read, including
    errors while reading it. The transport is untouched, so proxy environment variables still
    apply. With `stream=True` only the headers are timed. Shared by httpx and httpx2 clients."""

    def __init__(self, provider: str, **kwargs) -> None:
        kwargs.setdefault("verify", ssl_context())
        super().__init__(**kwargs)
        self._provider = provider

    async def send(self, request, **kwargs):
        started = time.perf_counter()
        try:
            response = await super().send(request, **kwargs)
        except Exception:
            record_external(self._provider, started, None)
            raise
        record_external(self._provider, started, response)
        return response


class MeteredAsyncClient(_MeteredSend, httpx.AsyncClient):
    """httpx client for a provider with one fixed destination."""

    pass


class MeteredHttpx2Client(_MeteredSend, httpx2.AsyncClient):
    """httpx2 client for a provider with one fixed destination.

    httpcore 1.0.9's pool can hold a slot forever when a request assigned a connection is cancelled;
    httpcore2 drops such connections. Used by clients that cancel sibling reads (`GCSClient`).
    """

    pass


def _outcome(status_code: int) -> str:
    if status_code >= 500:
        return "server_error"
    if status_code >= 400:
        return "client_error"
    return "ok"


def start_trial_failures(causes: list[str]) -> None:
    """Start the counters at 0. A label that first appears at 1 would lose that one increment."""
    for cause in [*causes, "none"]:
        TRIAL_FAILURES.labels(cause)


def count_trial_failure(cause: str | None) -> None:
    TRIAL_FAILURES.labels(cause or "none").inc()


def observe_github_rate_limit(headers: Mapping[str, str]) -> None:
    """Record the remaining quota and reset time from GitHub response headers. Responses without the
    headers are skipped."""
    resource = headers.get("x-ratelimit-resource", "core")
    for header, gauge in (
        ("x-ratelimit-remaining", GITHUB_RATE_LIMIT_REMAINING),
        ("x-ratelimit-reset", GITHUB_RATE_LIMIT_RESET),
    ):
        value = headers.get(header)
        if value is not None and value.isdigit():
            gauge.labels(resource).set(int(value))


def observe_pool(engine: AsyncEngine) -> None:
    """SQLAlchemy pool state. sqlite's pool lacks this method, so nothing is recorded then."""
    pool = engine.pool
    if not hasattr(pool, "checkedout"):
        return
    DB_POOL.labels("checked_out").set(pool.checkedout())
    DB_POOL.labels("idle").set(pool.checkedin())
    # QueuePool.overflow is negative while the pool is not full; only the overflow counts.
    DB_POOL.labels("overflow").set(max(0, pool.overflow()))


async def refresh_gauges(engine: AsyncEngine, session_factory: async_sessionmaker[AsyncSession]):
    """Re-read on every scrape: the DB pool, run counts by status, the oldest queued run, running
    runs' elapsed time, and environment errors of running runs and of runs finished in the last
    hour."""
    observe_pool(engine)

    async with session_factory() as session:
        run_counts = dict(
            (await session.execute(select(Run.status, func.count()).group_by(Run.status))).all()
        )
        for status in RunStatus:
            RUNS.labels(status.value).set(run_counts.get(status, 0))
        now = naive_utcnow()
        oldest_queued = await session.scalar(
            select(func.min(Run.created_at)).where(Run.status == RunStatus.QUEUED)
        )
        RUN_OLDEST_QUEUED_SECONDS.set(_age(now, oldest_queued))

        running = await session.execute(
            select(Run.run_id, Run.agent, Run.started_at, Run.created_at).where(
                Run.status == RunStatus.RUNNING
            )
        )
        # Cleared and refilled every time so finished runs' labels do not linger.
        RUN_RUNNING_SECONDS.clear()
        for run_id, agent, started_at, created_at in running:
            elapsed = (now - (started_at or created_at)).total_seconds()
            RUN_RUNNING_SECONDS.labels(run_id, agent).set(max(0.0, elapsed))

        observe_environment_errors(
            await session.execute(
                select(Run.run_name, Run.run_id, Run.trial_causes).where(
                    Run.trial_causes.is_not(None),
                    (Run.status == RunStatus.RUNNING)
                    | (Run.finished_at >= now - ENVIRONMENT_ERRORS_SHOWN_FOR),
                )
            )
        )


def observe_environment_errors(rows) -> None:
    """environment_error trial counts per run and exception name. Cleared every time so finished
    runs' labels do not linger."""
    RUN_ENVIRONMENT_ERRORS.clear()
    for run_name, run_id, causes in rows:
        for entry in (causes or {}).values():
            if entry.get("cause") == ENVIRONMENT_ERROR:
                exception = entry.get("exception") or "none"
                RUN_ENVIRONMENT_ERRORS.labels(run_name or run_id, exception).inc()


def _age(now, created_at) -> float:
    """0 without a row, meaning nothing is waiting; dashboard thresholds apply only above 0."""
    return 0.0 if created_at is None else max(0.0, (now - created_at).total_seconds())


def metrics_app(state) -> Starlette:
    """An app with only `/metrics`. engine and session_factory come from the main app's state."""

    async def metrics(request: Request) -> Response:
        try:
            await refresh_gauges(state.engine, state.session_factory)
        except Exception:
            # HTTP, log and outbound call metrics still go out when the DB is down; they are how
            # outages are seen. This WARNING itself shows up in studio_log_records_total too.
            logger.warning("could not refresh db-backed gauges", exc_info=True)
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    return Starlette(routes=[Route("/metrics", metrics)])


class MetricsServer:
    """Serves `metrics_app` on a port other than the app's.

    `/metrics` has no authentication, and this port is not in the Service, so only in-cluster
    scrapers reach it by pod IP. uvicorn's `serve()` is not used because it replaces signal handlers
    and would intercept the main server's shutdown.
    """

    def __init__(self, state, port: int) -> None:
        # A Config re-configures the shared uvicorn loggers through log_config, log_level and
        # access_log, so none is passed; access_log=False would also silence the main server's log.
        config = uvicorn.Config(
            metrics_app(state), host="0.0.0.0", port=port, lifespan="off", log_config=None
        )
        self._server = uvicorn.Server(config)
        self._loop: asyncio.Task | None = None

    async def start(self) -> None:
        config = self._server.config
        config.load()
        self._server.lifespan = config.lifespan_class(config)
        await self._server.startup()
        self._loop = asyncio.create_task(self._server.main_loop())

    async def stop(self) -> None:
        """No server when start failed to bind (port in use); nothing to do then."""
        if self._loop is None:
            return
        self._server.should_exit = True
        await self._loop
        await self._server.shutdown()

    @property
    def port(self) -> int:
        """The port actually bound. Read by tests that start on port 0."""
        return self._server.servers[0].sockets[0].getsockname()[1]
