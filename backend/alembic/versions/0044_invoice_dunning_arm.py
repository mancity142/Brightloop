"""persist the dunning holdout arm on invoices

Revision ID: 0044_dunning_holdout_arm
Revises: 0043_revenue_schedule_adjustments
Create Date: 2026-12-22

Sprint 4 randomized holdout: the first time the dunning ladder sees an
overdue invoice it assigns the invoice to the treated arm or the no-dunning
control arm (deterministic hash bucket) and stores the decision here. Storing
the arm keeps the historical comparison stable when the configured holdout
percentage changes; ``NULL`` means the ladder has not seen the invoice yet
and the recovery report derives the arm from the hash.

The invoice immutability trigger (0031, widened in 0036) only allows known
lifecycle columns to change after issuance, so this migration widens its
allow-list with ``dunning_holdout``. The downgrade restores the exact 0036
function and drops the column.
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0044_dunning_holdout_arm"
down_revision = "0043_revenue_adjustments"
branch_labels = None
depends_on = None


_INVOICE_IMMUTABLE_FUNCTION_0044 = """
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

_INVOICE_IMMUTABLE_FUNCTION_0036 = """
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


def upgrade() -> None:
    op.add_column(
        "invoices",
        sa.Column("dunning_holdout", sa.Boolean(), nullable=True),
    )
    op.execute(_INVOICE_IMMUTABLE_FUNCTION_0044)


def downgrade() -> None:
    op.execute(_INVOICE_IMMUTABLE_FUNCTION_0036)
    op.drop_column("invoices", "dunning_holdout")
