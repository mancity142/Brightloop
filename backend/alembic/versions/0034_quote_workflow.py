"""quotes: templates, multi-line offers, numbers and payment terms

Revision ID: 0034_quote_workflow
Revises: 0033_catalog_variants_plan_rules
Create Date: 2026-12-09

Sprint 2 quote workflow:
- reusable ``quote_templates`` and their line items,
- multi-line ``quote_line_items`` with per-line product/variant/tax snapshots,
- human-readable ``QT-000001`` numbers (backfilled for existing rows),
- variant and payment-terms snapshots on the quote header.

Legacy quotes have no line items; the backfill only assigns numbers, and the
service keeps creating one implicit line on new legacy-shaped requests.
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0034_quote_workflow"
down_revision = "0033_catalog_variants_plan_rules"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "quote_templates",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("default_plan_id", sa.Uuid(), nullable=True),
        sa.Column(
            "default_validity_days",
            sa.Integer(),
            server_default="30",
            nullable=False,
        ),
        sa.Column("default_payment_terms_days", sa.Integer(), nullable=True),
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
            ["default_plan_id"], ["plans.id"], name="fk_quote_templates_plan"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("name", name="quote_templates_name_key"),
    )

    op.create_table(
        "quote_template_line_items",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("template_id", sa.Uuid(), nullable=False),
        sa.Column("product_id", sa.Uuid(), nullable=False),
        sa.Column("variant_id", sa.Uuid(), nullable=True),
        sa.Column("description", sa.String(length=500), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("unit_amount_minor", sa.BigInteger(), nullable=False),
        sa.Column("tax_rate_id", sa.Uuid(), nullable=True),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["template_id"],
            ["quote_templates.id"],
            name="fk_quote_template_lines_template",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["product_id"],
            ["products.id"],
            name="fk_quote_template_lines_product",
        ),
        sa.ForeignKeyConstraint(
            ["variant_id"],
            ["product_variants.id"],
            name="fk_quote_template_lines_variant",
        ),
        sa.ForeignKeyConstraint(
            ["tax_rate_id"],
            ["tax_rates.id"],
            name="fk_quote_template_lines_tax",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_quote_template_line_items_template_id",
        "quote_template_line_items",
        ["template_id"],
        unique=False,
    )

    op.add_column(
        "quotes", sa.Column("number", sa.String(length=32), nullable=True)
    )
    op.add_column(
        "quotes", sa.Column("template_id", sa.Uuid(), nullable=True)
    )
    op.add_column(
        "quotes", sa.Column("variant_id", sa.Uuid(), nullable=True)
    )
    op.add_column(
        "quotes", sa.Column("variant_label", sa.String(length=255), nullable=True)
    )
    op.add_column(
        "quotes",
        sa.Column(
            "variant_price_adjustment_minor",
            sa.BigInteger(),
            server_default="0",
            nullable=False,
        ),
    )
    op.add_column(
        "quotes", sa.Column("payment_terms_days", sa.Integer(), nullable=True)
    )
    op.create_foreign_key(
        "fk_quotes_template", "quotes", "quote_templates", ["template_id"], ["id"]
    )
    op.create_foreign_key(
        "fk_quotes_variant", "quotes", "product_variants", ["variant_id"], ["id"]
    )
    op.create_unique_constraint("quotes_number_key", "quotes", ["number"])

    # Backfill human-readable numbers in creation order.
    op.execute(
        """
        WITH numbered AS (
            SELECT id,
                   row_number() OVER (ORDER BY created_at, id) AS rn
            FROM quotes
        )
        UPDATE quotes q
        SET number = 'QT-' || lpad(numbered.rn::text, 6, '0')
        FROM numbered
        WHERE q.id = numbered.id
        """
    )
    op.execute(
        """
        INSERT INTO document_counters (name, value)
        VALUES ('quote', (SELECT count(*) FROM quotes))
        ON CONFLICT (name) DO UPDATE
        SET value = GREATEST(document_counters.value, EXCLUDED.value)
        """
    )

    op.create_table(
        "quote_line_items",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("quote_id", sa.Uuid(), nullable=False),
        sa.Column("product_id", sa.Uuid(), nullable=True),
        sa.Column("variant_id", sa.Uuid(), nullable=True),
        sa.Column("description", sa.String(length=500), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("unit_amount_minor", sa.BigInteger(), nullable=False),
        sa.Column("tax_rate_id", sa.Uuid(), nullable=True),
        sa.Column(
            "tax_basis_points", sa.Integer(), server_default="0", nullable=False
        ),
        sa.Column(
            "line_subtotal_minor",
            sa.BigInteger(),
            server_default="0",
            nullable=False,
        ),
        sa.Column(
            "discount_minor", sa.BigInteger(), server_default="0", nullable=False
        ),
        sa.Column("tax_minor", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column(
            "line_total_minor", sa.BigInteger(), server_default="0", nullable=False
        ),
        sa.Column("variant_label", sa.String(length=255), nullable=True),
        sa.Column(
            "variant_price_adjustment_minor",
            sa.BigInteger(),
            server_default="0",
            nullable=False,
        ),
        sa.Column("position", sa.Integer(), server_default="0", nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["quote_id"],
            ["quotes.id"],
            name="fk_quote_line_items_quote",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["product_id"],
            ["products.id"],
            name="fk_quote_line_items_product",
        ),
        sa.ForeignKeyConstraint(
            ["variant_id"],
            ["product_variants.id"],
            name="fk_quote_line_items_variant",
        ),
        sa.ForeignKeyConstraint(
            ["tax_rate_id"],
            ["tax_rates.id"],
            name="fk_quote_line_items_tax",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_quote_line_items_quote_id",
        "quote_line_items",
        ["quote_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_quote_line_items_quote_id", table_name="quote_line_items"
    )
    op.drop_table("quote_line_items")

    op.execute("DELETE FROM document_counters WHERE name = 'quote'")
    op.drop_constraint("quotes_number_key", "quotes", type_="unique")
    op.drop_constraint("fk_quotes_variant", "quotes", type_="foreignkey")
    op.drop_constraint("fk_quotes_template", "quotes", type_="foreignkey")
    op.drop_column("quotes", "payment_terms_days")
    op.drop_column("quotes", "variant_price_adjustment_minor")
    op.drop_column("quotes", "variant_label")
    op.drop_column("quotes", "variant_id")
    op.drop_column("quotes", "template_id")
    op.drop_column("quotes", "number")

    op.drop_index(
        "ix_quote_template_line_items_template_id",
        table_name="quote_template_line_items",
    )
    op.drop_table("quote_template_line_items")
    op.drop_table("quote_templates")
