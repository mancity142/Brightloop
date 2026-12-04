"""Phase 70: persisted churn evaluation runs and human promotion review."""

from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient

from app.core.clock import FrozenClock, SystemClock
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
