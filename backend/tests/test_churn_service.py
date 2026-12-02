"""Phase 64: explainable churn risk scoring and daily snapshots."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.db import get_session_factory
from app.models.churn import ChurnRiskSnapshot, ChurnTier
from app.models.invoices import Invoice
from app.models.payments import Payment, PaymentStatus
from app.models.subscriptions import Subscription, SubscriptionStatus
from app.models.usage import UsageEvent
from app.models.user import User
from app.services.churn_service import (
    FAILED_PAYMENT_MAX_POINTS,
    MAX_SCORE,
    OVERDUE_MAX_POINTS,
    SCHEDULED_CANCELLATION_POINTS,
    ChurnService,
    tier_for,
)
from tests.test_billing_engine import (  # noqa: F401  (fixture registration)
    ADMIN,
    CUSTOMER,
    PASSWORD,
    _catalog,
    _create_subscription,
    _login,
    _seed_billing_users,
)

pytestmark = pytest.mark.usefixtures("_seed_billing_users")

NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)


def _session() -> Session:
    return get_session_factory()()


def _subscription(session: Session, sub: dict) -> Subscription:
    return session.get(Subscription, uuid.UUID(sub["id"]))


def _invoice(session: Session, sub: dict) -> Invoice:
    return session.scalars(
        select(Invoice).where(Invoice.subscription_id == uuid.UUID(sub["id"]))
    ).first()


def _due_in_future(session: Session, sub: dict) -> None:
    invoice = _invoice(session, sub)
    assert invoice is not None
    invoice.due_date = NOW + timedelta(days=30)


def _score(client: TestClient, sub: dict) -> dict:
    session = _session()
    try:
        risk = ChurnService(session, now=NOW).risk_for_customer(
            uuid.UUID(sub["customer_id"])
        )
    finally:
        session.close()
    assert risk is not None
    return risk.as_dict()


def _add_failed_payments(
    session: Session, sub: dict, count: int, *, days_ago: int = 1
) -> None:
    invoice = _invoice(session, sub)
    assert invoice is not None
    for index in range(count):
        session.add(
            Payment(
                invoice_id=invoice.id,
                customer_id=uuid.UUID(sub["customer_id"]),
                gateway="mock",
                gateway_payment_id=f"failed-{sub['id']}-{index}",
                amount_minor=1000,
                currency="INR",
                status=PaymentStatus.failed,
                created_at=NOW - timedelta(days=days_ago),
            )
        )


def _add_usage(
    session: Session,
    sub: dict,
    *,
    metric_key: str,
    quantities: list[int],
    start_days_ago: int,
) -> None:
    """Spread the given quantities one per day, oldest first."""
    for offset, quantity in enumerate(quantities):
        session.add(
            UsageEvent(
                subscription_id=uuid.UUID(sub["id"]),
                customer_id=uuid.UUID(sub["customer_id"]),
                metric_key=metric_key,
                quantity=quantity,
                occurred_at=NOW
                - timedelta(days=start_days_ago)
                + timedelta(hours=offset),
            )
        )


def _create_customer(client: TestClient, email: str) -> str:
    _login(client, ADMIN)
    created = client.post(
        "/api/v1/admin/users",
        json={
            "email": email,
            "password": PASSWORD,
            "full_name": "Second",
            "role": "customer",
        },
    )
    assert created.status_code == 201, created.text
    return created.json()["id"]


def _subscription_for(client: TestClient, customer_id: str) -> dict:
    catalog = _catalog(client)
    response = client.post(
        "/api/v1/subscriptions",
        json={
            "customer_id": customer_id,
            "plan_id": catalog["plan_id"],
            "price_id": catalog["price_id"],
            "tax_rate_id": catalog["tax_rate_id"],
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


# --------------------------------------------------------------------------- #
# Tier boundaries and clean accounts
# --------------------------------------------------------------------------- #


def test_tier_thresholds_are_exact() -> None:
    assert tier_for(0) is ChurnTier.low
    assert tier_for(19) is ChurnTier.low
    assert tier_for(20) is ChurnTier.watch
    assert tier_for(44) is ChurnTier.watch
    assert tier_for(45) is ChurnTier.at_risk
    assert tier_for(69) is ChurnTier.at_risk
    assert tier_for(70) is ChurnTier.critical
    assert tier_for(100) is ChurnTier.critical


def test_clean_account_scores_zero_and_low(client: TestClient) -> None:
    sub = _create_subscription(client)
    session = _session()
    try:
        _due_in_future(session, sub)
        session.commit()
    finally:
        session.close()

    risk = _score(client, sub)
    assert risk["score"] == 0
    assert risk["tier"] == "low"
    assert risk["factors"] == []
    assert "No action" in str(risk["action"])


# --------------------------------------------------------------------------- #
# Individual signals
# --------------------------------------------------------------------------- #


def test_scheduled_cancellation_is_the_strongest_single_signal(
    client: TestClient,
) -> None:
    sub = _create_subscription(client)
    session = _session()
    try:
        _due_in_future(session, sub)
        subscription = _subscription(session, sub)
        assert subscription is not None
        subscription.cancel_at_period_end = True
        session.commit()
    finally:
        session.close()

    risk = _score(client, sub)
    assert risk["score"] == SCHEDULED_CANCELLATION_POINTS
    assert risk["tier"] == "at_risk"
    assert [factor["code"] for factor in risk["factors"]] == [
        "scheduled_cancellation"
    ]
    assert "cancellation date" in str(risk["action"])


@pytest.mark.parametrize(
    ("days_overdue", "expected"),
    [
        (1, 3),
        (4, 12),
        (8, 24),
        (30, OVERDUE_MAX_POINTS),
        (90, OVERDUE_MAX_POINTS),
    ],
)
def test_overdue_points_scale_per_day_then_cap(
    client: TestClient, days_overdue: int, expected: int
) -> None:
    sub = _create_subscription(client)
    session = _session()
    try:
        invoice = _invoice(session, sub)
        assert invoice is not None
        invoice.due_date = NOW - timedelta(days=days_overdue)
        session.commit()
    finally:
        session.close()

    risk = _score(client, sub)
    assert risk["score"] == expected
    assert risk["factors"][0]["code"] == "overdue_invoices"


def test_failed_payments_are_capped(client: TestClient) -> None:
    sub = _create_subscription(client)
    session = _session()
    try:
        _due_in_future(session, sub)
        _add_failed_payments(session, sub, 4)
        session.commit()
    finally:
        session.close()

    risk = _score(client, sub)
    assert risk["score"] == FAILED_PAYMENT_MAX_POINTS
    assert "4 failed payment" in str(risk["factors"][0]["detail"])


def test_failed_payments_outside_the_window_are_ignored(client: TestClient) -> None:
    sub = _create_subscription(client)
    session = _session()
    try:
        _due_in_future(session, sub)
        _add_failed_payments(session, sub, 3, days_ago=120)
        session.commit()
    finally:
        session.close()

    assert _score(client, sub)["score"] == 0


def test_usage_drop_scores_against_a_real_baseline(client: TestClient) -> None:
    sub = _create_subscription(client)
    session = _session()
    try:
        _due_in_future(session, sub)
        # Previous 7-day window: 4 events totalling 100 units.
        _add_usage(
            session,
            sub,
            metric_key="api.calls",
            quantities=[25, 25, 25, 25],
            start_days_ago=10,
        )
        # Current window: 1 event, 10 units -> a 90% drop.
        _add_usage(
            session,
            sub,
            metric_key="api.calls",
            quantities=[10],
            start_days_ago=1,
        )
        session.commit()
    finally:
        session.close()

    risk = _score(client, sub)
    assert risk["score"] == 25
    factor = risk["factors"][0]
    assert factor["code"] == "usage_drop"
    assert "api.calls fell 90%" in str(factor["detail"])


@pytest.mark.parametrize(
    ("quantities", "start_days_ago"),
    [
        ([10, 10, 10, 10], 10),  # 40 units: below the 50-unit floor
        ([100], 10),  # one event: below the 3-event floor
    ],
)
def test_usage_drop_needs_enough_history(
    client: TestClient, quantities: list[int], start_days_ago: int
) -> None:
    sub = _create_subscription(client)
    session = _session()
    try:
        _due_in_future(session, sub)
        _add_usage(
            session,
            sub,
            metric_key="api.calls",
            quantities=quantities,
            start_days_ago=start_days_ago,
        )
        session.commit()
    finally:
        session.close()

    assert _score(client, sub)["score"] == 0


def test_usage_growth_is_not_a_churn_signal(client: TestClient) -> None:
    sub = _create_subscription(client)
    session = _session()
    try:
        _due_in_future(session, sub)
        _add_usage(
            session,
            sub,
            metric_key="api.calls",
            quantities=[20, 20, 20, 20],
            start_days_ago=10,
        )
        _add_usage(
            session,
            sub,
            metric_key="api.calls",
            quantities=[50, 50, 50, 50],
            start_days_ago=1,
        )
        session.commit()
    finally:
        session.close()

    assert _score(client, sub)["score"] == 0


def test_total_score_is_capped_at_100(client: TestClient) -> None:
    sub = _create_subscription(client)
    session = _session()
    try:
        invoice = _invoice(session, sub)
        assert invoice is not None
        invoice.due_date = NOW - timedelta(days=60)
        subscription = _subscription(session, sub)
        assert subscription is not None
        subscription.cancel_at_period_end = True
        _add_failed_payments(session, sub, 5)
        _add_usage(
            session,
            sub,
            metric_key="api.calls",
            quantities=[50, 50, 50, 50],
            start_days_ago=10,
        )
        _add_usage(
            session,
            sub,
            metric_key="api.calls",
            quantities=[1],
            start_days_ago=1,
        )
        session.commit()
    finally:
        session.close()

    risk = _score(client, sub)
    assert risk["score"] == MAX_SCORE
    assert risk["tier"] == "critical"
    assert {factor["code"] for factor in risk["factors"]} == {
        "scheduled_cancellation",
        "overdue_invoices",
        "failed_payments",
        "usage_drop",
    }


def test_scoring_is_deterministic(client: TestClient) -> None:
    sub = _create_subscription(client)
    session = _session()
    try:
        _due_in_future(session, sub)
        _add_failed_payments(session, sub, 2)
        session.commit()
    finally:
        session.close()

    assert _score(client, sub) == _score(client, sub)


def test_customers_are_scored_independently(client: TestClient) -> None:
    risky = _create_subscription(client)
    other_id = _create_customer(client, "calm@example.com")
    calm = _subscription_for(client, other_id)
    session = _session()
    try:
        _due_in_future(session, risky)
        _due_in_future(session, calm)
        subscription = _subscription(session, risky)
        assert subscription is not None
        subscription.cancel_at_period_end = True
        session.commit()
        risks = ChurnService(session, now=NOW).score_all()
    finally:
        session.close()

    by_id = {risk.customer_id: risk for risk in risks}
    assert by_id[uuid.UUID(risky["customer_id"])].score == SCHEDULED_CANCELLATION_POINTS
    assert by_id[uuid.UUID(calm["customer_id"])].score == 0


def test_customer_without_a_live_subscription_is_not_scored(
    client: TestClient,
) -> None:
    sub = _create_subscription(client)
    session = _session()
    try:
        subscription = _subscription(session, sub)
        assert subscription is not None
        subscription.status = SubscriptionStatus.canceled
        session.commit()
        risk = ChurnService(session, now=NOW).risk_for_customer(
            uuid.UUID(sub["customer_id"])
        )
    finally:
        session.close()

    assert risk is None


def test_anonymized_customer_is_not_scored(client: TestClient) -> None:
    sub = _create_subscription(client)
    session = _session()
    try:
        user = session.get(User, uuid.UUID(sub["customer_id"]))
        assert user is not None
        user.is_active = False
        session.commit()
        risks = ChurnService(session, now=NOW).score_all()
    finally:
        session.close()

    assert risks == []


# --------------------------------------------------------------------------- #
# Snapshots
# --------------------------------------------------------------------------- #


def test_snapshot_is_written_once_per_day(client: TestClient) -> None:
    sub = _create_subscription(client)
    session = _session()
    try:
        _due_in_future(session, sub)
        session.commit()
        service = ChurnService(session, now=NOW)
        first = service.snapshot()
        session.commit()
        second = service.snapshot()
        session.commit()
        stored = session.scalar(
            select(func.count()).select_from(ChurnRiskSnapshot)
        )
    finally:
        session.close()

    assert (first.written, first.skipped) == (1, False)
    assert (second.written, second.skipped) == (0, True)
    assert stored == 1


def test_forced_snapshot_refreshes_the_same_day(client: TestClient) -> None:
    sub = _create_subscription(client)
    session = _session()
    try:
        _due_in_future(session, sub)
        session.commit()
        service = ChurnService(session, now=NOW)
        assert service.snapshot().written == 1
        session.commit()

        subscription = _subscription(session, sub)
        assert subscription is not None
        subscription.cancel_at_period_end = True
        session.commit()

        refreshed = service.snapshot(force=True)
        session.commit()
        rows = session.scalars(select(ChurnRiskSnapshot)).all()
    finally:
        session.close()

    assert refreshed.written == 1
    assert len(rows) == 1
    assert rows[0].score == SCHEDULED_CANCELLATION_POINTS
    assert rows[0].snapshot_date == NOW.date()


def test_snapshot_stores_the_explanation(client: TestClient) -> None:
    sub = _create_subscription(client)
    session = _session()
    try:
        _due_in_future(session, sub)
        subscription = _subscription(session, sub)
        assert subscription is not None
        subscription.cancel_at_period_end = True
        session.commit()
        ChurnService(session, now=NOW).snapshot()
        session.commit()
        row = session.scalars(select(ChurnRiskSnapshot)).one()
    finally:
        session.close()

    assert row.tier is ChurnTier.at_risk
    assert row.factors[0]["code"] == "scheduled_cancellation"
    assert row.factors[0]["points"] == SCHEDULED_CANCELLATION_POINTS
    assert "cancellation" in row.action


def test_history_is_newest_first(client: TestClient) -> None:
    sub = _create_subscription(client)
    session = _session()
    try:
        _due_in_future(session, sub)
        session.commit()
        customer_id = uuid.UUID(sub["customer_id"])
        ChurnService(session, now=NOW - timedelta(days=1)).snapshot()
        session.commit()
        ChurnService(session, now=NOW).snapshot()
        session.commit()
        rows = ChurnService(session, now=NOW).history(customer_id)
    finally:
        session.close()

    assert [row.snapshot_date for row in rows] == [NOW.date(), (NOW - timedelta(days=1)).date()]


def test_latest_tier_counts_come_from_the_newest_day(client: TestClient) -> None:
    sub = _create_subscription(client)
    session = _session()
    try:
        _due_in_future(session, sub)
        subscription = _subscription(session, sub)
        assert subscription is not None
        subscription.cancel_at_period_end = True
        session.commit()
        ChurnService(session, now=NOW).snapshot()
        session.commit()
        counts = ChurnService(session, now=NOW).latest_tier_counts()
    finally:
        session.close()

    assert counts["at_risk"] == 1
    assert counts["low"] == 0
    assert counts["watch"] == 0
    assert counts["critical"] == 0
