"""Opaque keyset cursors for additive list pagination (Sprint 3).

Offset pagination degrades on large tables and can skip or repeat rows when
new rows arrive mid-scan. The API keeps ``limit``/``offset`` for compatibility
and adds an optional ``cursor`` plus an ``X-Next-Cursor`` response header.

A cursor encodes the last row's ordering tuple ``(timestamp, id)`` as base64
URL-safe text. Callers treat it as opaque. Ordering is always
``timestamp DESC, id DESC``; the UUID tiebreak is what makes the keyset total
even when many rows share a timestamp (bulk imports and seeds do).
"""

from __future__ import annotations

import base64
import uuid
from datetime import datetime

from sqlalchemy import and_, or_

from app.core.errors import ValidationError


def encode_cursor(value: datetime, row_id: uuid.UUID) -> str:
    raw = f"{value.isoformat()}|{row_id}"
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


def decode_cursor(cursor: str) -> tuple[datetime, uuid.UUID]:
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        raw = base64.urlsafe_b64decode(padded.encode()).decode()
        timestamp, row_id = raw.split("|", 1)
        return datetime.fromisoformat(timestamp), uuid.UUID(row_id)
    except (ValueError, UnicodeDecodeError) as exc:
        raise ValidationError(
            "Invalid pagination cursor.",
            details={"field": "cursor"},
        ) from exc


def keyset_condition(model, time_column, cursor: str | None):
    """SQL predicate for the row immediately after ``cursor`` (descending)."""
    if cursor is None:
        return None
    value, row_id = decode_cursor(cursor)
    return or_(
        time_column < value,
        and_(time_column == value, model.id < row_id),
    )


__all__ = ["decode_cursor", "encode_cursor", "keyset_condition"]
