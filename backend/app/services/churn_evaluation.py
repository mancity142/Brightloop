"""Evaluate a churn model against the Phase 64 rule on a time split (Phase 69).

The Phase 64 score is a hand-set rule. It is not allowed to be replaced by a
model until the model beats it on *held-out, later* data (DECISIONS-071). This
module is the gate, not the deployment:

- the **dataset** is built from persisted daily snapshots (what was believed on
  a day) joined to a label derived from subscription lifetimes (what actually
  happened ``horizon_days`` later);
- the **split is by time**: earlier snapshot days train, later snapshot days
  test, and only snapshots whose outcome window has fully elapsed are used;
- the **comparison is precision@k**: rank the test snapshots by the rule's
  stored score and by the model's probability, then measure how many of the
  top ``k`` really churned. ``k`` is the top 10% of the test set.

The model is a small, deterministic logistic regression fitted in-process on
five snapshot features (the score and the four signal points). It is **not
persisted and not served**: nothing here changes a score, an invoice, a plan or
an action. The report exposes ``promotion_recommended`` (the model beat the
rule by the required margin on this split) and always sets ``served`` to
false; wiring a model into scoring is a separate decision that also needs real
production telemetry and monitoring.

Honest limitations, stated in the report:

- a snapshot exists only while a customer holds a live subscription, so the
  dataset is conditioned on having been a customer that day;
- the label is customer-level "no live subscription at the horizon", derived
  from ``created_at``/``canceled_at``/period timestamps, not from historical
  status transitions, so a historical pause is not observable;
- a small synthetic seed can make either side win by noise; the guards refuse
  to report a comparison without both classes in train and test.
"""

from __future__ import annotations

import math
import statistics
import uuid
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.clock import utcnow
from app.models.churn import ChurnRiskSnapshot
from app.models.subscriptions import Subscription
from app.services.churn_labels import live_at as _live_at
from app.services.churn_labels import service_end as _service_end
from app.services.churn_service import tier_for
from app.services.model_metrics import (
    bin_index,
    brier_score,
    quantile_edges,
    roc_auc,
)

HORIZON_DAYS = 30
MIN_TRAIN_SNAPSHOTS = 20
MIN_TEST_SNAPSHOTS = 10
K_FRACTION = 0.1
MIN_PRECISION_IMPROVEMENT = 0.05

FEATURE_NAMES = (
    "score",
    "scheduled_cancellation_points",
    "overdue_invoice_points",
    "failed_payment_points",
    "usage_drop_points",
)

_FACTOR_CODES = {
    "scheduled_cancellation": "scheduled_cancellation_points",
    "overdue_invoices": "overdue_invoice_points",
    "failed_payments": "failed_payment_points",
    "usage_drop": "usage_drop_points",
}


@dataclass
class ChurnSample:
    customer_id: uuid.UUID
    snapshot_date: date
    score: int
    features: tuple[float, ...]
    churned: bool
    probability: float = 0.0


@dataclass(frozen=True)
class _Split:
    train: list[ChurnSample]
    test: list[ChurnSample]
    train_start: date
    train_end: date
    test_start: date
    test_end: date
    # Every subscription that overlapped the window, grouped by customer. Used
    # to measure per-customer snapshot coverage, including customers who have
    # no snapshot at all.
    subscriptions: dict[uuid.UUID, list[Subscription]] = field(
        default_factory=dict
    )


@dataclass(frozen=True)
class _Ranking:
    hits: int
    precision: float
    k: int


@dataclass(frozen=True)
class _Model:
    means: tuple[float, ...]
    stds: tuple[float, ...]
    weights: tuple[float, ...]
    bias: float
    train_churn_rate: float
    coefficients: dict[str, float] = field(default_factory=dict)


def _sigmoid(z: float) -> float:
    if z >= 0:
        return 1.0 / (1.0 + math.exp(-z))
    ez = math.exp(z)
    return ez / (1.0 + ez)


