"""Discount business logic: validation, redemption rules, amount computation.

Amount helpers are pure so the quote and invoice layers share one
implementation (integer math only).
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import or_, update

from app.core.clock import utcnow
from app.core.errors import ConflictError, NotFoundError, ValidationError
from app.core.money import round_half_up
from app.models.discounts import Discount, DiscountDuration, DiscountType
from app.models.user import User, UserRole
from app.repositories.discount_repository import DiscountRepository


def discount_applies(discount: Discount, *, now: datetime | None = None) -> bool:
    """Whether a stored discount still reduces a subscription invoice.

    Eligibility is checked at every invoice, not only when the subscription
    is created (Phase 76). A discount that was deactivated or expired stops
    discounting future invoices; an already-issued invoice is immutable and
    is never rewritten.

    Cap equality is deliberately allowed: ``redeemable`` refuses a *new*
    redemption once ``times_redeemed == max_redemptions``, and the existing
    subscription keeps the pricing it was granted at creation. Only an
    over-redeemed row (``>``, e.g. after a manual edit or a past race) is
    treated as exhausted defensively.
    """
    if discount.is_active is False:
        return False
    now = now or utcnow()
    if discount.expires_at is not None and discount.expires_at <= now:
        return False
    redeemed = discount.times_redeemed or 0
    over_cap = (
        discount.max_redemptions is not None
        and redeemed > discount.max_redemptions
    )
    return not over_cap


def compute_discount_minor(
    discount: Discount,
    *,
    subtotal_minor: int,
    has_prior_invoice: bool,
    now: datetime | None = None,
) -> int:
    """Return the discount amount for one invoice line.

    ``once`` duration discounts stop applying once a prior invoice exists.
    Inactive, expired and over-redeemed discounts apply nothing. Fixed
    discounts never exceed the subtotal (total can't go negative).
    """
    if not discount_applies(discount, now=now):
        return 0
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
        """Consume one redemption atomically, or refuse at the cap.

        The pre-check in :meth:`redeemable` is not atomic: two concurrent
        acceptances can both read ``times_redeemed < max_redemptions``. The
        conditional ``UPDATE`` makes the database the arbiter, so the counter
        can never pass the cap even under a race (Phase 76).
        """
        stmt = (
            update(Discount)
            .where(
                Discount.id == discount.id,
                or_(
                    Discount.max_redemptions.is_(None),
                    Discount.times_redeemed < Discount.max_redemptions,
                ),
            )
            .values(times_redeemed=Discount.times_redeemed + 1)
            .returning(Discount.times_redeemed)
            .execution_options(synchronize_session=False)
        )
        redeemed = self._session.scalar(stmt)
        if redeemed is None:
            raise ValidationError(
                "This discount has reached its redemption limit.",
                details={"field": "discount_id"},
            )
        # Keep the in-session ORM object consistent with the atomic write;
        # callers in this transaction may read ``times_redeemed`` again.
        discount.times_redeemed = int(redeemed)
