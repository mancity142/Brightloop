"""alertmanager notification log

Revision ID: 0046_alert_events
Revises: 0045_login_lockouts
Create Date: 2026-12-22

Sprint 4: record Alertmanager webhook notifications so fired and resolved
alerts are visible (and queryable) in the admin API instead of being
delivered only to a mailbox or dropped. Dedup is a database constraint on
``(fingerprint, status, starts_at)``; repeated notifications of the same
active alert are skipped by ``ON CONFLICT DO NOTHING``.
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0046_alert_events"
down_revision = "0045_login_lockouts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "alert_events",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("seq", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("receiver", sa.String(length=128), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("alertname", sa.String(length=255), nullable=False),
        sa.Column("severity", sa.String(length=64), nullable=True),
        sa.Column("fingerprint", sa.String(length=128), nullable=False),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ends_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("group_key", sa.String(length=512), nullable=True),
        sa.Column(
            "labels",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "annotations",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("generator_url", sa.Text(), nullable=True),
        sa.Column(
            "received_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('firing', 'resolved')", name="ck_alert_events_status"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "fingerprint", "status", "starts_at", name="uq_alert_events_dedup"
        ),
    )
    op.create_index("ix_alert_events_received_at", "alert_events", ["received_at"])
    op.create_index(
        "ix_alert_events_alertname_received_at",
        "alert_events",
        ["alertname", "received_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_alert_events_alertname_received_at", table_name="alert_events")
    op.drop_index("ix_alert_events_received_at", table_name="alert_events")
    op.drop_table("alert_events")
