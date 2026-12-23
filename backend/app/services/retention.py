"""Retention job (Stage D Phase 28): purge auth artifacts past their duty.

Password-reset tokens are pure auth data with no financial retention
duty: once used or expired (plus a grace window) they are deleted. The
financial tables are intentionally untouched - invoices/payments/refunds
are kept for tax/accounting (see ``app/services/gdpr.py``).
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import structlog
from sqlalchemy import and_, delete, or_, select

from app.core.clock import utcnow
from app.core.config import get_settings
from app.models.alert_event import AlertEvent
from app.models.alert_paging import AlertPagingDelivery, AlertPagingStatus
from app.models.login_lockout import LoginLockout
from app.models.outbox import OutboxEmail, OutboxStatus
from app.models.user import PasswordResetToken

logger = structlog.get_logger(__name__)


def purge_expired_reset_tokens(session: Any, *, now: datetime | None = None) -> int:
    """Delete used or long-expired password-reset tokens; returns the count."""
    now = now or utcnow()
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


def purge_outbox(session: Any, *, now: datetime | None = None) -> int:
    """Delete terminal (sent/dead) outbox rows past the retention window.

    Pending/sending rows are never touched: they are undelivered mail.
    Bodies are already blanked on reaching a terminal state, so this is
    metadata cleanup rather than a privacy boundary.
    """
    now = now or utcnow()
    cutoff = now - timedelta(days=get_settings().retention_outbox_days)
    result = session.execute(
        delete(OutboxEmail).where(
            OutboxEmail.status.in_((OutboxStatus.sent, OutboxStatus.dead)),
            OutboxEmail.created_at < cutoff,
        )
    )
    count = int(result.rowcount or 0)
    if count:
        logger.info("retention_outbox_purged", count=count)
    return count


def purge_alert_events(session: Any, *, now: datetime | None = None) -> int:
    """Delete Alertmanager notification rows past the retention window.

    ``alert_events`` is operational telemetry (infrastructure labels only),
    not a financial or customer record, so old rows have no accounting
    retention duty. Recent rows stay available through the admin alert log.
    """
    now = now or utcnow()
    cutoff = now - timedelta(days=get_settings().retention_alert_events_days)
    # Preserve events that still have an undelivered paging attempt; their
    # delivery rows (and then the event) leave once delivery is terminal or
    # the paging row itself is pruned.
    undelivered = select(AlertPagingDelivery.id).where(
        AlertPagingDelivery.alert_event_id == AlertEvent.id,
        AlertPagingDelivery.status.in_(
            (AlertPagingStatus.pending, AlertPagingStatus.sending)
        ),
    )
    result = session.execute(
        delete(AlertEvent).where(
            AlertEvent.received_at < cutoff,
            ~undelivered.exists(),
        )
    )
    count = int(result.rowcount or 0)
    if count:
        logger.info("retention_alert_events_purged", count=count)
    return count


def purge_login_lockouts(session: Any, *, now: datetime | None = None) -> int:
    """Delete stale lockout counters while preserving active lockouts.

    A row is eligible when its lock (if any) expired before the retention
    cutoff, or when it never locked and its last failure is older than the
    cutoff. Counting failures for an email is intentionally short-lived
    abuse-prevention state; keeping it forever would grow without bound and
    keep stale addresses in the database longer than needed.
    """
    now = now or utcnow()
    cutoff = now - timedelta(days=get_settings().retention_login_lockouts_days)
    result = session.execute(
        delete(LoginLockout).where(
            or_(
                and_(
                    LoginLockout.locked_until.isnot(None),
                    LoginLockout.locked_until < cutoff,
                ),
                and_(
                    LoginLockout.locked_until.is_(None),
                    LoginLockout.last_failed_at.isnot(None),
                    LoginLockout.last_failed_at < cutoff,
                ),
            )
        )
    )
    count = int(result.rowcount or 0)
    if count:
        logger.info("retention_login_lockouts_purged", count=count)
    return count
