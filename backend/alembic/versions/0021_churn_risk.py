"""churn risk snapshots: one explainable score per customer per UTC day

Revision ID: 0021_churn_risk
Revises: 0020_usage_events
Create Date: 2026-12-01

Phase 64: persist the daily rule-based churn score. The feature is useful on
its own, but the table exists for a second reason: a time-ordered history of
prior beliefs is the training set a later model must beat (DECISIONS-073).

``(customer_id, snapshot_date)`` is unique so the daily job is idempotent, and
``score`` is CHECK-constrained to 0-100 so a bad rule cannot write a score the
UI would misrender. ``factors`` is JSONB: the explanation must survive a later
change to the scoring rules, so it is stored, not recomputed.
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0021_churn_risk"
down_revision = "0020_usage_events"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "churn_risk_snapshots",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("snapshot_date", sa.Date(), nullable=False),
        sa.Column("score", sa.Integer(), nullable=False),
        sa.Column("tier", sa.String(length=20), nullable=False),
        sa.Column(
            "factors",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
        ),
        sa.Column("action", sa.String(length=500), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "score >= 0 AND score <= 100", name="ck_churn_risk_score_range"
        ),
        sa.CheckConstraint(
            "tier IN ('low', 'watch', 'at_risk', 'critical')",
            name="ck_churn_risk_tier",
        ),
        sa.ForeignKeyConstraint(
            ["customer_id"],
            ["users.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "customer_id", "snapshot_date", name="uq_churn_risk_customer_day"
        ),
    )
    op.create_index(
        "ix_churn_risk_date_tier",
        "churn_risk_snapshots",
        ["snapshot_date", "tier"],
        unique=False,
    )
    op.create_index(
        "ix_churn_risk_customer_date",
        "churn_risk_snapshots",
        ["customer_id", "snapshot_date"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_churn_risk_customer_date", table_name="churn_risk_snapshots"
    )
    op.drop_index("ix_churn_risk_date_tier", table_name="churn_risk_snapshots")
    op.drop_table("churn_risk_snapshots")
