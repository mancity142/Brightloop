"""one recurring invoice per subscription billing period

Revision ID: 0032_invoice_period_uniqueness
Revises: 0031_invoice_immutability
Create Date: 2026-12-08

Phase 76: the billing cycle holds a subscription row lock and advances the
period in the same transaction, but the database did not forbid two recurring
invoices for the same ``(subscription_id, period_start, period_end)``. A bug,
a manual retry after a partial rollback or a future caller could therefore
issue a duplicate period invoice.

The index is partial on ``kind = 'subscription'``: usage and proration
invoices legitimately cover (part of) the same period as the recurring
invoice, so they must remain insertable.
"""
from __future__ import annotations

from alembic import op


revision = "0032_invoice_period_uniqueness"
down_revision = "0031_invoice_immutability"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "uq_invoices_subscription_period",
        "invoices",
        ["subscription_id", "period_start", "period_end"],
        unique=True,
        postgresql_where="kind = 'subscription'",
    )


def downgrade() -> None:
    op.drop_index("uq_invoices_subscription_period", table_name="invoices")
