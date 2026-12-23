"""Tests for the deploy-host production preflight helper.

These are offline tests: no Docker, no network, and no provider credentials
are needed. They cover env parsing, provider key-mode checks, origin/email/
backup validation, TLS file checks, runtime-file generation, and a regression
guard that the production compose file passes every runtime variable the
backend and worker now require.
"""

from __future__ import annotations

import importlib.util
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SCRIPT = _REPO_ROOT / "infra" / "deploy" / "prod_preflight.py"
_spec = importlib.util.spec_from_file_location("prod_preflight", _SCRIPT)
assert _spec is not None and _spec.loader is not None
preflight = importlib.util.module_from_spec(_spec)
sys.modules["prod_preflight"] = preflight
_spec.loader.exec_module(preflight)


def _valid_env() -> dict[str, str]:
    return {
        "JWT_SECRET": "j" * 64,
        "PAYMENT_WEBHOOK_SECRET": "p" * 64,
        "POSTGRES_PASSWORD": "d" * 24,
        "METRICS_SCRAPE_TOKEN": "m" * 32,
        "WEBHOOK_SECRET_ENCRYPTION_KEY": "e" * 64,
        "GATEWAY_DEFAULT": "stripe",
        "STRIPE_SECRET_KEY": "sk_test_abc123",
        "STRIPE_PUBLISHABLE_KEY": "pk_test_abc123",
        "STRIPE_WEBHOOK_SECRET": "whsec_abc123",
        "CORS_ORIGINS": "https://billing.acme-demo.org",
        "RESET_BASE_URL": "https://billing.acme-demo.org/reset-password",
        "SMTP_HOST": "smtp.mailprovider.org",
        "SMTP_PORT": "587",
        "SMTP_USER": "billing@acme-demo.org",
        "SMTP_PASSWORD": "supersecretpassword",
        "SMTP_TLS": "starttls",
        "EMAIL_FROM": "billing@acme-demo.org",
        "BACKUP_S3_BUCKET": "acme-brightloop-backups",
        "BACKUP_S3_ACCESS_KEY_ID": "accesskeyvalue123",
        "BACKUP_S3_SECRET_ACCESS_KEY": "s3secretvalue1234567890",
        "BACKUP_ENCRYPTION_PASSPHRASE": "long-random-passphrase-1234567890",
        "ALERT_EMAIL_TO": "ops@acme-demo.org",
        "ALERT_SMTP_SMARTHOST": "smtp.mailprovider.org:587",
        "ALERT_PAGING_WEBHOOK_URL": "https://pager.acme-demo.org/hook",
        "ALERT_PAGING_WEBHOOK_SECRET": "pagingsecretvalue1234567890",
    }


def _write_env(path: Path, env: dict[str, str]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "\n".join(f"{key}={value}" for key, value in env.items()) + "\n",
        encoding="utf-8",
    )
    return path


def _run(
    tmp_path: Path,
    env: dict[str, str],
    *,
    allow_bootstrap_certs: bool = True,
    write_runtime: bool = True,
    extra: list[str] | None = None,
) -> tuple[int, str]:
    infra_dir = tmp_path / "infra"
    env_file = _write_env(infra_dir / ".env", env)
    token_file = infra_dir / "monitoring" / "scrape-token"
    certs_dir = tmp_path / "certs"
    if not write_runtime:
        token_file.parent.mkdir(parents=True, exist_ok=True)
        token_file.write_text(env.get("METRICS_SCRAPE_TOKEN", "") + "\n", encoding="utf-8")
    args = [
        "--env-file",
        str(env_file),
        "--certs-dir",
        str(certs_dir),
        "--scrape-token-file",
        str(token_file),
        "--infra-dir",
        str(infra_dir),
        "--no-compose-check",
    ]
    if write_runtime:
        args.append("--write-runtime-files")
    if allow_bootstrap_certs:
        args.append("--allow-bootstrap-certs")
    if extra:
        args.extend(extra)
    code = preflight.main(args)
    return code, ""


def _failures(findings: list[Any]) -> list[str]:
    return [f"{f.check}: {f.message}" for f in findings if f.status == preflight.FAIL]


def _warnings(findings: list[Any]) -> list[str]:
    return [f"{f.check}: {f.message}" for f in findings if f.status == preflight.WARN]


