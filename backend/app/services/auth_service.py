"""Authentication business logic (register, login, password reset, user admin).

Routers call into this service; this module never parses HTTP types. Database
access goes through repositories only.
"""

from __future__ import annotations

import hashlib
import secrets
import time
from datetime import UTC, datetime, timedelta

import structlog

from app.core.config import get_settings
from app.core.errors import AuthenticationError, ConflictError, ValidationError
from app.core.security import (
    hash_password,
    validate_password_policy,
    verify_dummy_password,
    verify_password,
)
from app.core.session_revocation import get_revocation_store
from app.models.consents import Consent, ConsentType
from app.models.user import User, UserRole
from app.repositories.user_repository import PasswordResetRepository, UserRepository
from app.services.outbox import enqueue_email

logger = structlog.get_logger(__name__)

_GENERIC_CREDENTIALS_MESSAGE = "Invalid email or password."
_GENERIC_RESET_MESSAGE = (
    "If an account with that email exists, a password reset link has been sent."
)
_RESET_TOKEN_INVALID_MESSAGE = "This password reset link is invalid, expired, or already used."


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


class AuthService:
    def __init__(self, session) -> None:
        self._session = session
        self.users = UserRepository(session)
        self.resets = PasswordResetRepository(session)

    # -- Registration / login -------------------------------------------------

    def register_customer(self, *, email: str, password: str, full_name: str) -> User:
        validate_password_policy(password)
        if self.users.get_by_email(email) is not None:
            raise ConflictError("An account with this email already exists.")
        user = self.users.create(
            email=email, password_hash=hash_password(password), full_name=full_name,
            role=UserRole.customer,
        )
        # Registration implies accepting the terms (Phase 36): the first
        # row of the caller's consent ledger. Withdrawal can only happen
        # later through POST /me/consents.
        self._session.add(
            Consent(
                user_id=user.id,
                consent_type=ConsentType.terms,
                granted=True,
                source="registration",
            )
        )
        self._session.flush()
        return user

    def login(self, *, email: str, password: str) -> User:
        user = self.users.get_by_email(email)
        if user is None:
            verify_dummy_password(password)
            raise AuthenticationError(_GENERIC_CREDENTIALS_MESSAGE)
        if not user.is_active:
            raise AuthenticationError(_GENERIC_CREDENTIALS_MESSAGE)
        if not verify_password(user.password_hash, password):
            raise AuthenticationError(_GENERIC_CREDENTIALS_MESSAGE)
        return user

    # -- Password reset -------------------------------------------------------

    def forgot_password(self, *, email: str) -> str:
        """Always returns the same generic message; never reveals existence.

        The reset email is queued in the outbox in this same transaction
        (Phase 47): it becomes deliverable only if the token row commits,
        and delivery failures are retried instead of being lost.
        """
        settings = get_settings()
        user = self.users.get_by_email(email)
        if user is not None:
            raw_token = secrets.token_urlsafe(32)
            self.resets.invalidate_pending(user.id)
            self.resets.create(
                user_id=user.id,
                token_hash=_sha256(raw_token),
                expires_at=datetime.now(UTC)
                + timedelta(minutes=settings.reset_token_minutes),
            )
            link = f"{settings.reset_base_url}?token={raw_token}"
            body = (
                f"Hello {user.full_name},\n\n"
                "A password reset was requested for your account. Open the link "
                f"below within {settings.reset_token_minutes} minutes:\n\n"
                f"{link}\n\nIf you did not request this, ignore this email."
            )
            enqueue_email(
                self._session,
                to=user.email,
                subject="Reset your Brightloop password",
                body=body,
            )
        return _GENERIC_RESET_MESSAGE

    def reset_password(self, *, token: str, password: str) -> None:
        validate_password_policy(password)
        user_id = self.resets.claim(_sha256(token))
        if user_id is None:
            raise ValidationError(_RESET_TOKEN_INVALID_MESSAGE)
        user = self.users.get_by_id(user_id)
        if user is None:
            raise ValidationError(_RESET_TOKEN_INVALID_MESSAGE)
        user.password_hash = hash_password(password)
        # A password change invalidates every existing session for the user
        # (Phase 20, DECISIONS-032): all tokens issued before now are rejected
        # via the per-user ``iat`` cutoff. +1s guards against tokens minted in
        # the same second as the reset.
        get_revocation_store().revoke_all_for_user(
            user_id=str(user.id),
            before_epoch=time.time() + 1.0,
            ttl_seconds=get_settings().access_token_minutes * 60,
        )

    # -- Admin-only user creation --------------------------------------------

    def create_user(
        self, *, email: str, password: str, full_name: str, role: UserRole
    ) -> User:
        validate_password_policy(password)
        if self.users.get_by_email(email) is not None:
            raise ConflictError("An account with this email already exists.")
        return self.users.create(
            email=email, password_hash=hash_password(password), full_name=full_name,
            role=role,
        )
