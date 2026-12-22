"""Sprint 4: unit tests for the offline PSP sandbox verification harness.

These tests prove the harness logic (missing keys -> SKIP, valid test keys ->
PASS, mode mismatches/live refusal/provider errors -> FAIL, exit codes) using
a fake HTTP getter. They are NOT a live PSP certification: no provider was
contacted here.
"""

from __future__ import annotations

import base64
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest

_SCRIPT = (
    Path(__file__).resolve().parents[2] / "infra" / "psp" / "verify_sandbox.py"
)
_spec = importlib.util.spec_from_file_location("verify_psp_sandbox", _SCRIPT)
assert _spec is not None and _spec.loader is not None
harness = importlib.util.module_from_spec(_spec)
sys.modules["verify_psp_sandbox"] = harness
_spec.loader.exec_module(harness)

STRIPE_TEST = {
    "STRIPE_SECRET_KEY": "sk_test_abc123",
    "STRIPE_PUBLISHABLE_KEY": "pk_test_abc123",
    "STRIPE_WEBHOOK_SECRET": "whsec_abc123",
}
STRIPE_LIVE = {
    "STRIPE_SECRET_KEY": "sk_live_abc123",
    "STRIPE_PUBLISHABLE_KEY": "pk_live_abc123",
    "STRIPE_WEBHOOK_SECRET": "whsec_live_abc123",
}
RAZORPAY_TEST = {
    "RAZORPAY_KEY_ID": "rzp_test_abc123",
    "RAZORPAY_KEY_SECRET": "secret123",
    "RAZORPAY_WEBHOOK_SECRET": "hooksecret123",
}


def _getter(env: dict[str, str]):
    return lambda name: env.get(name, "")


class FakeGet:
    def __init__(self, response: tuple[int, Any] | Exception) -> None:
        self.response = response
        self.calls: list[tuple[str, dict[str, str], float]] = []

    def __call__(self, url: str, headers: dict[str, str], timeout: float):
        self.calls.append((url, headers, timeout))
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


# --------------------------------------------------------------------------- #
# Stripe
# --------------------------------------------------------------------------- #


def test_stripe_missing_keys_skip_without_network() -> None:
    fake = FakeGet((200, {}))
    result = harness.check_stripe(_getter({}), fake)
    assert result.status == harness.SKIP
    assert result.detail == (
        "not configured (missing STRIPE_SECRET_KEY, "
        "STRIPE_PUBLISHABLE_KEY, STRIPE_WEBHOOK_SECRET)"
    )
    assert fake.calls == []

    partial = harness.check_stripe(
        _getter({"STRIPE_SECRET_KEY": "sk_test_x"}), fake
    )
    assert partial.status == harness.SKIP
    assert "STRIPE_SECRET_KEY" not in partial.detail
    assert "STRIPE_PUBLISHABLE_KEY" in partial.detail
    assert fake.calls == []


def test_stripe_test_keys_authenticate_read_only() -> None:
    fake = FakeGet((200, {"object": "balance", "livemode": False}))
    result = harness.check_stripe(_getter(STRIPE_TEST), fake)
    assert result.status == harness.PASS
    assert result.gateway == "stripe"
    assert result.detail == (
        "test keys authenticated read-only "
        "(GET /v1/balance, livemode=false)."
    )
    # The credential never appears in the reported detail.
    assert "sk_test_abc123" not in result.detail
    [(url, headers, timeout)] = fake.calls
    assert url == "https://api.stripe.com/v1/balance"
    assert headers["Authorization"] == "Bearer sk_test_abc123"
    assert timeout == 15.0


def test_stripe_rejects_mode_mismatch_bad_prefix_and_live_without_flag() -> None:
    fake = FakeGet((200, {"object": "balance", "livemode": False}))

    mismatch = {
        **STRIPE_TEST,
        "STRIPE_PUBLISHABLE_KEY": "pk_live_wrong",
    }
    bad = harness.check_stripe(_getter(mismatch), fake)
    assert bad.status == harness.FAIL
    assert "key mode mismatch" in bad.detail
    assert "pk_test_" in bad.detail
    assert fake.calls == []

    bad_webhook = {**STRIPE_TEST, "STRIPE_WEBHOOK_SECRET": "not-a-whsec"}
    assert harness.check_stripe(_getter(bad_webhook), fake).status == harness.FAIL

    bad_secret = {**STRIPE_TEST, "STRIPE_SECRET_KEY": "rk_test_key"}
    bad_secret_result = harness.check_stripe(_getter(bad_secret), fake)
    assert bad_secret_result.status == harness.FAIL
    assert "sk_test_ or sk_live_" in bad_secret_result.detail

    live = harness.check_stripe(_getter(STRIPE_LIVE), fake)
    assert live.status == harness.FAIL
    assert "--allow-live" in live.detail
    assert fake.calls == []

    # With the explicit flag, a live key must still agree with livemode=true.
    allowed_fake = FakeGet((200, {"object": "balance", "livemode": True}))
    allowed = harness.check_stripe(
        _getter(STRIPE_LIVE), allowed_fake, allow_live=True
    )
    assert allowed.status == harness.PASS
    assert "live keys authenticated read-only" in allowed.detail


