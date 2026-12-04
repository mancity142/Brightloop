"""usage-based pricing: metered prices and usage charges

Revision ID: 0025_usage_pricing
Revises: 0024_copilot_actions
Create Date: 2026-12-03

Phase 68: usage facts were recorded but never priced. Add a metered price per
plan/currency/metric with a per-period free allowance, and a usage-charge row
that links a closed usage window to the invoice it produced. The charge row is
the idempotency key for metered billing.

Invoices gain a ``kind`` so a usage invoice is distinguishable from a
subscription or proration invoice, and line items gain a nullable
``metric_key`` plus a widened quantity (metered lines can exceed 2^31 units).
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0025_usage_pricing"
down_revision = "0024_copilot_actions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "usage_prices",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("plan_id", sa.Uuid(), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("metric_key", sa.String(length=100), nullable=False),
        sa.Column("unit_amount_minor", sa.BigInteger(), nullable=False),
        sa.Column(
            "included_quantity",
            sa.BigInteger(),
            server_default="0",
            nullable=False,
        ),
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "unit_amount_minor > 0", name="ck_usage_prices_unit_positive"
        ),
        sa.CheckConstraint(
            "included_quantity >= 0",
            name="ck_usage_prices_included_non_negative",
        ),
        sa.CheckConstraint(
            "length(metric_key) > 0", name="ck_usage_prices_metric_present"
        ),
        sa.ForeignKeyConstraint(
            ["plan_id"], ["plans.id"],
            name="fk_usage_prices_plan", ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_usage_prices_plan_id", "usage_prices", ["plan_id"], unique=False
    )
    op.create_index(
        "uq_usage_prices_plan_currency_metric_active",
        "usage_prices",
        ["plan_id", "currency", "metric_key"],
        unique=True,
        postgresql_where=sa.text("archived_at IS NULL"),
    )

    op.create_table(
        "usage_charges",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("invoice_id", sa.Uuid(), nullable=False),
        sa.Column("subscription_id", sa.Uuid(), nullable=False),
        sa.Column("usage_price_id", sa.Uuid(), nullable=False),
        sa.Column("metric_key", sa.String(length=100), nullable=False),
        sa.Column("period_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("period_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column("quantity", sa.BigInteger(), nullable=False),
        sa.Column("included_quantity", sa.BigInteger(), nullable=False),
        sa.Column("billable_quantity", sa.BigInteger(), nullable=False),
        sa.Column("unit_amount_minor", sa.BigInteger(), nullable=False),
        sa.Column("amount_minor", sa.BigInteger(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "quantity > 0", name="ck_usage_charges_quantity_positive"
        ),
        sa.CheckConstraint(
            "included_quantity >= 0",
            name="ck_usage_charges_included_non_negative",
        ),
        sa.CheckConstraint(
            "billable_quantity > 0", name="ck_usage_charges_billable_positive"
        ),
        sa.CheckConstraint(
            "unit_amount_minor > 0", name="ck_usage_charges_unit_positive"
        ),
        sa.CheckConstraint(
            "amount_minor > 0", name="ck_usage_charges_amount_positive"
        ),
        sa.ForeignKeyConstraint(
            ["invoice_id"], ["invoices.id"],
            name="fk_usage_charges_invoice", ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["subscription_id"], ["subscriptions.id"],
            name="fk_usage_charges_subscription", ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["usage_price_id"], ["usage_prices.id"],
            name="fk_usage_charges_price", ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "subscription_id",
            "metric_key",
            "period_start",
            "period_end",
            name="uq_usage_charges_window",
        ),
    )
    op.create_index(
        "ix_usage_charges_invoice", "usage_charges", ["invoice_id"], unique=False
    )
    op.create_index(
        "ix_usage_charges_subscription_created",
        "usage_charges",
        ["subscription_id", "created_at"],
        unique=False,
    )

    op.add_column(
        "invoices",
        sa.Column(
            "kind",
            sa.String(length=20),
            server_default="subscription",
            nullable=False,
        ),
    )
    op.create_check_constraint(
        "ck_invoices_kind",
        "invoices",
        "kind IN ('subscription', 'proration', 'usage')",
    )
    op.add_column(
        "invoice_line_items",
        sa.Column("metric_key", sa.String(length=100), nullable=True),
    )
    op.alter_column(
        "invoice_line_items",
        "quantity",
        existing_type=sa.Integer(),
        type_=sa.BigInteger(),
        existing_nullable=False,
    )


def downgrade() -> None:
    op.alter_column(
        "invoice_line_items",
        "quantity",
        existing_type=sa.BigInteger(),
        type_=sa.Integer(),
        existing_nullable=False,
    )
    op.drop_column("invoice_line_items", "metric_key")
    op.drop_constraint("ck_invoices_kind", "invoices", type_="check")
    op.drop_column("invoices", "kind")
    op.drop_index(
        "ix_usage_charges_subscription_created", table_name="usage_charges"
    )
    op.drop_index("ix_usage_charges_invoice", table_name="usage_charges")
    op.drop_table("usage_charges")
    op.drop_index(
        "uq_usage_prices_plan_currency_metric_active", table_name="usage_prices"
    )
    op.drop_index("ix_usage_prices_plan_id", table_name="usage_prices")
    op.drop_table("usage_prices")
