"""Phase 65: recovery measurement for the decline policy."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db import get_session_factory
from app.models.dunning import DunningAttempt, DunningKind
from app.models.invoices import Invoice
from app.models.payments import DeclineClass, Payment, PaymentStatus
from app.services.recovery import RecoveryService
from tests.test_billing_engine import (  # noqa: F401  (fixture registration)
    ADMIN,
    CUSTOMER,
    PASSWORD,
    STAFF,
    _catalog,
    _create_subscription,
    _login,
    _seed_billing_users,
)

pytestmark = pytest.mark.usefixtures("_seed_billing_users")

NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
REPORT = "/api/v1/admin/payments/decline-recovery"


def _session() -> Session:
    return get_session_factory()()


def _invoice_id(session: Session, sub: dict) -> uuid.UUID:
    invoice = session.scalars(
        select(Invoice).where(Invoice.subscription_id == uuid.UUID(sub["id"]))
    ).first()
    assert invoice is not None
    return invoice.id


def _payment(
    session: Session,
    sub: dict,
    *,
    ref: str,
    status: PaymentStatus,
    created_at: datetime,
    succeeded_at: datetime | None = None,
    code: str | None = None,
    decline_class: DeclineClass | None = None,
) -> Payment:
    payment = Payment(
        invoice_id=_invoice_id(session, sub),
        customer_id=uuid.UUID(sub["customer_id"]),
        gateway="mock",
        gateway_payment_id=ref,
        amount_minor=499_00,
        currency="USD",
        status=status,
        decline_code=code,
        decline_class=decline_class,
        decline_message="test decline" if code else None,
        created_at=created_at,
        succeeded_at=succeeded_at,
    )
    session.add(payment)
    return payment


def _dunning_attempt(
    session: Session, sub: dict, *, created_at: datetime, attempt_number: int = 1
) -> None:
    session.add(
        DunningAttempt(
            invoice_id=_invoice_id(session, sub),
            customer_id=uuid.UUID(sub["customer_id"]),
            attempt_number=attempt_number,
            kind=DunningKind.reminder,
            email_queued=True,
            created_at=created_at,
        )
    )


def test_empty_report_is_stable_and_explicit(client: TestClient) -> None:
    _create_subscription(client)
    session = _session()
    try:
        report = RecoveryService(session, now=NOW).report().as_dict()
    finally:
        session.close()

    assert report["totals"] == {
        "declines": 0,
        "recovered": 0,
        "recovery_rate": 0.0,
        "median_days_to_recovery": None,
    }
    assert [row["decline_class"] for row in report["by_class"]] == [
        "soft",
        "hard",
        "no_retry",
        "unknown",
    ]
    assert all(row["declines"] == 0 for row in report["by_class"])
    assert [policy["decline_class"] for policy in report["policies"]] == [
        "soft",
        "hard",
        "no_retry",
    ]
    assert "not causal" in str(report["note"])


def test_in_place_recovery_keeps_the_decline_and_counts(
    client: TestClient,
) -> None:
    sub = _create_subscription(client)
    session = _session()
    try:
        failed_at = NOW - timedelta(days=10)
        _payment(
            session,
            sub,
            ref="in-place",
            status=PaymentStatus.succeeded,
            created_at=failed_at,
            succeeded_at=failed_at + timedelta(days=2),
            code="insufficient_funds",
            decline_class=DeclineClass.soft,
        )
        session.commit()
        report = RecoveryService(session, now=NOW).report().as_dict()
    finally:
        session.close()

    assert report["totals"]["declines"] == 1
    assert report["totals"]["recovered"] == 1
    assert report["totals"]["recovery_rate"] == 1.0
    assert report["totals"]["median_days_to_recovery"] == 2.0
    soft = report["by_class"][0]
    assert soft["decline_class"] == "soft"
    assert (soft["declines"], soft["recovered"]) == (1, 1)
    assert soft["retryable"] is True


def test_a_separate_payment_after_the_decline_is_recovery(
    client: TestClient,
) -> None:
    sub = _create_subscription(client)
    session = _session()
    try:
        failed_at = NOW - timedelta(days=10)
        _payment(
            session,
            sub,
            ref="declined",
            status=PaymentStatus.failed,
            created_at=failed_at,
            code="card_declined",
            decline_class=DeclineClass.hard,
        )
        _payment(
            session,
            sub,
            ref="second-try",
            status=PaymentStatus.succeeded,
            created_at=failed_at + timedelta(days=3),
            succeeded_at=failed_at + timedelta(days=3),
        )
        session.commit()
        report = RecoveryService(session, now=NOW).report().as_dict()
    finally:
        session.close()

    assert report["totals"]["recovered"] == 1
    assert report["totals"]["median_days_to_recovery"] == 3.0
    hard = next(
        row for row in report["by_class"] if row["decline_class"] == "hard"
    )
    assert hard["recovered"] == 1
    assert hard["retryable"] is False


def test_recovery_must_happen_inside_the_window(client: TestClient) -> None:
    sub = _create_subscription(client)
    session = _session()
    try:
        failed_at = NOW - timedelta(days=20)
        _payment(
            session,
            sub,
            ref="late-decline",
            status=PaymentStatus.failed,
            created_at=failed_at,
            code="card_declined",
            decline_class=DeclineClass.hard,
        )
        _payment(
            session,
            sub,
            ref="late-success",
            status=PaymentStatus.succeeded,
            created_at=NOW - timedelta(days=1),
            succeeded_at=NOW - timedelta(days=1),
        )
        session.commit()
        inside = RecoveryService(
            session, now=NOW
        ).report(recovery_window_days=30).as_dict()
        outside = RecoveryService(
            session, now=NOW
        ).report(recovery_window_days=10).as_dict()
    finally:
        session.close()

    assert inside["totals"]["recovered"] == 1
    assert outside["totals"]["recovered"] == 0
    assert outside["totals"]["recovery_rate"] == 0.0


def test_no_retry_decline_without_recovery_is_visible(
    client: TestClient,
) -> None:
    sub = _create_subscription(client)
    session = _session()
    try:
        _payment(
            session,
            sub,
            ref="stolen",
            status=PaymentStatus.failed,
            created_at=NOW - timedelta(days=5),
            code="stolen_card",
            decline_class=DeclineClass.no_retry,
        )
        session.commit()
        report = RecoveryService(session, now=NOW).report().as_dict()
    finally:
        session.close()

    blocked = next(
        row for row in report["by_class"] if row["decline_class"] == "no_retry"
    )
    assert blocked["declines"] == 1
    assert blocked["recovered"] == 0
    assert "support" in str(blocked["recommended_action"]).lower()


def test_legacy_failure_without_a_reason_is_unknown(client: TestClient) -> None:
    sub = _create_subscription(client)
    session = _session()
    try:
        _payment(
            session,
            sub,
            ref="legacy",
            status=PaymentStatus.failed,
            created_at=NOW - timedelta(days=5),
        )
        session.commit()
        report = RecoveryService(session, now=NOW).report().as_dict()
    finally:
        session.close()

    unknown = next(
        row for row in report["by_class"] if row["decline_class"] == "unknown"
    )
    assert unknown["declines"] == 1
    assert unknown["retryable"] is False
    assert report["by_code"][0]["code"] == "unknown"


def test_codes_are_grouped_and_ranked(client: TestClient) -> None:
    sub = _create_subscription(client)
    session = _session()
    try:
        for index, code in enumerate(
            ["insufficient_funds", "insufficient_funds", "card_declined"]
        ):
            _payment(
                session,
                sub,
                ref=f"code-{index}",
                status=PaymentStatus.failed,
                created_at=NOW - timedelta(days=5, hours=index),
                code=code,
                decline_class=(
                    DeclineClass.soft
                    if code == "insufficient_funds"
                    else DeclineClass.hard
                ),
            )
        session.commit()
        report = RecoveryService(session, now=NOW).report(top_codes=1).as_dict()
    finally:
        session.close()

    assert len(report["by_code"]) == 1
    assert report["by_code"][0]["code"] == "insufficient_funds"
    assert report["by_code"][0]["declines"] == 2
    assert report["by_code"][0]["decline_class"] == "soft"


def test_dunning_split_is_observational(client: TestClient) -> None:
    first = _create_subscription(client)
    _login(client, ADMIN)
    created = client.post(
        "/api/v1/admin/users",
        json={
            "email": "second@example.com",
            "password": PASSWORD,
            "full_name": "Second",
            "role": "customer",
        },
    )
    assert created.status_code == 201, created.text
    second_id = created.json()["id"]

    session = _session()
    try:
        invoice = session.scalars(
            select(Invoice).where(
                Invoice.subscription_id == uuid.UUID(first["id"])
            )
        ).first()
        assert invoice is not None
        _payment(
            session,
            first,
            ref="reminded",
            status=PaymentStatus.failed,
            created_at=NOW - timedelta(days=10),
            code="card_declined",
            decline_class=DeclineClass.hard,
        )
        _dunning_attempt(session, first, created_at=NOW - timedelta(days=9))
        session.commit()
    finally:
        session.close()

    # A second customer with a live subscription of their own.
    catalog = _catalog(client)
    created_sub = client.post(
        "/api/v1/subscriptions",
        json={
            "customer_id": second_id,
            "plan_id": catalog["plan_id"],
            "price_id": catalog["price_id"],
            "tax_rate_id": catalog["tax_rate_id"],
        },
    )
    assert created_sub.status_code == 201, created_sub.text
    second = created_sub.json()

    session = _session()
    try:
        _payment(
            session,
            second,
            ref="not-reminded",
            status=PaymentStatus.failed,
            created_at=NOW - timedelta(days=5),
            code="card_declined",
            decline_class=DeclineClass.hard,
        )
        session.commit()
        report = RecoveryService(session, now=NOW).report().as_dict()
    finally:
        session.close()

    assert report["dunning_observed"]["after_attempt"]["declines"] == 1
    assert report["dunning_observed"]["no_attempt"]["declines"] == 1
    assert "not causal" in str(report["note"])


# --------------------------------------------------------------------------- #
# HTTP surface
# --------------------------------------------------------------------------- #


def test_recovery_endpoint_requires_staff(client: TestClient) -> None:
    assert client.get(REPORT).status_code == 401
    _create_subscription(client)
    _login(client, CUSTOMER)
    assert client.get(REPORT).status_code == 403


def test_recovery_endpoint_returns_the_report(client: TestClient) -> None:
    sub = _create_subscription(client)
    session = _session()
    try:
        failed_at = datetime.now(UTC) - timedelta(days=4)
        _payment(
            session,
            sub,
            ref="api-decline",
            status=PaymentStatus.failed,
            created_at=failed_at,
            code="insufficient_funds",
            decline_class=DeclineClass.soft,
        )
        _payment(
            session,
            sub,
            ref="api-success",
            status=PaymentStatus.succeeded,
            created_at=failed_at + timedelta(days=1),
            succeeded_at=failed_at + timedelta(days=1),
        )
        session.commit()
    finally:
        session.close()

    _login(client, STAFF)
    response = client.get(REPORT)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["totals"]["declines"] == 1
    assert body["totals"]["recovered"] == 1
    assert body["policy_version"]
    assert body["policies"][0]["decline_class"] == "soft"


@pytest.mark.parametrize(
    "params",
    [
        {"window_days": 0},
        {"window_days": 366},
        {"recovery_window_days": 0},
        {"recovery_window_days": 181},
        {"top_codes": 0},
        {"top_codes": 51},
    ],
)
def test_recovery_endpoint_validates_windows(
    client: TestClient, params: dict
) -> None:
    _login(client, STAFF)
    assert client.get(REPORT, params=params).status_code == 422
