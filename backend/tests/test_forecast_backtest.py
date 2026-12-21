"""Phase 66: backtest the forecast's dunning-recovery input."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.db import get_session_factory
from app.models.dunning import DunningAttempt, DunningKind
from app.models.invoices import Invoice, InvoiceStatus
from app.services.forecast_backtest import ForecastBacktestService
from tests.test_billing_engine import (  # noqa: F401  (fixture registration)
    CUSTOMER,
    STAFF,
    _create_subscription,
    _login,
    _seed_billing_users,
)

pytestmark = pytest.mark.usefixtures("_seed_billing_users")

NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
BACKTEST = "/api/v1/admin/forecast/backtest"


def _session() -> Session:
    return get_session_factory()()


def _attempt(
    session: Session,
    sub: dict,
    *,
    step: int,
    created_at: datetime,
    recovered: bool,
) -> None:
    paid_at = created_at + timedelta(days=2) if recovered else None
    invoice = Invoice(
        number=f"BT-{uuid.uuid4().hex[:20]}",
        subscription_id=uuid.UUID(sub["id"]),
        customer_id=uuid.UUID(sub["customer_id"]),
        currency=sub["currency"],
        period_start=created_at - timedelta(days=30),
        period_end=created_at,
        subtotal_minor=1_000,
        discount_minor=0,
        tax_minor=0,
        total_minor=1_000,
        amount_paid_minor=1_000 if recovered else 0,
        status=InvoiceStatus.paid if recovered else InvoiceStatus.open,
        issued_at=created_at,
        due_date=created_at,
        paid_at=paid_at,
    )
    session.add(invoice)
    session.flush()
    session.add(
        DunningAttempt(
            invoice_id=invoice.id,
            customer_id=uuid.UUID(sub["customer_id"]),
            attempt_number=step,
            kind=DunningKind.reminder,
            email_queued=True,
            created_at=created_at,
        )
    )


def _seed_matrix(session: Session, sub: dict) -> None:
    """20 train attempts (7 recovered) and 12 test attempts (4 recovered)."""
    for index in range(10):
        # Train step 1: 5/10 recovered.
        _attempt(
            session,
            sub,
            step=1,
            created_at=NOW - timedelta(days=120, minutes=index),
            recovered=index < 5,
        )
        # Train step 2: 2/10 recovered.
        _attempt(
            session,
            sub,
            step=2,
            created_at=NOW - timedelta(days=100, minutes=index),
            recovered=index < 2,
        )
    for index in range(6):
        # Test step 1: 3/6 recovered; test step 2: 1/6 recovered.
        _attempt(
            session,
            sub,
            step=1,
            created_at=NOW - timedelta(days=45, minutes=index),
            recovered=index < 3,
        )
        _attempt(
            session,
            sub,
            step=2,
            created_at=NOW - timedelta(days=44, minutes=index),
            recovered=index < 1,
        )


def test_empty_history_withholds_scores(client: TestClient) -> None:
    _create_subscription(client)
    session = _session()
    try:
        report = ForecastBacktestService(session, now=NOW).run()
    finally:
        session.close()

    assert report["train_attempts"] == 0
    assert report["test_attempts"] == 0
    assert report["insufficient_data"] is True
    assert len(report["reasons"]) == 2
    assert report["brier_score"] is None
    assert report["baseline_brier_score"] is None
    assert report["brier_improvement"] is None
    assert report["predicted_recoveries"] is None
    assert report["actual_recoveries"] is None
    assert report["steps"] == []
    assert "not the MRR projection" in report["note"]


def test_scores_the_step_split_on_the_test_window(client: TestClient) -> None:
    sub = _create_subscription(client)
    session = _session()
    try:
        _seed_matrix(session, sub)
        session.commit()
        report = ForecastBacktestService(session, now=NOW).run()
    finally:
        session.close()

    assert report["train_attempts"] == 20
    assert report["test_attempts"] == 12
    assert report["insufficient_data"] is False
    assert report["reasons"] == []
    # Train: (5 + 2) / 20.
    assert report["overall_train_rate"] == pytest.approx(0.35)

    # Step 1 predicts 0.5, step 2 predicts 0.2. Brier over 12 resolved
    # attempts; baseline always predicts 0.35.
    assert report["brier_score"] == pytest.approx(0.195)
    assert report["baseline_brier_score"] == pytest.approx(0.2225)
    assert report["brier_improvement"] == pytest.approx(0.0275)
    assert report["predicted_recoveries"] == pytest.approx(4.2)
    assert report["actual_recoveries"] == 4

    steps = {row["step"]: row for row in report["steps"]}
    assert steps["1"]["train_attempts"] == 10
    assert steps["1"]["train_rate"] == pytest.approx(0.5)
    assert steps["1"]["test_attempts"] == 6
    assert steps["1"]["test_recovered"] == 3
    assert steps["1"]["test_rate"] == pytest.approx(0.5)
    assert steps["1"]["absolute_error"] == pytest.approx(0.0)
    assert steps["2"]["train_rate"] == pytest.approx(0.2)
    assert steps["2"]["test_rate"] == pytest.approx(0.1667)
    assert steps["2"]["absolute_error"] == pytest.approx(0.0333)


def test_unseen_test_step_falls_back_to_the_overall_rate(
    client: TestClient,
) -> None:
    sub = _create_subscription(client)
    session = _session()
    try:
        for index in range(20):
            _attempt(
                session,
                sub,
                step=1,
                created_at=NOW - timedelta(days=120, minutes=index),
                recovered=index < 10,
            )
        for index in range(10):
            _attempt(
                session,
                sub,
                step=2,
                created_at=NOW - timedelta(days=45, minutes=index),
                recovered=index < 4,
            )
        session.commit()
        report = ForecastBacktestService(session, now=NOW).run()
    finally:
        session.close()

    assert report["insufficient_data"] is False
    step = report["steps"][0]
    assert step["step"] == "2"
    assert step["train_attempts"] == 0
    # No train rows for step 2: predict the overall 10/20 rate, not zero.
    assert step["train_rate"] == pytest.approx(0.5)
    assert step["absolute_error"] == pytest.approx(0.1)


# --------------------------------------------------------------------------- #
# HTTP surface
# --------------------------------------------------------------------------- #


def test_backtest_endpoint_requires_staff(client: TestClient) -> None:
    assert client.get(BACKTEST).status_code == 401
    _login(client, CUSTOMER)
    assert client.get(BACKTEST).status_code == 403


def test_backtest_endpoint_returns_the_report(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    sub = _create_subscription(client)
    session = _session()
    try:
        _seed_matrix(session, sub)
        session.commit()
    finally:
        session.close()

    # The fixture is seeded relative to the fixed NOW above, so the endpoint's
    # clock must be frozen to the same instant or the train/test split moves
    # with the wall clock and drifts across the window boundary.
    monkeypatch.setattr("app.services.forecast_backtest.utcnow", lambda: NOW)
    _login(client, STAFF)
    response = client.get(BACKTEST)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["train_attempts"] == 20
    assert body["test_attempts"] == 12
    assert body["brier_score"] == pytest.approx(0.195)
    assert [row["step"] for row in body["steps"]] == ["1", "2"]


@pytest.mark.parametrize(
    "params",
    [
        {"train_days": 0},
        {"train_days": 366},
        {"test_days": 0},
        {"test_days": 181},
    ],
)
def test_backtest_endpoint_validates_windows(
    client: TestClient, params: dict
) -> None:
    _login(client, STAFF)
    assert client.get(BACKTEST, params=params).status_code == 422
