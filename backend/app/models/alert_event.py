"""Alertmanager notification log (Sprint 4).

Every notification Alertmanager delivers to ``POST /api/v1/alerts/webhook`` is
recorded here, one row per alert occurrence. Rows are operational telemetry,
not money or customer state, so they are intentionally not in
``AUDITED_TABLES`` (the audit log stays a financial/privilege trail) and are
not part of GDPR customer erasure - alerts carry infrastructure labels only.

Deduplication is enforced by the database: Alertmanager repeats an active
alert on its ``repeat_interval`` with the same fingerprint and ``startsAt``,
so ``(fingerprint, status, starts_at)`` is unique and duplicates are skipped
with ``ON CONFLICT DO NOTHING``. A later RESOLVED notification for the same
alert is a different status and therefore a new row.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Identity,
    Index,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class AlertEvent(Base):
    __tablename__ = "alert_events"
    __table_args__ = (
        CheckConstraint(
            "status IN ('firing', 'resolved')",
            name="ck_alert_events_status",
        ),
        UniqueConstraint(
            "fingerprint",
            "status",
            "starts_at",
            name="uq_alert_events_dedup",
        ),
        Index("ix_alert_events_received_at", "received_at"),
        Index("ix_alert_events_alertname_received_at", "alertname", "received_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    # Insertion order. ``received_at`` can tie for deliveries handled in the
    # same microsecond, so the admin log orders by (received_at, seq).
    seq: Mapped[int] = mapped_column(BigInteger, Identity(), nullable=False)
    receiver: Mapped[str] = mapped_column(String(128), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    alertname: Mapped[str] = mapped_column(String(255), nullable=False)
    severity: Mapped[str | None] = mapped_column(String(64), nullable=True)
    fingerprint: Mapped[str] = mapped_column(String(128), nullable=False)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ends_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    group_key: Mapped[str | None] = mapped_column(String(512), nullable=True)
    labels: Mapped[dict[str, str]] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )
    annotations: Mapped[dict[str, str]] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )
    generator_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
