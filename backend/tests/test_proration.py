"""Proration helper: integer-only, half-up, bounded (DECISIONS-051)."""

from __future__ import annotations

import pytest

from app.core.proration import period_fraction, prorate_minor


def test_prorate_half_up() -> None:
    assert prorate_minor(1_000, remaining_seconds=1, period_seconds=2) == 500
    assert prorate_minor(3, remaining_seconds=1, period_seconds=2) == 2  # 1.5 -> 2
    assert prorate_minor(1, remaining_seconds=1, period_seconds=3) == 0  # 0.33 -> 0
    assert prorate_minor(2, remaining_seconds=1, period_seconds=3) == 1  # 0.66 -> 1


def test_prorate_full_and_expired_periods() -> None:
    assert prorate_minor(999_00, remaining_seconds=30, period_seconds=30) == 999_00
    assert prorate_minor(999_00, remaining_seconds=0, period_seconds=30) == 0
    # Clock skew beyond the end can never charge more than the full period.
    assert prorate_minor(999_00, remaining_seconds=90, period_seconds=30) == 999_00
    # Negative remaining (period already over) is treated as zero.
    assert prorate_minor(999_00, remaining_seconds=-5, period_seconds=30) == 0


def test_prorate_rejects_invalid_inputs() -> None:
    with pytest.raises(ValueError):
        prorate_minor(-1, remaining_seconds=1, period_seconds=2)
    with pytest.raises(ValueError):
        prorate_minor(100, remaining_seconds=1, period_seconds=0)


def test_period_fraction_basis_points() -> None:
    assert period_fraction(remaining_seconds=1, period_seconds=2) == 5_000
    assert period_fraction(remaining_seconds=1, period_seconds=3) == 3_333
    assert period_fraction(remaining_seconds=0, period_seconds=3) == 0
    assert period_fraction(remaining_seconds=9, period_seconds=3) == 10_000
