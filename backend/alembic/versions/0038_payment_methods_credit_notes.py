"""saved payment methods and credit notes

Revision ID: 0038_saved_methods_credit_notes
Revises: 0037_variant_inventory
Create Date: 2026-12-12

Sprint 3 revenue recovery and accounting depth:

- ``payment_methods`` stores only tokenized gateway references (``pm_...``,
  card/token ids) plus non-sensitive display metadata. Raw card numbers, CVVs
  and bank credentials are never accepted by the API and have no column here.
- refunds become full credit notes: a proportional net/tax split and, once,
  an immutable ``billing_snapshot`` from which ``CN-000001.pdf`` renders.
- ``credit_note_lines`` carries the per-line reversal; refunds and their lines
  are frozen by triggers like issued invoices (``0031_invoice_immutability``).

The trigger SQL is pinned here on purpose: editing
``app.core.credit_note_immutability`` later must not silently change what this
migration installs.
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0038_saved_methods_credit_notes"
down_revision = "0037_variant_inventory"
branch_labels = None
depends_on = None


_CREDIT_NOTE_LINES_IMMUTABLE_FUNCTION = """
CREATE OR REPLACE FUNCTION credit_note_lines_immutable() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION
        'credit_note_lines is immutable: % is forbidden', TG_OP;
    RETURN NULL;
END;
$$;
""".strip()

_REFUNDS_IMMUTABLE_FUNCTION = """
CREATE OR REPLACE FUNCTION refunds_immutable() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION
        'refunds is immutable: % is forbidden', TG_OP;
    RETURN NULL;
END;
$$;
""".strip()


def upgrade() -> None:
    # -- Saved, tokenized payment methods --------------------------------
    op.create_table(
        "payment_methods",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("gateway", sa.String(length=30), nullable=False),
        sa.Column("gateway_customer_id", sa.String(length=255), nullable=True),
        sa.Column("gateway_method_id", sa.String(length=255), nullable=False),
        sa.Column("brand", sa.String(length=40), nullable=True),
        sa.Column("last4", sa.String(length=4), nullable=True),
        sa.Column("exp_month", sa.Integer(), nullable=True),
        sa.Column("exp_year", sa.Integer(), nullable=True),
        sa.Column(
            "is_default",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column(
            "status",
            sa.String(length=20),
            server_default="active",
            nullable=False,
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
        sa.CheckConstraint(
            "status IN ('active', 'removed')",
            name="ck_payment_methods_status",
        ),
        sa.CheckConstraint(
            "last4 IS NULL OR (length(last4) = 4 AND last4 ~ '^[0-9]{4}$')",
            name="ck_payment_methods_last4",
        ),
        sa.CheckConstraint(
            "exp_month IS NULL OR (exp_month >= 1 AND exp_month <= 12)",
            name="ck_payment_methods_exp_month",
        ),
        sa.CheckConstraint(
            "exp_year IS NULL OR (exp_year >= 2000 AND exp_year <= 2100)",
            name="ck_payment_methods_exp_year",
        ),
        sa.ForeignKeyConstraint(
            ["customer_id"],
            ["users.id"],
            name="payment_methods_customer_id_fkey",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "gateway",
            "gateway_method_id",
            name="uq_payment_methods_gateway_token",
        ),
    )
    op.create_index(
        "ix_payment_methods_customer_id",
        "payment_methods",
        ["customer_id"],
        unique=False,
    )
    op.create_index(
        "ix_payment_methods_customer_status",
        "payment_methods",
        ["customer_id", "status"],
        unique=False,
    )

    # -- Credit note header fields on refunds ----------------------------
    op.add_column(
        "refunds", sa.Column("gateway_refund_id", sa.String(length=255), nullable=True)
    )
    op.add_column(
        "refunds", sa.Column("subtotal_minor", sa.BigInteger(), nullable=True)
    )
    op.add_column("refunds", sa.Column("tax_minor", sa.BigInteger(), nullable=True))
    op.add_column(
        "refunds",
        sa.Column("billing_snapshot", postgresql.JSONB(), nullable=True),
    )
    op.create_check_constraint(
        "ck_refunds_subtotal_non_negative",
        "refunds",
        "subtotal_minor IS NULL OR subtotal_minor >= 0",
    )
    op.create_check_constraint(
        "ck_refunds_tax_non_negative",
        "refunds",
        "tax_minor IS NULL OR tax_minor >= 0",
    )

    # -- Immutable credit-note lines -------------------------------------
    op.create_table(
        "credit_note_lines",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("refund_id", sa.Uuid(), nullable=False),
        sa.Column("description", sa.String(length=500), nullable=False),
        sa.Column("quantity", sa.BigInteger(), nullable=False),
        sa.Column("unit_amount_minor", sa.BigInteger(), nullable=False),
        sa.Column("amount_minor", sa.BigInteger(), nullable=False),
        sa.Column("tax_minor", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.CheckConstraint(
            "quantity >= 0", name="ck_credit_note_lines_quantity_non_negative"
        ),
        sa.CheckConstraint(
            "amount_minor >= 0", name="ck_credit_note_lines_amount_non_negative"
        ),
        sa.CheckConstraint(
            "tax_minor >= 0", name="ck_credit_note_lines_tax_non_negative"
        ),
        sa.ForeignKeyConstraint(
            ["refund_id"],
            ["refunds.id"],
            name="credit_note_lines_refund_id_fkey",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_credit_note_lines_refund",
        "credit_note_lines",
        ["refund_id", "position"],
        unique=False,
    )

    # -- Freeze the documents --------------------------------------------
    op.execute(_CREDIT_NOTE_LINES_IMMUTABLE_FUNCTION)
    op.execute(_REFUNDS_IMMUTABLE_FUNCTION)
    op.execute(
        "CREATE TRIGGER credit_note_lines_immutable "
        "BEFORE UPDATE OR DELETE ON credit_note_lines "
        "FOR EACH ROW EXECUTE FUNCTION credit_note_lines_immutable()"
    )
    op.execute(
        "CREATE TRIGGER refunds_immutable "
        "BEFORE UPDATE OR DELETE ON refunds "
        "FOR EACH ROW EXECUTE FUNCTION refunds_immutable()"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS refunds_immutable ON refunds")
    op.execute(
        "DROP TRIGGER IF EXISTS credit_note_lines_immutable ON credit_note_lines"
    )
    op.execute("DROP FUNCTION IF EXISTS refunds_immutable()")
    op.execute("DROP FUNCTION IF EXISTS credit_note_lines_immutable()")

    op.drop_index("ix_credit_note_lines_refund", table_name="credit_note_lines")
    op.drop_table("credit_note_lines")

    op.drop_constraint("ck_refunds_tax_non_negative", "refunds", type_="check")
    op.drop_constraint("ck_refunds_subtotal_non_negative", "refunds", type_="check")
    op.drop_column("refunds", "billing_snapshot")
    op.drop_column("refunds", "tax_minor")
    op.drop_column("refunds", "subtotal_minor")
    op.drop_column("refunds", "gateway_refund_id")

    op.drop_index(
        "ix_payment_methods_customer_status", table_name="payment_methods"
    )
    op.drop_index("ix_payment_methods_customer_id", table_name="payment_methods")
    op.drop_table("payment_methods")
