"""Lifecycle state machines (subscriptions, quotes).

Transition rules live in one place so every caller (quote acceptance, billing
engine, staff actions) enforces the same lifecycle rules.
"""

from __future__ import annotations

from typing import TypeVar

from app.core.errors import UnprocessableError
from app.models.quotes import QuoteStatus
from app.models.subscriptions import SubscriptionStatus

S = TypeVar("S")

ALLOWED_SUBSCRIPTION_TRANSITIONS: dict[SubscriptionStatus, frozenset[SubscriptionStatus]] = {
    SubscriptionStatus.trialing: frozenset(
        {SubscriptionStatus.active, SubscriptionStatus.canceled, SubscriptionStatus.expired}
    ),
    SubscriptionStatus.active: frozenset(
        {
            SubscriptionStatus.past_due,
            SubscriptionStatus.paused,
            SubscriptionStatus.canceled,
            SubscriptionStatus.expired,
        }
    ),
    SubscriptionStatus.past_due: frozenset(
        {SubscriptionStatus.active, SubscriptionStatus.canceled, SubscriptionStatus.expired}
    ),
    SubscriptionStatus.paused: frozenset(
        {
            SubscriptionStatus.active,
            SubscriptionStatus.canceled,
            SubscriptionStatus.expired,
        }
    ),
    SubscriptionStatus.canceled: frozenset(),
    SubscriptionStatus.expired: frozenset(),
}

ALLOWED_QUOTE_TRANSITIONS: dict[QuoteStatus, frozenset[QuoteStatus]] = {
    QuoteStatus.draft: frozenset({QuoteStatus.sent}),
    QuoteStatus.sent: frozenset(
        {QuoteStatus.accepted, QuoteStatus.declined, QuoteStatus.expired}
    ),
    QuoteStatus.accepted: frozenset(),
    QuoteStatus.declined: frozenset(),
    QuoteStatus.expired: frozenset(),
}


def assert_transition[S](
    allowed: dict[S, frozenset[S]],
    current: S,
    target: S,
    *,
    label: str,
) -> None:
    """Raise 422 when ``current -> target`` is not an allowed transition."""
    current_v = getattr(current, "value", current)
    target_v = getattr(target, "value", target)
    if target == current:
        raise UnprocessableError(
            f"{label} is already {current_v}.",
            details={"from": current_v, "to": target_v},
        )
    if target not in allowed[current]:
        raise UnprocessableError(
            f"Cannot change {label.lower()} status from {current_v} to {target_v}.",
            details={"from": current_v, "to": target_v},
        )


def assert_subscription_transition(
    current: SubscriptionStatus, target: SubscriptionStatus
) -> None:
    assert_transition(ALLOWED_SUBSCRIPTION_TRANSITIONS, current, target, label="Subscription")


def assert_quote_transition(current: QuoteStatus, target: QuoteStatus) -> None:
    assert_transition(ALLOWED_QUOTE_TRANSITIONS, current, target, label="Quote")
