"""Request-scoped middleware: request IDs, access logs, timing, DB transaction.

The transaction middleware exists because FastAPI runs ``yield``-dependency
teardown *after* the response is delivered - a commit there would let a
client observe (or act on) an uncommitted write. Owning the session here and
committing before the response is returned makes every successful write
durable before the caller sees it (DECISIONS-021).

Phase 56 adds two orthogonal concerns to the same boundary:

- **Idempotency**: a validated ``Idempotency-Key`` on a mutating API request
  claims a row in the request's own transaction. A completed replay returns
  the stored response without executing the handler; the key commits with
  the business change, so a failed request leaves no key behind.
- **Clock**: the app's injectable clock is bound for the request, so
  services calling ``app.core.clock.utcnow`` see the same "now" in the
  handler, the transaction and the idempotency record.
"""

from __future__ import annotations

import hashlib
import time
import uuid
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from dataclasses import dataclass
from urllib.parse import urlsplit

import jwt
import structlog
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from app.core.clock import bind_clock, current_clock, reset_clock, utcnow
from app.core.config import get_settings
from app.core.db import get_session_factory
from app.models.idempotency import IdempotencyKey
from app.services.audit_context import (
    SOURCE_API,
    SOURCE_WEBHOOK,
    set_audit_context,
)

logger = structlog.get_logger("access")

_request_id_ctx: ContextVar[str] = ContextVar("request_id", default="no-request-id")
_db_session_ctx: ContextVar[Session | None] = ContextVar("db_session", default=None)

_IDEMPOTENT_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_IDEMPOTENCY_MAX_KEY = 255
_IDEMPOTENCY_MAX_RESPONSE_BYTES = 2 * 1024 * 1024
_IDEMPOTENCY_EXCLUDED_PREFIXES = ("/api/v1/auth/",)


def get_request_session() -> Session | None:
    """The per-request session owned by ``DbTransactionMiddleware``."""
    return _db_session_ctx.get()


@dataclass(frozen=True)
class _IdempotencyClaim:
    row_id: uuid.UUID
    key: str


def _request_hash(request: Request, body: bytes) -> str:
    query = request.url.query or ""
    material = (
        request.method
        + "\n"
        + request.url.path
        + "?"
        + query
        + "\n"
    ).encode() + body
    return hashlib.sha256(material).hexdigest()


def _wants_idempotency(request: Request) -> bool:
    if request.method not in _IDEMPOTENT_METHODS:
        return False
    path = request.url.path
    if not path.startswith("/api/v1/"):
        return False  # gateway webhooks are outside /api/v1 and signature-authenticated
    if path.rstrip("/") == "/api/v1/metrics":
        return False
    return not any(path.startswith(prefix) for prefix in _IDEMPOTENCY_EXCLUDED_PREFIXES)


def _idempotency_scope(request: Request) -> str | None:
    """The authenticated user id, or ``None`` when the request is not authenticated.

    The signature is verified here (not merely decoded) and the token is
    revocation-checked: replaying a cached response must never be a way to
    bypass logout or a forged cookie. Anonymous requests skip idempotency
    entirely - every mutating API route is authenticated.
    """
    token = request.cookies.get(get_settings().cookie_name)
    if not token:
        return None
    # Imported here, not at module scope: ``app.core.errors`` imports this
    # module for request ids, and ``app.core.security`` imports the errors
    # module, so a top-level import would close a cycle.
    from app.core.security import decode_access_token
    from app.core.session_revocation import get_revocation_store

    try:
        payload = decode_access_token(token)
    except jwt.PyJWTError:
        return None
    if payload.get("type") != "access":
        return None
    subject = payload.get("sub")
    if not subject:
        return None
    try:
        user_id = uuid.UUID(str(subject))
    except ValueError:
        return None
    iat = payload.get("iat")
    issued_at = float(iat) if isinstance(iat, (int, float)) else 0.0
    jti = str(payload.get("jti") or "") or None
    if get_revocation_store().is_revoked(
        jti=jti, user_id=str(user_id), issued_at=issued_at
    ):
        return None
    return str(user_id)