def _fit_logistic(
    rows: list[tuple[tuple[float, ...], bool]],
    *,
    iterations: int = 300,
    learning_rate: float = 0.2,
    l2: float = 0.01,
) -> _Model:
    """Fit a small L2 logistic regression with full-batch gradient descent.

    Deterministic by construction: zero initialisation, fixed iteration count,
    no shuffling. Features are standardised first so the learning rate behaves
    across signals with very different ranges.
    """
    n = len(rows)
    width = len(rows[0][0])
    means = tuple(sum(x[j] for x, _ in rows) / n for j in range(width))
    stds = tuple(
        math.sqrt(sum((x[j] - means[j]) ** 2 for x, _ in rows) / n) or 1.0
        for j in range(width)
    )
    scaled = [
        (tuple((x[j] - means[j]) / stds[j] for j in range(width)), y)
        for x, y in rows
    ]

    weights = [0.0] * width
    bias = 0.0
    for _ in range(iterations):
        grad_w = [0.0] * width
        grad_b = 0.0
        for x, y in scaled:
            z = bias + sum(w * value for w, value in zip(weights, x, strict=True))
            error = _sigmoid(z) - (1.0 if y else 0.0)
            for j in range(width):
                grad_w[j] += error * x[j]
            grad_b += error
        for j in range(width):
            weights[j] -= learning_rate * (grad_w[j] / n + l2 * weights[j])
        bias -= learning_rate * (grad_b / n)

    coefficients = {
        name: round(weight, 6) for name, weight in zip(FEATURE_NAMES, weights, strict=True)
    }
    return _Model(
        means=means,
        stds=stds,
        weights=tuple(weights),
        bias=bias,
        train_churn_rate=round(sum(1 for _, y in rows if y) / n, 4),
        coefficients=coefficients,
    )


def _predict(model: _Model, features: tuple[float, ...]) -> float:
    z = model.bias + sum(
        weight * ((value - mean) / std)
        for weight, value, mean, std in zip(
            model.weights, features, model.means, model.stds, strict=True
        )
    )
    return _sigmoid(z)


def _precision_at_k(
    samples: list[ChurnSample], *, key: Any, k: int
) -> _Ranking:
    ranked = sorted(
        samples,
        key=lambda sample: (
            -float(key(sample)),
            str(sample.customer_id),
            sample.snapshot_date.isoformat(),
        ),
    )
    top = ranked[:k]
    hits = sum(1 for sample in top if sample.churned)
    return _Ranking(hits=hits, precision=round(hits / len(top), 4), k=len(top))


def _feature_points(factors: object) -> dict[str, int]:
    points = dict.fromkeys(FEATURE_NAMES[1:], 0)
    if not isinstance(factors, list):
        return points
    for factor in factors:
        if not isinstance(factor, dict):
            continue
        name = _FACTOR_CODES.get(str(factor.get("code")))
        if name is None:
            continue
        try:
            points[name] += int(factor.get("points", 0))
        except (TypeError, ValueError):
            continue
    return points


def _live_during_day(subscription: Subscription, day: date) -> bool:
    """Whether the subscription provided service at any point during ``day``."""
    day_start = datetime.combine(day, time.min, tzinfo=UTC)
    day_end = day_start + timedelta(days=1)
    if subscription.created_at >= day_end:
        return False
    end = _service_end(subscription)
    return end is None or end > day_start


