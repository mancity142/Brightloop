"""performance indexes for 100k-row workloads

Revision ID: 0008_performance_indexes
Revises: 0007_payments
Create Date: 2026-11-12

Adds the composite/partial indexes the hot paths need once data volume grows
(see DECISIONS-020):
- customer-scoped lists with created/issued ordering (no filesort)
- partial open-invoice due-date index for the past-due scan and analytics
- payment revenue window (status + succeeded_at)
- renewal scan (active subscriptions by current_period_end)
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0008_performance_indexes"
down_revision = "0007_payments"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "ix_invoices_customer_issued", "invoices", ["customer_id", "issued_at"]
    )
    op.create_index(
        "ix_invoices_open_due",
        "invoices",
        ["due_date"],
        postgresql_where=sa.text("status = 'open'"),
    )
    op.create_index(
        "ix_payments_status_succeeded", "payments", ["status", "succeeded_at"]
    )
    op.create_index(
        "ix_subscriptions_customer_created",
        "subscriptions",
        ["customer_id", "created_at"],
    )
    op.create_index(
        "ix_subscriptions_active_period_end",
        "subscriptions",
        ["current_period_end"],
        postgresql_where=sa.text("status = 'active'"),
    )
    op.create_index(
        "ix_quotes_customer_created", "quotes", ["customer_id", "created_at"]
    )


def downgrade() -> None:
    op.drop_index("ix_quotes_customer_created", table_name="quotes")
    op.drop_index(
        "ix_subscriptions_active_period_end",
        table_name="subscriptions",
        postgresql_where=sa.text("status = 'active'"),
    )
    op.drop_index("ix_subscriptions_customer_created", table_name="subscriptions")
    op.drop_index("ix_payments_status_succeeded", table_name="payments")
    op.drop_index(
        "ix_invoices_open_due",
        table_name="invoices",
        postgresql_where=sa.text("status = 'open'"),
    )
    op.drop_index("ix_invoices_customer_issued", table_name="invoices")
