"""application and ledger depth

Revision ID: 0017_app_ledger_depth
Revises: 0016_webhooks
Create Date: 2026-11-22

Phase 56:
- ``idempotency_keys`` for the API-wide Idempotency-Key contract;
- ``subscriptions.cancel_at_period_end`` for scheduled cancellation;
- ``invoices.billing_snapshot`` (immutable JSONB document for deterministic
  PDF rendering);
- outbox attachment columns for invoice PDFs.

``payments.status`` is a non-native VARCHAR enum, so adding the ``unapplied``
value needs no DDL.
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0017_app_ledger_depth"
down_revision = "0016_webhooks"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "idempotency_keys",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("scope", sa.String(length=64), nullable=False),
        sa.Column("key", sa.String(length=255), nullable=False),
        sa.Column("method", sa.String(length=10), nullable=False),
        sa.Column("path", sa.String(length=2048), nullable=False),
        sa.Column("request_hash", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("response_status", sa.Integer(), nullable=True),
        sa.Column("response_content_type", sa.String(length=255), nullable=True),
        sa.Column("response_body", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("scope", "key", name="uq_idempotency_scope_key"),
    )
    op.create_index(
        "ix_idempotency_keys_created", "idempotency_keys", ["created_at"]
    )

    op.add_column(
        "subscriptions",
        sa.Column(
            "cancel_at_period_end",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )

    op.add_column(
        "invoices",
        sa.Column(
            "billing_snapshot",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
        ),
    )

    op.add_column(
        "outbox_emails",
        sa.Column("attachment_filename", sa.String(length=255), nullable=True),
    )
    op.add_column(
        "outbox_emails",
        sa.Column("attachment_content_type", sa.String(length=255), nullable=True),
    )
    op.add_column(
        "outbox_emails",
        sa.Column("attachment_data", sa.LargeBinary(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("outbox_emails", "attachment_data")
    op.drop_column("outbox_emails", "attachment_content_type")
    op.drop_column("outbox_emails", "attachment_filename")
    op.drop_column("invoices", "billing_snapshot")
    op.drop_column("subscriptions", "cancel_at_period_end")
    op.drop_index("ix_idempotency_keys_created", table_name="idempotency_keys")
    op.drop_table("idempotency_keys")
