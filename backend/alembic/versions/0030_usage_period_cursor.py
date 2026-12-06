"""usage billing cursor so every segment is billed under its own plan

Revision ID: 0030_usage_period_cursor
Revises: 0029_review_amendments
Create Date: 2026-12-06

Phase 73: usage was billed only at renewal, scheduled cancellation, immediate
cancellation or resume, always for the exact ``[current_period_start,
current_period_end)`` window. A mid-period plan change therefore either billed
the whole window under the new plan (missing the old plan's prices) or never
billed the old segment at all, and a subscription paused forever never closed
its final window.

``subscriptions.usage_period_start`` is the start of the next not-yet-billed
usage segment. Closing a segment advances the cursor to the close instant, so
segments cannot overlap and a closed segment is never revisited. Existing rows
are backfilled to their current period start (or creation time when a period
was never set).
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0030_usage_period_cursor"
down_revision = "0029_review_amendments"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "subscriptions",
        sa.Column(
            "usage_period_start",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
    )
    op.execute(
        "UPDATE subscriptions "
        "SET usage_period_start = COALESCE(current_period_start, created_at)"
    )


def downgrade() -> None:
    op.drop_column("subscriptions", "usage_period_start")
