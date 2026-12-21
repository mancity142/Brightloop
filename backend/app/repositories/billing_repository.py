"""Database access for quotes and subscriptions."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, cast

from sqlalchemy import func, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import Session

from app.core.pagination import keyset_condition
from app.models.quotes import Quote, QuoteStatus, QuoteTemplate
from app.models.subscriptions import LIVE_STATUSES, Subscription, SubscriptionStatus


class QuoteRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def create(self, **fields: object) -> Quote:
        quote = Quote(**fields)
        self._session.add(quote)
        self._session.flush()
        return quote

    def get(self, quote_id: uuid.UUID) -> Quote | None:
        return self._session.get(Quote, quote_id)

    def list_for(self, *, customer_id: uuid.UUID | None, status: QuoteStatus | None,
                 limit: int, offset: int) -> list[Quote]:
        stmt = select(Quote).order_by(Quote.created_at.desc())
        if customer_id is not None:
            stmt = stmt.where(Quote.customer_id == customer_id)
        if status is not None:
            stmt = stmt.where(Quote.status == status)
        return list(self._session.scalars(stmt.limit(limit).offset(offset)))

    # -- Templates --------------------------------------------------------

    def create_template(self, **fields: object) -> QuoteTemplate:
        template = QuoteTemplate(**fields)
        self._session.add(template)
        self._session.flush()
        return template

    def get_template(self, template_id: uuid.UUID) -> QuoteTemplate | None:
        return self._session.get(QuoteTemplate, template_id)

    def get_template_by_name(self, name: str) -> QuoteTemplate | None:
        return self._session.scalar(
            select(QuoteTemplate).where(QuoteTemplate.name == name)
        )

    def list_templates(self) -> list[QuoteTemplate]:
        return list(
            self._session.scalars(
                select(QuoteTemplate).order_by(QuoteTemplate.created_at)
            )
        )


class SubscriptionRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def create(self, **fields: object) -> Subscription:
        subscription = Subscription(**fields)
        self._session.add(subscription)
        self._session.flush()
        return subscription

    def get(self, subscription_id: uuid.UUID) -> Subscription | None:
        return self._session.get(Subscription, subscription_id)

    def get_for_update(self, subscription_id: uuid.UUID) -> Subscription | None:
        """Row-locked read for lifecycle mutations (serialized writes)."""
        return self._session.scalar(
            select(Subscription)
            .where(Subscription.id == subscription_id)
            .with_for_update()
        )

    def get_live_for_customer_plan(
        self, *, customer_id: uuid.UUID, plan_id: uuid.UUID
    ) -> Subscription | None:
        """The live subscription this customer already holds on this plan."""
        return self._session.scalar(
            select(Subscription)
            .where(
                Subscription.customer_id == customer_id,
                Subscription.plan_id == plan_id,
                Subscription.status.in_(LIVE_STATUSES),
            )
            .limit(1)
        )

    def get_by_quote(self, quote_id: uuid.UUID) -> Subscription | None:
        return self._session.scalar(
            select(Subscription).where(Subscription.quote_id == quote_id)
        )

    def list_for(self, *, customer_id: uuid.UUID | None,
                 status: SubscriptionStatus | None, limit: int, offset: int,
                 cursor: str | None = None
                 ) -> list[Subscription]:
        stmt = select(Subscription).order_by(
            Subscription.created_at.desc(), Subscription.id.desc()
        )
        if customer_id is not None:
            stmt = stmt.where(Subscription.customer_id == customer_id)
        if status is not None:
            stmt = stmt.where(Subscription.status == status)
        condition = keyset_condition(
            Subscription, Subscription.created_at, cursor
        )
        if condition is not None:
            stmt = stmt.where(condition)
        return list(self._session.scalars(stmt.limit(limit).offset(offset)))

    def count_active(self) -> int:
        value = self._session.scalar(
            select(func.count()).select_from(Subscription).where(
                Subscription.status.in_(
                    [SubscriptionStatus.active, SubscriptionStatus.trialing,
                     SubscriptionStatus.past_due]
                )
            )
        )
        return int(value) if value is not None else 0

    def expire_finished_trials(self, now: datetime) -> int:
        """Move trialing subscriptions whose trial ended to ``active``.

        The billing engine (Phase 4) uses this when the first invoice is
        issued; kept here so the transition rule lives with the data.
        """
        result = cast(
            "CursorResult[Any]",
            self._session.execute(
                update(Subscription)
                .where(
                    Subscription.status == SubscriptionStatus.trialing,
                    Subscription.trial_ends_at.isnot(None),
                    Subscription.trial_ends_at <= now,
                )
                .values(status=SubscriptionStatus.active)
            ),
        )
        return int(result.rowcount or 0)
