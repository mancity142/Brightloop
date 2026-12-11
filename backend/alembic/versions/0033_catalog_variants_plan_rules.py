"""catalog: product cost price, variants and plan sell rules

Revision ID: 0033_catalog_variants_plan_rules
Revises: 0032_invoice_period_uniqueness
Create Date: 2026-12-09

Sprint 2 of the MVP completion work: products gain a cost price for margin
reporting, products gain selectable variants (with a signed price adjustment)
and plans gain minimum-quantity / availability-window / auto-close rules.

All additions are backward compatible: existing products get a zero cost and
plans default to a minimum quantity of one with no availability window.
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0033_catalog_variants_plan_rules"
down_revision = "0032_invoice_period_uniqueness"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "products",
        sa.Column(
            "cost_price_minor",
            sa.BigInteger(),
            server_default="0",
            nullable=False,
        ),
    )

    op.create_table(
        "product_variants",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("product_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("attribute_name", sa.String(length=100), nullable=True),
        sa.Column("attribute_value", sa.String(length=255), nullable=True),
        sa.Column(
            "price_adjustment_minor",
            sa.BigInteger(),
            server_default="0",
            nullable=False,
        ),
        sa.Column(
            "is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False
        ),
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
        sa.ForeignKeyConstraint(
            ["product_id"],
            ["products.id"],
            name="fk_product_variants_product",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "product_id", "name", name="uq_product_variants_product_name"
        ),
    )
    op.create_index(
        "ix_product_variants_product_id",
        "product_variants",
        ["product_id"],
        unique=False,
    )
    op.create_index(
        "ix_product_variants_product_active",
        "product_variants",
        ["product_id", "is_active"],
        unique=False,
    )

    op.add_column(
        "plans",
        sa.Column(
            "minimum_quantity", sa.Integer(), server_default="1", nullable=False
        ),
    )
    op.add_column(
        "plans", sa.Column("valid_from", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column(
        "plans", sa.Column("valid_to", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column(
        "plans",
        sa.Column(
            "auto_close_on_end",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
    )
    op.create_check_constraint(
        "ck_plans_minimum_quantity", "plans", "minimum_quantity >= 1"
    )
    op.create_check_constraint(
        "ck_plans_availability_window",
        "plans",
        "valid_to IS NULL OR valid_from IS NULL OR valid_to > valid_from",
    )


def downgrade() -> None:
    op.drop_constraint("ck_plans_availability_window", "plans", type_="check")
    op.drop_constraint("ck_plans_minimum_quantity", "plans", type_="check")
    op.drop_column("plans", "auto_close_on_end")
    op.drop_column("plans", "valid_to")
    op.drop_column("plans", "valid_from")
    op.drop_column("plans", "minimum_quantity")

    op.drop_index(
        "ix_product_variants_product_active", table_name="product_variants"
    )
    op.drop_index(
        "ix_product_variants_product_id", table_name="product_variants"
    )
    op.drop_table("product_variants")

    op.drop_column("products", "cost_price_minor")
