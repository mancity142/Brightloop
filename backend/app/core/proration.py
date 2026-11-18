"""Proration arithmetic: integer-only, half-up (DECISIONS-051).

Proration splits a period charge by the fraction of the period that is
still to run. All amounts are integer minor units; percentages never
appear here, so the helper is a single integer division with explicit
half-up rounding - no floats, no banker's rounding.
"""

from __future__ import annotations


def prorate_minor(
    amount_minor: int,
    *,
    remaining_seconds: int,
    period_seconds: int,
) -> int:
    """Return the part of ``amount_minor`` covering the remaining period.

    ``(amount * remaining + period // 2) // period`` - half-up. The
    remaining window is clamped to ``[0, period]`` so clock skew can
    never produce a charge larger than the full period.
    """
    if amount_minor < 0:
        raise ValueError("amount_minor must be non-negative")
    if period_seconds <= 0:
        raise ValueError("period_seconds must be positive")
    remaining = max(0, min(remaining_seconds, period_seconds))
    return (amount_minor * remaining + period_seconds // 2) // period_seconds


def period_fraction(
    *, remaining_seconds: int, period_seconds: int
) -> int:
    """Remaining fraction in basis points (0-10000), half-up, for display."""
    if period_seconds <= 0:
        raise ValueError("period_seconds must be positive")
    remaining = max(0, min(remaining_seconds, period_seconds))
    return (remaining * 10_000 + period_seconds // 2) // period_seconds
