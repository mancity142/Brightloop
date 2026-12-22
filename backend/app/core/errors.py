"""One consistent error response format for every endpoint.

Success shape (normal JSON) is untouched; every failure is:

    {
      "error": {
        "code": "validation_error",        # stable machine-readable code
        "message": "human readable",       # safe to display
        "details": { ... } | null,         # field-level problems, etc.
        "request_id": "req_..."            # echoed from middleware
      }
    }

Application code raises subclasses of :class:`AppError`; the FastAPI handlers
below convert those and every unhandled exception into this shape.
"""

from __future__ import annotations

import structlog
from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api.middleware import get_request_id

logger = structlog.get_logger(__name__)


class AppError(Exception):
    """Base class for expected, handled errors."""

    code = "app_error"
    status_code = status.HTTP_400_BAD_REQUEST

    def __init__(self, message: str, *, details: dict | None = None,
                 status_code: int | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details
        if status_code is not None:
            self.status_code = status_code


class ValidationError(AppError):
    code = "validation_error"


class NotFoundError(AppError):
    code = "not_found"
    status_code = status.HTTP_404_NOT_FOUND


class PermissionDeniedError(AppError):
    code = "permission_denied"
    status_code = status.HTTP_403_FORBIDDEN


class AuthenticationError(AppError):
    code = "authentication_error"
    status_code = status.HTTP_401_UNAUTHORIZED


class ConflictError(AppError):
    code = "conflict"
    status_code = status.HTTP_409_CONFLICT


class RateLimitError(AppError):
    code = "rate_limited"
    status_code = status.HTTP_429_TOO_MANY_REQUESTS


class UnprocessableError(AppError):
    """Semantically rejected (e.g. illegal state-machine transition)."""
    code = "unprocessable"
    status_code = status.HTTP_422_UNPROCESSABLE_CONTENT


class GatewayError(AppError):
    """Upstream payment-gateway failure (network, rejection, outage)."""
    code = "gateway_error"
    status_code = status.HTTP_502_BAD_GATEWAY


class ServiceUnavailableError(AppError):
    """A capability is deliberately disabled because it is not configured."""
    code = "service_unavailable"
    status_code = status.HTTP_503_SERVICE_UNAVAILABLE


def _error_body(code: str, message: str, details: dict | None) -> dict:
    return {
        "error": {
            "code": code,
            "message": message,
            "details": details,
            "request_id": get_request_id(),
        }
    }


def _jsonable(value: object) -> object:
    """Make a validation-error detail JSON-serializable.

    FastAPI's ``RequestValidationError`` embeds the offending ``input`` in
    its errors - for an unparsed body that is the raw ``bytes``. Passing it
    to ``json.dumps`` raised ``TypeError`` inside the error *handler* and
    turned a client mistake (missing Content-Type, malformed JSON) into a
    500. Bytes are replaced by their lossless repr instead.
    """
    if isinstance(value, bytes):
        return repr(value)
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    return repr(value)


def register_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def handle_app_error(_: Request, exc: AppError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content=_error_body(exc.code, exc.message, exc.details),
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content=_error_body(
                "validation_error",
                "Request body or parameters failed validation.",
                {"errors": _jsonable(exc.errors())},
            ),
        )

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_exception(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = {
            404: "not_found",
            401: "authentication_error",
            403: "permission_denied",
            429: "rate_limited",
        }.get(exc.status_code, "http_error")
        return JSONResponse(
            status_code=exc.status_code,
            content=_error_body(code, str(exc.detail), None),
        )

    @app.exception_handler(Exception)
    async def handle_unexpected(_: Request, exc: Exception) -> JSONResponse:
        logger.exception("unhandled_exception", error=str(exc))
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content=_error_body(
                "internal_error",
                "An unexpected error occurred. Quote the request_id in your report.",
                None,
            ),
        )
