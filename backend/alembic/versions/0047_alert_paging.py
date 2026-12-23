"""durable outbound alert paging queue

Revision ID: 0047_alert_paging
Revises: 0046_alert_events
Create Date: 2026-12-23

Sprint 4.1: optional outbound paging webhook for Alertmanager notifications.
Each newly ingested alert occurrence is copied into one durable delivery row
in the ingest transaction; the worker retries delivery with backoff after
commit. Paging failures never roll back alert ingestion, and an unset
ALERT_PAGING_WEBHOOK_URL leaves the table empty.
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0047_alert_paging"
down_revision = "0046_alert_events"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "alert_paging_deliveries",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("alert_event_id", sa.Uuid(), nullable=False),
        sa.Column("target_url", sa.String(length=2048), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "available_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("response_status", sa.Integer(), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["alert_event_id"], ["alert_events.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "alert_event_id", name="uq_alert_paging_deliveries_event"
        ),
    )
    op.create_index(
        "ix_alert_paging_deliveries_status_available",
        "alert_paging_deliveries",
        ["status", "available_at"],
    )
    op.create_index(
        "ix_alert_paging_deliveries_created_at",
        "alert_paging_deliveries",
        ["created_at"],
    )
    # The model declares a non-native Enum on status; Alembic stores it as
    # varchar(20) and the SQLAlchemy Enum validation keeps values in range.


def downgrade() -> None:
    op.drop_index(
        "ix_alert_paging_deliveries_created_at",
        table_name="alert_paging_deliveries",
    )
    op.drop_index(
        "ix_alert_paging_deliveries_status_available",
        table_name="alert_paging_deliveries",
    )
    op.drop_table("alert_paging_deliveries")
