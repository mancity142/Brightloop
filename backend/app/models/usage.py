"""Usage events: raw metered facts, the input every predictive feature needs (Phase 63).

Until this table existed the platform had no record of *how much* a customer
actually consumed - only what they were charged. Churn signals ("usage drops"),
usage-based pricing and usage anomalies all read from here.

Rows are append-only facts, not derived state:

- One row is one reported measurement (a metric key, a whole-number quantity,
  and the instant it occurred), attributed to the subscription *and* customer.
- Nothing is aggregated at write time. Aggregation is a read-time query so a
  late-arriving backfill is counted exactly once and history stays auditable.
- ``restrict`` on delete is deliberate: usage is evidence. Deleting a
  subscription with recorded usage must fail loudly rather than cascade-silence
  the history under an existing invoice.

The ``(id, customer_id)`` unique constraint on ``subscriptions`` exists only so
this table can hold a composite foreign key; it makes a row whose customer does
not match its subscription impossible to insert, which keeps per-customer
aggregates from silently drifting.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class UsageEvent(Base):
    __tablename__ = "usage_events"
    __table_args__ = (
        # Metered quantities are positive. A zero row is a no-op that inflates
        # event counts; a negative row would silently credit consumption.
        CheckConstraint("quantity > 0", name="ck_usage_events_quantity_positive"),
        CheckConstraint(
            "length(metric_key) > 0", name="ck_usage_events_metric_key_present"
        ),
        # Idempotent ingestion: a client replaying a batch sends the same
        # idempotency key and the unique constraint makes the retry a no-op
        # (NULL keys stay distinct in Postgres, so they do not collide).
        UniqueConstraint(
            "subscription_id",
            "metric_key",
            "idempotency_key",
            name="uq_usage_events_idempotency",
        ),
        # The customer must be the subscription's customer. Enforced in the
        # database rather than only in the service layer so a bug (or a manual
        # import) cannot attribute one customer's consumption to another.
        ForeignKeyConstraint(
            ["subscription_id", "customer_id"],
            ["subscriptions.id", "subscriptions.customer_id"],
            name="fk_usage_events_subscription_customer",
            ondelete="RESTRICT",
        ),
        # Per-subscription trend: the query a usage-drop check runs.
        Index(
            "ix_usage_events_subscription_metric_occurred",
            "subscription_id",
            "metric_key",
            "occurred_at",
        ),
        # Per-customer trend across subscriptions (churn features).
        Index(
            "ix_usage_events_customer_occurred",
            "customer_id",
            "occurred_at",
        ),
        # Cross-customer metric volume (capacity and anomaly baselines).
        Index("ix_usage_events_metric_occurred", "metric_key", "occurred_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    # No column-level ForeignKey: the composite constraint below covers both
    # columns, and a second single-column FK would be redundant.
    subscription_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    customer_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    # Stable, lowercase, dot/colon/dash-separated name chosen by the caller,
    # e.g. ``api.calls`` or ``storage.gb_hours``. Validation lives in the
    # service; the database only rejects the empty string.
    metric_key: Mapped[str] = mapped_column(String(100), nullable=False)
    quantity: Mapped[int] = mapped_column(BigInteger, nullable=False)
    # When the usage happened (client clock, UTC), not when it was received.
    # Backfills are expected, so the service only rejects the future.
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    # Optional per-event dedupe key. Unique per (subscription, metric), so a
    # batch replay with the same keys inserts zero new rows.
    idempotency_key: Mapped[str | None] = mapped_column(String(200), nullable=True)
    # Where the measurement came from (``api`` today; ``import``/``gateway``
    # later). Kept for provenance, never used for billing decisions.
    source: Mapped[str] = mapped_column(
        String(32), nullable=False, default="api", server_default="api"
    )
