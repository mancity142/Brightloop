"""revenue schedule refund adjustments

Revision ID: 0043_revenue_adjustments
Revises: 0042_churn_model_lifecycle
Create Date: 2026-12-22

Sprint 4: partial refunds prospectively re-amortize the revenue schedule.
Each refund allocation writes one immutable adjustment row with the contract
total and recognized/deferred figures before and after, so no schedule change
is unexplained. The table gets the standard audit trigger.
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0043_revenue_adjustments"
down_revision = "0042_churn_model"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "revenue_schedule_adjustments",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("invoice_id", sa.Uuid(), nullable=False),
        sa.Column("refund_id", sa.Uuid(), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("amount_minor", sa.BigInteger(), nullable=False),
        sa.Column("total_before_minor", sa.BigInteger(), nullable=False),
        sa.Column("total_after_minor", sa.BigInteger(), nullable=False),
        sa.Column("recognized_before_minor", sa.BigInteger(), nullable=False),
        sa.Column("recognized_after_minor", sa.BigInteger(), nullable=False),
        sa.Column("deferred_before_minor", sa.BigInteger(), nullable=False),
        sa.Column("deferred_after_minor", sa.BigInteger(), nullable=False),
        sa.Column(
            "recognized_reduction_minor",
            sa.BigInteger(),
            nullable=False,
            server_default="0",
        ),
        sa.Column("adjusted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "amount_minor > 0", name="ck_revenue_adjustment_amount_positive"
        ),
        sa.CheckConstraint(
            "total_after_minor >= 0 AND deferred_after_minor >= 0",
            name="ck_revenue_adjustment_non_negative",
        ),
        sa.ForeignKeyConstraint(["invoice_id"], ["invoices.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["refund_id"], ["refunds.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("refund_id", name="uq_revenue_adjustment_refund"),
    )
    op.create_index(
        "ix_revenue_adjustments_invoice",
        "revenue_schedule_adjustments",
        ["invoice_id", "adjusted_at"],
    )
    op.execute(
        "CREATE TRIGGER audit_revenue_schedule_adjustments_row_change "
        "AFTER INSERT OR UPDATE OR DELETE ON revenue_schedule_adjustments "
        "FOR EACH ROW EXECUTE FUNCTION audit_row_change()"
    )


def downgrade() -> None:
    op.execute(
        "DROP TRIGGER IF EXISTS audit_revenue_schedule_adjustments_row_change "
        "ON revenue_schedule_adjustments"
    )
    op.drop_index(
        "ix_revenue_adjustments_invoice",
        table_name="revenue_schedule_adjustments",
    )
    op.drop_table("revenue_schedule_adjustments")
