"""Churn model registry, gated activation, serving and live drift monitoring.

The Phase 69 evaluation reports whether a logistic model beat the Phase 64
rule; Phase 70/72 let a human record a ``promote`` decision. This module is the
missing lifecycle step (Sprint 4):

1. **Activation is gated twice.** A run must be sufficient, must recommend
   promotion (the precision@k margin), and must carry an *effective* promote
   review (the latest amendment wins). A hold, reject, missing review or a
   rejected amendment blocks activation with a 409.
2. **Artifacts are immutable and versioned.** The fitted scaler, weights,
   bias, training metrics and score-bin reference distribution are copied into
   ``churn_model_artifacts``. At most one row is active; activating a new one
   deactivates the previous one in the same transaction.
3. **Serving is advisory.** ``predict_probability`` applies the exact linear
   predictor recorded in the artifact. The rule score and tier remain the
   primary output; the probability appears beside them only while an artifact
   is active.
4. **Monitoring is live.** ``drift_report`` compares recent prediction logs
   with the training reference: PSI on the rule-score distribution, per-feature
   standardized mean shifts, predicted-vs-actual calibration once outcomes have
   matured, and a plain status. No labels are stored in the log; they are
   derived on read from subscription lifetimes.
"""

from __future__ import annotations

import math
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, time, timedelta
from typing import cast

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.clock import utcnow
from app.core.errors import ConflictError, NotFoundError
from app.core.metrics import increment_counter
from app.models.churn_evaluation import (
    ChurnEvaluationRun,
    ChurnPromotionDecision,
    ChurnPromotionReview,
    ChurnPromotionReviewAmendment,
)
from app.models.churn_model import ChurnModelArtifact, ChurnPredictionLog
from app.models.subscriptions import Subscription
from app.models.user import User
from app.services.churn_labels import live_at
from app.services.model_metrics import bin_index, brier_score, psi_shares

ALGORITHM = "logistic_regression_sgd"

FEATURE_NAMES: tuple[str, ...] = (
    "score",
    "scheduled_cancellation_points",
    "overdue_invoice_points",
    "failed_payment_points",
    "usage_drop_points",
)

FACTOR_FEATURE_CODES: dict[str, str] = {
    "scheduled_cancellation": "scheduled_cancellation_points",
    "overdue_invoices": "overdue_invoice_points",
    "failed_payments": "failed_payment_points",
    "usage_drop": "usage_drop_points",
}

# Monitoring thresholds, documented in the report's ``method`` string.
PSI_MONITOR = 0.10
PSI_DRIFT = 0.25
FEATURE_SHIFT_DRIFT = 1.0  # standard deviations from the training mean
CALIBRATION_GAP_DRIFT = 0.10
MIN_DRIFT_PREDICTIONS = 10
MIN_CALIBRATION_MATURED = 20
MAX_ARTIFACT_PAYLOAD = 64 * 1024  # guard against accidental bulk blobs


def _sigmoid(z: float) -> float:
    if z >= 0:
        return 1.0 / (1.0 + math.exp(-z))
    ez = math.exp(z)
    return ez / (1.0 + ez)


def feature_vector(score: int, factors: Sequence[dict[str, object]]) -> tuple[float, ...]:
    """Build the ordered model feature vector from a rule score and factors."""
    points = dict.fromkeys(FEATURE_NAMES[1:], 0.0)
    for factor in factors:
        name = FACTOR_FEATURE_CODES.get(str(factor.get("code", "")))
        if name is None:
            continue
        try:
            raw_points = factor.get("points", 0)
            if not isinstance(raw_points, (int, float, str)):
                continue
            points[name] += float(int(raw_points))
        except (TypeError, ValueError):
            continue
    return (float(score), *(points[name] for name in FEATURE_NAMES[1:]))


def predict_probability(
    payload: dict[str, object], features: Sequence[float]
) -> float:
    """Apply the standardized linear predictor stored in an artifact."""
    means = cast(list[float], payload["means"])
    stds = cast(list[float], payload["stds"])
    weights = cast(list[float], payload["weights"])
    bias = float(cast(float, payload["bias"]))
    z = bias + sum(
        weight * ((value - mean) / (std or 1.0))
        for weight, value, mean, std in zip(
            weights, features, means, stds, strict=True
        )
    )
    return round(_sigmoid(z), 6)


