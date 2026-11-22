"""Read-only ledger reconciliation CLI (Phase 56).

Run against the configured database (``backend/``):

    uv run python -m app.scripts.check_invariants
    uv run python -m app.scripts.check_invariants --json

Exit code 0 means every invariant holds; 1 means at least one violation and
the per-invariant counts are printed. This script never writes.
"""

from __future__ import annotations

import argparse
import json
import sys

from app.core.config import get_settings
from app.core.db import dispose_engine, get_session_factory
from app.services.ledger_invariants import check_ledger_invariants, has_violations


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--json", action="store_true", help="emit machine-readable JSON"
    )
    args = parser.parse_args(argv)

    session = get_session_factory()()
    try:
        counts = check_ledger_invariants(session)
    finally:
        session.close()
        dispose_engine()

    if args.json:
        print(json.dumps(counts, indent=2, sort_keys=True))
    else:
        print(f"database: {get_settings().database_url}")
        for name, value in counts.items():
            print(f"{name}: {value}")
        print("RESULT:", "FAIL" if has_violations(counts) else "OK")
    return 1 if has_violations(counts) else 0


if __name__ == "__main__":
    sys.exit(main())
