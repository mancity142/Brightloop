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

import csv
import io
from dataclasses import dataclass
from datetime import datetime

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

from app.core.clock import utcnow
from app.core.money import is_valid_currency
from app.models.catalog import IntervalUnit, Plan
from app.models.invoices import Invoice, InvoiceStatus
from app.models.payments import Payment, PaymentStatus, Refund
from app.models.subscriptions import Subscription, SubscriptionStatus
from app.models.user import User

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

    def snapshot(
        self,
        *,
        start_date: datetime | None = None,
        end_date: datetime | None = None,
        currency: str | None = None,
    ) -> dict[str, object]:
        now = utcnow()
        month_start = now.replace(
            day=1, hour=0, minute=0, second=0, microsecond=0
        )
        # Reporting window: callers may narrow the revenue/refund window. The
        # default is the current month, matching the pre-Sprint 2 dashboard.
        window_start = start_date or month_start
        window_end = end_date or now
        currency_code = self._currency(currency)

        mrr: dict[str, CurrencyTotals] = {}
        status_counts: dict[str, int] = {}
        sub_stmt = (
            select(
                Subscription.currency,
                Subscription.status,
                func.count(),
                func.sum(_monthly_amount_expr()),
            )
            .join(Plan, Subscription.plan_id == Plan.id, isouter=True)
            .group_by(Subscription.currency, Subscription.status)
        )
        if currency_code is not None:
            sub_stmt = sub_stmt.where(Subscription.currency == currency_code)
        sub_rows = self._session.execute(sub_stmt).all()
        for row_currency, status, count, monthly_sum in sub_rows:
            status_counts[status.value] = (
                status_counts.get(status.value, 0) + int(count)
            )
            if status in (
                SubscriptionStatus.active,
                SubscriptionStatus.past_due,
            ):
                bucket = mrr.setdefault(row_currency, CurrencyTotals(row_currency))
                bucket.add(int(monthly_sum or 0))
        revenue: dict[str, CurrencyTotals] = {}
        revenue_stmt = (
            select(Payment.currency, func.sum(Payment.amount_minor))
            .where(
                Payment.status == PaymentStatus.succeeded,
                Payment.succeeded_at >= window_start,
                Payment.succeeded_at <= window_end,
            )
            .group_by(Payment.currency)
        )
        if currency_code is not None:
            revenue_stmt = revenue_stmt.where(Payment.currency == currency_code)
        for row_currency, amount_sum in self._session.execute(revenue_stmt).all():
            bucket = revenue.setdefault(row_currency, CurrencyTotals(row_currency))
            bucket.add(int(amount_sum or 0))

        # Refunds are recorded facts, not netted silently into revenue: the
        # snapshot reports gross revenue and refunds side by side.
        refunds: dict[str, CurrencyTotals] = {}
        refund_stmt = (
            select(Refund.currency, func.sum(Refund.amount_minor))
            .where(
                Refund.created_at >= window_start,
                Refund.created_at <= window_end,
            )
            .group_by(Refund.currency)
        )
        if currency_code is not None:
            refund_stmt = refund_stmt.where(Refund.currency == currency_code)
        for row_currency, amount_sum in self._session.execute(refund_stmt).all():
            bucket = refunds.setdefault(row_currency, CurrencyTotals(row_currency))
            bucket.add(int(amount_sum or 0))

        receivables: dict[str, CurrencyTotals] = {}
        overdue_count = 0
        open_stmt = (
            select(
                Invoice.currency,
                func.sum(Invoice.total_minor - Invoice.amount_paid_minor),
                func.count().filter(Invoice.due_date < now),
            )
            .where(Invoice.status == InvoiceStatus.open)
            .group_by(Invoice.currency)
        )
        if currency_code is not None:
            open_stmt = open_stmt.where(Invoice.currency == currency_code)
        for row_currency, remaining_sum, overdue in self._session.execute(
            open_stmt
        ).all():
            bucket = receivables.setdefault(row_currency, CurrencyTotals(row_currency))
            bucket.add(int(remaining_sum or 0))
            overdue_count += overdue or 0

        return {
            "as_of": now.isoformat(),
            "window": {
                "start_date": window_start.isoformat(),
                "end_date": window_end.isoformat(),
            },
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

    # -- AR aging / overdue worklist (Sprint 2) ---------------------------

    @staticmethod
    def _currency(currency: str | None) -> str | None:
        if currency is None:
            return None
        code = currency.upper()
        if not is_valid_currency(code):
            from app.core.errors import ValidationError

            raise ValidationError(
                "Unsupported currency.", details={"field": "currency"}
            )
        return code

    def ar_aging(
        self, *, currency: str | None = None, now: datetime | None = None
    ) -> dict[str, object]:
        """Open receivable ageing buckets per currency (integer minor units)."""
        as_of = now or utcnow()
        currency_code = self._currency(currency)
        buckets = ("current", "1_30_days", "31_60_days", "61_90_days", "90_plus_days")
        days_overdue = func.greatest(
            0,
            func.floor(
                func.extract("epoch", as_of - Invoice.due_date) / 86400.0
            ).cast(BigInteger),
        )
        bucket_expr = case(
            (Invoice.due_date >= as_of, literal("current")),
            (days_overdue <= 30, literal("1_30_days")),
            (days_overdue <= 60, literal("31_60_days")),
            (days_overdue <= 90, literal("61_90_days")),
            else_=literal("90_plus_days"),
        )
        stmt = (
            select(
                Invoice.currency,
                bucket_expr.label("bucket"),
                func.sum(Invoice.total_minor - Invoice.amount_paid_minor),
                func.count(),
            )
            .where(Invoice.status == InvoiceStatus.open)
            .group_by(Invoice.currency, bucket_expr)
        )
        if currency_code is not None:
            stmt = stmt.where(Invoice.currency == currency_code)
        by_currency: dict[str, dict[str, object]] = {}
        for row_currency, bucket, amount_sum, count in self._session.execute(stmt).all():
            entry = by_currency.setdefault(
                row_currency,
                {
                    "currency": row_currency,
                    **{name: {"amount_minor": 0, "invoice_count": 0} for name in buckets},
                    "total_minor": 0,
                    "invoice_count": 0,
                },
            )
            amount = int(amount_sum or 0)
            entry[bucket] = {"amount_minor": amount, "invoice_count": int(count)}
            entry["total_minor"] = int(entry["total_minor"]) + amount  # type: ignore[call-overload]
            entry["invoice_count"] = int(entry["invoice_count"]) + int(count)  # type: ignore[call-overload]
        return {
            "as_of": as_of.isoformat(),
            "buckets": buckets,
            "by_currency": list(by_currency.values()),
        }

    def overdue_worklist(
        self, *, currency: str | None = None, now: datetime | None = None
    ) -> list[dict[str, object]]:
        """Open, past-due invoices ordered by age (oldest first)."""
        as_of = now or utcnow()
        currency_code = self._currency(currency)
        stmt = (
            select(
                Invoice.id,
                Invoice.number,
                Invoice.customer_id,
                User.email,
                User.full_name,
                Invoice.currency,
                (Invoice.total_minor - Invoice.amount_paid_minor).label("remaining"),
                Invoice.due_date,
                Invoice.issued_at,
            )
            .join(User, User.id == Invoice.customer_id, isouter=True)
            .where(
                Invoice.status == InvoiceStatus.open,
                Invoice.due_date < as_of,
                Invoice.total_minor > Invoice.amount_paid_minor,
            )
            .order_by(Invoice.due_date)
        )
        if currency_code is not None:
            stmt = stmt.where(Invoice.currency == currency_code)
        rows = []
        for (
            invoice_id,
            number,
            customer_id,
            email,
            full_name,
            row_currency,
            remaining,
            due_date,
            issued_at,
        ) in self._session.execute(stmt).all():
            rows.append(
                {
                    "invoice_id": str(invoice_id),
                    "number": number,
                    "customer_id": str(customer_id),
                    "customer_email": email,
                    "customer_name": full_name,
                    "currency": row_currency,
                    "remaining_minor": int(remaining or 0),
                    "due_date": due_date.isoformat() if due_date else None,
                    "issued_at": issued_at.isoformat() if issued_at else None,
                    "days_overdue": max(0, (as_of - due_date).days) if due_date else 0,
                }
            )
        return rows

    def overdue_csv(
        self, *, currency: str | None = None, now: datetime | None = None
    ) -> str:
        """CSV export of the overdue worklist (stable column order)."""
        columns = [
            "number",
            "customer_name",
            "customer_email",
            "currency",
            "remaining_minor",
            "due_date",
            "days_overdue",
        ]
        buffer = io.StringIO()
        writer = csv.DictWriter(buffer, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        for row in self.overdue_worklist(currency=currency, now=now):
            writer.writerow(row)
        return buffer.getvalue()
