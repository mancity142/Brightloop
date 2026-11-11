"""Empty baseline; schema is added by per-phase migrations.

Revision ID: 0001_baseline
Revises:
Create Date: 2026-11-11
"""
from __future__ import annotations

from alembic import op

revision = "0001_baseline"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Phase 0 ships no tables. Phase 1 introduces users/auth.
    op.execute("SELECT 1")


def downgrade() -> None:
    pass
