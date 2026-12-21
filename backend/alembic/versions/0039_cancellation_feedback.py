"""self-serve cancellation feedback and retention outcomes

Revision ID: 0039_cancellation_feedback
Revises: 0038_payment_methods_credit_notes
Create Date: 2026-12-12

Sprint 3 keeps customers by learning why they leave. Every self-serve
cancellation writes one row here - the customer's reason, optional free text,
the save action the platform offered (pause until period end or a retention
discount), and whether the customer accepted it. Cancellations that complete
are recorded too, because a failed save is as informative as a successful one.

No money is moved by this table; it is a behavioural record joined to the
subscription and the customer.
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0039_cancellation_feedback"
down_revision = "0038_saved_methods_credit_notes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "cancellation_feedback",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("subscription_id", sa.Uuid(), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("reason", sa.String(length=32), nullable=False),
        sa.Column("feedback", sa.String(length=1000), nullable=True),
        sa.Column(
            "save_action",
            sa.String(length=32),
            server_default="none",
            nullable=False,
        ),
        sa.Column("offer_percent", sa.Integer(), nullable=True),
        sa.Column(
            "applied", sa.Boolean(), server_default=sa.text("false"), nullable=False
        ),
        sa.Column(
            "canceled", sa.Boolean(), server_default=sa.text("false"), nullable=False
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "reason IN ('too_expensive', 'missing_features', "
            "'switching_competitor', 'temporary_pause', 'other')",
            name="ck_cancellation_feedback_reason",
        ),
        sa.CheckConstraint(
            "save_action IN ('none', 'pause_one_month', 'retention_discount')",
            name="ck_cancellation_feedback_save_action",
        ),
        sa.CheckConstraint(
            "offer_percent IS NULL OR (offer_percent >= 0 AND offer_percent <= 100)",
            name="ck_cancellation_feedback_offer_percent",
        ),
        sa.ForeignKeyConstraint(
            ["subscription_id"],
            ["subscriptions.id"],
            name="cancellation_feedback_subscription_id_fkey",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["customer_id"],
            ["users.id"],
            name="cancellation_feedback_customer_id_fkey",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_cancellation_feedback_customer_created",
        "cancellation_feedback",
        ["customer_id", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_cancellation_feedback_reason_created",
        "cancellation_feedback",
        ["reason", "created_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_cancellation_feedback_reason_created",
        table_name="cancellation_feedback",
    )
    op.drop_index(
        "ix_cancellation_feedback_customer_created",
        table_name="cancellation_feedback",
    )
    op.drop_table("cancellation_feedback")