def test_env_parser_handles_quotes_comments_and_exports(tmp_path: Path) -> None:
    path = tmp_path / ".env"
    path.write_text(
        "\n".join(
            [
                "# comment",
                "",
                "export JWT_SECRET='quoted secret'",
                'STRIPE_SECRET_KEY="sk_test_quoted"',
                "SMTP_PORT=587 # inline comment",
                "BROKEN LINE",
                "1BAD=value",
            ]
        ),
        encoding="utf-8",
    )
    env = preflight.load_env_file(path)
    assert env["JWT_SECRET"] == "quoted secret"
    assert env["STRIPE_SECRET_KEY"] == "sk_test_quoted"
    assert env["SMTP_PORT"] == "587"
    assert "BROKEN LINE" not in env
    assert "1BAD" not in env


def test_valid_test_mode_env_passes_and_writes_runtime_token(tmp_path: Path) -> None:
    env = _valid_env()
    code, _ = _run(tmp_path, env)
    assert code == 0
    token_file = tmp_path / "infra" / "monitoring" / "scrape-token"
    assert token_file.read_text(encoding="utf-8").strip() == env["METRICS_SCRAPE_TOKEN"]
    assert (tmp_path / "infra" / "certs" / "acme").is_dir()

    findings = preflight.validate_env(
        env,
        scrape_token_file=token_file,
        check_compose=False,
        certs_dir=tmp_path / "certs",
        allow_bootstrap_certs=True,
    )
    assert _failures(findings) == []


def test_missing_or_placeholder_core_secrets_fail(tmp_path: Path) -> None:
    env = _valid_env()
    env["JWT_SECRET"] = "change-me-to-a-long-random-string"
    findings = preflight.validate_env(env, check_compose=False)
    assert any("JWT_SECRET" in msg for msg in _failures(findings))

    env = _valid_env()
    env["WEBHOOK_SECRET_ENCRYPTION_KEY"] = ""
    findings = preflight.validate_env(env, check_compose=False)
    assert any("WEBHOOK_SECRET_ENCRYPTION_KEY" in msg for msg in _failures(findings))

    env = _valid_env()
    env["WEBHOOK_SECRET_ENCRYPTION_KEY"] = env["JWT_SECRET"]
    findings = preflight.validate_env(env, check_compose=False)
    assert any("distinct from JWT_SECRET" in msg for msg in _failures(findings))

    env = _valid_env()
    env["POSTGRES_PASSWORD"] = "brightloop"
    findings = preflight.validate_env(env, check_compose=False)
    assert any("POSTGRES_PASSWORD" in msg for msg in _failures(findings))


def test_gateway_validation_covers_missing_mismatched_and_live_keys() -> None:
    env = _valid_env()
    env["GATEWAY_DEFAULT"] = "mock"
    assert any("GATEWAY_DEFAULT" in msg for msg in _failures(preflight.validate_gateway(env)))

    env = _valid_env()
    env["STRIPE_PUBLISHABLE_KEY"] = "pk_live_wrong"
    assert any("mode does not match" in msg for msg in _failures(preflight.validate_gateway(env)))

    env = _valid_env()
    env["STRIPE_WEBHOOK_SECRET"] = "not-a-whsec"
    assert any("whsec_" in msg for msg in _failures(preflight.validate_gateway(env)))

    env = _valid_env()
    env["STRIPE_SECRET_KEY"] = "sk_live_abc123"
    env["STRIPE_PUBLISHABLE_KEY"] = "pk_live_abc123"
    findings = preflight.validate_gateway(env)
    assert _failures(findings) == []
    assert any("LIVE keys" in msg for msg in _warnings(findings))

    env = _valid_env()
    env["GATEWAY_DEFAULT"] = "razorpay"
    env["RAZORPAY_KEY_ID"] = "rzp_test_abc123"
    env["RAZORPAY_KEY_SECRET"] = "rzp_secret"
    env["RAZORPAY_WEBHOOK_SECRET"] = "rzp_hook"
    findings = preflight.validate_gateway(env)
    assert _failures(findings) == []
    assert any("test mode" in f.message for f in findings if f.status == preflight.PASS)


