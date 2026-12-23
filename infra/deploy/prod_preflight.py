#!/usr/bin/env python3
"""Preflight checks for a public Brightloop production deployment.

Runs on the deploy host before ``infra/deploy/deploy.sh`` touches Docker. It
is deliberately read-only by default (except the optional
``--write-runtime-files`` flag, which creates gitignored runtime files) and
uses only the Python standard library plus ``openssl``/``docker`` when
available.

What it checks
--------------
- required production secrets exist, are long enough and are not template
  placeholders;
- ``GATEWAY_DEFAULT`` is a real provider with matching test/live key modes
  (Stripe needs secret + publishable + webhook secret; Razorpay needs id,
  key secret and webhook secret);
- ``CORS_ORIGINS`` and ``RESET_BASE_URL`` are HTTPS and agree on one public
  hostname (no localhost or example domains);
- SMTP is configured for a real provider (not Mailpit/localhost);
- encrypted off-site backup settings are complete when a bucket is set;
- optional alert delivery/paging settings are internally consistent;
- ``infra/monitoring/scrape-token`` matches ``METRICS_SCRAPE_TOKEN``;
- the TLS certificate/key pair exists, is not self-signed (unless
  ``--allow-bootstrap-certs``), is valid for at least 14 more days, covers
  the public hostname and matches the private key;
- ``docker compose -f docker-compose.prod.yml config --quiet`` accepts the
  resolved file and environment.

Exit code is 0 when no FAIL finding exists (warnings are allowed), 1 when at
least one FAIL exists, and 2 for an unreadable/missing env file or bad CLI
usage. Nothing here contacts payment providers or changes the application.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

INFRA_DIR = Path(__file__).resolve().parents[1]
DEFAULT_ENV_FILE = INFRA_DIR / ".env"
DEFAULT_CERTS_DIR = INFRA_DIR / "certs"
DEFAULT_SCRAPE_TOKEN_FILE = INFRA_DIR / "monitoring" / "scrape-token"

PASS = "PASS"
WARN = "WARN"
FAIL = "FAIL"

MIN_CERT_DAYS = 14
CERT_CHECK_SECONDS = MIN_CERT_DAYS * 24 * 60 * 60

# Substrings that mark a template/development value rather than a real one.
PLACEHOLDER_MARKERS = (
    "<",
    ">",
    "change-me",
    "changeme",
    "placeholder",
    "example.com",
    "example.org",
    "example.net",
    "example.invalid",
    ".invalid",
    "dev-only",
    "your-",
    "todo",
)
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "0.0.0.0", "brightloop.test"}


@dataclass(frozen=True)
class Finding:
    status: str
    check: str
    message: str


def load_env_file(path: str | Path) -> dict[str, str]:
    """Parse simple KEY=VALUE lines; quoted values and inline comments work."""
    values: dict[str, str] = {}
    with open(path, encoding="utf-8-sig") as handle:
        for raw in handle:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[len("export ") :].lstrip()
            if "=" not in line:
                continue
            key, _, raw_value = line.partition("=")
            key = key.strip()
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
                continue
            values[key] = _parse_env_value(raw_value)
    return values


def _parse_env_value(raw: str) -> str:
    value = raw.strip()
    if value[:1] in ("'", '"'):
        quote = value[0]
        end = value.find(quote, 1)
        if end != -1:
            return value[1:end]
    # Unquoted inline comments in the templates use "  #".
    if " #" in value:
        value = value.split(" #", 1)[0]
    elif "\t#" in value:
        value = value.split("\t#", 1)[0]
    return value.strip()


def is_placeholder(value: str) -> bool:
    lowered = value.strip().lower()
    if not lowered or lowered in ("brightloop", "secret", "password", "admin"):
        return True
    return any(marker in lowered for marker in PLACEHOLDER_MARKERS)


def _secret_problem(
    env: dict[str, str], name: str, *, min_len: int = 32
) -> str | None:
    value = env.get(name, "").strip()
    if not value:
        return f"{name} is missing"
    if is_placeholder(value):
        return f"{name} still contains a template/placeholder value"
    if len(value) < min_len:
        return f"{name} is shorter than {min_len} characters"
    return None


def _result(
    check: str,
    errors: list[str],
    success: str,
    *,
    warnings: list[str] | None = None,
) -> list[Finding]:
    findings: list[Finding] = []
    for warning in warnings or []:
        findings.append(Finding(WARN, check, warning))
    for error in errors:
        findings.append(Finding(FAIL, check, error))
    if not errors and not warnings:
        findings.append(Finding(PASS, check, success))
    return findings


def validate_core(env: dict[str, str]) -> list[Finding]:
    errors: list[str] = []
    for name, min_len in (
        ("JWT_SECRET", 32),
        ("PAYMENT_WEBHOOK_SECRET", 32),
        ("POSTGRES_PASSWORD", 16),
        ("METRICS_SCRAPE_TOKEN", 16),
        ("WEBHOOK_SECRET_ENCRYPTION_KEY", 32),
    ):
        problem = _secret_problem(env, name, min_len=min_len)
        if problem:
            errors.append(problem)

    encryption_key = env.get("WEBHOOK_SECRET_ENCRYPTION_KEY", "").strip()
    if encryption_key and encryption_key == env.get("JWT_SECRET", "").strip():
        errors.append(
            "WEBHOOK_SECRET_ENCRYPTION_KEY must be distinct from JWT_SECRET"
        )
    return _result("secrets", errors, "required production secrets populated")


def validate_gateway(env: dict[str, str]) -> list[Finding]:
    errors: list[str] = []
    warnings: list[str] = []
    gateway = env.get("GATEWAY_DEFAULT", "").strip().lower()
    if gateway not in ("stripe", "razorpay"):
        return [
            Finding(
                FAIL,
                "gateway",
                "GATEWAY_DEFAULT must be 'stripe' or 'razorpay' "
                f"(got {gateway or 'empty'!r})",
            )
        ]

    if gateway == "stripe":
        secret = env.get("STRIPE_SECRET_KEY", "").strip()
        publishable = env.get("STRIPE_PUBLISHABLE_KEY", "").strip()
        webhook = env.get("STRIPE_WEBHOOK_SECRET", "").strip()
        if secret.startswith("sk_test_"):
            mode = "test"
        elif secret.startswith("sk_live_"):
            mode = "live"
        else:
            errors.append(
                "STRIPE_SECRET_KEY must start with sk_test_ or sk_live_"
            )
            mode = ""
        if not publishable:
            errors.append(
                "STRIPE_PUBLISHABLE_KEY is required for Stripe Elements "
                "(pk_test_... or pk_live_...)"
            )
        elif mode and not publishable.startswith(
            "pk_test_" if mode == "test" else "pk_live_"
        ):
            errors.append(
                "STRIPE_PUBLISHABLE_KEY mode does not match STRIPE_SECRET_KEY "
                f"({mode})"
            )
        if not webhook.startswith("whsec_"):
            errors.append("STRIPE_WEBHOOK_SECRET must start with whsec_")
        if mode == "live":
            warnings.append(
                "Stripe LIVE keys are configured; real money can move. "
                "Use sk_test_/pk_test_ keys for a portfolio/staging deployment."
            )
    else:
        key_id = env.get("RAZORPAY_KEY_ID", "").strip()
        if key_id.startswith("rzp_test_"):
            mode = "test"
        elif key_id.startswith("rzp_live_"):
            mode = "live"
        else:
            errors.append(
                "RAZORPAY_KEY_ID must start with rzp_test_ or rzp_live_"
            )
            mode = ""
        if not env.get("RAZORPAY_KEY_SECRET", "").strip():
            errors.append("RAZORPAY_KEY_SECRET is missing")
        if not env.get("RAZORPAY_WEBHOOK_SECRET", "").strip():
            errors.append("RAZORPAY_WEBHOOK_SECRET is missing")
        if mode == "live":
            warnings.append(
                "Razorpay LIVE keys are configured; real money can move."
            )

    message = f"gateway {gateway} configured"
    if mode == "test":
        message += " in test mode"
    return _result("gateway", errors, message, warnings=warnings)


def _origin_host(origin: str) -> tuple[str | None, str | None]:
    parsed = urlsplit(origin)
    if parsed.scheme != "https":
        return None, f"origin {origin!r} must use https://"
    if not parsed.hostname:
        return None, f"origin {origin!r} has no hostname"
    if parsed.path not in ("", "/"):
        return None, f"origin {origin!r} must not include a path"
    host = parsed.hostname.lower()
    if host in LOCAL_HOSTS or host.endswith(".localhost"):
        return None, f"origin {origin!r} points at localhost"
    if is_placeholder(host):
        return None, f"origin {origin!r} still uses an example/invalid hostname"
    return host, None


def validate_origins(env: dict[str, str]) -> tuple[list[Finding], str | None]:
    errors: list[str] = []
    raw = env.get("CORS_ORIGINS", "").strip()
    origins = [item.strip() for item in raw.split(",") if item.strip()]
    if not origins:
        errors.append("CORS_ORIGINS is missing")
    hosts: list[str] = []
    for origin in origins:
        host, problem = _origin_host(origin)
        if problem:
            errors.append(problem)
        elif host:
            hosts.append(host)
    if len(set(hosts)) > 1:
        errors.append(
            "CORS_ORIGINS lists multiple hosts; RESET_BASE_URL needs one "
            "canonical public host"
        )
    domain = hosts[0] if hosts else None

    reset_url = env.get("RESET_BASE_URL", "").strip()
    if not reset_url:
        errors.append(
            "RESET_BASE_URL is missing (set it to https://<your-domain>/reset-password)"
        )
    else:
        parsed = urlsplit(reset_url)
        if parsed.scheme != "https":
            errors.append("RESET_BASE_URL must use https://")
        if not parsed.hostname:
            errors.append("RESET_BASE_URL has no hostname")
        else:
            reset_host = parsed.hostname.lower()
            if reset_host in LOCAL_HOSTS or is_placeholder(reset_host):
                errors.append(
                    "RESET_BASE_URL still points at localhost/example"
                )
            elif domain and reset_host != domain:
                errors.append(
                    "RESET_BASE_URL host does not match CORS_ORIGINS "
                    f"({reset_host} != {domain})"
                )
    return (
        _result("origins", errors, "public HTTPS origin and reset URL agree"),
        domain,
    )


def validate_email(env: dict[str, str]) -> list[Finding]:
    errors: list[str] = []
    host = env.get("SMTP_HOST", "").strip()
    if not host:
        errors.append("SMTP_HOST is missing (email disabled)")
    elif host.lower() in ("mailpit", "localhost", "127.0.0.1") or is_placeholder(
        host
    ):
        errors.append(f"SMTP_HOST {host!r} is a local/example host")
    port_raw = env.get("SMTP_PORT", "").strip()
    try:
        port = int(port_raw)
        if not 1 <= port <= 65535:
            raise ValueError
    except ValueError:
        errors.append("SMTP_PORT must be an integer between 1 and 65535")
    tls = env.get("SMTP_TLS", "").strip().lower()
    if tls not in ("none", "starttls", "ssl"):
        errors.append("SMTP_TLS must be none, starttls or ssl")
    if tls in ("starttls", "ssl"):
        if not env.get("SMTP_USER", "").strip():
            errors.append("SMTP_USER is required when SMTP_TLS uses TLS/auth")
        password = env.get("SMTP_PASSWORD", "").strip()
        if not password or is_placeholder(password):
            errors.append("SMTP_PASSWORD is missing or a placeholder")
    from_addr = env.get("EMAIL_FROM", "").strip()
    if "@" not in from_addr or is_placeholder(from_addr):
        errors.append("EMAIL_FROM must be a real sender address")
    return _result("email", errors, "SMTP provider configured")


def validate_backup(env: dict[str, str]) -> list[Finding]:
    errors: list[str] = []
    bucket = env.get("BACKUP_S3_BUCKET", "").strip()
    if not bucket or is_placeholder(bucket):
        return [
            Finding(
                WARN,
                "backup",
                "BACKUP_S3_BUCKET is unset; only the local backup volume runs. "
                "Configure an encrypted S3-compatible bucket for a complete "
                "off-site backup.",
            )
        ]
    if not env.get("BACKUP_S3_ACCESS_KEY_ID", "").strip() or is_placeholder(
        env.get("BACKUP_S3_ACCESS_KEY_ID", "")
    ):
        errors.append("BACKUP_S3_ACCESS_KEY_ID is missing or a placeholder")
    if not env.get("BACKUP_S3_SECRET_ACCESS_KEY", "").strip() or is_placeholder(
        env.get("BACKUP_S3_SECRET_ACCESS_KEY", "")
    ):
        errors.append("BACKUP_S3_SECRET_ACCESS_KEY is missing or a placeholder")
    passphrase = env.get("BACKUP_ENCRYPTION_PASSPHRASE", "").strip()
    if not passphrase:
        errors.append(
            "BACKUP_ENCRYPTION_PASSPHRASE is mandatory when BACKUP_S3_BUCKET is set"
        )
    elif is_placeholder(passphrase) or len(passphrase) < 20:
        errors.append("BACKUP_ENCRYPTION_PASSPHRASE is too weak (use 20+ random chars)")
    return _result("backup", errors, "encrypted off-site backup configured")


def validate_alerts(env: dict[str, str]) -> list[Finding]:
    errors: list[str] = []
    warnings: list[str] = []
    webhook_url = env.get("ALERT_WEBHOOK_URL", "").strip()
    webhook_token = env.get("ALERT_WEBHOOK_TOKEN", "").strip()
    if webhook_url and not webhook_token:
        errors.append("ALERT_WEBHOOK_TOKEN is required when ALERT_WEBHOOK_URL is set")
    email_to = env.get("ALERT_EMAIL_TO", "").strip()
    smarthost = env.get("ALERT_SMTP_SMARTHOST", "").strip()
    if email_to and not smarthost:
        errors.append(
            "ALERT_SMTP_SMARTHOST is required when ALERT_EMAIL_TO is set"
        )
    if not (webhook_url or email_to):
        warnings.append(
            "no Alertmanager delivery configured (ALERT_WEBHOOK_URL or "
            "ALERT_EMAIL_TO); alerts will be stored only in the log if at all"
        )
    elif email_to and is_placeholder(email_to):
        errors.append("ALERT_EMAIL_TO must be a real address")

    paging_url = env.get("ALERT_PAGING_WEBHOOK_URL", "").strip()
    if paging_url:
        parsed = urlsplit(paging_url)
        if parsed.scheme != "https":
            errors.append(
                "ALERT_PAGING_WEBHOOK_URL must use https:// in production"
            )
        if not parsed.hostname or parsed.hostname.lower() in LOCAL_HOSTS:
            errors.append("ALERT_PAGING_WEBHOOK_URL must target a public host")
        if is_placeholder(paging_url):
            errors.append("ALERT_PAGING_WEBHOOK_URL still contains a placeholder")
    elif env.get("ALERT_PAGING_WEBHOOK_SECRET", "").strip():
        warnings.append(
            "ALERT_PAGING_WEBHOOK_SECRET is set but ALERT_PAGING_WEBHOOK_URL "
            "is empty; paging stays disabled"
        )
    return _result(
        "alerts",
        errors,
        "alert delivery configured",
        warnings=warnings,
    )


def host_matches_cert(host: str, san_names: list[str]) -> bool:
    host = host.lower().rstrip(".")
    for name in san_names:
        candidate = name.lower().rstrip(".")
        if candidate == host:
            return True
        if candidate.startswith("*."):
            base = candidate[2:]
            if host.endswith("." + base) and host.count(".") == base.count(".") + 1:
                return True
    return False


def _run_openssl(args: list[str], *, timeout: float = 15.0) -> subprocess.CompletedProcess[str] | None:
    try:
        return subprocess.run(
            ["openssl", *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None


def validate_tls(
    certs_dir: Path,
    domain: str | None,
    *,
    allow_bootstrap_certs: bool = False,
) -> list[Finding]:
    errors: list[str] = []
    warnings: list[str] = []
    cert_file = certs_dir / "tls.crt"
    key_file = certs_dir / "tls.key"
    if not cert_file.is_file() or not key_file.is_file():
        message = f"TLS files missing in {certs_dir} (need tls.crt and tls.key)"
        if allow_bootstrap_certs:
            return [Finding(WARN, "tls", f"{message}; bootstrap mode allows it")]
        return [Finding(FAIL, "tls", message)]

    check = _run_openssl(["x509", "-in", str(cert_file), "-noout", "-checkend", str(CERT_CHECK_SECONDS)])
    if check is None:
        warnings.append("openssl not available; skipped certificate expiry/SAN checks")
    elif check.returncode != 0:
        errors.append(
            f"TLS certificate is expired or expires within {MIN_CERT_DAYS} days "
            "(renew before deployment)"
        )
    else:
        subject = _run_openssl(["x509", "-in", str(cert_file), "-noout", "-subject", "-issuer"])
        if subject is None or subject.returncode != 0:
            errors.append("could not parse TLS certificate subject/issuer")
        else:
            lines = subject.stdout.strip().splitlines()
            fields = {}
            for line in lines:
                for prefix in ("subject=", "issuer="):
                    if line.startswith(prefix):
                        fields[prefix[:-1]] = line[len(prefix) :].strip()
            if fields.get("subject") and fields.get("subject") == fields.get("issuer"):
                message = "TLS certificate is self-signed; install a CA-issued certificate"
                if allow_bootstrap_certs:
                    warnings.append(f"{message} (bootstrap mode allows it)")
                else:
                    errors.append(message)
        san_proc = _run_openssl(["x509", "-in", str(cert_file), "-noout", "-ext", "subjectAltName"])
        if san_proc is not None and san_proc.returncode == 0:
            sans = re.findall(r"DNS:([^,\s]+)", san_proc.stdout)
            if not sans:
                errors.append("TLS certificate has no DNS subjectAltName entries")
            elif domain and not host_matches_cert(domain, sans):
                errors.append(
                    f"TLS certificate SAN ({', '.join(sans)}) does not cover {domain}"
                )
    key_pub = _run_openssl(["pkey", "-in", str(key_file), "-pubout"])
    cert_pub = _run_openssl(["x509", "-in", str(cert_file), "-noout", "-pubkey"])
    if key_pub is not None and cert_pub is not None:
        if key_pub.returncode != 0 or cert_pub.returncode != 0:
            errors.append("could not verify TLS certificate/private key pair")
        elif key_pub.stdout.strip() != cert_pub.stdout.strip():
            errors.append("TLS certificate and private key do not match")

    return _result(
        "tls",
        errors,
        "TLS certificate is CA-issued, covers the hostname and matches the key",
        warnings=warnings,
    )


def write_runtime_files(
    env: dict[str, str],
    infra_dir: Path = INFRA_DIR,
    *,
    scrape_token_file: Path | None = None,
) -> None:
    """Create gitignored host-side runtime files the compose stack expects."""
    for directory in (
        infra_dir / "certs",
        infra_dir / "certs" / "acme",
        infra_dir / "offsite-backups",
        infra_dir / "monitoring",
    ):
        directory.mkdir(parents=True, exist_ok=True)
    token = env.get("METRICS_SCRAPE_TOKEN", "").strip()
    if token:
        target = scrape_token_file or (infra_dir / "monitoring" / "scrape-token")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(token + "\n", encoding="utf-8")
        try:
            os.chmod(target, 0o600)
        except OSError:
            pass


def validate_runtime_files(
    env: dict[str, str], scrape_token_file: Path
) -> list[Finding]:
    token = env.get("METRICS_SCRAPE_TOKEN", "").strip()
    if not token:
        return []  # already reported under secrets
    try:
        current = scrape_token_file.read_text(encoding="utf-8").strip()
    except OSError:
        return [
            Finding(
                FAIL,
                "runtime",
                f"{scrape_token_file} is missing; run deploy.sh or "
                "prod_preflight.py --write-runtime-files",
            )
        ]
    if current != token:
        return [
            Finding(
                FAIL,
                "runtime",
                f"{scrape_token_file} does not match METRICS_SCRAPE_TOKEN; "
                "run deploy.sh or prod_preflight.py --write-runtime-files",
            )
        ]
    return [Finding(PASS, "runtime", "monitoring scrape token file matches")]


def validate_compose(env_file: Path, infra_dir: Path = INFRA_DIR) -> list[Finding]:
    compose_file = infra_dir / "docker-compose.prod.yml"
    try:
        proc = subprocess.run(
            [
                "docker",
                "compose",
                "--env-file",
                str(env_file),
                "-f",
                str(compose_file),
                "config",
                "--quiet",
            ],
            cwd=str(infra_dir),
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return [
            Finding(
                WARN,
                "compose",
                "docker compose not available; skipped production compose validation",
            )
        ]
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip().splitlines()
        tail = detail[-1] if detail else f"exit {proc.returncode}"
        return [Finding(FAIL, "compose", f"docker compose config failed: {tail}")]
    return [Finding(PASS, "compose", "production compose file validates")]


def validate_env(
    env: dict[str, str],
    *,
    env_file: Path | None = None,
    certs_dir: Path = DEFAULT_CERTS_DIR,
    scrape_token_file: Path = DEFAULT_SCRAPE_TOKEN_FILE,
    allow_bootstrap_certs: bool = False,
    check_compose: bool = True,
    infra_dir: Path = INFRA_DIR,
) -> list[Finding]:
    findings: list[Finding] = []
    findings.extend(validate_core(env))
    findings.extend(validate_gateway(env))
    origin_findings, domain = validate_origins(env)
    findings.extend(origin_findings)
    findings.extend(validate_email(env))
    findings.extend(validate_backup(env))
    findings.extend(validate_alerts(env))
    findings.extend(validate_tls(certs_dir, domain, allow_bootstrap_certs=allow_bootstrap_certs))
    if scrape_token_file is not None:
        findings.extend(validate_runtime_files(env, scrape_token_file))
    if check_compose and env_file is not None:
        findings.extend(validate_compose(env_file, infra_dir))
    return findings


def _print_findings(findings: list[Finding]) -> None:
    for finding in findings:
        print(f"[{finding.status}] {finding.check}: {finding.message}")
    failures = sum(1 for finding in findings if finding.status == FAIL)
    warnings = sum(1 for finding in findings if finding.status == WARN)
    if failures:
        print(
            f"RESULT: FAILED ({failures} failure(s), {warnings} warning(s)) - "
            "fix the failures above before deploying."
        )
    else:
        print(
            f"RESULT: OK (0 failures, {warnings} warning(s)) - "
            "deployment checks passed."
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--env-file",
        default=str(DEFAULT_ENV_FILE),
        help="production env file (default: infra/.env)",
    )
    parser.add_argument(
        "--certs-dir",
        default=str(DEFAULT_CERTS_DIR),
        help="directory holding tls.crt/tls.key",
    )
    parser.add_argument(
        "--scrape-token-file",
        default=str(DEFAULT_SCRAPE_TOKEN_FILE),
        help="host-side monitoring scrape token file",
    )
    parser.add_argument(
        "--infra-dir",
        default=str(INFRA_DIR),
        help="infra directory containing docker-compose.prod.yml",
    )
    parser.add_argument(
        "--write-runtime-files",
        action="store_true",
        help="create gitignored cert/monitoring/offsite dirs and scrape token",
    )
    parser.add_argument(
        "--allow-bootstrap-certs",
        action="store_true",
        help="allow missing/self-signed certs for first TLS issuance",
    )
    parser.add_argument(
        "--no-compose-check",
        action="store_true",
        help="skip docker compose config validation",
    )
    args = parser.parse_args(argv)

    env_file = Path(args.env_file).resolve()
    infra_dir = Path(args.infra_dir).resolve()
    try:
        env = load_env_file(env_file)
    except OSError as exc:
        print(f"[FAIL] env: cannot read {env_file}: {exc}")
        return 2

    if args.write_runtime_files:
        write_runtime_files(
            env, infra_dir, scrape_token_file=Path(args.scrape_token_file)
        )

    findings = validate_env(
        env,
        env_file=env_file,
        certs_dir=Path(args.certs_dir),
        scrape_token_file=Path(args.scrape_token_file),
        allow_bootstrap_certs=args.allow_bootstrap_certs,
        check_compose=not args.no_compose_check,
        infra_dir=infra_dir,
    )
    _print_findings(findings)
    return 1 if any(f.status == FAIL for f in findings) else 0


if __name__ == "__main__":
    sys.exit(main())
