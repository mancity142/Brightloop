"""Pre-invoice statistical anomaly detection (Phase 62).

Three checks run against committed rows only and are deliberately
deterministic: no black-box model, no invented baseline. Every flag states
what was observed, what the recent history expected, and the rule that fired.

1. ``invoice_spike`` - a currency-day whose invoiced total exceeds the mean
   of the last 30 active days by more than three population standard
   deviations. Fewer than five active days is not enough history to judge.
2. ``duplicate_charge`` - two or more succeeded payments for the *same*
   invoice and *same* amount inside the window. Legitimate split payments
   have different amounts; identical captures are the signature of a
   double-submit or a webhook replay that bypassed the unique reference.
3. ``refund_velocity`` / ``refund_ratio`` - a currency-day of refunds more
   than three standard deviations above the window's mean, or refunds worth
   more than half of everything collected in the window.

The service is read-only. It is exposed through the admin API and through
Prometheus gauges, and it is safe to call on every metrics scrape (30-day
window, aggregate queries only).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

import numpy as np
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.clock import utcnow
from app.models.invoices import Invoice, InvoiceStatus
from app.models.payments import Payment, PaymentStatus, Refund

LOOKBACK_DAYS = 30
MIN_HISTORY_DAYS = 5
Z_THRESHOLD = 3.0
DUPLICATE_MIN_COUNT = 2
REFUND_RATIO_THRESHOLD = 0.5

SEVERITY_ORDER = {"high": 0, "medium": 1, "low": 2}


@dataclass(frozen=True)
class AnomalyFlag:
    """One actionable finding, with the evidence that produced it."""

    kind: str
    severity: str
    subject: str
    observed: float
    expected: float
    detail: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "severity": self.severity,
            "subject": self.subject,
            "observed": round(self.observed, 2),
            "expected": round(self.expected, 2),
            "detail": self.detail,
        }


def zscore_outliers(
    values: list[float], *, threshold: float = Z_THRESHOLD
) -> list[tuple[int, float, float, float]]:
    """Return ``(index, value, mean, z)`` for values at/above ``threshold``.

    Populated (non-zero) days only: zero-filling would make every ordinary
    billing day look like a spike. Population standard deviation is used so
    a single outlier cannot inflate the baseline out of reach.
    """
    if len(values) < MIN_HISTORY_DAYS:
        return []
    array = np.asarray(values, dtype=float)
    mean = float(array.mean())
    std = float(array.std())
    if std == 0.0:
        return []
    found: list[tuple[int, float, float, float]] = []
    for index, value in enumerate(values):
        z = (float(value) - mean) / std
        if z >= threshold:
            found.append((index, float(value), mean, z))
    return found


class AnomalyService:
    def __init__(self, session: Session, *, now: datetime | None = None) -> None:
        self._session = session
        self._now = now or utcnow()

    def detect(self) -> dict[str, Any]:
        since = self._now - timedelta(days=LOOKBACK_DAYS)
        flags = [
            *self._invoice_spikes(since),
            *self._duplicate_charges(since),
            *self._refund_velocity(since),
        ]
        flags.sort(key=lambda flag: (SEVERITY_ORDER.get(flag.severity, 9), flag.kind))
        counts: dict[str, int] = {}
        for flag in flags:
            counts[flag.kind] = counts.get(flag.kind, 0) + 1
        return {
            "as_of": self._now.isoformat(),
            "lookback_days": LOOKBACK_DAYS,
            "flags": [flag.as_dict() for flag in flags],
            "counts": counts,
            "total": len(flags),
        }

    # -- checks ------------------------------------------------------------

    def _invoice_spikes(self, since: datetime) -> list[AnomalyFlag]:
        day = func.date(Invoice.issued_at)
        rows = self._session.execute(
            select(Invoice.currency, day, func.sum(Invoice.total_minor))
            .where(
                Invoice.issued_at >= since,
                Invoice.status != InvoiceStatus.void,
            )
            .group_by(Invoice.currency, day)
            .order_by(day)
        ).all()

        per_currency: dict[str, list[tuple[date, float]]] = {}
        for currency, on_day, total in rows:
            per_currency.setdefault(currency, []).append((on_day, float(total or 0)))

        flags: list[AnomalyFlag] = []
        for currency, series in per_currency.items():
            points = [value for _, value in series]
            for index, value, mean, z in zscore_outliers(points):
                on_day, _ = series[index]
                flags.append(
                    AnomalyFlag(
                        kind="invoice_spike",
                        severity="high" if z >= 5 else "medium",
                        subject=f"{currency} {on_day.isoformat()}",
                        observed=value,
                        expected=mean,
                        detail=(
                            f"Invoiced {value:.0f} {currency} on {on_day.isoformat()}, "
                            f"{z:.1f} standard deviations above the "
                            f"{LOOKBACK_DAYS}-day mean of {mean:.0f}."
                        ),
                    )
                )
        return flags

    def _duplicate_charges(self, since: datetime) -> list[AnomalyFlag]:
        rows = self._session.execute(
            select(
                Payment.invoice_id,
                Payment.amount_minor,
                Payment.currency,
                func.count(),
            )
            .where(
                Payment.status == PaymentStatus.succeeded,
                Payment.created_at >= since,
            )
            .group_by(Payment.invoice_id, Payment.amount_minor, Payment.currency)
            .having(func.count() >= DUPLICATE_MIN_COUNT)
        ).all()

        flags: list[AnomalyFlag] = []
        for invoice_id, amount, currency, count in rows:
            flags.append(
                AnomalyFlag(
                    kind="duplicate_charge",
                    severity="high" if count >= 3 else "medium",
                    subject=str(uuid.UUID(str(invoice_id))),
                    observed=float(count),
                    expected=1.0,
                    detail=(
                        f"{count} identical succeeded payments of {amount} {currency} "
                        "on the same invoice - check for a double submit or a "
                        "replayed webhook."
                    ),
                )
            )
        return flags

    def _refund_velocity(self, since: datetime) -> list[AnomalyFlag]:
        day = func.date(Refund.created_at)
        rows = self._session.execute(
            select(Refund.currency, day, func.sum(Refund.amount_minor))
            .where(Refund.created_at >= since)
            .group_by(Refund.currency, day)
            .order_by(day)
        ).all()

        per_currency: dict[str, list[tuple[date, float]]] = {}
        for currency, on_day, total in rows:
            per_currency.setdefault(currency, []).append((on_day, float(total or 0)))

        flags: list[AnomalyFlag] = []
        for currency, series in per_currency.items():
            points = [value for _, value in series]
            for index, value, mean, z in zscore_outliers(points):
                on_day, _ = series[index]
                flags.append(
                    AnomalyFlag(
                        kind="refund_velocity",
                        severity="high" if z >= 5 else "medium",
                        subject=f"{currency} {on_day.isoformat()}",
                        observed=value,
                        expected=mean,
                        detail=(
                            f"Refunded {value:.0f} {currency} on {on_day.isoformat()}, "
                            f"{z:.1f} standard deviations above the "
                            f"{LOOKBACK_DAYS}-day mean of {mean:.0f}."
                        ),
                    )
                )

        flags.extend(self._refund_ratio(since))
        return flags

    def _refund_ratio(self, since: datetime) -> list[AnomalyFlag]:
        collected_rows = dict(
            self._session.execute(
                select(Payment.currency, func.sum(Payment.amount_minor))
                .where(
                    Payment.status.in_(
                        (PaymentStatus.succeeded, PaymentStatus.refunded)
                    ),
                    Payment.created_at >= since,
                )
                .group_by(Payment.currency)
            ).all()
        )
        refunded_rows = dict(
            self._session.execute(
                select(Refund.currency, func.sum(Refund.amount_minor))
                .where(Refund.created_at >= since)
                .group_by(Refund.currency)
            ).all()
        )

        flags: list[AnomalyFlag] = []
        for currency, refunded in refunded_rows.items():
            collected = float(collected_rows.get(currency) or 0)
            refunded_total = float(refunded or 0)
            if collected <= 0:
                continue
            ratio = refunded_total / collected
            if ratio > REFUND_RATIO_THRESHOLD:
                flags.append(
                    AnomalyFlag(
                        kind="refund_ratio",
                        severity="high",
                        subject=currency,
                        observed=round(ratio, 4),
                        expected=REFUND_RATIO_THRESHOLD,
                        detail=(
                            f"Refunds of {refunded_total:.0f} {currency} are "
                            f"{ratio:.0%} of the {collected:.0f} collected in the "
                            f"last {LOOKBACK_DAYS} days."
                        ),
                    )
                )
        return flags
