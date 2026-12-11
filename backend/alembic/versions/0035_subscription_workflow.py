"""subscriptions: numbers, variants, payment terms and hard end date

Revision ID: 0035_subscription_workflow
Revises: 0034_quote_workflow
Create Date: 2026-12-09

Sprint 2 subscription workflow:
- human-readable ``SUB-000001`` numbers (backfilled for existing rows),
- product-variant snapshot and per-document payment terms copied from quotes,
- ``ends_at`` for plans sold with a fixed service end; the billing cycle bills
  open usage and expires these instead of renewing.

The partial index mirrors the billing cycle's "live subscription with a due
hard end" scan.
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0035_subscription_workflow"
down_revision = "0034_quote_workflow"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "subscriptions",
        sa.Column("number", sa.String(length=32), nullable=True),
    )
    op.add_column(
        "subscriptions", sa.Column("variant_id", sa.Uuid(), nullable=True)
    )
    op.add_column(
        "subscriptions",
        sa.Column("variant_label", sa.String(length=255), nullable=True),
    )
    op.add_column(
        "subscriptions",
        sa.Column(
            "variant_price_adjustment_minor",
            sa.BigInteger(),
            server_default="0",
            nullable=False,
        ),
    )
    op.add_column(
        "subscriptions",
        sa.Column("payment_terms_days", sa.Integer(), nullable=True),
    )
    op.add_column(
        "subscriptions",
        sa.Column("ends_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_foreign_key(
        "fk_subscriptions_variant",
        "subscriptions",
        "product_variants",
        ["variant_id"],
        ["id"],
    )
    op.create_unique_constraint(
        "subscriptions_number_key", "subscriptions", ["number"]
    )

    op.execute(
        """
        WITH numbered AS (
            SELECT id,
                   row_number() OVER (ORDER BY created_at, id) AS rn
            FROM subscriptions
        )
        UPDATE subscriptions s
        SET number = 'SUB-' || lpad(numbered.rn::text, 6, '0')
        FROM numbered
        WHERE s.id = numbered.id
        """
    )
    op.execute(
        """
        INSERT INTO document_counters (name, value)
        VALUES ('subscription', (SELECT count(*) FROM subscriptions))
        ON CONFLICT (name) DO UPDATE
        SET value = GREATEST(document_counters.value, EXCLUDED.value)
        """
    )

    op.create_index(
        "ix_subscriptions_live_ends_at",
        "subscriptions",
        ["ends_at"],
        unique=False,
        postgresql_where=sa.text(
            "status IN ('trialing', 'active', 'past_due', 'paused')"
        ),
    )


def downgrade() -> None:
    op.drop_index(
        "ix_subscriptions_live_ends_at", table_name="subscriptions"
    )
    op.execute("DELETE FROM document_counters WHERE name = 'subscription'")
    op.drop_constraint(
        "subscriptions_number_key", "subscriptions", type_="unique"
    )
    op.drop_constraint(
        "fk_subscriptions_variant", "subscriptions", type_="foreignkey"
    )
    op.drop_column("subscriptions", "ends_at")
    op.drop_column("subscriptions", "payment_terms_days")
    op.drop_column("subscriptions", "variant_price_adjustment_minor")
    op.drop_column("subscriptions", "variant_label")
    op.drop_column("subscriptions", "variant_id")
    op.drop_column("subscriptions", "number")