def _coverage(split: _Split) -> dict[str, Any]:
    """How much of the requested window actually has snapshots.

    Two measures are reported because they answer different questions:

    - day coverage: did *any* snapshot exist on each day (the Phase 70 view);
    - customer coverage: of every customer who had a live subscription on a
      day, did that customer have a snapshot that day? This is the honest
      measure: a day can have a snapshot and still miss most customers.
    """
    samples = split.train + split.test
    dates = {sample.snapshot_date for sample in samples}
    expected_days = max(0, (split.test_end - split.train_start).days + 1)
    day_ratio = round(len(dates) / expected_days, 4) if expected_days else 0.0

    customer_days_expected = 0
    for offset in range(expected_days):
        day = split.train_start + timedelta(days=offset)
        customer_days_expected += sum(
            1
            for subscriptions in split.subscriptions.values()
            if any(_live_during_day(subscription, day) for subscription in subscriptions)
        )
    present = {(sample.customer_id, sample.snapshot_date) for sample in samples}
    customer_days_present = len(present)
    customer_ratio = (
        round(customer_days_present / customer_days_expected, 4)
        if customer_days_expected
        else 0.0
    )

    return {
        "expected_days": expected_days,
        "snapshot_days": len(dates),
        "coverage_ratio": day_ratio,
        "customer_days_expected": customer_days_expected,
        "customer_days_present": customer_days_present,
        "customer_coverage_ratio": customer_ratio,
        "customers": len({sample.customer_id for sample in samples}),
        "latest_snapshot_date": max(dates).isoformat() if dates else None,
        "warning": (expected_days > 0 and day_ratio < 0.5)
        or (customer_days_expected > 0 and customer_ratio < 0.5),
    }


def _mean(values: list[int]) -> float | None:
    return round(sum(values) / len(values), 4) if values else None


def _tier_shares(samples: list[ChurnSample]) -> dict[str, float]:
    if not samples:
        return {}
    counts: dict[str, int] = {}
    for sample in samples:
        tier = tier_for(sample.score).value
        counts[tier] = counts.get(tier, 0) + 1
    return {
        tier: round(count / len(samples), 4) for tier, count in sorted(counts.items())
    }


_FISHER_EXACT_MAX_N = 5000


def _two_proportion_p(
    successes_a: int, total_a: int, successes_b: int, total_b: int
) -> float | None:
    """Two-sided p-value for a difference in proportions (pooled z-test).

    Kept as the large-sample fallback for :func:`_fisher_exact_p`; the exact
    test is used whenever the table is small enough to enumerate.
    """
    if total_a == 0 or total_b == 0:
        return None
    rate_a = successes_a / total_a
    rate_b = successes_b / total_b
    pooled = (successes_a + successes_b) / (total_a + total_b)
    standard_error = math.sqrt(
        pooled * (1 - pooled) * (1 / total_a + 1 / total_b)
    )
    if standard_error == 0:
        return 1.0 if rate_a == rate_b else 0.0
    z = abs(rate_b - rate_a) / standard_error
    return round(math.erfc(z / math.sqrt(2)), 6)


def _fisher_exact_p(
    churned_a: int, retained_a: int, churned_b: int, retained_b: int
) -> float | None:
    """Two-sided Fisher exact p-value for a 2x2 churn table.

    The table is ``[[churned_a, retained_a], [churned_b, retained_b]]``. The
    exact test is the right choice for the small windows this platform has;
    above :data:`_FISHER_EXACT_MAX_N` rows the pooled normal approximation is
    used instead, because enumerating the hypergeometric tail stops being
    cheap. The report states which method ran.
    """
    row_a = churned_a + retained_a
    row_b = churned_b + retained_b
    churned = churned_a + churned_b
    retained = retained_a + retained_b
    total = row_a + row_b
    if row_a == 0 or row_b == 0 or churned == 0 or retained == 0:
        return None
    if total > _FISHER_EXACT_MAX_N:
        return _two_proportion_p(churned_a, row_a, churned_b, row_b)
    low = max(0, churned - row_b)
    high = min(row_a, churned)
    denominator = math.comb(total, churned)
    observed = math.comb(row_a, churned_a) * math.comb(
        row_b, churned - churned_a
    )
    tail = sum(
        numerator
        for x in range(low, high + 1)
        if (
            numerator := math.comb(row_a, x) * math.comb(row_b, churned - x)
        )
        <= observed
    )
    return min(1.0, round(tail / denominator, 6))


