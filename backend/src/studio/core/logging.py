import json
import logging
import sys
from contextvars import ContextVar
from uuid import uuid4

from studio.core.metrics import LogRecordCounter

REQUEST_ID_HEADER = "x-request-id"

# Cloud Logging recognizes this key and shows the file and line in the console. Any other name
# stays a plain payload field.
SOURCE_LOCATION = "logging.googleapis.com/sourceLocation"

# The same value goes on every log line of one request. The middleware sets it, the formatter reads
# it.
current_request_id: ContextVar[str | None] = ContextVar("current_request_id", default=None)

# Severity names Cloud Logging reads.
_SEVERITY = {
    logging.DEBUG: "DEBUG",
    logging.INFO: "INFO",
    logging.WARNING: "WARNING",
    logging.ERROR: "ERROR",
    logging.CRITICAL: "CRITICAL",
}

# Attributes every LogRecord has. Anything else is treated as extra.
_BUILTIN_ATTRS = frozenset(logging.LogRecord("", 0, "", 0, "", None, None).__dict__) | {
    "message",
    "asctime",
    "taskName",
}


class JsonFormatter(logging.Formatter):
    """One stdout JSON line per log entry, parsed by Cloud Logging as is."""

    def format(self, record: logging.LogRecord) -> str:
        severity = _SEVERITY.get(record.levelno, record.levelname)
        payload: dict[str, object] = {
            "severity": severity,
            "level": severity,
            "message": record.getMessage(),
            "logger": record.name,
            # Record where a line came from even without an exception; the logger name alone
            # does not say where in the module.
            SOURCE_LOCATION: {
                "file": record.pathname,
                "line": record.lineno,
                "function": record.funcName,
            },
        }

        request_id = current_request_id.get()
        if request_id is not None:
            payload["request_id"] = request_id

        if record.exc_info:
            # Newlines are escaped inside the JSON string, so the one-line rule holds.
            payload["stack_trace"] = self.formatException(record.exc_info)

        payload.update(
            {key: value for key, value in record.__dict__.items() if key not in _BUILTIN_ATTRS}
        )
        return json.dumps(payload, ensure_ascii=False, default=str)


class RequestIdMiddleware:
    """Sets a request_id per request and returns it in a response header.

    Written as plain ASGI rather than BaseHTTPMiddleware, which runs downstream in a separate task
    and so relies on how contextvars propagate. Here it is the same task.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        incoming = dict(scope["headers"]).get(REQUEST_ID_HEADER.encode())
        request_id = incoming.decode() if incoming else str(uuid4())
        # The contextvar is for logs. Error handlers run inside ServerErrorMiddleware, after this
        # middleware resets the contextvar, so the id also goes in the scope.
        scope.setdefault("state", {})["request_id"] = request_id
        token = current_request_id.set(request_id)

        async def send_with_header(message):
            if message["type"] == "http.response.start":
                headers = message.setdefault("headers", [])
                headers.append((REQUEST_ID_HEADER.encode(), request_id.encode()))
            await send(message)

        try:
            await self.app(scope, receive, send_with_header)
        finally:
            current_request_id.reset(token)


def configure_logging(level: str = "INFO") -> None:
    """Give the root and uvicorn loggers the same format."""
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())

    root = logging.getLogger()
    root.handlers = [handler, LogRecordCounter()]
    root.setLevel(level)

    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        logger = logging.getLogger(name)
        logger.handlers = []
        logger.propagate = True