def active_artifact(session: Session) -> ChurnModelArtifact | None:
    """The single active artifact, if any."""
    return session.scalar(
        select(ChurnModelArtifact)
        .where(ChurnModelArtifact.active.is_(True))
        .limit(1)
    )


def _effective_review_decision(
    session: Session, run_id: uuid.UUID
) -> ChurnPromotionDecision | None:
    review = session.scalar(
        select(ChurnPromotionReview).where(ChurnPromotionReview.run_id == run_id)
    )
    if review is None:
        return None
    latest = session.scalar(
        select(ChurnPromotionReviewAmendment)
        .where(ChurnPromotionReviewAmendment.review_id == review.id)
        .order_by(
            ChurnPromotionReviewAmendment.created_at.desc(),
            ChurnPromotionReviewAmendment.id.desc(),
        )
        .limit(1)
    )
    return latest.decision if latest is not None else review.decision


def _float_list(value: object) -> list[float]:
    if not isinstance(value, list):
        return []
    return [float(item) for item in value]


def _json_float_list(value: object) -> list[float] | None:
    if not isinstance(value, list):
        return None
    result: list[float] = []
    for item in value:
        if not isinstance(item, (int, float)):
            return None
        result.append(float(item))
    return result


class ChurnModelService:
    def __init__(self, session: Session, *, now: datetime | None = None) -> None:
        self._session = session
        self._now = now or utcnow()

    # -- Registry ----------------------------------------------------------

    def activate(
        self, run_id: uuid.UUID, *, actor: User
    ) -> ChurnModelArtifact:
        """Turn a promoted evaluation run into the active served artifact."""
        run = self._session.scalar(
            select(ChurnEvaluationRun)
            .where(ChurnEvaluationRun.id == run_id)
            .with_for_update()
        )
        if run is None:
            raise NotFoundError("Churn evaluation run not found.")
        if run.insufficient_data or not run.promotion_recommended:
            raise ConflictError(
                "This run does not meet the promotion gate; it is insufficient "
                "or the model did not beat the rule."
            )
        decision = _effective_review_decision(self._session, run.id)
        if decision is None:
            raise ConflictError(
                "Review the run before activating a model. Activation needs "
                "an effective 'promote' decision from an admin."
            )
        if decision is not ChurnPromotionDecision.promote:
            raise ConflictError(
                f"The run's effective review decision is '{decision.value}'; "
                "only 'promote' can be activated."
            )
        existing = self._session.scalar(
            select(ChurnModelArtifact).where(ChurnModelArtifact.run_id == run.id)
        )
        if existing is not None:
            raise ConflictError(
                "A model artifact already exists for this run; activation "
                "cannot create a second one."
            )
        details = run.report.get("model_details") if isinstance(run.report, dict) else None
        if not isinstance(details, dict):
            raise ConflictError(
                "This run has no fitted model details to serialize."
            )
        means = _json_float_list(details.get("means"))
        stds = _json_float_list(details.get("stds"))
        weights = _json_float_list(details.get("weights"))
        bias = details.get("bias", details.get("intercept"))
        if (
            means is None
            or stds is None
            or weights is None
            or not isinstance(bias, (int, float))
            or not (len(means) == len(stds) == len(weights) == len(FEATURE_NAMES))
        ):
            raise ConflictError(
                "This run predates servable model artifacts (missing scaler "
                "or weights); re-run the evaluation and promote the new run."
            )
        version = f"churn-logreg-{run.as_of.astimezone(UTC):%Y%m%d}-{str(run.id)[:8]}"
        if self._session.scalar(
            select(ChurnModelArtifact.id).where(ChurnModelArtifact.version == version)
        ):
            raise ConflictError("A model with this version already exists.")
        payload: dict[str, object] = {
            "feature_names": list(FEATURE_NAMES),
            "means": means,
            "stds": stds,
            "weights": weights,
            "bias": float(bias),
            "coefficients": details.get("coefficients", {}),
            "intercept": float(bias),
            "train_churn_rate": float(details.get("train_churn_rate", 0.0)),
            "score_bin_edges": _float_list(details.get("score_bin_edges")),
            "score_bin_reference": _float_list(
                details.get("score_bin_reference")
            ),
            "train_window_start": run.train_window_start.isoformat(),
            "train_window_end": run.train_window_end.isoformat(),
            "test_window_start": run.test_window_start.isoformat(),
            "test_window_end": run.test_window_end.isoformat(),
            "horizon_days": run.horizon_days,
            "train_samples": run.train_samples,
            "test_samples": run.test_samples,
        }
        if len(str(payload)) > MAX_ARTIFACT_PAYLOAD:  # pragma: no cover - guard
            raise ConflictError("Model artifact payload is unexpectedly large.")
        training_metrics = details.get("training_metrics")
        metrics: dict[str, object] = {
            **(training_metrics if isinstance(training_metrics, dict) else {}),
            "precision_at_k": run.model_precision_at_k,
            "baseline_precision_at_k": run.baseline_precision_at_k,
            "precision_at_k_improvement": run.precision_at_k_improvement,
            "k": run.k,
            "train_samples": run.train_samples,
            "test_samples": run.test_samples,
            "drift_at_training": run.drift,
        }
        # At most one active row is enforced by a partial unique index; the
        # UPDATE below runs first in the same transaction so the insert wins.
        current = active_artifact(self._session)
        if current is not None:
            current.active = False
            current.deactivated_at = self._now
        artifact = ChurnModelArtifact(
            version=version,
            run_id=run.id,
            algorithm=ALGORITHM,
            features=list(FEATURE_NAMES),
            artifact=payload,
            metrics=metrics,
            active=True,
            created_by_id=actor.id,
            activated_by_id=actor.id,
            activated_at=self._now,
        )
        self._session.add(artifact)
        # A served run is no longer just a recommendation.
        run.served = True
        self._session.flush()
        increment_counter(
            "bl_churn_model_activations_total",
            doc="Churn model artifacts activated (and therefore served).",
        )
        return artifact

    def reactivate(
        self, artifact_id: uuid.UUID, *, actor: User
    ) -> ChurnModelArtifact:
        """Re-serve a previously created artifact (one-click rollback).

        Reactivation never bypasses governance: the artifact's source run
        must still be sufficient, still recommend promotion and still carry
        an effective ``promote`` review (a later amendment to ``hold`` or
        ``reject`` blocks the rollback). Any other active artifact is
        deactivated in the same transaction; the partial unique index keeps
        at most one row active. The audit trigger records the state change.
        """
        artifact = self._session.scalar(
            select(ChurnModelArtifact)
            .where(ChurnModelArtifact.id == artifact_id)
            .with_for_update()
        )
        if artifact is None:
            raise NotFoundError("Churn model artifact not found.")
        if artifact.active:
            raise ConflictError("This model artifact is already active.")
        run = self._session.scalar(
            select(ChurnEvaluationRun)
            .where(ChurnEvaluationRun.id == artifact.run_id)
            .with_for_update()
        )
        if run is None:  # pragma: no cover - FK protects this
            raise NotFoundError("Churn evaluation run not found.")
        if run.insufficient_data or not run.promotion_recommended:
            raise ConflictError(
                "The artifact's source run no longer meets the promotion "
                "gate; rollback is blocked."
            )
        decision = _effective_review_decision(self._session, run.id)
        if decision is None:
            raise ConflictError(
                "The artifact's source run has no effective review; rollback "
                "is blocked."
            )
        if decision is not ChurnPromotionDecision.promote:
            raise ConflictError(
                f"The artifact's source run is effectively '{decision.value}'; "
                "only an effective 'promote' review can be served."
            )
        current = active_artifact(self._session)
        if current is not None and current.id != artifact.id:
            current.active = False
            current.deactivated_at = self._now
            # Flush the deactivation before activating the target so the
            # partial unique index never sees two active rows.
            self._session.flush()
        artifact.active = True
        artifact.deactivated_at = None
        artifact.activated_at = self._now
        artifact.activated_by_id = actor.id
        run.served = True
        self._session.flush()
        increment_counter(
            "bl_churn_model_reactivations_total",
            doc="Churn model artifacts reactivated (rollback to an earlier version).",
        )
        return artifact

    def deactivate(self, *, actor: User) -> ChurnModelArtifact | None:
        """Return scoring to the rule alone; the artifact stays in history."""
        current = active_artifact(self._session)
        if current is None:
            return None
        current.active = False
        current.deactivated_at = self._now
        self._session.flush()
        increment_counter(
            "bl_churn_model_deactivations_total",
            doc="Churn model artifacts deactivated.",
        )
        return current

    def list_artifacts(self, *, limit: int = 50) -> list[dict[str, object]]:
        rows = self._session.scalars(
            select(ChurnModelArtifact)
            .order_by(
                ChurnModelArtifact.created_at.desc(),
                ChurnModelArtifact.id.desc(),
            )
            .limit(limit)
        ).all()
        return [self.describe(row) for row in rows]

    def describe(self, artifact: ChurnModelArtifact) -> dict[str, object]:
        payload = artifact.artifact
        return {
            "id": artifact.id,
            "version": artifact.version,
            "run_id": artifact.run_id,
            "algorithm": artifact.algorithm,
            "features": artifact.features,
            "coefficients": payload.get("coefficients", {}),
            "means": payload.get("means", []),
            "stds": payload.get("stds", []),
            "weights": payload.get("weights", []),
            "bias": payload.get("bias"),
            "train_churn_rate": payload.get("train_churn_rate"),
            "train_window_start": payload.get("train_window_start"),
            "train_window_end": payload.get("train_window_end"),
            "test_window_start": payload.get("test_window_start"),
            "test_window_end": payload.get("test_window_end"),
            "horizon_days": payload.get("horizon_days"),
            "score_bin_edges": payload.get("score_bin_edges", []),
            "score_bin_reference": payload.get("score_bin_reference", []),
            "metrics": artifact.metrics,
            "active": artifact.active,
            "created_at": artifact.created_at,
            "activated_at": artifact.activated_at,
            "deactivated_at": artifact.deactivated_at,
        }

    def status(self, *, window_days: int = 30) -> dict[str, object]:
        artifact = active_artifact(self._session)
        if artifact is None:
            return {
                "active": False,
                "model": None,
                "drift": None,
            }
        return {
            "active": True,
            "model": self.describe(artifact),
            "drift": self.drift_report(artifact, window_days=window_days),
        }

    # -- Monitoring --------------------------------------------------------

    def drift_report(
        self, artifact: ChurnModelArtifact, *, window_days: int = 30
    ) -> dict[str, object]:
        """Compare recent prediction logs with the artifact's training reference."""
        today = self._now.astimezone(UTC).date()
        start_date = today - timedelta(days=window_days)
        logs = list(
            self._session.scalars(
                select(ChurnPredictionLog)
                .where(
                    ChurnPredictionLog.model_id == artifact.id,
                    ChurnPredictionLog.snapshot_date > start_date,
                    ChurnPredictionLog.snapshot_date <= today,
                )
                .order_by(ChurnPredictionLog.snapshot_date, ChurnPredictionLog.customer_id)
            ).all()
        )
        payload = artifact.artifact
        edges = _float_list(payload.get("score_bin_edges"))
        reference_shares = _float_list(payload.get("score_bin_reference"))
        method = (
            "PSI on the rule-score distribution over training-quantile bins "
            f"(monitor >= {PSI_MONITOR}, drift >= {PSI_DRIFT}); per-feature "
            "standardized mean shift against the training scaler "
            f"(drift >= {FEATURE_SHIFT_DRIFT} std); calibration gap between "
            "mean predicted probability and matured churn rate "
            f"(drift >= {CALIBRATION_GAP_DRIFT} with >= {MIN_CALIBRATION_MATURED} "
            "matured predictions). Thresholds are documented heuristics, not "
            "statistical guarantees."
        )
        report: dict[str, object] = {
            "as_of": self._now.isoformat(),
            "model_version": artifact.version,
            "window_days": window_days,
            "window_start": (start_date + timedelta(days=1)).isoformat(),
            "window_end": today.isoformat(),
            "predictions": len(logs),
            "min_predictions": MIN_DRIFT_PREDICTIONS,
            "psi": None,
            "psi_level": "insufficient_data",
            "predicted_probability_mean": None,
            "train_churn_rate": payload.get("train_churn_rate"),
            "feature_drift": [],
            "calibration": {
                "horizon_days": payload.get("horizon_days"),
                "matured_predictions": 0,
                "min_matured": MIN_CALIBRATION_MATURED,
                "actual_churn_rate": None,
                "mean_predicted_probability": None,
                "calibration_gap": None,
                "brier_score": None,
            },
            "drift_detected": False,
            "status": "insufficient_data",
            "method": method,
            "note": (
                "Drift is advisory telemetry. It never changes a score or "
                "takes a model offline; an operator reviews it and decides "
                "whether to retrain, roll back or deactivate."
            ),
        }
        if len(logs) < MIN_DRIFT_PREDICTIONS:
            return report

        means = _float_list(payload.get("means"))
        stds = _float_list(payload.get("stds"))
        width = len(edges) + 1
        counts = [0] * width
        for log in logs:
            counts[bin_index(float(log.rule_score), edges)] += 1
        current_shares = [count / len(logs) for count in counts]
        psi_value = (
            psi_shares(reference_shares, current_shares)
            if len(reference_shares) == width
            else None
        )
        psi_level = (
            "insufficient_data"
            if psi_value is None
            else "stable"
            if psi_value < PSI_MONITOR
            else "moderate"
            if psi_value < PSI_DRIFT
            else "significant"
        )
        feature_drift: list[dict[str, object]] = []
        any_feature_drift = False
        for index, name in enumerate(FEATURE_NAMES):
            if index >= len(means) or index >= len(stds):
                break
            current_values = [
                float(log.features[index])
                for log in logs
                if isinstance(log.features, list) and len(log.features) > index
            ]
            current_mean = (
                sum(current_values) / len(current_values)
                if current_values
                else None
            )
            reference_mean = means[index]
            std = stds[index] or 1.0
            delta = (
                round((current_mean - reference_mean) / std, 4)
                if current_mean is not None
                else None
            )
            shifted = delta is not None and abs(delta) >= FEATURE_SHIFT_DRIFT
            any_feature_drift = any_feature_drift or shifted
            feature_drift.append(
                {
                    "feature": name,
                    "reference_mean": round(reference_mean, 6),
                    "reference_std": round(stds[index], 6),
                    "current_mean": (
                        round(current_mean, 6) if current_mean is not None else None
                    ),
                    "delta_std": delta,
                    "shifted": shifted,
                }
            )
        probabilities = [float(log.probability) for log in logs]
        predicted_mean = round(sum(probabilities) / len(probabilities), 6)

        raw_horizon = payload.get("horizon_days")
        horizon_days = (
            int(raw_horizon)
            if isinstance(raw_horizon, (int, float))
            else 30
        )
        matured_cutoff = today - timedelta(days=horizon_days)
        matured = [log for log in logs if log.snapshot_date <= matured_cutoff]
        calibration: dict[str, object] = dict(
            cast(dict[str, object], report["calibration"])
        )
        calibration_gap: float | None = None
        calibration_drift = False
        if matured:
            matured_ids = {log.customer_id for log in matured}
            window_end = datetime.combine(today, time.max, tzinfo=UTC)
            subscriptions: dict[uuid.UUID, list[Subscription]] = {}
            for subscription in self._session.scalars(
                select(Subscription).where(
                    Subscription.customer_id.in_(matured_ids),
                    Subscription.created_at <= window_end,
                )
            ):
                subscriptions.setdefault(subscription.customer_id, []).append(
                    subscription
                )
            labels: list[bool] = []
            matured_probabilities: list[float] = []
            for log in matured:
                outcome_at = datetime.combine(
                    log.snapshot_date, time.min, tzinfo=UTC
                ) + timedelta(days=horizon_days)
                churned = not any(
                    live_at(subscription, outcome_at)
                    for subscription in subscriptions.get(log.customer_id, [])
                )
                labels.append(churned)
                matured_probabilities.append(float(log.probability))
            actual_rate = round(sum(labels) / len(labels), 6)
            matured_mean = round(
                sum(matured_probabilities) / len(matured_probabilities), 6
            )
            calibration_gap = round(actual_rate - matured_mean, 6)
            calibration = {
                "horizon_days": horizon_days,
                "matured_predictions": len(matured),
                "min_matured": MIN_CALIBRATION_MATURED,
                "actual_churn_rate": actual_rate,
                "mean_predicted_probability": matured_mean,
                "calibration_gap": calibration_gap,
                "brier_score": brier_score(labels, matured_probabilities),
            }
            calibration_drift = (
                len(matured) >= MIN_CALIBRATION_MATURED
                and abs(calibration_gap) >= CALIBRATION_GAP_DRIFT
            )

        drift_detected = (
            psi_level == "significant" or any_feature_drift or calibration_drift
        )
        if drift_detected:
            status = "drift"
        elif psi_level == "moderate":
            status = "monitor"
        else:
            status = "stable"
        report.update(
            {
                "psi": psi_value,
                "psi_level": psi_level,
                "predicted_probability_mean": predicted_mean,
                "feature_drift": feature_drift,
                "calibration": calibration,
                "drift_detected": drift_detected,
                "status": status,
            }
        )
        return report


__all__ = [
    "ALGORITHM",
    "FEATURE_NAMES",
    "ChurnModelService",
    "active_artifact",
    "feature_vector",
    "predict_probability",
]
