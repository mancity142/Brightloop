"""Auth routes: register, login, logout, me, forgot/reset password.

Rate limits (see DECISIONS-007):
- login: 5 attempts per IP+email per 5 minutes
- register: 5 accounts per IP per hour (Phase 18; argon2 hashing is CPU-heavy)
- forgot-password: 3 requests per IP per hour
- reset-password: 10 attempts per IP per hour
"""

from __future__ import annotations

import math

import jwt
from fastapi import APIRouter, Depends, Request, Response, status
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.core.config import get_settings
from app.core.db import get_db
from app.core.errors import AuthenticationError, RateLimitError
from app.core.rate_limit import get_rate_limiter
from app.core.security import create_access_token, decode_access_token
from app.core.session_revocation import get_revocation_store
from app.models.user import User
from app.schemas.auth import (
    ForgotPasswordRequest,
    LoginRequest,
    MessageResponse,
    RegisterRequest,
    ResetPasswordRequest,
    UserOut,
)
from app.services.auth_service import AuthService
from app.services.login_lockout import LoginLockoutService

router = APIRouter(prefix="/auth", tags=["auth"])


def _get_service(session: Session) -> AuthService:
    return AuthService(session)


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


@router.post("/register", status_code=status.HTTP_201_CREATED, response_model=UserOut)
def register(
    payload: RegisterRequest,
    request: Request,
    response: Response,
    session: Session = Depends(get_db),
) -> User:
    """Create a customer account and immediately establish the session.

    Registering logs the user in: without the cookie the very next API call
    fails with 401 and the just-registered user lands in a logged-out portal
    (caught by the Phase 10 E2E suite).
    """
    settings = get_settings()
    get_rate_limiter().check(
        f"register:{_client_ip(request)}",
        limit=settings.register_rate_limit,
        window_seconds=settings.register_rate_window_seconds,
    )
    user = _get_service(session).register_customer(
        email=payload.email, password=payload.password, full_name=payload.full_name
    )
    token = create_access_token(user.id, user.role.value)
    response.set_cookie(
        key=settings.cookie_name,
        value=token,
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
        max_age=settings.access_token_minutes * 60,
        path="/",
    )
    return user


@router.post("/login", response_model=UserOut)
def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    session: Session = Depends(get_db),
) -> User:
    settings = get_settings()
    limiter = get_rate_limiter()
    email_key = payload.email.strip().lower()
    # Account lockout is database-backed (Sprint 4): shared across workers,
    # survives restarts, and is recorded in its own transaction so the 401
    # response's rollback cannot erase it.
    lockout = LoginLockoutService()
    state = lockout.state(email_key)
    if state.locked:
        retry_after = state.retry_after_seconds or settings.login_lockout_seconds
        raise RateLimitError(
            "This account is temporarily locked after repeated failed "
            f"sign-ins. Try again in {math.ceil(retry_after / 60)} minutes.",
            details={"retry_after_seconds": retry_after},
        )
    limiter.check(
        f"login:{_client_ip(request)}:{email_key}",
        limit=settings.login_rate_limit,
        window_seconds=settings.login_rate_window_seconds,
    )
    try:
        user = _get_service(session).login(
            email=payload.email, password=payload.password
        )
    except AuthenticationError:
        lockout.record_failure(email_key)
        raise
    lockout.clear(email_key)
    token = create_access_token(user.id, user.role.value)
    response.set_cookie(
        key=settings.cookie_name,
        value=token,
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
        max_age=settings.access_token_minutes * 60,
        path="/",
    )
    return user


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(request: Request, response: Response) -> None:
    """Clear the session cookie and revoke the token server-side (Phase 20).

    Revocation is best effort: if the revocation store is unavailable the
    logout still returns 204 (cookie is cleared), but the token may remain
    valid until ``exp`` - the failure is logged (DECISIONS-032).
    """
    token = request.cookies.get(get_settings().cookie_name)
    if token:
        try:
            payload = decode_access_token(token)
        except jwt.PyJWTError:
            payload = None
        if payload is not None:
            jti = str(payload.get("jti") or "") or None
            exp = payload.get("exp")
            if jti is not None and isinstance(exp, (int, float)):
                get_revocation_store().revoke(jti=jti, expires_at=float(exp))
    response.delete_cookie(key=get_settings().cookie_name, path="/")


@router.get("/me", response_model=UserOut)
def me(user: User = Depends(get_current_user)) -> User:
    return user


@router.post("/forgot-password", response_model=MessageResponse)
def forgot_password(
    payload: ForgotPasswordRequest,
    request: Request,
    session: Session = Depends(get_db),
) -> MessageResponse:
    settings = get_settings()
    get_rate_limiter().check(
        f"forgot:{_client_ip(request)}",
        limit=settings.forgot_rate_limit,
        window_seconds=settings.forgot_rate_window_seconds,
    )
    # The service enqueues the reset email; the transaction middleware
    # delivers it after the token row is durably committed (Phase 47).
    message = _get_service(session).forgot_password(email=payload.email)
    return MessageResponse(message=message)


@router.post("/reset-password", response_model=MessageResponse)
def reset_password(
    payload: ResetPasswordRequest,
    request: Request,
    session: Session = Depends(get_db),
) -> MessageResponse:
    settings = get_settings()
    get_rate_limiter().check(
        f"reset:{_client_ip(request)}",
        limit=settings.reset_rate_limit,
        window_seconds=settings.reset_rate_window_seconds,
    )
    _get_service(session).reset_password(token=payload.token, password=payload.password)
    return MessageResponse(message="Password updated. You can now sign in.")
