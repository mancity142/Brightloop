"""Gateway webhook routes.

Two authenticators, one per gateway family (DECISIONS-027):

- ``mock`` (and any custom gateway): HMAC-SHA256 hex of the raw body in
  ``X-Signature``, computed with ``PAYMENT_WEBHOOK_SECRET``.
- ``razorpay``: HMAC-SHA256 hex of the raw body in
  ``X-Razorpay-Signature``, computed with ``RAZORPAY_WEBHOOK_SECRET``;
  the Razorpay event envelope is normalized before processing.
- ``stripe``: Stripe's signed header (``t=<ts>,v1=<hex>``, HMAC-SHA256 of
  ``"<t>.<body>"`` with a timestamp tolerance) in ``Stripe-Signature``,
  computed with ``STRIPE_WEBHOOK_SECRET``; the event envelope is
  normalized before processing.

No session auth: the signature is the authenticator.
"""

from __future__ import annotations

from typing import Annotated

import structlog
from fastapi import APIRouter, Depends, Header, Request
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.errors import ValidationError
from app.models.payments import Payment
from app.schemas.payments import PaymentOut, WebhookPayload
from app.services.gateways import (
    parse_razorpay_webhook,
    parse_stripe_webhook,
    verify_razorpay_signature,
    verify_stripe_signature,
)
from app.services.payment_service import PaymentService

logger = structlog.get_logger(__name__)

router = APIRouter(prefix="/webhooks", tags=["webhooks"])


@router.post("/{gateway_name}", response_model=PaymentOut)
async def receive_webhook(
    gateway_name: str,
    request: Request,
    session: Annotated[Session, Depends(get_db)],
    x_signature: Annotated[str | None, Header(alias="X-Signature")] = None,
    x_razorpay_signature: Annotated[str | None, Header(alias="X-Razorpay-Signature")] = None,
    stripe_signature: Annotated[str | None, Header(alias="Stripe-Signature")] = None,
) -> Payment:
    body = await request.body()
    if gateway_name == "razorpay":
        if not x_razorpay_signature:
            raise ValidationError(
                "Missing X-Razorpay-Signature header.",
                details={"field": "X-Razorpay-Signature"},
            )
        verify_razorpay_signature(body, x_razorpay_signature)
        ref, amount_minor, status = parse_razorpay_webhook(body)
    elif gateway_name == "stripe":
        if not stripe_signature:
            raise ValidationError(
                "Missing Stripe-Signature header.",
                details={"field": "Stripe-Signature"},
            )
        verify_stripe_signature(body, stripe_signature)
        ref, amount_minor, status = parse_stripe_webhook(body)
    else:
        if not x_signature:
            raise ValidationError(
                "Missing X-Signature header.", details={"field": "X-Signature"}
            )
        service = PaymentService(session)
        service.verify_webhook_signature(body=body, signature=x_signature)
        payload = WebhookPayload.model_validate_json(body)
        ref, amount_minor, status = (
            payload.gateway_payment_id,
            payload.amount_minor,
            payload.status,
        )
    service = PaymentService(session)
    payment = service.process_webhook(
        gateway_name=gateway_name,
        gateway_payment_id=ref,
        amount_minor=amount_minor,
        status=status,
    )
    logger.info(
        "webhook_processed",
        gateway=gateway_name,
        gateway_payment_id=ref,
        payment_status=payment.status.value,
    )
    return payment
