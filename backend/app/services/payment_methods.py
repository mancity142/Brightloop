"""Saved payment methods (Sprint 3 Workstream 1).

The platform stores only gateway tokens. Attaching a method assumes the
customer has completed the gateway's hosted/client-side flow and returns the
opaque token (Stripe ``pm_...``, Razorpay token id). This service refuses
anything that looks like a raw card number so a client bug or a malicious
caller cannot turn the table into a PAN store (PCI-DSS).
"""

from __future__ import annotations

import re
import uuid

from sqlalchemy import select

from app.core.errors import NotFoundError, PermissionDeniedError, ValidationError
from app.models.payments import (
    PaymentMethod,
    SavedPaymentMethodStatus,
)
from app.models.user import User, UserRole

_TOKEN_MAX = 255
_PAN_LIKE = re.compile(r"^\d{12,19}$")
# Gateway token prefixes we accept. A gateway may add new prefixes later; the
# PAN guard above is the security boundary, this list is documentation.
_KNOWN_GATEWAYS = frozenset({"mock", "chaos", "razorpay", "stripe"})

_REMOVED = SavedPaymentMethodStatus.removed
_ACTIVE = SavedPaymentMethodStatus.active


def _assert_token_safe(gateway_method_id: str) -> str:
    token = gateway_method_id.strip()
    if not token or len(token) > _TOKEN_MAX:
        raise ValidationError(
            "gateway_method_id must be 1-255 characters.",
            details={"field": "gateway_method_id"},
        )
    if _PAN_LIKE.match(token):
        raise ValidationError(
            "gateway_method_id looks like a raw card number. Send the gateway "
            "token instead; raw card data is never accepted.",
            details={"field": "gateway_method_id"},
        )
    return token


def _clean_last4(last4: str | None) -> str | None:
    if last4 is None:
        return None
    value = last4.strip()
    if not value:
        return None
    if not re.fullmatch(r"\d{4}", value):
        raise ValidationError(
            "last4 must be exactly four digits.",
            details={"field": "last4"},
        )
    return value


def _clean_expiry(exp_month: int | None, exp_year: int | None) -> tuple[int | None, int | None]:
    if exp_month is None and exp_year is None:
        return None, None
    if exp_month is None or exp_year is None:
        raise ValidationError(
            "exp_month and exp_year must be provided together.",
            details={"field": "exp_month"},
        )
    if not 1 <= exp_month <= 12:
        raise ValidationError(
            "exp_month must be between 1 and 12.", details={"field": "exp_month"}
        )
    if not 2000 <= exp_year <= 2100:
        raise ValidationError(
            "exp_year is out of range.", details={"field": "exp_year"}
        )
    return exp_month, exp_year


