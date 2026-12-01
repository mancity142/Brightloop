"""usage events: raw metered facts per subscription and customer

Revision ID: 0020_usage_events
Revises: 0019_status_checks
Create Date: 2026-12-01

Phase 63: the metering foundation. Before this table the platform knew what a
customer was charged but never how much they consumed; churn signals,
usage-based pricing and usage anomalies all need the raw facts.

Two structural choices are enforced by the database, not only by services:

- ``quantity > 0`` - a zero row inflates event counts, a negative row credits
  consumption.
- a composite foreign key ``(subscription_id, customer_id)`` referencing
  ``subscriptions(id, customer_id)`` - a usage row can never be attributed to a
  customer other than its subscription's owner. The supporting unique
  constraint is added to ``subscriptions`` here.
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0020_usage_events"
down_revision = "0019_status_checks"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_unique_constraint(
        "uq_subscriptions_id_customer",
        "subscriptions",
        ["id", "customer_id"],
    )

    op.create_table(
        "usage_events",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("subscription_id", sa.Uuid(), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("metric_key", sa.String(length=100), nullable=False),
        sa.Column("quantity", sa.BigInteger(), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "recorded_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("idempotency_key", sa.String(length=200), nullable=True),
        sa.Column(
            "source", sa.String(length=32), server_default="api", nullable=False
        ),
        sa.CheckConstraint(
            "quantity > 0", name="ck_usage_events_quantity_positive"
        ),
        sa.CheckConstraint(
            "length(metric_key) > 0", name="ck_usage_events_metric_key_present"
        ),
        sa.ForeignKeyConstraint(
            ["subscription_id", "customer_id"],
            ["subscriptions.id", "subscriptions.customer_id"],
            name="fk_usage_events_subscription_customer",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "subscription_id",
            "metric_key",
            "idempotency_key",
            name="uq_usage_events_idempotency",
        ),
    )
    op.create_index(
        "ix_usage_events_subscription_metric_occurred",
        "usage_events",
        ["subscription_id", "metric_key", "occurred_at"],
        unique=False,
    )
    op.create_index(
        "ix_usage_events_customer_occurred",
        "usage_events",
        ["customer_id", "occurred_at"],
        unique=False,
    )
    op.create_index(
        "ix_usage_events_metric_occurred",
        "usage_events",
        ["metric_key", "occurred_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_usage_events_metric_occurred", table_name="usage_events")
    op.drop_index("ix_usage_events_customer_occurred", table_name="usage_events")
    op.drop_index(
        "ix_usage_events_subscription_metric_occurred", table_name="usage_events"
    )
    op.drop_table("usage_events")
    op.drop_constraint(
        "uq_subscriptions_id_customer", "subscriptions", type_="unique"
    )
