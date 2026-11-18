"""transactional email outbox

Revision ID: 0013_outbox_emails
Revises: 0012_consents
Create Date: 2026-11-18

Phase 47: every outbound email becomes a durable row written in the same
transaction as the business change that triggered it. Delivery happens
after commit; failures retry with backoff. ``dunning_attempts.email_sent``
is renamed to ``email_queued`` because the flag now honestly means
"durably queued", not "delivered" (delivery is the outbox's job).
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0013_outbox_emails"
down_revision = "0012_consents"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "outbox_emails",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("to_email", sa.String(length=320), nullable=False),
        sa.Column("subject", sa.String(length=500), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column(
            "available_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_outbox_status_available", "outbox_emails", ["status", "available_at"]
    )
    op.create_index("ix_outbox_created", "outbox_emails", ["created_at"])
    op.alter_column(
        "dunning_attempts", "email_sent", new_column_name="email_queued"
    )


def downgrade() -> None:
    op.alter_column(
        "dunning_attempts", "email_queued", new_column_name="email_sent"
    )
    op.drop_index("ix_outbox_created", table_name="outbox_emails")
    op.drop_index("ix_outbox_status_available", table_name="outbox_emails")
    op.drop_table("outbox_emails")
