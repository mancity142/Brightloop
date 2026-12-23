"""Sprint 4: served churn model lifecycle, gating, logging and drift."""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.clock import FrozenClock, SystemClock
from app.models.audit import AuditLog
from app.models.churn_model import ChurnModelArtifact, ChurnPredictionLog
from app.services.churn_model import ChurnModelService
from app.services.model_metrics import (
    brier_score,
    psi,
    psi_shares,
    quantile_edges,
    roc_auc,
)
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
    _add_customer,
    _add_subscription,
    _catalog,
    _seed_separable_dataset,
    _session,
)

pytestmark = pytest.mark.usefixtures("_seed_billing_users")

RUNS = "/api/v1/admin/churn-risk/evaluation/runs"
RISK = "/api/v1/admin/churn-risk"
MODEL = "/api/v1/admin/churn-risk/model"
MODELS = "/api/v1/admin/churn-risk/models"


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


def _review(client: TestClient, run_id: str, decision: str, note: str = "review") -> dict:
    response = client.post(
        f"{RUNS}/{run_id}/review",
        json={"decision": decision, "note": note},
    )
    assert response.status_code == 200, response.text
    return response.json()


def _amend(client: TestClient, run_id: str, decision: str) -> dict:
    response = client.post(
        f"{RUNS}/{run_id}/review/amendments",
        json={"decision": decision, "note": "amended"},
    )
    assert response.status_code == 200, response.text
    return response.json()


def _seed(client: TestClient) -> None:
    session = _session()
    try:
        _seed_separable_dataset(client, session)
        session.commit()
    finally:
        session.close()


# --------------------------------------------------------------------------- #
# Pure metrics
# --------------------------------------------------------------------------- #


def test_model_metrics_are_deterministic_and_handle_ties() -> None:
    assert roc_auc([True, True, False, False], [0.9, 0.8, 0.2, 0.1]) == 1.0
    assert roc_auc([True, False, True, False], [0.5, 0.5, 0.5, 0.5]) == 0.5
    assert roc_auc([True, True], [0.9, 0.8]) is None
    assert brier_score([True, False], [1.0, 0.0]) == 0.0
    assert brier_score([True, False], [0.5, 0.5]) == 0.25
    assert brier_score([], []) is None
    assert quantile_edges([float(i) for i in range(10)], bins=5) == [2.0, 4.0, 6.0, 8.0]
    assert quantile_edges([1.0, 2.0], bins=5) == []
    reference = [float(i) for i in range(100)]
    edges = quantile_edges(reference)
    assert psi(reference, reference, edges) == 0.0
    shifted = [float(i) for i in range(60, 160)]
    assert (psi(reference, shifted, edges) or 0.0) > 0.25
    assert psi_shares([0.5, 0.5], [0.5, 0.5]) == 0.0
    assert psi_shares([0.5], [1.0, 0.0]) is None


# --------------------------------------------------------------------------- #
# Gated activation
# --------------------------------------------------------------------------- #


def test_activation_requires_promote_review_and_gate(
    client: TestClient, frozen: None
) -> None:
    _seed(client)
    _login(client, ADMIN)
    run = _persist(client)
    assert run["promotion_recommended"] is True
    # No review yet.
    blocked = client.post(f"{RUNS}/{run['id']}/activate")
    assert blocked.status_code == 409
    assert "Review the run" in blocked.text

    # Hold blocks activation.
    _review(client, run["id"], "hold")
    blocked = client.post(f"{RUNS}/{run['id']}/activate")
    assert blocked.status_code == 409
    assert "effective review decision" in blocked.text

    # An amendment to promote is the effective decision and unlocks it.
    _amend(client, run["id"], "promote")
    activated = client.post(f"{RUNS}/{run['id']}/activate")
    assert activated.status_code == 200, activated.text
    body = activated.json()
    assert body["active"] is True
    assert body["version"].startswith("churn-logreg-")
    assert body["algorithm"] == "logistic_regression_sgd"
    assert len(body["means"]) == len(body["stds"]) == len(body["weights"]) == 5
    assert body["metrics"]["precision_at_k_improvement"] >= 0.05
    assert body["metrics"]["roc_auc"] is not None

    # The run is now recorded as served.
    detail = client.get(f"{RUNS}/{run['id']}").json()
    assert detail["served"] is True

    # A second activation of the same run is rejected.
    again = client.post(f"{RUNS}/{run['id']}/activate")
    assert again.status_code == 409

    # A later amendment back to reject blocks a new run.
    run2 = _persist(client)
    _review(client, run2["id"], "promote")
    _amend(client, run2["id"], "reject")
    blocked2 = client.post(f"{RUNS}/{run2['id']}/activate")
    assert blocked2.status_code == 409


