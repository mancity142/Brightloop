"""Durable outbound alert paging deliveries (Sprint 4.1).

The Alertmanager receiver records every new notification in ``alert_events``
and, when an outbound paging webhook is configured, writes one delivery row
per new event in the same transaction. The worker drains due rows with
backoff and retries after commit, so a paging endpoint outage can never reject
or roll back alert ingestion. Paging is operational telemetry: these rows are
not audited financial state and hold no customer data beyond the alert's own
infrastructure labels.
"""

from __future__ import annotations

import enum
import uuid
from datetime import datetime

from sqlalchemy import (
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class AlertPagingStatus(enum.StrEnum):
    pending = "pending"
    sending = "sending"
    succeeded = "succeeded"
    dead = "dead"


class AlertPagingDelivery(Base):
    __tablename__ = "alert_paging_deliveries"
    __table_args__ = (
        UniqueConstraint(
            "alert_event_id", name="uq_alert_paging_deliveries_event"
        ),
        Index(
            "ix_alert_paging_deliveries_status_available",
            "status",
            "available_at",
        ),
        Index("ix_alert_paging_deliveries_created_at", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    alert_event_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("alert_events.id", ondelete="CASCADE"), nullable=False
    )
    # Snapshot of the configured target when the alert was ingested, so a
    # later env change only affects new notifications.
    target_url: Mapped[str] = mapped_column(String(2048), nullable=False)
    status: Mapped[AlertPagingStatus] = mapped_column(
        Enum(
            AlertPagingStatus,
            native_enum=False,
            length=20,
            values_callable=lambda e: [m.value for m in e],
        ),
        default=AlertPagingStatus.pending,
        nullable=False,
    )
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    available_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    claimed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    response_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    delivered_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
