"""database-enforced status enums

Revision ID: 0019_status_checks
Revises: 0018_audit_log
Create Date: 2026-11-29

Phase 61: the Python state machines already reject unknown subscription,
invoice and payment states, but a manual ``UPDATE`` (or a future bug that
bypasses the service layer) could still write an arbitrary string. These
CHECK constraints make the database enforce the same value sets. They mirror
``app.models.subscriptions.SubscriptionStatus``,
``app.models.invoices.InvoiceStatus`` and
``app.models.payments.PaymentStatus``.
"""
from __future__ import annotations

from alembic import op


revision = "0019_status_checks"
down_revision = "0018_audit_log"
branch_labels = None
depends_on = None


_CHECKS = (
    (
        "ck_subscriptions_status",
        "subscriptions",
        "status IN ('trialing', 'active', 'past_due', 'paused', "
        "'canceled', 'expired')",
    ),
    (
        "ck_invoices_status",
        "invoices",
        "status IN ('open', 'paid', 'void')",
    ),
    (
        "ck_payments_status",
        "payments",
        "status IN ('pending', 'succeeded', 'failed', 'refunded', "
        "'unapplied')",
    ),
)


def upgrade() -> None:
    for name, table, condition in _CHECKS:
        op.create_check_constraint(name, table, condition)


def downgrade() -> None:
    for name, table, _condition in reversed(_CHECKS):
        op.drop_constraint(name, table, type_="check")
