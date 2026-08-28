from __future__ import annotations

import json
import os
import sqlite3

from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .schemas import BookRevisionBranch, BookRevisionAssessmentActionResult


class BookRevisionBranchNotFoundError(LookupError):
    pass


class BookRevisionBranchConflictError(RuntimeError):
    pass


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _json_dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _json_load(value: str | None, default: Any = None) -> Any:
    if not value:
        return default
    return json.loads(value)


class BookRevisionBranchStorage:
    """Append-only, candidate-only book revision branches."""

    def __init__(self, db_path: str | None = None) -> None:
        self.db_path = db_path or os.getenv("NOVELFORGE_NOVEL_DB_PATH", "/app/data/novels.db")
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
                CREATE TABLE IF NOT EXISTS book_revision_branches (
                    branch_id TEXT PRIMARY KEY,
                    novel_id TEXT NOT NULL,
                    branch_number INTEGER NOT NULL,
                    status TEXT NOT NULL DEFAULT 'planned',
                    title TEXT NOT NULL,
                    instruction TEXT NOT NULL DEFAULT '',
                    snapshot_token TEXT NOT NULL,
                    project_revision INTEGER NOT NULL,
                    story_bible_revision INTEGER NOT NULL,
                    novel_plan_revision INTEGER NOT NULL,
                    finding_ids_json TEXT NOT NULL,
                    findings_json TEXT NOT NULL,
                    source_chapters_json TEXT NOT NULL,
                    impact_json TEXT NOT NULL,
                    candidate_only INTEGER NOT NULL DEFAULT 1,
                    writes_performed INTEGER NOT NULL DEFAULT 0,
                    idempotency_key TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY(novel_id)
                        REFERENCES novel_projects(novel_id)
                        ON DELETE CASCADE,
                    UNIQUE(novel_id, branch_number),
                    UNIQUE(novel_id, idempotency_key)
                );
                CREATE INDEX IF NOT EXISTS idx_book_revision_branches_novel
                ON book_revision_branches(novel_id, branch_number DESC);
                CREATE TABLE IF NOT EXISTS book_revision_assessment_actions (
                    action_id TEXT PRIMARY KEY,
                    novel_id TEXT NOT NULL,
                    branch_id TEXT NOT NULL,
                    action TEXT NOT NULL,
                    assessment_digest TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    status TEXT NOT NULL,
                    writes_performed INTEGER NOT NULL DEFAULT 0,
                    result_json TEXT NOT NULL DEFAULT '{}',
                    blockers_json TEXT NOT NULL DEFAULT '[]',
                    created_at TEXT NOT NULL,
                    completed_at TEXT,
                    FOREIGN KEY(novel_id) REFERENCES novel_projects(novel_id) ON DELETE CASCADE,
                    FOREIGN KEY(branch_id) REFERENCES book_revision_branches(branch_id) ON DELETE CASCADE,
                    UNIQUE(branch_id, idempotency_key)
                );
                CREATE INDEX IF NOT EXISTS idx_book_revision_assessment_actions
                ON book_revision_assessment_actions(novel_id, branch_id, created_at DESC);
                """
            )
            conn.commit()

    @staticmethod
    def _from_row(row: sqlite3.Row) -> BookRevisionBranch:
        return BookRevisionBranch(
            branch_id=str(row["branch_id"]),
            novel_id=str(row["novel_id"]),
            branch_number=int(row["branch_number"]),
            status=str(row["status"]),
            title=str(row["title"]),
            instruction=str(row["instruction"] or ""),
            snapshot_token=str(row["snapshot_token"]),
            project_revision=int(row["project_revision"]),
            story_bible_revision=int(row["story_bible_revision"]),
            novel_plan_revision=int(row["novel_plan_revision"]),
            finding_ids=list(_json_load(row["finding_ids_json"], [])),
            findings=list(_json_load(row["findings_json"], [])),
            source_chapters=list(_json_load(row["source_chapters_json"], [])),
            impact=_json_load(row["impact_json"], {}),
            candidate_only=bool(row["candidate_only"]),
            writes_performed=bool(row["writes_performed"]),
            idempotency_key=str(row["idempotency_key"]),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
        )

    def list(self, novel_id: str) -> list[BookRevisionBranch]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM book_revision_branches WHERE novel_id = ? "
                "ORDER BY branch_number DESC",
                (novel_id,),
            ).fetchall()
        return [self._from_row(row) for row in rows]

    def get(self, novel_id: str, branch_id: str) -> BookRevisionBranch:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM book_revision_branches WHERE novel_id = ? AND branch_id = ?",
                (novel_id, branch_id),
            ).fetchone()
        if row is None:
            raise BookRevisionBranchNotFoundError(f"Book revision branch not found: {branch_id}")
        return self._from_row(row)

    @staticmethod
    def _action_from_row(row: sqlite3.Row) -> BookRevisionAssessmentActionResult:
        result = dict(_json_load(row["result_json"], {}) or {})
        checkpoint_source_digest = result.pop("_checkpoint_source_digest", None)
        lease_refreshed_at = result.pop("_lease_refreshed_at", None)
        action = BookRevisionAssessmentActionResult(
            action_id=str(row["action_id"]),
            branch_id=str(row["branch_id"]),
            novel_id=str(row["novel_id"]),
            action=str(row["action"]),
            status=str(row["status"]),
            assessment_digest=str(row["assessment_digest"]),
            idempotency_key=str(row["idempotency_key"]),
            writes_performed=bool(row["writes_performed"]),
            result=result,
            blockers=list(_json_load(row["blockers_json"], []) or []),
            created_at=str(row["created_at"]),
            completed_at=(str(row["completed_at"]) if row["completed_at"] else None),
            idempotent=False,
        )
        action._checkpoint_source_digest = checkpoint_source_digest
        action._lease_refreshed_at = lease_refreshed_at
        return action

    def get_assessment_action_by_key(
        self, novel_id: str, branch_id: str, idempotency_key: str
    ) -> BookRevisionAssessmentActionResult | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM book_revision_assessment_actions "
                "WHERE novel_id = ? AND branch_id = ? AND idempotency_key = ?",
                (novel_id, branch_id, idempotency_key),
            ).fetchone()
        return self._action_from_row(row) if row is not None else None

    def get_latest_assessment_action(
        self,
        novel_id: str,
        branch_id: str,
        action: str,
        assessment_digest: str | None = None,
    ) -> BookRevisionAssessmentActionResult | None:
        """Return the newest attempt for a revision-bound action checkpoint."""
        with self._connect() as conn:
            if assessment_digest is None:
                row = conn.execute(
                    "SELECT * FROM book_revision_assessment_actions "
                    "WHERE novel_id = ? AND branch_id = ? AND action = ? "
                    "ORDER BY created_at DESC, rowid DESC LIMIT 1",
                    (novel_id, branch_id, action),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT * FROM book_revision_assessment_actions "
                    "WHERE novel_id = ? AND branch_id = ? AND action = ? "
                    "AND assessment_digest = ? "
                    "ORDER BY created_at DESC, rowid DESC LIMIT 1",
                    (novel_id, branch_id, action, assessment_digest),
                ).fetchone()
        return self._action_from_row(row) if row is not None else None

    def save_assessment_action(
        self,
        action: BookRevisionAssessmentActionResult,
        *,
        lease_seconds: int | None = None,
    ) -> BookRevisionAssessmentActionResult:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute(
                "SELECT * FROM book_revision_assessment_actions "
                "WHERE branch_id = ? AND idempotency_key = ?",
                (action.branch_id, action.idempotency_key),
            ).fetchone()
            if existing is not None:
                stored = self._action_from_row(existing)
                conn.commit()
                return stored.model_copy(update={"idempotent": True})
            # A retry request can carry a fresh idempotency key.  Serialize
            # those requests against an active processing attempt so two
            # workers cannot project the same accepted chapter concurrently.
            # The lease is deliberately advisory and only applies while the
            # caller is inserting the initial processing checkpoint; stale
            # attempts remain recoverable through the service-level takeover.
            if action.status == "processing" and lease_seconds is not None:
                try:
                    lease_limit = max(int(lease_seconds), 1)
                except (TypeError, ValueError):
                    lease_limit = 1
                processing_rows = conn.execute(
                    "SELECT * FROM book_revision_assessment_actions "
                    "WHERE novel_id = ? AND branch_id = ? AND action = ? "
                    "AND status = 'processing' "
                    "ORDER BY created_at DESC, rowid DESC",
                    (action.novel_id, action.branch_id, action.action),
                ).fetchall()
                now = datetime.now(timezone.utc)
                for processing_row in processing_rows:
                    stored = self._action_from_row(processing_row)
                    if stored.assessment_digest != action.assessment_digest:
                        continue
                    if (
                        action._checkpoint_source_digest is not None
                        and stored._checkpoint_source_digest
                        != action._checkpoint_source_digest
                    ):
                        continue
                    try:
                        lease_refreshed_at = datetime.fromisoformat(
                            stored._lease_refreshed_at or stored.created_at
                        )
                        if lease_refreshed_at.tzinfo is None:
                            lease_refreshed_at = lease_refreshed_at.replace(
                                tzinfo=timezone.utc
                            )
                    except (TypeError, ValueError):
                        # An unreadable heartbeat is not safe to steal while
                        # the row is still marked processing.
                        conn.commit()
                        return stored.model_copy(update={"idempotent": True})
                    if (now - lease_refreshed_at).total_seconds() < lease_limit:
                        conn.commit()
                        return stored.model_copy(update={"idempotent": True})
            conn.execute(
                """
                INSERT INTO book_revision_assessment_actions (
                    action_id, novel_id, branch_id, action, assessment_digest,
                    idempotency_key, status, writes_performed, result_json,
                    blockers_json, created_at, completed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    action.action_id, action.novel_id, action.branch_id,
                    action.action, action.assessment_digest,
                    action.idempotency_key, action.status,
                    int(action.writes_performed), _json_dump({
                        **action.result,
                        **(
                            {"_checkpoint_source_digest": action._checkpoint_source_digest}
                            if action._checkpoint_source_digest
                            else {}
                        ),
                        **(
                            {"_lease_refreshed_at": action._lease_refreshed_at}
                            if action._lease_refreshed_at
                            else {}
                        ),
                    }),
                    _json_dump([item.model_dump(mode="json") for item in action.blockers]),
                    action.created_at, action.completed_at,
                ),
            )
            conn.commit()
        return action

    def update_assessment_action(
        self,
        action: BookRevisionAssessmentActionResult,
    ) -> BookRevisionAssessmentActionResult:
        """Persist an in-flight/final checkpoint without creating a new attempt."""
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE book_revision_assessment_actions
                SET status = ?, writes_performed = ?, result_json = ?,
                    blockers_json = ?, completed_at = ?
                WHERE action_id = ? AND branch_id = ? AND novel_id = ?
                """,
                (
                    action.status,
                    int(action.writes_performed),
                    _json_dump({
                        **action.result,
                        **(
                            {"_checkpoint_source_digest": action._checkpoint_source_digest}
                            if action._checkpoint_source_digest
                            else {}
                        ),
                        **(
                            {"_lease_refreshed_at": action._lease_refreshed_at}
                            if action._lease_refreshed_at
                            else {}
                        ),
                    }),
                    _json_dump([item.model_dump(mode="json") for item in action.blockers]),
                    action.completed_at,
                    action.action_id,
                    action.branch_id,
                    action.novel_id,
                ),
            )
            conn.commit()
        return action

    def list_assessment_actions(
        self, novel_id: str, branch_id: str, *, limit: int = 100
    ) -> list[BookRevisionAssessmentActionResult]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM book_revision_assessment_actions "
                "WHERE novel_id = ? AND branch_id = ? "
                "ORDER BY created_at DESC, rowid DESC LIMIT ?",
                (novel_id, branch_id, min(max(int(limit), 1), 500)),
            ).fetchall()
        return [self._action_from_row(row) for row in rows]

    def create(
        self,
        branch: BookRevisionBranch,
        *,
        expected_project_revision: int,
    ) -> tuple[BookRevisionBranch, bool]:
        now = _utc_now()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            project = conn.execute(
                "SELECT revision FROM novel_projects WHERE novel_id = ?",
                (branch.novel_id,),
            ).fetchone()
            if project is None:
                conn.rollback()
                raise BookRevisionBranchNotFoundError(
                    f"Novel Project not found: {branch.novel_id}"
                )
            if int(project["revision"]) != expected_project_revision:
                conn.rollback()
                raise BookRevisionBranchConflictError(
                    "Novel Project changed while the revision branch was created: "
                    f"expected={expected_project_revision}, current={int(project['revision'])}."
                )
            existing = conn.execute(
                "SELECT * FROM book_revision_branches WHERE novel_id = ? AND idempotency_key = ?",
                (branch.novel_id, branch.idempotency_key),
            ).fetchone()
            if existing is not None:
                stored = self._from_row(existing)
                if (
                    stored.snapshot_token != branch.snapshot_token
                    or stored.finding_ids != branch.finding_ids
                    or stored.title != branch.title
                    or stored.instruction != branch.instruction
                ):
                    conn.rollback()
                    raise BookRevisionBranchConflictError(
                        "A revision branch already exists for this idempotency key with different inputs."
                    )
                conn.commit()
                return stored, True
            next_number = int(
                conn.execute(
                    "SELECT COALESCE(MAX(branch_number), 0) + 1 FROM book_revision_branches WHERE novel_id = ?",
                    (branch.novel_id,),
                ).fetchone()[0]
            )
            branch = branch.model_copy(update={
                "branch_number": next_number,
                "created_at": now,
                "updated_at": now,
            })
            conn.execute(
                """
                INSERT INTO book_revision_branches (
                    branch_id, novel_id, branch_number, status, title, instruction,
                    snapshot_token, project_revision, story_bible_revision,
                    novel_plan_revision, finding_ids_json, findings_json,
                    source_chapters_json, impact_json, candidate_only,
                    writes_performed, idempotency_key, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    branch.branch_id, branch.novel_id, branch.branch_number,
                    branch.status, branch.title, branch.instruction,
                    branch.snapshot_token, branch.project_revision,
                    branch.story_bible_revision, branch.novel_plan_revision,
                    _json_dump(branch.finding_ids),
                    _json_dump([item.model_dump(mode="json") for item in branch.findings]),
                    _json_dump([item.model_dump(mode="json") for item in branch.source_chapters]),
                    _json_dump(branch.impact.model_dump(mode="json")),
                    int(branch.candidate_only), int(branch.writes_performed),
                    branch.idempotency_key, now, now,
                ),
            )
            row = conn.execute(
                "SELECT * FROM book_revision_branches WHERE branch_id = ?",
                (branch.branch_id,),
            ).fetchone()
            conn.commit()
        assert row is not None
        return self._from_row(row), False
