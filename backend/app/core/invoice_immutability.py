"""PostgreSQL DDL that makes issued invoices immutable financial documents.

Application code already froze ``billing_snapshot`` at issuance and rendered
only that object (Phase 56), but nothing stopped a direct SQL edit. Phase 74
moves the guarantee into the database:

- ``invoices_immutable`` rejects ``DELETE`` and any ``UPDATE`` that changes a
  field other than the lifecycle/courtesy fields payments, refunds, voiding,
  the dunning clock, explicit send tracking and the dunning holdout arm
  genuinely need: ``status``, ``amount_paid_minor``, ``paid_at``,
  ``voided_at``, ``due_date``, ``sent_at``, ``dunning_holdout`` and
  ``updated_at``.
- ``billing_snapshot`` is write-once: it may be set while it is still NULL
  (issuance attaches the snapshot just after the row is inserted) and may be
  rewritten afterwards only under the transaction-local setting
  ``app.invoice_snapshot_erasure = 'on'``, which GDPR erasure sets to replace
  the customer block with an anonymized one. No application path sets it for
  any other reason.
- ``invoice_line_items_immutable`` rejects ``UPDATE`` and ``DELETE``: a line
  is evidence for a charge and never changes after issuance. Refunds create
  their own credit notes rather than editing the original lines.

The same statements are used by ``Base.metadata.create_all`` (tests) and by the
``0031_invoice_immutability`` migration. Keep them in sync; the migration
contains a pinned copy so a later edit here cannot silently rewrite history.
"""

from __future__ import annotations

from collections.abc import Iterable

INVOICE_DOCUMENT_IMMUTABLE_FUNCTION = """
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

    -- Everything except the lifecycle/courtesy fields is the financial
    -- identity of the document and may never change after issuance.
    IF (to_jsonb(NEW) - ARRAY[
            'status', 'amount_paid_minor', 'paid_at', 'voided_at',
            'due_date', 'billing_snapshot', 'updated_at', 'sent_at',
            'dunning_holdout'
        ])
       IS DISTINCT FROM
       (to_jsonb(OLD) - ARRAY[
            'status', 'amount_paid_minor', 'paid_at', 'voided_at',
            'due_date', 'billing_snapshot', 'updated_at', 'sent_at',
            'dunning_holdout'
        ])
    THEN
        RAISE EXCEPTION
            'invoices are immutable financial documents: only lifecycle fields may change';
    END IF;

    -- Write-once at issuance, rewrite only for a data-subject erasure that has
    -- to remove personal data from an already-frozen snapshot.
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

INVOICE_LINE_ITEM_IMMUTABLE_FUNCTION = """
CREATE OR REPLACE FUNCTION invoice_line_item_immutable() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION
        'invoice line items are immutable: % is forbidden', TG_OP;
    RETURN NULL;
END;
$$;
""".strip()

INVOICE_IMMUTABILITY_FUNCTION_STATEMENTS: tuple[str, ...] = (
    INVOICE_DOCUMENT_IMMUTABLE_FUNCTION,
    INVOICE_LINE_ITEM_IMMUTABLE_FUNCTION,
)


def invoice_immutability_statements(
    tables: Iterable[str] | None = None,
) -> list[str]:
    """DDL that installs the invoice and line-item immutability triggers.

    ``tables`` defaults to both tables. Callers creating a partial schema pass
    the tables that exist.
    """
    selected = (
        {"invoices", "invoice_line_items"} if tables is None else set(tables)
    )
    statements: list[str] = []
    if "invoices" in selected:
        statements.extend(
            [
                "DROP TRIGGER IF EXISTS invoices_immutable ON invoices",
                (
                    "CREATE TRIGGER invoices_immutable "
                    "BEFORE UPDATE OR DELETE ON invoices "
                    "FOR EACH ROW EXECUTE FUNCTION invoice_document_immutable()"
                ),
            ]
        )
    if "invoice_line_items" in selected:
        statements.extend(
            [
                "DROP TRIGGER IF EXISTS invoice_line_items_immutable "
                "ON invoice_line_items",
                (
                    "CREATE TRIGGER invoice_line_items_immutable "
                    "BEFORE UPDATE OR DELETE ON invoice_line_items "
                    "FOR EACH ROW EXECUTE FUNCTION invoice_line_item_immutable()"
                ),
            ]
        )
    return statements
