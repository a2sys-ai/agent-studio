import logging
from collections.abc import Sequence
from typing import Any

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

# Registered on Starlette's HTTPException, not FastAPI's. The 404 for a missing route comes from
# Starlette, so handling only FastAPI's would let it out in the default shape.
from starlette.exceptions import HTTPException

from studio.core.logging import SOURCE_LOCATION, current_request_id

logger = logging.getLogger(__name__)

# Internals of an unhandled exception go only to the log; the client gets this sentence.
INTERNAL_ERROR_MESSAGE = "The request could not be processed."

# Mismatched fields go separately in detail; this is only the summary.
VALIDATION_FAILED_MESSAGE = "The request does not match the schema."

# HTTPException carries no code, so it is derived from the status code.
_CODE_BY_STATUS = {
    400: "bad_request",
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    409: "conflict",
    422: "validation_failed",
}


class AppError(Exception):
    """An exception the app raises on purpose, carrying its own status code and code.

    `detail` is given only for refusals the screen draws per item, and is sent as the body's
    `detail`.

    `code` given here replaces the class's code for one refusal, so the screen can pick its own
    text for that sentence from the language files. `params` are the values inside the sentence,
    sent as the body's `params` so that text can show them too.
    """

    status_code = 500
    code = "internal_error"

    def __init__(
        self,
        message: str = "",
        detail: object = None,
        *,
        code: str | None = None,
        params: dict[str, object] | None = None,
    ) -> None:
        super().__init__(message)
        self.detail = detail
        if code is not None:
            self.code = code
        self.params = params


class Unauthorized(AppError):
    status_code = 401
    code = "unauthorized"


class Forbidden(AppError):
    status_code = 403
    code = "forbidden"


class NotFound(AppError):
    status_code = 404
    code = "not_found"


class Conflict(AppError):
    status_code = 409
    code = "conflict"


class ValidationFailed(AppError):
    status_code = 422
    code = "validation_failed"


class Unavailable(AppError):
    status_code = 503
    code = "unavailable"


class BadGateway(AppError):
    """A failure in an external service the server called on the user's behalf (GitHub, etc.).
    The request was not at fault, so this is a 502, not a 4xx."""

    status_code = 502
    code = "bad_gateway"


def _request_id(request: Request) -> str | None:
    # The value the middleware put in the scope wins; the contextvar may already be reset by the
    # time the error handler runs.
    return getattr(request.state, "request_id", None) or current_request_id.get()


def _body(request: Request, code: str, message: str) -> dict[str, str | None]:
    return {"code": code, "message": message, "request_id": _request_id(request)}


def _raise_site(exc: BaseException | None) -> dict[str, object] | None:
    """Where the exception was actually raised, to show where a request was refused without a
    stack trace."""
    frame = exc.__traceback__ if exc is not None else None
    if frame is None:
        return None
    while frame.tb_next is not None:
        frame = frame.tb_next
    return {
        "file": frame.tb_frame.f_code.co_filename,
        "line": frame.tb_lineno,
        "function": frame.tb_frame.f_code.co_name,
    }


def _log_client_error(
    request: Request, code: str, message: str, exc: BaseException | None = None
) -> None:
    """A request the app refused on purpose, logged without a stack trace so 4xx spikes show.

    Starlette HTTPExceptions such as a missing route skip this, so scanner 404s do not bury the log.
    """
    extra: dict[str, object] = {"code": code, "request_id": _request_id(request)}
    # Without it, sourceLocation would point at this function and always show the same line.
    site = _raise_site(exc)
    if site is not None:
        extra[SOURCE_LOCATION] = site

    logger.warning("rejected %s %s: %s", request.method, request.url.path, message, extra=extra)


def _without_input(errors: Sequence[Any]) -> list[dict[str, Any]]:
    """The items without `input`, the value that failed. That value can be a password, or the
    whole body holding one, and the client already has it. loc, msg and type still say which
    field failed and why."""
    return [{key: value for key, value in item.items() if key != "input"} for item in errors]


def register_error_handlers(app: FastAPI) -> None:
    """Fix the response body shape. The frontend's api/client.ts depends on it."""

    @app.exception_handler(AppError)
    async def _app_error(request: Request, exc: AppError) -> JSONResponse:
        _log_client_error(request, exc.code, str(exc), exc)
        content: dict[str, object] = dict(_body(request, exc.code, str(exc)))
        if exc.detail is not None:
            content["detail"] = jsonable_encoder(exc.detail)
        if exc.params is not None:
            content["params"] = jsonable_encoder(exc.params)
        return JSONResponse(status_code=exc.status_code, content=content)

    @app.exception_handler(HTTPException)
    async def _http_error(request: Request, exc: HTTPException) -> JSONResponse:
        code = _CODE_BY_STATUS.get(exc.status_code, "internal_error")
        return JSONResponse(
            status_code=exc.status_code,
            content=_body(request, code, str(exc.detail)),
            headers=exc.headers,
        )

    @app.exception_handler(RequestValidationError)
    async def _request_validation(request: Request, exc: RequestValidationError) -> JSONResponse:
        _log_client_error(request, "validation_failed", VALIDATION_FAILED_MESSAGE, exc)
        return JSONResponse(
            status_code=422,
            # An item's ctx may hold non-JSON values (such as the raised exception), so encode it
            # as FastAPI's default handler does instead of failing with a 500.
            content=_body(request, "validation_failed", VALIDATION_FAILED_MESSAGE)
            | {"detail": jsonable_encoder(_without_input(exc.errors()))},
        )

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception) -> JSONResponse:
        request_id = _request_id(request)
        logger.error(
            "unhandled exception on %s %s",
            request.method,
            request.url.path,
            exc_info=exc,
            extra={"request_id": request_id},
        )
        return JSONResponse(
            status_code=500,
            content={
                "code": "internal_error",
                "message": INTERNAL_ERROR_MESSAGE,
                "request_id": request_id,
            },
        )
