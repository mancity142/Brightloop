"""audit the churn evaluation run and review tables

Revision ID: 0028_audit_churn_eval
Revises: 0027_churn_eval_day_locks
Create Date: 2026-12-05

Phase 72: the Phase 70 decision left the run and review tables outside the
database-enforced audit trail. A run is a measurement and a review is a
decision, so both now get the same append-only row-change trigger as the
money/state tables. The trigger function already exists from 0018.
"""
from __future__ import annotations

from alembic import op


revision = "0028_audit_churn_eval"
down_revision = "0027_churn_eval_day_locks"
branch_labels = None
depends_on = None

_TABLES = ("churn_evaluation_runs", "churn_promotion_reviews")


def upgrade() -> None:
    for table in _TABLES:
        op.execute(f"DROP TRIGGER IF EXISTS audit_{table}_row_change ON {table}")
        op.execute(
            f"CREATE TRIGGER audit_{table}_row_change "
            f"AFTER INSERT OR UPDATE OR DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION audit_row_change()"
        )


def downgrade() -> None:
    for table in _TABLES:
        op.execute(f"DROP TRIGGER IF EXISTS audit_{table}_row_change ON {table}")