def test_staff_cannot_activate_or_deactivate_and_insufficient_run_cannot_activate(
    client: TestClient, frozen: None
) -> None:
    _login(client, STAFF)
    empty = _persist(client)
    assert empty["insufficient_data"] is True
    assert empty["served"] is False
    # Staff cannot review or activate (admin-only routes).
    assert client.post(f"{RUNS}/{empty['id']}/activate").status_code == 403
    assert client.post(f"{MODEL}/deactivate").status_code == 403
    _login(client, ADMIN)
    no_review = client.post(f"{RUNS}/{empty['id']}/activate")
    assert no_review.status_code == 409
    model = client.get(MODEL)
    assert model.status_code == 200
    assert model.json() == {"active": False, "model": None, "drift": None}
    assert client.get(MODELS).json() == []
    # Deactivating when nothing is active is a harmless no-op.
    none = client.post(f"{MODEL}/deactivate")
    assert none.status_code == 200
    assert none.json() == {"deactivated": False, "version": None}


# --------------------------------------------------------------------------- #
# Serving, logging and monitoring
# --------------------------------------------------------------------------- #


def _activate(client: TestClient) -> dict:
    _login(client, ADMIN)
    run = _persist(client)
    _review(client, run["id"], "promote")
    response = client.post(f"{RUNS}/{run['id']}/activate")
    assert response.status_code == 200, response.text
    return dict(response.json())


def test_active_model_is_served_alongside_rule_and_logs_predictions(
    client: TestClient, frozen: None
) -> None:
    _seed(client)
    artifact = _activate(client)

    # Before any snapshot the model is attached to live rule scores.
    report = client.get(RISK).json()
    assert report["scored_customers"] > 0
    for risk in report["risks"]:
        assert risk["model"]["version"] == artifact["version"]
        assert 0.0 <= risk["model"]["probability"] <= 1.0

    # Snapshot logs one prediction per scored customer.
    snapshot = client.post(f"{RISK}/snapshot")
    assert snapshot.status_code == 200, snapshot.text
    body = snapshot.json()
    assert body["written"] == report["scored_customers"]
    assert body["predictions_logged"] == body["written"]
    # Re-posting the same day is skipped and logs nothing new.
    skipped = client.post(f"{RISK}/snapshot").json()
    assert skipped["skipped"] is True
    assert skipped["predictions_logged"] == 0

    status = client.get(MODEL, params={"window_days": 30})
    assert status.status_code == 200, status.text
    payload = status.json()
    assert payload["active"] is True
    drift = payload["drift"]
    assert drift["model_version"] == artifact["version"]
    assert drift["predictions"] == body["written"]
    assert drift["psi"] is not None
    assert drift["status"] in {"stable", "monitor", "drift"}
    assert len(drift["feature_drift"]) == 5
    assert drift["calibration"]["matured_predictions"] == 0
    assert drift["calibration"]["actual_churn_rate"] is None

    listed = client.get(MODELS).json()
    assert [row["version"] for row in listed] == [artifact["version"]]
    assert listed[0]["active"] is True


