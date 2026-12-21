"""straight-line revenue recognition schedule

Revision ID: 0040_revenue_recognition
Revises: 0039_cancellation_feedback
Create Date: 2026-12-12

ASC 606 / IFRS 15: cash collected is not revenue earned. A prepaid annual or
multi-month invoice is mostly deferred when paid; this table records, one row
per calendar month of the invoice's service window, how much of the contract
was recognized that month and what balance remained deferred after it.

Rows are written once, when the invoice becomes paid, and derived from the
invoice's frozen period. A full refund that reopens the invoice deletes the
schedule in the same transaction, so recognized revenue never outlives the
cash that funded it.
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0040_revenue_recognition"
down_revision = "0039_cancellation_feedback"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "revenue_schedule_entries",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("invoice_id", sa.Uuid(), nullable=False),
        sa.Column("subscription_id", sa.Uuid(), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("period_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("period_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column("total_contract_minor", sa.BigInteger(), nullable=False),
        sa.Column("recognized_minor", sa.BigInteger(), nullable=False),
        sa.Column("deferred_minor", sa.BigInteger(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "recognized_minor >= 0",
            name="ck_revenue_schedule_recognized_non_negative",
        ),
        sa.CheckConstraint(
            "deferred_minor >= 0",
            name="ck_revenue_schedule_deferred_non_negative",
        ),
        sa.CheckConstraint(
            "total_contract_minor >= 0",
            name="ck_revenue_schedule_total_non_negative",
        ),
        sa.ForeignKeyConstraint(
            ["invoice_id"],
            ["invoices.id"],
            name="revenue_schedule_entries_invoice_id_fkey",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["subscription_id"],
            ["subscriptions.id"],
            name="revenue_schedule_entries_subscription_id_fkey",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["customer_id"],
            ["users.id"],
            name="revenue_schedule_entries_customer_id_fkey",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "invoice_id",
            "period_start",
            name="uq_revenue_schedule_invoice_period",
        ),
    )
    op.create_index(
        "ix_revenue_schedule_entries_invoice_id",
        "revenue_schedule_entries",
        ["invoice_id"],
        unique=False,
    )
    op.create_index(
        "ix_revenue_schedule_entries_subscription_id",
        "revenue_schedule_entries",
        ["subscription_id"],
        unique=False,
    )
    op.create_index(
        "ix_revenue_schedule_entries_customer_id",
        "revenue_schedule_entries",
        ["customer_id"],
        unique=False,
    )
    op.create_index(
        "ix_revenue_schedule_customer_period",
        "revenue_schedule_entries",
        ["customer_id", "period_start"],
        unique=False,
    )
    op.create_index(
        "ix_revenue_schedule_period",
        "revenue_schedule_entries",
        ["period_start"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_revenue_schedule_period", table_name="revenue_schedule_entries"
    )
    op.drop_index(
        "ix_revenue_schedule_customer_period",
        table_name="revenue_schedule_entries",
    )
    op.drop_index(
        "ix_revenue_schedule_entries_customer_id",
        table_name="revenue_schedule_entries",
    )
    op.drop_index(
        "ix_revenue_schedule_entries_subscription_id",
        table_name="revenue_schedule_entries",
    )
    op.drop_index(
        "ix_revenue_schedule_entries_invoice_id",
        table_name="revenue_schedule_entries",
    )
    op.drop_table("revenue_schedule_entries")
