"""Gateway webhook routes.

Gateways POST here with an HMAC-SHA256 signature of the raw body in
``X-Signature`` (hex), computed with ``PAYMENT_WEBHOOK_SECRET``. No session
auth: the signature is the authenticator.
"""

from __future__ import annotations

from typing import Annotated

import structlog
from fastapi import APIRouter, Depends, Header, Request
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.models.payments import Payment
from app.schemas.payments import PaymentOut, WebhookPayload
from app.services.payment_service import PaymentService

logger = structlog.get_logger(__name__)

router = APIRouter(prefix="/webhooks", tags=["webhooks"])


@router.post("/{gateway_name}", response_model=PaymentOut)
async def receive_webhook(
    gateway_name: str,
    request: Request,
    session: Annotated[Session, Depends(get_db)],
    x_signature: Annotated[str, Header(alias="X-Signature")],
) -> Payment:
    body = await request.body()
    service = PaymentService(session)
    service.verify_webhook_signature(body=body, signature=x_signature)
    payload = WebhookPayload.model_validate_json(body)
    payment = service.process_webhook(
        gateway_name=gateway_name,
        gateway_payment_id=payload.gateway_payment_id,
        amount_minor=payload.amount_minor,
        status=payload.status,
    )
    logger.info(
        "webhook_processed",
        gateway=gateway_name,
        gateway_payment_id=payload.gateway_payment_id,
        payment_status=payment.status.value,
    )
    return payment
