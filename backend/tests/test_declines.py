"""Phase 65: decline classification and the retry-policy table."""

from __future__ import annotations

import pytest

from app.models.payments import DeclineClass
from app.services.declines import (
    CODE_TO_CLASS,
    HARD_CODES,
    NO_RETRY_CODES,
    POLICIES,
    POLICY_VERSION,
    SOFT_CODES,
    classify_decline,
    normalize_decline_code,
    policy_for,
    policy_for_class,
)


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("insufficient_funds", DeclineClass.soft),
        ("processing_error", DeclineClass.soft),
        ("try_again_later", DeclineClass.soft),
        ("card_declined", DeclineClass.hard),
        ("expired_card", DeclineClass.hard),
        ("do_not_honor", DeclineClass.hard),
        ("fraudulent", DeclineClass.no_retry),
        ("stolen_card", DeclineClass.no_retry),
        ("pickup_card", DeclineClass.no_retry),
    ],
)
def test_known_codes_classify(code: str, expected: DeclineClass) -> None:
    assert classify_decline(code) is expected


def test_code_matching_is_case_and_separator_insensitive() -> None:
    assert classify_decline("Insufficient Funds") is DeclineClass.soft
    assert classify_decline("EXPIRED-CARD") is DeclineClass.hard
    assert normalize_decline_code("  Do Not Honor  ") == "do_not_honor"


def test_message_is_used_when_the_code_is_unknown() -> None:
    assert (
        classify_decline("BAD_REQUEST_ERROR", "Insufficient funds in account")
        is DeclineClass.soft
    )
    assert (
        classify_decline("BAD_REQUEST_ERROR", "Card reported stolen")
        is DeclineClass.no_retry
    )
    assert (
        classify_decline("BAD_REQUEST_ERROR", "Card was declined by issuer")
        is DeclineClass.hard
    )


def test_unknown_reason_is_hard_never_soft() -> None:
    # Conservative default: an unrecognised decline must not trigger a retry.
    assert classify_decline("some_new_code") is DeclineClass.hard
    assert classify_decline(None, "gateway said no") is DeclineClass.hard


def test_no_reason_means_no_class() -> None:
    # An expired Payment Link is a failed status, not a card decline.
    assert classify_decline(None) is None
    assert classify_decline("") is None
    assert classify_decline("   ", None) is None
    assert policy_for(None) is None


def test_every_known_code_has_exactly_one_class() -> None:
    assert not (SOFT_CODES & HARD_CODES)
    assert not (SOFT_CODES & NO_RETRY_CODES)
    assert not (HARD_CODES & NO_RETRY_CODES)
    assert set(CODE_TO_CLASS) == SOFT_CODES | HARD_CODES | NO_RETRY_CODES


def test_policy_matches_the_class() -> None:
    assert policy_for("insufficient_funds") is POLICIES[DeclineClass.soft]
    assert policy_for("stolen_card") is POLICIES[DeclineClass.no_retry]
    assert policy_for_class(DeclineClass.hard) is POLICIES[DeclineClass.hard]


def test_policy_is_honest_about_what_can_be_retried() -> None:
    soft = policy_for_class(DeclineClass.soft)
    hard = policy_for_class(DeclineClass.hard)
    blocked = policy_for_class(DeclineClass.no_retry)

    assert soft.retryable is True
    assert soft.next_retry_days == 2
    assert hard.retryable is False
    assert hard.next_retry_days is None
    assert blocked.retryable is False
    assert "do not reuse" in blocked.customer_guidance.lower()


def test_policy_version_is_declared() -> None:
    # Stored classifications stay valid only if the table is versioned.
    assert POLICY_VERSION
