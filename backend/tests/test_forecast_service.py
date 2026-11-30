"""Phase 62: mechanical cohort MRR and dunning-survival forecast."""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.db import get_session_factory
from app.models.dunning import DunningAttempt, DunningKind
from app.models.invoices import InvoiceStatus
from app.models.subscriptions import Subscription
from app.services.forecast_service import ForecastService
from tests.test_anomaly_service import NOW, _add_invoice
from tests.test_billing_engine import (  # noqa: F401  (fixture registration)
    _create_subscription,
    _seed_billing_users,
)

pytestmark = pytest.mark.usefixtures("_seed_billing_users")


def _session() -> Session:
    return get_session_factory()()


def _monthly_minor(sub: dict) -> int:
    return int(sub["unit_amount_minor"]) * int(sub["quantity"])


def test_forecast_reports_three_horizons_and_current_mrr(
    client: TestClient,
) -> None:
    sub = _create_subscription(client)
    session = _session()
    try:
        report = ForecastService(session, now=NOW).forecast()
    finally:
        session.close()

    assert [h["days"] for h in report["horizons"]] == [30, 60, 90]
    assert report["current_mrr_by_currency"] == [
        {"currency": "INR", "amount_minor": _monthly_minor(sub)}
    ]
    for horizon in report["horizons"]:
        assert horizon["projected_mrr_by_currency"] == report["current_mrr_by_currency"]
        assert horizon["scheduled_drops_by_currency"] == []


def test_scheduled_cancellation_drops_mrr_from_its_period_end(
    client: TestClient,
) -> None:
    sub = _create_subscription(client)
    session = _session()
    try:
        row = session.get(Subscription, uuid.UUID(sub["id"]))
        assert row is not None
        row.cancel_at_period_end = True
        row.current_period_end = NOW + timedelta(days=45)
        session.commit()

        report = ForecastService(session, now=NOW).forecast()
    finally:
        session.close()

    by_days = {h["days"]: h for h in report["horizons"]}
    monthly = _monthly_minor(sub)
    assert by_days[30]["projected_mrr_by_currency"][0]["amount_minor"] == monthly
    assert by_days[30]["scheduled_drops_by_currency"] == []
    assert by_days[60]["projected_mrr_by_currency"][0]["amount_minor"] == 0
    assert by_days[60]["scheduled_drops_by_currency"] == [
        {"currency": "INR", "amount_minor": monthly}
    ]
    assert by_days[90]["projected_mrr_by_currency"][0]["amount_minor"] == 0
    assert report["basis"]["scheduled_cancellations"] == 1


def test_empirical_dunning_recovery_rate_is_applied_to_overdue_balance(
    client: TestClient,
) -> None:
    sub = _create_subscription(client)
    session = _session()
    try:
        subscription_id = uuid.UUID(sub["id"])
        customer_id = uuid.UUID(sub["customer_id"])

        recovered = _add_invoice(
            session,
            subscription_id=subscription_id,
            customer_id=customer_id,
            issued_at=NOW - timedelta(days=30),
            total_minor=10_000,
            number="FC-RECOVERED",
        )
        recovered.status = InvoiceStatus.paid
        recovered.amount_paid_minor = 10_000
        recovered.paid_at = NOW - timedelta(days=15)
        recovered.due_date = NOW - timedelta(days=25)

        overdue = _add_invoice(
            session,
            subscription_id=subscription_id,
            customer_id=customer_id,
            issued_at=NOW - timedelta(days=20),
            total_minor=10_000,
            number="FC-OVERDUE",
        )
        overdue.due_date = NOW - timedelta(days=10)
        session.flush()

        for invoice_id in (recovered.id, overdue.id):
            session.add(
                DunningAttempt(
                    invoice_id=invoice_id,
                    customer_id=customer_id,
                    attempt_number=1,
                    kind=DunningKind.reminder,
                    email_queued=True,
                    created_at=NOW - timedelta(days=20),
                )
            )
        session.commit()

        report = ForecastService(session, now=NOW).forecast()
    finally:
        session.close()

    # Two step-1 attempts, one recovered within 30 days -> 50% empirical rate.
    assert report["dunning_recovery_rates"] == {"1": 0.5}
    for horizon in report["horizons"]:
        assert horizon["expected_recovery_by_currency"] == [
            {"currency": "INR", "amount_minor": 5_000}
        ]
    assert report["basis"]["past_due_invoices"] == 1


def test_no_dunning_history_means_no_invented_recovery(client: TestClient) -> None:
    _create_subscription(client)
    session = _session()
    try:
        report = ForecastService(session, now=NOW).forecast()
    finally:
        session.close()

    assert report["dunning_recovery_rates"] == {}
    for horizon in report["horizons"]:
        assert horizon["expected_recovery_by_currency"] == []