def test_stripe_fails_on_wrong_mode_body_http_error_or_transport_error() -> None:
    # A test-prefixed key talking to a live-mode account is a failure.
    wrong_mode = harness.check_stripe(
        _getter(STRIPE_TEST), FakeGet((200, {"object": "balance", "livemode": True}))
    )
    assert wrong_mode.status == harness.FAIL
    assert "disagrees with key prefix test" in wrong_mode.detail

    unauthorized = harness.check_stripe(
        _getter(STRIPE_TEST), FakeGet((401, {"error": {"message": "bad key"}}))
    )
    assert unauthorized.status == harness.FAIL
    assert "HTTP 401" in unauthorized.detail

    unexpected = harness.check_stripe(
        _getter(STRIPE_TEST), FakeGet((200, {"object": "customer"}))
    )
    assert unexpected.status == harness.FAIL
    assert "unexpected body" in unexpected.detail

    timed_out = harness.check_stripe(
        _getter(STRIPE_TEST), FakeGet(TimeoutError("timed out"))
    )
    assert timed_out.status == harness.FAIL
    assert "TimeoutError" in timed_out.detail

    # Network failures never leak the key into the message.
    for result in (unauthorized, unexpected, timed_out):
        assert "sk_test_abc123" not in result.detail


# --------------------------------------------------------------------------- #
# Razorpay
# --------------------------------------------------------------------------- #


def test_razorpay_skip_pass_and_failures() -> None:
    fake = FakeGet((200, {"entity": "collection", "count": 0, "items": []}))
    skipped = harness.check_razorpay(_getter({}), fake)
    assert skipped.status == harness.SKIP
    assert "RAZORPAY_KEY_ID" in skipped.detail
    assert fake.calls == []

    ok = harness.check_razorpay(_getter(RAZORPAY_TEST), fake)
    assert ok.status == harness.PASS
    assert ok.detail == (
        "test keys authenticated read-only (GET /v1/payments?count=1)."
    )
    [(url, headers, _)] = fake.calls
    assert url == "https://api.razorpay.com/v1/payments?count=1"
    expected = base64.b64encode(b"rzp_test_abc123:secret123").decode("ascii")
    assert headers["Authorization"] == f"Basic {expected}"
    assert "secret123" not in ok.detail

    bad_key = harness.check_razorpay(
        _getter({**RAZORPAY_TEST, "RAZORPAY_KEY_ID": "rzp_unknown"}), fake
    )
    assert bad_key.status == harness.FAIL
    assert "rzp_test_ or rzp_live_" in bad_key.detail

    live = harness.check_razorpay(
        _getter({**RAZORPAY_TEST, "RAZORPAY_KEY_ID": "rzp_live_abc123"}), fake
    )
    assert live.status == harness.FAIL
    assert "--allow-live" in live.detail

    server_error = harness.check_razorpay(
        _getter(RAZORPAY_TEST), FakeGet((500, {"error": {"code": "SERVER_ERROR"}}))
    )
    assert server_error.status == harness.FAIL
    assert "HTTP 500" in server_error.detail

    unexpected = harness.check_razorpay(
        _getter(RAZORPAY_TEST), FakeGet((200, {"entity": "payment"}))
    )
    assert unexpected.status == harness.FAIL
    assert "unexpected body" in unexpected.detail


# --------------------------------------------------------------------------- #
# CLI / environment / exit codes
# --------------------------------------------------------------------------- #


def test_cli_exit_codes_cover_pass_skip_and_fail() -> None:
    fake_ok = FakeGet((200, {"object": "balance", "livemode": False}))
    # Keys absent: nothing failed, but verification is still user-gated.
    assert harness.run(["--gateway", "stripe"], get=fake_ok, env={}) == 2

    # Configured and valid: PASS.
    fake_calls = FakeGet((200, {"object": "balance", "livemode": False}))
    assert (
        harness.run(["--gateway", "stripe"], get=fake_calls, env=STRIPE_TEST)
        == 0
    )
    assert len(fake_calls.calls) == 1

    # Misconfigured: FAIL.
    broken = {**STRIPE_TEST, "STRIPE_PUBLISHABLE_KEY": "pk_live_wrong"}
    assert harness.run(["--gateway", "stripe"], get=fake_ok, env=broken) == 1


def test_cli_json_output_is_machine_readable(capsys: pytest.CaptureFixture[str]) -> None:
    fake = FakeGet((200, {"object": "balance", "livemode": False}))
    code = harness.run(
        ["--gateway", "stripe", "--json"], get=fake, env=STRIPE_TEST
    )
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload == [
        {
            "gateway": "stripe",
            "status": "PASS",
            "detail": (
                "test keys authenticated read-only "
                "(GET /v1/balance, livemode=false)."
            ),
        }
    ]


def test_env_file_parsing_and_process_precedence(tmp_path: Path) -> None:
    env_file = tmp_path / "psp.env"
    env_file.write_text(
        "\n".join(
            [
                "# comment",
                "",
                "STRIPE_SECRET_KEY=sk_test_from_file  # inline comment",
                "STRIPE_PUBLISHABLE_KEY=\"pk_test_quoted\"",
                "STRIPE_WEBHOOK_SECRET='whsec_single'",
                "NOT_A_PAIR",
                "RAZORPAY_KEY_ID=rzp_test_file",
            ]
        ),
        encoding="utf-8",
    )
    getenv = harness.resolve_env(
        {"STRIPE_SECRET_KEY": "sk_test_from_process"}, str(env_file)
    )
    # Process environment wins over the file...
    assert getenv("STRIPE_SECRET_KEY") == "sk_test_from_process"
    # ...other values come from the file, with quotes/comments stripped.
    assert getenv("STRIPE_PUBLISHABLE_KEY") == "pk_test_quoted"
    assert getenv("STRIPE_WEBHOOK_SECRET") == "whsec_single"
    assert getenv("RAZORPAY_KEY_ID") == "rzp_test_file"
    assert getenv("MISSING_VARIABLE") == ""
