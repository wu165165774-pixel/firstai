from __future__ import annotations

import json
import os
import sqlite3
import uuid

from contextlib import contextmanager
from datetime import (
    datetime,
    timedelta,
    timezone,
)
from pathlib import Path
from typing import Any, Callable

from app.workflows.schemas import (
    ChapterWorkflowRequest,
)
from app.workflows.storage import (
    WorkflowRunStorage,
    _json_dumps,
    _utc_now,
)


class WorkflowAdmissionError(RuntimeError):

    def __init__(
        self,
        message: str,
        *,
        code: str,
        retry_after_seconds: int = 1,
    ) -> None:

        super().__init__(message)
        self.code = code
        self.retry_after_seconds = max(
            int(retry_after_seconds),
            1,
        )


class WorkflowQueueFullError(
    WorkflowAdmissionError
):

    pass


class WorkflowUserQuotaError(
    WorkflowAdmissionError
):

    pass


class WorkflowAsyncQueue:
    """
    SQLite-backed queue for persisted
    chapter workflow runs.
    """

    def __init__(
        self,
        db_path: str | None = None,
    ) -> None:

        self.db_path = (
            db_path
            or os.getenv(
                "NOVELFORGE_WORKFLOW_DB_PATH",
                "/app/data/workflow_runs.db",
            )
        )

        Path(
            self.db_path
        ).parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        self.run_storage = (
            WorkflowRunStorage(
                self.db_path
            )
        )

        self._init_db()

    @contextmanager
    def _connect(
        self,
    ):

        connection = sqlite3.connect(
            self.db_path,
            timeout=30.0,
        )

        connection.row_factory = (
            sqlite3.Row
        )

        connection.execute(
            "PRAGMA foreign_keys = ON"
        )

        try:
            yield connection
        except BaseException:
            connection.rollback()
            raise
        else:
            connection.commit()
        finally:
            connection.close()

    def _init_db(
        self,
    ) -> None:

        with self._connect() as conn:

            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS
                workflow_run_jobs (
                    run_id TEXT PRIMARY KEY,
                    idempotency_key TEXT
                        UNIQUE,
                    queue_status TEXT
                        NOT NULL,
                    priority INTEGER
                        NOT NULL DEFAULT 0,
                    attempt_count INTEGER
                        NOT NULL DEFAULT 0,
                    max_attempts INTEGER
                        NOT NULL DEFAULT 3,
                    retry_base_seconds REAL
                        NOT NULL DEFAULT 2.0,
                    available_at TEXT
                        NOT NULL,
                    last_error TEXT,
                    dead_lettered_at TEXT,
                    cancel_requested INTEGER
                        NOT NULL DEFAULT 0,
                    lease_owner TEXT,
                    lease_expires_at TEXT,
                    heartbeat_at TEXT,
                    queued_at TEXT
                        NOT NULL,
                    claimed_at TEXT,
                    updated_at TEXT
                        NOT NULL,
                    FOREIGN KEY(run_id)
                        REFERENCES workflow_runs(
                            run_id
                        )
                        ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS
                idx_workflow_jobs_status
                ON workflow_run_jobs(
                    queue_status,
                    queued_at
                );

                CREATE INDEX IF NOT EXISTS
                idx_workflow_jobs_lease
                ON workflow_run_jobs(
                    queue_status,
                    lease_expires_at
                );

                CREATE TABLE IF NOT EXISTS
                workflow_workers (
                    worker_id TEXT PRIMARY KEY,
                    worker_status TEXT
                        NOT NULL,
                    capacity INTEGER
                        NOT NULL,
                    active_count INTEGER
                        NOT NULL DEFAULT 0,
                    started_at TEXT
                        NOT NULL,
                    heartbeat_at TEXT
                        NOT NULL,
                    stopped_at TEXT,
                    metadata_json TEXT
                        NOT NULL DEFAULT '{}'
                );

                CREATE INDEX IF NOT EXISTS
                idx_workflow_workers_status
                ON workflow_workers(
                    worker_status,
                    heartbeat_at
                );
                """
            )

            columns = {
                row["name"]
                for row in conn.execute(
                    """
                    PRAGMA table_info(
                        workflow_run_jobs
                    )
                    """
                ).fetchall()
            }

            migrations = {
                "priority": (
                    "INTEGER NOT NULL "
                    "DEFAULT 0"
                ),
                "attempt_count": (
                    "INTEGER NOT NULL "
                    "DEFAULT 0"
                ),
                "max_attempts": (
                    "INTEGER NOT NULL "
                    "DEFAULT 3"
                ),
                "retry_base_seconds": (
                    "REAL NOT NULL "
                    "DEFAULT 2.0"
                ),
                "available_at": (
                    "TEXT NOT NULL "
                    "DEFAULT ''"
                ),
                "last_error": "TEXT",
                "dead_lettered_at": "TEXT",
            }

            for column_name, definition in (
                migrations.items()
            ):

                if column_name in columns:

                    continue

                conn.execute(
                    "ALTER TABLE "
                    "workflow_run_jobs "
                    f"ADD COLUMN {column_name} "
                    f"{definition}"
                )

            conn.execute(
                """
                UPDATE workflow_run_jobs
                SET available_at = queued_at
                WHERE available_at IS NULL
                OR available_at = ''
                """
            )

            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS
                idx_workflow_jobs_schedule
                ON workflow_run_jobs(
                    queue_status,
                    available_at,
                    priority DESC,
                    queued_at
                )
                """
            )

            conn.commit()

    @staticmethod
    def _normalize_key(
        value: str | None,
    ) -> str | None:

        if value is None:

            return None

        normalized = value.strip()

        if not normalized:

            return None

        if len(normalized) > 128:

            raise ValueError(
                "Idempotency key must not "
                "exceed 128 characters."
            )

        return normalized

    @staticmethod
    def _next_sequence(
        conn: sqlite3.Connection,
        run_id: str,
    ) -> int:

        row = conn.execute(
            """
            SELECT COALESCE(
                MAX(sequence_no),
                -1
            ) AS max_sequence
            FROM workflow_run_events
            WHERE run_id = ?
            """,
            (
                run_id,
            ),
        ).fetchone()

        return (
            int(
                row["max_sequence"]
            )
            + 1
        )

    @staticmethod
    def _lease_expiry(
        lease_seconds: float,
    ) -> str:

        return (
            datetime.now(
                timezone.utc
            )
            + timedelta(
                seconds=max(
                    float(
                        lease_seconds
                    ),
                    0.05,
                )
            )
        ).isoformat()

    @staticmethod
    def _normalize_priority(
        priority: int,
    ) -> int:

        normalized = int(
            priority
        )

        if not -100 <= normalized <= 100:

            raise ValueError(
                "Workflow priority must be "
                "between -100 and 100."
            )

        return normalized

    @staticmethod
    def _normalize_max_attempts(
        max_attempts: int,
    ) -> int:

        normalized = int(
            max_attempts
        )

        if not 1 <= normalized <= 10:

            raise ValueError(
                "Workflow max attempts must "
                "be between 1 and 10."
            )

        return normalized

    @staticmethod
    def _normalize_retry_base(
        retry_base_seconds: float,
    ) -> float:

        normalized = float(
            retry_base_seconds
        )

        if not 0.01 <= normalized <= 3600.0:

            raise ValueError(
                "Workflow retry base seconds "
                "must be between 0.01 and 3600."
            )

        return normalized

    @staticmethod
    def _available_time(
        delay_seconds: float,
    ) -> str:

        return (
            datetime.now(
                timezone.utc
            )
            + timedelta(
                seconds=max(
                    float(
                        delay_seconds
                    ),
                    0.0,
                )
            )
        ).isoformat()

    def enqueue(
        self,
        request: ChapterWorkflowRequest,
        *,
        resume_from_run_id: str | None = None,
        redraft_of: str | None = None,
        replan_from_run_id: str | None = None,
        bind_in_transaction: Callable[[sqlite3.Connection, str], None] | None = None,
        idempotency_key: str | None = None,
        priority: int = 0,
        max_attempts: int = 3,
        retry_base_seconds: float = 2.0,
        timeout_seconds: float = 900.0,
        max_queued_jobs: int = 1000,
        max_active_per_user: int = 8,
    ) -> tuple[
        str,
        bool,
    ]:

        normalized_key = (
            self._normalize_key(
                idempotency_key
            )
        )

        normalized_priority = (
            self._normalize_priority(
                priority
            )
        )

        normalized_max_attempts = (
            self._normalize_max_attempts(
                max_attempts
            )
        )

        normalized_retry_base = (
            self._normalize_retry_base(
                retry_base_seconds
            )
        )

        normalized_timeout = (
            self._normalize_timeout(
                timeout_seconds
            )
        )

        normalized_queue_limit = max(
            int(max_queued_jobs),
            0,
        )

        normalized_user_limit = max(
            int(max_active_per_user),
            0,
        )

        run_id = str(
            uuid.uuid4()
        )

        now = _utc_now()

        request_payload = (
            request.model_dump(
                mode="json"
            )
        )
        parent_run_id: str | None = None
        root_run_id = run_id
        from app.workflows.continuity_repair import SOURCE_EDIT
        proof = request.metadata.get("reviewed_redraft")
        if replan_from_run_id is not None:
            if (redraft_of or resume_from_run_id or proof or not bind_in_transaction or not normalized_key
                    or request.metadata.get("scene_checkpoint") or request.metadata.get("resumed_from_run_id")):
                raise ValueError("A plan revision requires a separately bound empty draft.")
            previous = self.run_storage.get_run(replan_from_run_id)
            original = previous["request"]
            if (previous["novel_id"] != request.novel_id or previous["user_id"] != request.user_id
                    or previous["quality_gate_passed"] or original["chapter_plan_id"] != request.chapter_plan_id
                    or original["chapter_plan_revision"] >= request.chapter_plan_revision
                    or any(not request.metadata.get(key) or original["metadata"].get(key) != request.metadata[key]
                           for key in ("orchestration_id", "orchestration_sequence_no"))):
                raise ValueError("Cannot restart a draft from an unrelated plan.")
            root_run_id = previous["root_run_id"]
            parent_run_id = replan_from_run_id
        if isinstance(proof, dict) and proof.get("action") == SOURCE_EDIT:
            from app.orchestrator.redraft import SourceEditDecision
            source_edit = SourceEditDecision.model_validate(proof)
            if (redraft_of != source_edit.rejected_run_id or idempotency_key != source_edit.job_key
                    or not bind_in_transaction or max_attempts != 1):
                raise ValueError("An explicit one-shot orchestration binding is required for source correction.")
            source_edit.load(self.run_storage.get_run(redraft_of), request)
        if redraft_of is not None:
            if resume_from_run_id or not bind_in_transaction or max_attempts != 1:
                raise ValueError("A rejected draft requires one separately bound new generation.")
            parent = self.run_storage.get_run(redraft_of)
            decision = request.metadata.get("reviewed_redraft") or {}
            replay = decision.get("action") == "replay_crashed_redraft_once"
            empty = decision.get("action") == "recover_empty_completion_once"
            if empty:
                from app.orchestrator.redraft import EmptyDraftReplay, verify_empty_completion

                verify_empty_completion(parent, EmptyDraftReplay.model_validate(decision), request_payload)
            if replay and (decision.get("crashed_run_id") != redraft_of
                           or parent["execution_status"] != "dead_letter"
                           or parent["error"] != decision.get("crash_error")
                           or parent["result"] or parent["latest_content"] or parent["resumable"]):
                raise ValueError("Cannot replay a completed or retained draft.")
            if (parent["novel_id"] != request.novel_id or parent["user_id"] != request.user_id
                    or parent["quality_gate_passed"] or (not replay and not empty and not parent["resumable"])
                    or parent["request"]["chapter_plan_id"] != request.chapter_plan_id
                    or parent["request"]["chapter_plan_revision"] != request.chapter_plan_revision
                    or request.metadata.get("resumed_from_run_id") or request.metadata.get("scene_checkpoint")):
                raise ValueError("Cannot redraft this workflow source.")
            parent_run_id = redraft_of
            root_run_id = parent["root_run_id"]
        if resume_from_run_id is not None:
            from app.workflows.length_edit import reject_unbound_length_resume

            parent = self.run_storage.get_run(resume_from_run_id)
            if not parent["resumable"]:
                raise ValueError("Workflow run is not resumable.")
            reject_unbound_length_resume(parent)

            parent_result = parent.get("result") or {}
            parent_metadata = parent_result.get("metadata") or {}
            scene_checkpoint: dict[str, Any] | None = None
            if (
                parent_metadata.get("segmented_draft_used")
                and parent_metadata.get("failed_stage") == "draft"
                and parent_metadata.get("failed_segment")
            ):
                scene_checkpoint = self.run_storage.select_scene_checkpoint(
                    resume_from_run_id,
                    source_digest=(
                        str(parent_metadata.get("scene_plan_source_digest") or "")
                        or None
                    ),
                )

            checkpoint_content = str(
                (
                    scene_checkpoint.get("prefix_content")
                    if scene_checkpoint is not None
                    else parent.get("latest_content")
                )
                or ""
            )
            if not checkpoint_content.strip():
                raise ValueError("Workflow run has no valid checkpoint content.")

            metadata = dict(request_payload.get("metadata") or {})
            metadata.update(
                {
                    "resumed_from_run_id": resume_from_run_id,
                    "root_run_id": parent["root_run_id"],
                    "checkpoint_content_length": len(checkpoint_content),
                    "scene_checkpoint": (
                        {
                            key: value
                            for key, value in scene_checkpoint.items()
                            if key != "prefix_content"
                        }
                        if scene_checkpoint is not None
                        else None
                    ),
                }
            )
            request_payload["metadata"] = metadata
            parent_run_id = resume_from_run_id
            root_run_id = parent["root_run_id"]

        with self._connect() as conn:

            conn.execute(
                "BEGIN IMMEDIATE"
            )

            if normalized_key is not None:

                existing = conn.execute(
                    """
                    SELECT run_id
                    FROM workflow_run_jobs
                    WHERE idempotency_key = ?
                    """,
                    (
                        normalized_key,
                    ),
                ).fetchone()

                if existing is not None:
                    if replan_from_run_id is not None:
                        raise ValueError("Replanned chapter job already exists.")

                    conn.commit()

                    return (
                        existing["run_id"],
                        True,
                    )

            if normalized_queue_limit > 0:

                queued_count = int(
                    conn.execute(
                        """
                        SELECT COUNT(*) AS count
                        FROM workflow_run_jobs
                        WHERE queue_status IN (
                            'queued',
                            'retry_wait'
                        )
                        """
                    ).fetchone()["count"]
                )

                if queued_count >= normalized_queue_limit:

                    self._increment_counter(
                        conn,
                        "queue_full_rejections",
                    )
                    conn.commit()
                    raise WorkflowQueueFullError(
                        "Workflow queue is full.",
                        code="queue_full",
                    )

            if normalized_user_limit > 0:

                active_count = int(
                    conn.execute(
                        """
                        SELECT COUNT(*) AS count
                        FROM workflow_run_jobs AS jobs
                        JOIN workflow_runs AS runs
                            ON runs.run_id = jobs.run_id
                        WHERE runs.user_id = ?
                        AND jobs.queue_status IN (
                            'queued',
                            'retry_wait',
                            'running',
                            'cancelling'
                        )
                        """,
                        (request.user_id,),
                    ).fetchone()["count"]
                )

                if active_count >= normalized_user_limit:

                    self._increment_counter(
                        conn,
                        "user_quota_rejections",
                    )
                    conn.commit()
                    raise WorkflowUserQuotaError(
                        "Workflow active-job quota "
                        "was reached for this user.",
                        code="user_quota_exceeded",
                    )

            conn.execute(
                """
                INSERT INTO workflow_runs (
                    run_id,
                    root_run_id,
                    parent_run_id,
                    user_id,
                    novel_id,
                    workflow_type,
                    execution_status,
                    workflow_status,
                    quality_gate_passed,
                    resumable,
                    revision_rounds,
                    request_json,
                    result_json,
                    latest_content,
                    error,
                    created_at,
                    updated_at,
                    completed_at
                )
                VALUES (
                    ?,
                    ?,
                    ?,
                    ?,
                    ?,
                    'chapter_production',
                    'queued',
                    NULL,
                    0,
                    0,
                    0,
                    ?,
                    NULL,
                    '',
                    NULL,
                    ?,
                    ?,
                    NULL
                )
                """,
                (
                    run_id,
                    root_run_id,
                    parent_run_id,
                    request.user_id,
                    request.novel_id,
                    _json_dumps(
                        request_payload
                    ),
                    now,
                    now,
                ),
            )

            conn.execute(
                """
                INSERT INTO workflow_run_jobs (
                    run_id,
                    idempotency_key,
                    queue_status,
                    priority,
                    attempt_count,
                    max_attempts,
                    retry_base_seconds,
                    timeout_seconds,
                    timed_out_count,
                    available_at,
                    last_error,
                    dead_lettered_at,
                    cancel_requested,
                    lease_owner,
                    lease_expires_at,
                    heartbeat_at,
                    queued_at,
                    claimed_at,
                    updated_at
                )
                VALUES (
                    ?,
                    ?,
                    'queued',
                    ?,
                    0,
                    ?,
                    ?,
                    ?,
                    0,
                    ?,
                    NULL,
                    NULL,
                    0,
                    NULL,
                    NULL,
                    NULL,
                    ?,
                    NULL,
                    ?
                )
                """,
                (
                    run_id,
                    normalized_key,
                    normalized_priority,
                    normalized_max_attempts,
                    normalized_retry_base,
                    normalized_timeout,
                    now,
                    now,
                    now,
                ),
            )

            WorkflowRunStorage._insert_event(
                conn,
                run_id=run_id,
                sequence_no=0,
                event_type="run_queued",
                payload={
                    "idempotency_key": (
                        normalized_key
                    ),
                    "priority": (
                        normalized_priority
                    ),
                    "max_attempts": (
                        normalized_max_attempts
                    ),
                    "retry_base_seconds": (
                        normalized_retry_base
                    ),
                    "timeout_seconds": (
                        normalized_timeout
                    ),
                    "max_queued_jobs": (
                        normalized_queue_limit
                    ),
                    "max_active_per_user": (
                        normalized_user_limit
                    ),
                    "resumed_from_run_id": resume_from_run_id,
                    **({"redraft_of": redraft_of} if redraft_of else {}),
                    **({"replan_from_run_id": replan_from_run_id} if replan_from_run_id else {}),
                },
            )

            if bind_in_transaction is not None:
                bind_in_transaction(conn, run_id)
            conn.commit()

        return (
            run_id,
            False,
        )

    def get_control(
        self,
        run_id: str,
    ) -> dict[str, Any]:

        with self._connect() as conn:

            row = conn.execute(
                """
                SELECT *
                FROM workflow_run_jobs
                WHERE run_id = ?
                """,
                (
                    run_id,
                ),
            ).fetchone()

        if row is None:

            raise KeyError(
                f"Workflow job not found: "
                f"{run_id}"
            )

        return {
            "run_id": row["run_id"],
            "queue_status": (
                row["queue_status"]
            ),
            "idempotency_key": (
                row["idempotency_key"]
            ),
            "priority": int(
                row["priority"]
            ),
            "attempt_count": int(
                row["attempt_count"]
            ),
            "max_attempts": int(
                row["max_attempts"]
            ),
            "retry_base_seconds": float(
                row["retry_base_seconds"]
            ),
            "timeout_seconds": float(
                row["timeout_seconds"]
            ),
            "timed_out_count": int(
                row["timed_out_count"]
            ),
            "available_at": (
                row["available_at"]
            ),
            "last_error": (
                row["last_error"]
            ),
            "dead_lettered_at": (
                row["dead_lettered_at"]
            ),
            "cancel_requested": bool(
                row["cancel_requested"]
            ),
            "lease_owner": (
                row["lease_owner"]
            ),
            "lease_expires_at": (
                row["lease_expires_at"]
            ),
            "heartbeat_at": (
                row["heartbeat_at"]
            ),
            "queued_at": (
                row["queued_at"]
            ),
            "claimed_at": (
                row["claimed_at"]
            ),
            "updated_at": (
                row["updated_at"]
            ),
        }

    def claim_next(
        self,
        *,
        worker_id: str,
        lease_seconds: float,
        only_run_id: str | None = None,
    ) -> tuple[
        str,
        ChapterWorkflowRequest,
    ] | None:

        now = _utc_now()

        lease_expires_at = (
            self._lease_expiry(
                lease_seconds
            )
        )

        with self._connect() as conn:

            conn.execute(
                "BEGIN IMMEDIATE"
            )

            row = conn.execute(
                """
                SELECT
                    jobs.run_id,
                    jobs.queue_status,
                    jobs.priority,
                    jobs.attempt_count,
                    jobs.max_attempts,
                    runs.request_json
                FROM workflow_run_jobs
                    AS jobs
                JOIN workflow_runs
                    AS runs
                    ON runs.run_id =
                        jobs.run_id
                WHERE jobs.queue_status
                    IN (
                        'queued',
                        'retry_wait'
                    )
                AND jobs.available_at <= ?
                AND (? IS NULL OR jobs.run_id = ?)
                ORDER BY
                    jobs.priority DESC,
                    jobs.available_at ASC,
                    jobs.queued_at ASC
                LIMIT 1
                """,
                (
                    now, only_run_id, only_run_id,
                ),
            ).fetchone()

            if row is None:

                conn.commit()

                return None

            run_id = row["run_id"]

            attempt_count = (
                int(
                    row["attempt_count"]
                )
                + 1
            )

            previous_queue_status = (
                row["queue_status"]
            )

            updated = conn.execute(
                """
                UPDATE workflow_run_jobs
                SET
                    queue_status =
                        'running',
                    attempt_count = ?,
                    lease_owner = ?,
                    lease_expires_at = ?,
                    heartbeat_at = ?,
                    claimed_at =
                        COALESCE(
                            claimed_at,
                            ?
                        ),
                    updated_at = ?
                WHERE run_id = ?
                AND queue_status IN (
                    'queued',
                    'retry_wait'
                )
                AND available_at <= ?
                """,
                (
                    attempt_count,
                    worker_id,
                    lease_expires_at,
                    now,
                    now,
                    now,
                    run_id,
                    now,
                ),
            ).rowcount

            if updated != 1:

                conn.rollback()

                return None

            conn.execute(
                """
                UPDATE workflow_runs
                SET
                    execution_status =
                        'running',
                    updated_at = ?,
                    completed_at = NULL
                WHERE run_id = ?
                """,
                (
                    now,
                    run_id,
                ),
            )

            sequence_no = (
                self._next_sequence(
                    conn,
                    run_id,
                )
            )

            WorkflowRunStorage._insert_event(
                conn,
                run_id=run_id,
                sequence_no=(
                    sequence_no
                ),
                event_type="run_claimed",
                payload={
                    "worker_id": worker_id,
                    "lease_expires_at": (
                        lease_expires_at
                    ),
                    "priority": int(
                        row["priority"]
                    ),
                    "attempt_count": (
                        attempt_count
                    ),
                    "max_attempts": int(
                        row["max_attempts"]
                    ),
                    "previous_queue_status": (
                        previous_queue_status
                    ),
                },
            )

            conn.commit()

        request_payload = json.loads(
            row["request_json"]
        )

        return (
            run_id,
            ChapterWorkflowRequest
            .model_validate(
                request_payload
            ),
        )

    def heartbeat(
        self,
        run_id: str,
        *,
        worker_id: str,
        lease_seconds: float,
    ) -> bool:

        now = _utc_now()

        lease_expires_at = (
            self._lease_expiry(
                lease_seconds
            )
        )

        with self._connect() as conn:

            updated = conn.execute(
                """
                UPDATE workflow_run_jobs
                SET
                    heartbeat_at = ?,
                    lease_expires_at = ?,
                    updated_at = ?
                WHERE run_id = ?
                AND lease_owner = ?
                AND queue_status IN (
                    'running',
                    'cancelling'
                )
                """,
                (
                    now,
                    lease_expires_at,
                    now,
                    run_id,
                    worker_id,
                ),
            ).rowcount

            conn.commit()

        return updated == 1

    def is_cancel_requested(
        self,
        run_id: str,
    ) -> bool:

        with self._connect() as conn:

            row = conn.execute(
                """
                SELECT cancel_requested
                FROM workflow_run_jobs
                WHERE run_id = ?
                """,
                (
                    run_id,
                ),
            ).fetchone()

        if row is None:

            raise KeyError(
                f"Workflow job not found: "
                f"{run_id}"
            )

        return bool(
            row["cancel_requested"]
        )

    def request_cancel(
        self,
        run_id: str,
    ) -> dict[str, Any]:

        now = _utc_now()

        with self._connect() as conn:

            conn.execute(
                "BEGIN IMMEDIATE"
            )

            row = conn.execute(
                """
                SELECT queue_status
                FROM workflow_run_jobs
                WHERE run_id = ?
                """,
                (
                    run_id,
                ),
            ).fetchone()

            if row is None:

                conn.rollback()

                raise KeyError(
                    f"Workflow job not "
                    f"found: {run_id}"
                )

            queue_status = (
                row["queue_status"]
            )

            if queue_status in {
                "cancelled",
                "completed",
                "failed",
                "dead_letter",
            }:

                conn.commit()

                return self.get_control(
                    run_id
                )

            sequence_no = (
                self._next_sequence(
                    conn,
                    run_id,
                )
            )

            if queue_status in {
                "queued",
                "retry_wait",
            }:

                conn.execute(
                    """
                    UPDATE workflow_run_jobs
                    SET
                        queue_status =
                            'cancelled',
                        cancel_requested = 1,
                        lease_owner = NULL,
                        lease_expires_at =
                            NULL,
                        heartbeat_at = NULL,
                        updated_at = ?
                    WHERE run_id = ?
                    """,
                    (
                        now,
                        run_id,
                    ),
                )

                conn.execute(
                    """
                    UPDATE workflow_runs
                    SET
                        execution_status =
                            'cancelled',
                        resumable = 0,
                        updated_at = ?,
                        completed_at = ?
                    WHERE run_id = ?
                    """,
                    (
                        now,
                        now,
                        run_id,
                    ),
                )

                event_type = (
                    "run_cancelled"
                )

            else:

                conn.execute(
                    """
                    UPDATE workflow_run_jobs
                    SET
                        queue_status =
                            'cancelling',
                        cancel_requested = 1,
                        updated_at = ?
                    WHERE run_id = ?
                    """,
                    (
                        now,
                        run_id,
                    ),
                )

                conn.execute(
                    """
                    UPDATE workflow_runs
                    SET
                        execution_status =
                            'cancelling',
                        updated_at = ?
                    WHERE run_id = ?
                    """,
                    (
                        now,
                        run_id,
                    ),
                )

                event_type = (
                    "cancel_requested"
                )

            WorkflowRunStorage._insert_event(
                conn,
                run_id=run_id,
                sequence_no=(
                    sequence_no
                ),
                event_type=event_type,
                payload={
                    "previous_queue_status": (
                        queue_status
                    ),
                },
            )

            conn.commit()

        return self.get_control(
            run_id
        )

    def mark_cancelled(
        self,
        run_id: str,
        *,
        reason: str,
    ) -> None:

        now = _utc_now()

        with self._connect() as conn:

            conn.execute(
                "BEGIN IMMEDIATE"
            )

            row = conn.execute(
                """
                SELECT queue_status
                FROM workflow_run_jobs
                WHERE run_id = ?
                """,
                (
                    run_id,
                ),
            ).fetchone()

            if row is None:

                conn.rollback()

                raise KeyError(
                    f"Workflow job not "
                    f"found: {run_id}"
                )

            if (
                row["queue_status"]
                == "cancelled"
            ):

                conn.commit()

                return

            conn.execute(
                """
                UPDATE workflow_run_jobs
                SET
                    queue_status =
                        'cancelled',
                    cancel_requested = 1,
                    lease_owner = NULL,
                    lease_expires_at = NULL,
                    heartbeat_at = NULL,
                    updated_at = ?
                WHERE run_id = ?
                """,
                (
                    now,
                    run_id,
                ),
            )

            conn.execute(
                """
                UPDATE workflow_runs
                SET
                    execution_status =
                        'cancelled',
                    resumable = 0,
                    error = ?,
                    updated_at = ?,
                    completed_at = ?
                WHERE run_id = ?
                """,
                (
                    reason,
                    now,
                    now,
                    run_id,
                ),
            )

            sequence_no = (
                self._next_sequence(
                    conn,
                    run_id,
                )
            )

            WorkflowRunStorage._insert_event(
                conn,
                run_id=run_id,
                sequence_no=(
                    sequence_no
                ),
                event_type="run_cancelled",
                payload={
                    "reason": reason
                },
            )

            conn.commit()

    def mark_terminal(
        self,
        run_id: str,
    ) -> None:

        now = _utc_now()

        with self._connect() as conn:

            row = conn.execute(
                """
                SELECT execution_status
                FROM workflow_runs
                WHERE run_id = ?
                """,
                (
                    run_id,
                ),
            ).fetchone()

            if row is None:

                raise KeyError(
                    f"Workflow run not found: "
                    f"{run_id}"
                )

            queue_status = (
                "failed"
                if row[
                    "execution_status"
                ]
                == "failed"
                else "completed"
            )

            conn.execute(
                """
                UPDATE workflow_run_jobs
                SET
                    queue_status = ?,
                    lease_owner = NULL,
                    lease_expires_at = NULL,
                    heartbeat_at = NULL,
                    updated_at = ?
                WHERE run_id = ?
                """,
                (
                    queue_status,
                    now,
                    run_id,
                ),
            )

            conn.commit()

    def mark_failed(
        self,
        run_id: str,
    ) -> None:

        now = _utc_now()

        with self._connect() as conn:

            conn.execute(
                """
                UPDATE workflow_run_jobs
                SET
                    queue_status = 'failed',
                    lease_owner = NULL,
                    lease_expires_at = NULL,
                    heartbeat_at = NULL,
                    updated_at = ?
                WHERE run_id = ?
                """,
                (
                    now,
                    run_id,
                ),
            )

            conn.commit()

    def handle_failure(
        self,
        run_id: str,
        *,
        worker_id: str,
        error: str,
        retryable: bool = True,
        max_retry_delay_seconds: float = 300.0,
    ) -> dict[str, Any]:

        now = _utc_now()

        with self._connect() as conn:

            conn.execute(
                "BEGIN IMMEDIATE"
            )

            row = conn.execute(
                """
                SELECT
                    queue_status,
                    lease_owner,
                    cancel_requested,
                    attempt_count,
                    max_attempts,
                    retry_base_seconds
                FROM workflow_run_jobs
                WHERE run_id = ?
                """,
                (
                    run_id,
                ),
            ).fetchone()

            if row is None:

                conn.rollback()

                raise KeyError(
                    f"Workflow job not found: "
                    f"{run_id}"
                )

            if (
                row["lease_owner"]
                != worker_id
                or row["queue_status"]
                not in {
                    "running",
                    "cancelling",
                }
            ):

                conn.rollback()

                return self.get_control(
                    run_id
                )

            if bool(
                row["cancel_requested"]
            ):

                conn.rollback()

                self.mark_cancelled(
                    run_id,
                    reason=(
                        "Cancellation requested "
                        "while handling failure."
                    ),
                )

                return self.get_control(
                    run_id
                )

            attempt_count = int(
                row["attempt_count"]
            )

            max_attempts = int(
                row["max_attempts"]
            )

            sequence_no = (
                self._next_sequence(
                    conn,
                    run_id,
                )
            )

            if retryable and attempt_count < max_attempts:

                retry_base = float(
                    row[
                        "retry_base_seconds"
                    ]
                )

                delay_seconds = min(
                    retry_base
                    * (
                        2
                        ** max(
                            attempt_count - 1,
                            0,
                        )
                    ),
                    max(
                        float(
                            max_retry_delay_seconds
                        ),
                        0.01,
                    ),
                )

                available_at = (
                    self._available_time(
                        delay_seconds
                    )
                )

                conn.execute(
                    """
                    UPDATE workflow_run_jobs
                    SET
                        queue_status =
                            'retry_wait',
                        available_at = ?,
                        last_error = ?,
                        lease_owner = NULL,
                        lease_expires_at = NULL,
                        heartbeat_at = NULL,
                        updated_at = ?
                    WHERE run_id = ?
                    """,
                    (
                        available_at,
                        error,
                        now,
                        run_id,
                    ),
                )

                conn.execute(
                    """
                    UPDATE workflow_runs
                    SET
                        execution_status =
                            'retrying',
                        error = ?,
                        resumable = 0,
                        updated_at = ?,
                        completed_at = NULL
                    WHERE run_id = ?
                    """,
                    (
                        error,
                        now,
                        run_id,
                    ),
                )

                WorkflowRunStorage._insert_event(
                    conn,
                    run_id=run_id,
                    sequence_no=(
                        sequence_no
                    ),
                    event_type=(
                        "retry_scheduled"
                    ),
                    payload={
                        "worker_id": worker_id,
                        "attempt_count": (
                            attempt_count
                        ),
                        "max_attempts": (
                            max_attempts
                        ),
                        "delay_seconds": (
                            delay_seconds
                        ),
                        "available_at": (
                            available_at
                        ),
                        "error": error,
                    },
                )

            else:

                conn.execute(
                    """
                    UPDATE workflow_run_jobs
                    SET
                        queue_status =
                            'dead_letter',
                        available_at = ?,
                        last_error = ?,
                        dead_lettered_at = ?,
                        lease_owner = NULL,
                        lease_expires_at = NULL,
                        heartbeat_at = NULL,
                        updated_at = ?
                    WHERE run_id = ?
                    """,
                    (
                        now,
                        error,
                        now,
                        now,
                        run_id,
                    ),
                )

                conn.execute(
                    """
                    UPDATE workflow_runs
                    SET
                        execution_status =
                            'dead_letter',
                        error = ?,
                        resumable = 0,
                        updated_at = ?,
                        completed_at = ?
                    WHERE run_id = ?
                    """,
                    (
                        error,
                        now,
                        now,
                        run_id,
                    ),
                )

                WorkflowRunStorage._insert_event(
                    conn,
                    run_id=run_id,
                    sequence_no=(
                        sequence_no
                    ),
                    event_type=(
                        "run_dead_lettered"
                    ),
                    payload={
                        "worker_id": worker_id,
                        "attempt_count": (
                            attempt_count
                        ),
                        "max_attempts": (
                            max_attempts
                        ),
                        "automatic_retry_suppressed": not retryable,
                        "error": error,
                    },
                )

            conn.commit()

        return self.get_control(
            run_id
        )

    def retry_run(
        self,
        run_id: str,
        *,
        reset_attempts: bool = True,
        priority: int | None = None,
        max_attempts: int | None = None,
        retry_base_seconds: float
        | None = None,
        timeout_seconds: float
        | None = None,
        request: ChapterWorkflowRequest | None = None,
    ) -> dict[str, Any]:

        now = _utc_now()

        with self._connect() as conn:

            conn.execute(
                "BEGIN IMMEDIATE"
            )

            row = conn.execute(
                """
                SELECT *
                FROM workflow_run_jobs
                WHERE run_id = ?
                """,
                (
                    run_id,
                ),
            ).fetchone()

            if row is None:

                conn.rollback()

                raise KeyError(
                    f"Workflow job not found: "
                    f"{run_id}"
                )

            if row["queue_status"] not in {
                "dead_letter",
                "failed",
            }:

                conn.rollback()

                raise ValueError(
                    "Only failed or dead-letter "
                    "workflow runs can be retried."
                )

            original = conn.execute("SELECT request_json FROM workflow_runs WHERE run_id=?", (run_id,)).fetchone()
            original_request = json.loads(original["request_json"])
            metadata = original_request.get("metadata") or {}
            if metadata.get("reviewed_redraft") or (
                self._managed_run(metadata) and (
                    request is None or reset_attempts
                    or request.metadata.get("orchestration_id") != metadata.get("orchestration_id")
                    or request.metadata.get("orchestration_sequence_no") != metadata.get("orchestration_sequence_no")
                    or request.metadata.get("production_authorization") != metadata.get("production_authorization")
                    or request.chapter_plan_id != original_request.get("chapter_plan_id")
                    or request.chapter_plan_revision != original_request.get("chapter_plan_revision")
                )
            ):
                raise ValueError("Use the owning orchestration to recover an authorized chapter.")
            if self._managed_run(metadata):
                # Serialize with plan rebind and reject a stale in-flight retry, even
                # when it still carries the old request and valid authorization.
                bound = conn.execute(
                    """SELECT 1 FROM novel_orchestration_steps
                       WHERE orchestration_id=? AND sequence_no=? AND workflow_run_id=?
                         AND chapter_plan_id=? AND chapter_plan_revision=? AND status='failed'""",
                    (metadata["orchestration_id"], metadata["orchestration_sequence_no"], run_id,
                     request.chapter_plan_id, request.chapter_plan_revision),
                ).fetchone()
                if not bound:
                    raise ValueError("Cannot overwrite a superseded chapter attempt.")

            normalized_priority = (
                int(
                    row["priority"]
                )
                if priority is None
                else self._normalize_priority(
                    priority
                )
            )

            normalized_max_attempts = (
                int(
                    row["max_attempts"]
                )
                if max_attempts is None
                else (
                    self
                    ._normalize_max_attempts(
                        max_attempts
                    )
                )
            )

            normalized_retry_base = (
                float(
                    row[
                        "retry_base_seconds"
                    ]
                )
                if retry_base_seconds is None
                else (
                    self
                    ._normalize_retry_base(
                        retry_base_seconds
                    )
                )
            )

            normalized_timeout = (
                float(
                    row[
                        "timeout_seconds"
                    ]
                )
                if timeout_seconds is None
                else self._normalize_timeout(
                    timeout_seconds
                )
            )

            attempt_count = (
                0
                if reset_attempts
                else int(
                    row["attempt_count"]
                )
            )

            conn.execute(
                """
                UPDATE workflow_run_jobs
                SET
                    queue_status = 'queued',
                    priority = ?,
                    attempt_count = ?,
                    max_attempts = ?,
                    retry_base_seconds = ?,
                    timeout_seconds = ?,
                    available_at = ?,
                    last_error = NULL,
                    dead_lettered_at = NULL,
                    cancel_requested = 0,
                    lease_owner = NULL,
                    lease_expires_at = NULL,
                    heartbeat_at = NULL,
                    claimed_at = NULL,
                    updated_at = ?
                WHERE run_id = ?
                """,
                (
                    normalized_priority,
                    attempt_count,
                    normalized_max_attempts,
                    normalized_retry_base,
                    normalized_timeout,
                    now,
                    now,
                    run_id,
                ),
            )

            conn.execute(
                """
                UPDATE workflow_runs
                SET
                    execution_status =
                        'queued',
                    error = NULL,
                    resumable = 0,
                    result_json = NULL,
                    latest_content = '',
                    workflow_status = NULL,
                    quality_gate_passed = 0,
                    revision_rounds = 0,
                    updated_at = ?,
                    completed_at = NULL
                WHERE run_id = ?
                """,
                (
                    now,
                    run_id,
                ),
            )

            conn.execute(
                """
                DELETE FROM
                    workflow_chapter_versions
                WHERE run_id = ?
                """,
                (
                    run_id,
                ),
            )

            sequence_no = (
                self._next_sequence(
                    conn,
                    run_id,
                )
            )

            if request is not None:
                conn.execute(
                    """
                    UPDATE workflow_runs
                    SET request_json = ?,
                        updated_at = ?
                    WHERE run_id = ?
                    """,
                    (
                        _json_dumps(request.model_dump(mode="json")),
                        now,
                        run_id,
                    ),
                )

            WorkflowRunStorage._insert_event(
                conn,
                run_id=run_id,
                sequence_no=(
                    sequence_no
                ),
                event_type="run_requeued",
                payload={
                    "reset_attempts": (
                        reset_attempts
                    ),
                    "request_review_max_tokens": (
                        request.review_max_tokens
                        if request is not None
                        else None
                    ),
                    "priority": (
                        normalized_priority
                    ),
                    "max_attempts": (
                        normalized_max_attempts
                    ),
                    "retry_base_seconds": (
                        normalized_retry_base
                    ),
                    "timeout_seconds": (
                        normalized_timeout
                    ),
                },
            )

            conn.commit()

        return self.get_control(
            run_id
        )

    def queue_metrics(
        self,
        *,
        worker_stale_after_seconds: float = 90.0,
    ) -> dict[str, Any]:

        now = _utc_now()

        with self._connect() as conn:

            status_rows = conn.execute(
                """
                SELECT
                    queue_status,
                    COUNT(*) AS count
                FROM workflow_run_jobs
                GROUP BY queue_status
                """
            ).fetchall()

            ready_row = conn.execute(
                """
                SELECT COUNT(*) AS count
                FROM workflow_run_jobs
                WHERE queue_status IN (
                    'queued',
                    'retry_wait'
                )
                AND available_at <= ?
                """,
                (
                    now,
                ),
            ).fetchone()

            delayed_row = conn.execute(
                """
                SELECT COUNT(*) AS count
                FROM workflow_run_jobs
                WHERE queue_status =
                    'retry_wait'
                AND available_at > ?
                """,
                (
                    now,
                ),
            ).fetchone()

            priority_row = conn.execute(
                """
                SELECT
                    MIN(priority) AS minimum,
                    MAX(priority) AS maximum,
                    AVG(priority) AS average
                FROM workflow_run_jobs
                """
            ).fetchone()

        status_counts = {
            row["queue_status"]: int(
                row["count"]
            )
            for row in status_rows
        }

        workers = self.list_workers(
            stale_after_seconds=(
                worker_stale_after_seconds
            )
        )

        worker_status_counts: dict[
            str,
            int,
        ] = {}

        for worker in workers:

            worker_status = worker[
                "worker_status"
            ]

            worker_status_counts[
                worker_status
            ] = (
                worker_status_counts.get(
                    worker_status,
                    0,
                )
                + 1
            )

        total_jobs = sum(
            status_counts.values()
        )

        average = priority_row[
            "average"
        ]

        return {
            "total_jobs": total_jobs,
            "status_counts": (
                status_counts
            ),
            "ready_count": int(
                ready_row["count"]
            ),
            "delayed_retry_count": int(
                delayed_row["count"]
            ),
            "dead_letter_count": int(
                status_counts.get(
                    "dead_letter",
                    0,
                )
            ),
            "priority_min": (
                int(
                    priority_row[
                        "minimum"
                    ]
                )
                if priority_row[
                    "minimum"
                ]
                is not None
                else None
            ),
            "priority_max": (
                int(
                    priority_row[
                        "maximum"
                    ]
                )
                if priority_row[
                    "maximum"
                ]
                is not None
                else None
            ),
            "priority_average": (
                float(
                    average
                )
                if average is not None
                else None
            ),
            "worker_status_counts": (
                worker_status_counts
            ),
        }

    def list_dead_letters(
        self,
        *,
        limit: int = 100,
    ) -> list[dict[str, Any]]:

        normalized_limit = min(
            max(
                int(limit),
                1,
            ),
            500,
        )

        with self._connect() as conn:

            rows = conn.execute(
                """
                SELECT
                    jobs.run_id,
                    runs.user_id,
                    runs.novel_id,
                    jobs.priority,
                    jobs.attempt_count,
                    jobs.max_attempts,
                    jobs.retry_base_seconds,
                    jobs.last_error,
                    jobs.dead_lettered_at,
                    jobs.updated_at
                FROM workflow_run_jobs
                    AS jobs
                JOIN workflow_runs
                    AS runs
                    ON runs.run_id =
                        jobs.run_id
                WHERE jobs.queue_status =
                    'dead_letter'
                ORDER BY
                    jobs.dead_lettered_at DESC,
                    jobs.updated_at DESC
                LIMIT ?
                """,
                (
                    normalized_limit,
                ),
            ).fetchall()

        return [
            {
                "run_id": row["run_id"],
                "user_id": row["user_id"],
                "novel_id": row["novel_id"],
                "priority": int(
                    row["priority"]
                ),
                "attempt_count": int(
                    row["attempt_count"]
                ),
                "max_attempts": int(
                    row["max_attempts"]
                ),
                "retry_base_seconds": float(
                    row[
                        "retry_base_seconds"
                    ]
                ),
                "last_error": (
                    row["last_error"]
                ),
                "dead_lettered_at": (
                    row[
                        "dead_lettered_at"
                    ]
                ),
                "updated_at": (
                    row["updated_at"]
                ),
            }
            for row in rows
        ]

    def register_worker(
        self,
        worker_id: str,
        *,
        capacity: int,
        metadata: dict[str, Any]
        | None = None,
    ) -> None:

        now = _utc_now()

        with self._connect() as conn:

            conn.execute(
                """
                INSERT INTO workflow_workers (
                    worker_id,
                    worker_status,
                    capacity,
                    active_count,
                    started_at,
                    heartbeat_at,
                    stopped_at,
                    metadata_json
                )
                VALUES (
                    ?,
                    'running',
                    ?,
                    0,
                    ?,
                    ?,
                    NULL,
                    ?
                )
                ON CONFLICT(worker_id)
                DO UPDATE SET
                    worker_status =
                        'running',
                    capacity =
                        excluded.capacity,
                    active_count = 0,
                    started_at =
                        excluded.started_at,
                    heartbeat_at =
                        excluded.heartbeat_at,
                    stopped_at = NULL,
                    metadata_json =
                        excluded.metadata_json
                """,
                (
                    worker_id,
                    max(
                        int(capacity),
                        1,
                    ),
                    now,
                    now,
                    _json_dumps(
                        metadata or {}
                    ),
                ),
            )

            conn.commit()

    def heartbeat_worker(
        self,
        worker_id: str,
        *,
        active_count: int,
    ) -> bool:

        now = _utc_now()

        with self._connect() as conn:

            updated = conn.execute(
                """
                UPDATE workflow_workers
                SET
                    worker_status =
                        'running',
                    active_count = ?,
                    heartbeat_at = ?,
                    stopped_at = NULL
                WHERE worker_id = ?
                """,
                (
                    max(
                        int(active_count),
                        0,
                    ),
                    now,
                    worker_id,
                ),
            ).rowcount

            conn.commit()

        return updated == 1

    def mark_worker_stopping(
        self,
        worker_id: str,
    ) -> None:

        now = _utc_now()

        with self._connect() as conn:

            conn.execute(
                """
                UPDATE workflow_workers
                SET
                    worker_status =
                        'stopping',
                    heartbeat_at = ?
                WHERE worker_id = ?
                """,
                (
                    now,
                    worker_id,
                ),
            )

            conn.commit()

    def mark_worker_stopped(
        self,
        worker_id: str,
    ) -> None:

        now = _utc_now()

        with self._connect() as conn:

            conn.execute(
                """
                UPDATE workflow_workers
                SET
                    worker_status =
                        'stopped',
                    active_count = 0,
                    heartbeat_at = ?,
                    stopped_at = ?
                WHERE worker_id = ?
                """,
                (
                    now,
                    now,
                    worker_id,
                ),
            )

            conn.commit()

    def list_workers(
        self,
        *,
        stale_after_seconds: float = 90.0,
    ) -> list[dict[str, Any]]:

        with self._connect() as conn:

            rows = conn.execute(
                """
                SELECT *
                FROM workflow_workers
                ORDER BY started_at ASC
                """
            ).fetchall()

        now = datetime.now(
            timezone.utc
        )

        stale_after = max(
            float(
                stale_after_seconds
            ),
            0.0,
        )

        workers: list[
            dict[str, Any]
        ] = []

        for row in rows:

            heartbeat_at = (
                datetime.fromisoformat(
                    row["heartbeat_at"]
                )
            )

            worker_status = (
                row["worker_status"]
            )

            is_stale = (
                worker_status
                in {
                    "running",
                    "stopping",
                }
                and (
                    now - heartbeat_at
                ).total_seconds()
                > stale_after
            )

            effective_status = (
                "stale"
                if is_stale
                else worker_status
            )

            workers.append(
                {
                    "worker_id": (
                        row["worker_id"]
                    ),
                    "worker_status": (
                        effective_status
                    ),
                    "capacity": int(
                        row["capacity"]
                    ),
                    "active_count": int(
                        row[
                            "active_count"
                        ]
                    ),
                    "started_at": (
                        row["started_at"]
                    ),
                    "heartbeat_at": (
                        row["heartbeat_at"]
                    ),
                    "stopped_at": (
                        row["stopped_at"]
                    ),
                    "metadata": json.loads(
                        row[
                            "metadata_json"
                        ]
                        or "{}"
                    ),
                }
            )

        return workers

    @staticmethod
    def _managed_run(metadata: dict) -> bool:
        policy = metadata.get("production_authorization")
        return bool(metadata.get("orchestration_id") and isinstance(policy, dict)
                    and policy.get("production_mode") == "authorized_auto")

    def release_claim(
        self,
        run_id: str,
        *,
        worker_id: str,
        reason: str,
    ) -> bool:

        now = _utc_now()

        with self._connect() as conn:

            conn.execute(
                "BEGIN IMMEDIATE"
            )

            row = conn.execute(
                """
                SELECT
                    queue_status,
                    cancel_requested,
                    lease_owner,
                    attempt_count,
                    max_attempts
                FROM workflow_run_jobs
                WHERE run_id = ?
                """,
                (
                    run_id,
                ),
            ).fetchone()

            if row is None:

                conn.rollback()

                raise KeyError(
                    f"Workflow job not "
                    f"found: {run_id}"
                )

            if (
                row["lease_owner"]
                != worker_id
                or row["queue_status"]
                not in {
                    "running",
                    "cancelling",
                }
            ):

                conn.rollback()

                return False

            if bool(
                row["cancel_requested"]
            ):

                conn.rollback()

                self.mark_cancelled(
                    run_id,
                    reason=reason,
                )

                return True

            if row["attempt_count"] >= row["max_attempts"]:
                conn.rollback()
                control = self.handle_failure(run_id, worker_id=worker_id, retryable=False, error=reason)
                return control["queue_status"] == "dead_letter"

            conn.execute(
                """
                UPDATE workflow_run_jobs
                SET
                    queue_status = 'queued',
                    available_at = ?,
                    lease_owner = NULL,
                    lease_expires_at = NULL,
                    heartbeat_at = NULL,
                    updated_at = ?
                WHERE run_id = ?
                """,
                (
                    now,
                    now,
                    run_id,
                ),
            )

            conn.execute(
                """
                UPDATE workflow_runs
                SET
                    execution_status =
                        'queued',
                    updated_at = ?
                WHERE run_id = ?
                """,
                (
                    now,
                    run_id,
                ),
            )

            sequence_no = (
                self._next_sequence(
                    conn,
                    run_id,
                )
            )

            WorkflowRunStorage._insert_event(
                conn,
                run_id=run_id,
                sequence_no=(
                    sequence_no
                ),
                event_type="worker_released",
                payload={
                    "worker_id": worker_id,
                    "reason": reason,
                },
            )

            conn.commit()

        return True

    def recover_stale(
        self,
        *,
        only_run_id: str | None = None,
    ) -> list[str]:

        now = _utc_now()

        recovered: list[str] = []

        with self._connect() as conn:

            conn.execute(
                "BEGIN IMMEDIATE"
            )

            rows = conn.execute(
                """
                SELECT
                    run_id,
                    queue_status,
                    cancel_requested, attempt_count, max_attempts
                FROM workflow_run_jobs
                WHERE queue_status IN (
                    'running',
                    'cancelling'
                )
                AND lease_expires_at
                    IS NOT NULL
                AND lease_expires_at < ?
                AND (? IS NULL OR run_id = ?)
                """,
                (
                    now, only_run_id, only_run_id,
                ),
            ).fetchall()

            for row in rows:

                run_id = row["run_id"]

                should_cancel = (
                    bool(
                        row[
                            "cancel_requested"
                        ]
                    )
                    or row["queue_status"]
                    == "cancelling"
                )

                sequence_no = (
                    self._next_sequence(
                        conn,
                        run_id,
                    )
                )

                if should_cancel:

                    conn.execute(
                        """
                        UPDATE
                            workflow_run_jobs
                        SET
                            queue_status =
                                'cancelled',
                            lease_owner = NULL,
                            lease_expires_at =
                                NULL,
                            heartbeat_at = NULL,
                            updated_at = ?
                        WHERE run_id = ?
                        """,
                        (
                            now,
                            run_id,
                        ),
                    )

                    conn.execute(
                        """
                        UPDATE workflow_runs
                        SET
                            execution_status =
                                'cancelled',
                            resumable = 0,
                            error = (
                                'Cancelled after '
                                'worker lease expired.'
                            ),
                            updated_at = ?,
                            completed_at = ?
                        WHERE run_id = ?
                        """,
                        (
                            now,
                            now,
                            run_id,
                        ),
                    )

                    event_type = (
                        "run_cancelled"
                    )

                elif row["attempt_count"] >= row["max_attempts"]:
                    # Losing the last lease must not grant another model call.
                    error = "Workflow lease expired after the final allowed attempt."
                    conn.execute(
                        """UPDATE workflow_run_jobs SET queue_status='dead_letter',
                           last_error=?, dead_lettered_at=?, lease_owner=NULL,
                           lease_expires_at=NULL, heartbeat_at=NULL, updated_at=?
                           WHERE run_id=?""", (error, now, now, run_id),
                    )
                    conn.execute(
                        """UPDATE workflow_runs SET execution_status='dead_letter',
                           error=?, updated_at=?, completed_at=? WHERE run_id=?""",
                        (error, now, now, run_id),
                    )
                    event_type = "run_dead_lettered"
                else:

                    conn.execute(
                        """
                        UPDATE
                            workflow_run_jobs
                        SET
                            queue_status =
                                'queued',
                            available_at = ?,
                            lease_owner = NULL,
                            lease_expires_at =
                                NULL,
                            heartbeat_at = NULL,
                            updated_at = ?
                        WHERE run_id = ?
                        """,
                        (
                            now,
                            now,
                            run_id,
                        ),
                    )

                    conn.execute(
                        """
                        UPDATE workflow_runs
                        SET
                            execution_status =
                                'queued',
                            updated_at = ?
                        WHERE run_id = ?
                        """,
                        (
                            now,
                            run_id,
                        ),
                    )

                    event_type = (
                        "lease_recovered"
                    )

                WorkflowRunStorage._insert_event(
                    conn,
                    run_id=run_id,
                    sequence_no=(
                        sequence_no
                    ),
                    event_type=event_type,
                    payload={
                        "previous_queue_status": (
                            row[
                                "queue_status"
                            ]
                        ),
                    },
                )

                recovered.append(
                    run_id
                )

            conn.commit()

        return recovered

    _init_db_d7 = _init_db
    _register_worker_d7 = register_worker
    _heartbeat_worker_d7 = heartbeat_worker
    _list_workers_d7 = list_workers
    _queue_metrics_d7 = queue_metrics

    def _init_db(
        self,
    ) -> None:

        self._init_db_d7()

        with self._connect() as conn:

            job_columns = {
                row["name"]
                for row in conn.execute(
                    "PRAGMA table_info(workflow_run_jobs)"
                ).fetchall()
            }

            for name, definition in {
                "timeout_seconds": (
                    "REAL NOT NULL DEFAULT 900.0"
                ),
                "timed_out_count": (
                    "INTEGER NOT NULL DEFAULT 0"
                ),
            }.items():

                if name not in job_columns:
                    conn.execute(
                        "ALTER TABLE workflow_run_jobs "
                        f"ADD COLUMN {name} {definition}"
                    )

            worker_columns = {
                row["name"]
                for row in conn.execute(
                    "PRAGMA table_info(workflow_workers)"
                ).fetchall()
            }

            for name, definition in {
                "control_mode": (
                    "TEXT NOT NULL DEFAULT 'running'"
                ),
                "control_updated_at": "TEXT",
            }.items():

                if name not in worker_columns:
                    conn.execute(
                        "ALTER TABLE workflow_workers "
                        f"ADD COLUMN {name} {definition}"
                    )

            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS
                workflow_queue_counters (
                    counter_name TEXT PRIMARY KEY,
                    counter_value INTEGER
                        NOT NULL DEFAULT 0
                );

                CREATE INDEX IF NOT EXISTS
                idx_workflow_workers_control
                ON workflow_workers(
                    control_mode,
                    heartbeat_at
                );
                """
            )

            conn.commit()

    @staticmethod
    def _normalize_timeout(
        timeout_seconds: float,
    ) -> float:

        normalized = float(timeout_seconds)

        if not 0.1 <= normalized <= 86400.0:
            raise ValueError(
                "Workflow timeout seconds must be "
                "between 0.1 and 86400."
            )

        return normalized

    @staticmethod
    def _increment_counter(
        conn: sqlite3.Connection,
        counter_name: str,
        amount: int = 1,
    ) -> None:

        conn.execute(
            """
            INSERT INTO workflow_queue_counters (
                counter_name,
                counter_value
            )
            VALUES (?, ?)
            ON CONFLICT(counter_name)
            DO UPDATE SET
                counter_value =
                    counter_value
                    + excluded.counter_value
            """,
            (
                counter_name,
                max(int(amount), 0),
            ),
        )

    def record_timeout(
        self,
        run_id: str,
        *,
        worker_id: str,
        error: str,
    ) -> bool:

        now = _utc_now()

        with self._connect() as conn:

            conn.execute("BEGIN IMMEDIATE")

            row = conn.execute(
                """
                SELECT queue_status, lease_owner,
                       timed_out_count
                FROM workflow_run_jobs
                WHERE run_id = ?
                """,
                (run_id,),
            ).fetchone()

            if (
                row is None
                or row["lease_owner"] != worker_id
                or row["queue_status"] not in {
                    "running",
                    "cancelling",
                }
            ):
                conn.rollback()
                return False

            timed_out_count = int(
                row["timed_out_count"]
            ) + 1

            conn.execute(
                """
                UPDATE workflow_run_jobs
                SET timed_out_count = ?,
                    last_error = ?,
                    updated_at = ?
                WHERE run_id = ?
                """,
                (
                    timed_out_count,
                    error,
                    now,
                    run_id,
                ),
            )

            self._increment_counter(
                conn,
                "timeout_failures",
            )

            WorkflowRunStorage._insert_event(
                conn,
                run_id=run_id,
                sequence_no=self._next_sequence(
                    conn,
                    run_id,
                ),
                event_type="run_attempt_timed_out",
                payload={
                    "worker_id": worker_id,
                    "timed_out_count": timed_out_count,
                    "error": error,
                },
            )

            conn.commit()

        return True

    def register_worker(
        self,
        worker_id: str,
        *,
        capacity: int,
        metadata: dict[str, Any] | None = None,
    ) -> None:

        self._register_worker_d7(
            worker_id,
            capacity=capacity,
            metadata=metadata,
        )

        now = _utc_now()

        with self._connect() as conn:
            conn.execute(
                """
                UPDATE workflow_workers
                SET control_mode = 'running',
                    control_updated_at = ?
                WHERE worker_id = ?
                """,
                (now, worker_id),
            )
            conn.commit()

    def heartbeat_worker(
        self,
        worker_id: str,
        *,
        active_count: int,
    ) -> bool:

        alive = self._heartbeat_worker_d7(
            worker_id,
            active_count=active_count,
        )

        if not alive:
            return False

        if int(active_count) == 0:
            now = _utc_now()
            with self._connect() as conn:
                conn.execute(
                    """
                    UPDATE workflow_workers
                    SET control_mode = 'paused',
                        control_updated_at = ?
                    WHERE worker_id = ?
                    AND control_mode = 'draining'
                    """,
                    (now, worker_id),
                )
                conn.commit()

        return True

    def get_worker_control(
        self,
        worker_id: str,
    ) -> dict[str, Any]:

        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT *
                FROM workflow_workers
                WHERE worker_id = ?
                """,
                (worker_id,),
            ).fetchone()

        if row is None:
            raise KeyError(
                f"Workflow worker not found: {worker_id}"
            )

        return {
            "worker_id": row["worker_id"],
            "worker_status": row["worker_status"],
            "control_mode": row["control_mode"],
            "accepting_work": (
                row["worker_status"] == "running"
                and row["control_mode"] == "running"
            ),
            "capacity": int(row["capacity"]),
            "active_count": int(row["active_count"]),
            "started_at": row["started_at"],
            "heartbeat_at": row["heartbeat_at"],
            "stopped_at": row["stopped_at"],
            "control_updated_at": (
                row["control_updated_at"]
            ),
            "metadata": json.loads(
                row["metadata_json"] or "{}"
            ),
        }

    def set_worker_control(
        self,
        worker_id: str,
        *,
        control_mode: str,
    ) -> dict[str, Any]:

        normalized = control_mode.strip().lower()

        if normalized not in {
            "running",
            "paused",
            "draining",
        }:
            raise ValueError(
                "Worker control mode must be "
                "running, paused, or draining."
            )

        now = _utc_now()

        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                """
                SELECT worker_status
                FROM workflow_workers
                WHERE worker_id = ?
                """,
                (worker_id,),
            ).fetchone()

            if row is None:
                conn.rollback()
                raise KeyError(
                    f"Workflow worker not found: {worker_id}"
                )

            if row["worker_status"] in {
                "stopped",
                "stopping",
            }:
                conn.rollback()
                raise ValueError(
                    "Stopped or stopping workers "
                    "cannot be controlled."
                )

            conn.execute(
                """
                UPDATE workflow_workers
                SET control_mode = ?,
                    control_updated_at = ?
                WHERE worker_id = ?
                """,
                (
                    normalized,
                    now,
                    worker_id,
                ),
            )
            conn.commit()

        return self.get_worker_control(worker_id)

    def list_workers(
        self,
        *,
        stale_after_seconds: float = 90.0,
    ) -> list[dict[str, Any]]:

        workers = self._list_workers_d7(
            stale_after_seconds=stale_after_seconds,
        )

        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT worker_id, control_mode,
                       control_updated_at
                FROM workflow_workers
                """
            ).fetchall()

        controls = {
            row["worker_id"]: row
            for row in rows
        }

        for worker in workers:
            row = controls.get(worker["worker_id"])
            mode = (
                row["control_mode"]
                if row is not None
                else "running"
            )
            worker["control_mode"] = mode
            worker["control_updated_at"] = (
                row["control_updated_at"]
                if row is not None
                else None
            )
            worker["accepting_work"] = (
                worker["worker_status"] == "running"
                and mode == "running"
            )

        return workers

    def queue_metrics(
        self,
        *,
        worker_stale_after_seconds: float = 90.0,
        max_queued_jobs: int | None = None,
        max_active_per_user: int | None = None,
        default_timeout_seconds: float | None = None,
    ) -> dict[str, Any]:

        metrics = self._queue_metrics_d7(
            worker_stale_after_seconds=(
                worker_stale_after_seconds
            )
        )

        queue_limit = max(
            int(
                max_queued_jobs
                if max_queued_jobs is not None
                else os.getenv(
                    "NOVELFORGE_WORKFLOW_MAX_QUEUED_JOBS",
                    "1000",
                )
            ),
            0,
        )

        user_limit = max(
            int(
                max_active_per_user
                if max_active_per_user is not None
                else os.getenv(
                    "NOVELFORGE_WORKFLOW_MAX_ACTIVE_PER_USER",
                    "8",
                )
            ),
            0,
        )

        timeout_default = self._normalize_timeout(
            default_timeout_seconds
            if default_timeout_seconds is not None
            else float(
                os.getenv(
                    "NOVELFORGE_WORKFLOW_TIMEOUT_SECONDS",
                    "900",
                )
            )
        )

        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT counter_name, counter_value
                FROM workflow_queue_counters
                """
            ).fetchall()

        counters = {
            row["counter_name"]: int(
                row["counter_value"]
            )
            for row in rows
        }

        waiting_count = int(
            metrics["status_counts"].get("queued", 0)
        ) + int(
            metrics["status_counts"].get(
                "retry_wait",
                0,
            )
        )

        metrics.update(
            {
                "max_queued_jobs": queue_limit,
                "max_active_per_user": user_limit,
                "default_timeout_seconds": timeout_default,
                "backpressure_active": (
                    queue_limit > 0
                    and waiting_count >= queue_limit
                ),
                "queue_full_rejections": counters.get(
                    "queue_full_rejections",
                    0,
                ),
                "user_quota_rejections": counters.get(
                    "user_quota_rejections",
                    0,
                ),
                "timeout_failures": counters.get(
                    "timeout_failures",
                    0,
                ),
            }
        )

        return metrics

    _init_db_d9_base = _init_db
    _queue_metrics_d9_base = queue_metrics

    def _init_db(
        self,
    ) -> None:

        self._init_db_d9_base()

        with self._connect() as conn:

            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS
                workflow_job_archive (
                    run_id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    novel_id TEXT NOT NULL,
                    queue_status TEXT NOT NULL,
                    terminal_at TEXT NOT NULL,
                    archived_at TEXT NOT NULL,
                    snapshot_json TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS
                idx_workflow_job_archive_time
                ON workflow_job_archive(
                    archived_at,
                    queue_status
                );

                CREATE INDEX IF NOT EXISTS
                idx_workflow_job_archive_user
                ON workflow_job_archive(
                    user_id,
                    novel_id,
                    archived_at
                );
                """
            )

            conn.commit()

    @staticmethod
    def _d9_parse_time(
        value: str | None,
    ) -> datetime | None:

        if not value:
            return None

        try:
            parsed = datetime.fromisoformat(
                value
            )
        except ValueError:
            return None

        if parsed.tzinfo is None:
            parsed = parsed.replace(
                tzinfo=timezone.utc
            )

        return parsed

    @staticmethod
    def _d9_duration_seconds(
        start: str | None,
        end: str | None,
    ) -> float | None:

        start_dt = WorkflowAsyncQueue._d9_parse_time(
            start
        )
        end_dt = WorkflowAsyncQueue._d9_parse_time(
            end
        )

        if start_dt is None or end_dt is None:
            return None

        return max(
            (end_dt - start_dt).total_seconds(),
            0.0,
        )

    def replay_dead_letters(
        self,
        run_ids: list[str],
        *,
        reset_attempts: bool = True,
        priority: int | None = None,
        max_attempts: int | None = None,
        retry_base_seconds: float | None = None,
        timeout_seconds: float | None = None,
        max_batch_size: int | None = None,
        max_queued_jobs: int | None = None,
        max_active_per_user: int | None = None,
    ) -> dict[str, Any]:

        batch_limit = max(
            int(
                max_batch_size
                if max_batch_size is not None
                else os.getenv(
                    "NOVELFORGE_WORKFLOW_DLQ_REPLAY_BATCH_MAX",
                    "100",
                )
            ),
            1,
        )

        ordered_ids: list[str] = []
        seen: set[str] = set()

        for raw_run_id in run_ids:
            run_id = str(raw_run_id).strip()
            if run_id and run_id not in seen:
                ordered_ids.append(run_id)
                seen.add(run_id)

        if not ordered_ids:
            raise ValueError(
                "At least one workflow run ID is required."
            )

        if len(ordered_ids) > batch_limit:
            raise ValueError(
                "Dead-letter replay batch exceeds "
                f"the configured limit of {batch_limit}."
            )

        queue_limit = max(
            int(
                max_queued_jobs
                if max_queued_jobs is not None
                else os.getenv(
                    "NOVELFORGE_WORKFLOW_MAX_QUEUED_JOBS",
                    "1000",
                )
            ),
            0,
        )

        user_limit = max(
            int(
                max_active_per_user
                if max_active_per_user is not None
                else os.getenv(
                    "NOVELFORGE_WORKFLOW_MAX_ACTIVE_PER_USER",
                    "8",
                )
            ),
            0,
        )

        replayed: list[str] = []
        skipped: list[dict[str, str]] = []

        for run_id in ordered_ids:

            with self._connect() as conn:
                row = conn.execute(
                    """
                    SELECT jobs.queue_status,
                           runs.user_id, runs.request_json
                    FROM workflow_run_jobs AS jobs
                    JOIN workflow_runs AS runs
                      ON runs.run_id = jobs.run_id
                    WHERE jobs.run_id = ?
                    """,
                    (run_id,),
                ).fetchone()

                if row is None:
                    skipped.append(
                        {
                            "run_id": run_id,
                            "reason": "not_found",
                        }
                    )
                    continue

                if row["queue_status"] != "dead_letter":
                    skipped.append(
                        {
                            "run_id": run_id,
                            "reason": "not_dead_letter",
                        }
                    )
                    continue

                metadata = json.loads(row["request_json"]).get("metadata") or {}
                if metadata.get("reviewed_redraft") or self._managed_run(metadata):
                    skipped.append({"run_id": run_id, "reason": "orchestration_recovery_required"})
                    continue

                if queue_limit > 0:
                    waiting = int(
                        conn.execute(
                            """
                            SELECT COUNT(*) AS count
                            FROM workflow_run_jobs
                            WHERE queue_status IN (
                                'queued',
                                'retry_wait'
                            )
                            """
                        ).fetchone()["count"]
                    )

                    if waiting >= queue_limit:
                        skipped.append(
                            {
                                "run_id": run_id,
                                "reason": "queue_full",
                            }
                        )
                        continue

                if user_limit > 0:
                    active = int(
                        conn.execute(
                            """
                            SELECT COUNT(*) AS count
                            FROM workflow_run_jobs AS jobs
                            JOIN workflow_runs AS runs
                              ON runs.run_id = jobs.run_id
                            WHERE runs.user_id = ?
                              AND jobs.queue_status IN (
                                  'queued',
                                  'retry_wait',
                                  'running',
                                  'cancelling'
                              )
                            """,
                            (row["user_id"],),
                        ).fetchone()["count"]
                    )

                    if active >= user_limit:
                        skipped.append(
                            {
                                "run_id": run_id,
                                "reason": "user_quota_exceeded",
                            }
                        )
                        continue

            self.retry_run(
                run_id,
                reset_attempts=reset_attempts,
                priority=priority,
                max_attempts=max_attempts,
                retry_base_seconds=retry_base_seconds,
                timeout_seconds=timeout_seconds,
            )

            replayed.append(run_id)

        if replayed:
            with self._connect() as conn:
                self._increment_counter(
                    conn,
                    "dlq_replayed",
                    len(replayed),
                )
                conn.commit()

        return {
            "requested_count": len(ordered_ids),
            "replayed_count": len(replayed),
            "skipped_count": len(skipped),
            "replayed_run_ids": replayed,
            "skipped": skipped,
        }

    def archive_terminal_jobs(
        self,
        *,
        older_than_seconds: float = 604800.0,
        limit: int = 500,
        include_dead_letter: bool = False,
        dry_run: bool = True,
    ) -> dict[str, Any]:

        age = float(older_than_seconds)
        if not 0.0 <= age <= 315360000.0:
            raise ValueError(
                "Archive age must be between 0 and 315360000 seconds."
            )

        normalized_limit = min(
            max(int(limit), 1),
            5000,
        )

        cutoff = (
            datetime.now(timezone.utc)
            - timedelta(seconds=age)
        ).isoformat()

        statuses = [
            "completed",
            "cancelled",
            "failed",
        ]
        if include_dead_letter:
            statuses.append("dead_letter")

        placeholders = ",".join(
            "?" for _ in statuses
        )

        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT jobs.*,
                       runs.user_id,
                       runs.novel_id,
                       runs.completed_at
                FROM workflow_run_jobs AS jobs
                JOIN workflow_runs AS runs
                  ON runs.run_id = jobs.run_id
                WHERE jobs.queue_status IN (
                    {placeholders}
                )
                  AND COALESCE(
                      runs.completed_at,
                      jobs.updated_at
                  ) <= ?
                ORDER BY COALESCE(
                    runs.completed_at,
                    jobs.updated_at
                ) ASC
                LIMIT ?
                """,
                (
                    *statuses,
                    cutoff,
                    normalized_limit,
                ),
            ).fetchall()

        candidate_ids = [
            row["run_id"] for row in rows
        ]

        if dry_run or not rows:
            return {
                "dry_run": bool(dry_run),
                "candidate_count": len(rows),
                "archived_count": 0,
                "run_ids": candidate_ids,
            }

        archived: list[str] = []
        archived_at = _utc_now()

        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")

            for row in rows:
                run_id = row["run_id"]
                terminal_at = (
                    row["completed_at"]
                    or row["updated_at"]
                )
                snapshot = dict(row)

                conn.execute(
                    """
                    INSERT OR REPLACE INTO
                    workflow_job_archive (
                        run_id,
                        user_id,
                        novel_id,
                        queue_status,
                        terminal_at,
                        archived_at,
                        snapshot_json
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        run_id,
                        row["user_id"],
                        row["novel_id"],
                        row["queue_status"],
                        terminal_at,
                        archived_at,
                        _json_dumps(snapshot),
                    ),
                )

                WorkflowRunStorage._insert_event(
                    conn,
                    run_id=run_id,
                    sequence_no=self._next_sequence(
                        conn,
                        run_id,
                    ),
                    event_type="queue_job_archived",
                    payload={
                        "queue_status": row["queue_status"],
                        "terminal_at": terminal_at,
                        "archived_at": archived_at,
                    },
                )

                deleted = conn.execute(
                    """
                    DELETE FROM workflow_run_jobs
                    WHERE run_id = ?
                      AND queue_status = ?
                    """,
                    (
                        run_id,
                        row["queue_status"],
                    ),
                ).rowcount

                if deleted:
                    archived.append(run_id)

            if archived:
                self._increment_counter(
                    conn,
                    "archived_jobs",
                    len(archived),
                )

            conn.commit()

        return {
            "dry_run": False,
            "candidate_count": len(rows),
            "archived_count": len(archived),
            "run_ids": archived,
        }

    def list_archived_jobs(
        self,
        *,
        limit: int = 100,
    ) -> list[dict[str, Any]]:

        normalized_limit = min(
            max(int(limit), 1),
            500,
        )

        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT run_id,
                       user_id,
                       novel_id,
                       queue_status,
                       terminal_at,
                       archived_at
                FROM workflow_job_archive
                ORDER BY archived_at DESC,
                         terminal_at DESC
                LIMIT ?
                """,
                (normalized_limit,),
            ).fetchall()

        return [dict(row) for row in rows]

    def worker_cluster_health(
        self,
        *,
        stale_after_seconds: float = 90.0,
    ) -> dict[str, Any]:

        workers = self.list_workers(
            stale_after_seconds=stale_after_seconds
        )

        total_workers = len(workers)
        running_workers = sum(
            1 for item in workers
            if item["worker_status"] == "running"
        )
        stale_workers = sum(
            1 for item in workers
            if item["worker_status"] == "stale"
        )
        paused_workers = sum(
            1 for item in workers
            if item.get("control_mode") == "paused"
        )
        draining_workers = sum(
            1 for item in workers
            if item.get("control_mode") == "draining"
        )
        accepting_workers = sum(
            1 for item in workers
            if item.get("accepting_work") is True
        )

        total_capacity = sum(
            int(item.get("capacity", 0))
            for item in workers
            if item["worker_status"] == "running"
        )
        active_count = sum(
            int(item.get("active_count", 0))
            for item in workers
            if item["worker_status"] == "running"
        )
        available_slots = max(
            total_capacity - active_count,
            0,
        )

        with self._connect() as conn:
            ready_count = int(
                conn.execute(
                    """
                    SELECT COUNT(*) AS count
                    FROM workflow_run_jobs
                    WHERE queue_status IN (
                        'queued',
                        'retry_wait'
                    )
                      AND available_at <= ?
                    """,
                    (_utc_now(),),
                ).fetchone()["count"]
            )

        if running_workers == 0:
            health_status = "unavailable"
        elif accepting_workers == 0:
            health_status = "degraded"
        else:
            health_status = "healthy"

        utilization = (
            float(active_count) / float(total_capacity)
            if total_capacity > 0
            else 0.0
        )

        return {
            "health_status": health_status,
            "total_workers": total_workers,
            "running_workers": running_workers,
            "stale_workers": stale_workers,
            "paused_workers": paused_workers,
            "draining_workers": draining_workers,
            "accepting_workers": accepting_workers,
            "total_capacity": total_capacity,
            "active_count": active_count,
            "available_slots": available_slots,
            "utilization": utilization,
            "ready_count": ready_count,
        }

    def queue_metrics(
        self,
        *,
        worker_stale_after_seconds: float = 90.0,
        max_queued_jobs: int | None = None,
        max_active_per_user: int | None = None,
        default_timeout_seconds: float | None = None,
        window_seconds: float = 300.0,
    ) -> dict[str, Any]:

        metrics = self._queue_metrics_d9_base(
            worker_stale_after_seconds=(
                worker_stale_after_seconds
            ),
            max_queued_jobs=max_queued_jobs,
            max_active_per_user=max_active_per_user,
            default_timeout_seconds=(
                default_timeout_seconds
            ),
        )

        window = min(
            max(float(window_seconds), 1.0),
            86400.0,
        )
        now_dt = datetime.now(timezone.utc)
        cutoff = (
            now_dt - timedelta(seconds=window)
        ).isoformat()
        now = now_dt.isoformat()

        with self._connect() as conn:
            terminal_rows = conn.execute(
                """
                SELECT queue_status,
                       queued_at,
                       claimed_at,
                       updated_at
                FROM workflow_run_jobs
                WHERE queue_status IN (
                    'completed',
                    'cancelled',
                    'failed',
                    'dead_letter'
                )
                  AND updated_at >= ?
                """,
                (cutoff,),
            ).fetchall()

            claim_rows = conn.execute(
                """
                SELECT queued_at,
                       claimed_at,
                       updated_at,
                       queue_status
                FROM workflow_run_jobs
                WHERE claimed_at IS NOT NULL
                  AND claimed_at >= ?
                """,
                (cutoff,),
            ).fetchall()

            oldest_ready = conn.execute(
                """
                SELECT MIN(queued_at) AS oldest
                FROM workflow_run_jobs
                WHERE queue_status IN (
                    'queued',
                    'retry_wait'
                )
                  AND available_at <= ?
                """,
                (now,),
            ).fetchone()["oldest"]

            archive_count = int(
                conn.execute(
                    """
                    SELECT COUNT(*) AS count
                    FROM workflow_job_archive
                    """
                ).fetchone()["count"]
            )

            counter_rows = conn.execute(
                """
                SELECT counter_name, counter_value
                FROM workflow_queue_counters
                WHERE counter_name IN (
                    'dlq_replayed',
                    'archived_jobs'
                )
                """
            ).fetchall()

        status_window: dict[str, int] = {}
        for row in terminal_rows:
            status_window[row["queue_status"]] = (
                status_window.get(row["queue_status"], 0)
                + 1
            )

        terminal_count = sum(status_window.values())
        completed_count = status_window.get("completed", 0)

        queue_latencies = [
            value
            for value in (
                self._d9_duration_seconds(
                    row["queued_at"],
                    row["claimed_at"],
                )
                for row in claim_rows
            )
            if value is not None
        ]

        execution_durations = [
            value
            for value in (
                self._d9_duration_seconds(
                    row["claimed_at"],
                    row["updated_at"],
                )
                for row in terminal_rows
                if row["claimed_at"] is not None
            )
            if value is not None
        ]

        oldest_ready_age = None
        oldest_dt = self._d9_parse_time(oldest_ready)
        if oldest_dt is not None:
            oldest_ready_age = max(
                (now_dt - oldest_dt).total_seconds(),
                0.0,
            )

        counters = {
            row["counter_name"]: int(row["counter_value"])
            for row in counter_rows
        }

        per_minute_factor = 60.0 / window

        metrics.update(
            {
                "observation_window_seconds": window,
                "terminal_in_window": terminal_count,
                "completed_in_window": completed_count,
                "failed_in_window": status_window.get("failed", 0),
                "dead_lettered_in_window": status_window.get("dead_letter", 0),
                "cancelled_in_window": status_window.get("cancelled", 0),
                "throughput_per_minute": terminal_count * per_minute_factor,
                "success_throughput_per_minute": completed_count * per_minute_factor,
                "queue_latency_samples": len(queue_latencies),
                "queue_latency_seconds_average": (
                    sum(queue_latencies) / len(queue_latencies)
                    if queue_latencies else None
                ),
                "queue_latency_seconds_max": (
                    max(queue_latencies)
                    if queue_latencies else None
                ),
                "execution_duration_samples": len(execution_durations),
                "execution_duration_seconds_average": (
                    sum(execution_durations) / len(execution_durations)
                    if execution_durations else None
                ),
                "execution_duration_seconds_max": (
                    max(execution_durations)
                    if execution_durations else None
                ),
                "oldest_ready_age_seconds": oldest_ready_age,
                "archived_job_count": archive_count,
                "dlq_replayed_total": counters.get("dlq_replayed", 0),
                "archived_jobs_total": counters.get("archived_jobs", 0),
            }
        )

        return metrics

    _init_db_d10_base = _init_db
    _set_worker_control_d10_base = set_worker_control
    _replay_dead_letters_d10_base = replay_dead_letters
    _archive_terminal_jobs_d10_base = archive_terminal_jobs

    def _init_db(
        self,
    ) -> None:

        self._init_db_d10_base()

        with self._connect() as conn:

            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS
                workflow_operations_audit (
                    audit_id TEXT PRIMARY KEY,
                    operation_type TEXT NOT NULL,
                    target_type TEXT NOT NULL,
                    target_id TEXT,
                    action TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    details_json TEXT NOT NULL
                        DEFAULT '{}'
                );

                CREATE INDEX IF NOT EXISTS
                idx_workflow_operations_audit_time
                ON workflow_operations_audit(
                    created_at DESC
                );

                CREATE INDEX IF NOT EXISTS
                idx_workflow_operations_audit_type
                ON workflow_operations_audit(
                    operation_type,
                    created_at DESC
                );
                """
            )

            conn.commit()

    def _record_operation_audit(
        self,
        *,
        operation_type: str,
        target_type: str,
        action: str,
        status: str,
        target_id: str | None = None,
        details: dict[str, Any]
        | None = None,
    ) -> dict[str, Any]:

        entry = {
            "audit_id": str(uuid.uuid4()),
            "operation_type": (
                str(operation_type).strip()
            ),
            "target_type": (
                str(target_type).strip()
            ),
            "target_id": (
                str(target_id)
                if target_id is not None
                else None
            ),
            "action": str(action).strip(),
            "status": str(status).strip(),
            "created_at": _utc_now(),
            "details": details or {},
        }

        with self._connect() as conn:

            conn.execute(
                """
                INSERT INTO workflow_operations_audit (
                    audit_id,
                    operation_type,
                    target_type,
                    target_id,
                    action,
                    status,
                    created_at,
                    details_json
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    entry["audit_id"],
                    entry["operation_type"],
                    entry["target_type"],
                    entry["target_id"],
                    entry["action"],
                    entry["status"],
                    entry["created_at"],
                    _json_dumps(
                        entry["details"]
                    ),
                ),
            )

            conn.commit()

        return entry

    def list_operation_audit(
        self,
        *,
        limit: int = 100,
        operation_type: str
        | None = None,
    ) -> list[dict[str, Any]]:

        normalized_limit = min(
            max(int(limit), 1),
            500,
        )

        sql = """
            SELECT audit_id,
                   operation_type,
                   target_type,
                   target_id,
                   action,
                   status,
                   created_at,
                   details_json
            FROM workflow_operations_audit
        """

        params: list[Any] = []

        if operation_type:
            sql += " WHERE operation_type = ?"
            params.append(
                str(operation_type).strip()
            )

        sql += " ORDER BY created_at DESC LIMIT ?"
        params.append(normalized_limit)

        with self._connect() as conn:
            rows = conn.execute(
                sql,
                tuple(params),
            ).fetchall()

        return [
            {
                "audit_id": row["audit_id"],
                "operation_type": (
                    row["operation_type"]
                ),
                "target_type": (
                    row["target_type"]
                ),
                "target_id": row["target_id"],
                "action": row["action"],
                "status": row["status"],
                "created_at": row["created_at"],
                "details": json.loads(
                    row["details_json"]
                    or "{}"
                ),
            }
            for row in rows
        ]

    def set_worker_control(
        self,
        worker_id: str,
        *,
        control_mode: str,
    ) -> dict[str, Any]:

        normalized = (
            str(control_mode)
            .strip()
            .lower()
        )

        try:
            result = (
                self
                ._set_worker_control_d10_base(
                    worker_id,
                    control_mode=normalized,
                )
            )
        except (
            KeyError,
            ValueError,
        ) as exc:
            self._record_operation_audit(
                operation_type="worker_control",
                target_type="worker",
                target_id=worker_id,
                action=normalized,
                status="failed",
                details={
                    "error": str(exc),
                },
            )
            raise

        self._record_operation_audit(
            operation_type="worker_control",
            target_type="worker",
            target_id=worker_id,
            action=normalized,
            status="success",
            details={
                "control_mode": (
                    result.get(
                        "control_mode"
                    )
                ),
                "accepting_work": (
                    result.get(
                        "accepting_work"
                    )
                ),
            },
        )

        return result

    def replay_dead_letters(
        self,
        run_ids: list[str],
        *,
        reset_attempts: bool = True,
        priority: int | None = None,
        max_attempts: int | None = None,
        retry_base_seconds: float | None = None,
        timeout_seconds: float | None = None,
        max_batch_size: int | None = None,
        max_queued_jobs: int | None = None,
        max_active_per_user: int | None = None,
    ) -> dict[str, Any]:

        try:
            result = (
                self
                ._replay_dead_letters_d10_base(
                    run_ids,
                    reset_attempts=(
                        reset_attempts
                    ),
                    priority=priority,
                    max_attempts=max_attempts,
                    retry_base_seconds=(
                        retry_base_seconds
                    ),
                    timeout_seconds=(
                        timeout_seconds
                    ),
                    max_batch_size=(
                        max_batch_size
                    ),
                    max_queued_jobs=(
                        max_queued_jobs
                    ),
                    max_active_per_user=(
                        max_active_per_user
                    ),
                )
            )
        except ValueError as exc:
            self._record_operation_audit(
                operation_type=(
                    "dead_letter_replay"
                ),
                target_type=(
                    "workflow_batch"
                ),
                action="replay",
                status="failed",
                details={
                    "requested_run_ids": (
                        list(run_ids)
                    ),
                    "error": str(exc),
                },
            )
            raise

        self._record_operation_audit(
            operation_type=(
                "dead_letter_replay"
            ),
            target_type="workflow_batch",
            action="replay",
            status="success",
            details={
                "requested_count": (
                    result.get(
                        "requested_count",
                        0,
                    )
                ),
                "replayed_count": (
                    result.get(
                        "replayed_count",
                        0,
                    )
                ),
                "skipped_count": (
                    result.get(
                        "skipped_count",
                        0,
                    )
                ),
                "replayed_run_ids": (
                    result.get(
                        "replayed_run_ids",
                        [],
                    )
                ),
            },
        )

        return result

    def archive_terminal_jobs(
        self,
        *,
        older_than_seconds: float = 604800.0,
        limit: int = 500,
        include_dead_letter: bool = False,
        dry_run: bool = True,
    ) -> dict[str, Any]:

        try:
            result = (
                self
                ._archive_terminal_jobs_d10_base(
                    older_than_seconds=(
                        older_than_seconds
                    ),
                    limit=limit,
                    include_dead_letter=(
                        include_dead_letter
                    ),
                    dry_run=dry_run,
                )
            )
        except ValueError as exc:
            self._record_operation_audit(
                operation_type="queue_archive",
                target_type="queue",
                action="archive",
                status="failed",
                details={
                    "older_than_seconds": (
                        older_than_seconds
                    ),
                    "limit": limit,
                    "include_dead_letter": (
                        include_dead_letter
                    ),
                    "dry_run": dry_run,
                    "error": str(exc),
                },
            )
            raise

        self._record_operation_audit(
            operation_type="queue_archive",
            target_type="queue",
            action=(
                "preview"
                if dry_run
                else "archive"
            ),
            status="success",
            details={
                "candidate_count": (
                    result.get(
                        "candidate_count",
                        0,
                    )
                ),
                "archived_count": (
                    result.get(
                        "archived_count",
                        0,
                    )
                ),
                "run_ids": (
                    result.get(
                        "run_ids",
                        [],
                    )
                ),
                "include_dead_letter": (
                    include_dead_letter
                ),
            },
        )

        return result

    def bulk_set_worker_control(
        self,
        worker_ids: list[str],
        *,
        action: str,
        max_batch_size: int
        | None = None,
    ) -> dict[str, Any]:

        action_map = {
            "pause": "paused",
            "resume": "running",
            "drain": "draining",
        }

        normalized_action = (
            str(action).strip().lower()
        )

        if normalized_action not in action_map:
            raise ValueError(
                "Worker batch action must be "
                "pause, resume, or drain."
            )

        batch_limit = max(
            int(
                max_batch_size
                if max_batch_size is not None
                else os.getenv(
                    "NOVELFORGE_WORKFLOW_WORKER_CONTROL_BATCH_MAX",
                    "100",
                )
            ),
            1,
        )

        ordered_ids: list[str] = []
        seen: set[str] = set()

        for raw_worker_id in worker_ids:
            worker_id = (
                str(raw_worker_id).strip()
            )

            if (
                worker_id
                and worker_id not in seen
            ):
                ordered_ids.append(worker_id)
                seen.add(worker_id)

        if not ordered_ids:
            raise ValueError(
                "At least one Worker ID is required."
            )

        if len(ordered_ids) > batch_limit:
            raise ValueError(
                "Worker control batch exceeds "
                f"the configured limit of "
                f"{batch_limit}."
            )

        control_mode = action_map[
            normalized_action
        ]

        controlled: list[
            dict[str, Any]
        ] = []
        skipped: list[
            dict[str, str]
        ] = []

        for worker_id in ordered_ids:

            try:
                controlled.append(
                    self.set_worker_control(
                        worker_id,
                        control_mode=(
                            control_mode
                        ),
                    )
                )
            except KeyError:
                skipped.append(
                    {
                        "worker_id": worker_id,
                        "reason": "not_found",
                    }
                )
            except ValueError as exc:
                skipped.append(
                    {
                        "worker_id": worker_id,
                        "reason": str(exc),
                    }
                )

        result = {
            "requested_count": len(
                ordered_ids
            ),
            "succeeded_count": len(
                controlled
            ),
            "skipped_count": len(skipped),
            "workers": controlled,
            "skipped": skipped,
        }

        self._record_operation_audit(
            operation_type=(
                "worker_control_batch"
            ),
            target_type="worker_batch",
            action=normalized_action,
            status="success",
            details={
                "requested_count": (
                    result[
                        "requested_count"
                    ]
                ),
                "succeeded_count": (
                    result[
                        "succeeded_count"
                    ]
                ),
                "skipped_count": (
                    result[
                        "skipped_count"
                    ]
                ),
                "worker_ids": ordered_ids,
            },
        )

        return result

    def cleanup_worker_history(
        self,
        *,
        older_than_seconds: float
        | None = None,
        stale_after_seconds: float = 90.0,
        include_stale_running: bool = True,
        limit: int | None = None,
        dry_run: bool = True,
    ) -> dict[str, Any]:

        age = float(
            older_than_seconds
            if older_than_seconds is not None
            else os.getenv(
                "NOVELFORGE_WORKFLOW_WORKER_HISTORY_RETENTION_SECONDS",
                "604800",
            )
        )

        if not 0.0 <= age <= 315360000.0:
            raise ValueError(
                "Worker history age must be "
                "between 0 and 315360000 "
                "seconds."
            )

        stale_after = min(
            max(
                float(stale_after_seconds),
                1.0,
            ),
            86400.0,
        )

        normalized_limit = min(
            max(
                int(
                    limit
                    if limit is not None
                    else os.getenv(
                        "NOVELFORGE_WORKFLOW_WORKER_HISTORY_CLEANUP_BATCH_SIZE",
                        "500",
                    )
                ),
                1,
            ),
            5000,
        )

        now_dt = datetime.now(
            timezone.utc
        )

        terminal_cutoff = (
            now_dt
            - timedelta(seconds=age)
        ).isoformat()

        stale_cutoff = (
            now_dt
            - timedelta(
                seconds=max(
                    age,
                    stale_after,
                )
            )
        ).isoformat()

        with self._connect() as conn:

            rows = conn.execute(
                """
                SELECT worker_id,
                       worker_status,
                       active_count,
                       started_at,
                       heartbeat_at,
                       stopped_at
                FROM workflow_workers
                WHERE active_count = 0
                  AND NOT EXISTS (
                      SELECT 1
                      FROM workflow_run_jobs
                      WHERE lease_owner =
                            workflow_workers.worker_id
                        AND queue_status IN (
                            'running',
                            'cancelling'
                        )
                  )
                  AND (
                      (
                          worker_status IN (
                              'stopped',
                              'stopping'
                          )
                          AND COALESCE(
                              stopped_at,
                              heartbeat_at
                          ) <= ?
                      )
                      OR (
                          ? = 1
                          AND worker_status =
                              'running'
                          AND heartbeat_at <= ?
                      )
                  )
                ORDER BY COALESCE(
                    stopped_at,
                    heartbeat_at
                ) ASC
                LIMIT ?
                """,
                (
                    terminal_cutoff,
                    (
                        1
                        if include_stale_running
                        else 0
                    ),
                    stale_cutoff,
                    normalized_limit,
                ),
            ).fetchall()

        worker_ids = [
            row["worker_id"]
            for row in rows
        ]

        if dry_run or not worker_ids:

            result = {
                "dry_run": bool(dry_run),
                "candidate_count": len(
                    worker_ids
                ),
                "deleted_count": 0,
                "worker_ids": worker_ids,
            }

            self._record_operation_audit(
                operation_type=(
                    "worker_history_cleanup"
                ),
                target_type=(
                    "worker_history"
                ),
                action="preview",
                status="success",
                details=result,
            )

            return result

        deleted_ids: list[str] = []

        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")

            for worker_id in worker_ids:

                deleted = conn.execute(
                    """
                    DELETE FROM workflow_workers
                    WHERE worker_id = ?
                      AND active_count = 0
                      AND NOT EXISTS (
                          SELECT 1
                          FROM workflow_run_jobs
                          WHERE lease_owner = ?
                            AND queue_status IN (
                                'running',
                                'cancelling'
                            )
                      )
                    """,
                    (
                        worker_id,
                        worker_id,
                    ),
                ).rowcount

                if deleted:
                    deleted_ids.append(
                        worker_id
                    )

            conn.commit()

        result = {
            "dry_run": False,
            "candidate_count": len(
                worker_ids
            ),
            "deleted_count": len(
                deleted_ids
            ),
            "worker_ids": deleted_ids,
        }

        self._record_operation_audit(
            operation_type=(
                "worker_history_cleanup"
            ),
            target_type="worker_history",
            action="cleanup",
            status="success",
            details=result,
        )

        return result

    def evaluate_operational_alerts(
        self,
        *,
        window_seconds: float = 300.0,
        stale_after_seconds: float = 90.0,
        ready_jobs_threshold: int
        | None = None,
        oldest_ready_seconds_threshold: float
        | None = None,
        dead_letter_threshold: int
        | None = None,
        worker_utilization_threshold: float
        | None = None,
    ) -> dict[str, Any]:

        metrics = self.queue_metrics(
            worker_stale_after_seconds=(
                stale_after_seconds
            ),
            window_seconds=window_seconds,
        )

        health = self.worker_cluster_health(
            stale_after_seconds=(
                stale_after_seconds
            )
        )

        ready_limit = max(
            int(
                ready_jobs_threshold
                if ready_jobs_threshold
                is not None
                else os.getenv(
                    "NOVELFORGE_WORKFLOW_ALERT_READY_JOBS",
                    "100",
                )
            ),
            0,
        )

        oldest_limit = max(
            float(
                oldest_ready_seconds_threshold
                if oldest_ready_seconds_threshold
                is not None
                else os.getenv(
                    "NOVELFORGE_WORKFLOW_ALERT_OLDEST_READY_SECONDS",
                    "60",
                )
            ),
            0.0,
        )

        dlq_limit = max(
            int(
                dead_letter_threshold
                if dead_letter_threshold
                is not None
                else os.getenv(
                    "NOVELFORGE_WORKFLOW_ALERT_DEAD_LETTERS",
                    "10",
                )
            ),
            0,
        )

        utilization_limit = min(
            max(
                float(
                    worker_utilization_threshold
                    if worker_utilization_threshold
                    is not None
                    else os.getenv(
                        "NOVELFORGE_WORKFLOW_ALERT_WORKER_UTILIZATION",
                        "0.9",
                    )
                ),
                0.0,
            ),
            1.0,
        )

        alerts: list[
            dict[str, Any]
        ] = []

        def add_alert(
            *,
            code: str,
            severity: str,
            message: str,
            value: Any,
            threshold: Any,
        ) -> None:

            alerts.append(
                {
                    "code": code,
                    "severity": severity,
                    "message": message,
                    "value": value,
                    "threshold": threshold,
                }
            )

        if (
            health["health_status"]
            == "unavailable"
        ):
            add_alert(
                code="worker_unavailable",
                severity="critical",
                message=(
                    "No running Workflow Worker "
                    "is available."
                ),
                value=health[
                    "running_workers"
                ],
                threshold=1,
            )
        elif health[
            "accepting_workers"
        ] == 0:
            add_alert(
                code="worker_not_accepting",
                severity="critical",
                message=(
                    "Workflow Workers are running "
                    "but none accepts new work."
                ),
                value=0,
                threshold=1,
            )

        if metrics.get(
            "backpressure_active"
        ):
            add_alert(
                code="queue_backpressure",
                severity="critical",
                message=(
                    "Workflow queue backpressure "
                    "is active."
                ),
                value=True,
                threshold=False,
            )

        ready_count = int(
            health.get(
                "ready_count",
                0,
            )
        )

        if (
            ready_limit > 0
            and ready_count >= ready_limit
        ):
            add_alert(
                code="queue_backlog",
                severity="warning",
                message=(
                    "Ready Workflow queue depth "
                    "reached the warning threshold."
                ),
                value=ready_count,
                threshold=ready_limit,
            )

        oldest_ready = metrics.get(
            "oldest_ready_age_seconds"
        )

        if (
            oldest_limit > 0.0
            and oldest_ready is not None
            and float(oldest_ready)
            >= oldest_limit
        ):
            add_alert(
                code="queue_wait_age",
                severity="warning",
                message=(
                    "Oldest ready Workflow job "
                    "exceeded the wait threshold."
                ),
                value=float(
                    oldest_ready
                ),
                threshold=oldest_limit,
            )

        dead_letter_count = int(
            (
                metrics.get(
                    "status_counts"
                )
                or {}
            ).get(
                "dead_letter",
                0,
            )
        )

        if (
            dlq_limit > 0
            and dead_letter_count
            >= dlq_limit
        ):
            add_alert(
                code="dead_letter_backlog",
                severity="warning",
                message=(
                    "Dead-letter queue reached "
                    "the warning threshold."
                ),
                value=dead_letter_count,
                threshold=dlq_limit,
            )

        utilization = float(
            health.get(
                "utilization",
                0.0,
            )
        )

        if (
            utilization_limit > 0.0
            and utilization
            >= utilization_limit
        ):
            add_alert(
                code="worker_utilization",
                severity="warning",
                message=(
                    "Workflow Worker utilization "
                    "reached the warning threshold."
                ),
                value=utilization,
                threshold=(
                    utilization_limit
                ),
            )

        severities = {
            item["severity"]
            for item in alerts
        }

        alert_status = (
            "critical"
            if "critical" in severities
            else (
                "warning"
                if alerts
                else "ok"
            )
        )

        return {
            "alert_status": alert_status,
            "alerts": alerts,
            "thresholds": {
                "ready_jobs": ready_limit,
                "oldest_ready_seconds": (
                    oldest_limit
                ),
                "dead_letters": dlq_limit,
                "worker_utilization": (
                    utilization_limit
                ),
            },
        }

    def prometheus_metrics(
        self,
        *,
        window_seconds: float = 300.0,
        stale_after_seconds: float = 90.0,
    ) -> str:

        metrics = self.queue_metrics(
            worker_stale_after_seconds=(
                stale_after_seconds
            ),
            window_seconds=window_seconds,
        )

        health = self.worker_cluster_health(
            stale_after_seconds=(
                stale_after_seconds
            )
        )

        alerts = self.evaluate_operational_alerts(
            window_seconds=window_seconds,
            stale_after_seconds=(
                stale_after_seconds
            ),
        )

        with self._connect() as conn:
            audit_total = int(
                conn.execute(
                    """
                    SELECT COUNT(*) AS count
                    FROM workflow_operations_audit
                    """
                ).fetchone()["count"]
            )

        lines = [
            "# HELP novelforge_workflow_queue_jobs Workflow jobs by queue status.",
            "# TYPE novelforge_workflow_queue_jobs gauge",
        ]

        for queue_status in (
            "queued",
            "retry_wait",
            "running",
            "cancelling",
            "completed",
            "cancelled",
            "failed",
            "dead_letter",
        ):
            count = int(
                (
                    metrics.get(
                        "status_counts"
                    )
                    or {}
                ).get(
                    queue_status,
                    0,
                )
            )
            lines.append(
                "novelforge_workflow_queue_jobs"
                f'{{status="{queue_status}"}} '
                f"{count}"
            )

        gauge_values = {
            "novelforge_workflow_queue_ready_jobs": (
                health.get(
                    "ready_count",
                    0,
                )
            ),
            "novelforge_workflow_worker_running": (
                health.get(
                    "running_workers",
                    0,
                )
            ),
            "novelforge_workflow_worker_stale": (
                health.get(
                    "stale_workers",
                    0,
                )
            ),
            "novelforge_workflow_worker_accepting": (
                health.get(
                    "accepting_workers",
                    0,
                )
            ),
            "novelforge_workflow_worker_utilization": (
                health.get(
                    "utilization",
                    0.0,
                )
            ),
            "novelforge_workflow_queue_throughput_per_minute": (
                metrics.get(
                    "throughput_per_minute",
                    0.0,
                )
            ),
            "novelforge_workflow_queue_backpressure_active": (
                1
                if metrics.get(
                    "backpressure_active"
                )
                else 0
            ),
            "novelforge_workflow_dlq_replayed_total": (
                metrics.get(
                    "dlq_replayed_total",
                    0,
                )
            ),
            "novelforge_workflow_archived_jobs_total": (
                metrics.get(
                    "archived_jobs_total",
                    0,
                )
            ),
            "novelforge_workflow_operations_audit_total": (
                audit_total
            ),
        }

        oldest_ready = metrics.get(
            "oldest_ready_age_seconds"
        )

        gauge_values[
            "novelforge_workflow_queue_oldest_ready_age_seconds"
        ] = (
            float(oldest_ready)
            if oldest_ready is not None
            else 0.0
        )

        for name, value in (
            gauge_values.items()
        ):
            lines.extend(
                [
                    f"# TYPE {name} gauge",
                    f"{name} {value}",
                ]
            )

        severity_counts = {
            "warning": 0,
            "critical": 0,
        }

        for item in alerts["alerts"]:
            severity = item["severity"]
            if severity in severity_counts:
                severity_counts[
                    severity
                ] += 1

        lines.append(
            "# TYPE "
            "novelforge_workflow_operational_alerts "
            "gauge"
        )

        for severity in (
            "warning",
            "critical",
        ):
            lines.append(
                "novelforge_workflow_operational_alerts"
                f'{{severity="{severity}"}} '
                f"{severity_counts[severity]}"
            )

        return "\n".join(lines) + "\n"

    def operations_dashboard(
        self,
        *,
        window_seconds: float = 300.0,
        stale_after_seconds: float = 90.0,
        audit_limit: int = 20,
    ) -> dict[str, Any]:

        queue = self.queue_metrics(
            worker_stale_after_seconds=(
                stale_after_seconds
            ),
            window_seconds=window_seconds,
        )

        workers = self.worker_cluster_health(
            stale_after_seconds=(
                stale_after_seconds
            )
        )

        alert_result = (
            self.evaluate_operational_alerts(
                window_seconds=window_seconds,
                stale_after_seconds=(
                    stale_after_seconds
                ),
            )
        )

        return {
            "generated_at": _utc_now(),
            "alert_status": (
                alert_result[
                    "alert_status"
                ]
            ),
            "alerts": (
                alert_result["alerts"]
            ),
            "thresholds": (
                alert_result[
                    "thresholds"
                ]
            ),
            "queue": queue,
            "workers": workers,
            "recent_audit": (
                self.list_operation_audit(
                    limit=audit_limit
                )
            ),
        }
