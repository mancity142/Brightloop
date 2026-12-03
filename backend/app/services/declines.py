"""Gateway decline classification and retry policy (Phase 65).

A failed charge is not one event. "Insufficient funds" is worth retrying in a
couple of days; "card reported stolen" must never be retried on the same
instrument. The platform now records the gateway's raw decline code and a
stable classification, then turns that class into one recommended next action.

This is a policy table, not a model. Every code falls into one of three
classes, the mapping is versioned in code and covered by tests, and the raw
code is kept so a later policy change cannot rewrite what the gateway said.

Classification is deliberately conservative: an unrecognised code is ``hard``
rather than ``soft``. Guessing "retry" on an unknown decline could repeat a
charge the issuer has already refused; guessing "ask for a new method" only
costs the customer one extra step.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.models.payments import DeclineClass

POLICY_VERSION = "2026-12-dunning-1"

# Lower-case, snake_case gateway codes. Both Stripe-style codes
# (``insufficient_funds``) and Razorpay-style codes/descriptions are covered;
# the message is scanned only when the code is unknown.
SOFT_CODES: frozenset[str] = frozenset(
    {
        "insufficient_funds",
        "processing_error",
        "try_again_later",
        "network_error",
        "gateway_timeout",
        "issuer_unavailable",
        "system_error",
        "payment_failed",
        "temporary_failure",
    }
)

HARD_CODES: frozenset[str] = frozenset(
    {
        "card_declined",
        "do_not_honor",
        "expired_card",
        "incorrect_number",
        "incorrect_cvc",
        "invalid_expiry",
        "invalid_expiry_month",
        "invalid_expiry_year",
        "authentication_required",
        "card_not_supported",
        "currency_not_supported",
        "generic_decline",
        "bad_request_error",
        "call_issuer",
        "not_permitted",
    }
)

NO_RETRY_CODES: frozenset[str] = frozenset(
    {
        "fraudulent",
        "stolen_card",
        "lost_card",
        "pickup_card",
        "restricted_card",
        "do_not_retry",
        "merchant_blacklisted",
    }
)

CODE_TO_CLASS: dict[str, DeclineClass] = {
    **dict.fromkeys(SOFT_CODES, DeclineClass.soft),
    **dict.fromkeys(HARD_CODES, DeclineClass.hard),
    **dict.fromkeys(NO_RETRY_CODES, DeclineClass.no_retry),
}

# Razorpay reports these envelopes for many underlying reasons; the message
# carries the real cause, so it must be allowed to override the table.
GENERIC_CODES: frozenset[str] = frozenset(
    {"bad_request_error", "payment_failed", "generic_decline"}
)

_NO_RETRY_HINTS = ("stolen", "fraud", "pick up", "pickup", "do not retry")
_SOFT_HINTS = ("insufficient", "temporar", "try again", "timeout", "timed out")
_HARD_HINTS = ("declin", "do not honor", "expired", "not permitted", "not support")

_SPACE_OR_DASH = re.compile(r"[\s-]+")


def normalize_decline_code(code: str | None) -> str | None:
    """Normalise a gateway code for lookup without losing the stored original."""
    if code is None:
        return None
    normalized = _SPACE_OR_DASH.sub("_", code.strip().lower())
    return normalized or None


def classify_decline(
    code: str | None, message: str | None = None
) -> DeclineClass | None:
    """Classify a decline, returning ``None`` when the gateway gave no reason.

    A missing reason is not a class: a link that simply expired is not a card
    decline and must not be counted as one. Any *present* but unknown reason
    is ``hard`` (see module doc).
    """
    normalized = normalize_decline_code(code)
    text = f"{code or ''} {message or ''}".strip().lower()
    hinted: DeclineClass | None = None
    if text:
        if any(hint in text for hint in _NO_RETRY_HINTS):
            hinted = DeclineClass.no_retry
        elif any(hint in text for hint in _SOFT_HINTS):
            hinted = DeclineClass.soft
        elif any(hint in text for hint in _HARD_HINTS):
            hinted = DeclineClass.hard

    if normalized in CODE_TO_CLASS:
        if normalized in GENERIC_CODES and hinted is not None:
            return hinted
        return CODE_TO_CLASS[normalized]
    if hinted is not None:
        return hinted
    if text:
        return DeclineClass.hard
    return None


@dataclass(frozen=True)
class RetryPolicy:
    """The collection stance for one decline class."""

    decline_class: DeclineClass
    label: str
    retryable: bool
    next_retry_days: int | None
    recommended_action: str
    customer_guidance: str


POLICIES: dict[DeclineClass, RetryPolicy] = {
    DeclineClass.soft: RetryPolicy(
        decline_class=DeclineClass.soft,
        label="Temporary decline",
        retryable=True,
        next_retry_days=2,
        recommended_action=(
            "Retry in 2 days; if it fails again, ask for a different payment "
            "method."
        ),
        customer_guidance=(
            "Your last payment was declined for a temporary reason (for "
            "example insufficient funds). Please retry the payment; if it "
            "fails again, use a different card."
        ),
    ),
    DeclineClass.hard: RetryPolicy(
        decline_class=DeclineClass.hard,
        label="Needs a new payment method",
        retryable=False,
        next_retry_days=None,
        recommended_action=(
            "Ask the customer to update the payment method; retry only after "
            "it changes."
        ),
        customer_guidance=(
            "Your bank declined this payment. Please update your payment "
            "method or pay with a different card."
        ),
    ),
    DeclineClass.no_retry: RetryPolicy(
        decline_class=DeclineClass.no_retry,
        label="Do not retry",
        retryable=False,
        next_retry_days=None,
        recommended_action=(
            "Do not retry this instrument. Contact the customer through "
            "support and verify the payment details before any new attempt."
        ),
        customer_guidance=(
            "We could not process this payment. Please contact support "
            "before trying again; do not reuse the same card."
        ),
    ),
}


def policy_for(
    code: str | None, message: str | None = None
) -> RetryPolicy | None:
    """The retry policy for a raw decline, or ``None`` when there is no reason."""
    decline_class = classify_decline(code, message)
    if decline_class is None:
        return None
    return POLICIES[decline_class]


def policy_for_class(decline_class: DeclineClass) -> RetryPolicy:
    return POLICIES[decline_class]


__all__ = [
    "CODE_TO_CLASS",
    "GENERIC_CODES",
    "HARD_CODES",
    "NO_RETRY_CODES",
    "POLICIES",
    "POLICY_VERSION",
    "SOFT_CODES",
    "RetryPolicy",
    "classify_decline",
    "normalize_decline_code",
    "policy_for",
    "policy_for_class",
]
