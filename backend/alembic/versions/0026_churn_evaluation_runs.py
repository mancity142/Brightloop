"""persisted churn evaluation runs and promotion reviews

Revision ID: 0026_churn_evaluation_runs
Revises: 0025_usage_pricing
Create Date: 2026-12-04

Phase 70: Phase 69 evaluated a snapshot model on demand and discarded the
report. Store each run so it can be reviewed later, and store one append-only
human decision per run. A review records a recommendation only; the live churn
score is still the Phase 64 rule and ``served`` stays false.
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0026_churn_evaluation_runs"
down_revision = "0025_usage_pricing"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "churn_evaluation_runs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("as_of", sa.DateTime(timezone=True), nullable=False),
        sa.Column("train_days", sa.Integer(), nullable=False),
        sa.Column("test_days", sa.Integer(), nullable=False),
        sa.Column("horizon_days", sa.Integer(), nullable=False),
        sa.Column("train_window_start", sa.Date(), nullable=False),
        sa.Column("train_window_end", sa.Date(), nullable=False),
        sa.Column("test_window_start", sa.Date(), nullable=False),
        sa.Column("test_window_end", sa.Date(), nullable=False),
        sa.Column("train_samples", sa.Integer(), nullable=False),
        sa.Column("test_samples", sa.Integer(), nullable=False),
        sa.Column("train_churned", sa.Integer(), nullable=False),
        sa.Column("test_churned", sa.Integer(), nullable=False),
        sa.Column("insufficient_data", sa.Boolean(), nullable=False),
        sa.Column("k", sa.Integer(), nullable=False),
        sa.Column("baseline_precision_at_k", sa.Float(), nullable=True),
        sa.Column("model_precision_at_k", sa.Float(), nullable=True),
        sa.Column("precision_at_k_improvement", sa.Float(), nullable=True),
        sa.Column("promotion_recommended", sa.Boolean(), nullable=False),
        sa.Column(
            "served",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column(
            "reasons",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
        ),
        sa.Column(
            "coverage",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
        ),
        sa.Column(
            "drift",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
        ),
        sa.Column(
            "report",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
        ),
        sa.Column("created_by_id", sa.Uuid(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "train_samples >= 0 AND test_samples >= 0",
            name="ck_churn_eval_run_samples",
        ),
        sa.CheckConstraint("k >= 0", name="ck_churn_eval_run_k"),
        sa.ForeignKeyConstraint(
            ["created_by_id"], ["users.id"], name="fk_churn_eval_run_creator"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_churn_eval_runs_created",
        "churn_evaluation_runs",
        ["created_at"],
        unique=False,
    )
    op.create_index(
        "ix_churn_eval_runs_promotion",
        "churn_evaluation_runs",
        ["promotion_recommended", "created_at"],
        unique=False,
    )

    op.create_table(
        "churn_promotion_reviews",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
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
            name="ck_churn_promotion_decision",
        ),
        sa.ForeignKeyConstraint(
            ["run_id"],
            ["churn_evaluation_runs.id"],
            name="fk_churn_promotion_review_run",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["reviewer_id"], ["users.id"], name="fk_churn_promotion_reviewer"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("run_id", name="uq_churn_promotion_review_run"),
    )
    op.create_index(
        "ix_churn_promotion_reviews_created",
        "churn_promotion_reviews",
        ["created_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_churn_promotion_reviews_created",
        table_name="churn_promotion_reviews",
    )
    op.drop_table("churn_promotion_reviews")
    op.drop_index(
        "ix_churn_eval_runs_promotion", table_name="churn_evaluation_runs"
    )
    op.drop_index(
        "ix_churn_eval_runs_created", table_name="churn_evaluation_runs"
    )
    op.drop_table("churn_evaluation_runs")
