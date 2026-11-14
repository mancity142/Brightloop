"""Admin analytics: subscription MRR, revenue, receivables, status counts.

All figures are integer minor units grouped by currency (never mixed), and
every number is derived from committed rows only - no estimates. MRR
normalizes subscription amounts to monthly (weeks x4, years /12, days x30)
and counts only subscriptions that currently generate invoices (active,
past_due).

Phase 9 (DECISIONS-020): the snapshot runs as SQL aggregates so it stays
fast on 100k-row databases. Rounding semantics are unchanged: the monthly
amount is rounded per subscription (sum of rounded rows, never
round-the-sum) using the same integer half-up formula as
``core.money.round_half_up`` - Postgres integer division truncates toward
zero, which is identical for the non-negative values used here.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import (
    BigInteger,
    ColumnElement,
    case,
    func,
    literal,
    select,
    type_coerce,
)
from sqlalchemy.orm import Session

from app.models.catalog import IntervalUnit, Plan
from app.models.invoices import Invoice, InvoiceStatus
from app.models.payments import Payment, PaymentStatus, Refund
from app.models.subscriptions import Subscription, SubscriptionStatus

# Monthly normalization factors (basis points), shared by the Python helper
# and the SQL expression below so they can never drift apart.
_DAY_TO_MONTH_BP = 3000  # x30
_YEAR_TO_MONTH_BP = 833  # /12
_WEEK_TO_MONTH = 4

_MONTHLY_DIVISOR = literal(10_000, type_=BigInteger)


def _monthly_amount_expr() -> ColumnElement[int]:
    """Per-subscription monthly amount, rounded exactly like the Python helper.

    ``round_half_up(v, bp) == (v * bp + 5000) // 10000``; Postgres ``/`` on
    integers truncates, which matches ``//`` for non-negative values.
    The result is coerced to BigInteger so SUM returns Python ints.
    """
    amount = Subscription.unit_amount_minor * Subscription.quantity
    day_monthly = func.floor(
        (amount * _DAY_TO_MONTH_BP + 5_000) / _MONTHLY_DIVISOR
    )
    year_monthly = func.floor(
        (amount * _YEAR_TO_MONTH_BP + 5_000) / _MONTHLY_DIVISOR
    )
    expr = case(
        (Plan.interval_unit == IntervalUnit.day, day_monthly),
        (Plan.interval_unit == IntervalUnit.year, year_monthly),
        (Plan.interval_unit == IntervalUnit.week, amount * _WEEK_TO_MONTH),
        else_=amount,
    )
    return type_coerce(expr, BigInteger)


@dataclass
class CurrencyTotals:
    currency: str
    minor: int = 0

    def add(self, amount: int) -> None:
        self.minor += amount

    def as_dict(self) -> dict[str, object]:
        return {"currency": self.currency, "amount_minor": self.minor}


def normalize_to_month(amount_minor: int, unit: str) -> int:
    """Normalize one subscription's amount to monthly (Python-side helper).

    Kept for non-SQL callers and tests; mirrors ``_monthly_amount_expr``.
    """
    if unit == "day":
        return (amount_minor * _DAY_TO_MONTH_BP + 5_000) // 10_000
    if unit == "week":
        return amount_minor * _WEEK_TO_MONTH
    if unit == "year":
        return (amount_minor * _YEAR_TO_MONTH_BP + 5_000) // 10_000
    return amount_minor


class AnalyticsService:
    def __init__(self, session: Session) -> None:
        self._session = session

    def snapshot(self) -> dict[str, object]:
        now = datetime.now(UTC)
        month_start = now.replace(
            day=1, hour=0, minute=0, second=0, microsecond=0
        )

        mrr: dict[str, CurrencyTotals] = {}
        status_counts: dict[str, int] = {}
        sub_rows = self._session.execute(
            select(
                Subscription.currency,
                Subscription.status,
                func.count(),
                func.sum(_monthly_amount_expr()),
            )
            .join(Plan, Subscription.plan_id == Plan.id, isouter=True)
            .group_by(Subscription.currency, Subscription.status)
        ).all()
        for currency, status, count, monthly_sum in sub_rows:
            status_counts[status.value] = (
                status_counts.get(status.value, 0) + int(count)
            )
            if status in (
                SubscriptionStatus.active,
                SubscriptionStatus.past_due,
            ):
                bucket = mrr.setdefault(currency, CurrencyTotals(currency))
                bucket.add(int(monthly_sum or 0))
        revenue: dict[str, CurrencyTotals] = {}
        revenue_rows = self._session.execute(
            select(Payment.currency, func.sum(Payment.amount_minor))
            .where(
                Payment.status == PaymentStatus.succeeded,
                Payment.succeeded_at >= month_start,
            )
            .group_by(Payment.currency)
        ).all()
        for currency, amount_sum in revenue_rows:
            bucket = revenue.setdefault(currency, CurrencyTotals(currency))
            bucket.add(int(amount_sum or 0))

        # Refunds are recorded facts, not netted silently into revenue: the
        # snapshot reports gross revenue and refunds side by side.
        refunds: dict[str, CurrencyTotals] = {}
        refund_rows = self._session.execute(
            select(Refund.currency, func.sum(Refund.amount_minor))
            .where(Refund.created_at >= month_start)
            .group_by(Refund.currency)
        ).all()
        for currency, amount_sum in refund_rows:
            bucket = refunds.setdefault(currency, CurrencyTotals(currency))
            bucket.add(int(amount_sum or 0))

        receivables: dict[str, CurrencyTotals] = {}
        overdue_count = 0
        open_rows = self._session.execute(
            select(
                Invoice.currency,
                func.sum(Invoice.total_minor - Invoice.amount_paid_minor),
                func.count().filter(Invoice.due_date < now),
            )
            .where(Invoice.status == InvoiceStatus.open)
            .group_by(Invoice.currency)
        ).all()
        for currency, remaining_sum, overdue in open_rows:
            bucket = receivables.setdefault(currency, CurrencyTotals(currency))
            bucket.add(int(remaining_sum or 0))
            overdue_count += overdue or 0

        return {
            "as_of": now.isoformat(),
            "subscription_counts": status_counts,
            "mrr_by_currency": [b.as_dict() for b in mrr.values()],
            "revenue_this_month_by_currency": [
                b.as_dict() for b in revenue.values()
            ],
            "refunds_this_month_by_currency": [
                b.as_dict() for b in refunds.values()
            ],
            "open_receivables_by_currency": [
                b.as_dict() for b in receivables.values()
            ],
            "overdue_invoices": overdue_count,
        }
