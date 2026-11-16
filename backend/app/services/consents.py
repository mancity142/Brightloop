"""Consent ledger service (Stage E Phase 36).

Append-only: every grant/withdraw is a new row; the current state per
consent type is the newest row. History is never edited or deleted (GDPR
Art. 7(1): the controller must be able to prove consent, so the audit
trail survives even account erasure).
"""

from __future__ import annotations

from typing import Any

import structlog
from sqlalchemy import select

from app.core.errors import ValidationError
from app.models.consents import Consent, ConsentType

logger = structlog.get_logger(__name__)


def record_consent(
    session: Any,
    *,
    user_id: Any,
    consent_type: str,
    granted: bool,
    source: str = "self_service",
) -> Consent:
    """Append a consent event. Raises ValidationError on an unknown type."""
    try:
        resolved = ConsentType(consent_type)
    except ValueError as exc:
        raise ValidationError(
            "Unknown consent type.",
            details={"field": "consent_type", "allowed": [t.value for t in ConsentType]},
        ) from exc
    row = Consent(
        user_id=user_id,
        consent_type=resolved,
        granted=granted,
        source=source,
    )
    session.add(row)
    session.flush()
    logger.info(
        "consent_recorded",
        user_id=str(user_id),
        consent_type=resolved.value,
        granted=granted,
        source=source,
    )
    return row


def current_consents(session: Any, *, user_id: Any) -> list[dict[str, Any]]:
    """The newest event per consent type, one entry per known type.

    A type with no history reads as "never granted" (granted=False,
    updated_at=None) - absence of proof is not consent.
    """
    rows = session.scalars(
        select(Consent)
        .where(Consent.user_id == user_id)
        .order_by(Consent.created_at, Consent.seq)
    ).all()
    latest: dict[str, Consent] = {}
    for row in rows:
        latest[row.consent_type.value] = row  # later (newer) rows win
    return [
        {
            "consent_type": consent_type.value,
            "granted": latest[consent_type.value].granted
            if consent_type.value in latest
            else False,
            "updated_at": latest[consent_type.value].created_at
            if consent_type.value in latest
            else None,
        }
        for consent_type in ConsentType
    ]


def consent_history(session: Any, *, user_id: Any) -> list[Consent]:
    """The full append-only history, newest first (admin audit view).

    Ordering is deterministic even on created_at ties: the monotonic
    insertion ``seq`` breaks ties (a random-UUID tiebreak would reorder
    rows nondeterministically - caught by CI, CI #16).
    """
    return list(
        session.scalars(
            select(Consent)
            .where(Consent.user_id == user_id)
            .order_by(Consent.created_at.desc(), Consent.seq.desc())
        ).all()
    )
