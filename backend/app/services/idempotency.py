"""Idempotency-key retention (Phase 56).

Keys and any cached response live in PostgreSQL so a replay works across API
restarts and processes. They are not financial records, so they do not need
to live forever; keeping them indefinitely would grow a table that every
mutating request touches.

The window is deliberately generous: a client retrying a network failure
does so within minutes, and seven days also covers a weekend incident. A key
older than the window may be reused for a genuinely new request, which is
safe once the original response can no longer be relevant.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import cast

from sqlalchemy import delete
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import Session

from app.core.clock import utcnow
from app.models.idempotency import IdempotencyKey

RETENTION = timedelta(days=7)


def purge_idempotency_keys(
    session: Session, *, now: datetime | None = None
) -> int:
    """Delete completed keys older than the retention window.

    Rows still ``in_progress`` are left alone: their owning request either
    commits (becoming completed) or rolls back (removing the row), so an old
    in-progress row means a crashed request, which is still useful evidence.
    """
    cutoff = (now or utcnow()) - RETENTION
    result = cast(
        CursorResult,
        session.execute(
            delete(IdempotencyKey).where(
                IdempotencyKey.created_at < cutoff,
                IdempotencyKey.status == "completed",
            )
        ),
    )
    return int(result.rowcount or 0)
