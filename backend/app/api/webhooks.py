"""Gateway webhook routes.

Two authenticators, one per gateway family (DECISIONS-027):

- ``mock`` (and any custom gateway): HMAC-SHA256 hex of
  ``"<timestamp>.<raw body>"`` in ``X-Signature``, computed with
  ``PAYMENT_WEBHOOK_SECRET``; ``X-Webhook-Timestamp`` is required.
- ``razorpay``: HMAC-SHA256 hex of the raw body in
  ``X-Razorpay-Signature``, computed with ``RAZORPAY_WEBHOOK_SECRET``;
  ``X-Razorpay-Timestamp`` is required and checked against the replay
  window. The Razorpay event envelope is normalized before processing.
- ``stripe``: Stripe's signed header (``t=<ts>,v1=<hex>``, HMAC-SHA256 of
  ``"<t>.<body>"`` with a timestamp tolerance) in ``Stripe-Signature``,
  computed with ``STRIPE_WEBHOOK_SECRET``; the event envelope is
  normalized before processing.

No session auth: the signature is the authenticator. Timestamp headers make
a captured delivery unusable after the configured tolerance (Phase 76);
within the window, idempotency still applies rather than inventing a second
payment.
"""

from __future__ import annotations

from typing import Annotated

import structlog
from fastapi import APIRouter, Depends, Header, Request
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.errors import ConflictError, NotFoundError, ValidationError
from app.core.metrics import increment_counter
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


def _authenticate_and_apply(
    session: Session,
    gateway_name: str,
    body: bytes,
    x_signature: str | None,
    x_webhook_timestamp: str | None,
    x_razorpay_signature: str | None,
    x_razorpay_timestamp: str | None,
    stripe_signature: str | None,
) -> Payment:
    """Verify the gateway's signature, normalize the event, apply it.

    Replays (already-succeeded/refunded payments) return the payment without
    applying anything again; ``process_webhook`` counts those as ``replay``.
    """
    if gateway_name == "razorpay":
        if not x_razorpay_signature:
            raise ValidationError(
                "Missing X-Razorpay-Signature header.",
                details={"field": "X-Razorpay-Signature"},
            )
        if not x_razorpay_timestamp:
            raise ValidationError(
                "Missing X-Razorpay-Timestamp header.",
                details={"field": "X-Razorpay-Timestamp"},
            )
        verify_razorpay_signature(
            body, x_razorpay_signature, timestamp=x_razorpay_timestamp
        )
        ref, amount_minor, status, decline_code, decline_message = (
            parse_razorpay_webhook(body)
        )
    elif gateway_name == "stripe":
        if not stripe_signature:
            raise ValidationError(
                "Missing Stripe-Signature header.",
                details={"field": "Stripe-Signature"},
            )
        verify_stripe_signature(body, stripe_signature)
        ref, amount_minor, status, decline_code, decline_message = (
            parse_stripe_webhook(body)
        )
    else:
        if not x_signature:
            raise ValidationError(
                "Missing X-Signature header.", details={"field": "X-Signature"}
            )
        if not x_webhook_timestamp:
            raise ValidationError(
                "Missing X-Webhook-Timestamp header.",
                details={"field": "X-Webhook-Timestamp"},
            )
        service = PaymentService(session)
        service.verify_webhook_signature(
            body=body,
            signature=x_signature,
            timestamp=x_webhook_timestamp,
        )
        payload = WebhookPayload.model_validate_json(body)
        ref, amount_minor, status = (
            payload.gateway_payment_id,
            payload.amount_minor,
            payload.status,
        )
        decline_code = payload.decline_code
        decline_message = payload.decline_message
    service = PaymentService(session)
    return service.process_webhook(
        gateway_name=gateway_name,
        gateway_payment_id=ref,
        amount_minor=amount_minor,
        status=status,
        decline_code=decline_code,
        decline_message=decline_message,
    )


@router.post("/{gateway_name}", response_model=PaymentOut)
async def receive_webhook(
    gateway_name: str,
    request: Request,
    session: Annotated[Session, Depends(get_db)],
    x_signature: Annotated[str | None, Header(alias="X-Signature")] = None,
    x_webhook_timestamp: Annotated[
        str | None, Header(alias="X-Webhook-Timestamp")
    ] = None,
    x_razorpay_signature: Annotated[str | None, Header(alias="X-Razorpay-Signature")] = None,
    x_razorpay_timestamp: Annotated[
        str | None, Header(alias="X-Razorpay-Timestamp")
    ] = None,
    stripe_signature: Annotated[str | None, Header(alias="Stripe-Signature")] = None,
) -> Payment:
    body = await request.body()
    try:
        payment = _authenticate_and_apply(
            session,
            gateway_name,
            body,
            x_signature,
            x_webhook_timestamp,
            x_razorpay_signature,
            x_razorpay_timestamp,
            stripe_signature,
        )
    except (ValidationError, NotFoundError, ConflictError):
        # Any authenticated-gateway rejection (bad/missing signature, malformed
        # body, unknown reference, non-replayable state) is a signal worth
        # alerting on: a burst of rejections means misconfiguration or probing.
        increment_counter(
            "bl_webhooks_total", gateway=gateway_name, result="rejected"
        )
        raise
    logger.info(
        "webhook_processed",
        gateway=gateway_name,
        gateway_payment_id=payment.gateway_payment_id,
        payment_status=payment.status.value,
    )
    return payment
