"""Secrets guard: fail if tracked files contain anything secret-shaped.

Runs in CI (and locally: ``python scripts/check_secrets.py``). Scans
every file git tracks at HEAD for:

- private-key blocks (``BEGIN ... PRIVATE KEY``),
- credential-looking token formats (AWS access keys, Slack tokens,
  Stripe/Razorpay key formats),
- non-empty values assigned to known secret variable names
  (``JWT_SECRET``, ``*_PASSWORD``, ``*_TOKEN``, ``*_SECRET``, ...) in
  any tracked file that is not an example/template.

``*.example`` files are allowed to carry placeholder values by design
(secrets ship only as examples - see docs/DECISIONS.md); everything
else must be clean. The check is deliberately simple and auditable:
it is a guard rail against accidents, not a security scanner product.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

# Files whose whole content is expected to be templates/placeholder data.
EXAMPLE_SUFFIXES = (".example", ".sample", ".template")
EXAMPLE_NAME_PARTS = ("env.example", "prod.env.example")

# Secret-shaped literals that are never legitimate in tracked files.
CONTENT_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("PEM private key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("AWS access key id", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("Slack token", re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{10,}\b")),
    ("Stripe live secret", re.compile(r"\bsk_live_[0-9A-Za-z]{16,}\b")),
    ("Razorpay secret literal", re.compile(r"\brzp_live_[0-9A-Za-z]{16,}\b")),
]

# Variable names that must not carry a non-placeholder value outside
# example/template files. The credential keyword must END the name, so
# prose constants like PASSWORD_POLICY_MESSAGE are not flagged.
SECRET_VAR = re.compile(
    r"^\s*(?:export\s+)?([A-Z0-9_]*"
    r"(?:SECRET|PASSWORD|TOKEN|API_KEY|PRIVATE_KEY)"
    r")\s*=\s*(\S.*)$",
    re.MULTILINE,
)
PLACEHOLDER_HINTS = ("change-me", "changeme", "example", "placeholder",
                     "<", ">", "${", "your-", "todo", "xxx", "dummy",
                     "test", "demo", "seed", "brightloop", "local")

# Demo credentials that are public BY DESIGN (documented in README.md,
# docs/OPERATIONS.md and the seed script): they authenticate nothing
# outside this repository's demo/dev stacks. Values must match exactly.
DEMO_VALUES = {
    "Str0ng!Pass",           # seed/demo users (docs, app/scripts/seed.py)
    "Str0ng!Pr0d-Pass",      # prod bootstrap admin (docs)
    "metrics-scrape-demo-token-change-me",  # demo scrape token
    "brightloop",            # demo DB password
}

ENV_FILE_NAME = re.compile(r"(^|/)\.env(\..*)?$")


def tracked_files() -> list[str]:
    result = subprocess.run(
        ["git", "ls-files", "-z"], capture_output=True, check=True
    )
    return [p for p in result.stdout.decode("utf-8", "replace").split("\0") if p]


def is_example(path: str) -> bool:
    lowered = path.lower()
    return (
        lowered.endswith(EXAMPLE_SUFFIXES)
        or any(part in lowered for part in EXAMPLE_NAME_PARTS)
    )


def check_file(path: str, content: str) -> list[str]:
    findings: list[str] = []
    example = is_example(path)
    for label, pattern in CONTENT_PATTERNS:
        if pattern.search(content):
            findings.append(f"{path}: {label} literal present")
    if not example:
        for match in SECRET_VAR.finditer(content):
            name, raw_value = match.group(1), match.group(2).strip()
            if not raw_value:
                continue
            # Strip one layer of matching quotes (env-style assignments).
            if len(raw_value) >= 2 and raw_value[0] == raw_value[-1] and raw_value[0] in "'\"":
                raw_value = raw_value[1:-1].strip()
            value = raw_value
            if value.startswith("$"):  # indirection like ${VAR} or $VAR
                continue
            if value in DEMO_VALUES:
                continue
            lowered_value = value.lower()
            if any(hint in lowered_value for hint in PLACEHOLDER_HINTS):
                continue
            findings.append(
                f"{path}: {name} holds a non-placeholder value in a "
                "non-example file"
            )
    # .env files (any variant) must never be tracked - even empty ones.
    if ENV_FILE_NAME.search(path) and not is_example(path):
        findings.append(f"{path}: a .env file is tracked by git")
    return findings


def main() -> int:
    findings: list[str] = []
    for path in tracked_files():
        try:
            content = Path(path).read_text("utf-8", errors="replace")
        except OSError as exc:
            findings.append(f"{path}: unreadable ({exc})")
            continue
        findings.extend(check_file(path, content))

    if findings:
        print("SECRET CHECK FAILED - remove and rotate the material:")
        for finding in findings:
            print(f"  - {finding}")
        print(
            "\nReminder: a secret that touched git history must be "
            "rotated, not just deleted (see docs/OPERATIONS.md)."
        )
        return 1
    print(f"Secrets check clean: {len(tracked_files())} tracked files scanned.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
