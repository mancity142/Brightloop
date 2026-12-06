"""one database claim per UTC day for scheduled churn evaluation

Revision ID: 0027_churn_eval_day_locks
Revises: 0026_churn_evaluation_runs
Create Date: 2026-12-05

Phase 72: Phase 71 checked for an existing run and then inserted one. Two
worker replicas could both pass the check and store two runs for the same day.
The day is now a primary key in ``churn_evaluation_day_locks``; the worker
claims it in the same transaction as the run, so the database, not a query,
decides which replica runs. A failed evaluation rolls the claim back.
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0027_churn_eval_day_locks"
down_revision = "0026_churn_evaluation_runs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "churn_evaluation_day_locks",
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column(
            "claimed_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("day"),
    )


def downgrade() -> None:
    op.drop_table("churn_evaluation_day_locks")
