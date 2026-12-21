"""Straight-line revenue recognition (Sprint 3, ASC 606 / IFRS 15).

An invoice is cash collected; revenue is earned across the service window. For
a prepaid monthly invoice the two coincide, but an annual or multi-month
invoice is largely deferred at the moment it is paid. This service splits an
invoice's total across calendar months of its service window in proportion to
elapsed time.

Allocation is integer-only and cumulative: the amount recognized through the
end of a month is ``total * elapsed_seconds // total_seconds`` and the entry's
own amount is the difference from the previous month's cumulative figure. The
final month therefore always receives the rounding remainder, so the schedule
sums to the invoice total exactly - no minor unit is invented or lost
(DECISIONS-003).
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.models.invoices import Invoice
from app.models.recognition import RevenueScheduleEntry


def _next_month_start(value: datetime) -> datetime:
    if value.month == 12:
        return value.replace(year=value.year + 1, month=1, day=1)
    return value.replace(month=value.month + 1, day=1)


def month_segments(
    period_start: datetime, period_end: datetime
) -> list[tuple[datetime, datetime]]:
    """Split a service window into calendar-month segments.

    A window that sits inside one month yields a single segment. The final
    segment is clipped to ``period_end`` so no month is claimed beyond the
    contracted service period.
    """
    if period_end <= period_start:
        return [(period_start, period_start)]
    segments: list[tuple[datetime, datetime]] = []
    cursor = period_start
    while cursor < period_end:
        following = _next_month_start(cursor)
        segment_end = min(following, period_end)
        segments.append((cursor, segment_end))
        cursor = segment_end
    return segments


def build_schedule(
    invoice: Invoice,
) -> list[dict[str, int | datetime]]:
    """Return one entry per month with its recognized and deferred amounts."""
    total = invoice.total_minor
    start = invoice.period_start
    end = invoice.period_end
    segments = month_segments(start, end)
    total_seconds = int((end - start).total_seconds())

    rows: list[dict[str, int | datetime]] = []
    previous_cumulative = 0
    for position, (segment_start, segment_end) in enumerate(segments):
        if total_seconds <= 0:
            cumulative = total
        else:
            elapsed = int((segment_end - start).total_seconds())
            cumulative = total * elapsed // total_seconds
        recognized = cumulative - previous_cumulative
        previous_cumulative = cumulative
        rows.append(
            {
                "period_start": segment_start,
                "period_end": segment_end,
                "recognized_minor": max(recognized, 0),
                "deferred_minor": max(total - cumulative, 0),
                "position": position,
            }
        )
    return rows


class RevenueRecognitionService:
    def __init__(self, session: Session) -> None:
        self._session = session

    def has_schedule(self, invoice_id: uuid.UUID) -> bool:
        return (
            self._session.scalar(
                select(RevenueScheduleEntry.id)
                .where(RevenueScheduleEntry.invoice_id == invoice_id)
                .limit(1)
            )
            is not None
        )

    def ensure_schedule(self, invoice: Invoice) -> list[RevenueScheduleEntry]:
        """Create the schedule once, when the invoice becomes paid.

        Idempotent: a replay (webhook apply, manual re-entry) finds the rows
        already present and writes nothing. The schedule is deliberately built
        from the invoice's frozen period, never from the subscription's
        current period, so a later renewal cannot rewrite history.
        """
        if self.has_schedule(invoice.id):
            return []
        entries = [
            RevenueScheduleEntry(
                invoice_id=invoice.id,
                subscription_id=invoice.subscription_id,
                customer_id=invoice.customer_id,
                currency=invoice.currency,
                period_start=row["period_start"],
                period_end=row["period_end"],
                total_contract_minor=invoice.total_minor,
                recognized_minor=row["recognized_minor"],
                deferred_minor=row["deferred_minor"],
                position=row["position"],
            )
            for row in build_schedule(invoice)
        ]
        self._session.add_all(entries)
        self._session.flush()
        return entries

    def reverse_schedule(self, invoice_id: uuid.UUID) -> int:
        """Remove the schedule when a full refund reopens the invoice.

        Recognizing revenue for cash that has been returned would overstate
        recognized revenue, so the derived rows are dropped rather than kept.
        The deletion happens in the same transaction as the refund.
        """
        result = self._session.execute(
            delete(RevenueScheduleEntry).where(
                RevenueScheduleEntry.invoice_id == invoice_id
            )
        )
        return int(getattr(result, "rowcount", 0) or 0)


__all__ = [
    "RevenueRecognitionService",
    "build_schedule",
    "month_segments",
]
