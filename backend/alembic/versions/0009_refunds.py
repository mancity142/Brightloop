"""refunds

Revision ID: 0009_refunds
Revises: 0008_performance_indexes
Create Date: 2026-11-14

Staff-recorded refunds against succeeded payments (DECISIONS-028). One row
per FIFO allocation; sequential credit-note numbers via document_counters.
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0009_refunds"
down_revision = "0008_performance_indexes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "refunds",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("number", sa.String(length=20), nullable=False),
        sa.Column("invoice_id", sa.Uuid(), nullable=False),
        sa.Column("payment_id", sa.Uuid(), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("gateway", sa.String(length=30), nullable=False),
        sa.Column("gateway_payment_id", sa.String(length=255), nullable=True),
        sa.Column("amount_minor", sa.BigInteger(), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("reason", sa.String(length=500), nullable=True),
        sa.Column("created_by_id", sa.Uuid(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["created_by_id"], ["users.id"]),
        sa.ForeignKeyConstraint(["customer_id"], ["users.id"]),
        sa.ForeignKeyConstraint(["invoice_id"], ["invoices.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["payment_id"], ["payments.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("number"),
    )
    op.create_index("ix_refunds_invoice_created", "refunds", ["invoice_id", "created_at"])
    op.create_index("ix_refunds_customer_created", "refunds", ["customer_id", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_refunds_customer_created", table_name="refunds")
    op.drop_index("ix_refunds_invoice_created", table_name="refunds")
    op.drop_table("refunds")
