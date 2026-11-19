"""one live subscription per customer and plan

Revision ID: 0014_subscription_overlap
Revises: 0013_outbox_emails
Create Date: 2026-11-19

Phase 48 (Billing Ops audit): the audit created a second active
subscription for the same customer and plan, which would provision and
bill the same service twice. A partial unique index makes that state
impossible; cancelled/expired subscriptions are excluded so a customer
can re-subscribe later.

The migration refuses to run if duplicates already exist: silently
dropping or cancelling one of them would be a business decision, not a
schema migration.
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0014_subscription_overlap"
down_revision = "0013_outbox_emails"
branch_labels = None
depends_on = None

LIVE_PREDICATE = "status IN ('trialing', 'active', 'past_due', 'paused')"


def upgrade() -> None:
    conn = op.get_bind()
    duplicates = conn.execute(
        sa.text(
            f"""
            SELECT customer_id, plan_id, count(*) AS live_count
            FROM subscriptions
            WHERE {LIVE_PREDICATE}
            GROUP BY customer_id, plan_id
            HAVING count(*) > 1
            """
        )
    ).all()
    if duplicates:
        details = ", ".join(
            f"{row.customer_id}/{row.plan_id} x{row.live_count}" for row in duplicates
        )
        raise RuntimeError(
            "Cannot enforce one live subscription per customer and plan: "
            f"existing duplicates must be resolved first ({details})."
        )

    op.create_index(
        "uq_subscriptions_customer_plan_live",
        "subscriptions",
        ["customer_id", "plan_id"],
        unique=True,
        postgresql_where=sa.text(LIVE_PREDICATE),
    )


def downgrade() -> None:
    op.drop_index(
        "uq_subscriptions_customer_plan_live", table_name="subscriptions"
    )
