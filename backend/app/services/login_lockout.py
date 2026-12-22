"""Database-backed account lockout (Sprint 4).

Sprint 3 kept the failed-login counter in the rate limiter: process memory in
the default deployment (lost on restart, not shared between workers or
replicas) and Redis only when ``REDIS_URL`` was set. A brute-force protection
that resets on deploy is not protection. The counter now lives in
``login_lockouts``, keyed by the normalised email, so every worker and replica
sees the same state and a restart keeps the lock.

Semantics:

- Failures are counted per email within ``LOGIN_LOCKOUT_SECONDS``. A failure
  older than the window starts a fresh count.
- Reaching ``LOGIN_LOCKOUT_ATTEMPTS`` locks the email for one full lock window
  from that failure (``locked_until = now + window``); state checks read the
  lock, and the lock expires on its own.
- A successful sign-in clears the row.
- Every write runs in its own short session and commits immediately. The
  request that records a failure ends in 401, and ``DbTransactionMiddleware``
  rolls the request transaction back on every error response - recording
  through the request session would vanish exactly when it matters.

The in-process/Redis rate limiter still protects per-IP request volume; it is
no longer the source of truth for account lockout. A database failure behaves
like any other database failure on login (the user lookup needs the database
too).
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.core.clock import utcnow
from app.core.config import get_settings
from app.core.db import get_session_factory
from app.models.login_lockout import LoginLockout


@dataclass(frozen=True)
class LockoutState:
    locked: bool
    failed_attempts: int
    retry_after_seconds: int | None


def normalize_email(email: str) -> str:
    return email.strip().lower()


class LoginLockoutService:
    def __init__(
        self,
        session_factory: sessionmaker[Session] | Callable[[], Session] | None = None,
        *,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self._session_factory = session_factory or get_session_factory()
        self._now = now or utcnow

    def state(self, email: str) -> LockoutState:
        """Read the current lock state for ``email`` (no writes)."""
        now = self._now()
        with self._session_factory() as session:
            row = session.scalar(
                select(LoginLockout).where(
                    LoginLockout.email == normalize_email(email)
                )
            )
            if row is None:
                return LockoutState(locked=False, failed_attempts=0, retry_after_seconds=None)
            if row.locked_until is not None and row.locked_until > now:
                return LockoutState(
                    locked=True,
                    failed_attempts=row.failed_attempts,
                    retry_after_seconds=self._retry_after(row.locked_until, now),
                )
            return LockoutState(
                locked=False,
                failed_attempts=(
                    row.failed_attempts
                    if row.locked_until is None
                    and row.window_started_at
                    + timedelta(seconds=get_settings().login_lockout_seconds)
                    > now
                    else 0
                ),
                retry_after_seconds=None,
            )

    def record_failure(self, email: str) -> LockoutState:
        """Count one failed sign-in in its own committed transaction."""
        settings = get_settings()
        normalized = normalize_email(email)
        window = timedelta(seconds=settings.login_lockout_seconds)
        # Two attempts cover the only race: two first failures inserting the
        # same new row at once. The loser rolls back, retries, and finds the
        # winner's row to lock.
        for attempt in range(2):
            now = self._now()
            try:
                with self._session_factory() as session:
                    row = session.scalar(
                        select(LoginLockout)
                        .where(LoginLockout.email == normalized)
                        .with_for_update()
                    )
                    if row is None:
                        row = LoginLockout(
                            email=normalized,
                            failed_attempts=0,
                            window_started_at=now,
                        )
                        session.add(row)
                    if row.locked_until is not None and row.locked_until <= now:
                        # Expired lock: start a fresh window and count this
                        # failure as the first of the new one.
                        row.failed_attempts = 0
                        row.window_started_at = now
                        row.locked_until = None
                    elif row.locked_until is None and (
                        row.window_started_at + window <= now
                    ):
                        row.failed_attempts = 0
                        row.window_started_at = now
                    row.failed_attempts += 1
                    row.last_failed_at = now
                    if row.failed_attempts >= settings.login_lockout_attempts:
                        row.locked_until = now + window
                    session.commit()
                    locked_until = row.locked_until
                    failed = row.failed_attempts
                locked = locked_until is not None and locked_until > now
                return LockoutState(
                    locked=locked,
                    failed_attempts=failed,
                    retry_after_seconds=(
                        self._retry_after(locked_until, now)
                        if locked and locked_until is not None
                        else None
                    ),
                )
            except IntegrityError:
                if attempt == 1:
                    raise
        raise RuntimeError("unreachable")  # pragma: no cover

    def clear(self, email: str) -> None:
        """Remove the counter after a successful sign-in."""
        with self._session_factory() as session:
            row = session.scalar(
                select(LoginLockout).where(
                    LoginLockout.email == normalize_email(email)
                )
            )
            if row is not None:
                session.delete(row)
                session.commit()

    @staticmethod
    def _retry_after(until: datetime, now: datetime) -> int:
        return max(1, math.ceil((until - now).total_seconds()))


__all__ = ["LockoutState", "LoginLockoutService", "normalize_email"]
