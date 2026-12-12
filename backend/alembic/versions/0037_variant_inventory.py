"""variants as an inventory/seat dimension

Revision ID: 0037_variant_inventory
Revises: 0036_invoice_payment_ops
Create Date: 2026-12-11

Phase 78 closes the Sprint 2 accepted limitation: a variant is no longer only
a price/presentation delta. A variant can now declare how many seats one sold
unit consumes, whether its stock is limited, and the current stock on hand.

- ``stock_movements`` is an append-only ledger: the balance only changes by
  appending a movement, and a trigger rejects UPDATE, DELETE and TRUNCATE.
- quotes, subscriptions and invoice line items freeze ``seats_per_unit`` and
  ``seats_total`` so a later catalogue edit cannot resize an issued document
  or an existing reservation.
- existing rows keep the old behaviour: ``seats_per_unit = 1``,
  ``seats_total = quantity`` and ``track_inventory = false`` (unlimited).

Live subscriptions are reservations derived from ``subscriptions.seats_total``;
they are never stock movements. Cancelling or expiring a subscription releases
its seats without rewriting the ledger.
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0037_variant_inventory"
down_revision = "0036_invoice_payment_ops"
branch_labels = None
depends_on = None


_STOCK_LEDGER_FUNCTION = """
CREATE OR REPLACE FUNCTION stock_movements_append_only() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION
        'stock_movements is append-only: % is forbidden', TG_OP;
    RETURN NULL;
