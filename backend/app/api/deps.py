"""Shared FastAPI dependencies: DB session, current user, RBAC, email sender."""

from __future__ import annotations

import hmac
import uuid
from collections.abc import Callable

import jwt
from fastapi import Depends, Request
from sqlalchemy.orm import Session

from app.api.middleware import get_request_id
from app.core.clock import Clock, current_clock
from app.core.config import get_settings
from app.core.db import get_db
from app.core.errors import AuthenticationError, PermissionDeniedError
from app.core.security import decode_access_token
from app.core.session_revocation import get_revocation_store
from app.models.user import User, UserRole
from app.repositories.user_repository import UserRepository
from app.services.audit_context import SOURCE_API, set_audit_context
from app.services.email import EmailSender

__all__ = [
    "get_clock",
    "get_current_user",
    "get_db",
    "get_email_sender",
    "get_metrics_actor",
    "require_roles",
]


def get_current_user(request: Request, session: Session = Depends(get_db)) -> User:
    token = request.cookies.get(get_settings().cookie_name)
    if not token:
        raise AuthenticationError("Not authenticated.")
    try:
        payload = decode_access_token(token)
    except jwt.PyJWTError:
        raise AuthenticationError("Not authenticated.") from None
    if payload.get("type") != "access":
        raise AuthenticationError("Not authenticated.")
    try:
        user_id = uuid.UUID(str(payload["sub"]))
    except (KeyError, ValueError):
        raise AuthenticationError("Not authenticated.") from None
    # Revocation check (Phase 20): logout denylists the token's ``jti`` and a
    # password reset denylists everything issued before the reset. Tokens
    # issued before the revocation rollout have no ``jti``; the ``iat`` cutoff
    # still applies to them. The store fails open when unavailable (DECISIONS-032).
    iat = payload.get("iat")
    issued_at = float(iat) if isinstance(iat, (int, float)) else 0.0
    jti = str(payload.get("jti") or "") or None
    if get_revocation_store().is_revoked(jti=jti, user_id=str(user_id), issued_at=issued_at):
        raise AuthenticationError("Not authenticated.") from None
    user = UserRepository(session).get_by_id(user_id)
    if user is None or not user.is_active:
        raise AuthenticationError("Not authenticated.")
    # Audit context (Phase 59): authenticated mutations record this actor.
    # The middleware already bound the request id and ``source="api"``.
    request_id = get_request_id()
    set_audit_context(
        session,
        actor=user,
        source=SOURCE_API,
        correlation_id=request_id,
        request_id=request_id,
    )
    return user


def require_roles(*allowed: UserRole) -> Callable[..., User]:
    def dependency(user: User = Depends(get_current_user)) -> User:
        if user.role not in allowed:
            raise PermissionDeniedError("You do not have permission to perform this action.")
        return user

    return dependency


def get_metrics_actor(
    request: Request, session: Session = Depends(get_db)
) -> object:
    """Authenticate a metrics scrape: staff/admin cookie session, or a static
    bearer token when ``METRICS_SCRAPE_TOKEN`` is configured (Phase 23).

    The token exists so a Prometheus server can scrape without a browser
    session; the comparison is constant-time. An unset/empty token disables
    bearer scraping entirely (cookie sessions still work).
    """
    settings = get_settings()
    header = request.headers.get("Authorization", "")
    if settings.metrics_scrape_token and header.startswith("Bearer "):
        presented = header[len("Bearer "):].encode()
        if hmac.compare_digest(presented, settings.metrics_scrape_token.encode()):
            return "metrics-scraper"
    user = get_current_user(request, session)
    if user.role not in (UserRole.admin, UserRole.staff):
        raise PermissionDeniedError("You do not have permission to perform this action.")
    return user


def get_email_sender(request: Request) -> EmailSender:
    return request.app.state.email_sender


def get_clock(request: Request) -> Clock:
    """The app's injectable business clock (Phase 56)."""
    return getattr(request.app.state, "clock", None) or current_clock()
