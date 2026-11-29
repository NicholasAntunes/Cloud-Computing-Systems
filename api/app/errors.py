"""API errors and the exception handlers that turn them into responses.

Every error response has the body of docs/API.md "Errors"::

    {"error": {"code": "NOT_FOUND", "message": "...", "details": null}}

``message`` is always written here or by the code that raises ``ApiError``, never
taken from an exception: internal details (storage, database, stack traces) only
go to the log.

Every handler also writes the LogBook's failure entry (docs/API.md "Who writes
what"): when the route declared ``logged(Action.X)`` and the user is known
(``request.state.user``), with ``details={"error": code}``. So no route can
forget its failure entry, and a ``401`` before the user is known writes nothing.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app import storage
from app.logbook import log_failure, logged_action

logger = logging.getLogger(__name__)


class ApiError(Exception):
    """An error with its HTTP status and API.md error code, e.g.
    ``ApiError(404, "NOT_FOUND", "File not found.")``.

    ``message`` is shown to users. ``details`` is only used by ``VALIDATION_ERROR``.
    """

    def __init__(
        self, status: int, code: str, message: str, details: list[dict[str, str]] | None = None
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.details = details


def error_response(
    status: int,
    code: str,
    message: str,
    details: list[dict[str, str]] | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    """A response with the API.md error body."""
    body = {"error": {"code": code, "message": message, "details": details}}
    return JSONResponse(body, status_code=status, headers=headers)


# request.state attribute set by ``mark_success_logged``.
_SUCCESS_LOGGED = "log_success_committed"


def mark_success_logged(request: Request) -> None:
    """Tell the error handlers that this request's success entry is committed.

    For a route that keeps working after its commit: the download, which streams
    from Blob Storage afterwards. An error from then on (storage failing half-way)
    adds no failure entry, because the request already has its one entry
    (docs/API.md "LogEntry": a ``DOWNLOAD`` is recorded when it starts).
    """
    setattr(request.state, _SUCCESS_LOGGED, True)


async def _log_failure(request: Request, code: str) -> None:
    """Write the LogBook failure entry for ``code`` if this request needs one.

    Only for a route with ``logged(Action.X)``, once ``current_user`` has set
    ``request.state.user``, and not after ``mark_success_logged``. ``file_id`` is
    the path's ID if it is a valid UUID, even for a file that doesn't exist, so
    ID guessing is recorded. Never raises (``log_failure`` doesn't).
    """
    action = logged_action(request)
    user = getattr(request.state, "user", None)
    if action is None or user is None or getattr(request.state, _SUCCESS_LOGGED, False):
        return
    await log_failure(request, action, code, user=user, file_id=_path_file_id(request))


def _path_file_id(request: Request) -> uuid.UUID | None:
    """The ``file_id`` path parameter as a UUID, or ``None`` if missing or malformed."""
    value = request.path_params.get("file_id")
    if not isinstance(value, str):
        return None
    try:
        return uuid.UUID(value)
    except ValueError:
        return None


async def _failure(
    request: Request,
    status: int,
    code: str,
    message: str,
    details: list[dict[str, str]] | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    """``error_response`` after the LogBook failure entry: what every handler returns."""
    await _log_failure(request, code)
    return error_response(status, code, message, details, headers)


# Errors raised by FastAPI/Starlette themselves (routing, request parsing).
_HTTP_ERRORS = {
    400: ("VALIDATION_ERROR", "The request could not be read."),
    404: ("NOT_FOUND", "Not found."),
    405: ("METHOD_NOT_ALLOWED", "This method is not allowed here."),
}

# Where the request part sits in a validation error location: ("query", "limit").
_LOCATIONS = {"path", "query", "header", "cookie", "body"}


async def _api_error(request: Request, exc: ApiError) -> JSONResponse:
    return await _failure(request, exc.status, exc.code, exc.message, exc.details)


async def _validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    errors = exc.errors()
    # A path that doesn't parse (e.g. /api/files/not-a-uuid) names nothing that
    # exists: 404 like an unknown ID (docs/API.md), not 400.
    if any(err["loc"] and err["loc"][0] == "path" for err in errors):
        code, message = _HTTP_ERRORS[404]
        return await _failure(request, 404, code, message)
    details = []
    for err in errors:
        loc = list(err["loc"])
        if len(loc) > 1 and loc[0] in _LOCATIONS:
            loc = loc[1:]
        details.append({"field": ".".join(str(part) for part in loc), "message": err["msg"]})
    return await _failure(
        request, 400, "VALIDATION_ERROR", "Some input is missing or invalid.", details
    )


async def _http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    if exc.status_code not in _HTTP_ERRORS:
        # Our own code raises ApiError, so this is a bug: answer like any other one.
        logger.error("Unmapped HTTPException %s on %s", exc.status_code, request.url.path)
        return await _failure(request, 500, "INTERNAL_ERROR", "Something went wrong.")
    code, message = _HTTP_ERRORS[exc.status_code]
    details = None
    if code == "VALIDATION_ERROR":
        details = [{"field": "body", "message": message}]
    # Keep headers such as Allow (405).
    return await _failure(request, exc.status_code, code, message, details, headers=exc.headers)


async def _file_too_large(request: Request, exc: storage.FileTooLarge) -> JSONResponse:
    limit = request.app.state.settings.max_upload_mb
    return await _failure(
        request, 413, "FILE_TOO_LARGE", f"The file is larger than the {limit} MB limit."
    )


async def _blob_not_found(request: Request, exc: storage.BlobNotFound) -> JSONResponse:
    # The database pointed to a blob that isn't there: worth a look in the log.
    logger.warning("Blob not found on %s: %s", request.url.path, exc)
    return await _failure(request, 404, "NOT_FOUND", "Not found.")


async def _storage_error(request: Request, exc: storage.StorageError) -> JSONResponse:
    logger.error("Storage error on %s", request.url.path, exc_info=exc)
    return await _failure(
        request, 503, "STORAGE_UNAVAILABLE", "File storage is unavailable. Please try again later."
    )


async def _unexpected_error(request: Request, exc: Exception) -> JSONResponse:
    logger.error("Unhandled error on %s %s", request.method, request.url.path, exc_info=exc)
    return await _failure(request, 500, "INTERNAL_ERROR", "Something went wrong.")


def install_error_handlers(app: FastAPI) -> None:
    """Register every handler above on ``app``.

    Starlette picks the handler of the most specific class, so ``FileTooLarge``
    and ``BlobNotFound`` win over ``StorageError``. The ``Exception`` handler runs
    outermost; Starlette re-raises afterwards, so the server logs it as well.
    """
    handlers: dict[type[Exception], Any] = {
        ApiError: _api_error,
        RequestValidationError: _validation_error,
        StarletteHTTPException: _http_error,
        storage.FileTooLarge: _file_too_large,
        storage.BlobNotFound: _blob_not_found,
        storage.StorageError: _storage_error,
        Exception: _unexpected_error,
    }
    for exc_class, handler in handlers.items():
        app.add_exception_handler(exc_class, handler)
