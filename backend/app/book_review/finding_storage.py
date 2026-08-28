from __future__ import annotations

import json
import os
import sqlite3
import uuid

from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .schemas import BookReviewFinding


class BookReviewFindingNotFoundError(LookupError):
    pass


class BookReviewFindingConflictError(RuntimeError):
    pass


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _json_dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _json_load(value: str | None, default: Any = None) -> Any:
    if not value:
        return default
    return json.loads(value)


class BookReviewFindingStorage:
    """Append-only handling ledger for machine Book Review findings.

    The ledger is deliberately separate from Canon, Manuscript and the
    machine-generated review snapshot. Handling a finding only records an
    author disposition; it never changes the evidence that produced it.
    """

    def __init__(self, db_path: str | None = None) -> None:
        self.db_path = db_path or os.getenv(
            "NOVELFORGE_NOVEL_DB_PATH", "/app/data/novels.db"
        )
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    @contextmanager
    def _connect(self):
        conn = sqlite3.connect(self.db_path, timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 30000")
        try:
            yield conn
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS book_review_findings (
                    finding_id TEXT PRIMARY KEY,
                    novel_id TEXT NOT NULL,
                    snapshot_token TEXT NOT NULL,
                    code TEXT NOT NULL,
                    path TEXT NOT NULL,
                    evidence_digest TEXT NOT NULL,
                    severity TEXT NOT NULL,
                    message TEXT NOT NULL,
                    observed_json TEXT,
                    expected_json TEXT,
                    blocking INTEGER NOT NULL DEFAULT 0,
                    handling_status TEXT NOT NULL DEFAULT 'open',
                    handling_revision INTEGER NOT NULL DEFAULT 0,
                    handling_note TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY(novel_id)
                        REFERENCES novel_projects(novel_id)
                        ON DELETE CASCADE,
                    UNIQUE(
                        novel_id, snapshot_token, code, path, evidence_digest
                    )
                );

                CREATE INDEX IF NOT EXISTS idx_book_review_findings_snapshot
                ON book_review_findings(novel_id, snapshot_token, updated_at DESC);

                CREATE TABLE IF NOT EXISTS book_review_finding_events (
                    event_id TEXT PRIMARY KEY,
                    finding_id TEXT NOT NULL,
                    novel_id TEXT NOT NULL,
                    sequence_no INTEGER NOT NULL,
                    event_type TEXT NOT NULL,
                    from_status TEXT,
                    to_status TEXT NOT NULL,
                    expected_revision INTEGER NOT NULL,
                    payload_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL,
                    FOREIGN KEY(finding_id)
                        REFERENCES book_review_findings(finding_id)
                        ON DELETE CASCADE,
                    FOREIGN KEY(novel_id)
                        REFERENCES novel_projects(novel_id)
                        ON DELETE CASCADE,
                    UNIQUE(finding_id, sequence_no)
                );

                CREATE INDEX IF NOT EXISTS idx_book_review_finding_events
                ON book_review_finding_events(novel_id, finding_id, sequence_no);
                """
            )
            conn.commit()

    @staticmethod
    def _from_row(row: sqlite3.Row, *, stale: bool = False) -> BookReviewFinding:
        return BookReviewFinding(
            finding_id=str(row["finding_id"]),
            code=str(row["code"]),
            path=str(row["path"]),
            severity=str(row["severity"]),
            message=str(row["message"]),
            observed=_json_load(row["observed_json"]),
            expected=_json_load(row["expected_json"]),
            blocking=bool(row["blocking"]),
            handling_status=str(row["handling_status"]),
            handling_revision=int(row["handling_revision"]),
            handling_note=str(row["handling_note"] or ""),
            stale=stale,
        )

    def overlay(self, findings: list[BookReviewFinding]) -> list[BookReviewFinding]:
        """Overlay persisted handling without writing during Book Review GET."""
        if not findings:
            return []
        finding_ids = [item.finding_id for item in findings]
        placeholders = ",".join("?" for _item in finding_ids)
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM book_review_findings WHERE finding_id IN ({placeholders})",
                finding_ids,
            ).fetchall()
        persisted = {str(row["finding_id"]): self._from_row(row) for row in rows}
        return [persisted.get(item.finding_id, item) for item in findings]

    def list(self, novel_id: str, *, snapshot_token: str | None = None) -> list[BookReviewFinding]:
        with self._connect() as conn:
            if snapshot_token is None:
                rows = conn.execute(
                    "SELECT * FROM book_review_findings WHERE novel_id = "
                    "? ORDER BY updated_at DESC, finding_id",
                    (novel_id,),
                ).fetchall()
                return [self._from_row(row) for row in rows]
            rows = conn.execute(
                "SELECT * FROM book_review_findings WHERE novel_id = ? "
                "AND snapshot_token = ? ORDER BY finding_id",
                (novel_id, snapshot_token),
            ).fetchall()
        return [self._from_row(row) for row in rows]

    def list_stale(self, novel_id: str, snapshot_token: str) -> list[BookReviewFinding]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM book_review_findings WHERE novel_id = ? "
                "AND snapshot_token <> ? ORDER BY updated_at DESC, finding_id",
                (novel_id, snapshot_token),
            ).fetchall()
        return [self._from_row(row, stale=True) for row in rows]

    def update(
        self,
        novel_id: str,
        finding_id: str,
        *,
        snapshot_token: str,
        expected_revision: int,
        status: str,
        note: str,
        finding: BookReviewFinding,
        evidence_digest: str,
    ) -> BookReviewFinding:
        now = _utc_now()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT * FROM book_review_findings WHERE novel_id = ? "
                "AND finding_id = ?",
                (novel_id, finding_id),
            ).fetchone()
            if row is None:
                conn.execute(
                    """
                    INSERT INTO book_review_findings (
                        finding_id, novel_id, snapshot_token, code, path,
                        evidence_digest, severity, message, observed_json,
                        expected_json, blocking, handling_status,
                        handling_revision, handling_note, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'open', 0, '', ?, ?)
                    """,
                    (
                        finding_id,
                        novel_id,
                        snapshot_token,
                        finding.code,
                        finding.path,
                        evidence_digest,
                        finding.severity,
                        finding.message,
                        _json_dump(finding.observed),
                        _json_dump(finding.expected),
                        int(finding.blocking),
                        now,
                        now,
                    ),
                )
                conn.execute(
                    """
                    INSERT INTO book_review_finding_events (
                        event_id, finding_id, novel_id, sequence_no,
                        event_type, from_status, to_status,
                        expected_revision, payload_json, created_at
                    ) VALUES (?, ?, ?, 1, 'discovered', NULL, 'open', 0, ?, ?)
                    """,
                    (
                        f"finding_event_{uuid.uuid4().hex}",
                        finding_id,
                        novel_id,
                        _json_dump({"snapshot_token": snapshot_token}),
                        now,
                    ),
                )
                row = conn.execute(
                    "SELECT * FROM book_review_findings WHERE finding_id = ?",
                    (finding_id,),
                ).fetchone()
                assert row is not None
            if str(row["snapshot_token"]) != snapshot_token:
                conn.rollback()
                raise BookReviewFindingConflictError(
                    "Finding belongs to a different Book Review snapshot."
                )
            current_revision = int(row["handling_revision"])
            if current_revision != expected_revision:
                conn.rollback()
                raise BookReviewFindingConflictError(
                    "Book Review finding handling revision changed: "
                    f"expected={expected_revision}, current={current_revision}."
                )
            sequence = int(
                conn.execute(
                    "SELECT COALESCE(MAX(sequence_no), 0) + 1 "
                    "FROM book_review_finding_events WHERE finding_id = ?",
                    (finding_id,),
                ).fetchone()[0]
            )
            conn.execute(
                """
                UPDATE book_review_findings
                SET handling_status = ?, handling_revision = ?,
                    handling_note = ?, updated_at = ?
                WHERE novel_id = ? AND finding_id = ?
                """,
                (
                    status,
                    current_revision + 1,
                    note,
                    now,
                    novel_id,
                    finding_id,
                ),
            )
            conn.execute(
                """
                INSERT INTO book_review_finding_events (
                    event_id, finding_id, novel_id, sequence_no, event_type,
                    from_status, to_status, expected_revision, payload_json,
                    created_at
                ) VALUES (?, ?, ?, ?, 'handling_updated', ?, ?, ?, ?, ?)
                """,
                (
                    f"finding_event_{uuid.uuid4().hex}",
                    finding_id,
                    novel_id,
                    sequence,
                    str(row["handling_status"]),
                    status,
                    expected_revision,
                    _json_dump({"note": note, "snapshot_token": snapshot_token}),
                    now,
                ),
            )
            updated = conn.execute(
                "SELECT * FROM book_review_findings WHERE finding_id = ?",
                (finding_id,),
            ).fetchone()
            conn.commit()
        assert updated is not None
        return self._from_row(updated)
