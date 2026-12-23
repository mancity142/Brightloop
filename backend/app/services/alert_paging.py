"""Optional durable outbound paging for Alertmanager notifications.

When ``ALERT_PAGING_WEBHOOK_URL`` is configured, every newly ingested alert
event gets one ``alert_paging_deliveries`` row in the ingest transaction. The
worker delivers due rows after commit, signs requests when
``ALERT_PAGING_WEBHOOK_SECRET`` is set, and retries with exponential backoff
before marking a row dead. An unset URL makes ingestion log-only.

This deliberately mirrors the Phase 52 customer webhook delivery model without
exposing customer data: the receiver remains the source of truth for alert
state, and paging is an optional operator-configured side channel.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta

import httpx
import structlog
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from app.core.clock import utcnow
from app.core.config import get_settings
from app.core.metrics import increment_counter
from app.models.alert_event import AlertEvent
from app.models.alert_paging import AlertPagingDelivery, AlertPagingStatus
from app.services.webhooks import sign_payload, validate_webhook_url

logger = structlog.get_logger(__name__)

MAX_ATTEMPTS = 8
CLAIM_TIMEOUT_SECONDS = 600
RETRY_BASE_SECONDS = 60
RETRY_MAX_SECONDS = 6 * 3600
DELIVERY_TIMEOUT_SECONDS = 10
DRAIN_BATCH = 50


def enqueue_alert_pages(
    session: Session,
    event_ids: list[uuid.UUID],
    *,
    now: datetime | None = None,
) -> int:
    """Queue one durable delivery per newly inserted alert event."""
    url = get_settings().alert_paging_webhook_url.strip()
    if not url or not event_ids:
        return 0
    created_at = now or utcnow()
    session.add_all(
        [
            AlertPagingDelivery(
                alert_event_id=event_id,
                target_url=url,
                status=AlertPagingStatus.pending,
                available_at=created_at,
                created_at=created_at,
            )
            for event_id in event_ids
        ]
    )
    session.flush()
    return len(event_ids)


def build_paging_payload(alert: AlertEvent) -> dict[str, object]:
    """Return the JSON body sent to the paging webhook for one alert event."""
    return {
        "id": str(alert.id),
        "receiver": alert.receiver,
        "status": alert.status,
        "alertname": alert.alertname,
        "severity": alert.severity,
        "fingerprint": alert.fingerprint,
        "starts_at": alert.starts_at.isoformat(),
        "ends_at": alert.ends_at.isoformat() if alert.ends_at is not None else None,
        "group_key": alert.group_key,
        "labels": alert.labels,
        "annotations": alert.annotations,
        "generator_url": alert.generator_url,
        "received_at": alert.received_at.isoformat(),
    }


def _reclaim_stale(session: Session, *, now: datetime) -> int:
    stale_before = now - timedelta(seconds=CLAIM_TIMEOUT_SECONDS)
    result = session.execute(
        update(AlertPagingDelivery)
        .where(
            AlertPagingDelivery.status == AlertPagingStatus.sending,
            AlertPagingDelivery.claimed_at < stale_before,
        )
        .values(status=AlertPagingStatus.pending, claimed_at=None)
    )
    count = int(getattr(result, "rowcount", 0) or 0)
    if count:
        logger.warning("alert_paging_stale_claims_reclaimed", count=count)
    return count


def deliver_due_alert_pages(
    session: Session,
    *,
    client: httpx.Client | None = None,
    now: datetime | None = None,
    limit: int = DRAIN_BATCH,
    delivery_ids: list[uuid.UUID] | None = None,
) -> dict[str, int]:
    """Attempt due paging deliveries; returns counters for logging/ops."""
    now = now or utcnow()
    stats = {"claimed": 0, "succeeded": 0, "retried": 0, "dead": 0}

    _reclaim_stale(session, now=now)
    session.commit()

    stmt = select(AlertPagingDelivery).where(
        AlertPagingDelivery.status == AlertPagingStatus.pending,
        AlertPagingDelivery.available_at <= now,
    )
    if delivery_ids is not None:
        if not delivery_ids:
            return stats
        stmt = stmt.where(AlertPagingDelivery.id.in_(delivery_ids))
    rows = list(
        session.scalars(
            stmt.order_by(AlertPagingDelivery.created_at, AlertPagingDelivery.id)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
    )
    if not rows:
        session.commit()
        return stats

    for delivery in rows:
        delivery.status = AlertPagingStatus.sending
        delivery.claimed_at = now
    session.commit()
    stats["claimed"] = len(rows)
    increment_counter("bl_alert_paging_deliveries_total", result="claimed")

    owns_client = client is None
    http = client or httpx.Client(
        timeout=DELIVERY_TIMEOUT_SECONDS, follow_redirects=False
    )
    try:
        for delivery in rows:
            _attempt_one(session, http, delivery, stats=stats, now=now)
            # Commit per delivery so a later failure cannot undo an attempt
            # that already reached the paging endpoint.
            session.commit()
    finally:
        if owns_client:
            http.close()

    return stats


def _attempt_one(
    session: Session,
    http: httpx.Client,
    delivery: AlertPagingDelivery,
    *,
    stats: dict[str, int],
    now: datetime,
) -> None:
    alert = session.get(AlertEvent, delivery.alert_event_id)
    if alert is None:
        delivery.status = AlertPagingStatus.dead
        delivery.claimed_at = None
        delivery.last_error = "The alert event no longer exists."
        stats["dead"] += 1
        increment_counter("bl_alert_paging_deliveries_total", result="dead")
        return

    body = json.dumps(
        build_paging_payload(alert),
        separators=(",", ":"),
        sort_keys=True,
        ensure_ascii=False,
    ).encode()
    attempts = delivery.attempts + 1
    try:
        validate_webhook_url(delivery.target_url)
        headers = {
            "Content-Type": "application/json",
            "User-Agent": "Brightloop-Alerts/1.0",
            "X-Brightloop-Delivery": str(delivery.id),
            "X-Brightloop-Alert": str(alert.id),
        }
        secret = get_settings().alert_paging_webhook_secret
        if secret:
            headers["X-Brightloop-Signature"] = sign_payload(
                secret, int(now.timestamp()), body
            )
        request = http.build_request(
            "POST",
            delivery.target_url,
            content=body,
            headers=headers,
        )
        response = http.send(request, stream=True)
        status_code = response.status_code
        response.close()
        delivery.response_status = status_code
        if 200 <= status_code < 300:
            delivery.attempts = attempts
            delivery.status = AlertPagingStatus.succeeded
            delivery.delivered_at = now
            delivery.claimed_at = None
            delivery.last_error = None
            stats["succeeded"] += 1
            increment_counter("bl_alert_paging_deliveries_total", result="succeeded")
            return
        error = f"HTTP {status_code}"
    except Exception as exc:  # network, DNS, URL validation
        error = f"{type(exc).__name__}: {exc}"[:2000]

    delivery.attempts = attempts
    delivery.claimed_at = None
    delivery.last_error = error[:2000]
    if attempts >= MAX_ATTEMPTS:
        delivery.status = AlertPagingStatus.dead
        stats["dead"] += 1
        result = "dead"
    else:
        delivery.status = AlertPagingStatus.pending
        delay = min(
            RETRY_BASE_SECONDS * (2 ** (attempts - 1)), RETRY_MAX_SECONDS
        )
        delivery.available_at = now + timedelta(seconds=delay)
        stats["retried"] += 1
        result = "retried"
    logger.warning(
        "alert_paging_delivery_failed",
        delivery_id=str(delivery.id),
        alert_event_id=str(delivery.alert_event_id),
        attempts=attempts,
        result=result,
        error=error,
    )
    increment_counter("bl_alert_paging_deliveries_total", result=result)


def purge_alert_paging_history(
    session: Session, *, now: datetime | None = None
) -> int:
    """Delete terminal paging deliveries past the retention window."""
    now = now or utcnow()
    cutoff = now - timedelta(days=get_settings().retention_webhook_days)
    result = session.execute(
        delete(AlertPagingDelivery).where(
            AlertPagingDelivery.status.in_(
                (AlertPagingStatus.succeeded, AlertPagingStatus.dead)
            ),
            AlertPagingDelivery.created_at < cutoff,
        )
    )
    count = int(getattr(result, "rowcount", 0) or 0)
    if count:
        logger.info("retention_alert_paging_purged", count=count)
    return count
