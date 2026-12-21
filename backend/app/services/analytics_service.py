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
from dataclasses import dataclass, field
from datetime import datetime
from typing import TypedDict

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
from app.models.catalog import IntervalUnit, Plan, Product
from app.models.invoices import Invoice, InvoiceStatus
from app.models.payments import Payment, PaymentStatus, Refund
from app.models.plan_changes import SubscriptionPlanChange
from app.models.recognition import RevenueScheduleEntry
from app.models.subscriptions import Subscription, SubscriptionStatus
from app.models.user import User

# Monthly normalization factors, shared by the Python helper and the SQL
# expression below so they can never drift apart. Annual plans are divided by
# 12 exactly (half-up); the old 833-basis-point approximation lost money on
# large annual contracts (Sprint 3 fix).
_DAY_TO_MONTH_BP = 3000  # x30
_WEEK_TO_MONTH = 4

_MONTHLY_DIVISOR = literal(10_000, type_=BigInteger)


class _CohortMember(TypedDict):
    monthly_minor: int
    canceled_at: datetime | None


def _monthly_expr(amount: ColumnElement[int]) -> ColumnElement[int]:
    """Normalize an amount per plan interval to a monthly figure.

    ``round_half_up(v, bp) == (v * bp + 5000) // 10000``; Postgres ``/`` on
    integers truncates, which matches ``//`` for non-negative values.
    Annual amounts use exact integer division by 12 instead of a rounded
    basis-point factor. The result is coerced to BigInteger so SUM returns
    Python ints.
    """
    day_monthly = func.floor(
        (amount * _DAY_TO_MONTH_BP + 5_000) / _MONTHLY_DIVISOR
    )
    year_monthly = (amount + 6) / literal(12, type_=BigInteger)
    expr = case(
        (Plan.interval_unit == IntervalUnit.day, day_monthly),
        (Plan.interval_unit == IntervalUnit.year, year_monthly),
        (Plan.interval_unit == IntervalUnit.week, amount * _WEEK_TO_MONTH),
        else_=amount,
    )
    return type_coerce(expr, BigInteger)


def _monthly_amount_expr() -> ColumnElement[int]:
    """Per-subscription monthly revenue, rounded like the Python helper."""
    return _monthly_expr(Subscription.unit_amount_minor * Subscription.quantity)


@dataclass
class CurrencyTotals:
    currency: str
    minor: int = 0

    def add(self, amount: int) -> None:
        self.minor += amount

    def as_dict(self) -> dict[str, object]:
        return {"currency": self.currency, "amount_minor": self.minor}


@dataclass
class ProductMargin:
    product_id: str
    product_name: str
    subscription_count: int
    quantity: int
    revenue_minor: int
    cost_minor: int

    @property
    def margin_minor(self) -> int:
        return self.revenue_minor - self.cost_minor

    def as_dict(self) -> dict[str, object]:
        return {
            "product_id": self.product_id,
            "product_name": self.product_name,
            "subscription_count": self.subscription_count,
            "quantity": self.quantity,
            "revenue_minor": self.revenue_minor,
            "cost_minor": self.cost_minor,
            "margin_minor": self.margin_minor,
            "margin_bps": margin_bps(self.revenue_minor, self.margin_minor),
        }


@dataclass
class CurrencyMargins:
    currency: str
    subscription_count: int = 0
    quantity: int = 0
    revenue_minor: int = 0
    cost_minor: int = 0
    products: list[ProductMargin] = field(default_factory=list)

    @property
    def margin_minor(self) -> int:
        return self.revenue_minor - self.cost_minor

    def add(self, product: ProductMargin) -> None:
        self.subscription_count += product.subscription_count
        self.quantity += product.quantity
        self.revenue_minor += product.revenue_minor
        self.cost_minor += product.cost_minor
        self.products.append(product)

    def as_dict(self) -> dict[str, object]:
        return {
            "currency": self.currency,
            "subscription_count": self.subscription_count,
            "quantity": self.quantity,
            "revenue_minor": self.revenue_minor,
            "cost_minor": self.cost_minor,
            "margin_minor": self.margin_minor,
            "margin_bps": margin_bps(self.revenue_minor, self.margin_minor),
            "products": [product.as_dict() for product in self.products],
        }


def margin_bps(revenue_minor: int, margin_minor: int) -> int | None:
    """Gross margin as basis points (2500 = 25%), or None without revenue."""
    if revenue_minor <= 0:
        return None
    return round(margin_minor * 10_000 / revenue_minor)