def _error_response(
    status_code: int, *, code: str, message: str, details: dict | None = None
) -> Response:
    import json

    body = {
        "error": {
            "code": code,
            "message": message,
            "details": details,
            "request_id": get_request_id(),
        }
    }
    return Response(
        content=json.dumps(body),
        status_code=status_code,
        media_type="application/json",
    )


def _replay_response(row: IdempotencyKey) -> Response:
    headers = {"Idempotency-Replayed": "true"}
    body = (row.response_body or "").encode()
    if row.response_body is None:
        headers["Idempotency-Body-Omitted"] = "true"
    return Response(
        content=body,
        status_code=row.response_status or 200,
        headers=headers,
        media_type=row.response_content_type,
    )


class CsrfMiddleware(BaseHTTPMiddleware):
    """Origin/Referer check for cookie-authenticated unsafe requests.

    Session cookies are ``SameSite=Lax``, which already blocks most
    cross-site form posts, but a browser that sends a cookie on a cross-site
    ``POST`` (or a user agent that ignores SameSite) must not be able to make
    a state change. Unsafe requests that carry the session cookie are accepted
    only when their ``Origin``/``Referer`` matches an allowed frontend origin
    or the request's own host.

    Sprint 4 hardening: a cookie-authenticated unsafe request with **neither**
    ``Origin`` nor ``Referer`` is rejected. Modern browsers always send
    ``Origin`` on cross-origin unsafe requests and same-origin ``POST`` in
    current engines; allowing a missing header let a non-browser client (or a
    stripped-header proxy path) skip the check entirely. Bearer-token
    requests are unaffected because they carry no session cookie. Server-side
    and test clients simply send ``Origin``.
    """

    _SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "TRACE"})

    async def dispatch(self, request: Request, call_next):
        if request.method in self._SAFE_METHODS:
            return await call_next(request)
        settings = get_settings()
        if not request.cookies.get(settings.cookie_name):
            return await call_next(request)
        origin = request.headers.get("origin")
        referer = request.headers.get("referer")
        if origin:
            candidate = origin.rstrip("/")
        elif referer:
            parts = urlsplit(referer)
            candidate = f"{parts.scheme}://{parts.netloc}"
        else:
            # No origin evidence at all on a cookie-authenticated state
            # change: reject instead of assuming a harmless non-browser client.
            candidate = None
        allowed = {value.rstrip("/") for value in settings.cors_origins}
        same_origin = f"{request.url.scheme}://{request.url.netloc}"
        if candidate is None or (
            candidate not in allowed and candidate != same_origin
        ):
            logger.warning(
                "csrf_origin_rejected",
                origin=candidate,
                reason="missing_origin" if candidate is None else "origin_mismatch",
                path=request.url.path,
            )
            return JSONResponse(
                status_code=403,
                content={
                    "detail": "Cross-site request blocked.",
                    "code": "csrf_origin_rejected",
                },
            )
        return await call_next(request)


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
        db_token = _db_session_ctx.set(session)
        clock_token = bind_clock(getattr(request.app.state, "clock", None) or current_clock())
        try:
            # Audit context (Phase 59): every trigger-fired audit row in this
            # transaction records the request id and whether the caller was
            # the API or a signed gateway webhook. ``get_current_user``
            # upgrades the actor once authentication succeeds.
            request_id = get_request_id()
            set_audit_context(
                session,
                source=(
                    SOURCE_WEBHOOK
                    if request.url.path.startswith("/webhooks/")
                    else SOURCE_API
                ),
                correlation_id=request_id,
                request_id=request_id,
            )
            claim_or_response = await self._claim_idempotency(request, session)
            if isinstance(claim_or_response, Response):
                session.rollback()
                return claim_or_response

            try:
                response = await call_next(request)
            except Exception:
                session.rollback()
                raise

            if response.status_code < 400:
                if claim_or_response is not None:
                    response = await self._record_idempotency(
                        session, response, claim_or_response
                    )
                session.commit()
                _drain_request_outbox(session, request)
            else:
                session.rollback()
            return response
        finally:
            session.close()
            reset_clock(clock_token)
            _db_session_ctx.reset(db_token)

    async def _claim_idempotency(
        self, request: Request, session: Session
    ) -> _IdempotencyClaim | Response | None:
        raw_key = request.headers.get("Idempotency-Key")
        if raw_key is None or not _wants_idempotency(request):
            return None
        key = raw_key.strip()
        if not key or len(key) > _IDEMPOTENCY_MAX_KEY:
            return _error_response(
                422,
                code="invalid_idempotency_key",
                message=f"Idempotency-Key must be 1-{_IDEMPOTENCY_MAX_KEY} characters.",
                details={"field": "Idempotency-Key"},
            )
        scope = _idempotency_scope(request)
        if scope is None:
            # Authentication will reject the request; don't leak a cached body.
            return None

        body = await request.body()
        digest = _request_hash(request, body)
        statement = (
            pg_insert(IdempotencyKey)
            .values(
                scope=scope,
                key=key,
                method=request.method,
                path=request.url.path,
                request_hash=digest,
                status="in_progress",
            )
            .on_conflict_do_nothing(index_elements=["scope", "key"])
            .returning(IdempotencyKey.id)
        )
        row_id = session.scalar(statement)
        if row_id is not None:
            return _IdempotencyClaim(row_id=row_id, key=key)

        existing = session.scalar(
            select(IdempotencyKey)
            .where(IdempotencyKey.scope == scope, IdempotencyKey.key == key)
            .with_for_update()
        )
        if existing is None:  # pragma: no cover - only a concurrent delete
            return _error_response(
                409,
                code="idempotency_key_in_progress",
                message="This Idempotency-Key is currently being processed.",
                details={"key": key},
            )
        if (
            existing.method != request.method
            or existing.path != request.url.path
            or existing.request_hash != digest
        ):
            return _error_response(
                422,
                code="idempotency_key_reused",
                message=(
                    "This Idempotency-Key was already used for a different request. "
                    "Use a new key for a different operation."
                ),
                details={"key": key},
            )
        if existing.status != "completed":
            return _error_response(
                409,
                code="idempotency_key_in_progress",
                message="This Idempotency-Key is currently being processed.",
                details={"key": key},
            )
        return _replay_response(existing)

    async def _record_idempotency(
        self, session: Session, response: Response, claim: _IdempotencyClaim
    ) -> Response:
        """Buffer the response so it can be replayed, and store it with the key."""
        chunks: list[bytes] = []
        if hasattr(response, "body_iterator"):
            async for chunk in response.body_iterator:
                chunks.append(chunk if isinstance(chunk, bytes) else str(chunk).encode())
        else:  # pragma: no cover - every real Response has a body_iterator
            chunks.append(getattr(response, "body", b"") or b"")
        body = b"".join(chunks)

        headers = dict(response.headers)
        rebuilt = Response(
            content=body,
            status_code=response.status_code,
            headers=headers,
            media_type=response.media_type,
            background=response.background,
        )

        row = session.get(IdempotencyKey, claim.row_id, with_for_update=True)
        if row is not None:
            content_type = response.headers.get("content-type", "")
            row.status = "completed"
            row.response_status = response.status_code
            row.response_content_type = content_type or None
            row.completed_at = utcnow()
            if (
                "application/json" in content_type
                and len(body) <= _IDEMPOTENCY_MAX_RESPONSE_BYTES
            ):
                row.response_body = body.decode("utf-8")
        return rebuilt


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
