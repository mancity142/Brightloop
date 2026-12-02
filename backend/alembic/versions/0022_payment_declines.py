"""add decline evidence to payments

Revision ID: 0022_payment_declines
Revises: 0021_churn_risk
Create Date: 2026-12-02

Phase 65: a failed charge now keeps the gateway's reason and a classification
(soft / hard / no_retry) instead of only ``status='failed'``. Without the code,
dunning can only send the same fixed ladder regardless of why a card failed;
with it, the next action is specific and recovery can be measured per class.

The raw code is kept verbatim (bounded) and the class is stored separately:
a later change to the classification table must not rewrite history.
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0022_payment_declines"
down_revision = "0021_churn_risk"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "payments", sa.Column("decline_code", sa.String(length=50), nullable=True)
    )
    op.add_column(
        "payments",
        sa.Column("decline_class", sa.String(length=20), nullable=True),
    )
    op.add_column(
        "payments",
        sa.Column("decline_message", sa.String(length=500), nullable=True),
    )
    op.create_check_constraint(
        "ck_payments_decline_class",
        "payments",
        "decline_class IS NULL OR decline_class IN "
        "('soft', 'hard', 'no_retry')",
    )
    op.create_index(
        "ix_payments_decline_class_created",
        "payments",
        ["decline_class", "created_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_payments_decline_class_created", table_name="payments")
    op.drop_constraint("ck_payments_decline_class", "payments", type_="check")
    op.drop_column("payments", "decline_message")
    op.drop_column("payments", "decline_class")
    op.drop_column("payments", "decline_code")
