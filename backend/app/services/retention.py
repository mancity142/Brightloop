"""Retention job (Stage D Phase 28): purge auth artifacts past their duty.

Password-reset tokens are pure auth data with no financial retention
duty: once used or expired (plus a grace window) they are deleted. The
financial tables are intentionally untouched - invoices/payments/refunds
are kept for tax/accounting (see ``app/services/gdpr.py``).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import structlog
from sqlalchemy import delete, or_, select

from app.core.config import get_settings
from app.models.user import PasswordResetToken

logger = structlog.get_logger(__name__)


def purge_expired_reset_tokens(session: Any, *, now: datetime | None = None) -> int:
    """Delete used or long-expired password-reset tokens; returns the count."""
    now = now or datetime.now(UTC)
    grace = timedelta(days=get_settings().retention_reset_token_days)
    cutoff = now - grace
    doomed = session.scalars(
        select(PasswordResetToken.id).where(
            or_(
                PasswordResetToken.used_at.isnot(None),
                PasswordResetToken.expires_at < cutoff,
            )
        )
    ).all()
    if not doomed:
        return 0
    result = session.execute(
        delete(PasswordResetToken).where(PasswordResetToken.id.in_(doomed))
    )
    count = int(result.rowcount or 0)
    logger.info("retention_reset_tokens_purged", count=count)
    return count
