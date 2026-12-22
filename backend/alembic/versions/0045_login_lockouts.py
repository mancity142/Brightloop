"""database-backed login lockouts

Revision ID: 0045_login_lockouts
Revises: 0044_dunning_holdout_arm
Create Date: 2026-12-22

Sprint 4: account lockout moves out of process memory / optional Redis into
Postgres. One row per normalised email holds the failed-attempt counter for
the current window and, once the threshold is reached, ``locked_until``.
The table gets the standard audit trigger so lock/clear events are traceable.
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0045_login_lockouts"
down_revision = "0044_dunning_holdout_arm"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "login_lockouts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("email", sa.String(length=320), nullable=False),
        sa.Column(
            "failed_attempts",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
        sa.Column("window_started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("locked_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_failed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "failed_attempts >= 0",
            name="ck_login_lockouts_attempts_non_negative",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("email"),
    )
    op.create_index(
        "ix_login_lockouts_locked_until", "login_lockouts", ["locked_until"]
    )
    op.execute(
        "CREATE TRIGGER audit_login_lockouts_row_change "
        "AFTER INSERT OR UPDATE OR DELETE ON login_lockouts "
        "FOR EACH ROW EXECUTE FUNCTION audit_row_change()"
    )


def downgrade() -> None:
    op.execute(
        "DROP TRIGGER IF EXISTS audit_login_lockouts_row_change "
        "ON login_lockouts"
    )
    op.drop_index("ix_login_lockouts_locked_until", table_name="login_lockouts")
    op.drop_table("login_lockouts")
