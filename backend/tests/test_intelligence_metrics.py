"""Phase 62: anomaly and forecast gauges on /metrics."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.api.health import reset_db_gauge_cache
from app.core.db import get_session_factory
from app.models.invoices import Invoice
from app.models.payments import DeclineClass, Payment, PaymentStatus
from app.models.subscriptions import Subscription
from app.services.churn_evaluation_runs import ChurnEvaluationRunService
from app.services.churn_service import ChurnService
from tests.test_billing_engine import (  # noqa: F401  (fixture registration)
    _create_subscription,
    _seed_billing_users,
)
from tests.test_churn_evaluation import (
    NOW,
    _seed_separable_dataset,
)

pytestmark = pytest.mark.usefixtures("_seed_billing_users")


@pytest.fixture(autouse=True)
def _clear_gauge_cache() -> None:
    reset_db_gauge_cache()
    yield
    reset_db_gauge_cache()


def _metrics(client: TestClient) -> str:
    reset_db_gauge_cache()
    response = client.get("/api/v1/metrics")
    assert response.status_code == 200, response.text
    return response.text


def _monthly_minor(sub: dict) -> int:
    return int(sub["unit_amount_minor"]) * int(sub["quantity"])


def _add_duplicate_payments(sub: dict) -> None:
    session = get_session_factory()()
    try:
        invoice_id = session.scalars(
            select(Invoice.id)
            .where(Invoice.subscription_id == uuid.UUID(sub["id"]))
            .order_by(Invoice.created_at.desc())
            .limit(1)
        ).one()
        customer_id = uuid.UUID(sub["customer_id"])
        for index in range(2):
            session.add(
                Payment(
                    invoice_id=invoice_id,
                    customer_id=customer_id,
                    gateway="mock",
                    gateway_payment_id=f"metrics-dup-{index}",
                    amount_minor=50_000,
                    currency="INR",
                    status=PaymentStatus.succeeded,
                )
            )
        session.commit()
    finally:
        session.close()


def test_metrics_expose_forecast_mrr_per_horizon(client: TestClient) -> None:
    subscription = _create_subscription(client)
    monthly = _monthly_minor(subscription)
    text = _metrics(client)

    for horizon in ("30d", "60d", "90d"):
        assert (
            f'bl_db_forecast_mrr_minor{{horizon="{horizon}",currency="INR"}} {monthly}'
            in text
        )
        assert (
            f'bl_db_forecast_recovery_minor{{horizon="{horizon}",currency="INR"}} 0'
            in text
        )


def test_metrics_expose_anomaly_counts_by_kind(client: TestClient) -> None:
    subscription = _create_subscription(client)
    _add_duplicate_payments(subscription)
    text = _metrics(client)

    assert 'bl_db_billing_anomalies{kind="duplicate_charge"} 1' in text
    assert 'bl_db_billing_anomalies{kind="invoice_spike"} 0' in text
    assert 'bl_db_billing_anomalies{kind="refund_velocity"} 0' in text
    assert 'bl_db_billing_anomalies{kind="refund_ratio"} 0' in text
    assert "bl_db_billing_anomalies_total 1" in text


def test_clean_ledger_has_zero_anomaly_gauges(client: TestClient) -> None:
    _create_subscription(client)
    text = _metrics(client)

    assert "bl_db_billing_anomalies_total 0" in text
    for kind in (
        "invoice_spike",
        "duplicate_charge",
        "refund_velocity",
        "refund_ratio",
    ):
        assert f'bl_db_billing_anomalies{{kind="{kind}"}} 0' in text


def test_metrics_expose_every_churn_tier_even_before_a_snapshot(
    client: TestClient,
) -> None:
    _create_subscription(client)
    text = _metrics(client)

    for tier in ("low", "watch", "at_risk", "critical"):
        assert f'bl_db_churn_risk_customers{{tier="{tier}"}} 0' in text


def test_metrics_reflect_the_latest_churn_snapshot(client: TestClient) -> None:
    sub = _create_subscription(client)
    session = get_session_factory()()
    try:
        subscription = session.get(Subscription, uuid.UUID(sub["id"]))
        assert subscription is not None
        subscription.cancel_at_period_end = True
        session.commit()
        ChurnService(session).snapshot()
        session.commit()
    finally:
        session.close()

    text = _metrics(client)
    assert 'bl_db_churn_risk_customers{tier="at_risk"} 1' in text
    assert 'bl_db_churn_risk_customers{tier="low"} 0' in text


def test_metrics_expose_recovery_rate_for_every_decline_class(
    client: TestClient,
) -> None:
    _create_subscription(client)
    text = _metrics(client)

    for decline_class in ("soft", "hard", "no_retry", "unknown"):
        assert (
            f'bl_decline_recovery_rate{{window="30d",'
            f'decline_class="{decline_class}"}} 0.0'
        ) in text


def test_recovery_gauge_reflects_a_recovered_decline(
    client: TestClient,
) -> None:
    sub = _create_subscription(client)
    session = get_session_factory()()
    try:
        invoice_id = session.scalars(
            select(Invoice.id).where(
                Invoice.subscription_id == uuid.UUID(sub["id"])
            )
        ).first()
        assert invoice_id is not None
        failed_at = datetime.now(UTC) - timedelta(days=4)
        session.add(
            Payment(
                invoice_id=invoice_id,
                customer_id=uuid.UUID(sub["customer_id"]),
                gateway="mock",
                gateway_payment_id="metric-decline",
                amount_minor=1000,
                currency="USD",
                status=PaymentStatus.failed,
                decline_code="insufficient_funds",
                decline_class=DeclineClass.soft,
                created_at=failed_at,
            )
        )
        session.add(
            Payment(
                invoice_id=invoice_id,
                customer_id=uuid.UUID(sub["customer_id"]),
                gateway="mock",
                gateway_payment_id="metric-success",
                amount_minor=1000,
                currency="USD",
                status=PaymentStatus.succeeded,
                created_at=failed_at + timedelta(days=1),
                succeeded_at=failed_at + timedelta(days=1),
            )
        )
        session.commit()
    finally:
        session.close()

    text = _metrics(client)
    assert (
        'bl_decline_recovery_rate{window="30d",decline_class="soft"} 1.0'
        in text
    )


def test_metrics_expose_the_latest_churn_evaluation(client: TestClient) -> None:
    session = get_session_factory()()
    try:
        _seed_separable_dataset(client, session)
        ChurnEvaluationRunService(session).maybe_persist_daily(now=NOW)
        session.commit()
    finally:
        session.close()

    text = _metrics(client)

    assert "bl_db_churn_eval_runs_total 1" in text
    assert "bl_db_churn_eval_pending_reviews 1" in text
    assert "bl_db_churn_eval_latest_run_timestamp_seconds" in text
    assert "bl_db_churn_eval_latest_age_seconds" in text
    assert "bl_db_churn_eval_coverage_ratio" in text
    assert "bl_db_churn_eval_customer_coverage_ratio" in text
    assert "bl_db_churn_eval_drift_detected " in text
    assert "bl_db_churn_eval_promotion_recommended 0" in text
    assert "bl_db_churn_eval_insufficient 1" in text
