"""Database-backed login lockout state (Sprint 4).

One row per normalised email that has failed a sign-in recently. The row
holds the failure counter for the current window and, once the threshold is
reached, ``locked_until``. It lives in Postgres so every worker and replica
shares the same counter and a restart does not clear a lock.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, Index, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class LoginLockout(Base):
    __tablename__ = "login_lockouts"
    __table_args__ = (
        CheckConstraint(
            "failed_attempts >= 0", name="ck_login_lockouts_attempts_non_negative"
        ),
        Index("ix_login_lockouts_locked_until", "locked_until"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    # Normalised (trimmed, lower-cased) email; the lockout key. Never a user id
    # so failures against a non-existent email are tracked identically and do
    # not reveal whether the account exists.
    email: Mapped[str] = mapped_column(String(320), unique=True, nullable=False)
    failed_attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    window_started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    locked_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_failed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )
