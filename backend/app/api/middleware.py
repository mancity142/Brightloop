"""Request-scoped middleware: request IDs, access logs, timing, DB transaction.

The transaction middleware exists because FastAPI runs ``yield``-dependency
teardown *after* the response is delivered - a commit there would let a
client observe (or act on) an uncommitted write. Owning the session here and
committing before the response is returned makes every successful write
durable before the caller sees it (DECISIONS-021).
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Awaitable, Callable
from contextvars import ContextVar

import structlog
from sqlalchemy.orm import Session
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

from app.core.db import get_session_factory

logger = structlog.get_logger("access")

_request_id_ctx: ContextVar[str] = ContextVar("request_id", default="no-request-id")
_db_session_ctx: ContextVar[Session | None] = ContextVar("db_session", default=None)


def get_request_session() -> Session | None:
    """The per-request session owned by ``DbTransactionMiddleware``."""
    return _db_session_ctx.get()


class DbTransactionMiddleware(BaseHTTPMiddleware):
    """One transaction per request: commit before the response is delivered.

    Successful responses (< 400) commit; error responses roll back, matching
    the previous exception-driven behaviour. The session is closed before
    returning - route handlers always materialize their JSON responses
    before returning, so nothing lazily loads from the closed session.

    After a successful commit, any email rows enqueued by *this request* are
    delivered immediately (Phase 47). Delivery failures never change the
    response: the rows stay pending and the worker retries them.
    """

    async def dispatch(
        self, request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        session = get_session_factory()()
        token = _db_session_ctx.set(session)
        try:
            response = await call_next(request)
        except Exception:
            session.rollback()
            session.close()
            _db_session_ctx.reset(token)
            raise
        try:
            if response.status_code < 400:
                session.commit()
                _drain_request_outbox(session, request)
            else:
                session.rollback()
        finally:
            session.close()
            _db_session_ctx.reset(token)
        return response


def get_request_id() -> str:
    return _request_id_ctx.get()


def _drain_request_outbox(session: Session, request: Request) -> None:
    """Best-effort post-commit delivery of this request's outbox rows."""
    ids = session.info.pop("outbox_ids", [])
    if not ids:
        return
    sender = getattr(request.app.state, "email_sender", None)
    if sender is None:  # pragma: no cover - create_app always installs one
        return
    try:
        from app.services.outbox import drain_outbox

        drain_outbox(session, sender, ids=ids)
    except Exception:
        # A delivery problem must never turn a committed 2xx into a 500:
        # the rows remain pending and the worker retries them.
        session.rollback()
        logger.exception("outbox_post_commit_drain_failed", queued=len(ids))


class RequestContextMiddleware(BaseHTTPMiddleware):
    """Assigns an X-Request-ID, binds it to logs, and logs access with latency."""

    async def dispatch(
        self, request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        request_id = request.headers.get("X-Request-ID") or f"req_{uuid.uuid4().hex[:12]}"
        token = _request_id_ctx.set(request_id)
        structlog.contextvars.bind_contextvars(request_id=request_id)
        start = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception:
            logger.exception(
                "request_failed",
                method=request.method,
                path=request.url.path,
                request_id=request_id,
            )
            raise
        finally:
            structlog.contextvars.unbind_contextvars("request_id")
            _request_id_ctx.reset(token)
        elapsed_ms = round((time.perf_counter() - start) * 1000, 2)
        response.headers["X-Request-ID"] = request_id
        logger.info(
            "request",
            method=request.method,
            path=request.url.path,
            status=response.status_code,
            duration_ms=elapsed_ms,
            request_id=request_id,
        )
        return response


class MetricsMiddleware(BaseHTTPMiddleware):
    """Records per-request counters and latency into the metrics registry.

    Must be the outermost middleware (added last) so timings cover the full
    request. Routes are recorded as path templates, never raw paths, so
    label cardinality stays bounded (see app.core.metrics).
    """

    async def dispatch(
        self, request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        start = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception:
            # Unhandled exceptions become 500s in the error handlers for
            # requests that reach routing; count those that escape even that.
            _observe(request, status=500, start=start)
            raise
        _observe(request, status=response.status_code, start=start)
        return response


def _observe(request: Request, *, status: int, start: float) -> None:
    from app.core.metrics import observe_request

    route_template = _route_template(request)
    observe_request(
        method=request.method,
        route=route_template,
        status=status,
        duration_seconds=time.perf_counter() - start,
    )


def _route_template(request: Request) -> str:
    """The prefix-included path template (e.g. ``/api/v1/invoices/{id}``).

    FastAPI keeps the effective route context (with the mounted prefix) in
    its private scope entry; fall back to the Starlette route and then to
    ``unmatched`` so unknown-version behavior degrades safely.
    """
    fastapi_scope = request.scope.get("fastapi") or {}
    context = fastapi_scope.get("effective_route_context")
    path = getattr(context, "path", None)
    if not path:
        path = getattr(request.scope.get("route"), "path", None)
    return path if path else "unmatched"
