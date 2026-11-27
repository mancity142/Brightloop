#!/usr/bin/env python3
"""Ephemeral restore drill for Brightloop backups (Phase 60).

Proves a dump is actually restorable *in isolation*:

1. take a fresh ``pg_dump -Fc --lock-wait-timeout`` of the source database
   (or reuse an existing dump produced by ``infra/backup/backup.sh``),
2. verify its ``.sha256`` manifest,
3. start a throwaway ``postgres:16-alpine`` container with a tmpfs data
   directory and a loopback-only published port,
4. ``pg_restore --no-owner --exit-on-error`` the dump into it,
5. compare core-table row counts against the dump-time
   ``<dump>.manifest.json``,
6. run the read-only ledger invariant reconciliation against the restored
   database (``python -m app.scripts.check_invariants``),
7. tear the container and temporary files down.

Exit code 0 means every step passed. Any mismatch fails loudly.

Typical local run (from the repository root)::

    uv run --project backend python infra/backup/drill_ephemeral.py \
        --source-container infra-db-1 \
        --source-db brightloop \
        --source-user brightloop

To drill the dump the real backup service just wrote::

    docker compose -f infra/docker-compose.yml --profile backups run --rm \
        -e BACKUP_ONESHOT=1 backup sh /scripts/backup.sh
    uv run --project backend python infra/backup/drill_ephemeral.py \
        --reuse-dump-from infra-backup-1:/backups/brightloop_....dump \
        --source-container infra-db-1 --source-db brightloop --source-user brightloop

Requires Docker and (for the invariant step) ``uv`` plus the backend
environment; pass ``--skip-invariants`` when only the restore itself is being
checked.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

# Keep in sync with CORE_TABLES in infra/backup/backup.sh.
CORE_TABLES = [
    "users",
    "products",
    "plans",
    "prices",
    "subscriptions",
    "invoices",
    "invoice_line_items",
    "payments",
    "refunds",
    "tax_rates",
    "outbox_emails",
    "webhook_deliveries",
]


class DrillError(RuntimeError):
    pass


def log(message: str) -> None:
    print(f"[drill] {message}", flush=True)


def run(
    cmd: list[str],
    *,
    check: bool = True,
    capture: bool = True,
    env: dict[str, str] | None = None,
    cwd: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    log("+ " + " ".join(cmd))
    result = subprocess.run(
        cmd,
        check=False,
        capture_output=capture,
        text=True,
        env=env,
        cwd=str(cwd) if cwd is not None else None,
    )
    if check and result.returncode != 0:
        detail = (result.stdout or "") + (result.stderr or "")
        raise DrillError(
            f"command failed (exit {result.returncode}): {' '.join(cmd)}\n{detail.strip()}"
        )
    return result


def docker_exec(container: str, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return run(["docker", "exec", container, *args], check=check)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write_sha256_manifest(dump: Path) -> str:
    digest = sha256_file(dump)
    (dump.parent / f"{dump.name}.sha256").write_text(
        f"{digest}  {dump.name}\n", encoding="utf-8", newline="\n"
    )
    return digest


def verify_sha256_manifest(dump: Path) -> str:
    manifest = dump.parent / f"{dump.name}.sha256"
    if not manifest.is_file():
        raise DrillError(f"missing sha256 manifest: {manifest}")
    expected = manifest.read_text(encoding="utf-8").split()[0].strip()
    actual = sha256_file(dump)
    if not expected or expected != actual:
        raise DrillError(
            f"sha256 mismatch for {dump.name}: manifest={expected or '<empty>'} actual={actual}"
        )
    return actual


def row_counts_sql() -> str:
    selects = " UNION ALL ".join(
        f"SELECT '{table}' AS tbl, count(*) AS cnt FROM {table}" for table in CORE_TABLES
    )
    return (
        "SELECT json_object_agg(tbl, cnt) FROM ("
        + selects
        + ") counts;"
    )


def fetch_row_counts(container: str, user: str, database: str) -> dict[str, int]:
    result = docker_exec(
        container,
        "psql",
        "-U",
        user,
        "-d",
        database,
        "-v",
        "ON_ERROR_STOP=1",
        "-tAc",
        row_counts_sql(),
    )
    raw = (result.stdout or "").strip()
    if not raw:
        raise DrillError("psql returned no row counts")
    parsed = json.loads(raw)
    return {str(key): int(value) for key, value in parsed.items()}


def free_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def wait_for_postgres(container: str, timeout_seconds: int = 90) -> None:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        result = docker_exec(
            container, "pg_isready", "-U", "postgres", "-d", "postgres", check=False
        )
        if result.returncode == 0:
            return
        time.sleep(1)
    logs = run(["docker", "logs", "--tail", "40", container], check=False)
    raise DrillError(
        "ephemeral Postgres did not become ready\n"
        + ((logs.stdout or "") + (logs.stderr or "")).strip()
    )


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--source-container",
        default="infra-db-1",
        help="running Postgres container that owns the source database",
    )
    parser.add_argument("--source-db", default="brightloop", help="source database name")
    parser.add_argument("--source-user", default="brightloop", help="source database role")
    parser.add_argument(
        "--reuse-dump-from",
        default=None,
        metavar="CONTAINER:PATH",
        help="drill an existing dump (plus .sha256/.manifest.json) instead of taking a fresh one",
    )
    parser.add_argument(
        "--image", default="postgres:16-alpine", help="ephemeral Postgres image"
    )
    parser.add_argument(
        "--backend-dir",
        default=None,
        help="backend project directory (default: <repo>/backend)",
    )
    parser.add_argument(
        "--skip-invariants",
        action="store_true",
        help="skip the ledger invariant reconciliation step",
    )
    parser.add_argument(
        "--keep", action="store_true", help="keep the container and temp files for debugging"
    )
    return parser.parse_args(argv)


def split_reuse(value: str) -> tuple[str, str]:
    container, sep, path = value.partition(":")
    if not sep or not container or not path:
        raise DrillError("--reuse-dump-from must be CONTAINER:PATH")
    return container, path


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if shutil.which("docker") is None:
        raise DrillError("docker is not on PATH")

    repo_root = Path(__file__).resolve().parents[2]
    backend_dir = Path(args.backend_dir) if args.backend_dir else repo_root / "backend"

    workdir = Path(tempfile.mkdtemp(prefix="brightloop-drill-"))
    container_name = f"brightloop-drill-{secrets.token_hex(4)}"
    source_remote: str | None = None
    keep = args.keep
    started = False
    try:
        if args.reuse_dump_from:
            source_container, remote_dump = split_reuse(args.reuse_dump_from)
            dump = workdir / Path(remote_dump).name
            log(f"copying existing dump {remote_dump} from {source_container}")
            for suffix in ("", ".sha256", ".manifest.json"):
                run(
                    [
                        "docker",
                        "cp",
                        f"{source_container}:{remote_dump}{suffix}",
                        str(workdir / (dump.name + suffix)),
                    ]
                )
        else:
            dump = workdir / f"{args.source_db}_{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}.dump"
            source_remote = f"/tmp/{dump.name}"
            log(f"dumping {args.source_db} from {args.source_container}")
            docker_exec(
                args.source_container,
                "pg_dump",
                "-U",
                args.source_user,
                "-Fc",
                "--lock-wait-timeout=10s",
                "-f",
                source_remote,
                args.source_db,
            )
            run(["docker", "cp", f"{args.source_container}:{source_remote}", str(dump)])
            write_sha256_manifest(dump)
            counts = fetch_row_counts(
                args.source_container, args.source_user, args.source_db
            )
            manifest = {
                "dump": dump.name,
                "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "row_counts": counts,
            }
            (workdir / f"{dump.name}.manifest.json").write_text(
                json.dumps(manifest, indent=2, sort_keys=True) + "\n",
                encoding="utf-8",
                newline="\n",
            )
            log(f"wrote row-count manifest for {len(counts)} tables")

        log("verifying sha256 manifest")
        verify_sha256_manifest(dump)

        manifest_path = workdir / f"{dump.name}.manifest.json"
        if not manifest_path.is_file():
            raise DrillError(f"missing row-count manifest: {manifest_path}")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        expected_counts = {
            str(key): int(value)
            for key, value in manifest.get("row_counts", {}).items()
        }
        if not expected_counts:
            raise DrillError("row-count manifest contains no tables")

        port = free_loopback_port()
        password = secrets.token_urlsafe(24)
        log(f"starting ephemeral {args.image} on 127.0.0.1:{port}")
        run(
            [
                "docker",
                "run",
                "--detach",
                "--rm",
                "--name",
                container_name,
                "--tmpfs",
                "/var/lib/postgresql/data",
                "-e",
                f"POSTGRES_PASSWORD={password}",
                "-p",
                f"127.0.0.1:{port}:5432",
                args.image,
            ]
        )
        started = True
        wait_for_postgres(container_name)

        log("restoring into the ephemeral database")
        run(
            [
                "docker",
                "cp",
                str(dump),
                f"{container_name}:/tmp/restore.dump",
            ]
        )
        docker_exec(
            container_name,
            "pg_restore",
            "--no-owner",
            "--exit-on-error",
            "-U",
            "postgres",
            "-d",
            "postgres",
            "/tmp/restore.dump",
        )

        log("comparing row counts (manifest vs restored)")
        mismatches: list[str] = []
        for table, expected in sorted(expected_counts.items()):
            result = docker_exec(
                container_name,
                "psql",
                "-U",
                "postgres",
                "-d",
                "postgres",
                "-tAc",
                f"SELECT count(*) FROM {table}",
            )
            actual = int((result.stdout or "0").strip())
            if actual != expected:
                mismatches.append(f"{table}: manifest={expected} restored={actual}")
                log(f"MISMATCH {table}: manifest={expected} restored={actual}")
            else:
                log(f"ok {table}: {actual} rows")
        if mismatches:
            raise DrillError(
                "row counts diverged from the dump-time manifest:\n  "
                + "\n  ".join(mismatches)
            )

        if not args.skip_invariants:
            log("running ledger invariant reconciliation against the restored database")
            env = dict(os.environ)
            env.update(
                {
                    "APP_ENV": "test",
                    "DATABASE_URL": (
                        f"postgresql+psycopg://postgres:{password}"
                        f"@127.0.0.1:{port}/postgres"
                    ),
                    "PYTHONDONTWRITEBYTECODE": "1",
                }
            )
            result = run(
                [
                    "uv",
                    "run",
                    "python",
                    "-m",
                    "app.scripts.check_invariants",
                    "--json",
                ],
                check=False,
                env=env,
                cwd=backend_dir,
            )
            output = ((result.stdout or "") + (result.stderr or "")).strip()
            if result.returncode != 0:
                raise DrillError(
                    "ledger invariants failed against the restored database\n" + output
                )
            log("ledger invariants: OK")

        log("DRILL PASSED")
        return 0
    except DrillError as exc:
        print(f"[drill] FAILED: {exc}", file=sys.stderr)
        return 1
    finally:
        if started and not keep:
            run(["docker", "rm", "--force", container_name], check=False)
        elif started:
            log(f"keeping container {container_name} for inspection")
        if source_remote is not None:
            docker_exec(args.source_container, "rm", "-f", source_remote, check=False)
        if keep:
            log(f"keeping temporary files in {workdir}")
        else:
            shutil.rmtree(workdir, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
