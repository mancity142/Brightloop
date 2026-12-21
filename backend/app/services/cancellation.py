"""Self-serve cancellation with a configurable retention save (Sprint 3).

A cancellation click is a last chance to learn why a customer is leaving and,
sometimes, to keep them. This service records the reason *before* acting, then
either:

- accepts the customer's choice to cancel, scheduling it at period end, or
- applies the deployment's configured save action: pause until the current
  period ends, or a retention percentage discount carried on the subscription.

Every path writes a ``CancellationFeedback`` row, including the one that ends
in cancellation. A failed save is as valuable as a successful one, and the row
records what was offered so later analysis never has to guess.
"""

from __future__ import annotations

import uuid

import structlog

from app.core.config import get_settings
from app.core.errors import ValidationError
from app.models.cancellation import (
    CancellationFeedback,
    CancellationReason,
    RetentionSaveAction,
)
from app.models.discounts import Discount, DiscountDuration, DiscountType
from app.models.subscriptions import Subscription, SubscriptionStatus
from app.models.user import User
from app.services.subscription_service import SubscriptionService
from app.services.webhooks import emit_event

logger = structlog.get_logger(__name__)


class CancellationService:
    def __init__(self, session) -> None:
        self._session = session

    def _retention_discount(
        self, subscription: Subscription, *, percent: int
    ) -> tuple[Discount, int]:
        percent = min(max(percent, 0), 100)
        code = f"SAVE-{subscription.number or str(subscription.id)[:8]}"[:40]
        discount = self._session.query(Discount).filter(Discount.code == code).one_or_none()
        if discount is None:
            discount = Discount(
                code=code,
                name=f"Retention offer ({percent}%)",
                type=DiscountType.percent,
                value=percent * 100,
                currency=None,
                duration=DiscountDuration.forever,
                is_active=True,
            )
            self._session.add(discount)
            self._session.flush()
        subscription.discount_id = discount.id
        return discount, percent * 100

    def record_decision(
        self,
        subscription_id: uuid.UUID,
        *,
        actor: User,
        reason: CancellationReason,
        feedback: str | None = None,
        accept_save_action: bool = False,
    ) -> CancellationFeedback:
        """Record the reason and either save or schedule the cancellation."""
        subscription = SubscriptionService(self._session).get_subscription(
            subscription_id, actor=actor, for_update=True
        )
        if subscription.status in (
            SubscriptionStatus.canceled,
            SubscriptionStatus.expired,
        ):
            raise ValidationError(
                "This subscription has already ended.",
                details={"field": "subscription_id"},
            )

        settings = get_settings()
        configured = (
            RetentionSaveAction.pause_one_month
            if settings.retention_save_action == "pause_one_month"
            else RetentionSaveAction.retention_discount
        )
        offer_percent: int | None = None
        applied = False
        if accept_save_action:
            if configured == RetentionSaveAction.pause_one_month:
                SubscriptionService(self._session).pause(
                    subscription.id, actor=actor
                )
            else:
                offer_percent = settings.retention_discount_percent
                self._retention_discount(
                    subscription, percent=offer_percent
                )
            applied = True
            emit_event(
                self._session,
                customer_id=subscription.customer_id,
                event_type="subscription.retention_applied",
                data={
                    "subscription_id": str(subscription.id),
                    "action": configured.value,
                    "offer_percent": offer_percent,
                    "reason": reason.value,
                },
            )
            logger.info(
                "cancellation_saved",
                subscription_id=str(subscription.id),
                action=configured.value,
                reason=reason.value,
            )
        else:
            SubscriptionService(self._session).cancel(
                subscription.id,
                actor=actor,
                reason=feedback or reason.value,
                at_period_end=True,
            )
            logger.info(
                "cancellation_scheduled",
                subscription_id=str(subscription.id),
                reason=reason.value,
            )

        row = CancellationFeedback(
            subscription_id=subscription.id,
            customer_id=subscription.customer_id,
            reason=reason,
            feedback=feedback,
            save_action=configured,
            offer_percent=offer_percent,
            applied=applied,
            canceled=not applied,
        )
        self._session.add(row)
        self._session.flush()
        return row

    def list_feedback(
        self,
        *,
        actor: User,
        subscription_id: uuid.UUID | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[CancellationFeedback]:
        subscription = None
        if subscription_id is not None:
            subscription = SubscriptionService(self._session).get_subscription(
                subscription_id, actor=actor
            )
        stmt = self._session.query(CancellationFeedback).order_by(
            CancellationFeedback.created_at.desc()
        )
        if subscription is not None:
            stmt = stmt.filter(
                CancellationFeedback.subscription_id == subscription.id
            )
        elif actor.role.value == "customer":
            stmt = stmt.filter(CancellationFeedback.customer_id == actor.id)
        return list(stmt.limit(limit).offset(offset))


__all__ = ["CancellationService"]