class PaymentMethodService:
    def __init__(self, session) -> None:
        self._session = session

    # -- Lookup / authorization ---------------------------------------------

    def _authorize(self, method: PaymentMethod, *, actor: User) -> None:
        if actor.role == UserRole.customer and method.customer_id != actor.id:
            raise PermissionDeniedError("This payment method belongs to another customer.")

    def get(self, method_id: uuid.UUID, *, actor: User) -> PaymentMethod:
        method = self._session.get(PaymentMethod, method_id)
        if method is None:
            raise NotFoundError("Payment method not found.")
        self._authorize(method, actor=actor)
        return method

    def list_methods(
        self,
        *,
        actor: User,
        customer_id: uuid.UUID | None = None,
        include_removed: bool = False,
    ) -> list[PaymentMethod]:
        if actor.role == UserRole.customer:
            customer_id = actor.id
        stmt = select(PaymentMethod).order_by(
            PaymentMethod.is_default.desc(), PaymentMethod.created_at.desc()
        )
        if customer_id is not None:
            stmt = stmt.where(PaymentMethod.customer_id == customer_id)
        if not include_removed:
            stmt = stmt.where(PaymentMethod.status == _ACTIVE)
        return list(self._session.scalars(stmt))

    def default_for_customer(
        self, customer_id: uuid.UUID, *, gateway: str | None = None
    ) -> PaymentMethod | None:
        """The default active method, falling back to the newest active one.

        Falling back keeps auto-charge working after a customer removes the
        default without choosing another method. A gateway filter is used by
        the dunning retry path when the invoice was originally collected by a
        specific gateway.
        """
        stmt = select(PaymentMethod).where(
            PaymentMethod.customer_id == customer_id,
            PaymentMethod.status == _ACTIVE,
        )
        if gateway is not None:
            stmt = stmt.where(PaymentMethod.gateway == gateway)
        stmt = stmt.order_by(
            PaymentMethod.is_default.desc(), PaymentMethod.created_at.desc()
        ).limit(1)
        return self._session.scalar(stmt)

    # -- Mutations -----------------------------------------------------------

    def _clear_defaults(self, customer_id: uuid.UUID, *, except_id: uuid.UUID | None) -> None:
        stmt = select(PaymentMethod).where(
            PaymentMethod.customer_id == customer_id,
            PaymentMethod.is_default.is_(True),
        )
        for method in self._session.scalars(stmt):
            if except_id is not None and method.id == except_id:
                continue
            method.is_default = False

    def attach(
        self,
        *,
        actor: User,
        customer_id: uuid.UUID | None,
        gateway: str,
        gateway_method_id: str,
        gateway_customer_id: str | None = None,
        brand: str | None = None,
        last4: str | None = None,
        exp_month: int | None = None,
        exp_year: int | None = None,
        make_default: bool = True,
    ) -> PaymentMethod:
        owner_id = actor.id if actor.role == UserRole.customer else customer_id
        if owner_id is None:
            raise ValidationError(
                "customer_id is required when attaching a method for a customer.",
                details={"field": "customer_id"},
            )
        if actor.role == UserRole.customer and customer_id not in (None, actor.id):
            raise PermissionDeniedError("You cannot attach a method for another customer.")
        gateway_name = gateway.strip().lower()
        if gateway_name not in _KNOWN_GATEWAYS:
            raise ValidationError(
                "Unsupported gateway.", details={"field": "gateway"}
            )
        token = _assert_token_safe(gateway_method_id)
        last4 = _clean_last4(last4)
        exp_month, exp_year = _clean_expiry(exp_month, exp_year)

        existing = self._session.scalar(
            select(PaymentMethod).where(
                PaymentMethod.gateway == gateway_name,
                PaymentMethod.gateway_method_id == token,
            )
        )
        if existing is not None:
            if existing.customer_id != owner_id:
                raise ValidationError(
                    "This gateway token is already attached to another customer.",
                    details={"field": "gateway_method_id"},
                )
            existing.status = _ACTIVE
            existing.brand = brand.strip()[:40] if brand else existing.brand
            existing.last4 = last4 or existing.last4
            existing.exp_month = exp_month or existing.exp_month
            existing.exp_year = exp_year or existing.exp_year
            existing.gateway_customer_id = (
                gateway_customer_id or existing.gateway_customer_id
            )
            if make_default:
                self._clear_defaults(owner_id, except_id=existing.id)
                existing.is_default = True
            return existing

        method = PaymentMethod(
            customer_id=owner_id,
            gateway=gateway_name,
            gateway_customer_id=gateway_customer_id,
            gateway_method_id=token,
            brand=brand.strip()[:40] if brand else None,
            last4=last4,
            exp_month=exp_month,
            exp_year=exp_year,
            status=_ACTIVE,
            is_default=False,
        )
        self._session.add(method)
        self._session.flush()
        if make_default:
            self.set_default(method.id, actor=actor)
        return method

    def set_default(self, method_id: uuid.UUID, *, actor: User) -> PaymentMethod:
        method = self.get(method_id, actor=actor)
        if method.status != _ACTIVE:
            raise ValidationError(
                "A removed payment method cannot be made default.",
                details={"field": "status"},
            )
        self._clear_defaults(method.customer_id, except_id=method.id)
        method.is_default = True
        return method

    def remove(self, method_id: uuid.UUID, *, actor: User) -> PaymentMethod:
        method = self.get(method_id, actor=actor)
        method.status = _REMOVED
        method.is_default = False
        return method


__all__ = ["PaymentMethodService"]
