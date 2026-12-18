import logging

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from prometheus_client import REGISTRY

from studio.core.logging import configure_logging
from studio.core.metrics import (
    MeteredAsyncClient,
    MetricsMiddleware,
    MetricsServer,
    observe_pool,
    ssl_context,
)
from studio.database.base import build_engine
from studio.providers.github import GitHubClient
from studio.providers.llm.openai_compatible import LlmClient


def sample(name: str, **labels) -> float | None:
    return REGISTRY.get_sample_value(name, labels)


def count_of(provider: str, outcome: str) -> float:
    return sample("studio_external_request_seconds_count", provider=provider, outcome=outcome) or 0


async def test_metered_client_records_outcome_by_status_class():
    def respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(int(request.url.path.strip("/")))

    before = {k: count_of("probe", k) for k in ("ok", "client_error", "server_error")}
    async with MeteredAsyncClient("probe", transport=httpx.MockTransport(respond)) as http:
        await http.get("http://x/200")
        await http.get("http://x/404")
        await http.get("http://x/503")

    assert count_of("probe", "ok") == before["ok"] + 1
    assert count_of("probe", "client_error") == before["client_error"] + 1
    assert count_of("probe", "server_error") == before["server_error"] + 1


async def test_metered_client_records_exceptions_and_reraises():
    def explode(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom", request=request)

    before = count_of("probe-x", "exception")
    async with MeteredAsyncClient("probe-x", transport=httpx.MockTransport(explode)) as http:
        with pytest.raises(httpx.ConnectError):
            await http.get("http://x/")

    assert count_of("probe-x", "exception") == before + 1


class _BrokenBody(httpx.AsyncByteStream):
    async def __aiter__(self):
        yield b"partial"
        raise httpx.ReadError("connection reset while reading body")


async def test_metered_client_counts_a_body_read_failure_as_exception():
    def respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=_BrokenBody())

    before_ok = count_of("probe-body", "ok")
    before_exc = count_of("probe-body", "exception")
    async with MeteredAsyncClient("probe-body", transport=httpx.MockTransport(respond)) as http:
        with pytest.raises(httpx.ReadError):
            await http.get("http://x/")

    assert count_of("probe-body", "ok") == before_ok
    assert count_of("probe-body", "exception") == before_exc + 1


async def test_github_client_publishes_rate_limit_headers():
    def respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json=[{"name": "main"}],
            headers={"x-ratelimit-remaining": "4321", "x-ratelimit-reset": "1700000000"},
        )

    async with GitHubClient(token=None, transport=httpx.MockTransport(respond)) as github:
        await github.list_branches("org/repo")

    assert sample("studio_github_rate_limit_remaining", resource="core") == 4321
    assert sample("studio_github_rate_limit_reset_timestamp_seconds", resource="core") == 1700000000


def test_middleware_labels_requests_by_route_template():
    app = FastAPI()
    app.add_middleware(MetricsMiddleware)

    @app.get("/items/{item_id}")
    def item(item_id: int) -> dict[str, int]:
        return {"id": item_id}

    mounted = FastAPI()

    @mounted.get("/{name}")
    def mounted_item(name: str) -> dict[str, str]:
        return {"name": name}

    app.mount("/mounted", mounted)

    def requests(route: str, status: str) -> float:
        return sample("studio_http_requests_total", method="GET", route=route, status=status) or 0

    before_items = requests("/items/{item_id}", "200")
    before_unmatched = requests("unmatched", "404")
    before_mounted = requests("/mounted", "200")
    client = TestClient(app)
    client.get("/items/7")
    client.get("/items/8")
    client.get("/nowhere")
    client.get("/mounted/x")
    client.request("BREW", "/items/9")

    assert requests("/items/{item_id}", "200") == before_items + 2
    assert requests("unmatched", "404") == before_unmatched + 1
    assert requests("/mounted", "200") == before_mounted + 1
    # Unknown methods fold into other, so unauthenticated requests cannot add time series.
    assert requests("/items/{item_id}", "405") == 0
    assert (
        sample("studio_http_requests_total", method="other", route="/items/{item_id}", status="405")
        >= 1
    )
    assert (
        sample("studio_http_request_duration_seconds_count", method="GET", route="/items/{item_id}")
        >= 2
    )


