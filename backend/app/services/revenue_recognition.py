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

Sprint 4 adds refund re-amortization: a partial refund reduces the contract
total and re-amortizes the not-yet-started months prospectively, while months
that already started keep their recognized amount unless the refund exceeds
the remaining deferred balance. Every adjustment writes a
``revenue_schedule_adjustments`` row with the before/after figures.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.metrics import increment_counter
from app.models.invoices import Invoice
from app.models.payments import Refund
from app.models.recognition import RevenueScheduleAdjustment, RevenueScheduleEntry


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


def _allocate(total: int, weights: list[int]) -> list[int]:
    """Integer cumulative allocation of ``total`` across positive weights.

    The final bucket receives the rounding remainder so the parts sum exactly
    to ``total``; zero total or no weights yields zeros.
    """
    if not weights:
        return []
    if total <= 0:
        return [0] * len(weights)
    if sum(weights) <= 0:
        weights = [1] * len(weights)
    weight_total = sum(weights)
    result: list[int] = []
    previous = 0
    running_weight = 0
    for index, weight in enumerate(weights):
        running_weight += weight
        cumulative = (
            total
            if index == len(weights) - 1
            else total * running_weight // weight_total
        )
        result.append(cumulative - previous)
        previous = cumulative
    return result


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

    def adjust_for_refund(
        self, invoice: Invoice, refund: Refund, *, at: datetime
    ) -> RevenueScheduleAdjustment | None:
        """Prospectively re-amortize the schedule for a partial refund.

        Rules (ASC 606 / IFRS 15 contract-modification style, integer-only):

        - The contract total becomes ``old_total - refund.amount_minor``
          (floored at zero).
        - Months that have already started (``period_start <= at``) keep their
          recognized amounts; future months are re-amortized in proportion to
          their calendar durations so the remaining unrecognized balance sums
          exactly to the new total.
        - If the refund is larger than the unrecognized balance, future months
          go to zero and the excess reduces recognized months from the most
          recent backwards (a contra-revenue adjustment). A CHECK keeps every
          figure non-negative and the sums exact.
        - One immutable adjustment row records the before/after figures for
          the audit trail; the refund id makes it idempotent per allocation.
        """
        existing = self._session.scalar(
            select(RevenueScheduleAdjustment).where(
                RevenueScheduleAdjustment.refund_id == refund.id
            )
        )
        if existing is not None:
            return existing
        entries = list(
            self._session.scalars(
                select(RevenueScheduleEntry)
                .where(RevenueScheduleEntry.invoice_id == invoice.id)
                .order_by(RevenueScheduleEntry.position, RevenueScheduleEntry.id)
            ).all()
        )
        if not entries:
            return None
        old_total = max(entry.total_contract_minor for entry in entries)
        new_total = max(old_total - refund.amount_minor, 0)
        elapsed = [entry for entry in entries if entry.period_start <= at]
        future = [entry for entry in entries if entry.period_start > at]
        elapsed_recognized_before = sum(entry.recognized_minor for entry in elapsed)
        deferred_before = max(old_total - elapsed_recognized_before, 0)
        recognized_reduction = max(elapsed_recognized_before - new_total, 0)

        if recognized_reduction == 0:
            future_pool = new_total - elapsed_recognized_before
            weights = [
                max(int((entry.period_end - entry.period_start).total_seconds()), 0)
                for entry in future
            ]
            future_recognized = _allocate(future_pool, weights)
            cumulative = 0
            for entry in elapsed:
                cumulative += entry.recognized_minor
                entry.deferred_minor = max(new_total - cumulative, 0)
                entry.total_contract_minor = new_total
            for entry, recognized in zip(future, future_recognized, strict=True):
                entry.recognized_minor = recognized
                cumulative += recognized
                entry.deferred_minor = max(new_total - cumulative, 0)
                entry.total_contract_minor = new_total
        else:
            remaining_excess = recognized_reduction
            for entry in reversed(elapsed):
                cut = min(entry.recognized_minor, remaining_excess)
                entry.recognized_minor -= cut
                remaining_excess -= cut
                if remaining_excess == 0:
                    break
            cumulative = 0
            for entry in elapsed:
                cumulative += entry.recognized_minor
                entry.deferred_minor = max(new_total - cumulative, 0)
                entry.total_contract_minor = new_total
            for entry in future:
                entry.recognized_minor = 0
                entry.deferred_minor = 0
                entry.total_contract_minor = new_total

        recognized_after = sum(entry.recognized_minor for entry in elapsed)
        deferred_after = max(new_total - recognized_after, 0)
        adjustment = RevenueScheduleAdjustment(
            invoice_id=invoice.id,
            refund_id=refund.id,
            currency=invoice.currency,
            amount_minor=refund.amount_minor,
            total_before_minor=old_total,
            total_after_minor=new_total,
            recognized_before_minor=elapsed_recognized_before,
            recognized_after_minor=recognized_after,
            deferred_before_minor=deferred_before,
            deferred_after_minor=deferred_after,
            recognized_reduction_minor=recognized_reduction,
            adjusted_at=at,
        )
        self._session.add(adjustment)
        self._session.flush()
        increment_counter(
            "bl_revenue_schedule_adjustments_total",
            doc="Revenue schedules re-amortized by a partial refund.",
        )
        return adjustment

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
