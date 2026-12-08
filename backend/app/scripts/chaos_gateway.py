"""Chaos gateway webhook driver (Phase 56).

Once a checkout exists through the ``chaos`` gateway, this script fires the
kinds of callback sequences a hostile or unreliable gateway produces:

    failure              one failed capture
    failure_then_success decline, then a successful retry of the same link
    duplicate_success    the same success twice (at-least-once delivery)
    out_of_order         success first, stale failure afterwards
    invalid_signature    a forged body (must be rejected)

It signs ``"<timestamp>.<raw body>"`` with ``PAYMENT_WEBHOOK_SECRET`` and
sends ``X-Webhook-Timestamp``, exactly like the generic gateway callback
(Phase 76), and reports every HTTP result. Example (API on :8000):

    uv run python -m app.scripts.chaos_gateway \
        --ref chaospay_abc --amount 99900 --scenario failure_then_success

Exit code 0 only when every step returned the expected status.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import sys
import time

import httpx

from app.core.config import get_settings

SCENARIOS: dict[str, list[tuple[str, int]]] = {
    # (webhook status, expected HTTP status)
    "success": [("succeeded", 200)],
    "failure": [("failed", 200)],
    "failure_then_success": [("failed", 200), ("succeeded", 200)],
    "duplicate_success": [("succeeded", 200), ("succeeded", 200)],
    "out_of_order": [("succeeded", 200), ("failed", 200)],
    "invalid_signature": [("succeeded", 400)],
}


def _post(
    client: httpx.Client,
    *,
    base_url: str,
    gateway_payment_id: str,
    amount_minor: int,
    status: str,
    forge_signature: bool,
) -> int:
    body = json.dumps(
        {
            "gateway_payment_id": gateway_payment_id,
            "amount_minor": amount_minor,
            "status": status,
        },
        separators=(",", ":"),
    ).encode()
    timestamp = str(int(time.time()))
    signed = f"{timestamp}.".encode() + body
    signature = hmac.new(
        get_settings().payment_webhook_secret.encode(), signed, hashlib.sha256
    ).hexdigest()
    if forge_signature:
        signature = "00" * 32
    response = client.post(
        f"{base_url.rstrip('/')}/webhooks/chaos",
        content=body,
        headers={
            "X-Signature": signature,
            "X-Webhook-Timestamp": timestamp,
            "Content-Type": "application/json",
        },
    )
    return response.status_code


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ref", required=True, help="chaospay_... reference")
    parser.add_argument("--amount", required=True, type=int, help="minor units")
    parser.add_argument(
        "--scenario", required=True, choices=sorted(SCENARIOS)
    )
    parser.add_argument("--base-url", default="http://localhost:8000")
    args = parser.parse_args(argv)

    failures = 0
    with httpx.Client(timeout=15.0) as client:
        for status, expected in SCENARIOS[args.scenario]:
            actual = _post(
                client,
                base_url=args.base_url,
                gateway_payment_id=args.ref,
                amount_minor=args.amount,
                status=status,
                forge_signature=args.scenario == "invalid_signature",
            )
            ok = actual == expected
            failures += 0 if ok else 1
            print(
                f"{args.scenario}: {status} -> HTTP {actual} "
                f"(expected {expected}) {'OK' if ok else 'MISMATCH'}"
            )
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