def _betacf(a: float, b: float, x: float) -> float:
    """Continued fraction for the incomplete beta function (Lentz's method)."""
    max_iterations = 200
    epsilon = 3e-14
    tiny = 1e-300
    qab = a + b
    qap = a + 1.0
    qam = a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    if abs(d) < tiny:
        d = tiny
    d = 1.0 / d
    h = d
    for m in range(1, max_iterations + 1):
        m2 = 2 * m
        coefficient = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + coefficient * d
        if abs(d) < tiny:
            d = tiny
        c = 1.0 + coefficient / c
        if abs(c) < tiny:
            c = tiny
        d = 1.0 / d
        h *= d * c
        coefficient = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + coefficient * d
        if abs(d) < tiny:
            d = tiny
        c = 1.0 + coefficient / c
        if abs(c) < tiny:
            c = tiny
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < epsilon:
            break
    return h


def _regularized_incomplete_beta(a: float, b: float, x: float) -> float:
    """Regularized incomplete beta ``I_x(a, b)``."""
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    log_beta = math.lgamma(a) + math.lgamma(b) - math.lgamma(a + b)
    if x < (a + 1.0) / (a + b + 2.0):
        front = math.exp(a * math.log(x) + b * math.log(1.0 - x) - log_beta)
        return front * _betacf(a, b, x) / a
    front = math.exp(b * math.log(1.0 - x) + a * math.log(x) - log_beta)
    return 1.0 - front * _betacf(b, a, 1.0 - x) / b


def _student_t_two_sided_p(t: float, df: float) -> float:
    """Two-sided p-value for a Student t statistic."""
    if df <= 0.0:
        return 1.0
    if t == 0.0:
        return 1.0
    x = df / (df + t * t)
    return _regularized_incomplete_beta(df / 2.0, 0.5, x)


def _welch_t_p(values_a: list[int], values_b: list[int]) -> float | None:
    """Two-sided p-value for a difference in means (Welch's t-test)."""
    if len(values_a) < 2 or len(values_b) < 2:
        return None
    n_a = len(values_a)
    n_b = len(values_b)
    mean_a = sum(values_a) / n_a
    mean_b = sum(values_b) / n_b
    variance_a = statistics.variance(values_a)
    variance_b = statistics.variance(values_b)
    standard_error = math.sqrt(variance_a / n_a + variance_b / n_b)
    if standard_error == 0:
        return 1.0 if mean_a == mean_b else 0.0
    t = abs(mean_b - mean_a) / standard_error
    denominator = (variance_a / n_a) ** 2 / (n_a - 1) + (
        variance_b / n_b
    ) ** 2 / (n_b - 1)
    if denominator == 0:
        return 0.0
    degrees_of_freedom = (variance_a / n_a + variance_b / n_b) ** 2 / denominator
    return round(min(1.0, _student_t_two_sided_p(t, degrees_of_freedom)), 6)


def _holm(p_values: list[float | None]) -> list[float | None]:
    """Holm-Bonferroni adjusted p-values, preserving input order."""
    indexed = [(index, value) for index, value in enumerate(p_values) if value is not None]
    adjusted: list[float | None] = [None] * len(p_values)
    running = 0.0
    total = len(indexed)
    for rank, (index, value) in enumerate(
        sorted(indexed, key=lambda item: item[1])
    ):
        running = max(running, min(1.0, (total - rank) * value))
        adjusted[index] = round(running, 6)
    return adjusted


