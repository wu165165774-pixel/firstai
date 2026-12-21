from __future__ import annotations

import argparse
import json
import os
import sqlite3
import time
from contextlib import contextmanager

from datetime import datetime, timezone
from pathlib import Path

from app.book_review.branch_storage import (
    BookRevisionBranchConflictError,
    BookRevisionBranchStorage,
)


DRILL_FORMAT = "novelforge-book-revision-multicontainer-v1"
MAX_COORDINATORS = 500


class DrillError(RuntimeError):
    pass


def _scope() -> tuple[Path, Path]:
    if os.getenv("NOVELFORGE_BOOK_REVISION_DRILL", "").strip().lower() not in {
        "1",
        "true",
        "yes",
    }:
        raise DrillError("Book revision drill mode is not enabled.")
    root = Path(
        os.getenv("NOVELFORGE_BOOK_REVISION_DRILL_ROOT", "/app/drill-data")
    ).resolve()
    path = Path(
        os.getenv(
            "NOVELFORGE_NOVEL_DB_PATH",
            str(root / "novels.db"),
        )
    ).resolve()
    try:
        path.relative_to(root)
    except ValueError as exc:
        raise DrillError("Drill database escaped its isolated root.") from exc
    if path == root:
        raise DrillError("Drill database path must name a file inside the root.")
    return root, path


@contextmanager
def _connect(path: Path):
    connection = sqlite3.connect(path, timeout=30.0)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA busy_timeout = 30000")
    try:
        yield connection
    except BaseException:
        connection.rollback()
        raise
    else:
        connection.commit()
    finally:
        connection.close()


def _metadata(path: Path) -> int:
    if not path.is_file():
        raise DrillError("Drill database has not been seeded.")
    with _connect(path) as connection:
        row = connection.execute(
            "SELECT drill_format, coordinator_count "
            "FROM book_revision_drill_metadata WHERE singleton = 1"
        ).fetchone()
    if row is None or row["drill_format"] != DRILL_FORMAT:
        raise DrillError("Drill database metadata is missing or invalid.")
    count = int(row["coordinator_count"])
    if count < 1 or count > MAX_COORDINATORS:
        raise DrillError("Drill coordinator count is outside the safe bound.")
    return count


def _coordinator_ids(count: int) -> list[str]:
    return [f"drill-backlog-{index:03d}" for index in range(count)]


