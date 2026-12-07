"""database-enforced immutability for issued invoices and line items

Revision ID: 0031_invoice_immutability
Revises: 0030_usage_period_cursor
Create Date: 2026-12-06

Phase 74: invoice snapshots were immutable by application convention only, so
a direct ``UPDATE invoices SET billing_snapshot = ...`` could still rewrite an
issued document. The trigger now rejects that, rejects DELETE, and rejects any
UPDATE that changes a field other than the lifecycle/courtesy fields payments,
refunds, voiding and the dunning clock need. ``billing_snapshot`` is write-once
at issuance; a rewrite after it is frozen is allowed only under the
transaction-local ``app.invoice_snapshot_erasure = 'on'`` setting that GDPR
erasure sets to anonymize the customer block. Line items reject UPDATE/DELETE
outright.

The function SQL is pinned here on purpose, like ``0018_audit_log``: editing
``app.core.invoice_immutability`` for a later phase must not silently change
what this migration installs.
"""
from __future__ import annotations

from alembic import op


revision = "0031_invoice_immutability"
down_revision = "0030_usage_period_cursor"
branch_labels = None
depends_on = None


_INVOICE_DOCUMENT_IMMUTABLE_FUNCTION = """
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

_INVOICE_LINE_ITEM_IMMUTABLE_FUNCTION = """
CREATE OR REPLACE FUNCTION invoice_line_item_immutable() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION
        'invoice line items are immutable: % is forbidden', TG_OP;
    RETURN NULL;
END;
$$;
""".strip()


def upgrade() -> None:
    op.execute(_INVOICE_DOCUMENT_IMMUTABLE_FUNCTION)
    op.execute(_INVOICE_LINE_ITEM_IMMUTABLE_FUNCTION)
    op.execute(
        "CREATE TRIGGER invoices_immutable "
        "BEFORE UPDATE OR DELETE ON invoices "
        "FOR EACH ROW EXECUTE FUNCTION invoice_document_immutable()"
    )
    op.execute(
        "CREATE TRIGGER invoice_line_items_immutable "
        "BEFORE UPDATE OR DELETE ON invoice_line_items "
        "FOR EACH ROW EXECUTE FUNCTION invoice_line_item_immutable()"
    )


def downgrade() -> None:
    op.execute(
        "DROP TRIGGER IF EXISTS invoice_line_items_immutable "
        "ON invoice_line_items"
    )
    op.execute("DROP TRIGGER IF EXISTS invoices_immutable ON invoices")
    op.execute("DROP FUNCTION IF EXISTS invoice_line_item_immutable()")
    op.execute("DROP FUNCTION IF EXISTS invoice_document_immutable()")
