"""Churn-risk baseline: logistic regression on exported features.

Trains on ``data/features.csv`` (produced by ``export_features.py``) and
prints only *measured* metrics. The model is saved under ``models/`` and a
machine-readable summary under ``data/metrics.json``. This is a baseline to
prove the pipeline, not a production model.

Usage::

    uv run train_churn.py
"""

from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

from sklearn.linear_model import LogisticRegression
from sklearn.metrics import (
    accuracy_score,
    confusion_matrix,
    precision_recall_fscore_support,
    roc_auc_score,
)
from sklearn.model_selection import train_test_split
from sklearn.preprocessing import StandardScaler

DATA_DIR = Path(__file__).parent / "data"

FEATURES = [
    "monthly_amount_minor",
    "quantity",
    "tenure_days",
    "has_discount",
    "invoice_count",
    "paid_invoice_count",
    "open_invoice_count",
    "overdue_open_count",
    "avg_days_to_pay",
    "failed_payment_count",
]
LABEL = "churned"


def main() -> int:
    csv_path = DATA_DIR / "features.csv"
    if not csv_path.exists():
        print("features.csv not found - run export_features.py first.")
        return 1

    with csv_path.open(newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    if not rows:
        print("features.csv is empty.")
        return 1

    X = [[float(row[name]) for name in FEATURES] for row in rows]
    y = [int(row[LABEL]) for row in rows]

    n_churned = sum(y)
    if n_churned == 0 or n_churned == len(y):
        print(
            f"Dataset has only one class ({n_churned} churned of {len(y)}); "
            "a classifier cannot be trained. Seed more canceled/expired "
            "subscriptions or use real data."
        )
        return 1

    X_train, X_test, y_train, y_test = train_test_split(
        X, y, test_size=0.25, random_state=42, stratify=y
    )

    scaler = StandardScaler()
    X_train = scaler.fit_transform(X_train)
    X_test = scaler.transform(X_test)

    model = LogisticRegression(max_iter=1000, class_weight="balanced")
    model.fit(X_train, y_train)
    y_pred = model.predict(X_test)
    y_prob = model.predict_proba(X_test)[:, 1]

    precision, recall, f1, _ = precision_recall_fscore_support(
        y_test, y_pred, average="binary", zero_division=0
    )
    metrics = {
        "n_subscriptions": len(rows),
        "n_churned": n_churned,
        "train_size": len(y_train),
        "test_size": len(y_test),
        "accuracy": round(float(accuracy_score(y_test, y_pred)), 4),
        "churn_precision": round(float(precision), 4),
        "churn_recall": round(float(recall), 4),
        "churn_f1": round(float(f1), 4),
        "roc_auc": round(float(roc_auc_score(y_test, y_prob)), 4),
        "confusion_matrix": confusion_matrix(y_test, y_pred).tolist(),
        "features": FEATURES,
        "coefficients": [round(float(c), 4) for c in model.coef_[0]],
        "honesty_note": (
            "Measured on the synthetic seed dataset; describes the simulator, "
            "not production customers."
        ),
    }

    DATA_DIR.mkdir(exist_ok=True)
    with (DATA_DIR / "metrics.json").open("w", encoding="utf-8") as f:
        json.dump(metrics, f, indent=2)

    print(f"Subscriptions: {metrics['n_subscriptions']} "
          f"(churned: {metrics['n_churned']})")
    print(f"Train/test: {metrics['train_size']}/{metrics['test_size']}")
    print(f"Accuracy:    {metrics['accuracy']}")
    print(f"Precision:   {metrics['churn_precision']} (churn class)")
    print(f"Recall:      {metrics['churn_recall']} (churn class)")
    print(f"F1:          {metrics['churn_f1']} (churn class)")
    print(f"ROC AUC:     {metrics['roc_auc']}")
    print(f"Confusion matrix:\n{metrics['confusion_matrix']}")
    print("Wrote data/metrics.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