def test_history_is_role_gated_and_deactivation_restores_rule_only(
    client: TestClient, frozen: None
) -> None:
    _seed(client)
    artifact = _activate(client)
    client.post(f"{RISK}/snapshot")

    _login(client, CUSTOMER)
    assert client.get(MODEL).status_code == 403
    assert client.get(MODELS).status_code == 403

    _login(client, STAFF)
    assert client.get(MODEL).status_code == 200
    assert client.get(MODELS).status_code == 200

    _login(client, ADMIN)
    deactivated = client.post(f"{MODEL}/deactivate")
    assert deactivated.status_code == 200
    assert deactivated.json() == {
        "deactivated": True,
        "version": artifact["version"],
    }
    risks = client.get(RISK).json()["risks"]
    assert all(risk["model"] is None for risk in risks)
    assert client.get(MODEL).json() == {"active": False, "model": None, "drift": None}
    history = client.get(MODELS).json()
    assert history[0]["active"] is False
    assert history[0]["deactivated_at"] is not None

    # Activating a second, newer run deactivates the previous one atomically.
    second = client.post(
        RUNS,
        params={
            "train_days": TRAIN_DAYS,
            "test_days": TEST_DAYS,
            "horizon_days": HORIZON,
        },
    )
    assert second.status_code == 201, second.text
    run2 = second.json()
    _review(client, run2["id"], "promote")
    assert client.post(f"{RUNS}/{run2['id']}/activate").status_code == 200
    versions = client.get(MODELS).json()
    assert sum(1 for row in versions if row["active"]) == 1
    assert versions[0]["run_id"] == run2["id"]

    # Model artifacts are audited.
    session = _session()
    try:
        audits = list(
            session.scalars(
                select(AuditLog).where(
                    AuditLog.entity_type == "churn_model_artifacts"
                )
            )
        )
        assert {row.action for row in audits} >= {"insert", "update"}
    finally:
        session.close()


def test_drift_report_detects_shift_and_insufficient_data(
    client: TestClient, frozen: None
) -> None:
    _seed(client)
    artifact = _activate(client)
    _login(client, STAFF)

    # No predictions yet.
    empty = client.get(MODEL).json()["drift"]
    assert empty["status"] == "insufficient_data"
    assert empty["predictions"] == 0
    assert empty["drift_detected"] is False
    assert empty["psi"] is None

    # Ten shifted predictions trigger PSI + feature-shift drift.
    session = _session()
    try:
        catalog = _catalog(client, tax=False)
        day = NOW.date() - timedelta(days=3)
        for index in range(12):
            user = _add_customer(session, f"drift-{index}@example.com")
            _add_subscription(
                session,
                user,
                catalog,
                created_at=NOW - timedelta(days=10),
            )
            session.add(
                ChurnPredictionLog(
                    customer_id=user.id,
                    model_id=artifact["id"],
                    model_version=artifact["version"],
                    snapshot_date=day,
                    rule_score=100,
                    probability=0.95,
                    features=[100.0, 55.0, 25.0, 15.0, 25.0],
                )
            )
        session.commit()
    finally:
        session.close()

    report = client.get(MODEL, params={"window_days": 30}).json()["drift"]
    assert report["predictions"] == 12
    assert report["psi_level"] == "significant"
    assert report["drift_detected"] is True
    assert report["status"] == "drift"
    assert all(row["shifted"] for row in report["feature_drift"])
    assert report["predicted_probability_mean"] == 0.95

    # Matured outcomes: move the clock past the horizon so labels resolve.
    client.app.state.clock = FrozenClock(NOW + timedelta(days=HORIZON + 1))
    matured = client.get(MODEL, params={"window_days": 365}).json()["drift"]
    calibration = matured["calibration"]
    assert calibration["matured_predictions"] == 12
    assert calibration["actual_churn_rate"] is not None
    assert calibration["mean_predicted_probability"] == 0.95
    assert calibration["brier_score"] is not None


