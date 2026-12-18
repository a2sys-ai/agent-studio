import io
import json
import logging

import pytest
from fastapi.testclient import TestClient

from studio.core.logging import JsonFormatter, current_request_id
from studio.main import create_app

HEADER = "X-Request-Id"


@pytest.fixture
def logged_lines():
    """Capture logs emitted inside a request as JSON from the real formatter."""
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())

    logger = logging.getLogger("studio.test")
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    try:
        yield lambda: [json.loads(line) for line in stream.getvalue().splitlines() if line]
    finally:
        logger.removeHandler(handler)


def _app_that_logs():
    app = create_app()

    @app.get("/_probe", include_in_schema=False)
    def probe() -> dict[str, str | None]:
        logging.getLogger("studio.test").info("log line from inside the request")
        return {"seen": current_request_id.get()}

    return app


def test_response_carries_a_request_id():
    with TestClient(_app_that_logs()) as client:
        response = client.get("/_probe")

    assert response.headers[HEADER]
    assert response.json()["seen"] == response.headers[HEADER]


def test_incoming_request_id_is_inherited():
    with TestClient(_app_that_logs()) as client:
        response = client.get("/_probe", headers={HEADER: "given-42"})

    assert response.headers[HEADER] == "given-42"
    assert response.json()["seen"] == "given-42"


def test_each_request_gets_its_own_id():
    with TestClient(_app_that_logs()) as client:
        first = client.get("/_probe").headers[HEADER]
        second = client.get("/_probe").headers[HEADER]

    assert first != second


def test_logs_inside_the_request_carry_the_same_id(logged_lines):
    with TestClient(_app_that_logs()) as client:
        response = client.get("/_probe", headers={HEADER: "traced-7"})

    lines = logged_lines()
    assert lines, "no log line was captured from inside the request"
    assert all(line["request_id"] == "traced-7" for line in lines)
    assert response.headers[HEADER] == "traced-7"


def test_request_id_does_not_leak_after_the_request():
    with TestClient(_app_that_logs()) as client:
        client.get("/_probe")

    assert current_request_id.get() is None
