#!/usr/bin/env python3
"""Read-only PSP sandbox verification harness (Sprint 4).

HONEST SCOPE
------------
This script does not certify anything by itself. It lets an operator who
has provider accounts and keys verify, in one command, that:

- every credential a gateway integration needs is present;
- the key prefixes agree on the account mode (test vs live);
- the credentials actually authenticate against the provider's READ-ONLY
  API in that mode.

It never creates charges, orders, payment links, refunds or webhooks, and it
cannot prove webhook delivery, payouts, KYC, or PCI-DSS compliance. Those
still require the provider's own onboarding and test-card exercises (see
``docs/PSP_CERTIFICATION.md``).

Exit codes
----------
0  every selected gateway PASSed
1  at least one gateway FAILed
2  nothing FAILed, but at least one gateway was SKIPped (keys not configured,
   so live verification is still user-gated)

Live keys (``sk_live_`` / ``pk_live_`` / ``rzp_live_``) are refused unless
``--allow-live`` is passed, because this harness is aimed at sandbox
certification; a live refusal is a FAIL, not a PASS.

Usage
-----
    python infra/psp/verify_sandbox.py --gateway all --env-file infra/.env
    python infra/psp/verify_sandbox.py --gateway stripe
    python infra/psp/verify_sandbox.py --gateway razorpay --json

Environment variables read (from the process, or --env-file with process
values taking precedence): STRIPE_SECRET_KEY, STRIPE_PUBLISHABLE_KEY,
STRIPE_WEBHOOK_SECRET, RAZORPAY_KEY_ID, RAZORPAY_KEY_SECRET,
RAZORPAY_WEBHOOK_SECRET.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import sys
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from typing import Any

DEFAULT_STRIPE_API_BASE = "https://api.stripe.com"
DEFAULT_RAZORPAY_API_BASE = "https://api.razorpay.com"

PASS = "PASS"
FAIL = "FAIL"
SKIP = "SKIP"

# get(url, headers, timeout) -> (http_status, parsed_json_or_none). Transport
# errors are raised as exceptions; the caller turns them into FAIL results.
HttpGet = Callable[[str, dict[str, str], float], tuple[int, Any]]


@dataclass(frozen=True)
class CheckResult:
    gateway: str
    status: str
    detail: str


def _redact_missing(names: Sequence[str]) -> str:
    return ", ".join(names)


def _get_json(
    url: str, headers: dict[str, str], timeout: float
) -> tuple[int, Any]:
    request = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read().decode("utf-8", "replace")
            try:
                return int(response.status), json.loads(raw)
            except ValueError:
                return int(response.status), None
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            body = json.loads(raw)
        except ValueError:
            body = None
        return int(exc.code), body


def check_stripe(
    getenv: Callable[[str], str],
    get: HttpGet = _get_json,
    *,
    allow_live: bool = False,
    api_base: str = DEFAULT_STRIPE_API_BASE,
    timeout: float = 15.0,
) -> CheckResult:
    """Validate Stripe credentials and authenticate read-only."""
    required = (
        "STRIPE_SECRET_KEY",
        "STRIPE_PUBLISHABLE_KEY",
        "STRIPE_WEBHOOK_SECRET",
    )
    missing = [name for name in required if not getenv(name).strip()]
    if missing:
        return CheckResult(
            "stripe",
            SKIP,
            f"not configured (missing {_redact_missing(missing)})",
        )

    secret = getenv("STRIPE_SECRET_KEY").strip()
    publishable = getenv("STRIPE_PUBLISHABLE_KEY").strip()
    webhook = getenv("STRIPE_WEBHOOK_SECRET").strip()

    if secret.startswith("sk_test_"):
        mode = "test"
    elif secret.startswith("sk_live_"):
        mode = "live"
    else:
        return CheckResult(
            "stripe",
            FAIL,
            "STRIPE_SECRET_KEY is not a Stripe secret key (expected sk_test_ or sk_live_).",
        )
    expected_publishable = "pk_test_" if mode == "test" else "pk_live_"
    if not publishable.startswith(expected_publishable):
        return CheckResult(
            "stripe",
            FAIL,
            f"key mode mismatch: secret key is {mode}, so "
            f"STRIPE_PUBLISHABLE_KEY must start with {expected_publishable}.",
        )
    if not webhook.startswith("whsec_"):
        return CheckResult(
            "stripe",
            FAIL,
            "STRIPE_WEBHOOK_SECRET is not a Stripe webhook signing secret (expected whsec_...).",
        )
    if mode == "live" and not allow_live:
        return CheckResult(
            "stripe",
            FAIL,
            "live keys refused without --allow-live (this is a sandbox harness).",
        )

    try:
        status, body = get(
            f"{api_base.rstrip('/')}/v1/balance",
            {"Authorization": f"Bearer {secret}", "Accept": "application/json"},
            timeout,
        )
    except Exception as exc:
        return CheckResult("stripe", FAIL, f"request failed: {type(exc).__name__}: {exc}")
    if status != 200 or not isinstance(body, dict):
        return CheckResult("stripe", FAIL, f"GET /v1/balance returned HTTP {status}.")
    if body.get("object") != "balance":
        return CheckResult("stripe", FAIL, "GET /v1/balance returned an unexpected body.")
    if bool(body.get("livemode")) != (mode == "live"):
        return CheckResult(
            "stripe",
            FAIL,
            f"account livemode={bool(body.get('livemode'))} disagrees with key prefix {mode}.",
        )
    return CheckResult(
        "stripe",
        PASS,
        f"{mode} keys authenticated read-only (GET /v1/balance, livemode={str(mode == 'live').lower()}).",
    )


def check_razorpay(
    getenv: Callable[[str], str],
    get: HttpGet = _get_json,
    *,
    allow_live: bool = False,
    api_base: str = DEFAULT_RAZORPAY_API_BASE,
    timeout: float = 15.0,
) -> CheckResult:
    """Validate Razorpay credentials and authenticate read-only."""
    required = (
        "RAZORPAY_KEY_ID",
        "RAZORPAY_KEY_SECRET",
        "RAZORPAY_WEBHOOK_SECRET",
    )
    missing = [name for name in required if not getenv(name).strip()]
    if missing:
        return CheckResult(
            "razorpay",
            SKIP,
            f"not configured (missing {_redact_missing(missing)})",
        )

    key_id = getenv("RAZORPAY_KEY_ID").strip()
    key_secret = getenv("RAZORPAY_KEY_SECRET").strip()
    if key_id.startswith("rzp_test_"):
        mode = "test"
    elif key_id.startswith("rzp_live_"):
        mode = "live"
    else:
        return CheckResult(
            "razorpay",
            FAIL,
            "RAZORPAY_KEY_ID is not a Razorpay key id (expected rzp_test_ or rzp_live_).",
        )
    if len(getenv("RAZORPAY_WEBHOOK_SECRET").strip()) == 0:
        return CheckResult("razorpay", FAIL, "RAZORPAY_WEBHOOK_SECRET is empty.")
    if mode == "live" and not allow_live:
        return CheckResult(
            "razorpay",
            FAIL,
            "live keys refused without --allow-live (this is a sandbox harness).",
        )

    token = base64.b64encode(f"{key_id}:{key_secret}".encode()).decode("ascii")
    try:
        status, body = get(
            f"{api_base.rstrip('/')}/v1/payments?count=1",
            {"Authorization": f"Basic {token}", "Accept": "application/json"},
            timeout,
        )
    except Exception as exc:
        return CheckResult("razorpay", FAIL, f"request failed: {type(exc).__name__}: {exc}")
    if status != 200 or not isinstance(body, dict):
        return CheckResult("razorpay", FAIL, f"GET /v1/payments returned HTTP {status}.")
    if body.get("entity") != "collection":
        return CheckResult(
            "razorpay", FAIL, "GET /v1/payments returned an unexpected body."
        )
    return CheckResult(
        "razorpay",
        PASS,
        f"{mode} keys authenticated read-only (GET /v1/payments?count=1).",
    )


def load_env_file(path: str) -> dict[str, str]:
    """Parse simple KEY=VALUE lines; process environment wins later."""
    values: dict[str, str] = {}
    with open(path, encoding="utf-8") as handle:
        for raw in handle:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key = key.strip()
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
                value = value[1:-1]
            elif "  #" in value:
                value = value.split("  #", 1)[0].rstrip()
            values[key] = value
    return values


def resolve_env(
    env: Mapping[str, str] | None = None, env_file: str | None = None
) -> Callable[[str], str]:
    """Build a getter: process environment overrides values from --env-file."""
    file_values = load_env_file(env_file) if env_file else {}
    process = dict(os.environ if env is None else env)

    def get(name: str) -> str:
        if name in process:
            return process[name]
        return file_values.get(name, "")

    return get


def run(
    argv: Sequence[str] | None = None,
    *,
    get: HttpGet = _get_json,
    env: Mapping[str, str] | None = None,
) -> int:
    parser = argparse.ArgumentParser(
        description="Read-only sandbox credential verification for Brightloop PSPs."
    )
    parser.add_argument(
        "--gateway",
        choices=("all", "stripe", "razorpay"),
        default="all",
        help="which gateway integration to check (default: all)",
    )
    parser.add_argument(
        "--env-file",
        default=None,
        help="optional KEY=VALUE file (process environment takes precedence)",
    )
    parser.add_argument(
        "--allow-live",
        action="store_true",
        help="allow live keys (off by default; this is a sandbox harness)",
    )
    parser.add_argument("--timeout", type=float, default=15.0)
    parser.add_argument("--stripe-api-base", default=DEFAULT_STRIPE_API_BASE)
    parser.add_argument("--razorpay-api-base", default=DEFAULT_RAZORPAY_API_BASE)
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    args = parser.parse_args(list(argv) if argv is not None else None)

    getenv = resolve_env(env, args.env_file)
    results: list[CheckResult] = []
    if args.gateway in ("all", "stripe"):
        results.append(
            check_stripe(
                getenv,
                get,
                allow_live=args.allow_live,
                api_base=args.stripe_api_base,
                timeout=args.timeout,
            )
        )
    if args.gateway in ("all", "razorpay"):
        results.append(
            check_razorpay(
                getenv,
                get,
                allow_live=args.allow_live,
                api_base=args.razorpay_api_base,
                timeout=args.timeout,
            )
        )

    if args.json:
        print(json.dumps([asdict(result) for result in results], indent=2))
    else:
        for result in results:
            print(f"[{result.status}] {result.gateway}: {result.detail}")
        if any(result.status == SKIP for result in results) and not any(
            result.status == FAIL for result in results
        ):
            print(
                "Some gateways are not configured. Live sandbox verification is "
                "still user-gated: set the keys and re-run (docs/PSP_CERTIFICATION.md)."
            )

    if any(result.status == FAIL for result in results):
        return 1
    if any(result.status == SKIP for result in results):
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(run())
