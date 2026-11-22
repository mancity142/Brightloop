"""plan features and resolved entitlements

Revision ID: 0015_plan_features
Revises: 0014_subscription_overlap
Create Date: 2026-11-19

Phase 51: a plan now declares what it grants. The table is a template only;
a customer's effective entitlements are resolved from their live
subscriptions at read time, so nothing is duplicated and nothing drifts.
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0015_plan_features"
down_revision = "0014_subscription_overlap"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "plan_features",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("plan_id", sa.Uuid(), nullable=False),
        sa.Column("feature_key", sa.String(length=64), nullable=False),
        sa.Column("limit_value", sa.Integer(), nullable=True),
        sa.Column("description", sa.String(length=255), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "limit_value IS NULL OR limit_value >= 0",
            name="ck_plan_features_limit_non_negative",
        ),
        sa.ForeignKeyConstraint(["plan_id"], ["plans.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "plan_id", "feature_key", name="uq_plan_features_plan_key"
        ),
    )
    op.create_index(
        op.f("ix_plan_features_plan_id"), "plan_features", ["plan_id"], unique=False
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_plan_features_plan_id"), table_name="plan_features")
    op.drop_table("plan_features")
