"""Payment gateway abstraction.

Only the ``mock`` gateway is functional in this phase; the Razorpay/Stripe
adapters exist with the same interface and fail loudly until keys are
configured (never silently pretend to charge).
"""

from __future__ import annotations

from typing import Protocol

from app.core.errors import ValidationError
from app.models.invoices import Invoice


class PaymentIntent(Protocol):
    gateway_payment_id: str
    checkout_url: str | None


class MockPaymentIntent:
    def __init__(self, gateway_payment_id: str, checkout_url: str | None) -> None:
        self.gateway_payment_id = gateway_payment_id
        self.checkout_url = checkout_url


class PaymentGateway(Protocol):
    name: str

    def create_intent(self, invoice: Invoice, *, amount_minor: int) -> MockPaymentIntent: ...


class MockGateway:
    """Deterministic test gateway: intents are created, captures arrive via
    the mock webhook (``POST /webhooks/mock``) or auto-succeed in tests."""

    name = "mock"

    def create_intent(self, invoice: Invoice, *, amount_minor: int) -> MockPaymentIntent:
        from secrets import token_hex

        return MockPaymentIntent(
            gateway_payment_id=f"mockpay_{token_hex(12)}",
            checkout_url=f"/mock-checkout/{invoice.number}",
        )


class RazorpayGateway:
    name = "razorpay"

    def create_intent(self, invoice: Invoice, *, amount_minor: int) -> MockPaymentIntent:
        raise ValidationError(
            "Razorpay gateway is not configured (missing RAZORPAY_KEY_ID/SECRET)."
        )


class StripeGateway:
    name = "stripe"

    def create_intent(self, invoice: Invoice, *, amount_minor: int) -> MockPaymentIntent:
        raise ValidationError(
            "Stripe gateway is not configured (missing STRIPE_SECRET_KEY)."
        )


_GATEWAYS: dict[str, PaymentGateway] = {
    "mock": MockGateway(),
    "razorpay": RazorpayGateway(),
    "stripe": StripeGateway(),
}

MANUAL_GATEWAY = "manual"


def get_gateway(name: str) -> PaymentGateway:
    gateway = _GATEWAYS.get(name)
    if gateway is None:
        raise ValidationError(
            f"Unknown gateway {name!r}.", details={"field": "gateway"}
        )
    return gateway
