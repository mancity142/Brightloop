"""invoice/payment operations: send, variant lines, payment method and indexes

Revision ID: 0036_invoice_payment_ops
Revises: 0035_subscription_workflow
Create Date: 2026-12-09

Sprint 2 finance/AR work:
- explicit invoice send tracking (``sent_at``) and variant snapshots on
  invoice line items,
- manual/off-platform payment evidence (``payment_method``, backdated
  ``payment_date``),
- reporting indexes on payments, refunds and invoices,
- the invoice immutability trigger is widened to allow ``sent_at`` updates.

The trigger replacement is REQUIRED: 0031 froze every invoice column except a
small allow-list, so updating ``sent_at`` would otherwise raise. The downgrade
restores the exact 0031 function.
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0036_invoice_payment_ops"
down_revision = "0035_subscription_workflow"
branch_labels = None
depends_on = None


_INVOICE_IMMUTABLE_FUNCTION = """
CREATE OR REPLACE FUNCTION invoice_document_immutable() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    erasure_opt_in boolean;
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION
            'invoices are immutable financial documents: DELETE is forbidden';
    END IF;

    erasure_opt_in :=
        coalesce(current_setting('app.invoice_snapshot_erasure', true), '') = 'on';

    IF (to_jsonb(NEW) - ARRAY[
            'status', 'amount_paid_minor', 'paid_at', 'voided_at',
            'due_date', 'billing_snapshot', 'updated_at', 'sent_at'
        ])
       IS DISTINCT FROM
       (to_jsonb(OLD) - ARRAY[
            'status', 'amount_paid_minor', 'paid_at', 'voided_at',
            'due_date', 'billing_snapshot', 'updated_at', 'sent_at'
        ])
    THEN
        RAISE EXCEPTION
            'invoices are immutable financial documents: only lifecycle fields may change';
    END IF;

    IF NEW.billing_snapshot IS DISTINCT FROM OLD.billing_snapshot
       AND OLD.billing_snapshot IS NOT NULL
       AND NOT erasure_opt_in
    THEN
        RAISE EXCEPTION
            'invoices.billing_snapshot is frozen after issuance (GDPR erasure opt-in required)';
    END IF;

    RETURN NEW;
END;
$$;
""".strip()

_INVOICE_IMMUTABLE_FUNCTION_0031 = """
CREATE OR REPLACE FUNCTION invoice_document_immutable() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    erasure_opt_in boolean;
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION
            'invoices are immutable financial documents: DELETE is forbidden';
    END IF;

    erasure_opt_in :=
        coalesce(current_setting('app.invoice_snapshot_erasure', true), '') = 'on';

    IF (to_jsonb(NEW) - ARRAY[
            'status', 'amount_paid_minor', 'paid_at', 'voided_at',
            'due_date', 'billing_snapshot', 'updated_at'
        ])
       IS DISTINCT FROM
       (to_jsonb(OLD) - ARRAY[
            'status', 'amount_paid_minor', 'paid_at', 'voided_at',
            'due_date', 'billing_snapshot', 'updated_at'
        ])
    THEN
        RAISE EXCEPTION
            'invoices are immutable financial documents: only lifecycle fields may change';
    END IF;

    IF NEW.billing_snapshot IS DISTINCT FROM OLD.billing_snapshot
       AND OLD.billing_snapshot IS NOT NULL
       AND NOT erasure_opt_in
    THEN
        RAISE EXCEPTION
            'invoices.billing_snapshot is frozen after issuance (GDPR erasure opt-in required)';
    END IF;

    RETURN NEW;
END;
$$;
""".strip()


def upgrade() -> None:
    op.add_column(
        "invoices", sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column(
        "invoice_line_items",
        sa.Column("variant_label", sa.String(length=255), nullable=True),
    )
    op.add_column(
        "invoice_line_items",
        sa.Column(
            "variant_price_adjustment_minor",
            sa.BigInteger(),
            server_default="0",
            nullable=False,
        ),
    )
    op.create_index(
        "ix_invoices_issued_at", "invoices", ["issued_at"], unique=False
    )

    op.add_column(
        "payments", sa.Column("payment_method", sa.String(length=20), nullable=True)
    )
    op.add_column(
        "payments", sa.Column("payment_date", sa.DateTime(timezone=True), nullable=True)
    )
    op.create_check_constraint(
        "ck_payments_payment_method",
        "payments",
        "payment_method IS NULL OR payment_method IN "
        "('bank_transfer', 'cash', 'check', 'wire', 'card', 'upi', 'other')",
    )
    op.create_index(
        "ix_payments_customer_created",
        "payments",
        ["customer_id", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_refunds_payment_id", "refunds", ["payment_id"], unique=False
    )

    op.execute(_INVOICE_IMMUTABLE_FUNCTION)


def downgrade() -> None:
    op.execute(_INVOICE_IMMUTABLE_FUNCTION_0031)

    op.drop_index("ix_refunds_payment_id", table_name="refunds")
    op.drop_index("ix_payments_customer_created", table_name="payments")
    op.drop_constraint("ck_payments_payment_method", "payments", type_="check")
    op.drop_column("payments", "payment_date")
    op.drop_column("payments", "payment_method")

    op.drop_index("ix_invoices_issued_at", table_name="invoices")
    op.drop_column("invoice_line_items", "variant_price_adjustment_minor")
    op.drop_column("invoice_line_items", "variant_label")
    op.drop_column("invoices", "sent_at")
