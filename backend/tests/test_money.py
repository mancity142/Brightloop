"""Phase 2 tests: integer money helpers."""

from __future__ import annotations

import pytest

from app.core.money import apply_tax, format_amount, is_valid_currency, round_half_up


def test_round_half_up_rounds_fives_up() -> None:
    # value * bp / 10000: 0.5 -> 1, 1.5 -> 2, 2.5 -> 3 (half-up, never banker's)
    assert round_half_up(500, 10) == 1       # 0.5
    assert round_half_up(1500, 10) == 2      # 1.5
    assert round_half_up(2500, 10) == 3      # 2.5
    assert round_half_up(4999, 1000) == 500  # 499.9 -> 500
    assert round_half_up(4994, 1000) == 499  # 499.4 -> 499


def test_apply_tax_18_percent_gst() -> None:
    tax, gross = apply_tax(100_00, 1800)  # INR 100.00 at 18%
    assert tax == 18_00
    assert gross == 118_00


def test_apply_tax_uses_half_up() -> None:
    # 999 * 0.18 = 179.82 -> 180 (exact)
    tax, _ = apply_tax(999, 1800)
    assert tax == 180
    # Force a half case: 25 * 0.1 (10bp) = 2.5 -> 3
    assert apply_tax(25, 1000)[0] == 3


def test_money_rejects_negative_input() -> None:
    with pytest.raises(ValueError):
        round_half_up(-1, 1800)


def test_supported_currency_validation() -> None:
    assert is_valid_currency("INR")
    assert is_valid_currency("USD")
    assert not is_valid_currency("inr")      # lowercase rejected
    assert not is_valid_currency("USDX")     # not alpha-3
    assert not is_valid_currency("XXX")      # alpha-3 but unsupported


def test_format_amount_display_only() -> None:
    assert format_amount(123456, "INR") == "1,234.56 INR"
    assert format_amount(5, "USD") == "0.05 USD"
    assert format_amount(-250, "USD") == "-2.50 USD"