def normalize_to_month(amount_minor: int, unit: str) -> int:
    """Normalize one subscription's amount to monthly (Python-side helper).

    Kept for non-SQL callers and tests; mirrors ``_monthly_expr``.
    """
    if unit == "day":
        return (amount_minor * _DAY_TO_MONTH_BP + 5_000) // 10_000
    if unit == "week":
        return amount_minor * _WEEK_TO_MONTH
    if unit == "year":
        return (amount_minor + 6) // 12
    return amount_minor


def _month_start(value: datetime) -> datetime:
    return value.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def _add_months(value: datetime, months: int) -> datetime:
    index = value.year * 12 + (value.month - 1) + months
    return value.replace(year=index // 12, month=index % 12 + 1, day=1)


def _bps(numerator: int, denominator: int) -> int | None:
    if denominator <= 0:
        return None
    return (numerator * 10_000 + denominator // 2) // denominator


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

    # -- margin reporting (Sprint 2 follow-up) ----------------------------

    def margins(self, *, currency: str | None = None) -> dict[str, object]:
        """Gross margin on the recurring subscription book, per product.

        Revenue and cost are normalized to a monthly figure with the same
        interval rules as MRR, so a plan's price and its product cost are
        compared on one basis regardless of billing interval. Cost uses the
        product's *current* ``cost_price_minor``; issued invoices are never
        rewritten and line-item history keeps its own frozen amounts. Only
        subscriptions that currently generate invoices (active, past_due) are
        included, matching the MRR definition; metered usage and tax are
        excluded because neither has a product-cost basis here.
        """
        as_of = utcnow()
        currency_code = self._currency(currency)
        revenue_expr = _monthly_expr(
            Subscription.unit_amount_minor * Subscription.quantity
        )
        cost_expr = _monthly_expr(
            Product.cost_price_minor * Subscription.quantity
        )
        stmt = (
            select(
                Subscription.currency,
                Product.id,
                Product.name,
                func.count(),
                func.sum(Subscription.quantity),
                func.sum(revenue_expr),
                func.sum(cost_expr),
            )
            .join(Plan, Subscription.plan_id == Plan.id)
            .join(Product, Product.id == Plan.product_id)
            .where(
                Subscription.status.in_(
                    (SubscriptionStatus.active, SubscriptionStatus.past_due)
                )
            )
            .group_by(Subscription.currency, Product.id, Product.name)
            .order_by(Subscription.currency, Product.name)
        )
        if currency_code is not None:
            stmt = stmt.where(Subscription.currency == currency_code)
        by_currency: dict[str, CurrencyMargins] = {}
        for (
            row_currency,
            product_id,
            product_name,
            count,
            quantity,
            revenue,
            cost,
        ) in self._session.execute(stmt).all():
            product = ProductMargin(
                product_id=str(product_id),
                product_name=product_name,
                subscription_count=int(count),
                quantity=int(quantity or 0),
                revenue_minor=int(revenue or 0),
                cost_minor=int(cost or 0),
            )
            bucket = by_currency.setdefault(
                row_currency, CurrencyMargins(row_currency)
            )
            bucket.add(product)
        return {
            "as_of": as_of.isoformat(),
            "basis": (
                "Recurring subscription book normalized to monthly; "
                "current product cost price; tax and metered usage excluded."
            ),
            "by_currency": [bucket.as_dict() for bucket in by_currency.values()],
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

    # -- MRR movement, NRR, churn and cohorts (Sprint 3) ------------------

    def _mrr_rows(self, currency_code: str | None) -> dict[str, int]:
        stmt = (
            select(
                Subscription.currency,
                func.sum(_monthly_amount_expr()),
            )
            .join(Plan, Subscription.plan_id == Plan.id, isouter=True)
            .where(
                Subscription.status.in_(
                    (SubscriptionStatus.active, SubscriptionStatus.past_due)
                )
            )
            .group_by(Subscription.currency)
        )
        if currency_code is not None:
            stmt = stmt.where(Subscription.currency == currency_code)
        return {
            row_currency: int(amount or 0)
            for row_currency, amount in self._session.execute(stmt).all()
        }

    def _live_logo_counts(self, currency_code: str | None) -> dict[str, int]:
        stmt = (
            select(Subscription.currency, func.count())
            .where(
                Subscription.status.in_(
                    (SubscriptionStatus.active, SubscriptionStatus.past_due)
                )
            )
            .group_by(Subscription.currency)
        )
        if currency_code is not None:
            stmt = stmt.where(Subscription.currency == currency_code)
        return {
            row_currency: int(count)
            for row_currency, count in self._session.execute(stmt).all()
        }

    def mrr_movement(
        self,
        *,
        start_date: datetime | None = None,
        end_date: datetime | None = None,
        currency: str | None = None,
    ) -> dict[str, object]:
        """MRR waterfall, ARR, NRR and logo/revenue churn for a window.

        The waterfall is derived from committed rows only:

        - **New**: live subscriptions created inside the window;
        - **Churned**: subscriptions that reached ``canceled``/``expired`` in
          the window (``canceled_at``, falling back to ``updated_at``);
        - **Expansion/Contraction**: recorded plan changes' normalised monthly
          delta, split by sign.

        ``starting_mrr`` is backed out of the current book and the movements
        (``ending - new - expansion + contraction + churned``), so the identity
        ``ending = starting + new + expansion - contraction - churned`` holds
        for every currency. NRR excludes new logos, as it should.
        """
        now = end_date or utcnow()
        window_start = start_date or _month_start(now)
        currency_code = self._currency(currency)

        ending = self._mrr_rows(currency_code)
        live_logos = self._live_logo_counts(currency_code)

        new_stmt = (
            select(
                Subscription.currency,
                func.count(),
                func.sum(_monthly_amount_expr()),
            )
            .join(Plan, Subscription.plan_id == Plan.id, isouter=True)
            .where(
                Subscription.status.in_(
                    (SubscriptionStatus.active, SubscriptionStatus.past_due)
                ),
                Subscription.created_at >= window_start,
                Subscription.created_at <= now,
            )
            .group_by(Subscription.currency)
        )
        if currency_code is not None:
            new_stmt = new_stmt.where(Subscription.currency == currency_code)
        new_mrr: dict[str, int] = {}
        new_logos: dict[str, int] = {}
        for row_currency, count, amount in self._session.execute(new_stmt).all():
            new_mrr[row_currency] = int(amount or 0)
            new_logos[row_currency] = int(count)

        churn_stmt = (
            select(
                Subscription.currency,
                func.count(),
                func.sum(_monthly_amount_expr()),
            )
            .join(Plan, Subscription.plan_id == Plan.id, isouter=True)
            .where(
                Subscription.status.in_(
                    (SubscriptionStatus.canceled, SubscriptionStatus.expired)
                ),
                func.coalesce(
                    Subscription.canceled_at, Subscription.updated_at
                )
                >= window_start,
                func.coalesce(
                    Subscription.canceled_at, Subscription.updated_at
                )
                <= now,
            )
            .group_by(Subscription.currency)
        )
        if currency_code is not None:
            churn_stmt = churn_stmt.where(Subscription.currency == currency_code)
        churned_mrr: dict[str, int] = {}
        churned_logos: dict[str, int] = {}
        for row_currency, count, amount in self._session.execute(churn_stmt).all():
            churned_mrr[row_currency] = int(amount or 0)
            churned_logos[row_currency] = int(count)

        change_stmt = (
            select(
                SubscriptionPlanChange.currency,
                func.sum(
                    case(
                        (
                            SubscriptionPlanChange.mrr_delta_minor > 0,
                            SubscriptionPlanChange.mrr_delta_minor,
                        ),
                        else_=0,
                    )
                ),
                func.sum(
                    case(
                        (
                            SubscriptionPlanChange.mrr_delta_minor < 0,
                            -SubscriptionPlanChange.mrr_delta_minor,
                        ),
                        else_=0,
                    )
                ),
            )
            .where(
                SubscriptionPlanChange.created_at >= window_start,
                SubscriptionPlanChange.created_at <= now,
            )
            .group_by(SubscriptionPlanChange.currency)
        )
        if currency_code is not None:
            change_stmt = change_stmt.where(
                SubscriptionPlanChange.currency == currency_code
            )
        expansion: dict[str, int] = {}
        contraction: dict[str, int] = {}
        for row_currency, up, down in self._session.execute(change_stmt).all():
            expansion[row_currency] = int(up or 0)
            contraction[row_currency] = int(down or 0)

        currencies = sorted(
            set(ending)
            | set(new_mrr)
            | set(churned_mrr)
            | set(expansion)
            | set(contraction)
            | set(live_logos)
        )
        movement = []
        arr = []
        for code in currencies:
            end = ending.get(code, 0)
            new = new_mrr.get(code, 0)
            churned = churned_mrr.get(code, 0)
            up = expansion.get(code, 0)
            down = contraction.get(code, 0)
            net_new = new + up - down - churned
            start = end - net_new
            nrr_numerator = start + up - down - churned
            logo_start = (
                live_logos.get(code, 0)
                + churned_logos.get(code, 0)
                - new_logos.get(code, 0)
            )
            movement.append(
                {
                    "currency": code,
                    "starting_mrr_minor": start,
                    "ending_mrr_minor": end,
                    "new_mrr_minor": new,
                    "expansion_mrr_minor": up,
                    "contraction_mrr_minor": down,
                    "churned_mrr_minor": churned,
                    "net_new_mrr_minor": net_new,
                    "nrr_bps": _bps(nrr_numerator, start),
                    "starting_logos": logo_start,
                    "new_logos": new_logos.get(code, 0),
                    "churned_logos": churned_logos.get(code, 0),
                    "logo_churn_bps": _bps(churned_logos.get(code, 0), logo_start),
                    "revenue_churn_bps": _bps(churned, start),
                }
            )
            arr.append({"currency": code, "amount_minor": end * 12})
        return {
            "as_of": now.isoformat(),
            "window": {
                "start_date": window_start.isoformat(),
                "end_date": now.isoformat(),
            },
            "movement_by_currency": movement,
            "arr_by_currency": arr,
        }

    def cohort_retention(
        self,
        *,
        months: int = 12,
        currency: str | None = None,
        as_of: datetime | None = None,
    ) -> dict[str, object]:
        """Logo and revenue retention for the last ``months`` sign-up cohorts.

        A subscription belongs to the cohort of its ``created_at`` month. It is
        retained at month offset *n* when it had not been canceled before the
        first instant of *cohort month + n* (``canceled_at``; a terminal row
        without it falls back to ``updated_at``). Revenue retention compares
        the monthly amount of survivors with the cohort's original monthly
        amount, so an expansion still counts as retained revenue.
        """
        if months < 1 or months > 24:
            from app.core.errors import ValidationError

            raise ValidationError(
                "months must be between 1 and 24.",
                details={"field": "months"},
            )
        now = as_of or utcnow()
        current_month = _month_start(now)
        first_month = _add_months(current_month, -(months - 1))
        currency_code = self._currency(currency)
        stmt = (
            select(
                Subscription.id,
                Subscription.created_at,
                Subscription.canceled_at,
                Subscription.updated_at,
                Subscription.status,
                _monthly_amount_expr(),
            )
            .join(Plan, Subscription.plan_id == Plan.id, isouter=True)
            .where(Subscription.created_at >= first_month)
        )
        if currency_code is not None:
            stmt = stmt.where(Subscription.currency == currency_code)
        rows = self._session.execute(stmt).all()

        cohorts: dict[datetime, list[_CohortMember]] = {}
        for (
            _subscription_id,
            created_at,
            canceled_at,
            updated_at,
            status,
            monthly,
        ) in rows:
            cohort_month = _month_start(created_at)
            terminal_at = canceled_at
            if terminal_at is None and status in (
                SubscriptionStatus.canceled,
                SubscriptionStatus.expired,
            ):
                terminal_at = updated_at
            cohorts.setdefault(cohort_month, []).append(
                {
                    "monthly_minor": int(monthly or 0),
                    "canceled_at": terminal_at,
                }
            )

        matrix = []
        for cohort_month in sorted(cohorts):
            members = cohorts[cohort_month]
            cohort_size = len(members)
            cohort_mrr = sum(int(member["monthly_minor"]) for member in members)
            available = (current_month.year - cohort_month.year) * 12 + (
                current_month.month - cohort_month.month
            )
            points = []
            for offset in range(0, min(available, 11) + 1):
                boundary = _add_months(cohort_month, offset)
                survivors = [
                    member
                    for member in members
                    if member["canceled_at"] is None
                    or member["canceled_at"] >= boundary
                ]
                survivor_mrr = sum(
                    int(member["monthly_minor"]) for member in survivors
                )
                points.append(
                    {
                        "month_offset": offset,
                        "period_start": boundary.isoformat(),
                        "retained_logos": len(survivors),
                        "logo_retention_bps": _bps(len(survivors), cohort_size),
                        "retained_mrr_minor": survivor_mrr,
                        "revenue_retention_bps": _bps(survivor_mrr, cohort_mrr),
                    }
                )
            matrix.append(
                {
                    "cohort": cohort_month.date().isoformat(),
                    "cohort_size": cohort_size,
                    "cohort_mrr_minor": cohort_mrr,
                    "months": points,
                }
            )
        return {
            "as_of": now.isoformat(),
            "months": months,
            "cohorts": matrix,
        }

    # -- Revenue recognition report (Sprint 3) ----------------------------

    def revenue_recognition(
        self,
        *,
        start_date: datetime | None = None,
        end_date: datetime | None = None,
        currency: str | None = None,
    ) -> dict[str, object]:
        """Cash collected vs revenue recognized vs deferred balance.

        Cash is what customers actually paid in the window. Recognized revenue
        comes from each paid invoice's straight-line schedule; the deferred
        balance is the contract value not yet earned as of the window end.
        """
        now = end_date or utcnow()
        window_start = start_date or _month_start(now)
        currency_code = self._currency(currency)

        cash_stmt = (
            select(Payment.currency, func.sum(Payment.amount_minor))
            .where(
                Payment.status == PaymentStatus.succeeded,
                Payment.succeeded_at >= window_start,
                Payment.succeeded_at <= now,
            )
            .group_by(Payment.currency)
        )
        if currency_code is not None:
            cash_stmt = cash_stmt.where(Payment.currency == currency_code)
        cash = {
            row_currency: int(amount or 0)
            for row_currency, amount in self._session.execute(cash_stmt).all()
        }

        recognized_stmt = (
            select(
                RevenueScheduleEntry.currency,
                func.sum(RevenueScheduleEntry.recognized_minor),
            )
            .where(
                RevenueScheduleEntry.period_start >= window_start,
                RevenueScheduleEntry.period_start <= now,
            )
            .group_by(RevenueScheduleEntry.currency)
        )
        if currency_code is not None:
            recognized_stmt = recognized_stmt.where(
                RevenueScheduleEntry.currency == currency_code
            )
        recognized = {
            row_currency: int(amount or 0)
            for row_currency, amount in self._session.execute(
                recognized_stmt
            ).all()
        }

        ranked = (
            select(
                RevenueScheduleEntry.invoice_id,
                RevenueScheduleEntry.currency,
                func.max(RevenueScheduleEntry.total_contract_minor).label("total"),
                func.sum(
                    case(
                        (
                            RevenueScheduleEntry.period_start <= now,
                            RevenueScheduleEntry.recognized_minor,
                        ),
                        else_=0,
                    )
                ).label("recognized"),
            )
            .group_by(
                RevenueScheduleEntry.invoice_id, RevenueScheduleEntry.currency
            )
            .subquery()
        )
        deferred_expr = func.greatest(
            ranked.c.total - ranked.c.recognized, literal(0, type_=BigInteger)
        )
        deferred_stmt = (
            select(ranked.c.currency, func.sum(deferred_expr))
            .group_by(ranked.c.currency)
        )
        if currency_code is not None:
            deferred_stmt = deferred_stmt.where(ranked.c.currency == currency_code)
        deferred = {
            row_currency: int(amount or 0)
            for row_currency, amount in self._session.execute(deferred_stmt).all()
        }

        by_currency = []
        for code in sorted(set(cash) | set(recognized) | set(deferred)):
            by_currency.append(
                {
                    "currency": code,
                    "cash_collected_minor": cash.get(code, 0),
                    "recognized_minor": recognized.get(code, 0),
                    "deferred_balance_minor": deferred.get(code, 0),
                }
            )
        return {
            "as_of": now.isoformat(),
            "window": {
                "start_date": window_start.isoformat(),
                "end_date": now.isoformat(),
            },
            "by_currency": by_currency,
        }

    def revenue_recognition_csv(
        self,
        *,
        start_date: datetime | None = None,
        end_date: datetime | None = None,
        currency: str | None = None,
    ) -> str:
        """CSV export of the revenue recognition report."""
        columns = [
            "currency",
            "cash_collected_minor",
            "recognized_minor",
            "deferred_balance_minor",
        ]
        buffer = io.StringIO()
        writer = csv.DictWriter(buffer, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        report = self.revenue_recognition(
            start_date=start_date, end_date=end_date, currency=currency
        )
        rows = report["by_currency"]
        if isinstance(rows, list):
            for row in rows:
                writer.writerow(row)
        return buffer.getvalue()
