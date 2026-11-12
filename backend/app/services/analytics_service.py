"""Admin analytics: subscription MRR, revenue, receivables, status counts.

All figures are integer minor units grouped by currency (never mixed), and
every number is derived from committed rows only - no estimates. MRR
normalizes subscription amounts to monthly (weeks x4, years /12, days x30)
and counts only subscriptions that currently generate invoices (active,
past_due, trialing-with-impending-conversion is out until conversion).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.money import round_half_up
from app.models.catalog import Plan
from app.models.invoices import Invoice, InvoiceStatus
from app.models.payments import Payment, PaymentStatus
from app.models.subscriptions import Subscription, SubscriptionStatus


@dataclass
class CurrencyTotals:
    currency: str
    minor: int = 0

    def add(self, amount: int) -> None:
        self.minor += amount

    def as_dict(self) -> dict[str, object]:
        return {"currency": self.currency, "amount_minor": self.minor}


def _normalize_to_month(amount_minor: int, unit: str, count: int) -> int:
    if count <= 0:
        return amount_minor
    per_period = amount_minor
    if unit == "day":
        per_period = round_half_up(amount_minor, 3000)  # x30
    elif unit == "week":
        per_period = amount_minor * 4
    elif unit == "year":
        per_period = round_half_up(amount_minor, 833)  # /12
    return per_period * count


class AnalyticsService:
    def __init__(self, session: Session) -> None:
        self._session = session

    def snapshot(self) -> dict[str, object]:
        now = datetime.now(UTC)
        month_start = now.replace(
            day=1, hour=0, minute=0, second=0, microsecond=0
        )

        mrr: dict[str, CurrencyTotals] = {}
        subscriptions = self._session.scalars(select(Subscription)).all()
        plans: dict[uuid.UUID, Plan] = {
            plan.id: plan
            for plan in self._session.scalars(select(Plan)).all()
        }
        status_counts: dict[str, int] = {}
        for sub in subscriptions:
            status_counts[sub.status.value] = (
                status_counts.get(sub.status.value, 0) + 1
            )
            if sub.status in (
                SubscriptionStatus.active,
                SubscriptionStatus.past_due,
            ):
                plan = plans.get(sub.plan_id)
                interval_unit = (
                    plan.interval_unit.value if plan is not None else "month"
                )
                mrr_amount = _normalize_to_month(
                    sub.unit_amount_minor, interval_unit, 1
                )
                bucket = mrr.setdefault(
                    sub.currency, CurrencyTotals(sub.currency)
                )
                bucket.add(mrr_amount * sub.quantity)

        revenue: dict[str, CurrencyTotals] = {}
        payments = self._session.scalars(
            select(Payment).where(
                Payment.status == PaymentStatus.succeeded,
                Payment.succeeded_at >= month_start,
            )
        ).all()
        for payment in payments:
            bucket = revenue.setdefault(
                payment.currency, CurrencyTotals(payment.currency)
            )
            bucket.add(payment.amount_minor)

        receivables: dict[str, CurrencyTotals] = {}
        overdue_count = 0
        open_invoices = self._session.scalars(
            select(Invoice).where(Invoice.status == InvoiceStatus.open)
        ).all()
        for invoice in open_invoices:
            bucket = receivables.setdefault(
                invoice.currency, CurrencyTotals(invoice.currency)
            )
            bucket.add(invoice.total_minor - invoice.amount_paid_minor)
            if invoice.due_date < now:
                overdue_count += 1

        return {
            "as_of": now.isoformat(),
            "subscription_counts": status_counts,
            "mrr_by_currency": [b.as_dict() for b in mrr.values()],
            "revenue_this_month_by_currency": [
                b.as_dict() for b in revenue.values()
            ],
            "open_receivables_by_currency": [
                b.as_dict() for b in receivables.values()
            ],
            "overdue_invoices": overdue_count,
        }