def test_origins_and_reset_url_must_agree_over_https() -> None:
    env = _valid_env()
    env["CORS_ORIGINS"] = "http://localhost:5173"
    env["RESET_BASE_URL"] = "http://localhost:5173/reset-password"
    messages = " | ".join(_failures(preflight.validate_origins(env)[0]))
    assert "https" in messages and "localhost" in messages

    env = _valid_env()
    env["CORS_ORIGINS"] = "https://billing.example.com"
    env["RESET_BASE_URL"] = "https://billing.example.com/reset-password"
    messages = " | ".join(_failures(preflight.validate_origins(env)[0]))
    assert "example" in messages

    env = _valid_env()
    env["RESET_BASE_URL"] = "https://other.acme-demo.org/reset-password"
    messages = " | ".join(_failures(preflight.validate_origins(env)[0]))
    assert "does not match CORS_ORIGINS" in messages

    env = _valid_env()
    env["RESET_BASE_URL"] = ""
    assert any(
        "RESET_BASE_URL is missing" in msg
        for msg in _failures(preflight.validate_origins(env)[0])
    )


def test_email_rejects_mailpit_placeholders_and_missing_auth() -> None:
    env = _valid_env()
    env["SMTP_HOST"] = "mailpit"
    assert any("local/example" in msg for msg in _failures(preflight.validate_email(env)))

    env = _valid_env()
    env["SMTP_HOST"] = "smtp.example.com"
    assert any("local/example" in msg for msg in _failures(preflight.validate_email(env)))

    env = _valid_env()
    env["SMTP_PASSWORD"] = ""
    assert any("SMTP_PASSWORD" in msg for msg in _failures(preflight.validate_email(env)))

    env = _valid_env()
    env["EMAIL_FROM"] = "billing@brightloop.invalid"
    assert any("EMAIL_FROM" in msg for msg in _failures(preflight.validate_email(env)))


def test_backup_and_alert_configuration_checks() -> None:
    env = _valid_env()
    env["BACKUP_S3_BUCKET"] = ""
    findings = preflight.validate_backup(env)
    assert _failures(findings) == []
    assert any("BACKUP_S3_BUCKET" in f.message for f in findings if f.status == preflight.WARN)

    env = _valid_env()
    env["BACKUP_ENCRYPTION_PASSPHRASE"] = ""
    assert any(
        "BACKUP_ENCRYPTION_PASSPHRASE" in msg
        for msg in _failures(preflight.validate_backup(env))
    )

    env = _valid_env()
    env["ALERT_WEBHOOK_URL"] = "http://backend:8000/api/v1/alerts/webhook"
    env["ALERT_WEBHOOK_TOKEN"] = ""
    assert any(
        "ALERT_WEBHOOK_TOKEN" in msg for msg in _failures(preflight.validate_alerts(env))
    )

    env = _valid_env()
    env["ALERT_PAGING_WEBHOOK_URL"] = "http://pager.acme-demo.org/hook"
    assert any(
        "https://" in msg for msg in _failures(preflight.validate_alerts(env))
    )

    env = _valid_env()
    for key in (
        "ALERT_EMAIL_TO",
        "ALERT_SMTP_SMARTHOST",
        "ALERT_PAGING_WEBHOOK_URL",
        "ALERT_PAGING_WEBHOOK_SECRET",
    ):
        env[key] = ""
    findings = preflight.validate_alerts(env)
    assert _failures(findings) == []
    assert any("Alertmanager delivery" in f.message for f in findings)


def test_runtime_scrape_token_must_match_metrics_token(tmp_path: Path) -> None:
    env = _valid_env()
    token_file = tmp_path / "scrape-token"
    token_file.write_text("different-token\n", encoding="utf-8")
    findings = preflight.validate_runtime_files(env, token_file)
    assert any("does not match" in msg for msg in _failures(findings))

    token_file.unlink()
    findings = preflight.validate_runtime_files(env, token_file)
    assert any("is missing" in msg for msg in _failures(findings))


def test_certificate_domain_matching_supports_one_level_wildcard() -> None:
    assert preflight.host_matches_cert("billing.acme-demo.org", ["billing.acme-demo.org"])
    assert preflight.host_matches_cert("billing.acme-demo.org", ["*.acme-demo.org"])
    assert not preflight.host_matches_cert("a.b.acme-demo.org", ["*.acme-demo.org"])
    assert not preflight.host_matches_cert("evil-acme-demo.org", ["*.acme-demo.org"])
    assert not preflight.host_matches_cert("billing.acme-demo.org", ["other.org"])


def test_missing_cert_fails_public_mode_but_warns_in_bootstrap(tmp_path: Path) -> None:
    public = preflight.validate_tls(tmp_path / "certs", "billing.acme-demo.org")
    assert any(f.status == preflight.FAIL for f in public)
    bootstrap = preflight.validate_tls(
        tmp_path / "certs", "billing.acme-demo.org", allow_bootstrap_certs=True
    )
    assert not _failures(bootstrap)
    assert any(f.status == preflight.WARN for f in bootstrap)


