from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import uuid

from contextlib import contextmanager
from datetime import (
    datetime,
    timezone,
)
from pathlib import Path
from typing import Any

from app.workflows.attempts import DEFAULT_CHAPTER_ATTEMPTS, lineage_attempts
from app.workflows.schemas import (
    ChapterWorkflowRequest,
    ChapterWorkflowResult,
)


def _utc_now() -> str:

    return datetime.now(
        timezone.utc
    ).isoformat()


def _json_dumps(
    value: Any,
) -> str:

    return json.dumps(
        value,
        ensure_ascii=False,
        separators=(
            ",",
            ":",
        ),
    )


class WorkflowRunStorage:
    """
    SQLite storage for workflow runs,
    events, and chapter versions.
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

        self._init_db()

    @contextmanager
    def _connect(self):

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
        finally:
            connection.close()

    def _init_db(
        self,
    ) -> None:

        with self._connect() as conn:

            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS
                workflow_runs (
                    run_id TEXT PRIMARY KEY,
                    root_run_id TEXT NOT NULL,
                    parent_run_id TEXT,
                    user_id TEXT NOT NULL,
                    novel_id TEXT NOT NULL,
                    workflow_type TEXT NOT NULL,
                    execution_status TEXT NOT NULL,
                    workflow_status TEXT,
                    quality_gate_passed INTEGER
                        NOT NULL DEFAULT 0,
                    resumable INTEGER
                        NOT NULL DEFAULT 0,
                    revision_rounds INTEGER
                        NOT NULL DEFAULT 0,
                    request_json TEXT NOT NULL,
                    result_json TEXT,
                    latest_content TEXT
                        NOT NULL DEFAULT '',
                    error TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    completed_at TEXT
                );

                CREATE TABLE IF NOT EXISTS
                workflow_run_events (
                    event_id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL,
                    sequence_no INTEGER NOT NULL,
                    event_type TEXT NOT NULL,
                    stage TEXT,
                    round_index INTEGER,
                    attempt_index INTEGER,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(
                        run_id,
                        sequence_no
                    ),
                    FOREIGN KEY(run_id)
                        REFERENCES workflow_runs(
                            run_id
                        )
                        ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS
                workflow_chapter_versions (
                    version_id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL,
                    version_index INTEGER
                        NOT NULL,
                    source_stage TEXT NOT NULL,
                    round_index INTEGER
                        NOT NULL,
                    content TEXT NOT NULL,
                    content_hash TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(
                        run_id,
                        version_index
                    ),
                    FOREIGN KEY(run_id)
                        REFERENCES workflow_runs(
                            run_id
                        )
                        ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS
                workflow_scene_revisions (
                    scene_revision_id TEXT NOT NULL,
                    run_id TEXT NOT NULL,
                    scene_id TEXT NOT NULL,
                    scene_order INTEGER NOT NULL,
                    chapter_plan_id TEXT NOT NULL,
                    chapter_plan_revision INTEGER NOT NULL,
                    chapter_number INTEGER NOT NULL,
                    source_digest TEXT NOT NULL,
                    retry_index INTEGER NOT NULL,
                    attempt_index INTEGER NOT NULL,
                    source_stage TEXT NOT NULL,
                    content TEXT NOT NULL DEFAULT '',
                    content_hash TEXT NOT NULL,
                    validation_valid INTEGER NOT NULL DEFAULT 0,
                    violation_codes_json TEXT NOT NULL DEFAULT '[]',
                    candidate_committed INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY(run_id, scene_revision_id),
                    UNIQUE(run_id, scene_id, retry_index),
                    FOREIGN KEY(run_id)
                        REFERENCES workflow_runs(
                            run_id
                        )
                        ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS
                idx_workflow_runs_user_novel
                ON workflow_runs(
                    user_id,
                    novel_id,
                    created_at DESC
                );

                CREATE INDEX IF NOT EXISTS
                idx_workflow_runs_root
                ON workflow_runs(
                    root_run_id,
                    created_at ASC
                );

                CREATE INDEX IF NOT EXISTS
                idx_workflow_events_run
                ON workflow_run_events(
                    run_id,
                    sequence_no
                );

                CREATE INDEX IF NOT EXISTS
                idx_workflow_versions_run
                ON workflow_chapter_versions(
                    run_id,
                    version_index
                );

                CREATE INDEX IF NOT EXISTS
                idx_workflow_scene_revisions_run
                ON workflow_scene_revisions(
                    run_id,
                    scene_order,
                    retry_index
                );
                """
            )

            conn.commit()

    @staticmethod
    def _run_row_to_dict(
        row: sqlite3.Row,
    ) -> dict[str, Any]:

        latest_content = (
            row["latest_content"]
            or ""
        )

        return {
            "run_id": row["run_id"],
            "root_run_id": (
                row["root_run_id"]
            ),
            "parent_run_id": (
                row["parent_run_id"]
            ),
            "user_id": row["user_id"],
            "novel_id": row["novel_id"],
            "workflow_type": (
                row["workflow_type"]
            ),
            "execution_status": (
                row["execution_status"]
            ),
            "workflow_status": (
                row["workflow_status"]
            ),
            "quality_gate_passed": bool(
                row[
                    "quality_gate_passed"
                ]
            ),
            "resumable": bool(
                row["resumable"]
            ),
            "revision_rounds": int(
                row["revision_rounds"]
                or 0
            ),
            "latest_content_length": len(
                latest_content
            ),
            "latest_content": (
                latest_content
            ),
            "error": row["error"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "completed_at": (
                row["completed_at"]
            ),
            "request": json.loads(
                row["request_json"]
            ),
            "result": (
                json.loads(
                    row["result_json"]
                )
                if row["result_json"]
                else None
            ),
        }

    def create_run(
        self,
        request: ChapterWorkflowRequest,
        *,
        parent_run_id: str | None = None,
        root_run_id: str | None = None,
    ) -> dict[str, Any]:

        run_id = str(
            uuid.uuid4()
        )

        resolved_root = (
            root_run_id
            or run_id
        )

        now = _utc_now()

        request_payload = (
            request.model_dump(
                mode="json"
            )
        )

        with self._connect() as conn:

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
                    request_json,
                    created_at,
                    updated_at
                )
                VALUES (
                    ?,
                    ?,
                    ?,
                    ?,
                    ?,
                    ?,
                    'running',
                    ?,
                    ?,
                    ?
                )
                """,
                (
                    run_id,
                    resolved_root,
                    parent_run_id,
                    request.user_id,
                    request.novel_id,
                    "chapter_production",
                    _json_dumps(
                        request_payload
                    ),
                    now,
                    now,
                ),
            )

            self._insert_event(
                conn,
                run_id=run_id,
                sequence_no=0,
                event_type=(
                    "run_started"
                ),
                payload={
                    "parent_run_id": (
                        parent_run_id
                    ),
                    "root_run_id": (
                        resolved_root
                    ),
                },
            )

            conn.commit()

        return self.get_run(
            run_id
        )

    def claim_state_reassessment(
        self,
        request: ChapterWorkflowRequest,
        *,
        parent_run_id: str,
        root_run_id: str,
        attempt: int,
    ) -> tuple[dict[str, Any], bool]:
        """Atomically reserve one bounded attempt in the existing run ledger."""
        run_id = str(uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"novelforge:state-reassessment:{root_run_id}:{attempt}",
        ))
        payload = request.model_dump(mode="json")
        now = _utc_now()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute(
                "SELECT * FROM workflow_runs WHERE run_id = ?", (run_id,),
            ).fetchone()
            if existing is not None:
                if (existing["parent_run_id"] != parent_run_id
                    or json.loads(existing["request_json"]) != payload
                    or existing["workflow_type"] != "state_reassessment"):
                    raise ValueError("State reassessment attempt is already bound to different sources.")
                created = False
            else:
                attempts = lineage_attempts(conn, {root_run_id})
                # Reassessment retains its independent three-run ceiling even
                # when the chapter has a larger generation allowance.
                limit = request.metadata.get("max_chapter_attempts", DEFAULT_CHAPTER_ATTEMPTS)
                if attempts.total >= DEFAULT_CHAPTER_ATTEMPTS:
                    raise ValueError("State reassessment exhausted the cumulative three-run lineage budget.")
                if attempts.charged >= limit:
                    raise ValueError("State reassessment exhausted the chapter attempt budget.")
                if attempts.active:
                    raise ValueError("A workflow in this lineage is already active.")
                conn.execute(
                    """INSERT INTO workflow_runs (
                        run_id, root_run_id, parent_run_id, user_id, novel_id,
                        workflow_type, execution_status, request_json, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, 'state_reassessment', 'running', ?, ?, ?)""",
                    (run_id, root_run_id, parent_run_id, request.user_id,
                     request.novel_id, _json_dumps(payload), now, now),
                )
                self._insert_event(
                    conn, run_id=run_id, sequence_no=0, event_type="state_reassessment_started",
                    payload={"parent_run_id": parent_run_id, "root_run_id": root_run_id,
                             "attempt": attempt, "source": payload["metadata"]["state_reassessment"]},
                )
                created = True
            conn.commit()
        return self.get_run(run_id), created

    @staticmethod
    def _insert_event(
        conn: sqlite3.Connection,
        *,
        run_id: str,
        sequence_no: int,
        event_type: str,
        payload: dict[str, Any],
        stage: str | None = None,
        round_index: int | None = None,
        attempt_index: int | None = None,
    ) -> None:

        conn.execute(
            """
            INSERT INTO workflow_run_events (
                event_id,
                run_id,
                sequence_no,
                event_type,
                stage,
                round_index,
                attempt_index,
                payload_json,
                created_at
            )
            VALUES (
                ?,
                ?,
                ?,
                ?,
                ?,
                ?,
                ?,
                ?,
                ?
            )
            """,
            (
                str(
                    uuid.uuid4()
                ),
                run_id,
                sequence_no,
                event_type,
                stage,
                round_index,
                attempt_index,
                _json_dumps(
                    payload
                ),
                _utc_now(),
            ),
        )

    @staticmethod
    def _insert_version(
        conn: sqlite3.Connection,
        *,
        run_id: str,
        version_index: int,
        source_stage: str,
        round_index: int,
        content: str,
    ) -> None:

        content_hash = (
            hashlib.sha256(
                content.encode(
                    "utf-8"
                )
            ).hexdigest()
        )

        conn.execute(
            """
            INSERT INTO
            workflow_chapter_versions (
                version_id,
                run_id,
                version_index,
                source_stage,
                round_index,
                content,
                content_hash,
                created_at
            )
            VALUES (
                ?,
                ?,
                ?,
                ?,
                ?,
                ?,
                ?,
                ?
            )
            """,
            (
                str(
                    uuid.uuid4()
                ),
                run_id,
                version_index,
                source_stage,
                round_index,
                content,
                content_hash,
                _utc_now(),
            ),
        )

    def finalize_run(
        self,
        run_id: str,
        result: ChapterWorkflowResult,
    ) -> dict[str, Any]:

        now = _utc_now()

        result_payload = (
            result.model_dump(
                mode="json"
            )
        )

        if result.quality_gate_passed:

            execution_status = (
                "succeeded"
            )

            resumable = False

        elif result.final_content.strip():

            execution_status = (
                "resumable"
            )

            resumable = True

        else:

            execution_status = (
                "failed"
            )

            resumable = False

        with self._connect() as conn:

            existing = conn.execute(
                """
                SELECT run_id
                FROM workflow_runs
                WHERE run_id = ?
                """,
                (
                    run_id,
                ),
            ).fetchone()

            if existing is None:

                raise KeyError(
                    f"Workflow run not found: "
                    f"{run_id}"
                )

            sequence_row = conn.execute(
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

            sequence_no = (
                int(
                    sequence_row[
                        "max_sequence"
                    ]
                )
                + 1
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

            version_index = 0

            for step in (
                result.workflow_steps
            ):

                step_payload = (
                    step.model_dump(
                        mode="json"
                    )
                )

                self._insert_scene_revision_from_step(
                    conn,
                    run_id=run_id,
                    step_payload=step_payload,
                )

                self._insert_event(
                    conn,
                    run_id=run_id,
                    sequence_no=(
                        sequence_no
                    ),
                    event_type=(
                        "workflow_step"
                    ),
                    stage=step.stage,
                    round_index=(
                        step.round_index
                    ),
                    attempt_index=(
                        step.attempt_index
                    ),
                    payload=step_payload,
                )

                sequence_no += 1

                if (
                    step.stage
                    not in {
                        "draft",
                        "rewrite",
                    }
                    or not step.success
                    or not step.content.strip()
                ):

                    continue

                source_stage = (
                    "checkpoint"
                    if step.agent
                    in {"checkpoint", "scene_checkpoint"}
                    else step.stage
                )

                self._insert_version(
                    conn,
                    run_id=run_id,
                    version_index=(
                        version_index
                    ),
                    source_stage=(
                        source_stage
                    ),
                    round_index=(
                        step.round_index
                    ),
                    content=step.content,
                )

                version_index += 1

            final_content = result.final_content
            if final_content.strip():
                final_hash = hashlib.sha256(
                    final_content.encode("utf-8")
                ).hexdigest()
                final_version = conn.execute(
                    """
                    SELECT 1
                    FROM workflow_chapter_versions
                    WHERE run_id = ? AND content_hash = ?
                    LIMIT 1
                    """,
                    (run_id, final_hash),
                ).fetchone()
                if final_version is None:
                    # Segmented drafting records each scene separately; retain
                    # the exact assembled chapter that downstream import validates.
                    self._insert_version(
                        conn,
                        run_id=run_id,
                        version_index=version_index,
                        source_stage=(
                            "rewrite" if result.revision_applied else "draft"
                        ),
                        round_index=result.revision_rounds,
                        content=final_content,
                    )

            self._insert_event(
                conn,
                run_id=run_id,
                sequence_no=sequence_no,
                event_type=(
                    "run_completed"
                    if execution_status
                    == "succeeded"
                    else "run_stopped"
                ),
                payload={
                    "execution_status": (
                        execution_status
                    ),
                    "workflow_status": (
                        result.status
                    ),
                    "quality_gate_passed": (
                        result
                        .quality_gate_passed
                    ),
                    "resumable": resumable,
                    "revision_rounds": (
                        result
                        .revision_rounds
                    ),
                },
            )

            conn.execute(
                """
                UPDATE workflow_runs
                SET
                    execution_status = ?,
                    workflow_status = ?,
                    quality_gate_passed = ?,
                    resumable = ?,
                    revision_rounds = ?,
                    result_json = ?,
                    latest_content = ?,
                    error = NULL,
                    updated_at = ?,
                    completed_at = ?
                WHERE run_id = ?
                """,
                (
                    execution_status,
                    result.status,
                    int(
                        result
                        .quality_gate_passed
                    ),
                    int(
                        resumable
                    ),
                    result.revision_rounds,
                    _json_dumps(
                        result_payload
                    ),
                    result.final_content,
                    now,
                    now,
                    run_id,
                ),
            )

            conn.commit()

        return self.get_run(
            run_id
        )

    @staticmethod
    def _insert_scene_revision_from_step(
        conn: sqlite3.Connection,
        *,
        run_id: str,
        step_payload: dict[str, Any],
    ) -> None:
        metadata = step_payload.get("metadata")
        if not isinstance(metadata, dict):
            return
        scene_revision_id = str(
            metadata.get("scene_revision_id") or ""
        ).strip()
        scene_id = str(metadata.get("scene_id") or "").strip()
        source_digest = str(metadata.get("source_digest") or "").strip()
        chapter_plan_id = str(
            metadata.get("chapter_plan_id") or ""
        ).strip()
        if not scene_revision_id or not scene_id or len(source_digest) != 64:
            return
        if not chapter_plan_id:
            return

        content = str(step_payload.get("content") or "")
        content_hash = hashlib.sha256(content.encode("utf-8")).hexdigest()
        validation = metadata.get("scene_validation")
        if not isinstance(validation, dict):
            validation = {}
        codes = validation.get("violation_codes")
        if not isinstance(codes, list):
            codes = metadata.get("segment_contract_violations", [])
        codes = [str(item) for item in codes if str(item).strip()][:64]

        conn.execute(
            """
            INSERT OR IGNORE INTO workflow_scene_revisions (
                scene_revision_id,
                run_id,
                scene_id,
                scene_order,
                chapter_plan_id,
                chapter_plan_revision,
                chapter_number,
                source_digest,
                retry_index,
                attempt_index,
                source_stage,
                content,
                content_hash,
                validation_valid,
                violation_codes_json,
                candidate_committed,
                created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                scene_revision_id,
                run_id,
                scene_id,
                max(
                    1,
                    int(
                        metadata.get("segment_index")
                        or metadata.get("scene_order")
                        or 1
                    ),
                ),
                chapter_plan_id,
                max(1, int(metadata.get("chapter_plan_revision") or 1)),
                max(1, int(metadata.get("chapter_number") or 1)),
                source_digest,
                max(0, int(metadata.get("scene_retry_index") or 0)),
                max(1, int(step_payload.get("attempt_index") or 1)),
                str(step_payload.get("stage") or "draft"),
                content,
                content_hash,
                int(bool(validation.get("valid", False))),
                _json_dumps(codes),
                int(bool(metadata.get("scene_candidate_committed", False))),
                str(step_payload.get("metadata", {}).get("created_at") or _utc_now()),
            ),
        )

    def fail_run(
        self,
        run_id: str,
        error: str,
    ) -> dict[str, Any]:

        now = _utc_now()

        with self._connect() as conn:

            row = conn.execute(
                """
                SELECT COALESCE(
                    MAX(sequence_no),
                    0
                ) AS max_sequence
                FROM workflow_run_events
                WHERE run_id = ?
                """,
                (
                    run_id,
                ),
            ).fetchone()

            next_sequence = (
                int(
                    row["max_sequence"]
                )
                + 1
            )

            self._insert_event(
                conn,
                run_id=run_id,
                sequence_no=(
                    next_sequence
                ),
                event_type="run_failed",
                payload={
                    "error": error
                },
            )

            conn.execute(
                """
                UPDATE workflow_runs
                SET
                    execution_status =
                        'failed',
                    resumable = 0,
                    error = ?,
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

            conn.commit()

        return self.get_run(
            run_id
        )

    def get_run(
        self,
        run_id: str,
    ) -> dict[str, Any]:

        with self._connect() as conn:

            row = conn.execute(
                """
                SELECT *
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

            result = (
                self
                ._run_row_to_dict(
                    row
                )
            )

            event_rows = conn.execute(
                """
                SELECT *
                FROM workflow_run_events
                WHERE run_id = ?
                ORDER BY sequence_no ASC
                """,
                (
                    run_id,
                ),
            ).fetchall()

            version_rows = conn.execute(
                """
                SELECT *
                FROM
                workflow_chapter_versions
                WHERE run_id = ?
                ORDER BY version_index ASC
                """,
                (
                    run_id,
                ),
                ).fetchall()

            scene_revision_rows = conn.execute(
                """
                SELECT *
                FROM workflow_scene_revisions
                WHERE run_id = ?
                ORDER BY scene_order ASC, retry_index ASC
                """,
                (run_id,),
            ).fetchall()

        result["events"] = [
            {
                "event_id": (
                    event["event_id"]
                ),
                "run_id": event["run_id"],
                "sequence_no": int(
                    event["sequence_no"]
                ),
                "event_type": (
                    event["event_type"]
                ),
                "stage": event["stage"],
                "round_index": (
                    event["round_index"]
                ),
                "attempt_index": (
                    event[
                        "attempt_index"
                    ]
                ),
                "payload": json.loads(
                    event["payload_json"]
                ),
                "created_at": (
                    event["created_at"]
                ),
            }
            for event in event_rows
        ]

        result["versions"] = [
            {
                "version_id": (
                    version[
                        "version_id"
                    ]
                ),
                "run_id": version["run_id"],
                "version_index": int(
                    version[
                        "version_index"
                    ]
                ),
                "source_stage": (
                    version[
                        "source_stage"
                    ]
                ),
                "round_index": int(
                    version[
                        "round_index"
                    ]
                ),
                "content": (
                    version["content"]
                ),
                "content_hash": (
                    version[
                        "content_hash"
                    ]
                ),
                "created_at": (
                    version[
                        "created_at"
                    ]
                ),
            }
            for version in version_rows
        ]

        result["scene_revisions"] = [
            {
                "scene_revision_id": row["scene_revision_id"],
                "run_id": row["run_id"],
                "scene_id": row["scene_id"],
                "scene_order": int(row["scene_order"]),
                "chapter_plan_id": row["chapter_plan_id"],
                "chapter_plan_revision": int(
                    row["chapter_plan_revision"]
                ),
                "chapter_number": int(row["chapter_number"]),
                "source_digest": row["source_digest"],
                "retry_index": int(row["retry_index"]),
                "attempt_index": int(row["attempt_index"]),
                "source_stage": row["source_stage"],
                "content": row["content"],
                "content_hash": row["content_hash"],
                "validation_valid": bool(row["validation_valid"]),
                "violation_codes": json.loads(
                    row["violation_codes_json"]
                ),
                "candidate_committed": bool(
                    row["candidate_committed"]
                ),
                "created_at": row["created_at"],
            }
            for row in scene_revision_rows
        ]

        return result

    def list_scene_revisions(
        self,
        run_id: str,
        *,
        scene_id: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        """Read append-only scene candidates for one workflow run."""

        params: list[Any] = [run_id]
        where = "run_id = ?"
        if scene_id is not None:
            where += " AND scene_id = ?"
            params.append(scene_id)
        params.append(min(max(int(limit), 1), 1000))
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT * FROM workflow_scene_revisions
                WHERE {where}
                ORDER BY scene_order ASC, retry_index ASC
                LIMIT ?
                """,
                tuple(params),
            ).fetchall()
        return [
            {
                "scene_revision_id": row["scene_revision_id"],
                "run_id": row["run_id"],
                "scene_id": row["scene_id"],
                "scene_order": int(row["scene_order"]),
                "chapter_plan_id": row["chapter_plan_id"],
                "chapter_plan_revision": int(
                    row["chapter_plan_revision"]
                ),
                "chapter_number": int(row["chapter_number"]),
                "source_digest": row["source_digest"],
                "retry_index": int(row["retry_index"]),
                "attempt_index": int(row["attempt_index"]),
                "source_stage": row["source_stage"],
                "content": row["content"],
                "content_hash": row["content_hash"],
                "validation_valid": bool(row["validation_valid"]),
                "violation_codes": json.loads(
                    row["violation_codes_json"]
                ),
                "candidate_committed": bool(
                    row["candidate_committed"]
                ),
                "created_at": row["created_at"],
            }
            for row in rows
        ]

    def select_scene_checkpoint(
        self,
        run_id: str,
        *,
        scene_id: str | None = None,
        scene_order: int | None = None,
        source_digest: str | None = None,
    ) -> dict[str, Any] | None:
        """Select the longest contiguous, accepted scene prefix in a run lineage.

        Scene revisions are workflow candidates, not manuscript revisions.  A
        resume may therefore reuse only candidates that were both validated and
        committed by the Scene Engine, and only when their chapter-plan binding
        and source digest match the parent request.  The returned prefix is
        suitable for initializing a segmented workflow; callers must still run
        the normal review/acceptance gates before anything becomes authoritative.
        """

        parent = self.get_run(run_id)
        request = parent.get("request") or {}
        chapter_plan_id = str(request.get("chapter_plan_id") or "").strip()
        chapter_plan_revision = request.get("chapter_plan_revision")
        if not chapter_plan_id or chapter_plan_revision is None:
            return None

        requested_order: int | None = None
        if scene_order is not None:
            requested_order = int(scene_order)
            if requested_order < 0:
                raise ValueError("scene_order must be >= 0")

        expected_source_digest = str(source_digest or "").strip()
        source_digest_clause = ""
        source_digest_params: tuple[Any, ...] = ()
        if len(expected_source_digest) == 64:
            source_digest_clause = " AND source_digest = ?"
            source_digest_params = (expected_source_digest,)

        # Build the exact ancestor chain.  Sibling runs sharing a root must not
        # contribute candidates to one another.
        lineage: list[str] = []
        current_id: str | None = run_id
        with self._connect() as conn:
            while current_id:
                row = conn.execute(
                    "SELECT run_id, parent_run_id FROM workflow_runs WHERE run_id = ?",
                    (current_id,),
                ).fetchone()
                if row is None:
                    break
                lineage.append(str(row["run_id"]))
                current_id = row["parent_run_id"]

            if not lineage:
                return None

            placeholders = ",".join("?" for _ in lineage)
            candidate_rows = conn.execute(
                f"""
                SELECT * FROM workflow_scene_revisions
                WHERE run_id IN ({placeholders})
                  AND chapter_plan_id = ?
                  AND chapter_plan_revision = ?
                  AND validation_valid = 1
                  AND candidate_committed = 1
                  AND content <> ''
                  {source_digest_clause}
                ORDER BY scene_order ASC, retry_index DESC,
                         attempt_index DESC, created_at DESC
                """,
                (
                    *lineage,
                    chapter_plan_id,
                    int(chapter_plan_revision),
                    *source_digest_params,
                ),
            ).fetchall()

        if not candidate_rows:
            return None

        # Prefer the explicitly requested scene identity/order when supplied.
        if scene_id is not None:
            scene_id = str(scene_id).strip()
            matching = [row for row in candidate_rows if row["scene_id"] == scene_id]
            if not matching:
                return None
            requested_order = int(matching[0]["scene_order"])

        # The most recent valid revision for each coordinate wins.  The query is
        # already ordered accordingly, so the first row per scene_order is used.
        selected_by_order: dict[int, sqlite3.Row] = {}
        for row in candidate_rows:
            order = int(row["scene_order"])
            if requested_order is not None and order > requested_order:
                continue
            if (
                scene_id is not None
                and order == requested_order
                and str(row["scene_id"]) != scene_id
            ):
                continue
            selected_by_order.setdefault(order, row)

        if not selected_by_order or 1 not in selected_by_order:
            return None

        source_digest = str(selected_by_order[1]["source_digest"])
        selected: list[sqlite3.Row] = []
        expected_order = 1
        while expected_order in selected_by_order:
            row = selected_by_order[expected_order]
            if str(row["source_digest"]) != source_digest:
                break
            selected.append(row)
            expected_order += 1

        if not selected:
            return None
        if requested_order is not None and len(selected) < requested_order:
            return None

        prefix_content = "\n\n".join(str(row["content"]) for row in selected).strip()
        if not prefix_content:
            return None

        return {
            "run_id": run_id,
            "source_run_id": str(selected[-1]["run_id"]),
            "scene_order": len(selected),
            "scene_id": str(selected[-1]["scene_id"]),
            "scene_revision_ids": [str(row["scene_revision_id"]) for row in selected],
            "scene_ids": [str(row["scene_id"]) for row in selected],
            "source_digest": source_digest,
            "chapter_plan_id": chapter_plan_id,
            "chapter_plan_revision": int(chapter_plan_revision),
            "prefix_content": prefix_content,
            "prefix_content_hash": hashlib.sha256(prefix_content.encode("utf-8")).hexdigest(),
        }

    def list_runs(
        self,
        *,
        user_id: str | None = None,
        novel_id: str | None = None,
        root_run_id: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:

        clauses: list[str] = []
        parameters: list[Any] = []

        if user_id is not None:

            clauses.append(
                "user_id = ?"
            )

            parameters.append(
                user_id
            )

        if novel_id is not None:

            clauses.append(
                "novel_id = ?"
            )

            parameters.append(
                novel_id
            )

        if root_run_id is not None:

            clauses.append(
                "root_run_id = ?"
            )

            parameters.append(
                root_run_id
            )

        where_clause = (
            " WHERE "
            + " AND ".join(
                clauses
            )
            if clauses
            else ""
        )

        parameters.append(
            min(
                max(
                    int(limit),
                    1,
                ),
                200,
            )
        )

        query = (
            "SELECT * "
            "FROM workflow_runs"
            + where_clause
            + " ORDER BY created_at DESC "
            "LIMIT ?"
        )

        with self._connect() as conn:

            rows = conn.execute(
                query,
                tuple(
                    parameters
                ),
            ).fetchall()

        results = []

        for row in rows:

            value = (
                self
                ._run_row_to_dict(
                    row
                )
            )

            # Expose only the identifiers needed to correlate specialized
            # workspaces with a run, not the complete request metadata.
            request_payload = value.get("request") or {}
            request_metadata = request_payload.get("metadata") or {}
            value["generation_target"] = request_metadata.get(
                "generation_target"
            )
            value["book_revision_branch_id"] = request_metadata.get(
                "book_revision_branch_id"
            )
            value["book_revision_task_id"] = request_metadata.get(
                "book_revision_task_id"
            )

            value.pop(
                "request",
                None,
            )

            value.pop(
                "result",
                None,
            )

            value.pop(
                "latest_content",
                None,
            )

            results.append(
                value
            )

        return results
