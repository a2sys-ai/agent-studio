import json
import logging

from studio.core.logging import SOURCE_LOCATION, JsonFormatter, current_request_id


def _format(record: logging.LogRecord) -> dict:
    return json.loads(JsonFormatter().format(record))


def _record(level: int = logging.INFO, msg: str = "hello") -> logging.LogRecord:
    return logging.LogRecord("studio", level, __file__, 42, msg, None, None, func="do_something")


def test_source_location_is_attached():
    """Lines without an exception still need their origin; Cloud Logging renders this key."""
    location = _format(_record())[SOURCE_LOCATION]

    assert location["file"].endswith("test_logging.py")
    assert location["line"] == 42
    assert location["function"] == "do_something"


def test_app_startup_puts_json_on_the_root_logger():
    from fastapi.testclient import TestClient

    from studio.main import create_app

    before = logging.getLogger().handlers[:]
    try:
        with TestClient(create_app()):
            formatters = [type(h.formatter) for h in logging.getLogger().handlers]
        assert JsonFormatter in formatters
    finally:
        logging.getLogger().handlers = before


def test_record_is_one_json_line():
    formatted = JsonFormatter().format(_record())

    assert "\n" not in formatted
    assert json.loads(formatted)["message"] == "hello"


def test_severity_is_what_cloud_logging_reads():
    """Cloud Logging reads severity, not level, so WARNING must stay WARNING."""
    assert _format(_record(logging.WARNING))["severity"] == "WARNING"
    assert _format(_record(logging.ERROR))["severity"] == "ERROR"


def test_level_carries_the_same_name_as_severity():
    """Log-based error metrics count jsonPayload.level, not severity, so the two must agree."""
    assert _format(_record(logging.ERROR))["level"] == "ERROR"
    assert _format(_record(logging.CRITICAL))["level"] == "CRITICAL"
    assert _format(_record(logging.INFO))["level"] == "INFO"


def test_request_id_is_attached_when_one_is_in_scope():
    token = current_request_id.set("abc-123")
    try:
        assert _format(_record())["request_id"] == "abc-123"
    finally:
        current_request_id.reset(token)


def test_request_id_is_omitted_outside_a_request():
    assert "request_id" not in _format(_record())


def test_exception_lands_in_the_log_as_a_stack_trace():
    try:
        raise RuntimeError("boom")
    except RuntimeError:
        record = _record(logging.ERROR)
        import sys

        record.exc_info = sys.exc_info()

    formatted = _format(record)

    assert "RuntimeError: boom" in formatted["stack_trace"]
    assert "\n" not in json.dumps(formatted)
