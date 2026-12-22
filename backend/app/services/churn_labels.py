"""Customer-level churn label helpers shared by evaluation and monitoring.

A customer is "churned" at a moment in time when none of their subscriptions
provides service at that moment. This is derived from committed subscription
lifetimes (``created_at``/``canceled_at``/period timestamps), never from
today's status, so the same helper labels historical snapshots and fresh
prediction logs consistently.
"""

from __future__ import annotations

from datetime import datetime

from app.models.subscriptions import Subscription, SubscriptionStatus


def service_end(subscription: Subscription) -> datetime | None:
    """When a subscription stops providing service, if it has stopped."""
    ends: list[datetime] = []
    if subscription.canceled_at is not None:
        ends.append(subscription.canceled_at)
    if subscription.cancel_at_period_end and subscription.current_period_end is not None:
        ends.append(subscription.current_period_end)
    if subscription.status == SubscriptionStatus.expired:
        if subscription.current_period_end is not None:
            ends.append(subscription.current_period_end)
        else:
            ends.append(subscription.updated_at)
    if not ends and subscription.status in (
        SubscriptionStatus.canceled,
        SubscriptionStatus.expired,
    ):
        # Defensive: a canceled/expired row with no end timestamp must not look
        # live forever.
        ends.append(subscription.current_period_end or subscription.updated_at)
    return min(ends) if ends else None


def live_at(subscription: Subscription, moment: datetime) -> bool:
    if subscription.created_at > moment:
        return False
    end = service_end(subscription)
    return end is None or end > moment


__all__ = ["live_at", "service_end"]