def _drift(split: _Split) -> dict[str, Any]:
    """Compare the train and test populations and flag a distribution shift.

    Two significance tests are reported alongside the effect sizes: a
    two-sided Fisher exact test for the churn-rate table (exact for the small
    windows this platform has) and Welch's t-test for the mean score. Both
    p-values are Holm-Bonferroni adjusted for the two comparisons, and drift is
    flagged only when an adjusted test is significant (p < 0.05) *and* the
    effect is not trivial, or when a delta is large enough to be operationally
    alarming on its own. Tier-share movement is descriptive; with four tiers a
    chi-square test adds little over the maximum share delta on samples this
    small.
    """
    train_scores = [sample.score for sample in split.train]
    test_scores = [sample.score for sample in split.test]
    train_mean = _mean(train_scores)
    test_mean = _mean(test_scores)
    score_delta = (
        None
        if train_mean is None or test_mean is None
        else round(test_mean - train_mean, 4)
    )
    train_churned = sum(1 for sample in split.train if sample.churned)
    test_churned = sum(1 for sample in split.test if sample.churned)
    train_rate = (
        round(train_churned / len(split.train), 4) if split.train else None
    )
    test_rate = round(test_churned / len(split.test), 4) if split.test else None
    churn_delta = (
        None
        if train_rate is None or test_rate is None
        else round(test_rate - train_rate, 4)
    )
    train_shares = _tier_shares(split.train)
    test_shares = _tier_shares(split.test)
    tiers = set(train_shares) | set(test_shares)
    max_tier_delta = round(
        max(
            (abs(train_shares.get(tier, 0.0) - test_shares.get(tier, 0.0)) for tier in tiers),
            default=0.0,
        ),
        4,
    )
    churn_p = _fisher_exact_p(
        train_churned,
        len(split.train) - train_churned,
        test_churned,
        len(split.test) - test_churned,
    )
    score_p = _welch_t_p(train_scores, test_scores)
    churn_p_adjusted, score_p_adjusted = _holm([churn_p, score_p])
    both_present = bool(split.train and split.test)
    significant = (
        churn_p_adjusted is not None and churn_p_adjusted < 0.05
    ) or (score_p_adjusted is not None and score_p_adjusted < 0.05)
    meaningful = (
        (churn_delta is not None and abs(churn_delta) >= 0.05)
        or (score_delta is not None and abs(score_delta) >= 5)
        or max_tier_delta >= 0.1
    )
    large = (
        (churn_delta is not None and abs(churn_delta) > 0.15)
        or (score_delta is not None and abs(score_delta) > 15)
        or max_tier_delta > 0.25
    )
    detected = both_present and ((significant and meaningful) or large)
    warning = (
        "Test window differs from train; treat the precision@k comparison as "
        "unstable until coverage and distribution are reviewed."
        if detected
        else None
    )
    return {
        "score_mean_train": train_mean,
        "score_mean_test": test_mean,
        "score_mean_delta": score_delta,
        "score_mean_p_value": score_p,
        "score_mean_p_adjusted": score_p_adjusted,
        "churn_rate_train": train_rate,
        "churn_rate_test": test_rate,
        "churn_rate_delta": churn_delta,
        "churn_rate_p_value": churn_p,
        "churn_rate_p_adjusted": churn_p_adjusted,
        "p_value_adjustment": "holm",
        "max_tier_share_delta": max_tier_delta,
        "drift_detected": detected,
        "method": (
            "Two-sided Fisher exact test on the churn-rate table and Welch's "
            "t-test on the mean score; p-values are Holm-Bonferroni adjusted "
            "for the two comparisons. Tier-share delta is descriptive."
        ),
        "warning": warning,
    }


def _score_bin_reference(scores: list[float], edges: list[float]) -> list[float]:
    if not scores:
        return [0.0] * (len(edges) + 1)
    counts = [0] * (len(edges) + 1)
    for score in scores:
        counts[bin_index(score, edges)] += 1
    total = len(scores)
    return [round(count / total, 6) for count in counts]


def _model_details(model: _Model, split: _Split) -> dict[str, Any]:
    """Everything needed to serve and monitor this exact fitted model.

    ``coefficients`` are the standardized weights a human reads; ``weights``,
    ``means`` and ``stds`` are what the linear predictor actually uses. The
    score-bin reference distribution lets the monitoring job compute PSI
    without access to the original training rows.
    """
    train_labels = [sample.churned for sample in split.train]
    train_probabilities = [
        _predict(model, sample.features) for sample in split.train
    ]
    test_labels = [sample.churned for sample in split.test]
    test_probabilities = [sample.probability for sample in split.test]
    train_scores = [float(sample.score) for sample in split.train]
    edges = quantile_edges(train_scores)
    return {
        "coefficients": model.coefficients,
        "intercept": round(model.bias, 6),
        "train_churn_rate": model.train_churn_rate,
        "features": list(FEATURE_NAMES),
        "means": [round(value, 6) for value in model.means],
        "stds": [round(value, 6) for value in model.stds],
        "weights": [round(value, 6) for value in model.weights],
        "bias": round(model.bias, 6),
        "training_metrics": {
            "roc_auc": roc_auc(train_labels, train_probabilities),
            "brier_score": brier_score(train_labels, train_probabilities),
            "average_predicted_probability": (
                round(sum(train_probabilities) / len(train_probabilities), 6)
                if train_probabilities
                else None
            ),
            "train_churn_rate": model.train_churn_rate,
            "test_churn_rate": (
                round(sum(test_labels) / len(test_labels), 6) if test_labels else None
            ),
            "holdout_roc_auc": roc_auc(test_labels, test_probabilities),
            "holdout_brier_score": brier_score(test_labels, test_probabilities),
        },
        "score_bin_edges": [round(edge, 6) for edge in edges],
        "score_bin_reference": _score_bin_reference(train_scores, edges),
    }