def test_rollback_reactivates_previous_artifact_with_gate_and_writeback(
    client: TestClient, frozen: None
) -> None:
    _seed(client)
    first = _activate(client)
    _login(client, ADMIN)

    # A second promoted run becomes active; the first is deactivated but kept.
    second_run = _persist(client)
    _review(client, second_run["id"], "promote")
    second = client.post(f"{RUNS}/{second_run['id']}/activate")
    assert second.status_code == 200, second.text
    second_artifact = second.json()
    assert second_artifact["version"] != first["version"]
    assert client.get(MODEL).json()["model"]["version"] == second_artifact["version"]

    # Roll back to the earlier artifact. It must still carry an effective
    # promote review and the previously active artifact is deactivated.
    _login(client, ADMIN)
    rolled = client.post(f"{MODELS}/{first['id']}/activate")
    assert rolled.status_code == 200, rolled.text
    body = rolled.json()
    assert body["active"] is True
    assert body["version"] == first["version"]
    assert body["activated_at"] is not None
    assert body["deactivated_at"] is None
    assert client.get(MODEL).json()["model"]["version"] == first["version"]
    history = client.get(MODELS).json()
    assert sum(1 for row in history if row["active"]) == 1
    second_row = next(row for row in history if row["id"] == second_artifact["id"])
    assert second_row["active"] is False
    assert second_row["deactivated_at"] is not None

    # The route is admin-only and rejects an already-active artifact.
    _login(client, STAFF)
    assert client.post(f"{MODELS}/{second_artifact['id']}/activate").status_code == 403
    _login(client, ADMIN)
    active = client.post(f"{MODELS}/{first['id']}/activate")
    assert active.status_code == 409
    assert "already active" in active.text
    missing = client.post(
        f"{MODELS}/00000000-0000-0000-0000-000000000000/activate"
    )
    assert missing.status_code == 404

    # A later amendment to reject revokes the second run's eligibility.
    _amend(client, second_run["id"], "reject")
    blocked = client.post(f"{MODELS}/{second_artifact['id']}/activate")
    assert blocked.status_code == 409
    assert "effective 'promote'" in blocked.text

    # Restoring the effective promote decision re-enables the rollback.
    _amend(client, second_run["id"], "promote")
    again = client.post(f"{MODELS}/{second_artifact['id']}/activate")
    assert again.status_code == 200, again.text
    assert again.json()["active"] is True
    assert client.get(MODEL).json()["model"]["version"] == second_artifact["version"]


def test_artifact_service_exposes_latest_version_and_guards_missing_payload(
    client: TestClient, frozen: None
) -> None:
    """A legacy run without the Sprint 4 scaler cannot be activated."""
    _login(client, ADMIN)
    _seed(client)
    run = _persist(client)
    _review(client, run["id"], "promote")
    session = _session()
    try:
        from app.models.churn_evaluation import ChurnEvaluationRun

        row = session.get(ChurnEvaluationRun, uuid.UUID(run["id"]))
        assert row is not None
        report = dict(row.report)
        details = dict(report["model_details"])
        details.pop("means", None)
        report["model_details"] = details
        row.report = report
        session.commit()
    finally:
        session.close()
    response = client.post(f"{RUNS}/{run['id']}/activate")
    assert response.status_code == 409
    assert "predates servable model artifacts" in response.text
    missing = client.post(
        "/api/v1/admin/churn-risk/evaluation/runs/"
        "00000000-0000-0000-0000-000000000000/activate"
    )
    assert missing.status_code == 404

    # A fresh service instance can still describe artifacts and status.
    session = _session()
    try:
        service = ChurnModelService(session, now=NOW)
        assert service.list_artifacts() == []
        assert service.status()["active"] is False
        assert (
            session.scalar(select(ChurnModelArtifact.id).limit(1))
            is None
        )
    finally:
        session.close()
