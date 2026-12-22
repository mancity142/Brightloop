"""Small numeric helpers shared by model evaluation and monitoring."""

from __future__ import annotations

import bisect
import math


def roc_auc(labels: list[bool], scores: list[float]) -> float | None:
    """Rank-based ROC AUC with average ranks for ties (Mann-Whitney U)."""
    if len(labels) != len(scores) or not labels:
        return None
    positives = sum(1 for label in labels if label)
    negatives = len(labels) - positives
    if positives == 0 or negatives == 0:
        return None
    ranked = sorted(zip(scores, labels, strict=True), key=lambda item: item[0])
    rank_sum = 0.0
    index = 0
    while index < len(ranked):
        end = index
        while end + 1 < len(ranked) and ranked[end + 1][0] == ranked[index][0]:
            end += 1
        average_rank = (index + end) / 2.0 + 1.0  # ranks are 1-based
        positives_in_tie = sum(1 for j in range(index, end + 1) if ranked[j][1])
        rank_sum += average_rank * positives_in_tie
        index = end + 1
    auc = (rank_sum - positives * (positives + 1) / 2.0) / (positives * negatives)
    return round(auc, 6)


def brier_score(labels: list[bool], probabilities: list[float]) -> float | None:
    """Mean squared error of predicted probabilities against 0/1 outcomes."""
    if len(labels) != len(probabilities) or not labels:
        return None
    return round(
        sum((probability - (1.0 if label else 0.0)) ** 2
            for label, probability in zip(labels, probabilities, strict=True))
        / len(labels),
        6,
    )


def quantile_edges(values: list[float], bins: int = 5) -> list[float]:
    """Interior cut points for equal-frequency bins (deduplicated, sorted)."""
    if bins < 2 or len(values) < bins:
        return []
    ordered = sorted(values)
    edges: list[float] = []
    for step in range(1, bins):
        position = round(step * len(ordered) / bins)
        position = min(max(position, 0), len(ordered) - 1)
        edges.append(float(ordered[position]))
    return sorted(set(edges))


def bin_index(value: float, edges: list[float]) -> int:
    return bisect.bisect_right(edges, value)


def psi(
    reference: list[float], current: list[float], edges: list[float]
) -> float | None:
    """Population Stability Index over fixed reference bins.

    Empty reference bins are skipped: an unexpected value in a bin the model
    never saw during training is reported separately as ``unseen_share`` by
    the caller rather than divided by zero here.
    """
    if not reference or not current:
        return None
    width = len(edges) + 1
    ref_counts = [0] * width
    cur_counts = [0] * width
    for value in reference:
        ref_counts[bin_index(value, edges)] += 1
    for value in current:
        cur_counts[bin_index(value, edges)] += 1
    ref_total = len(reference)
    cur_total = len(current)
    epsilon = 1e-6
    total = 0.0
    for ref_count, cur_count in zip(ref_counts, cur_counts, strict=True):
        ref_share = ref_count / ref_total
        cur_share = cur_count / cur_total
        if ref_share <= 0.0:
            continue
        safe_current = max(cur_share, epsilon)
        total += (safe_current - ref_share) * math.log(safe_current / ref_share)
    return round(total, 6)


def psi_shares(reference: list[float], current: list[float]) -> float | None:
    """PSI from two already-binned share vectors of equal length."""
    if len(reference) != len(current) or not reference:
        return None
    epsilon = 1e-6
    total = 0.0
    for ref_share, cur_share in zip(reference, current, strict=True):
        if ref_share <= 0.0:
            continue
        safe_current = max(cur_share, epsilon)
        total += (safe_current - ref_share) * math.log(safe_current / ref_share)
    return round(total, 6)


__all__ = [
    "bin_index",
    "brier_score",
    "psi",
    "psi_shares",
    "quantile_edges",
    "roc_auc",
]
