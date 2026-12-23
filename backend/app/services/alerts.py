"""Alertmanager webhook ingestion (Sprint 4).

Alertmanager is the one place that knows whether the platform's alert rules
are firing or resolved. Until now a notification went only to a mailbox (or
nowhere) and the API kept no record: an operator could not ask "what fired
overnight, and what is still firing?" after the fact. This service records
each notification in ``alert_events`` and exposes a paginated read for staff.

Design notes:

- Authentication is a shared bearer token (``ALERT_WEBHOOK_TOKEN``) compared
  in constant time. An unset token disables the endpoint with 503 rather than
  accepting unauthenticated writes; a missing or wrong token is 401.
- The Alertmanager webhook v4 payload carries one or more alerts. Each alert
  becomes one row keyed for dedup by ``(fingerprint, status, starts_at)``.
  Alertmanager repeats an active alert on ``repeat_interval`` with the same
  fingerprint and start time, so repeats are dropped by
  ``ON CONFLICT DO NOTHING``. A RESOLVED notification has a different status
  and is stored as a new row.
- Go's zero ``endsAt`` (year 1) on firing alerts is stored as NULL.
- Payloads without a fingerprint get a deterministic digest of the sorted
  labels, so hand-built or older senders still deduplicate.
- This is an operational notification log, with an optional operator-configured
  durable outbound paging webhook (Sprint 4.1): new alerts enqueue deliveries
  in the ingest transaction, and the worker retries after commit. Paging is
  never required for ingestion or for recording alert history.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.core.errors import AuthenticationError, ServiceUnavailableError
from app.models.alert_event import AlertEvent
from app.schemas.alerts import AlertmanagerWebhook
from app.services.alert_paging import enqueue_alert_pages

_DEDUP_CONSTRAINT = "uq_alert_events_dedup"


@dataclass(frozen=True)
class IngestResult:
    received: int
    ingested: int
    duplicates: int


def authenticate_bearer(authorization: str | None, *, expected: str) -> None:
    """Require ``Authorization: Bearer <expected>`` unless disabled.

    Raises :class:`ServiceUnavailableError` when ``expected`` is empty (the
    receiver is disabled) and :class:`AuthenticationError` for a missing,
    malformed or wrong credential. The comparison is constant-time.
    """
    if not expected:
        raise ServiceUnavailableError(
            "The alert webhook receiver is disabled: ALERT_WEBHOOK_TOKEN is not configured.",
            details={"reason": "alert_webhook_disabled"},
        )
    if authorization is None or not authorization.startswith("Bearer "):
        raise AuthenticationError("Missing or invalid alert webhook token.")
    presented = authorization[len("Bearer ") :].strip()
    if not hmac.compare_digest(presented.encode("utf-8"), expected.encode("utf-8")):
        raise AuthenticationError("Missing or invalid alert webhook token.")


def _utc(value: datetime) -> datetime:
    """Normalise a parsed timestamp to timezone-aware UTC."""
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _go_zero(value: datetime | None) -> bool:
    """Alertmanager omits an end by sending Go's zero time (year 1)."""
    return value is None or value.year <= 1


def _fingerprint(alert_labels: dict[str, str], supplied: str | None) -> str:
    if supplied and supplied.strip():
        return supplied.strip()[:128]
    canonical = json.dumps(alert_labels, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def _clip(value: str | None, limit: int) -> str | None:
    if value is None:
        return None
    value = value.strip()
    return value[:limit] if value else None


class AlertService:
    def __init__(self, session: Session) -> None:
        self._session = session

    def ingest(self, payload: AlertmanagerWebhook) -> IngestResult:
        """Store every new alert occurrence in the notification; dedup in SQL."""
        receiver = _clip(payload.receiver, 128) or "alertmanager"
        group_key = _clip(payload.groupKey, 512)
        rows: list[dict[str, object]] = []
        for alert in payload.alerts:
            labels = {str(k): str(v) for k, v in alert.labels.items()}
            annotations = {str(k): str(v) for k, v in alert.annotations.items()}
            starts_at = _utc(alert.startsAt)
            ends_at = None if _go_zero(alert.endsAt) else _utc(alert.endsAt)  # type: ignore[arg-type]
            rows.append(
                {
                    "receiver": receiver,
                    "status": alert.status,
                    "alertname": _clip(labels.get("alertname"), 255) or "unknown",
                    "severity": _clip(labels.get("severity"), 64),
                    "fingerprint": _fingerprint(labels, alert.fingerprint),
                    "starts_at": starts_at,
                    "ends_at": ends_at,
                    "group_key": group_key,
                    "labels": labels,
                    "annotations": annotations,
                    "generator_url": _clip(alert.generatorURL, 2048),
                }
            )
        statement = (
            pg_insert(AlertEvent)
            .values(rows)
            .on_conflict_do_nothing(constraint=_DEDUP_CONSTRAINT)
            .returning(AlertEvent.id)
        )
        inserted_ids = list(self._session.execute(statement).scalars().all())
        if inserted_ids:
            enqueue_alert_pages(self._session, inserted_ids)
        inserted = len(inserted_ids)
        return IngestResult(
            received=len(rows),
            ingested=inserted,
            duplicates=len(rows) - inserted,
        )

    @staticmethod
    def list_events(
        session: Session,
        *,
        status: Literal["firing", "resolved"] | None = None,
        alertname: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[AlertEvent], int]:
        """Newest-first alert log, optionally filtered, with the full count."""
        filtered = select(AlertEvent.id)
        if status is not None:
            filtered = filtered.where(AlertEvent.status == status)
        if alertname:
            filtered = filtered.where(AlertEvent.alertname == alertname)
        total = (
            session.scalar(
                select(func.count()).select_from(filtered.subquery())
            )
            or 0
        )
        items = list(
            session.scalars(
                select(AlertEvent)
                .where(AlertEvent.id.in_(filtered))
                .order_by(AlertEvent.received_at.desc(), AlertEvent.seq.desc())
                .limit(limit)
                .offset(offset)
            )
        )
        return items, int(total)
