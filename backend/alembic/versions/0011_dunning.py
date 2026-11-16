"""dunning attempts

Revision ID: 0011_dunning
Revises: 0010_reconciliation
Create Date: 2026-11-16

The dunning ladder (Stage D Phase 27): one row per collection step per
invoice; (invoice_id, attempt_number) is unique so a re-run cannot
double-notify.
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0011_dunning"
down_revision = "0010_reconciliation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "dunning_attempts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("invoice_id", sa.Uuid(), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("attempt_number", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=20), nullable=False),
        sa.Column("email_sent", sa.Boolean(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["customer_id"], ["users.id"]),
        sa.ForeignKeyConstraint(["invoice_id"], ["invoices.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "invoice_id", "attempt_number", name="uq_dunning_invoice_step"
        ),
    )
    op.create_index(
        "ix_dunning_customer_created",
        "dunning_attempts",
        ["customer_id", "created_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_dunning_customer_created", table_name="dunning_attempts")
    op.drop_table("dunning_attempts")