def seed(coordinator_count: int) -> dict[str, object]:
    root, path = _scope()
    count = int(coordinator_count)
    if count < 1 or count > MAX_COORDINATORS:
        raise DrillError(
            f"Coordinator count must be between 1 and {MAX_COORDINATORS}."
        )
    if path.exists():
        raise DrillError("Refusing to overwrite an existing drill database.")
    root.mkdir(parents=True, exist_ok=True)
    BookRevisionBranchStorage(str(path))
    digest = "a" * 64
    now = datetime.now(timezone.utc).isoformat()
    coordinator_ids = _coordinator_ids(count)
    with _connect(path) as connection:
        connection.execute("PRAGMA foreign_keys = OFF")
        connection.execute(
            """
            CREATE TABLE book_revision_drill_metadata (
                singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
                drill_format TEXT NOT NULL,
                coordinator_count INTEGER NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE book_revision_drill_wave_members (
                wave TEXT NOT NULL,
                worker_id TEXT NOT NULL,
                ready_at TEXT NOT NULL,
                PRIMARY KEY (wave, worker_id)
            )
            """
        )
        connection.execute(
            "INSERT INTO book_revision_drill_metadata "
            "(singleton, drill_format, coordinator_count, created_at) "
            "VALUES (1, ?, ?, ?)",
            (DRILL_FORMAT, count, now),
        )
        connection.executemany(
            """
            INSERT INTO book_revision_action_coordinators (
                coordinator_id, novel_id, branch_id, revision, status,
                authorization_id, authorization_revision,
                assessment_digest, latest_assessment_digest, plan_digest,
                actions_json, source_digest, lease_expires_at,
                idempotency_key, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    coordinator_id,
                    "drill-novel",
                    "drill-branch",
                    1,
                    "ready",
                    "drill-authorization",
                    1,
                    digest,
                    digest,
                    digest,
                    '["refresh_book_review"]',
                    digest,
                    None,
                    f"seed-{coordinator_id}",
                    now,
                    now,
                )
                for coordinator_id in coordinator_ids
            ],
        )
        indexes = {
            row["name"]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index'"
            ).fetchall()
        }
    worker_index = "idx_book_revision_action_coordinators_worker"
    if worker_index not in indexes:
        raise DrillError(f"Required Worker index is missing: {worker_index}")
    return {
        "result": "ok",
        "operation": "seed",
        "coordinator_count": count,
        "database": path.name,
        "worker_index": worker_index,
    }


def _join_wave(
    path: Path,
    *,
    wave: str,
    worker_id: str,
    participants: int,
    timeout_seconds: float,
) -> None:
    if not wave.strip() or len(wave) > 80:
        raise DrillError("Wave must be non-empty and at most 80 characters.")
    if not worker_id.strip() or len(worker_id) > 64:
        raise DrillError("Worker ID must be non-empty and at most 64 characters.")
    if participants < 1 or participants > 16:
        raise DrillError("Participants must be between 1 and 16.")
    with _connect(path) as connection:
        connection.execute(
            "INSERT INTO book_revision_drill_wave_members "
            "(wave, worker_id, ready_at) VALUES (?, ?, ?)",
            (wave, worker_id, datetime.now(timezone.utc).isoformat()),
        )

    deadline = time.monotonic() + max(float(timeout_seconds), 0.1)
    while time.monotonic() < deadline:
        with _connect(path) as connection:
            ready = int(
                connection.execute(
                    "SELECT COUNT(*) FROM book_revision_drill_wave_members "
                    "WHERE wave = ?",
                    (wave,),
                ).fetchone()[0]
            )
        if ready == participants:
            return
        if ready > participants:
            raise DrillError("Wave participant count exceeded its declared bound.")
        time.sleep(0.05)
    raise DrillError("Timed out waiting for all drill containers.")


def claim_wave(
    *,
    wave: str,
    worker_id: str,
    participants: int,
    expected_revision: int,
    lease_seconds: int,
    scan_offset: int,
    barrier_timeout_seconds: float = 30.0,
) -> dict[str, object]:
    _, path = _scope()
    count = _metadata(path)
    _join_wave(
        path,
        wave=wave,
        worker_id=worker_id,
        participants=int(participants),
        timeout_seconds=barrier_timeout_seconds,
    )
    coordinator_ids = _coordinator_ids(count)
    offset = int(scan_offset) % count
    scan_order = coordinator_ids[offset:] + coordinator_ids[:offset]
    storage = BookRevisionBranchStorage(str(path))
    claimed_ids: list[str] = []
    conflict_ids: list[str] = []
    errors: list[str] = []
    for coordinator_id in scan_order:
        try:
            _, _, did_claim = storage.claim_action_coordinator(
                "drill-novel",
                "drill-branch",
                coordinator_id,
                expected_revision=int(expected_revision),
                idempotency_key=(
                    f"drill:{wave}:{worker_id}:{coordinator_id}:"
                    f"r{int(expected_revision)}"
                ),
                lease_seconds=max(int(lease_seconds), 1),
                lease_owner=worker_id,
            )
            if did_claim:
                claimed_ids.append(coordinator_id)
            else:
                errors.append(f"{coordinator_id}:observed_without_claim")
        except BookRevisionBranchConflictError:
            conflict_ids.append(coordinator_id)
        except Exception as exc:
            errors.append(
                f"{coordinator_id}:{type(exc).__name__}:{str(exc)[:160]}"
            )
    if errors:
        raise DrillError("; ".join(errors[:5]))
    return {
        "result": "ok",
        "operation": "claim",
        "wave": wave,
        "worker_id": worker_id,
        "coordinator_count": count,
        "claimed": len(claimed_ids),
        "conflicts": len(conflict_ids),
        "expected_revision": int(expected_revision),
    }


def verify(
    *,
    expected_revision: int,
    expected_attempt: int,
    expected_status: str,
    owner_prefix: str,
) -> dict[str, object]:
    _, path = _scope()
    count = _metadata(path)
    storage = BookRevisionBranchStorage(str(path))
    rows = [
        storage.get_action_coordinator(
            "drill-novel",
            "drill-branch",
            coordinator_id,
        )
        for coordinator_id in _coordinator_ids(count)
    ]
    invalid = []
    for row in rows:
        if row.revision != int(expected_revision):
            invalid.append(f"{row.coordinator_id}:revision={row.revision}")
        elif row.current_action_attempt != int(expected_attempt):
            invalid.append(
                f"{row.coordinator_id}:attempt={row.current_action_attempt}"
            )
        elif row.status != expected_status:
            invalid.append(f"{row.coordinator_id}:status={row.status}")
        elif owner_prefix not in (row._lease_token or ""):
            invalid.append(f"{row.coordinator_id}:owner_mismatch")
    if invalid:
        raise DrillError("; ".join(invalid[:5]))
    return {
        "result": "ok",
        "operation": "verify",
        "coordinator_count": count,
        "revision": int(expected_revision),
        "attempt": int(expected_attempt),
        "status": expected_status,
        "owner_prefix": owner_prefix,
    }


def wait_until_expired(timeout_seconds: float) -> dict[str, object]:
    _, path = _scope()
    count = _metadata(path)
    with _connect(path) as connection:
        values = [
            row["lease_expires_at"]
            for row in connection.execute(
                "SELECT lease_expires_at "
                "FROM book_revision_action_coordinators"
            ).fetchall()
        ]
    if len(values) != count or any(value is None for value in values):
        raise DrillError("Expected every coordinator to hold a lease.")
    latest = max(datetime.fromisoformat(str(value)) for value in values)
    if latest.tzinfo is None:
        raise DrillError("Lease expiry must be timezone-aware.")
    wait_seconds = max(
        (latest - datetime.now(timezone.utc)).total_seconds(),
        0.0,
    ) + 0.2
    if wait_seconds > max(float(timeout_seconds), 0.0):
        raise DrillError("Lease expiry exceeds the drill wait timeout.")
    time.sleep(wait_seconds)
    return {
        "result": "ok",
        "operation": "wait-expired",
        "coordinator_count": count,
        "waited_seconds": round(wait_seconds, 3),
    }


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="book-revision-multicontainer-probe")
    commands = parser.add_subparsers(dest="command", required=True)

    seed_parser = commands.add_parser("seed")
    seed_parser.add_argument("--coordinator-count", type=int, default=64)

    claim_parser = commands.add_parser("claim")
    claim_parser.add_argument("--wave", required=True)
    claim_parser.add_argument("--worker-id", required=True)
    claim_parser.add_argument("--participants", type=int, required=True)
    claim_parser.add_argument("--expected-revision", type=int, required=True)
    claim_parser.add_argument("--lease-seconds", type=int, default=10)
    claim_parser.add_argument("--scan-offset", type=int, default=0)
    claim_parser.add_argument("--barrier-timeout-seconds", type=float, default=30)

    verify_parser = commands.add_parser("verify")
    verify_parser.add_argument("--expected-revision", type=int, required=True)
    verify_parser.add_argument("--expected-attempt", type=int, required=True)
    verify_parser.add_argument("--expected-status", default="running")
    verify_parser.add_argument("--owner-prefix", required=True)

    wait_parser = commands.add_parser("wait-expired")
    wait_parser.add_argument("--timeout-seconds", type=float, default=30)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "seed":
            payload = seed(args.coordinator_count)
        elif args.command == "claim":
            payload = claim_wave(
                wave=args.wave,
                worker_id=args.worker_id,
                participants=args.participants,
                expected_revision=args.expected_revision,
                lease_seconds=args.lease_seconds,
                scan_offset=args.scan_offset,
                barrier_timeout_seconds=args.barrier_timeout_seconds,
            )
        elif args.command == "verify":
            payload = verify(
                expected_revision=args.expected_revision,
                expected_attempt=args.expected_attempt,
                expected_status=args.expected_status,
                owner_prefix=args.owner_prefix,
            )
        else:
            payload = wait_until_expired(args.timeout_seconds)
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
        return 0
    except DrillError as exc:
        print(
            json.dumps(
                {"result": "error", "error": str(exc)},
                ensure_ascii=False,
                sort_keys=True,
            )
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
