from __future__ import annotations

import json
import os
import sqlite3
import uuid

from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .schemas import (
    NovelOrchestrationDetail,
    NovelOrchestrationEvent,
    NovelOrchestrationStep,
    NovelOrchestrationSummary,
    OrchestrationQueuePolicy,
    OrchestrationWorkflowPolicy,
)


class NovelOrchestrationNotFoundError(LookupError):
    pass


class NovelOrchestrationConflictError(RuntimeError):
    pass


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _json_dump(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )


def _json_load(value: str | None, default: Any) -> Any:
    if not value:
        return default
    return json.loads(value)


class NovelOrchestrationStorage:
    """SQLite state machine storage colocated with Workflow Runs."""

    def __init__(self, db_path: str | None = None) -> None:
        self.db_path = db_path or os.getenv(
            "NOVELFORGE_WORKFLOW_DB_PATH",
            "/app/data/workflow_runs.db",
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
                CREATE TABLE IF NOT EXISTS novel_orchestrations (
                    orchestration_id TEXT PRIMARY KEY,
                    novel_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    status TEXT NOT NULL,
                    revision INTEGER NOT NULL DEFAULT 1,
                    current_sequence_no INTEGER,
                    total_chapters INTEGER NOT NULL,
                    accepted_chapters INTEGER NOT NULL DEFAULT 0,
                    selection_json TEXT NOT NULL DEFAULT '{}',
                    workflow_policy_json TEXT NOT NULL,
                    queue_policy_json TEXT NOT NULL,
                    metadata_json TEXT NOT NULL DEFAULT '{}',
                    idempotency_key TEXT UNIQUE,
                    paused_from_status TEXT,
                    error TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    completed_at TEXT
                );

                CREATE INDEX IF NOT EXISTS idx_novel_orchestrations_list
                ON novel_orchestrations(novel_id, created_at DESC);

                CREATE TABLE IF NOT EXISTS novel_orchestration_steps (
                    orchestration_id TEXT NOT NULL,
                    sequence_no INTEGER NOT NULL,
                    chapter_plan_id TEXT NOT NULL,
                    chapter_plan_revision INTEGER NOT NULL,
                    chapter_number INTEGER NOT NULL,
                    chapter_title TEXT NOT NULL,
                    arc_id TEXT NOT NULL,
                    arc_revision INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    workflow_run_id TEXT,
                    workflow_attempt INTEGER NOT NULL DEFAULT 0,
                    manuscript_chapter_id TEXT,
                    candidate_revision INTEGER,
                    accepted_revision INTEGER,
                    error TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY(orchestration_id, sequence_no),
                    UNIQUE(orchestration_id, chapter_plan_id),
                    FOREIGN KEY(orchestration_id)
                        REFERENCES novel_orchestrations(orchestration_id)
                        ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_novel_orchestration_steps_run
                ON novel_orchestration_steps(workflow_run_id);

                CREATE TABLE IF NOT EXISTS novel_orchestration_events (
                    event_id TEXT PRIMARY KEY,
                    orchestration_id TEXT NOT NULL,
                    sequence_no INTEGER NOT NULL,
                    event_type TEXT NOT NULL,
                    chapter_sequence_no INTEGER,
                    payload_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL,
                    UNIQUE(orchestration_id, sequence_no),
                    FOREIGN KEY(orchestration_id)
                        REFERENCES novel_orchestrations(orchestration_id)
                        ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_novel_orchestration_events
                ON novel_orchestration_events(orchestration_id, sequence_no);
                """
            )
            conn.commit()

    @staticmethod
    def _summary_from_row(row: sqlite3.Row) -> NovelOrchestrationSummary:
        metadata = _json_load(row["metadata_json"], {})
        metadata = metadata if isinstance(metadata, dict) else {}
        workflow = _json_load(row["workflow_policy_json"], {})
        workflow = workflow if isinstance(workflow, dict) else {}
        last_authorization_revision = int(
            workflow.get("authorization_revision") or 0
        )
        audit = metadata.get("authorization_audit", [])
        if isinstance(audit, list):
            for item in audit:
                if not isinstance(item, dict):
                    continue
                for key in (
                    "authorization_revision",
                    "previous_authorization_revision",
                ):
                    try:
                        last_authorization_revision = max(
                            last_authorization_revision,
                            int(item.get(key) or 0),
                        )
                    except (TypeError, ValueError):
                        continue
        return NovelOrchestrationSummary(
            orchestration_id=row["orchestration_id"],
            novel_id=row["novel_id"],
            user_id=row["user_id"],
            status=row["status"],
            revision=int(row["revision"]),
            current_sequence_no=(
                int(row["current_sequence_no"])
                if row["current_sequence_no"] is not None
                else None
            ),
            total_chapters=int(row["total_chapters"]),
            accepted_chapters=int(row["accepted_chapters"]),
            error=row["error"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            completed_at=row["completed_at"],
            production_mode=workflow.get("production_mode", "supervised"),
            authorization_id=workflow.get("authorization_id"),
            authorization_revision=(
                int(workflow["authorization_revision"])
                if workflow.get("authorization_revision") is not None
                else None
            ),
            authorization_last_revision=(
                last_authorization_revision
                if last_authorization_revision > 0
                else None
            ),
            quality_metrics=(
                metadata.get("quality_metrics", {})
                if isinstance(metadata.get("quality_metrics", {}), dict)
                else {}
            ),
        )

    @staticmethod
    def _step_from_row(row: sqlite3.Row) -> NovelOrchestrationStep:
        return NovelOrchestrationStep(
            orchestration_id=row["orchestration_id"],
            sequence_no=int(row["sequence_no"]),
            chapter_plan_id=row["chapter_plan_id"],
            chapter_plan_revision=int(row["chapter_plan_revision"]),
            chapter_number=int(row["chapter_number"]),
            chapter_title=row["chapter_title"],
            arc_id=row["arc_id"],
            arc_revision=int(row["arc_revision"]),
            status=row["status"],
            workflow_run_id=row["workflow_run_id"],
            workflow_attempt=int(row["workflow_attempt"]),
            manuscript_chapter_id=row["manuscript_chapter_id"],
            candidate_revision=(
                int(row["candidate_revision"])
                if row["candidate_revision"] is not None
                else None
            ),
            accepted_revision=(
                int(row["accepted_revision"])
                if row["accepted_revision"] is not None
                else None
            ),
            error=row["error"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    @staticmethod
    def _event_from_row(row: sqlite3.Row) -> NovelOrchestrationEvent:
        return NovelOrchestrationEvent(
            event_id=row["event_id"],
            orchestration_id=row["orchestration_id"],
            sequence_no=int(row["sequence_no"]),
            event_type=row["event_type"],
            chapter_sequence_no=(
                int(row["chapter_sequence_no"])
                if row["chapter_sequence_no"] is not None
                else None
            ),
            payload=_json_load(row["payload_json"], {}),
            created_at=row["created_at"],
        )

    @staticmethod
    def _row(
        conn: sqlite3.Connection,
        novel_id: str,
        orchestration_id: str,
    ) -> sqlite3.Row:
        row = conn.execute(
            """
            SELECT * FROM novel_orchestrations
            WHERE novel_id = ? AND orchestration_id = ?
            """,
            (novel_id, orchestration_id),
        ).fetchone()
        if row is None:
            raise NovelOrchestrationNotFoundError(
                "Novel Orchestration not found: "
                f"{novel_id}:{orchestration_id}"
            )
        return row

    @staticmethod
    def _assert_revision(row: sqlite3.Row, expected_revision: int) -> None:
        current = int(row["revision"])
        if current != expected_revision:
            raise NovelOrchestrationConflictError(
                "Novel Orchestration revision conflict: "
                f"expected={expected_revision}, current={current}."
            )

    @staticmethod
    def _next_event_sequence(
        conn: sqlite3.Connection,
        orchestration_id: str,
    ) -> int:
        row = conn.execute(
            """
            SELECT COALESCE(MAX(sequence_no), -1) AS value
            FROM novel_orchestration_events
            WHERE orchestration_id = ?
            """,
            (orchestration_id,),
        ).fetchone()
        return int(row["value"]) + 1

    @classmethod
    def _insert_event(
        cls,
        conn: sqlite3.Connection,
        orchestration_id: str,
        event_type: str,
        *,
        chapter_sequence_no: int | None = None,
        payload: dict[str, Any] | None = None,
    ) -> None:
        conn.execute(
            """
            INSERT INTO novel_orchestration_events (
                event_id,
                orchestration_id,
                sequence_no,
                event_type,
                chapter_sequence_no,
                payload_json,
                created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(uuid.uuid4()),
                orchestration_id,
                cls._next_event_sequence(conn, orchestration_id),
                event_type,
                chapter_sequence_no,
                _json_dump(payload or {}),
                _utc_now(),
            ),
        )

    @classmethod
    def _detail_from_conn(
        cls,
        conn: sqlite3.Connection,
        row: sqlite3.Row,
    ) -> NovelOrchestrationDetail:
        steps = conn.execute(
            """
            SELECT * FROM novel_orchestration_steps
            WHERE orchestration_id = ?
            ORDER BY sequence_no ASC
            """,
            (row["orchestration_id"],),
        ).fetchall()
        events = conn.execute(
            """
            SELECT * FROM novel_orchestration_events
            WHERE orchestration_id = ?
            ORDER BY sequence_no ASC
            """,
            (row["orchestration_id"],),
        ).fetchall()
        summary = cls._summary_from_row(row)
        return NovelOrchestrationDetail(
            **summary.model_dump(),
            selection=_json_load(row["selection_json"], {}),
            workflow=OrchestrationWorkflowPolicy.model_validate(
                _json_load(row["workflow_policy_json"], {})
            ),
            queue=OrchestrationQueuePolicy.model_validate(
                _json_load(row["queue_policy_json"], {})
            ),
            metadata=_json_load(row["metadata_json"], {}),
            paused_from_status=row["paused_from_status"],
            steps=[cls._step_from_row(item) for item in steps],
            events=[cls._event_from_row(item) for item in events],
        )

    def create(
        self,
        *,
        novel_id: str,
        user_id: str,
        selection: dict[str, Any],
        workflow_policy: OrchestrationWorkflowPolicy,
        queue_policy: OrchestrationQueuePolicy,
        metadata: dict[str, Any],
        steps: list[dict[str, Any]],
        idempotency_key: str | None,
    ) -> tuple[NovelOrchestrationDetail, bool]:
        normalized_key = (idempotency_key or "").strip() or None
        if normalized_key is not None and len(normalized_key) > 128:
            raise ValueError("Idempotency key must not exceed 128 characters.")

        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if normalized_key is not None:
                existing = conn.execute(
                    """
                    SELECT * FROM novel_orchestrations
                    WHERE idempotency_key = ?
                    """,
                    (normalized_key,),
                ).fetchone()
                if existing is not None:
                    if (
                        existing["novel_id"] != novel_id
                        or existing["user_id"] != user_id
                    ):
                        raise NovelOrchestrationConflictError(
                            "Idempotency key belongs to another Novel "
                            "Orchestration owner."
                        )
                    detail = self._detail_from_conn(conn, existing)
                    conn.commit()
                    return detail, True

            orchestration_id = str(uuid.uuid4())
            now = _utc_now()
            accepted = sum(
                1 for item in steps if item["status"] == "accepted"
            )
            pending = next(
                (
                    int(item["sequence_no"])
                    for item in steps
                    if item["status"] == "pending"
                ),
                None,
            )
            status = "ready" if pending is not None else "completed"
            completed_at = now if status == "completed" else None
            conn.execute(
                """
                INSERT INTO novel_orchestrations (
                    orchestration_id,
                    novel_id,
                    user_id,
                    status,
                    revision,
                    current_sequence_no,
                    total_chapters,
                    accepted_chapters,
                    selection_json,
                    workflow_policy_json,
                    queue_policy_json,
                    metadata_json,
                    idempotency_key,
                    created_at,
                    updated_at,
                    completed_at
                ) VALUES (?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    orchestration_id,
                    novel_id,
                    user_id,
                    status,
                    pending,
                    len(steps),
                    accepted,
                    _json_dump(selection),
                    _json_dump(workflow_policy.model_dump(mode="json")),
                    _json_dump(queue_policy.model_dump(mode="json")),
                    _json_dump(metadata),
                    normalized_key,
                    now,
                    now,
                    completed_at,
                ),
            )
            for item in steps:
                conn.execute(
                    """
                    INSERT INTO novel_orchestration_steps (
                        orchestration_id,
                        sequence_no,
                        chapter_plan_id,
                        chapter_plan_revision,
                        chapter_number,
                        chapter_title,
                        arc_id,
                        arc_revision,
                        status,
                        manuscript_chapter_id,
                        accepted_revision,
                        created_at,
                        updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        orchestration_id,
                        int(item["sequence_no"]),
                        item["chapter_plan_id"],
                        int(item["chapter_plan_revision"]),
                        int(item["chapter_number"]),
                        item["chapter_title"],
                        item["arc_id"],
                        int(item["arc_revision"]),
                        item["status"],
                        item.get("manuscript_chapter_id"),
                        item.get("accepted_revision"),
                        now,
                        now,
                    ),
                )
            self._insert_event(
                conn,
                orchestration_id,
                "orchestration_created",
                payload={
                    "total_chapters": len(steps),
                    "accepted_chapters": accepted,
                    "current_sequence_no": pending,
                    "status": status,
                },
            )
            row = self._row(conn, novel_id, orchestration_id)
            detail = self._detail_from_conn(conn, row)
            conn.commit()
        return detail, False

    def get(
        self,
        novel_id: str,
        orchestration_id: str,
    ) -> NovelOrchestrationDetail:
        with self._connect() as conn:
            row = self._row(conn, novel_id, orchestration_id)
            return self._detail_from_conn(conn, row)

    def list(
        self,
        novel_id: str,
        *,
        limit: int = 100,
        offset: int = 0,
    ) -> list[NovelOrchestrationSummary]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM novel_orchestrations
                WHERE novel_id = ?
                ORDER BY created_at DESC
                LIMIT ? OFFSET ?
                """,
                (novel_id, limit, offset),
            ).fetchall()
        return [self._summary_from_row(row) for row in rows]

    def list_runnable(
        self,
        *,
        limit: int = 100,
        after: tuple[str, str] | None = None,
    ) -> list[NovelOrchestrationSummary]:
        """Rotate worker scans on immutable creation keys, wrapping in the same read."""

        bounded_limit = max(1, min(int(limit), 1000))
        order = "updated_at, created_at, orchestration_id"
        if after is not None:
            order = "(created_at, orchestration_id) <= (?, ?), created_at, orchestration_id"
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT * FROM novel_orchestrations
                WHERE status IN ('ready', 'waiting_for_workflow')
                ORDER BY {order}
                LIMIT ?
                """,
                (*(after or ()), bounded_limit),
            ).fetchall()
        return [self._summary_from_row(row) for row in rows]

    def record_recovery_action(
        self,
        novel_id: str,
        orchestration_id: str,
        *,
        expected_revision: int,
        action: str,
        assessment_revision: int,
        assessment_status: str,
        recommended_action: str,
        payload: dict[str, Any] | None = None,
    ) -> NovelOrchestrationDetail:
        """Append an auditable recovery decision after a state transition."""

        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = self._row(conn, novel_id, orchestration_id)
            self._assert_revision(row, expected_revision)
            sequence = row["current_sequence_no"]
            now = _utc_now()
            audit_payload = {
                "action": action,
                "assessment_revision": assessment_revision,
                "assessment_status": assessment_status,
                "recommended_action": recommended_action,
                "post_action_revision": expected_revision + 1,
                **(payload or {}),
            }
            conn.execute(
                """
                UPDATE novel_orchestrations
                SET revision = revision + 1,
                    updated_at = ?
                WHERE orchestration_id = ?
                """,
                (now, orchestration_id),
            )
            self._insert_event(
                conn,
                orchestration_id,
                "orchestration_recovery_action",
                chapter_sequence_no=(int(sequence) if sequence else None),
                payload=audit_payload,
            )
            updated = self._row(conn, novel_id, orchestration_id)
            detail = self._detail_from_conn(conn, updated)
            conn.commit()
        return detail

    def attach_workflow(
        self,
        novel_id: str,
        orchestration_id: str,
        *,
        expected_revision: int,
        workflow_run_id: str,
        workflow_attempt: int,
        retry: bool = False,
        previous_arc_review: dict[str, Any] | None = None,
        transaction: sqlite3.Connection | None = None,
        redraft: dict[str, Any] | None = None,
    ) -> NovelOrchestrationDetail:
        with (nullcontext(transaction) if transaction is not None else self._connect()) as conn:
            if transaction is None:
                conn.execute("BEGIN IMMEDIATE")
            row = self._row(conn, novel_id, orchestration_id)
            self._assert_revision(row, expected_revision)
            sequence = row["current_sequence_no"]
            if sequence is None:
                raise NovelOrchestrationConflictError(
                    "Completed orchestration has no current chapter."
                )
            now = _utc_now()
            conn.execute(
                """
                UPDATE novel_orchestration_steps
                SET status = 'workflow_queued',
                    workflow_run_id = ?,
                    workflow_attempt = ?,
                    manuscript_chapter_id = NULL,
                    candidate_revision = NULL,
                    error = NULL,
                    updated_at = ?
                WHERE orchestration_id = ? AND sequence_no = ?
                """,
                (
                    workflow_run_id,
                    workflow_attempt,
                    now,
                    orchestration_id,
                    sequence,
                ),
            )
            conn.execute(
                """
                UPDATE novel_orchestrations
                SET status = 'waiting_for_workflow',
                    revision = revision + 1,
                    error = NULL,
                    updated_at = ?
                WHERE orchestration_id = ?
                """,
                (now, orchestration_id),
            )
            self._insert_event(
                conn,
                orchestration_id,
                (
                    "chapter_workflow_retried"
                    if retry
                    else "chapter_workflow_queued"
                ),
                chapter_sequence_no=int(sequence),
                payload={
                    "workflow_run_id": workflow_run_id,
                    "workflow_attempt": workflow_attempt,
                    **({"previous_arc_review": previous_arc_review} if previous_arc_review else {}),
                    **({"reviewed_redraft": redraft} if redraft else {}),
                },
            )
            updated = self._row(conn, novel_id, orchestration_id)
            detail = self._detail_from_conn(conn, updated)
            if transaction is None:
                conn.commit()
        return detail

    def mark_candidate(
        self,
        novel_id: str,
        orchestration_id: str,
        *,
        expected_revision: int,
        manuscript_chapter_id: str,
        candidate_revision: int,
        workflow_metrics: dict[str, Any] | None = None,
    ) -> NovelOrchestrationDetail:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = self._row(conn, novel_id, orchestration_id)
            self._assert_revision(row, expected_revision)
            sequence = row["current_sequence_no"]
            if sequence is None:
                raise NovelOrchestrationConflictError(
                    "Completed orchestration has no current chapter."
                )
            now = _utc_now()
            metadata = _json_load(row["metadata_json"], {})
            if not isinstance(metadata, dict):
                metadata = {}
            if workflow_metrics:
                quality_metrics = metadata.get("quality_metrics", {})
                if not isinstance(quality_metrics, dict):
                    quality_metrics = {}
                numeric_fields = (
                    "workflow_runs",
                    "critic_calls",
                    "critic_failed_calls",
                    "critic_prompt_tokens",
                    "critic_completion_tokens",
                    "critic_total_tokens",
                    "critic_latency_ms",
                    "critic_estimated_cost",
                )
                for field in numeric_fields:
                    current = quality_metrics.get(field, 0)
                    try:
                        current_value = float(current or 0)
                    except (TypeError, ValueError):
                        current_value = 0.0
                    increment = workflow_metrics.get(field, 0)
                    try:
                        increment_value = float(increment or 0)
                    except (TypeError, ValueError):
                        increment_value = 0.0
                    quality_metrics[field] = (
                        int(current_value + increment_value)
                        if field != "critic_latency_ms"
                        and field != "critic_estimated_cost"
                        else round(current_value + increment_value, 4)
                    )
                quality_metrics.update(
                    {
                        "last_chapter_number": workflow_metrics.get(
                            "chapter_number"
                        ),
                        "last_workflow_run_id": workflow_metrics.get(
                            "workflow_run_id"
                        ),
                        "last_quality_vector": workflow_metrics.get(
                            "quality_vector"
                        ),
                        "last_decision": workflow_metrics.get("decision"),
                        "currency": workflow_metrics.get("currency", "USD"),
                    }
                )
                metadata["quality_metrics"] = quality_metrics
            conn.execute(
                """
                UPDATE novel_orchestration_steps
                SET status = 'candidate_ready',
                    manuscript_chapter_id = ?,
                    candidate_revision = ?,
                    error = NULL,
                    updated_at = ?
                WHERE orchestration_id = ? AND sequence_no = ?
                """,
                (
                    manuscript_chapter_id,
                    candidate_revision,
                    now,
                    orchestration_id,
                    sequence,
                ),
            )
            conn.execute(
                """
                UPDATE novel_orchestrations
                SET status = 'waiting_for_acceptance',
                    revision = revision + 1,
                    metadata_json = ?,
                    error = NULL,
                    updated_at = ?
                WHERE orchestration_id = ?
                """,
                (_json_dump(metadata), now, orchestration_id),
            )
            self._insert_event(
                conn,
                orchestration_id,
                "chapter_candidate_imported",
                chapter_sequence_no=int(sequence),
                payload={
                    "manuscript_chapter_id": manuscript_chapter_id,
                    "candidate_revision": candidate_revision,
                    "quality_metrics": workflow_metrics or {},
                },
            )
            updated = self._row(conn, novel_id, orchestration_id)
            detail = self._detail_from_conn(conn, updated)
            conn.commit()
        return detail

    def mark_failed(
        self,
        novel_id: str,
        orchestration_id: str,
        *,
        expected_revision: int,
        error: str,
    ) -> NovelOrchestrationDetail:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = self._row(conn, novel_id, orchestration_id)
            self._assert_revision(row, expected_revision)
            sequence = row["current_sequence_no"]
            now = _utc_now()
            if sequence is not None:
                conn.execute(
                    """
                    UPDATE novel_orchestration_steps
                    SET status = 'failed', error = ?, updated_at = ?
                    WHERE orchestration_id = ? AND sequence_no = ?
                    """,
                    (error, now, orchestration_id, sequence),
                )
            conn.execute(
                """
                UPDATE novel_orchestrations
                SET status = 'failed',
                    revision = revision + 1,
                    error = ?,
                    updated_at = ?
                WHERE orchestration_id = ?
                """,
                (error, now, orchestration_id),
            )
            self._insert_event(
                conn,
                orchestration_id,
                "orchestration_failed",
                chapter_sequence_no=(int(sequence) if sequence else None),
                payload={"error": error},
            )
            updated = self._row(conn, novel_id, orchestration_id)
            detail = self._detail_from_conn(conn, updated)
            conn.commit()
        return detail

    def mark_accepted(
        self,
        novel_id: str,
        orchestration_id: str,
        *,
        expected_revision: int,
        accepted_revision: int,
        acceptance_event_type: str = "chapter_accepted",
        acceptance_payload: dict[str, Any] | None = None,
    ) -> NovelOrchestrationDetail:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = self._row(conn, novel_id, orchestration_id)
            self._assert_revision(row, expected_revision)
            sequence = row["current_sequence_no"]
            if sequence is None:
                raise NovelOrchestrationConflictError(
                    "Completed orchestration has no current chapter."
                )
            now = _utc_now()
            metadata = _json_load(row["metadata_json"], {})
            if not isinstance(metadata, dict):
                metadata = {}
            if acceptance_payload:
                audit = metadata.get("authorization_audit", [])
                if not isinstance(audit, list):
                    audit = []
                audit.append(dict(acceptance_payload))
                metadata["authorization_audit"] = audit[-100:]
            conn.execute(
                """
                UPDATE novel_orchestration_steps
                SET status = 'accepted',
                    accepted_revision = ?,
                    error = NULL,
                    updated_at = ?
                WHERE orchestration_id = ? AND sequence_no = ?
                """,
                (accepted_revision, now, orchestration_id, sequence),
            )
            next_row = conn.execute(
                """
                SELECT MIN(sequence_no) AS sequence_no
                FROM novel_orchestration_steps
                WHERE orchestration_id = ? AND status = 'pending'
                """,
                (orchestration_id,),
            ).fetchone()
            next_sequence = next_row["sequence_no"]
            accepted_count = int(
                conn.execute(
                    """
                    SELECT COUNT(*) AS value
                    FROM novel_orchestration_steps
                    WHERE orchestration_id = ? AND status = 'accepted'
                    """,
                    (orchestration_id,),
                ).fetchone()["value"]
            )
            status = "ready" if next_sequence is not None else "completed"
            conn.execute(
                """
                UPDATE novel_orchestrations
                SET status = ?,
                    revision = revision + 1,
                    current_sequence_no = ?,
                    accepted_chapters = ?,
                    metadata_json = ?,
                    error = NULL,
                    updated_at = ?,
                    completed_at = ?
                WHERE orchestration_id = ?
                """,
                (
                    status,
                    next_sequence,
                    accepted_count,
                    _json_dump(metadata),
                    now,
                    now if status == "completed" else None,
                    orchestration_id,
                ),
            )
            self._insert_event(
                conn,
                orchestration_id,
                acceptance_event_type,
                chapter_sequence_no=int(sequence),
                payload={
                    "accepted_revision": accepted_revision,
                    "next_sequence_no": next_sequence,
                    **(acceptance_payload or {}),
                },
            )
            if status == "completed":
                self._insert_event(
                    conn,
                    orchestration_id,
                    "orchestration_completed",
                    payload={"accepted_chapters": accepted_count},
                )
            updated = self._row(conn, novel_id, orchestration_id)
            detail = self._detail_from_conn(conn, updated)
            conn.commit()
        return detail

    def record_auto_acceptance_blocked(
        self,
        novel_id: str,
        orchestration_id: str,
        *,
        expected_revision: int,
        blockers: list[str],
        evidence: dict[str, Any] | None = None,
    ) -> NovelOrchestrationDetail:
        """Persist a fail-closed auto-accept decision without accepting content."""

        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = self._row(conn, novel_id, orchestration_id)
            self._assert_revision(row, expected_revision)
            now = _utc_now()
            metadata = _json_load(row["metadata_json"], {})
            if not isinstance(metadata, dict):
                metadata = {}
            audit = metadata.get("authorization_audit", [])
            if not isinstance(audit, list):
                audit = []
            record = {
                "decision": "blocked",
                "blockers": list(dict.fromkeys(str(item) for item in blockers)),
                "evidence": evidence or {},
                "created_at": now,
            }
            audit.append(record)
            metadata["authorization_audit"] = audit[-100:]
            conn.execute(
                """
                UPDATE novel_orchestrations
                SET revision = revision + 1,
                    metadata_json = ?,
                    updated_at = ?
                WHERE orchestration_id = ?
                """,
                (_json_dump(metadata), now, orchestration_id),
            )
            sequence = row["current_sequence_no"]
            self._insert_event(
                conn,
                orchestration_id,
                "auto_acceptance_blocked",
                chapter_sequence_no=(int(sequence) if sequence else None),
                payload=record,
            )
            updated = self._row(conn, novel_id, orchestration_id)
            detail = self._detail_from_conn(conn, updated)
            conn.commit()
        return detail

    def revoke_authorization(
        self,
        novel_id: str,
        orchestration_id: str,
        *,
        expected_revision: int,
        reason: str = "author_revoked",
    ) -> NovelOrchestrationDetail:
        """Disable future automatic acceptance without touching manuscript data."""

        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = self._row(conn, novel_id, orchestration_id)
            self._assert_revision(row, expected_revision)
            policy = OrchestrationWorkflowPolicy.model_validate(
                _json_load(row["workflow_policy_json"], {})
            )
            if policy.production_mode != "authorized_auto":
                detail = self._detail_from_conn(conn, row)
                conn.commit()
                return detail
            now = _utc_now()
            metadata = _json_load(row["metadata_json"], {})
            if not isinstance(metadata, dict):
                metadata = {}
            audit = metadata.get("authorization_audit", [])
            if not isinstance(audit, list):
                audit = []
            record = {
                "decision": "revoked",
                "authorization_id": policy.authorization_id,
                "authorization_revision": policy.authorization_revision,
                "authorization_expires_at": (
                    policy.authorization_expires_at.isoformat()
                    if policy.authorization_expires_at is not None
                    else None
                ),
                "reason": str(reason or "author_revoked")[:500],
                "created_at": now,
            }
            audit.append(record)
            metadata["authorization_audit"] = audit[-100:]
            revoked_policy = policy.model_copy(
                update={
                    "production_mode": "supervised",
                    "authorization_id": None,
                    "authorization_revision": None,
                    "authorization_expires_at": None,
                }
            )
            conn.execute(
                """
                UPDATE novel_orchestrations
                SET workflow_policy_json = ?,
                    metadata_json = ?,
                    revision = revision + 1,
                    updated_at = ?
                WHERE orchestration_id = ?
                """,
                (
                    _json_dump(revoked_policy.model_dump(mode="json")),
                    _json_dump(metadata),
                    now,
                    orchestration_id,
                ),
            )
            self._insert_event(
                conn,
                orchestration_id,
                "production_authorization_revoked",
                chapter_sequence_no=row["current_sequence_no"],
                payload=record,
            )
            updated = self._row(conn, novel_id, orchestration_id)
            detail = self._detail_from_conn(conn, updated)
            conn.commit()
        return detail

    def update_authorization(
        self,
        novel_id: str,
        orchestration_id: str,
        *,
        expected_revision: int,
        authorization_id: str,
        authorization_revision: int,
        authorization_expires_at: datetime,
        reason: str = "author_updated",
    ) -> NovelOrchestrationDetail:
        """Grant or rotate automatic production authorization atomically."""

        authorization_id = str(authorization_id or "").strip()
        if not authorization_id:
            raise NovelOrchestrationConflictError(
                "authorization_id must not be empty."
            )
        if authorization_expires_at.tzinfo is None:
            raise NovelOrchestrationConflictError(
                "authorization_expires_at must include a timezone."
            )
        if authorization_expires_at <= datetime.now(timezone.utc):
            raise NovelOrchestrationConflictError(
                "authorization_expires_at must be in the future."
            )
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = self._row(conn, novel_id, orchestration_id)
            self._assert_revision(row, expected_revision)
            if row["status"] == "completed":
                raise NovelOrchestrationConflictError(
                    "Completed orchestration cannot receive authorization."
                )
            policy = OrchestrationWorkflowPolicy.model_validate(
                _json_load(row["workflow_policy_json"], {})
            )
            now = _utc_now()
            metadata = _json_load(row["metadata_json"], {})
            if not isinstance(metadata, dict):
                metadata = {}
            audit = metadata.get("authorization_audit", [])
            if not isinstance(audit, list):
                audit = []
            highest_revision = int(policy.authorization_revision or 0)
            for item in audit:
                if not isinstance(item, dict):
                    continue
                for key in (
                    "authorization_revision",
                    "previous_authorization_revision",
                ):
                    try:
                        highest_revision = max(
                            highest_revision,
                            int(item.get(key) or 0),
                        )
                    except (TypeError, ValueError):
                        continue
            if authorization_revision <= highest_revision:
                raise NovelOrchestrationConflictError(
                    "authorization_revision must strictly increase."
                )
            action = (
                "updated"
                if policy.production_mode == "authorized_auto"
                else "granted"
            )
            record = {
                "decision": action,
                "previous_authorization_id": policy.authorization_id,
                "previous_authorization_revision": policy.authorization_revision,
                "previous_authorization_expires_at": (
                    policy.authorization_expires_at.isoformat()
                    if policy.authorization_expires_at is not None
                    else None
                ),
                "authorization_id": authorization_id,
                "authorization_revision": authorization_revision,
                "authorization_expires_at": authorization_expires_at.isoformat(),
                "reason": str(reason or "author_updated")[:500],
                "created_at": now,
            }
            audit.append(record)
            metadata["authorization_audit"] = audit[-100:]
            updated_policy = policy.model_copy(
                update={
                    "production_mode": "authorized_auto",
                    "authorization_id": authorization_id,
                    "authorization_revision": authorization_revision,
                    "authorization_expires_at": authorization_expires_at,
                }
            )
            conn.execute(
                """
                UPDATE novel_orchestrations
                SET workflow_policy_json = ?,
                    metadata_json = ?,
                    revision = revision + 1,
                    updated_at = ?
                WHERE orchestration_id = ?
                """,
                (
                    _json_dump(updated_policy.model_dump(mode="json")),
                    _json_dump(metadata),
                    now,
                    orchestration_id,
                ),
            )
            self._insert_event(
                conn,
                orchestration_id,
                f"production_authorization_{action}",
                chapter_sequence_no=row["current_sequence_no"],
                payload=record,
            )
            updated = self._row(conn, novel_id, orchestration_id)
            detail = self._detail_from_conn(conn, updated)
            conn.commit()
        return detail

    def pause(
        self,
        novel_id: str,
        orchestration_id: str,
        *,
        expected_revision: int,
    ) -> NovelOrchestrationDetail:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = self._row(conn, novel_id, orchestration_id)
            self._assert_revision(row, expected_revision)
            if row["status"] == "paused":
                detail = self._detail_from_conn(conn, row)
                conn.commit()
                return detail
            if row["status"] == "completed":
                raise NovelOrchestrationConflictError(
                    "Completed orchestration cannot be paused."
                )
            now = _utc_now()
            conn.execute(
                """
                UPDATE novel_orchestrations
                SET status = 'paused',
                    paused_from_status = ?,
                    revision = revision + 1,
                    updated_at = ?
                WHERE orchestration_id = ?
                """,
                (row["status"], now, orchestration_id),
            )
            self._insert_event(
                conn,
                orchestration_id,
                "orchestration_paused",
                chapter_sequence_no=row["current_sequence_no"],
                payload={"paused_from_status": row["status"]},
            )
            updated = self._row(conn, novel_id, orchestration_id)
            detail = self._detail_from_conn(conn, updated)
            conn.commit()
        return detail

    @contextmanager
    def state_rebind_transaction(
        self, novel_id: str, orchestration_id: str, *, expected_revision: int,
    ):
        """Serialize rebind and authorization writes; a prepared intent survives crashes.

        Manuscript writes use the separate novel database. This is deliberately
        not advertised as a cross-database atomic transaction.
        """
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = self._row(conn, novel_id, orchestration_id)
            self._assert_revision(row, expected_revision)
            yield conn, self._detail_from_conn(conn, row)
            conn.commit()

    def save_state_rebind(
        self, conn: sqlite3.Connection, detail: NovelOrchestrationDetail,
        intent: dict[str, Any], *, step: NovelOrchestrationStep | None = None,
        acceptance_payload: dict[str, Any] | None = None,
    ) -> NovelOrchestrationDetail:
        """Save one prepare/apply boundary using the caller's held write lock."""
        now = _utc_now()
        metadata = dict(detail.metadata)
        metadata["state_rebind"] = intent
        if acceptance_payload is not None:
            audit = list(metadata.get("authorization_audit", []))
            audit.append(acceptance_payload)
            metadata["authorization_audit"] = audit[-100:]
            self._insert_event(
                conn, detail.orchestration_id, "chapter_auto_accepted",
                chapter_sequence_no=int(intent["sequence_no"]),
                payload=acceptance_payload,
            )
        if step is not None:
            conn.execute(
                """UPDATE novel_orchestration_steps SET workflow_run_id=?,
                   workflow_attempt=?, candidate_revision=?, accepted_revision=?,
                   status=?, error=NULL, updated_at=?
                   WHERE orchestration_id=? AND sequence_no=?""",
                (step.workflow_run_id, step.workflow_attempt, step.candidate_revision,
                 step.accepted_revision, step.status, now, detail.orchestration_id,
                 step.sequence_no),
            )
        conn.execute(
            """UPDATE novel_orchestrations SET status='paused',
               paused_from_status=?, metadata_json=?, revision=revision+1,
               updated_at=? WHERE orchestration_id=?""",
            (detail.paused_from_status or detail.status, _json_dump(metadata),
             now, detail.orchestration_id),
        )
        self._insert_event(
            conn, detail.orchestration_id, f"state_rebind_{intent['status']}",
            chapter_sequence_no=int(intent["sequence_no"]), payload=intent,
        )
        return self._detail_from_conn(
            conn, self._row(conn, detail.novel_id, detail.orchestration_id),
        )

    def resume(
        self,
        novel_id: str,
        orchestration_id: str,
        *,
        expected_revision: int,
    ) -> NovelOrchestrationDetail:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = self._row(conn, novel_id, orchestration_id)
            self._assert_revision(row, expected_revision)
            intent = _json_load(row["metadata_json"], {}).get("state_rebind", {})
            if intent.get("status") == "prepared":
                raise NovelOrchestrationConflictError("Complete the prepared state rebind before resume.")
            if row["status"] != "paused":
                raise NovelOrchestrationConflictError(
                    "Only a paused orchestration can be resumed."
                )
            restored = row["paused_from_status"] or "ready"
            if restored in {"paused", "completed"}:
                restored = "ready"
            now = _utc_now()
            conn.execute(
                """
                UPDATE novel_orchestrations
                SET status = ?,
                    paused_from_status = NULL,
                    revision = revision + 1,
                    updated_at = ?
                WHERE orchestration_id = ?
                """,
                (restored, now, orchestration_id),
            )
            self._insert_event(
                conn,
                orchestration_id,
                "orchestration_resumed",
                chapter_sequence_no=row["current_sequence_no"],
                payload={"restored_status": restored},
            )
            updated = self._row(conn, novel_id, orchestration_id)
            detail = self._detail_from_conn(conn, updated)
            conn.commit()
        return detail
