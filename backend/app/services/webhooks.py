"""Outbound customer webhooks: durable events with signed, retried delivery.

Design follows the email outbox (DECISIONS-054):

1. A business service calls :func:`emit_event` **inside its own
   transaction**. The event and one delivery row per subscribed endpoint
   are written with the invoice/payment/subscription change. If that
   transaction rolls back, the webhook disappears with it.
2. The worker delivers after commit. A customer's broken endpoint is a
   delay, never a failed payment or invoice.
3. Every request is signed with the endpoint's own secret:
   ``X-Brightloop-Signature: t=<unix>,v1=<hex hmac-sha256(secret, t + "." + body)>``.
   The timestamp is part of the signed payload so a captured request
   cannot be replayed indefinitely by a verifier that checks freshness.
4. Delivery is at-least-once (the safe direction); receivers should
   deduplicate on the event ``id``.

SSRF: endpoint URLs are validated at creation and again before every
attempt. Loopback, private, link-local, multicast, reserved and
unspecified addresses are refused in production. DNS is resolved at
delivery time as well, but a determined DNS-rebinding attacker remains a
residual risk; outbound webhooks are disabled for private hosts unless the
operator explicitly enables them.
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import secrets
import socket
import uuid
from datetime import datetime, timedelta
from urllib.parse import urlparse

import httpx
import structlog
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.orm import Session

from app.core.clock import utcnow
from app.core.config import get_settings
from app.core.crypto import decrypt_secret, encrypt_secret
from app.core.errors import (
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
)
from app.core.metrics import increment_counter
from app.models.user import User, UserRole
from app.models.webhooks import (
    WebhookDelivery,
    WebhookDeliveryStatus,
    WebhookEndpoint,
    WebhookEvent,
)
from app.services.entitlement_service import EntitlementService

logger = structlog.get_logger(__name__)

EVENT_TYPES = frozenset(
    {
        "invoice.created",
        "invoice.paid",
        "invoice.voided",
        "payment.recorded",
        "refund.recorded",
        "subscription.created",
        "subscription.status_changed",
        "subscription.plan_changed",
        # Phase 56: the customer asked to end service at period end, and a
        # gateway captured money for an invoice that was already settled.
        "subscription.cancel_scheduled",
        # Sprint 2: a scheduled cancellation was withdrawn before period end.
        "subscription.cancel_undone",
        # Sprint 3: a cancellation flow saved the customer with a pause or a
        # retention discount.
        "subscription.retention_applied",
        "payment.unapplied",
    }
)

SIGNATURE_HEADER = "X-Brightloop-Signature"
EVENT_HEADER = "X-Brightloop-Event"
DELIVERY_HEADER = "X-Brightloop-Delivery"
SIGNATURE_TOLERANCE_SECONDS = 300

MAX_ATTEMPTS = 8
CLAIM_TIMEOUT_SECONDS = 600
RETRY_BASE_SECONDS = 60
RETRY_MAX_SECONDS = 6 * 3600
DELIVERY_TIMEOUT_SECONDS = 10
DRAIN_BATCH = 50


# --------------------------------------------------------------------------- #
# URL / event validation
# --------------------------------------------------------------------------- #


def _allow_private() -> bool:
    return get_settings().webhook_allow_private_hosts


def validate_webhook_url(url: str) -> str:
    """Return the URL unchanged or raise a caller-facing validation error."""
    cleaned = url.strip()
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https"):
        raise ValidationError(
            "Webhook URL must use http or https.", details={"field": "url"}
        )
    if get_settings().app_env == "production" and parsed.scheme != "https":
        raise ValidationError(
            "Webhook URLs must use https in production.", details={"field": "url"}
        )
    if not parsed.hostname:
        raise ValidationError("Webhook URL has no host.", details={"field": "url"})
    if parsed.username or parsed.password:
        raise ValidationError(
            "Webhook URLs must not embed credentials.", details={"field": "url"}
        )
    if parsed.fragment:
        raise ValidationError(
            "Webhook URLs must not contain a fragment.", details={"field": "url"}
        )
    if _allow_private():
        return cleaned

    try:
        infos = socket.getaddrinfo(
            parsed.hostname,
            parsed.port or (443 if parsed.scheme == "https" else 80),
            proto=socket.IPPROTO_TCP,
        )
    except socket.gaierror as exc:
        raise ValidationError(
            "Webhook host could not be resolved.", details={"field": "url"}
        ) from exc

    for info in infos:
        address = ipaddress.ip_address(info[4][0])
        if not address.is_global:
            raise ValidationError(
                "Webhook URL must resolve to a public address.",
                details={"field": "url"},
            )
    return cleaned


def _validate_events(events: list[str]) -> list[str]:
    cleaned: list[str] = []
    for event in events:
        value = event.strip()
        if value != "*" and value not in EVENT_TYPES:
            raise ValidationError(
                f"Unknown webhook event {value!r}.",
                details={"field": "events", "allowed": sorted(EVENT_TYPES)},
            )
        if value in cleaned:
            raise ValidationError(
                f"Duplicate webhook event {value!r}.", details={"field": "events"}
            )
        cleaned.append(value)
    if not cleaned:
        raise ValidationError(
            "At least one event type is required.", details={"field": "events"}
        )
    return cleaned


def _subscribed_to(event_type: str) -> list[str]:
    return [event_type, "*"]


# --------------------------------------------------------------------------- #
# Emission (inside the business transaction)
# --------------------------------------------------------------------------- #


def emit_event(
    session: Session,
    *,
    customer_id: uuid.UUID,
    event_type: str,
    data: dict[str, object],
    occurred_at: datetime | None = None,
) -> WebhookEvent | None:
    """Write an event and its deliveries, or return None if nobody listens.

    ``data`` must already be JSON-serializable (convert datetimes/UUIDs to
    strings at the call site) so the stored payload is exactly what the
    receiver gets.
    """
    if event_type not in EVENT_TYPES:  # programmer error, never user input
        raise ValueError(f"Unsupported webhook event {event_type!r}")

    endpoints = list(
        session.scalars(
            select(WebhookEndpoint).where(
                WebhookEndpoint.customer_id == customer_id,
                WebhookEndpoint.is_active.is_(True),
                or_(
                    WebhookEndpoint.events.contains([event_type]),
                    WebhookEndpoint.events.contains(["*"]),
                ),
            )
        )
    )
    if not endpoints:
        return None

    created_at = occurred_at or utcnow()
    event_id = uuid.uuid4()
    event = WebhookEvent(
        id=event_id,
        customer_id=customer_id,
        type=event_type,
        payload={
            "id": str(event_id),
            "type": event_type,
            "created_at": created_at.isoformat(),
            "data": data,
        },
        created_at=created_at,
    )
    session.add(event)
    session.flush()
    for endpoint in endpoints:
        session.add(
            WebhookDelivery(
                event_id=event.id,
                endpoint_id=endpoint.id,
                status=WebhookDeliveryStatus.pending,
                available_at=created_at,
            )
        )
    session.flush()
    increment_counter("bl_webhook_events_total", event_type=event_type)
    return event


# --------------------------------------------------------------------------- #
# Endpoint management
# --------------------------------------------------------------------------- #


class WebhookService:
    def __init__(self, session: Session) -> None:
        self._session = session

    # -- Endpoints --------------------------------------------------------

    def create_endpoint(
        self,
        *,
        actor: User,
        customer_id: uuid.UUID | None,
        url: str,
        description: str | None,
        events: list[str],
    ) -> tuple[WebhookEndpoint, str]:
        target = self._target_customer(actor, customer_id)
        cleaned_url = validate_webhook_url(url)
        cleaned_events = _validate_events(events)
        existing = self._session.scalar(
            select(WebhookEndpoint).where(
                WebhookEndpoint.customer_id == target,
                WebhookEndpoint.url == cleaned_url,
            )
        )
        if existing is not None:
            raise ConflictError(
                "This customer already has a webhook endpoint with that URL.",
                details={"endpoint_id": str(existing.id)},
            )
        # Phase 75: enforce the plan's declared "webhooks" limit. A plan that
        # never declares the feature leaves the surface uncapped for customers
        # who predate the feature table; the policy is stated in
        # EntitlementService.enforce_limit.
        endpoint_count = self._session.scalar(
            select(func.count())
            .select_from(WebhookEndpoint)
            .where(WebhookEndpoint.customer_id == target)
        ) or 0
        EntitlementService(self._session).enforce_limit(
            target, "webhooks", current=endpoint_count
        )
        plaintext = secrets.token_urlsafe(32)
        endpoint = WebhookEndpoint(
            customer_id=target,
            url=cleaned_url,
            description=description,
            events=cleaned_events,
            secret_encrypted=encrypt_secret(plaintext),
        )
        self._session.add(endpoint)
        self._session.flush()
        return endpoint, plaintext

    def list_endpoints(
        self, *, actor: User, customer_id: uuid.UUID | None
    ) -> list[WebhookEndpoint]:
        target = self._target_customer(actor, customer_id)
        return list(
            self._session.scalars(
                select(WebhookEndpoint)
                .where(WebhookEndpoint.customer_id == target)
                .order_by(WebhookEndpoint.created_at, WebhookEndpoint.id)
            )
        )

    def get_endpoint(self, endpoint_id: uuid.UUID, *, actor: User) -> WebhookEndpoint:
        endpoint = self._session.get(WebhookEndpoint, endpoint_id)
        if endpoint is None:
            raise NotFoundError("Webhook endpoint not found.")
        self._assert_access(endpoint, actor)
        return endpoint

    def update_endpoint(
        self,
        endpoint_id: uuid.UUID,
        *,
        actor: User,
        url: str | None = None,
        description: str | None = None,
        events: list[str] | None = None,
        is_active: bool | None = None,
    ) -> WebhookEndpoint:
        endpoint = self.get_endpoint(endpoint_id, actor=actor)
        if url is not None:
            cleaned_url = validate_webhook_url(url)
            duplicate = self._session.scalar(
                select(WebhookEndpoint).where(
                    WebhookEndpoint.customer_id == endpoint.customer_id,
                    WebhookEndpoint.url == cleaned_url,
                    WebhookEndpoint.id != endpoint.id,
                )
            )
            if duplicate is not None:
                raise ConflictError(
                    "This customer already has a webhook endpoint with that URL.",
                    details={"endpoint_id": str(duplicate.id)},
                )
            endpoint.url = cleaned_url
        if events is not None:
            endpoint.events = _validate_events(events)
        if is_active is not None:
            endpoint.is_active = is_active
        if description is not None:
            endpoint.description = description or None
        self._session.flush()
        return endpoint

    def delete_endpoint(self, endpoint_id: uuid.UUID, *, actor: User) -> None:
        endpoint = self.get_endpoint(endpoint_id, actor=actor)
        self._session.delete(endpoint)
        self._session.flush()

    def rotate_secret(self, endpoint_id: uuid.UUID, *, actor: User) -> str:
        endpoint = self.get_endpoint(endpoint_id, actor=actor)
        plaintext = secrets.token_urlsafe(32)
        endpoint.secret_encrypted = encrypt_secret(plaintext)
        self._session.flush()
        return plaintext

    # -- Deliveries -------------------------------------------------------

    def list_deliveries(
        self, endpoint_id: uuid.UUID, *, actor: User, limit: int = 50
    ) -> list[tuple[WebhookDelivery, str]]:
        self.get_endpoint(endpoint_id, actor=actor)
        rows = self._session.execute(
            select(WebhookDelivery, WebhookEvent.type)
            .join(WebhookEvent, WebhookEvent.id == WebhookDelivery.event_id)
            .where(WebhookDelivery.endpoint_id == endpoint_id)
            .order_by(WebhookDelivery.created_at.desc(), WebhookDelivery.id)
            .limit(limit)
        ).all()
        return [(delivery, event_type) for delivery, event_type in rows]

    def replay_delivery(
        self, delivery_id: uuid.UUID, *, actor: User
    ) -> tuple[WebhookDelivery, str]:
        delivery = self._session.get(WebhookDelivery, delivery_id)
        if delivery is None:
            raise NotFoundError("Webhook delivery not found.")
        endpoint = self._session.get(WebhookEndpoint, delivery.endpoint_id)
        if endpoint is None:
            raise NotFoundError("Webhook endpoint not found.")
        self._assert_access(endpoint, actor)
        if delivery.status == WebhookDeliveryStatus.sending:
            raise ConflictError("This delivery is currently being attempted.")
        delivery.status = WebhookDeliveryStatus.pending
        delivery.attempts = 0
        delivery.available_at = utcnow()
        delivery.claimed_at = None
        delivery.response_status = None
        delivery.last_error = None
        delivery.delivered_at = None
        self._session.flush()
        event_type = self._session.scalar(
            select(WebhookEvent.type).where(WebhookEvent.id == delivery.event_id)
        )
        return delivery, event_type or ""

    # -- Internals --------------------------------------------------------

    def _target_customer(
        self, actor: User, customer_id: uuid.UUID | None
    ) -> uuid.UUID:
        if actor.role == UserRole.customer:
            return actor.id
        if customer_id is None:
            raise ValidationError(
                "customer_id is required for staff.",
                details={"field": "customer_id"},
            )
        customer = self._session.get(User, customer_id)
        if customer is None:
            raise NotFoundError("Customer not found.")
        if customer.role != UserRole.customer:
            raise ValidationError(
                "Webhook endpoints belong to customer accounts only.",
                details={"field": "customer_id"},
            )
        return customer_id

    @staticmethod
    def _assert_access(endpoint: WebhookEndpoint, actor: User) -> None:
        if actor.role == UserRole.customer and endpoint.customer_id != actor.id:
            raise PermissionDeniedError("This webhook endpoint belongs to another customer.")


# --------------------------------------------------------------------------- #
# Delivery worker
# --------------------------------------------------------------------------- #


def sign_payload(secret: str, timestamp: int, body: bytes) -> str:
    """Build the X-Brightloop-Signature header value for a request body."""
    signed = f"{timestamp}.".encode() + body
    digest = hmac.new(secret.encode(), signed, hashlib.sha256).hexdigest()
    return f"t={timestamp},v1={digest}"


def _signature(secret: str, timestamp: int, body: bytes) -> str:
    return sign_payload(secret, timestamp, body)


def verify_signature(
    *,
    secret: str,
    body: bytes,
    header: str,
    now: datetime | None = None,
    tolerance_seconds: int = SIGNATURE_TOLERANCE_SECONDS,
) -> bool:
    """Verify a delivery signature (exported for tests and receiver docs)."""
    parts: dict[str, str] = {}
    for item in header.split(","):
        if "=" in item:
            key, value = item.split("=", 1)
            parts[key.strip()] = value.strip()
    try:
        timestamp = int(parts["t"])
    except (KeyError, ValueError):
        return False
    presented = parts.get("v1", "")
    expected = _signature(secret, timestamp, body).split("v1=", 1)[1]
    if not hmac.compare_digest(presented, expected):
        return False
    current = int((now or utcnow()).timestamp())
    return abs(current - timestamp) <= tolerance_seconds


def _reclaim_stale(session: Session, *, now: datetime) -> int:
    stale_before = now - timedelta(seconds=CLAIM_TIMEOUT_SECONDS)
    result = session.execute(
        update(WebhookDelivery)
        .where(
            WebhookDelivery.status == WebhookDeliveryStatus.sending,
            WebhookDelivery.claimed_at < stale_before,
        )
        .values(status=WebhookDeliveryStatus.pending, claimed_at=None)
    )
    count = int(getattr(result, "rowcount", 0) or 0)
    if count:
        logger.warning("webhook_stale_claims_reclaimed", count=count)
    return count


def deliver_due(
    session: Session,
    *,
    client: httpx.Client | None = None,
    now: datetime | None = None,
    limit: int = DRAIN_BATCH,
    delivery_ids: list[uuid.UUID] | None = None,
) -> dict[str, int]:
    """Attempt due deliveries; returns counters for logging/ops."""
    now = now or utcnow()
    stats = {"claimed": 0, "succeeded": 0, "retried": 0, "dead": 0}

    _reclaim_stale(session, now=now)
    session.commit()

    stmt = select(WebhookDelivery).where(
        WebhookDelivery.status == WebhookDeliveryStatus.pending,
        WebhookDelivery.available_at <= now,
    )
    if delivery_ids is not None:
        if not delivery_ids:
            return stats
        stmt = stmt.where(WebhookDelivery.id.in_(delivery_ids))
    rows = list(
        session.scalars(
            stmt.order_by(WebhookDelivery.created_at, WebhookDelivery.id)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
    )
    if not rows:
        session.commit()
        return stats

    for delivery in rows:
        delivery.status = WebhookDeliveryStatus.sending
        delivery.claimed_at = now
    session.commit()
    stats["claimed"] = len(rows)

    owns_client = client is None
    http = client or httpx.Client(
        timeout=DELIVERY_TIMEOUT_SECONDS, follow_redirects=False
    )
    try:
        for delivery in rows:
            _attempt_one(session, http, delivery, stats=stats, now=now)
            # Commit per delivery: a later failure cannot undo an attempt
            # that already reached the customer.
            session.commit()
    finally:
        if owns_client:
            http.close()

    increment_counter("bl_webhook_deliveries_total", result="claimed")
    return stats


def _attempt_one(
    session: Session,
    http: httpx.Client,
    delivery: WebhookDelivery,
    *,
    stats: dict[str, int],
    now: datetime,
) -> None:
    endpoint = session.get(WebhookEndpoint, delivery.endpoint_id)
    event = session.get(WebhookEvent, delivery.event_id)
    if endpoint is None or event is None or not endpoint.is_active:
        delivery.status = WebhookDeliveryStatus.dead
        delivery.claimed_at = None
        delivery.last_error = "Endpoint was deleted or disabled before delivery."
        stats["dead"] += 1
        increment_counter("bl_webhook_deliveries_total", result="dead")
        return

    body = json.dumps(
        event.payload, separators=(",", ":"), sort_keys=True, ensure_ascii=False
    ).encode()
    attempts = delivery.attempts + 1
    try:
        validate_webhook_url(endpoint.url)
        secret = decrypt_secret(endpoint.secret_encrypted)
        timestamp = int(now.timestamp())
        request = http.build_request(
            "POST",
            endpoint.url,
            content=body,
            headers={
                "Content-Type": "application/json",
                "User-Agent": "Brightloop-Webhooks/1.0",
                EVENT_HEADER: event.type,
                DELIVERY_HEADER: str(delivery.id),
                SIGNATURE_HEADER: _signature(secret, timestamp, body),
            },
        )
        response = http.send(request, stream=True)
        status_code = response.status_code
        response.close()
        delivery.response_status = status_code
        if 200 <= status_code < 300:
            delivery.attempts = attempts
            delivery.status = WebhookDeliveryStatus.succeeded
            delivery.delivered_at = now
            delivery.claimed_at = None
            delivery.last_error = None
            stats["succeeded"] += 1
            increment_counter("bl_webhook_deliveries_total", result="succeeded")
            return
        error = f"HTTP {status_code}"
    except Exception as exc:  # network, DNS, decryption, SSRF re-check
        error = f"{type(exc).__name__}: {exc}"[:2000]

    delivery.attempts = attempts
    delivery.claimed_at = None
    delivery.last_error = error[:2000]
    if attempts >= MAX_ATTEMPTS:
        delivery.status = WebhookDeliveryStatus.dead
        stats["dead"] += 1
        result = "dead"
    else:
        delivery.status = WebhookDeliveryStatus.pending
        delay = min(
            RETRY_BASE_SECONDS * (2 ** (attempts - 1)), RETRY_MAX_SECONDS
        )
        delivery.available_at = now + timedelta(seconds=delay)
        stats["retried"] += 1
        result = "retried"
    logger.warning(
        "webhook_delivery_failed",
        delivery_id=str(delivery.id),
        endpoint_id=str(delivery.endpoint_id),
        attempts=attempts,
        result=result,
        error=error,
    )
    increment_counter("bl_webhook_deliveries_total", result=result)


def purge_webhook_history(session: Session, *, now: datetime | None = None) -> dict[str, int]:
    """Delete terminal deliveries and events nobody is still retrying."""
    now = now or utcnow()
    cutoff = now - timedelta(days=get_settings().retention_webhook_days)
    deliveries = session.execute(
        delete(WebhookDelivery).where(
            WebhookDelivery.status.in_(
                (WebhookDeliveryStatus.succeeded, WebhookDeliveryStatus.dead)
            ),
            WebhookDelivery.created_at < cutoff,
        )
    )
    pending = select(WebhookDelivery.id).where(
        WebhookDelivery.event_id == WebhookEvent.id,
        WebhookDelivery.status.in_(
            (WebhookDeliveryStatus.pending, WebhookDeliveryStatus.sending)
        ),
    )
    events = session.execute(
        delete(WebhookEvent).where(
            WebhookEvent.created_at < cutoff,
            ~pending.exists(),
        )
    )
    counts = {
        "deliveries": int(getattr(deliveries, "rowcount", 0) or 0),
        "events": int(getattr(events, "rowcount", 0) or 0),
    }
    if counts["deliveries"] or counts["events"]:
        logger.info("retention_webhooks_purged", **counts)
    return counts
