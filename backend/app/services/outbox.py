"""Transactional outbox: enqueue in the business transaction, deliver after commit.

Why: an email sent before its transaction commits can describe state that
never became durable (e.g. a reset token whose row rolled back), and a
send performed only inside a request can vanish when SMTP hiccups. Here
every email is a row:

1. ``enqueue_email`` writes a ``pending`` row in the SAME transaction as
   the reset token / dunning attempt. If that transaction rolls back,
   the email disappears with it - never a dangling message.
2. Delivery runs after the commit (immediate post-commit drain in the
   request middleware, and every worker tick for retries), so recipients
   only ever receive committed facts.
3. Failures are retried with exponential backoff up to ``MAX_ATTEMPTS``;
   then the row becomes ``dead`` and is retained for operators to see.

Delivery is at-least-once: a crash between SMTP accepting a message and
the ``sent`` update can re-deliver it. That is the standard outbox
trade-off and the safe direction (a duplicate reminder beats a lost
password reset).
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta

import structlog
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.clock import utcnow
from app.core.metrics import increment_counter
from app.models.outbox import OutboxEmail, OutboxStatus
from app.services.email import EmailAttachment, EmailSender

logger = structlog.get_logger(__name__)

MAX_ATTEMPTS = 5
# A worker that dies after claiming leaves rows in ``sending``; after this
# long they are reclaimed (and the attempt is counted as failed progress).
CLAIM_TIMEOUT_SECONDS = 600
RETRY_BASE_SECONDS = 60
RETRY_MAX_SECONDS = 3_600
DRAIN_BATCH = 50


def enqueue_email(
    session: Session,
    *,
    to: str,
    subject: str,
    body: str,
    attachment: EmailAttachment | None = None,
) -> OutboxEmail:
    """Queue an email inside the caller's transaction.

    The caller commits; only then can any drain deliver it. Ids are also
    recorded on the session so the request middleware can deliver exactly
    the mail this request created, without scanning the whole queue.
    """
    row = OutboxEmail(
        to_email=to,
        subject=subject,
        body=body,
        attachment_filename=attachment.filename if attachment else None,
        attachment_content_type=attachment.content_type if attachment else None,
        attachment_data=attachment.data if attachment else None,
    )
    session.add(row)
    session.flush()
    session.info.setdefault("outbox_ids", []).append(row.id)
    return row


def _reclaim_stale(session: Session, *, now: datetime) -> int:
    stale_before = now - timedelta(seconds=CLAIM_TIMEOUT_SECONDS)
    result = session.execute(
        update(OutboxEmail)
        .where(
            OutboxEmail.status == OutboxStatus.sending,
            OutboxEmail.claimed_at < stale_before,
        )
        .values(status=OutboxStatus.pending, claimed_at=None)
    )
    count = int(getattr(result, "rowcount", 0) or 0)
    if count:
        logger.warning("outbox_stale_claims_reclaimed", count=count)
        increment_counter("bl_outbox_total", result="reclaimed")
    return count


def drain_outbox(
    session: Session,
    sender: EmailSender,
    *,
    ids: list[uuid.UUID] | None = None,
    limit: int = DRAIN_BATCH,
    now: datetime | None = None,
) -> dict[str, int]:
    """Claim due rows, deliver them, record the outcome; returns counts.

    ``ids`` restricts the drain to specific rows (post-commit delivery for
    one request). Without it the oldest due rows are processed, which is
    what the worker uses to retry failures.
    """
    now = now or utcnow()
    stats = {"claimed": 0, "sent": 0, "failed": 0, "retried": 0, "dead": 0}

    _reclaim_stale(session, now=now)
    session.commit()

    stmt = select(OutboxEmail).where(
        OutboxEmail.status == OutboxStatus.pending,
        OutboxEmail.available_at <= now,
    )
    if ids is not None:
        if not ids:
            return stats
        stmt = stmt.where(OutboxEmail.id.in_(ids))
    rows = list(
        session.scalars(
            stmt.order_by(OutboxEmail.created_at, OutboxEmail.id)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
    )
    if not rows:
        session.commit()
        return stats

    for row in rows:
        row.status = OutboxStatus.sending
        row.claimed_at = now
    session.commit()
    stats["claimed"] = len(rows)

    for row in rows:
        row_id = row.id
        attempts = row.attempts + 1
        try:
            if row.attachment_data is not None:
                sender.send(
                    to=row.to_email,
                    subject=row.subject,
                    body=row.body,
                    attachment=EmailAttachment(
                        filename=row.attachment_filename or "attachment",
                        content_type=(
                            row.attachment_content_type
                            or "application/octet-stream"
                        ),
                        data=row.attachment_data,
                    ),
                )
            else:
                sender.send(to=row.to_email, subject=row.subject, body=row.body)
        except Exception as exc:  # any sender failure is retryable
            failed_at = utcnow()
            row.attempts = attempts
            row.last_error = f"{type(exc).__name__}: {exc}"[:2000]
            row.claimed_at = None
            if attempts >= MAX_ATTEMPTS:
                row.status = OutboxStatus.dead
                row.body = ""  # never deliverable; drop the payload
                row.attachment_data = None
                row.attachment_filename = None
                row.attachment_content_type = None
                stats["dead"] += 1
                result = "dead"
            else:
                row.status = OutboxStatus.pending
                delay = min(
                    RETRY_BASE_SECONDS * (2 ** (attempts - 1)), RETRY_MAX_SECONDS
                )
                row.available_at = failed_at + timedelta(seconds=delay)
                stats["retried"] += 1
                result = "retried"
            logger.error(
                "outbox_send_failed",
                outbox_id=str(row_id),
                attempts=attempts,
                result=result,
                error=f"{type(exc).__name__}",
            )
            increment_counter("bl_outbox_total", result=result)
        else:
            row.attempts = attempts
            row.status = OutboxStatus.sent
            row.sent_at = utcnow()
            row.claimed_at = None
            row.body = ""  # terminal: no reason to keep a live reset token
            row.attachment_data = None
            stats["sent"] += 1
            increment_counter("bl_outbox_total", result="sent")
        # Commit per row: a later failure cannot roll back a delivery that
        # already happened (which would cause a guaranteed duplicate).
        session.commit()

    stats["failed"] = stats["retried"] + stats["dead"]
    return stats