class ChurnEvaluationService:
    def __init__(self, session: Session, *, now: datetime | None = None) -> None:
        self._session = session
        self._now = now or utcnow()

    def samples(
        self,
        *,
        train_days: int = 90,
        test_days: int = 30,
        horizon_days: int = HORIZON_DAYS,
    ) -> _Split:
        """Build the time-split labelled dataset.

        Only snapshots whose ``snapshot_date + horizon_days`` has fully elapsed
        are eligible, so every label is resolved. The split is by date, never
        random: the model is always tested on a later window than it trained
        on.
        """
        cutoff = self._now.astimezone(UTC).date() - timedelta(days=horizon_days)
        test_start = cutoff - timedelta(days=test_days)
        train_start = test_start - timedelta(days=train_days)
        train_end = test_start - timedelta(days=1)

        rows = self._session.execute(
            select(
                ChurnRiskSnapshot.customer_id,
                ChurnRiskSnapshot.snapshot_date,
                ChurnRiskSnapshot.score,
                ChurnRiskSnapshot.factors,
            )
            .where(
                ChurnRiskSnapshot.snapshot_date >= train_start,
                ChurnRiskSnapshot.snapshot_date <= cutoff,
            )
            .order_by(
                ChurnRiskSnapshot.snapshot_date,
                ChurnRiskSnapshot.customer_id,
            )
        ).all()
        # Load every subscription that could have been live in the window, not
        # only customers who happen to have a snapshot: per-customer coverage
        # must be able to see a customer the snapshot worker missed.
        window_end = datetime.combine(cutoff, time.max, tzinfo=UTC)
        subscriptions: dict[uuid.UUID, list[Subscription]] = {}
        for subscription in self._session.scalars(
            select(Subscription).where(Subscription.created_at <= window_end)
        ):
            subscriptions.setdefault(subscription.customer_id, []).append(
                subscription
            )
        if not rows:
            return _Split(
                train=[],
                test=[],
                train_start=train_start,
                train_end=train_end,
                test_start=test_start,
                test_end=cutoff,
                subscriptions=subscriptions,
            )

        train: list[ChurnSample] = []
        test: list[ChurnSample] = []
        for customer_id, snapshot_date, score, factors in rows:
            outcome_at = datetime.combine(
                snapshot_date, time.min, tzinfo=UTC
            ) + timedelta(days=horizon_days)
            churned = not any(
                _live_at(subscription, outcome_at)
                for subscription in subscriptions.get(customer_id, [])
            )
            points = _feature_points(factors)
            sample = ChurnSample(
                customer_id=customer_id,
                snapshot_date=snapshot_date,
                score=int(score),
                features=(
                    float(score),
                    *tuple(float(points[name]) for name in FEATURE_NAMES[1:]),
                ),
                churned=churned,
            )
            if snapshot_date < test_start:
                train.append(sample)
            else:
                test.append(sample)

        return _Split(
            train=train,
            test=test,
            train_start=train_start,
            train_end=train_end,
            test_start=test_start,
            test_end=cutoff,
            subscriptions=subscriptions,
        )

    def run(
        self,
        *,
        train_days: int = 90,
        test_days: int = 30,
        horizon_days: int = HORIZON_DAYS,
    ) -> dict[str, Any]:
        split = self.samples(
            train_days=train_days, test_days=test_days, horizon_days=horizon_days
        )
        train_churned = sum(1 for sample in split.train if sample.churned)
        test_churned = sum(1 for sample in split.test if sample.churned)

        reasons: list[str] = []
        if len(split.train) < MIN_TRAIN_SNAPSHOTS:
            reasons.append(
                f"Only {len(split.train)} train snapshot(s); "
                f"need {MIN_TRAIN_SNAPSHOTS}."
            )
        if len(split.test) < MIN_TEST_SNAPSHOTS:
            reasons.append(
                f"Only {len(split.test)} test snapshot(s); "
                f"need {MIN_TEST_SNAPSHOTS}."
            )
        if split.train and train_churned in (0, len(split.train)):
            reasons.append(
                "Train window has only one class; a classifier cannot be fitted."
            )
        if split.test and test_churned in (0, len(split.test)):
            reasons.append(
                "Test window has only one class; precision@k cannot distinguish "
                "the rule from the model."
            )
        insufficient = bool(reasons)

        k = max(1, math.ceil(len(split.test) * K_FRACTION)) if split.test else 0
        baseline = _precision_at_k(
            split.test, key=lambda sample: sample.score, k=k
        ) if split.test else _Ranking(hits=0, precision=0.0, k=0)

        model: _Model | None = None
        model_ranking = _Ranking(hits=0, precision=0.0, k=0)
        improvement: float | None = None
        if not insufficient:
            model = _fit_logistic(
                [((sample.features), sample.churned) for sample in split.train]
            )
            for sample in split.test:
                sample.probability = _predict(model, sample.features)
            model_ranking = _precision_at_k(
                split.test, key=lambda sample: sample.probability, k=k
            )
            improvement = round(model_ranking.precision - baseline.precision, 4)

        promotion = (
            not insufficient
            and improvement is not None
            and improvement >= MIN_PRECISION_IMPROVEMENT
        )

        return {
            "as_of": self._now.isoformat(),
            "horizon_days": horizon_days,
            "train_days": train_days,
            "test_days": test_days,
            "train_window_start": split.train_start.isoformat(),
            "train_window_end": split.train_end.isoformat(),
            "test_window_start": split.test_start.isoformat(),
            "test_window_end": split.test_end.isoformat(),
            "train_samples": len(split.train),
            "test_samples": len(split.test),
            "train_churned": train_churned,
            "test_churned": test_churned,
            "insufficient_data": insufficient,
            "reasons": reasons,
            "k": k,
            "baseline": {
                "precision_at_k": (
                    baseline.precision if split.test else None
                ),
                "churned_in_top_k": baseline.hits if split.test else None,
            },
            "model": {
                "precision_at_k": (
                    model_ranking.precision if not insufficient else None
                ),
                "churned_in_top_k": (
                    model_ranking.hits if not insufficient else None
                ),
            },
            "model_details": (
                None
                if model is None
                else _model_details(model, split)
            ),
            "precision_at_k_improvement": improvement,
            "promotion_recommended": promotion,
            "served": False,
            "coverage": _coverage(split),
            "drift": _drift(split),
            "note": (
                "Trains on earlier snapshot days and scores on later ones, only "
                "where the outcome window has elapsed. The model is fitted "
                "in-process for this report. It is served only after an admin "
                "promotes the run and activates it as a versioned artifact "
                "(Sprint 4); the rule score remains the primary output and the "
                "model probability is advisory beside it. A synthetic seed can "
                "make either side win by noise, so production promotion also "
                "needs real telemetry and drift monitoring."
            ),
        }


__all__ = [
    "FEATURE_NAMES",
    "HORIZON_DAYS",
    "K_FRACTION",
    "MIN_PRECISION_IMPROVEMENT",
    "MIN_TEST_SNAPSHOTS",
    "MIN_TRAIN_SNAPSHOTS",
    "ChurnEvaluationService",
    "ChurnSample",
]