def test_middleware_labels_the_docs_routes_by_their_path():
    """/docs and /openapi.json are starlette Routes and leave no scope["route"]. If they fell into
    unmatched, unmatched could no longer serve as the 404 signal."""
    app = FastAPI()
    app.add_middleware(MetricsMiddleware)

    def requests(route: str, status: str) -> float:
        return sample("studio_http_requests_total", method="GET", route=route, status=status) or 0

    before_docs = requests("/docs", "200")
    before_openapi = requests("/openapi.json", "200")
    client = TestClient(app)
    client.get("/docs")
    client.get("/openapi.json")

    assert requests("/docs", "200") == before_docs + 1
    assert requests("/openapi.json", "200") == before_openapi + 1


async def test_pool_gauges_read_the_queue_pool_without_connecting():
    engine = build_engine("postgresql+asyncpg://u:p@127.0.0.1:1/db", pool_size=2, max_overflow=3)
    try:
        observe_pool(engine)
    finally:
        await engine.dispose()

    assert sample("studio_db_pool_connections", state="checked_out") == 0
    assert sample("studio_db_pool_connections", state="idle") == 0
    assert sample("studio_db_pool_connections", state="overflow") == 0


def test_configure_logging_counts_warnings_and_errors_only():
    configure_logging("INFO")
    before_error = sample("studio_log_records_total", level="ERROR") or 0
    before_warning = sample("studio_log_records_total", level="WARNING") or 0

    log = logging.getLogger("metrics-test")
    log.info("quiet")
    log.warning("loud")
    log.error("louder")
    try:
        raise RuntimeError("swallowed")
    except RuntimeError:
        log.exception("background loop failed")

    assert sample("studio_log_records_total", level="WARNING") == before_warning + 1
    assert sample("studio_log_records_total", level="ERROR") == before_error + 2
    assert sample("studio_log_records_total", level="INFO") is None


async def test_llm_client_folds_user_defined_providers_into_custom():
    def respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"id": "m"}]})

    before = count_of("custom", "ok")
    async with LlmClient(transport=httpx.MockTransport(respond)) as llm:
        await llm.list_models("my-gateway", "key", base_url="http://gw.internal/v1")

    assert count_of("custom", "ok") == before + 1
    assert count_of("my-gateway", "ok") == 0


def test_metrics_server_leaves_the_app_logging_alone():
    configure_logging("INFO")
    root_handlers = list(logging.getLogger().handlers)

    MetricsServer(state=None, port=0)

    assert logging.getLogger().handlers == root_handlers
    for name in ("uvicorn.error", "uvicorn.access"):
        # A raised level would drop the server's INFO access logs, and broken propagation would
        # bypass the JSON format and LogRecordCounter.
        assert logging.getLogger(name).level == logging.NOTSET
        assert logging.getLogger(name).propagate is True
        assert logging.getLogger(name).handlers == []
        assert logging.getLogger(name).filters == []


async def test_metrics_server_stop_is_safe_when_start_failed_on_a_busy_port(unused_tcp_port):
    import socket

    taken = socket.socket()
    taken.bind(("0.0.0.0", unused_tcp_port))
    taken.listen()
    try:
        server = MetricsServer(state=None, port=unused_tcp_port)
        with pytest.raises(SystemExit):
            await server.start()
        await server.stop()
    finally:
        taken.close()


async def test_llm_client_records_the_provider_of_each_call():
    def respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"id": "m"}]})

    before = count_of("openai", "ok")
    async with LlmClient(transport=httpx.MockTransport(respond)) as llm:
        await llm.list_models("openai", "key")

    assert count_of("openai", "ok") == before + 1


def test_provider_clients_hand_httpx_one_shared_tls_context(monkeypatch):
    handed = []
    init = httpx.AsyncClient.__init__

    def recording_init(self, *args, **kwargs):
        handed.append(kwargs.get("verify"))
        init(self, *args, **kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "__init__", recording_init)
    MeteredAsyncClient("a")
    MeteredAsyncClient("b")
    LlmClient()

    assert len(handed) == 3
    assert all(v is ssl_context() for v in handed)
