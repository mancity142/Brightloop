"""Billing period arithmetic (integer-day/timezone-safe helpers)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from app.models.catalog import IntervalUnit


def add_interval(start: datetime, unit: IntervalUnit, count: int) -> datetime:
    """Return ``start + count * unit`` using calendar-accurate arithmetic.

    Months/years are added in calendar terms (Feb 28 + 1 month = Mar 28); days
    and weeks use timedelta. Result is UTC.
    """
    start = start.astimezone(UTC)
    if unit == IntervalUnit.day:
        return start + timedelta(days=count)
    if unit == IntervalUnit.week:
        return start + timedelta(weeks=count)
    if unit == IntervalUnit.month:
        month_index = start.year * 12 + (start.month - 1) + count
        year, month0 = divmod(month_index, 12)
        month = month0 + 1
        # Clamp the day to the target month's length (e.g. Jan 31 + 1 month
        # stays on Feb 28/29 rather than spilling into March).
        if month == 12:
            next_month_first = datetime(year + 1, 1, 1, tzinfo=UTC)
        else:
            next_month_first = datetime(year, month + 1, 1, tzinfo=UTC)
        day = min(start.day, (next_month_first - timedelta(days=1)).day)
        return start.replace(year=year, month=month, day=day)
    if unit == IntervalUnit.year:
        try:
            return start.replace(year=start.year + count)
        except ValueError:  # Feb 29 -> Feb 28 in a non-leap target year
            return start.replace(year=start.year + count, day=28)
    raise ValueError(f"unknown interval unit: {unit!r}")
