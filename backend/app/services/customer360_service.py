"""Customer 360: one real, read-only view of a customer's billing life.

Everything here is derived from committed rows (subscriptions, invoices,
payments, refunds) - the overview never estimates or forecasts.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from datetime import UTC, datetime

from sqlalchemy import Row, func, select
from sqlalchemy.orm import Session

from app.core.errors import NotFoundError, ValidationError
from app.models.catalog import Plan, Product
from app.models.invoices import Invoice, InvoiceStatus
from app.models.payments import Payment, PaymentStatus, Refund
from app.models.subscriptions import Subscription, SubscriptionStatus
from app.models.user import User, UserRole
from app.schemas.customer360 import (
    CustomerAmount,
    CustomerOverviewOut,
    CustomerSubscriptionRow,
    CustomerTotals,
)

RECENT_LIMIT = 100
BILLABLE_STATUSES = (
    SubscriptionStatus.active,
    SubscriptionStatus.trialing,
    SubscriptionStatus.past_due,
)


def _amounts(rows: Iterable[Row[str, int]]) -> list[CustomerAmount]:
    return [
        CustomerAmount(currency=row[0], amount_minor=int(row[1] or 0))
        for row in sorted(rows)
    ]


class Customer360Service:
    def __init__(self, session: Session) -> None:
        self._session = session

    def overview(self, customer_id: uuid.UUID) -> CustomerOverviewOut:
        customer = self._session.get(User, customer_id)
        if customer is None:
            raise NotFoundError("Customer not found.")
        if customer.role != UserRole.customer:
            raise ValidationError(
                "Customer 360 is for customer accounts.",
                details={"field": "customer_id"},
            )

        subscriptions = list(
            self._session.scalars(
                select(Subscription)
                .where(Subscription.customer_id == customer_id)
                .order_by(Subscription.created_at.desc())
            )
        )
        plans: dict[uuid.UUID, tuple[Plan, Product]] = {}
        if subscriptions:
            plan_ids = {subscription.plan_id for subscription in subscriptions}
            for plan, product in self._session.execute(
                select(Plan, Product)
                .join(Product, Product.id == Plan.product_id)
                .where(Plan.id.in_(plan_ids))
            ).all():
                plans[plan.id] = (plan, product)

        invoices = list(
            self._session.scalars(
                select(Invoice)
                .where(Invoice.customer_id == customer_id)
                .order_by(Invoice.issued_at.desc())
                .limit(RECENT_LIMIT)
            )
        )
        payments = list(
            self._session.scalars(
                select(Payment)
                .where(Payment.customer_id == customer_id)
                .order_by(Payment.created_at.desc())
                .limit(RECENT_LIMIT)
            )
        )
        refunds = list(
            self._session.scalars(
                select(Refund)
                .where(Refund.customer_id == customer_id)
                .order_by(Refund.created_at.desc())
                .limit(RECENT_LIMIT)
            )
        )

        paid = self._session.execute(
            select(Payment.currency, func.sum(Payment.amount_minor))
            .where(
                Payment.customer_id == customer_id,
                Payment.status == PaymentStatus.succeeded,
            )
            .group_by(Payment.currency)
        ).all()
        refunded = self._session.execute(
            select(Refund.currency, func.sum(Refund.amount_minor))
            .where(Refund.customer_id == customer_id)
            .group_by(Refund.currency)
        ).all()
        open_balance = self._session.execute(
            select(
                Invoice.currency,
                func.sum(Invoice.total_minor - Invoice.amount_paid_minor),
            )
            .where(
                Invoice.customer_id == customer_id,
                Invoice.status == InvoiceStatus.open,
            )
            .group_by(Invoice.currency)
        ).all()

        now = datetime.now(UTC)
        overdue = self._session.scalar(
            select(func.count())
            .select_from(Invoice)
            .where(
                Invoice.customer_id == customer_id,
                Invoice.status == InvoiceStatus.open,
                Invoice.due_date < now,
            )
        )
        active_count = sum(
            1 for subscription in subscriptions if subscription.status in BILLABLE_STATUSES
        )

        rows: list[CustomerSubscriptionRow] = []
        for subscription in subscriptions:
            catalog_row = plans.get(subscription.plan_id)
            rows.append(
                CustomerSubscriptionRow(
                    id=subscription.id,
                    plan_name=catalog_row[0].name if catalog_row else "Unknown plan",
                    product_name=catalog_row[1].name if catalog_row else "-",
                    status=subscription.status,
                    quantity=subscription.quantity,
                    unit_amount_minor=subscription.unit_amount_minor,
                    currency=subscription.currency,
                    current_period_start=subscription.current_period_start,
                    current_period_end=subscription.current_period_end,
                    trial_ends_at=subscription.trial_ends_at,
                )
            )

        return CustomerOverviewOut(
            customer=customer,
            subscriptions=rows,
            invoices=invoices,
            payments=payments,
            refunds=refunds,
            totals=CustomerTotals(
                paid=_amounts(paid),
                refunded=_amounts(refunded),
                open_balance=_amounts(open_balance),
                overdue_invoices=int(overdue or 0),
                active_subscriptions=active_count,
            ),
        )
