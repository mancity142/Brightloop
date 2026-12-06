"""append-only amendments to churn promotion reviews

Revision ID: 0029_review_amendments
Revises: 0028_audit_churn_eval
Create Date: 2026-12-05

Phase 72: a Phase 70 review was terminal. A wrong decision could only be
answered by a new run. Amendments let an admin append a corrected decision
without editing or deleting the original review; the latest amendment is the
effective decision. The original review's unique constraint is unchanged.
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0029_review_amendments"
down_revision = "0028_audit_churn_eval"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "churn_promotion_review_amendments",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("review_id", sa.Uuid(), nullable=False),
        sa.Column("decision", sa.String(length=20), nullable=False),
        sa.Column("note", sa.String(length=1000), nullable=True),
        sa.Column("reviewer_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "decision IN ('promote', 'hold', 'reject')",
            name="ck_churn_promotion_amendment_decision",
        ),
        sa.ForeignKeyConstraint(
            ["review_id"],
            ["churn_promotion_reviews.id"],
            name="fk_churn_promotion_amendment_review",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["reviewer_id"],
            ["users.id"],
            name="fk_churn_promotion_amendment_reviewer",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_churn_promotion_amendments_review",
        "churn_promotion_review_amendments",
        ["review_id", "created_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_churn_promotion_amendments_review",
        table_name="churn_promotion_review_amendments",
    )
    op.drop_table("churn_promotion_review_amendments")