@pytest.mark.skipif(shutil.which("openssl") is None, reason="openssl not installed")
def test_self_signed_and_mismatched_cert_pair_are_rejected(tmp_path: Path) -> None:
    certs = tmp_path / "certs"
    certs.mkdir()
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-nodes",
            "-newkey",
            "rsa:2048",
            "-days",
            "30",
            "-keyout",
            str(certs / "tls.key"),
            "-out",
            str(certs / "tls.crt"),
            "-subj",
            "/CN=billing.acme-demo.org",
            "-addext",
            "subjectAltName=DNS:billing.acme-demo.org",
        ],
        check=True,
        capture_output=True,
    )
    findings = preflight.validate_tls(certs, "billing.acme-demo.org")
    assert any("self-signed" in msg for msg in _failures(findings))
    bootstrap = preflight.validate_tls(
        certs, "billing.acme-demo.org", allow_bootstrap_certs=True
    )
    assert not any("self-signed" in msg for msg in _failures(bootstrap))

    other_key = tmp_path / "other.key"
    subprocess.run(
        ["openssl", "genpkey", "-algorithm", "RSA", "-out", str(other_key)],
        check=True,
        capture_output=True,
    )
    (certs / "tls.key").write_bytes(other_key.read_bytes())
    findings = preflight.validate_tls(
        certs, "billing.acme-demo.org", allow_bootstrap_certs=True
    )
    assert any("do not match" in msg for msg in _failures(findings))


def test_cli_returns_failure_on_bad_env_and_usage_error_is_two(tmp_path: Path) -> None:
    env = _valid_env()
    env["SMTP_HOST"] = ""
    code, _ = _run(tmp_path, env)
    assert code == 1

    missing_code = preflight.main(
        ["--env-file", str(tmp_path / "missing.env"), "--no-compose-check"]
    )
    assert missing_code == 2


def test_production_compose_passes_required_runtime_env_to_backend_and_worker() -> None:
    compose = (_REPO_ROOT / "infra" / "docker-compose.prod.yml").read_text(encoding="utf-8")
    backend = compose.split("\n  backend:\n", 1)[1].split("\n  worker:\n", 1)[0]
    worker = compose.split("\n  worker:\n", 1)[1].split("\n  frontend:\n", 1)[0]
    for name in (
        "GATEWAY_DEFAULT",
        "STRIPE_SECRET_KEY",
        "STRIPE_WEBHOOK_SECRET",
        "STRIPE_PUBLISHABLE_KEY",
        "RAZORPAY_KEY_ID",
        "RAZORPAY_KEY_SECRET",
        "RAZORPAY_WEBHOOK_SECRET",
        "WEBHOOK_SECRET_ENCRYPTION_KEY",
        "ALERT_PAGING_WEBHOOK_URL",
        "ALERT_PAGING_WEBHOOK_SECRET",
    ):
        assert name in backend, f"backend missing {name}"
    for name in (
        "GATEWAY_DEFAULT",
        "STRIPE_SECRET_KEY",
        "STRIPE_WEBHOOK_SECRET",
        "RAZORPAY_KEY_ID",
        "RAZORPAY_KEY_SECRET",
        "RAZORPAY_WEBHOOK_SECRET",
        "WEBHOOK_SECRET_ENCRYPTION_KEY",
        "ALERT_PAGING_WEBHOOK_URL",
        "ALERT_PAGING_WEBHOOK_SECRET",
    ):
        assert name in worker, f"worker missing {name}"


def test_prod_env_example_documents_every_required_setting() -> None:
    example = preflight.load_env_file(_REPO_ROOT / "infra" / "prod.env.example")
    for name in (
        "GATEWAY_DEFAULT",
        "WEBHOOK_SECRET_ENCRYPTION_KEY",
        "STRIPE_PUBLISHABLE_KEY",
        "RESET_BASE_URL",
        "ALERT_PAGING_WEBHOOK_URL",
        "ALERT_PAGING_WEBHOOK_SECRET",
        "BACKUP_S3_BUCKET",
        "BACKUP_ENCRYPTION_PASSPHRASE",
    ):
        assert name in example, f"prod.env.example missing {name}"
    # The untouched template must fail preflight rather than look deployable.
    findings = preflight.validate_env(
        example, check_compose=False, allow_bootstrap_certs=True
    )
    assert _failures(findings)