END;
$$;
""".strip()


def upgrade() -> None:
    # -- Variant inventory fields ----------------------------------------
    op.add_column(
        "product_variants",
        sa.Column("seats_per_unit", sa.Integer(), server_default="1", nullable=False),
    )
    op.add_column(
        "product_variants",
        sa.Column(
            "track_inventory",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
    )
    op.add_column(
        "product_variants",
        sa.Column(
            "stock_on_hand", sa.Integer(), server_default="0", nullable=False
        ),
    )
    op.create_check_constraint(
        "ck_product_variants_seats_per_unit",
        "product_variants",
        "seats_per_unit >= 1",
    )
    op.create_check_constraint(
        "ck_product_variants_stock_non_negative",
        "product_variants",
        "stock_on_hand >= 0",
    )

    # -- Frozen seat snapshots on documents -------------------------------
    op.add_column(
        "subscriptions",
        sa.Column("seats_per_unit", sa.Integer(), server_default="1", nullable=False),
    )
    op.add_column(
        "subscriptions",
        sa.Column("seats_total", sa.BigInteger(), server_default="0", nullable=False),
    )
    op.create_check_constraint(
        "ck_subscriptions_seats_per_unit",
        "subscriptions",
        "seats_per_unit >= 1",
    )
    op.create_check_constraint(
        "ck_subscriptions_seats_total", "subscriptions", "seats_total >= 0"
    )

    op.add_column(
        "quotes",
        sa.Column("seats_per_unit", sa.Integer(), server_default="1", nullable=False),
    )
    op.add_column(
        "quotes",
        sa.Column("seats_total", sa.BigInteger(), server_default="0", nullable=False),
    )
    op.create_check_constraint(
        "ck_quotes_seats_per_unit", "quotes", "seats_per_unit >= 1"
    )
    op.create_check_constraint("ck_quotes_seats_total", "quotes", "seats_total >= 0")

    op.add_column(
        "quote_line_items",
        sa.Column("seats_per_unit", sa.Integer(), server_default="1", nullable=False),
    )
    op.add_column(
        "quote_line_items",
        sa.Column("seats_total", sa.BigInteger(), server_default="0", nullable=False),
    )
    op.create_check_constraint(
        "ck_quote_line_items_seats_per_unit",
        "quote_line_items",
        "seats_per_unit >= 1",
    )
    op.create_check_constraint(
        "ck_quote_line_items_seats_total",
        "quote_line_items",
        "seats_total >= 0",
    )

    op.add_column(
        "invoice_line_items",
        sa.Column("seats_per_unit", sa.Integer(), server_default="0", nullable=False),
    )
    op.add_column(
        "invoice_line_items",
        sa.Column("seats_total", sa.BigInteger(), server_default="0", nullable=False),
    )
    op.create_check_constraint(
        "ck_invoice_line_items_seats_per_unit",
        "invoice_line_items",
        "seats_per_unit >= 0",
    )
    op.create_check_constraint(
        "ck_invoice_line_items_seats_total",
        "invoice_line_items",
        "seats_total >= 0",
    )

    # Backfill the old price-only behaviour.
    op.execute(
        "UPDATE subscriptions SET seats_total = quantity * seats_per_unit"
    )
    op.execute("UPDATE quotes SET seats_total = quantity * seats_per_unit")
    op.execute(
        "UPDATE quote_line_items SET seats_total = quantity * seats_per_unit"
    )
    op.execute(
        """
        UPDATE invoice_line_items AS ili
        SET seats_per_unit = CASE
                WHEN i.kind = 'subscription' AND ili.metric_key IS NULL THEN 1
                ELSE 0
            END,
            seats_total = CASE
                WHEN i.kind = 'subscription' AND ili.metric_key IS NULL
                    THEN ili.quantity
                ELSE 0
            END
        FROM invoices AS i
        WHERE i.id = ili.invoice_id
        """
    )

    # -- Append-only stock ledger -----------------------------------------
    op.create_table(
        "stock_movements",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("variant_id", sa.Uuid(), nullable=False),
        sa.Column("delta", sa.Integer(), nullable=False),
        sa.Column("stock_after", sa.Integer(), nullable=False),
        sa.Column("reason", sa.String(length=20), nullable=False),
        sa.Column("note", sa.String(length=500), nullable=True),
        sa.Column("created_by_id", sa.Uuid(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "delta <> 0", name="ck_stock_movements_delta_non_zero"
        ),
        sa.CheckConstraint(
            "stock_after >= 0",
            name="ck_stock_movements_balance_non_negative",
        ),
        sa.CheckConstraint(
            "reason IN ('initial', 'restock', 'correction', 'write_off')",
            name="ck_stock_movements_reason",
        ),
        sa.ForeignKeyConstraint(
            ["variant_id"],
            ["product_variants.id"],
            name="fk_stock_movements_variant",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["created_by_id"],
            ["users.id"],
            name="fk_stock_movements_created_by",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_stock_movements_variant_id",
        "stock_movements",
        ["variant_id"],
        unique=False,
    )
    op.create_index(
        "ix_stock_movements_variant_created",
        "stock_movements",
        ["variant_id", "created_at"],
        unique=False,
    )

    op.execute(_STOCK_LEDGER_FUNCTION)
    op.execute(
        "CREATE TRIGGER stock_movements_append_only "
        "BEFORE UPDATE OR DELETE ON stock_movements "
        "FOR EACH ROW EXECUTE FUNCTION stock_movements_append_only()"
    )
    op.execute(
        "CREATE TRIGGER stock_movements_no_truncate "
        "BEFORE TRUNCATE ON stock_movements "
        "FOR EACH STATEMENT EXECUTE FUNCTION stock_movements_append_only()"
    )


def downgrade() -> None:
    op.execute(
        "DROP TRIGGER IF EXISTS stock_movements_no_truncate ON stock_movements"
    )
    op.execute(
        "DROP TRIGGER IF EXISTS stock_movements_append_only ON stock_movements"
    )
    op.execute("DROP FUNCTION IF EXISTS stock_movements_append_only()")
    op.drop_index(
        "ix_stock_movements_variant_created", table_name="stock_movements"
    )
    op.drop_index("ix_stock_movements_variant_id", table_name="stock_movements")
    op.drop_table("stock_movements")

    op.drop_constraint(
        "ck_invoice_line_items_seats_total", "invoice_line_items", type_="check"
    )
    op.drop_constraint(
        "ck_invoice_line_items_seats_per_unit",
        "invoice_line_items",
        type_="check",
    )
    op.drop_column("invoice_line_items", "seats_total")
    op.drop_column("invoice_line_items", "seats_per_unit")

    op.drop_constraint(
        "ck_quote_line_items_seats_total", "quote_line_items", type_="check"
    )
    op.drop_constraint(
        "ck_quote_line_items_seats_per_unit", "quote_line_items", type_="check"
    )
    op.drop_column("quote_line_items", "seats_total")
    op.drop_column("quote_line_items", "seats_per_unit")

    op.drop_constraint("ck_quotes_seats_total", "quotes", type_="check")
    op.drop_constraint("ck_quotes_seats_per_unit", "quotes", type_="check")
    op.drop_column("quotes", "seats_total")
    op.drop_column("quotes", "seats_per_unit")

    op.drop_constraint(
        "ck_subscriptions_seats_total", "subscriptions", type_="check"
    )
    op.drop_constraint(
        "ck_subscriptions_seats_per_unit", "subscriptions", type_="check"
    )
    op.drop_column("subscriptions", "seats_total")
    op.drop_column("subscriptions", "seats_per_unit")

    op.drop_constraint(
        "ck_product_variants_stock_non_negative",
        "product_variants",
        type_="check",
    )
    op.drop_constraint(
        "ck_product_variants_seats_per_unit",
        "product_variants",
        type_="check",
    )
    op.drop_column("product_variants", "stock_on_hand")
    op.drop_column("product_variants", "track_inventory")
    op.drop_column("product_variants", "seats_per_unit")
