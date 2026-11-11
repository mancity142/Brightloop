"""Integer minor-unit money helpers (no floats anywhere - DECISIONS-003).

All monetary values are integers in the currency's smallest unit (paise for
INR, cents for USD). Percentages (taxes, discounts) are expressed in basis
points: 18% = 1800. Rounding is always half-up on non-negative values.
"""

from __future__ import annotations

import re

# ISO 4217 alpha-3 codes the platform will accept. Keep the list conservative;
# extend deliberately when a gateway actually supports the currency.
SUPPORTED_CURRENCIES: frozenset[str] = frozenset(
    {
        "AUD", "CAD", "CHF", "EUR", "GBP", "INR", "JPY", "NZD", "SGD", "USD",
        "AED",
    }
)

_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")


def is_valid_currency(code: str) -> bool:
    return bool(_CURRENCY_RE.match(code)) and code in SUPPORTED_CURRENCIES


def round_half_up(value_minor: int, basis_points: int) -> int:
    """Compute ``value_minor * basis_points / 10000`` rounded half-up.

    Pure integer arithmetic: ``(value * bp + 5000) // 10000``. Both arguments
    must be non-negative.
    """
    if value_minor < 0 or basis_points < 0:
        raise ValueError("money values and basis points must be non-negative")
    return (value_minor * basis_points + 5_000) // 10_000


def apply_tax(net_minor: int, basis_points: int) -> tuple[int, int]:
    """Return ``(tax_minor, gross_minor)`` for ``net_minor`` at ``basis_points``."""
    tax_minor = round_half_up(net_minor, basis_points)
    return tax_minor, net_minor + tax_minor


def format_amount(amount_minor: int, currency: str) -> str:
    """Human formatting only (emails/dashboards); never used for math."""
    digits = 0 if currency == "JPY" else 2
    sign = "-" if amount_minor < 0 else ""
    magnitude = abs(amount_minor)
    major, minor = divmod(magnitude, 10**digits)
    return f"{sign}{major:,}.{minor:0{digits}d} {currency}"
