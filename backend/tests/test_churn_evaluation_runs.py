"""Phase 70: persisted churn evaluation runs and human promotion review."""

from __future__ import annotations

import uuid
from datetime import UTC, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app import worker
from app.core.clock import FrozenClock, SystemClock
from app.core.db import get_session_factory
from app.models.audit import AuditLog
from app.models.churn_evaluation import (
    ChurnEvaluationDayLock,
    ChurnEvaluationRun,
    ChurnPromotionReviewAmendment,
)
from app.services.churn_evaluation_runs import ChurnEvaluationRunService
from tests.test_billing_engine import (  # noqa: F401  (fixture registration)
    ADMIN,
    CUSTOMER,
    STAFF,
    _login,
    _seed_billing_users,
)
from tests.test_churn_evaluation import (
    HORIZON,
    NOW,
    TEST_DAYS,
    TRAIN_DAYS,
    _seed_separable_dataset,
    _session,
)

pytestmark = pytest.mark.usefixtures("_seed_billing_users")

RUNS = "/api/v1/admin/churn-risk/evaluation/runs"


@pytest.fixture()
def frozen(client: TestClient):
    client.app.state.clock = FrozenClock(NOW)
    try:
        yield
    finally:
        client.app.state.clock = SystemClock()


def _persist(client: TestClient) -> dict:
    response = client.post(
        RUNS,
        params={
            "train_days": TRAIN_DAYS,
            "test_days": TEST_DAYS,
            "horizon_days": HORIZON,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_persist_stores_an_immutable_run_with_coverage_and_drift(
    client: TestClient, frozen: None
) -> None:
    session = _session()
    try:
        _seed_separable_dataset(client, session)
    finally:
        session.close()
    _login(client, STAFF)

    body = _persist(client)

    assert body["served"] is False
    assert body["insufficient_data"] is False
    assert body["promotion_recommended"] is True
    assert body["model_precision_at_k"] == 1.0
    assert body["baseline_precision_at_k"] == 0.0
    assert body["created_by_email"] == STAFF
    assert body["review"] is None
    # Coverage is measured against the whole requested window; the synthetic
    # seed is deliberately sparse, so the operator warning fires.
    assert body["coverage"]["snapshot_days"] == 34
    assert body["coverage"]["expected_days"] == TRAIN_DAYS + TEST_DAYS + 1
    assert body["coverage"]["warning"] is True
    # Train and test populations are identical by construction.
    assert body["drift"]["drift_detected"] is False
    assert body["drift"]["score_mean_delta"] == 0.0
    # The full report is captured for later audit.
    assert body["report"]["served"] is False
    assert body["report"]["coverage"] == body["coverage"]

    listed = client.get(RUNS).json()
    assert [row["id"] for row in listed] == [body["id"]]

    detail = client.get(f"{RUNS}/{body['id']}")
    assert detail.status_code == 200, detail.text
    assert detail.json()["report"]["k"] == body["report"]["k"]


def test_insufficient_run_cannot_be_promoted_but_can_be_held(
    client: TestClient, frozen: None
) -> None:
    _login(client, ADMIN)
    body = _persist(client)
    assert body["insufficient_data"] is True
    assert body["promotion_recommended"] is False
    assert body["served"] is False

    promoted = client.post(
        f"{RUNS}/{body['id']}/review", json={"decision": "promote"}
    )
    assert promoted.status_code == 409, promoted.text

    held = client.post(
        f"{RUNS}/{body['id']}/review",
        json={"decision": "hold", "note": "Wait for more snapshots."},
    )
    assert held.status_code == 200, held.text
    reviewed = held.json()
    assert reviewed["review"]["decision"] == "hold"
    assert reviewed["review"]["note"] == "Wait for more snapshots."
    assert reviewed["review"]["reviewer_email"] == ADMIN
    assert reviewed["served"] is False

    # A decision is terminal: one review per run.
    again = client.post(f"{RUNS}/{body['id']}/review", json={"decision": "reject"})
    assert again.status_code == 409, again.text


def test_recommended_run_can_be_promoted_without_changing_served(
    client: TestClient, frozen: None
) -> None:
    session = _session()
    try:
        _seed_separable_dataset(client, session)
    finally:
        session.close()
    _login(client, ADMIN)
    body = _persist(client)
    assert body["promotion_recommended"] is True

    response = client.post(
        f"{RUNS}/{body['id']}/review",
        json={"decision": "promote", "note": "Beats the rule on held-out data."},
    )

    assert response.status_code == 200, response.text
    reviewed = response.json()
    assert reviewed["review"]["decision"] == "promote"
    assert reviewed["served"] is False


def test_review_and_run_reads_are_role_gated(
    client: TestClient, frozen: None
) -> None:
    _login(client, ADMIN)
    body = _persist(client)

    _login(client, CUSTOMER)
    assert client.get(RUNS).status_code == 403
    assert client.post(RUNS).status_code == 403
    assert (
        client.post(
            f"{RUNS}/{body['id']}/review", json={"decision": "hold"}
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"{RUNS}/{body['id']}/review/amendments",
            json={"decision": "hold"},
        ).status_code
        == 403
    )

    _login(client, STAFF)
    assert client.get(RUNS).status_code == 200
    # Staff may evaluate and persist but only an admin records a decision.
    staff_run = _persist(client)
    assert (
        client.post(
            f"{RUNS}/{staff_run['id']}/review", json={"decision": "hold"}
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"{RUNS}/{staff_run['id']}/review/amendments",
            json={"decision": "hold"},
        ).status_code
        == 403
    )


def test_missing_run_is_404_and_bad_decision_is_422(
    client: TestClient, frozen: None
) -> None:
    _login(client, ADMIN)
    body = _persist(client)
    missing = uuid.uuid4()
    assert client.get(f"{RUNS}/{missing}").status_code == 404
    assert (
        client.post(f"{RUNS}/{missing}/review", json={"decision": "hold"}).status_code
        == 404
    )
    assert (
        client.post(
            f"{RUNS}/{body['id']}/review", json={"decision": "deploy"}
        ).status_code
        == 422
    )


def test_review_validation_rejects_overlong_note(
    client: TestClient, frozen: None
) -> None:
    _login(client, ADMIN)
    body = _persist(client)
    response = client.post(
        f"{RUNS}/{body['id']}/review",
        json={"decision": "hold", "note": "x" * 1001},
    )
    assert response.status_code == 422


def test_persist_rejects_out_of_range_windows(
    client: TestClient, frozen: None
) -> None:
    _login(client, STAFF)
    assert client.post(RUNS, params={"train_days": 0}).status_code == 422
    assert client.post(RUNS, params={"horizon_days": 999}).status_code == 422


def test_legacy_run_without_phase71_fields_is_still_listed(
    client: TestClient, frozen: None
) -> None:
    """A run persisted before Phase 71 must not break the list endpoint."""
    _login(client, STAFF)
    session = _session()
    try:
        session.add(
            ChurnEvaluationRun(
                as_of=NOW,
                train_days=TRAIN_DAYS,
                test_days=TEST_DAYS,
                horizon_days=HORIZON,
                train_window_start=NOW.date() - timedelta(days=70),
                train_window_end=NOW.date() - timedelta(days=11),
                test_window_start=NOW.date() - timedelta(days=10),
                test_window_end=NOW.date(),
                train_samples=0,
                test_samples=0,
                train_churned=0,
                test_churned=0,
                insufficient_data=True,
                k=0,
                baseline_precision_at_k=None,
                model_precision_at_k=None,
                precision_at_k_improvement=None,
                promotion_recommended=False,
                served=False,
                reasons=["Not enough snapshots."],
                # Phase 70 shape: no customer-day coverage or p-values.
                coverage={
                    "expected_days": 71,
                    "snapshot_days": 0,
                    "coverage_ratio": 0.0,
                    "customers": 0,
                    "latest_snapshot_date": None,
                    "warning": True,
                },
                drift={
                    "score_mean_train": None,
                    "score_mean_test": None,
                    "score_mean_delta": None,
                    "churn_rate_train": None,
                    "churn_rate_test": None,
                    "churn_rate_delta": None,
                    "max_tier_share_delta": 0.0,
                    "drift_detected": False,
                    "warning": None,
                },
                report={"served": False},
            )
        )
        session.commit()
    finally:
        session.close()

    listed = client.get(RUNS)
    assert listed.status_code == 200, listed.text
    body = listed.json()[0]
    assert body["coverage"]["customer_coverage_ratio"] is None
    assert body["coverage"]["customer_days_expected"] is None
    assert body["drift"]["churn_rate_p_value"] is None
    assert body["drift"]["method"] is None


def test_maybe_persist_daily_stores_one_run_per_day(client: TestClient) -> None:
    session = _session()
    try:
        _seed_separable_dataset(client, session)
        service = ChurnEvaluationRunService(session)

        first = service.maybe_persist_daily(now=NOW)
        session.commit()
        assert first is not None

        # A second worker cycle on the same UTC day must not duplicate the run.
        assert service.maybe_persist_daily(now=NOW) is None

        next_day = service.maybe_persist_daily(now=NOW + timedelta(days=1))
        session.commit()
        assert next_day is not None
        assert next_day.id != first.id
    finally:
        session.close()


def test_worker_cycle_persists_the_daily_evaluation_once(
    client: TestClient,
) -> None:
    session = _session()
    try:
        _seed_separable_dataset(client, session)
    finally:
        session.close()

    worker.run_once(clock=FrozenClock(NOW))
    worker.run_once(clock=FrozenClock(NOW))

    session = get_session_factory()()
    try:
        count = session.scalar(
            select(func.count()).select_from(ChurnEvaluationRun)
        )
    finally:
        session.close()

    assert count == 1


def test_review_amendment_appends_history_and_keeps_the_original(
    client: TestClient, frozen: None
) -> None:
    _login(client, ADMIN)
    body = _persist(client)
    reviewed = client.post(
        f"{RUNS}/{body['id']}/review",
        json={"decision": "hold", "note": "Original call."},
    )
    assert reviewed.status_code == 200, reviewed.text

    amended = client.post(
        f"{RUNS}/{body['id']}/review/amendments",
        json={"decision": "reject", "note": "Reconsidered."},
    )

    assert amended.status_code == 200, amended.text
    data = amended.json()
    # The original review is untouched; the amendment is appended.
    assert data["review"]["decision"] == "hold"
    assert data["review"]["note"] == "Original call."
    assert data["effective_decision"] == "reject"
    assert [entry["kind"] for entry in data["review_history"]] == [
        "review",
        "amendment",
    ]
    assert data["review_history"][0]["decision"] == "hold"
    assert data["review_history"][1]["decision"] == "reject"
    assert data["review_history"][1]["note"] == "Reconsidered."
    assert data["review_history"][1]["reviewer_email"] == ADMIN
    assert data["served"] is False

    listed = client.get(RUNS).json()[0]
    assert listed["effective_decision"] == "reject"
    assert len(listed["review_history"]) == 2

    session = _session()
    try:
        amendments = session.scalars(
            select(ChurnPromotionReviewAmendment)
        ).all()
    finally:
        session.close()
    assert len(amendments) == 1
    assert amendments[0].decision.value == "reject"


def test_amendment_cannot_bypass_the_promotion_gate(
    client: TestClient, frozen: None
) -> None:
    _login(client, ADMIN)
    body = _persist(client)
    assert body["insufficient_data"] is True
    client.post(f"{RUNS}/{body['id']}/review", json={"decision": "hold"})

    response = client.post(
        f"{RUNS}/{body['id']}/review/amendments",
        json={"decision": "promote"},
    )

    assert response.status_code == 409, response.text


def test_amendment_requires_an_existing_review(
    client: TestClient, frozen: None
) -> None:
    _login(client, ADMIN)
    body = _persist(client)

    response = client.post(
        f"{RUNS}/{body['id']}/review/amendments",
        json={"decision": "hold"},
    )

    assert response.status_code == 409, response.text


def test_day_lock_blocks_a_second_worker_on_the_same_day(
    client: TestClient,
) -> None:
    session = _session()
    try:
        _seed_separable_dataset(client, session)
        service = ChurnEvaluationRunService(session)
        # Simulate another replica having already claimed today.
        session.add(ChurnEvaluationDayLock(day=NOW.astimezone(UTC).date()))
        session.commit()

        assert service.maybe_persist_daily(now=NOW) is None
        assert (
            session.scalar(
                select(func.count()).select_from(ChurnEvaluationRun)
            )
            == 0
        )
    finally:
        session.close()


def test_run_and_review_inserts_are_audited(
    client: TestClient, frozen: None
) -> None:
    _login(client, ADMIN)
    body = _persist(client)
    reviewed = client.post(
        f"{RUNS}/{body['id']}/review", json={"decision": "hold"}
    )
    assert reviewed.status_code == 200, reviewed.text

    session = _session()
    try:
        rows = session.scalars(
            select(AuditLog)
            .where(
                AuditLog.entity_type.in_(
                    ["churn_evaluation_runs", "churn_promotion_reviews"]
                )
            )
            .order_by(AuditLog.id)
        ).all()
    finally:
        session.close()

    assert {row.entity_type for row in rows} == {
        "churn_evaluation_runs",
        "churn_promotion_reviews",
    }
    assert any(
        row.entity_type == "churn_evaluation_runs"
        and row.entity_id == body["id"]
        and row.action == "insert"
        for row in rows
    )
    review_rows = [
        row for row in rows if row.entity_type == "churn_promotion_reviews"
    ]
    assert review_rows
    assert all(row.action == "insert" for row in review_rows)
    assert review_rows[0].after_state is not None
    assert review_rows[0].after_state["decision"] == "hold"
