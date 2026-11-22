"""Discount business logic: validation, redemption rules, amount computation.

Amount helpers are pure so the quote and invoice layers share one
implementation (integer math only).
"""

from __future__ import annotations

import uuid
from datetime import datetime

from app.core.clock import utcnow
from app.core.errors import ConflictError, NotFoundError, ValidationError
from app.core.money import round_half_up
from app.models.discounts import Discount, DiscountDuration, DiscountType
from app.models.user import User, UserRole
from app.repositories.discount_repository import DiscountRepository


def compute_discount_minor(
    discount: Discount, *, subtotal_minor: int, has_prior_invoice: bool
) -> int:
    """Return the discount amount for one invoice line.

    ``once`` duration discounts stop applying once a prior invoice exists.
    Fixed discounts never exceed the subtotal (total can't go negative).
    """
    if discount.duration == DiscountDuration.once and has_prior_invoice:
        return 0
    if discount.type == DiscountType.percent:
        return round_half_up(subtotal_minor, discount.value)
    return min(discount.value, subtotal_minor)


class DiscountService:
    def __init__(self, session) -> None:
        self._repo = DiscountRepository(session)
        self._session = session

    def _validate(
        self,
        *,
        code: str,
        type: DiscountType,
        value: int,
        currency: str | None,
    ) -> str:
        normalized = code.strip().upper()
        if len(normalized) < 3 or len(normalized) > 40:
            raise ValidationError(
                "Discount code must be 3-40 characters.",
                details={"field": "code"},
            )
        if type == DiscountType.percent and not (0 < value <= 10_000):
            raise ValidationError(
                "Percent discount must be between 0.01% and 100% (basis points).",
                details={"field": "value"},
            )
        if type == DiscountType.fixed and value <= 0:
            raise ValidationError(
                "Fixed discount must be a positive amount in minor units.",
                details={"field": "value"},
            )
        if type == DiscountType.fixed:
            from app.core.money import is_valid_currency

            if currency is None or not is_valid_currency(currency):
                raise ValidationError(
                    "Fixed discounts require a supported currency.",
                    details={"field": "currency"},
                )
        return normalized

    def create(
        self,
        *,
        actor: User,
        code: str,
        name: str,
        type: DiscountType,
        value: int,
        currency: str | None,
        duration: DiscountDuration,
        max_redemptions: int | None,
        expires_at: datetime | None,
    ) -> Discount:
        if actor.role != UserRole.admin:
            raise ValidationError("Only admins can manage discounts.")
        normalized = self._validate(code=code, type=type, value=value, currency=currency)
        if self._repo.get_by_code(normalized) is not None:
            raise ConflictError(f"Discount code {normalized!r} already exists.")
        return self._repo.create(
            code=normalized,
            name=name,
            type=type,
            value=value,
            currency=currency.upper() if currency else None,
            duration=duration,
            max_redemptions=max_redemptions,
            expires_at=expires_at,
        )

    def get(self, discount_id: uuid.UUID) -> Discount:
        discount = self._repo.get(discount_id)
        if discount is None:
            raise NotFoundError("Discount not found.")
        return discount

    def list(self) -> list[Discount]:
        return self._repo.list()

    def update(self, discount_id: uuid.UUID, *, actor: User, **fields: object) -> Discount:
        if actor.role != UserRole.admin:
            raise ValidationError("Only admins can manage discounts.")
        discount = self.get(discount_id)
        is_active = fields.pop("is_active", None)
        if is_active is not None:
            discount.is_active = bool(is_active)
        # code/type/value/currency are immutable once redemptions may exist.
        return discount

    def redeemable(self, discount: Discount, *, currency: str | None = None) -> None:
        """Raise unless the discount can be applied to a new subscription."""
        if not discount.is_active:
            raise ValidationError(
                "This discount is no longer active.",
                details={"field": "discount_id"},
            )
        now = utcnow()
        if discount.expires_at is not None and discount.expires_at <= now:
            raise ValidationError(
                "This discount has expired.",
                details={"field": "discount_id"},
            )
        if (
            discount.max_redemptions is not None
            and discount.times_redeemed >= discount.max_redemptions
        ):
            raise ValidationError(
                "This discount has reached its redemption limit.",
                details={"field": "discount_id"},
            )
        if (
            currency is not None
            and discount.type == DiscountType.fixed
            and discount.currency != currency
        ):
            raise ValidationError(
                f"Discount is denominated in {discount.currency}, not {currency}.",
                details={"field": "discount_id"},
            )

    def record_redemption(self, discount: Discount) -> None:
        discount.times_redeemed += 1
