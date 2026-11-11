"""Database access for users and password-reset tokens."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any, cast

from sqlalchemy import func, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import Session

from app.models.user import PasswordResetToken, User, UserRole


class UserRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def get_by_email(self, email: str) -> User | None:
        return self._session.scalar(
            select(User).where(User.email == email.strip().lower())
        )

    def get_by_id(self, user_id: uuid.UUID) -> User | None:
        return self._session.get(User, user_id)

    def create(
        self, *, email: str, password_hash: str, full_name: str, role: UserRole
    ) -> User:
        user = User(
            email=email.strip().lower(),
            password_hash=password_hash,
            full_name=full_name.strip(),
            role=role,
        )
        self._session.add(user)
        self._session.flush()
        return user


class PasswordResetRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def invalidate_pending(self, user_id: uuid.UUID) -> None:
        """Any outstanding token becomes unusable when a new one is issued."""
        self._session.execute(
            update(PasswordResetToken)
            .where(PasswordResetToken.user_id == user_id, PasswordResetToken.used_at.is_(None))
            .values(used_at=func.now())
        )

    def create(self, *, user_id: uuid.UUID, token_hash: str, expires_at: datetime) -> None:
        self._session.add(
            PasswordResetToken(user_id=user_id, token_hash=token_hash, expires_at=expires_at)
        )
        self._session.flush()

    def claim(self, token_hash: str) -> uuid.UUID | None:
        """Atomically mark a valid, unused, unexpired token as used.

        Returns the owning user's id, or None when the token is unknown,
        already used, or expired. The conditional UPDATE makes concurrent
        attempts safe: exactly one caller can claim the token.
        """
        now = datetime.now(UTC)
        result = cast(
            "CursorResult[Any]",
            self._session.execute(
                update(PasswordResetToken)
                .where(
                    PasswordResetToken.token_hash == token_hash,
                    PasswordResetToken.used_at.is_(None),
                    PasswordResetToken.expires_at > now,
                )
                .values(used_at=now)
            ),
        )
        if result.rowcount == 0:
            return None
        token = self._session.scalar(
            select(PasswordResetToken).where(PasswordResetToken.token_hash == token_hash)
        )
        assert token is not None
        return token.user_id
