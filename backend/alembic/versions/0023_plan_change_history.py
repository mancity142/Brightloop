"""subscription plan-change history

Revision ID: 0023_plan_change_history
Revises: 0022_payment_declines
Create Date: 2026-12-02

Phase 66: ``subscriptions`` keeps only the current plan, and the webhook event
is skipped when a customer has no active endpoint. Record every committed
change unconditionally, with the from/to plan, price, amount, quantity, the
normalised monthly delta, the proration invoice and the actor. Immutable rows;
the subscriptions table remains the audited source of truth.
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0023_plan_change_history"
down_revision = "0022_payment_declines"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "subscription_plan_changes",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("subscription_id", sa.Uuid(), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("from_plan_id", sa.Uuid(), nullable=True),
        sa.Column("from_price_id", sa.Uuid(), nullable=True),
        sa.Column("to_plan_id", sa.Uuid(), nullable=False),
        sa.Column("to_price_id", sa.Uuid(), nullable=False),
        sa.Column("from_unit_amount_minor", sa.BigInteger(), nullable=False),
        sa.Column("from_quantity", sa.Integer(), nullable=False),
        sa.Column("to_unit_amount_minor", sa.BigInteger(), nullable=False),
        sa.Column("to_quantity", sa.Integer(), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("mrr_delta_minor", sa.BigInteger(), nullable=False),
        sa.Column("change_kind", sa.String(length=20), nullable=False),
        sa.Column("proration_invoice_id", sa.Uuid(), nullable=True),
        sa.Column("actor_id", sa.Uuid(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "change_kind IN ('upgrade', 'downgrade', 'lateral')",
            name="ck_plan_changes_kind",
        ),
        sa.ForeignKeyConstraint(
            ["subscription_id"], ["subscriptions.id"],
            name="fk_plan_changes_subscription",
        ),
        sa.ForeignKeyConstraint(
            ["customer_id"], ["users.id"], name="fk_plan_changes_customer"
        ),
        sa.ForeignKeyConstraint(
            ["from_plan_id"], ["plans.id"], name="fk_plan_changes_from_plan"
        ),
        sa.ForeignKeyConstraint(
            ["from_price_id"], ["prices.id"], name="fk_plan_changes_from_price"
        ),
        sa.ForeignKeyConstraint(
            ["to_plan_id"], ["plans.id"], name="fk_plan_changes_to_plan"
        ),
        sa.ForeignKeyConstraint(
            ["to_price_id"], ["prices.id"], name="fk_plan_changes_to_price"
        ),
        sa.ForeignKeyConstraint(
            ["proration_invoice_id"], ["invoices.id"],
            name="fk_plan_changes_invoice",
        ),
        sa.ForeignKeyConstraint(
            ["actor_id"], ["users.id"], name="fk_plan_changes_actor"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_plan_changes_subscription_created",
        "subscription_plan_changes",
        ["subscription_id", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_plan_changes_customer_created",
        "subscription_plan_changes",
        ["customer_id", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_plan_changes_created",
        "subscription_plan_changes",
        ["created_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_plan_changes_created", table_name="subscription_plan_changes"
    )
    op.drop_index(
        "ix_plan_changes_customer_created", table_name="subscription_plan_changes"
    )
    op.drop_index(
        "ix_plan_changes_subscription_created",
        table_name="subscription_plan_changes",
    )
    op.drop_table("subscription_plan_changes")
