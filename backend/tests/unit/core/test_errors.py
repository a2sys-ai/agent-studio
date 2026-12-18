import io
import json
import logging

import pytest
from fastapi.testclient import TestClient

from studio.core.errors import Conflict, NotFound, ValidationFailed
from studio.core.logging import SOURCE_LOCATION, JsonFormatter
from studio.main import create_app

HEADER = "X-Request-Id"


def _app_that_raises(exc: Exception):
    app = create_app()

    @app.get("/_boom", include_in_schema=False)
    def boom() -> None:
        raise exc

    return app


@pytest.mark.parametrize(
    ("exc", "status", "code"),
    [
        (NotFound("run not found"), 404, "not_found"),
        (Conflict("run already exists"), 409, "conflict"),
        (ValidationFailed("limit out of range"), 422, "validation_failed"),
    ],
)
def test_app_errors_use_one_body_shape(exc, status, code):
    with TestClient(_app_that_raises(exc)) as client:
        response = client.get("/_boom", headers={HEADER: "err-1"})

    assert response.status_code == status
    assert response.json() == {
        "code": code,
        "message": str(exc),
        "request_id": "err-1",
    }


def test_app_error_detail_rides_along_in_the_body():
    exc = Conflict("some refused", [{"id": 1, "reason": "taken"}])
    with TestClient(_app_that_raises(exc)) as client:
        response = client.get("/_boom", headers={HEADER: "err-2"})

    assert response.json() == {
        "code": "conflict",
        "message": "some refused",
        "request_id": "err-2",
        "detail": [{"id": 1, "reason": "taken"}],
    }


def test_an_app_error_can_name_its_own_code_and_send_the_values_in_its_sentence():
    exc = ValidationFailed(
        "This commit is not on the branch this agent is locked to: main",
        code="commit_off_branch",
        params={"branch": "main"},
    )
    with TestClient(_app_that_raises(exc)) as client:
        response = client.get("/_boom", headers={HEADER: "err-3"})

    assert response.status_code == 422
    assert response.json() == {
        "code": "commit_off_branch",
        "message": "This commit is not on the branch this agent is locked to: main",
        "request_id": "err-3",
        "params": {"branch": "main"},
    }


def test_a_code_given_to_one_error_does_not_change_its_class():
    ValidationFailed("one refusal", code="commit_off_branch")

    assert ValidationFailed("another refusal").code == "validation_failed"


def test_unhandled_exception_becomes_a_500_in_the_same_shape():
    app = _app_that_raises(RuntimeError("something unexpected"))

    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get("/_boom", headers={HEADER: "err-2"})

    assert response.status_code == 500
    body = response.json()
    assert body["code"] == "internal_error"
    assert body["request_id"] == "err-2"
    # Internal details must not leak to the client.
    assert "something unexpected" not in body["message"]


def _captured_error_logs(app, **request_kwargs):
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    logger = logging.getLogger("studio.core.errors")
    logger.addHandler(handler)
    try:
        with TestClient(app, raise_server_exceptions=False) as client:
            client.get("/_boom", **request_kwargs)
    finally:
        logger.removeHandler(handler)
    return [json.loads(line) for line in stream.getvalue().splitlines() if line]


def test_app_error_leaves_one_warning_line_without_a_stack_trace():
    """Visible when 4xx spikes, but a normal flow, so no stack trace."""
    app = _app_that_raises(NotFound("run not found"))

    lines = _captured_error_logs(app, headers={HEADER: "warn-1"})

    assert len(lines) == 1
    assert lines[0]["severity"] == "WARNING"
    assert lines[0]["code"] == "not_found"
    assert lines[0]["request_id"] == "warn-1"
    assert "stack_trace" not in lines[0]
    assert "/_boom" in lines[0]["message"]
    # Useful only if it points at the raise site, not the logging helper.
    assert lines[0][SOURCE_LOCATION]["file"].endswith("test_errors.py")
    assert lines[0][SOURCE_LOCATION]["function"] == "boom"


def test_missing_route_is_not_logged():
    """Logging every 404 that scanners probe would bury the log."""
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    logger = logging.getLogger("studio.core.errors")
    logger.addHandler(handler)
    try:
        with TestClient(create_app()) as client:
            client.get("/api/no-such-route")
    finally:
        logger.removeHandler(handler)

    assert stream.getvalue() == ""


def test_unhandled_exception_is_logged_with_a_stack_trace():
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    logger = logging.getLogger("studio.core.errors")
    logger.addHandler(handler)
    try:
        app = _app_that_raises(RuntimeError("something unexpected"))
        with TestClient(app, raise_server_exceptions=False) as client:
            client.get("/_boom", headers={HEADER: "err-4"})
    finally:
        logger.removeHandler(handler)

    lines = [json.loads(line) for line in stream.getvalue().splitlines() if line]
    errors = [line for line in lines if line["severity"] == "ERROR"]
    assert errors, "no ERROR log line was emitted"
    assert "RuntimeError: something unexpected" in errors[0]["stack_trace"]
    assert errors[0]["request_id"] == "err-4"


def test_http_exception_also_uses_the_shape():
    """Errors FastAPI raises itself, like an unknown route's 404, keep the same shape."""
    with TestClient(create_app()) as client:
        response = client.get("/api/no-such-route", headers={HEADER: "err-3"})

    assert response.status_code == 404
    assert response.json() == {
        "code": "not_found",
        "message": "Not Found",
        "request_id": "err-3",
    }
