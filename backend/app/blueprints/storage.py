from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import uuid

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .schemas import (
    BlueprintArcAllocation,
    BlueprintArcCandidateItem,
    BlueprintCandidateRevision,
    BlueprintChapterAllocation,
    BlueprintChapterCandidateItem,
    BlueprintCandidateRevisionSnapshot,
    BlueprintCandidateRevisionSummary,
    BlueprintCandidateRevisionKind,
    BlueprintCoverageReport,
    BlueprintFullBookCompilation,
    BlueprintFullBookCompilationArtifact,
    BlueprintFullBookCompilationRequest,
    BlueprintGenerateRequest,
    BlueprintRun,
    BlueprintRunEvent,
    BlueprintSourceRevisions,
)
from app.novels.schemas import BookBrief
from app.planner.schemas import PlannerGenerateResult
from app.story_bible_generation.schemas import StoryBibleGenerateResult


class BlueprintRunNotFoundError(LookupError):
    pass


class BlueprintRunConflictError(RuntimeError):
    pass


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _json_dump(value: Any) -> str:
    if hasattr(value, "model_dump"):
        value = value.model_dump(mode="json")
    if isinstance(value, dict):
        value = {
            key: (
                item.model_dump(mode="json")
                if hasattr(item, "model_dump")
                else item
            )
            for key, item in value.items()
        }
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


class BlueprintRunStorage:
    """Persistent, non-authoritative candidate workspace."""

    def __init__(self, db_path: str | None = None) -> None:
        self.db_path = db_path or os.getenv(
            "NOVELFORGE_BLUEPRINT_DB_PATH",
            "/app/data/blueprint_runs.db",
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
                CREATE TABLE IF NOT EXISTS blueprint_runs (
                    run_id TEXT PRIMARY KEY,
                    novel_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    status TEXT NOT NULL,
                    revision INTEGER NOT NULL DEFAULT 1,
                    source_project_revision INTEGER NOT NULL,
                    source_story_bible_revision INTEGER NOT NULL,
                    source_novel_plan_revision INTEGER NOT NULL,
                    book_brief_json TEXT NOT NULL,
                    request_json TEXT NOT NULL,
                    story_bible_result_json TEXT,
                    novel_plan_result_json TEXT,
                    coverage_json TEXT,
                    idempotency_key TEXT UNIQUE,
                    operation_id TEXT,
                    lease_expires_at TEXT,
                    accepted_story_bible_revision INTEGER,
                    accepted_novel_plan_revision INTEGER,
                    accepted_at TEXT,
                    error TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    completed_at TEXT
                );

                CREATE INDEX IF NOT EXISTS idx_blueprint_runs_list
                ON blueprint_runs(novel_id, user_id, created_at DESC);

                CREATE TABLE IF NOT EXISTS blueprint_run_events (
                    event_id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL,
                    sequence_no INTEGER NOT NULL,
                    event_type TEXT NOT NULL,
                    payload_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL,
                    UNIQUE(run_id, sequence_no),
                    FOREIGN KEY(run_id)
                        REFERENCES blueprint_runs(run_id)
                        ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_blueprint_run_events
                ON blueprint_run_events(run_id, sequence_no);

                CREATE TABLE IF NOT EXISTS blueprint_candidate_revisions (
                    run_id TEXT NOT NULL,
                    candidate_revision INTEGER NOT NULL,
                    parent_candidate_revision INTEGER,
                    kind TEXT NOT NULL,
                    restored_from_candidate_revision INTEGER,
                    edit_summary TEXT NOT NULL DEFAULT '',
                    changed_paths_json TEXT NOT NULL DEFAULT '[]',
                    story_bible_result_json TEXT NOT NULL,
                    novel_plan_result_json TEXT,
                    coverage_json TEXT,
                    snapshot_digest TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY(run_id, candidate_revision),
                    FOREIGN KEY(run_id)
                        REFERENCES blueprint_runs(run_id)
                        ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_blueprint_candidate_revisions
                ON blueprint_candidate_revisions(
                    run_id,
                    candidate_revision DESC
                );

                CREATE TABLE IF NOT EXISTS blueprint_full_book_compilations (
                    run_id TEXT NOT NULL,
                    compilation_revision INTEGER NOT NULL,
                    source_candidate_revision INTEGER NOT NULL,
                    request_json TEXT NOT NULL,
                    compilation_json TEXT NOT NULL,
                    snapshot_digest TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY(run_id, compilation_revision),
                    FOREIGN KEY(run_id)
                        REFERENCES blueprint_runs(run_id)
                        ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_blueprint_compilations
                ON blueprint_full_book_compilations(
                    run_id,
                    compilation_revision DESC
                );

                CREATE TABLE IF NOT EXISTS blueprint_arc_candidates (
                    run_id TEXT NOT NULL,
                    compilation_revision INTEGER NOT NULL,
                    source_candidate_revision INTEGER NOT NULL,
                    volume_number INTEGER NOT NULL,
                    arc_number INTEGER NOT NULL,
                    candidate_revision INTEGER NOT NULL,
                    target_chapter_start INTEGER NOT NULL,
                    target_chapter_end INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    operation_id TEXT NOT NULL,
                    lease_expires_at TEXT NOT NULL,
                    result_json TEXT,
                    snapshot_digest TEXT,
                    restored_from_candidate_revision INTEGER,
                    edit_summary TEXT NOT NULL DEFAULT '',
                    error TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY(
                        run_id,
                        compilation_revision,
                        volume_number,
                        arc_number,
                        candidate_revision
                    ),
                    FOREIGN KEY(run_id)
                        REFERENCES blueprint_runs(run_id)
                        ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_blueprint_arc_candidates
                ON blueprint_arc_candidates(
                    run_id,
                    compilation_revision,
                    volume_number,
                    arc_number,
                    candidate_revision DESC
                );

                CREATE TABLE IF NOT EXISTS blueprint_chapter_candidates (
                    run_id TEXT NOT NULL,
                    compilation_revision INTEGER NOT NULL,
                    source_candidate_revision INTEGER NOT NULL,
                    volume_number INTEGER NOT NULL,
                    arc_number INTEGER NOT NULL,
                    arc_candidate_revision INTEGER NOT NULL,
                    candidate_arc_id TEXT NOT NULL,
                    chapter_number INTEGER NOT NULL,
                    candidate_revision INTEGER NOT NULL,
                    target_word_count INTEGER NOT NULL,
                    story_stage TEXT NOT NULL,
                    rhythm TEXT NOT NULL,
                    status TEXT NOT NULL,
                    operation_id TEXT NOT NULL,
                    lease_expires_at TEXT NOT NULL,
                    result_json TEXT,
                    snapshot_digest TEXT,
                    restored_from_candidate_revision INTEGER,
                    edit_summary TEXT NOT NULL DEFAULT '',
                    error TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY(
                        run_id,
                        compilation_revision,
                        chapter_number,
                        candidate_revision
                    ),
                    FOREIGN KEY(run_id)
                        REFERENCES blueprint_runs(run_id)
                        ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_blueprint_chapter_candidates
                ON blueprint_chapter_candidates(
                    run_id,
                    compilation_revision,
                    chapter_number,
                    candidate_revision DESC
                );

                CREATE TABLE IF NOT EXISTS blueprint_full_book_acceptance (
                    run_id TEXT NOT NULL,
                    compilation_revision INTEGER NOT NULL,
                    target_type TEXT NOT NULL,
                    coordinate_key TEXT NOT NULL,
                    candidate_digest TEXT NOT NULL,
                    authoritative_id TEXT NOT NULL,
                    authoritative_revision INTEGER NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY(
                        run_id,
                        compilation_revision,
                        target_type,
                        coordinate_key
                    ),
                    FOREIGN KEY(run_id)
                        REFERENCES blueprint_runs(run_id)
                        ON DELETE CASCADE
                );
                """
            )
            self._ensure_columns(conn)
            self._bootstrap_candidate_revisions(conn)
            conn.commit()

    @staticmethod
    def _ensure_columns(conn: sqlite3.Connection) -> None:
        columns = {
            row["name"]
            for row in conn.execute(
                "PRAGMA table_info(blueprint_runs)"
            ).fetchall()
        }
        additions = {
            "accepted_story_bible_revision": "INTEGER",
            "accepted_novel_plan_revision": "INTEGER",
            "accepted_at": "TEXT",
            "candidate_revision": "INTEGER NOT NULL DEFAULT 0",
            "full_book_compilation_revision": (
                "INTEGER NOT NULL DEFAULT 0"
            ),
            "full_book_acceptance_complete": (
                "INTEGER NOT NULL DEFAULT 0"
            ),
            "accepted_story_arc_count": "INTEGER NOT NULL DEFAULT 0",
            "accepted_chapter_plan_count": (
                "INTEGER NOT NULL DEFAULT 0"
            ),
        }
        for name, definition in additions.items():
            if name not in columns:
                conn.execute(
                    f"ALTER TABLE blueprint_runs "
                    f"ADD COLUMN {name} {definition}"
                )
        candidate_additions = {
            "restored_from_candidate_revision": "INTEGER",
            "edit_summary": "TEXT NOT NULL DEFAULT ''",
        }
        for table in (
            "blueprint_arc_candidates",
            "blueprint_chapter_candidates",
        ):
            table_exists = conn.execute(
                """
                SELECT 1 FROM sqlite_master
                WHERE type = 'table' AND name = ?
                """,
                (table,),
            ).fetchone()
            if table_exists is None:
                continue
            table_columns = {
                row["name"]
                for row in conn.execute(
                    f"PRAGMA table_info({table})"
                ).fetchall()
            }
            for name, definition in candidate_additions.items():
                if name not in table_columns:
                    conn.execute(
                        f"ALTER TABLE {table} "
                        f"ADD COLUMN {name} {definition}"
                    )

    @classmethod
    def _bootstrap_candidate_revisions(
        cls,
        conn: sqlite3.Connection,
    ) -> None:
        rows = conn.execute(
            """
            SELECT * FROM blueprint_runs
            WHERE story_bible_result_json IS NOT NULL
              AND candidate_revision = 0
            ORDER BY created_at ASC, run_id ASC
            """
        ).fetchall()
        for row in rows:
            coverage = (
                BlueprintCoverageReport.model_validate(
                    _json_load(row["coverage_json"], {})
                )
                if row["coverage_json"]
                else None
            )
            story_result = StoryBibleGenerateResult.model_validate(
                _json_load(row["story_bible_result_json"], {})
            )
            plan_result = (
                PlannerGenerateResult.model_validate(
                    _json_load(row["novel_plan_result_json"], {})
                )
                if row["novel_plan_result_json"]
                else None
            )
            cls._insert_candidate_revision(
                conn,
                row,
                story_bible_result=story_result,
                novel_plan_result=plan_result,
                coverage=coverage,
                kind="legacy_baseline",
                changed_paths=["story_bible"]
                + (["novel_plan", "coverage"] if plan_result else []),
            )
            conn.execute(
                """
                UPDATE blueprint_runs
                SET candidate_revision = 1
                WHERE run_id = ?
                """,
                (row["run_id"],),
            )

    @staticmethod
    def _assert_revision(row: sqlite3.Row, expected_revision: int) -> None:
        actual = int(row["revision"])
        if expected_revision != actual:
            raise BlueprintRunConflictError(
                "Blueprint Run revision conflict: "
                f"expected={expected_revision}, actual={actual}"
            )

    @staticmethod
    def _row(
        conn: sqlite3.Connection,
        novel_id: str,
        run_id: str,
        user_id: str,
    ) -> sqlite3.Row:
        row = conn.execute(
            """
            SELECT * FROM blueprint_runs
            WHERE run_id = ? AND novel_id = ? AND user_id = ?
            """,
            (run_id, novel_id, user_id),
        ).fetchone()
        if row is None:
            raise BlueprintRunNotFoundError(run_id)
        return row

    @staticmethod
    def _insert_event(
        conn: sqlite3.Connection,
        run_id: str,
        event_type: str,
        *,
        payload: dict[str, Any] | None = None,
    ) -> None:
        sequence_no = int(
            conn.execute(
                """
                SELECT COALESCE(MAX(sequence_no), 0) + 1
                FROM blueprint_run_events
                WHERE run_id = ?
                """,
                (run_id,),
            ).fetchone()[0]
        )
        conn.execute(
            """
            INSERT INTO blueprint_run_events (
                event_id,
                run_id,
                sequence_no,
                event_type,
                payload_json,
                created_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                str(uuid.uuid4()),
                run_id,
                sequence_no,
                event_type,
                _json_dump(payload or {}),
                _utc_now(),
            ),
        )

    @staticmethod
    def _events(
        conn: sqlite3.Connection,
        run_id: str,
    ) -> list[BlueprintRunEvent]:
        rows = conn.execute(
            """
            SELECT * FROM blueprint_run_events
            WHERE run_id = ?
            ORDER BY sequence_no ASC
            """,
            (run_id,),
        ).fetchall()
        return [
            BlueprintRunEvent(
                event_id=row["event_id"],
                run_id=row["run_id"],
                sequence_no=int(row["sequence_no"]),
                event_type=row["event_type"],
                payload=_json_load(row["payload_json"], {}),
                created_at=row["created_at"],
            )
            for row in rows
        ]

    @staticmethod
    def _candidate_snapshot_digest(
        story_bible_result: StoryBibleGenerateResult,
        novel_plan_result: PlannerGenerateResult | None,
        coverage: BlueprintCoverageReport | None,
    ) -> str:
        candidate_content = {
            "story_bible": story_bible_result.candidate,
            "novel_plan": (
                novel_plan_result.candidate
                if novel_plan_result is not None
                else None
            ),
            "coverage": coverage,
        }
        return hashlib.sha256(
            _json_dump(candidate_content).encode("utf-8")
        ).hexdigest()

    @classmethod
    def _insert_candidate_revision(
        cls,
        conn: sqlite3.Connection,
        run_row: sqlite3.Row,
        *,
        story_bible_result: StoryBibleGenerateResult,
        novel_plan_result: PlannerGenerateResult | None,
        coverage: BlueprintCoverageReport | None,
        kind: BlueprintCandidateRevisionKind,
        changed_paths: list[str],
        edit_summary: str = "",
        restored_from_candidate_revision: int | None = None,
        created_at: str | None = None,
    ) -> int:
        if (novel_plan_result is None) != (coverage is None):
            raise ValueError(
                "Candidate revision Novel Plan and coverage must coexist."
            )
        parent = int(run_row["candidate_revision"] or 0)
        candidate_revision = parent + 1
        conn.execute(
            """
            INSERT INTO blueprint_candidate_revisions (
                run_id,
                candidate_revision,
                parent_candidate_revision,
                kind,
                restored_from_candidate_revision,
                edit_summary,
                changed_paths_json,
                story_bible_result_json,
                novel_plan_result_json,
                coverage_json,
                snapshot_digest,
                created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_row["run_id"],
                candidate_revision,
                parent or None,
                kind,
                restored_from_candidate_revision,
                edit_summary.strip(),
                _json_dump(list(dict.fromkeys(changed_paths))),
                _json_dump(story_bible_result),
                (
                    _json_dump(novel_plan_result)
                    if novel_plan_result is not None
                    else None
                ),
                _json_dump(coverage) if coverage is not None else None,
                cls._candidate_snapshot_digest(
                    story_bible_result,
                    novel_plan_result,
                    coverage,
                ),
                created_at or _utc_now(),
            ),
        )
        return candidate_revision

    @staticmethod
    def _candidate_revision_from_row(
        row: sqlite3.Row,
        *,
        include_snapshot: bool,
    ) -> BlueprintCandidateRevision | BlueprintCandidateRevisionSummary:
        story_result = StoryBibleGenerateResult.model_validate(
            _json_load(row["story_bible_result_json"], {})
        )
        plan_result = (
            PlannerGenerateResult.model_validate(
                _json_load(row["novel_plan_result_json"], {})
            )
            if row["novel_plan_result_json"]
            else None
        )
        coverage = (
            BlueprintCoverageReport.model_validate(
                _json_load(row["coverage_json"], {})
            )
            if row["coverage_json"]
            else None
        )
        values: dict[str, Any] = {
            "run_id": row["run_id"],
            "candidate_revision": int(row["candidate_revision"]),
            "parent_candidate_revision": (
                int(row["parent_candidate_revision"])
                if row["parent_candidate_revision"] is not None
                else None
            ),
            "kind": row["kind"],
            "restored_from_candidate_revision": (
                int(row["restored_from_candidate_revision"])
                if row["restored_from_candidate_revision"] is not None
                else None
            ),
            "edit_summary": row["edit_summary"],
            "changed_paths": _json_load(row["changed_paths_json"], []),
            "snapshot_digest": row["snapshot_digest"],
            "is_complete": plan_result is not None,
            "created_at": row["created_at"],
        }
        if include_snapshot:
            values["snapshot"] = BlueprintCandidateRevisionSnapshot(
                story_bible_result=story_result,
                novel_plan_result=plan_result,
                coverage=coverage,
            )
            return BlueprintCandidateRevision.model_validate(values)
        return BlueprintCandidateRevisionSummary.model_validate(values)

    @staticmethod
    def _full_book_compilation_from_row(
        row: sqlite3.Row,
        *,
        current_candidate_revision: int,
    ) -> BlueprintFullBookCompilationArtifact:
        source_candidate_revision = int(
            row["source_candidate_revision"]
        )
        return BlueprintFullBookCompilationArtifact(
            run_id=row["run_id"],
            compilation_revision=int(row["compilation_revision"]),
            source_candidate_revision=source_candidate_revision,
            compilation=BlueprintFullBookCompilation.model_validate(
                _json_load(row["compilation_json"], {})
            ),
            snapshot_digest=row["snapshot_digest"],
            is_stale=(
                source_candidate_revision != current_candidate_revision
            ),
            created_at=row["created_at"],
        )

    @staticmethod
    def _arc_candidate_from_row(
        row: sqlite3.Row,
        *,
        current_compilation_revision: int,
        current_candidate_revision: int,
    ) -> BlueprintArcCandidateItem:
        result = (
            PlannerGenerateResult.model_validate(
                _json_load(row["result_json"], {})
            )
            if row["result_json"]
            else None
        )
        return BlueprintArcCandidateItem(
            run_id=row["run_id"],
            compilation_revision=int(row["compilation_revision"]),
            source_candidate_revision=int(
                row["source_candidate_revision"]
            ),
            volume_number=int(row["volume_number"]),
            arc_number=int(row["arc_number"]),
            candidate_revision=int(row["candidate_revision"]),
            target_chapter_start=int(row["target_chapter_start"]),
            target_chapter_end=int(row["target_chapter_end"]),
            status=row["status"],
            result=result,
            snapshot_digest=row["snapshot_digest"],
            restored_from_candidate_revision=(
                int(row["restored_from_candidate_revision"])
                if row["restored_from_candidate_revision"] is not None
                else None
            ),
            edit_summary=row["edit_summary"],
            error=row["error"],
            is_stale=(
                int(row["compilation_revision"])
                != current_compilation_revision
                or int(row["source_candidate_revision"])
                != current_candidate_revision
            ),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    @staticmethod
    def _chapter_candidate_from_row(
        row: sqlite3.Row,
        *,
        current_compilation_revision: int,
        current_candidate_revision: int,
        current_arc_revisions: dict[tuple[int, int], int],
    ) -> BlueprintChapterCandidateItem:
        result = (
            PlannerGenerateResult.model_validate(
                _json_load(row["result_json"], {})
            )
            if row["result_json"]
            else None
        )
        coordinate = (
            int(row["volume_number"]),
            int(row["arc_number"]),
        )
        return BlueprintChapterCandidateItem(
            run_id=row["run_id"],
            compilation_revision=int(row["compilation_revision"]),
            source_candidate_revision=int(
                row["source_candidate_revision"]
            ),
            volume_number=coordinate[0],
            arc_number=coordinate[1],
            arc_candidate_revision=int(
                row["arc_candidate_revision"]
            ),
            candidate_arc_id=row["candidate_arc_id"],
            chapter_number=int(row["chapter_number"]),
            candidate_revision=int(row["candidate_revision"]),
            target_word_count=int(row["target_word_count"]),
            story_stage=row["story_stage"],
            rhythm=row["rhythm"],
            status=row["status"],
            result=result,
            snapshot_digest=row["snapshot_digest"],
            restored_from_candidate_revision=(
                int(row["restored_from_candidate_revision"])
                if row["restored_from_candidate_revision"] is not None
                else None
            ),
            edit_summary=row["edit_summary"],
            error=row["error"],
            is_stale=(
                int(row["compilation_revision"])
                != current_compilation_revision
                or int(row["source_candidate_revision"])
                != current_candidate_revision
                or current_arc_revisions.get(coordinate)
                != int(row["arc_candidate_revision"])
            ),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    @classmethod
    def _run_from_row(
        cls,
        conn: sqlite3.Connection,
        row: sqlite3.Row,
    ) -> BlueprintRun:
        story_bible_result = (
            StoryBibleGenerateResult.model_validate(
                _json_load(row["story_bible_result_json"], {})
            )
            if row["story_bible_result_json"]
            else None
        )
        novel_plan_result = (
            PlannerGenerateResult.model_validate(
                _json_load(row["novel_plan_result_json"], {})
            )
            if row["novel_plan_result_json"]
            else None
        )
        coverage = (
            BlueprintCoverageReport.model_validate(
                _json_load(row["coverage_json"], {})
            )
            if row["coverage_json"]
            else None
        )
        candidate = None
        if (
            story_bible_result is not None
            and novel_plan_result is not None
            and coverage is not None
        ):
            candidate = {
                "story_bible": story_bible_result.candidate,
                "novel_plan": novel_plan_result.candidate,
                "coverage": coverage,
            }

        candidate_revision = int(row["candidate_revision"] or 0)
        compilation_revision = int(
            row["full_book_compilation_revision"] or 0
        )
        compilation_artifact = None
        if compilation_revision:
            compilation_row = conn.execute(
                """
                SELECT * FROM blueprint_full_book_compilations
                WHERE run_id = ? AND compilation_revision = ?
                """,
                (row["run_id"], compilation_revision),
            ).fetchone()
            if compilation_row is not None:
                compilation_artifact = cls._full_book_compilation_from_row(
                    compilation_row,
                    current_candidate_revision=candidate_revision,
                )

        return BlueprintRun(
            run_id=row["run_id"],
            novel_id=row["novel_id"],
            user_id=row["user_id"],
            status=row["status"],
            revision=int(row["revision"]),
            candidate_revision=candidate_revision,
            full_book_compilation_revision=compilation_revision,
            source_revisions=BlueprintSourceRevisions(
                project_revision=int(row["source_project_revision"]),
                story_bible_revision=int(
                    row["source_story_bible_revision"]
                ),
                novel_plan_revision=int(row["source_novel_plan_revision"]),
            ),
            book_brief=BookBrief.model_validate(
                _json_load(row["book_brief_json"], {})
            ),
            request=BlueprintGenerateRequest.model_validate(
                _json_load(row["request_json"], {})
            ),
            story_bible_result=story_bible_result,
            novel_plan_result=novel_plan_result,
            candidate=candidate,
            coverage=coverage,
            full_book_compilation_artifact=compilation_artifact,
            authoritative_persisted=(
                row["accepted_story_bible_revision"] is not None
                or row["accepted_novel_plan_revision"] is not None
            ),
            acceptance_complete=(
                row["accepted_story_bible_revision"] is not None
                and row["accepted_novel_plan_revision"] is not None
            ),
            full_book_acceptance_complete=bool(
                row["full_book_acceptance_complete"]
            ),
            accepted_story_arc_count=int(
                row["accepted_story_arc_count"] or 0
            ),
            accepted_chapter_plan_count=int(
                row["accepted_chapter_plan_count"] or 0
            ),
            accepted_story_bible_revision=(
                int(row["accepted_story_bible_revision"])
                if row["accepted_story_bible_revision"] is not None
                else None
            ),
            accepted_novel_plan_revision=(
                int(row["accepted_novel_plan_revision"])
                if row["accepted_novel_plan_revision"] is not None
                else None
            ),
            accepted_at=row["accepted_at"],
            error=row["error"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            completed_at=row["completed_at"],
            events=cls._events(conn, row["run_id"]),
        )

    def save_full_book_compilation(
        self,
        novel_id: str,
        run_id: str,
        user_id: str,
        *,
        expected_revision: int,
        request: BlueprintFullBookCompilationRequest,
        compilation: BlueprintFullBookCompilation,
    ) -> BlueprintRun:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = self._row(conn, novel_id, run_id, user_id)
            self._assert_revision(row, expected_revision)
            if row["status"] != "ready":
                raise BlueprintRunConflictError(
                    "Blueprint Run status cannot save full-book "
                    f"compilation: {row['status']}"
                )
            if (
                row["accepted_story_bible_revision"] is not None
                or row["accepted_novel_plan_revision"] is not None
            ):
                raise BlueprintRunConflictError(
                    "Full-book candidate compilation must be saved before "
                    "authoritative acceptance starts."
                )
            candidate_revision = int(row["candidate_revision"] or 0)
            if (
                compilation.run_id != run_id
                or compilation.candidate_revision != candidate_revision
            ):
                raise BlueprintRunConflictError(
                    "Blueprint candidate changed during full-book "
                    "compilation."
                )

            compilation_revision = (
                int(row["full_book_compilation_revision"] or 0) + 1
            )
            compilation_json = _json_dump(compilation)
            digest = hashlib.sha256(
                compilation_json.encode("utf-8")
            ).hexdigest()
            now = _utc_now()
            conn.execute(
                """
                INSERT INTO blueprint_full_book_compilations (
                    run_id,
                    compilation_revision,
                    source_candidate_revision,
                    request_json,
                    compilation_json,
                    snapshot_digest,
                    created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    compilation_revision,
                    candidate_revision,
                    _json_dump(request),
                    compilation_json,
                    digest,
                    now,
                ),
            )
            conn.execute(
                """
                UPDATE blueprint_runs
                SET full_book_compilation_revision = ?,
                    revision = revision + 1,
                    updated_at = ?
                WHERE run_id = ?
                """,
                (compilation_revision, now, run_id),
            )
            self._insert_event(
                conn,
                run_id,
                "blueprint_full_book_compilation_saved",
                payload={
                    "compilation_revision": compilation_revision,
                    "source_candidate_revision": candidate_revision,
                    "compiler_version": compilation.compiler_version,
                    "chapter_count": compilation.chapter_count,
                    "volume_count": compilation.volume_count,
                    "arc_count": compilation.arc_count,
                },
            )
            updated = self._row(conn, novel_id, run_id, user_id)
            run = self._run_from_row(conn, updated)
            conn.commit()
        return run

    def list_arc_candidates(
        self,
        novel_id: str,
        run_id: str,
        user_id: str,
        *,
        compilation_revision: int | None = None,
    ) -> list[BlueprintArcCandidateItem]:
        with self._connect() as conn:
            run_row = self._row(conn, novel_id, run_id, user_id)
            current_compilation_revision = int(
                run_row["full_book_compilation_revision"] or 0
            )
            selected_compilation_revision = int(
                compilation_revision or current_compilation_revision
            )
            rows = conn.execute(
                """
                SELECT candidate.*
                FROM blueprint_arc_candidates AS candidate
                JOIN (
                    SELECT run_id, compilation_revision,
                           volume_number, arc_number,
                           MAX(candidate_revision) AS latest_revision
                    FROM blueprint_arc_candidates
                    WHERE run_id = ? AND compilation_revision = ?
                    GROUP BY run_id, compilation_revision,
                             volume_number, arc_number
                ) AS latest
                  ON latest.run_id = candidate.run_id
                 AND latest.compilation_revision =
                     candidate.compilation_revision
                 AND latest.volume_number = candidate.volume_number
                 AND latest.arc_number = candidate.arc_number
                 AND latest.latest_revision =
                     candidate.candidate_revision
                ORDER BY candidate.volume_number, candidate.arc_number
                """,
                (run_id, selected_compilation_revision),
            ).fetchall()
            return [
                self._arc_candidate_from_row(
                    row,
                    current_compilation_revision=(
                        current_compilation_revision
                    ),
                    current_candidate_revision=int(
                        run_row["candidate_revision"] or 0
                    ),
                )
                for row in rows
            ]

    def list_arc_candidate_history(
        self,
        novel_id: str,
        run_id: str,
        user_id: str,
        *,
        compilation_revision: int,
        volume_number: int,
        arc_number: int,
    ) -> list[BlueprintArcCandidateItem]:
        with self._connect() as conn:
            run_row = self._row(conn, novel_id, run_id, user_id)
            rows = conn.execute(
                """
                SELECT * FROM blueprint_arc_candidates
                WHERE run_id = ? AND compilation_revision = ?
                  AND volume_number = ? AND arc_number = ?
                ORDER BY candidate_revision DESC
                """,
                (
                    run_id,
                    int(compilation_revision),
                    int(volume_number),
                    int(arc_number),
                ),
            ).fetchall()
            return [
                self._arc_candidate_from_row(
                    row,
                    current_compilation_revision=int(
                        run_row["full_book_compilation_revision"] or 0
                    ),
                    current_candidate_revision=int(
                        run_row["candidate_revision"] or 0
                    ),
                )
                for row in rows
            ]

    def restore_arc_candidate_revision(
        self,
        novel_id: str,
        run_id: str,
        user_id: str,
        *,
        expected_revision: int,
        compilation_revision: int,
        volume_number: int,
        arc_number: int,
        candidate_revision: int,
        edit_summary: str,
    ) -> tuple[BlueprintRun, BlueprintArcCandidateItem, int]:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            run_row = self._row(conn, novel_id, run_id, user_id)
            self._assert_revision(run_row, expected_revision)
            if run_row["status"] != "ready":
                raise BlueprintRunConflictError(
                    "Blueprint Run status cannot restore Arc candidate: "
                    f"{run_row['status']}"
                )
            if (
                run_row["accepted_story_bible_revision"] is not None
                or run_row["accepted_novel_plan_revision"] is not None
            ):
                raise BlueprintRunConflictError(
                    "Arc candidate cannot be restored after authoritative "
                    "acceptance has started."
                )
            if int(run_row["full_book_compilation_revision"] or 0) != int(
                compilation_revision
            ):
                raise BlueprintRunConflictError(
                    "Only the current full-book compilation can be restored."
                )
            target = conn.execute(
                """
                SELECT * FROM blueprint_arc_candidates
                WHERE run_id = ? AND compilation_revision = ?
                  AND volume_number = ? AND arc_number = ?
                  AND candidate_revision = ?
                """,
                (
                    run_id,
                    compilation_revision,
                    volume_number,
                    arc_number,
                    candidate_revision,
                ),
            ).fetchone()
            if target is None:
                raise BlueprintRunNotFoundError(
                    f"{run_id}:arc:V{volume_number}:A{arc_number}:"
                    f"r{candidate_revision}"
                )
            if target["status"] != "ready" or not target["result_json"]:
                raise BlueprintRunConflictError(
                    "Only a ready Arc candidate revision can be restored."
                )
            latest = conn.execute(
                """
                SELECT * FROM blueprint_arc_candidates
                WHERE run_id = ? AND compilation_revision = ?
                  AND volume_number = ? AND arc_number = ?
                ORDER BY candidate_revision DESC LIMIT 1
                """,
                (
                    run_id,
                    compilation_revision,
                    volume_number,
                    arc_number,
                ),
            ).fetchone()
            assert latest is not None
            if int(latest["candidate_revision"]) == int(candidate_revision):
                raise BlueprintRunConflictError(
                    "Selected Arc candidate revision is already current."
                )
            new_revision = int(latest["candidate_revision"]) + 1
            now = _utc_now()
            operation_id = str(uuid.uuid4())
            conn.execute(
                """
                INSERT INTO blueprint_arc_candidates (
                    run_id, compilation_revision,
                    source_candidate_revision,
                    volume_number, arc_number, candidate_revision,
                    target_chapter_start, target_chapter_end,
                    status, operation_id, lease_expires_at,
                    result_json, snapshot_digest,
                    restored_from_candidate_revision, edit_summary,
                    error, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'ready', ?, ?, ?, ?,
                          ?, ?, NULL, ?, ?)
                """,
                (
                    run_id,
                    compilation_revision,
                    int(target["source_candidate_revision"]),
                    volume_number,
                    arc_number,
                    new_revision,
                    int(target["target_chapter_start"]),
                    int(target["target_chapter_end"]),
                    operation_id,
                    now,
                    target["result_json"],
                    target["snapshot_digest"],
                    candidate_revision,
                    str(edit_summary or "").strip(),
                    now,
                    now,
                ),
            )
            invalidated_chapter_count = int(
                conn.execute(
                    """
                    SELECT COUNT(*) AS count
                    FROM blueprint_chapter_candidates AS candidate
                    JOIN (
                        SELECT chapter_number,
                               MAX(candidate_revision) AS latest_revision
                        FROM blueprint_chapter_candidates
                        WHERE run_id = ? AND compilation_revision = ?
                          AND volume_number = ? AND arc_number = ?
                        GROUP BY chapter_number
                    ) AS latest
                      ON latest.chapter_number = candidate.chapter_number
                     AND latest.latest_revision =
                         candidate.candidate_revision
                    WHERE candidate.run_id = ?
                      AND candidate.compilation_revision = ?
                      AND candidate.volume_number = ?
                      AND candidate.arc_number = ?
                      AND candidate.status = 'ready'
                      AND candidate.arc_candidate_revision != ?
                    """,
                    (
                        run_id,
                        compilation_revision,
                        volume_number,
                        arc_number,
                        run_id,
                        compilation_revision,
                        volume_number,
                        arc_number,
                        new_revision,
                    ),
                ).fetchone()["count"]
            )
            conn.execute(
                """
                UPDATE blueprint_runs
                SET revision = revision + 1, error = NULL, updated_at = ?
                WHERE run_id = ?
                """,
                (now, run_id),
            )
            self._insert_event(
                conn,
                run_id,
                "blueprint_arc_candidate_restored",
                payload={
                    "compilation_revision": compilation_revision,
                    "volume_number": volume_number,
                    "arc_number": arc_number,
                    "candidate_revision": new_revision,
                    "restored_from_candidate_revision": candidate_revision,
                    "invalidated_chapter_count": invalidated_chapter_count,
                    "edit_summary": str(edit_summary or "").strip(),
                },
            )
            updated_row = self._row(conn, novel_id, run_id, user_id)
            restored_row = conn.execute(
                """
                SELECT * FROM blueprint_arc_candidates
                WHERE run_id = ? AND compilation_revision = ?
                  AND volume_number = ? AND arc_number = ?
                  AND candidate_revision = ?
                """,
                (
                    run_id,
                    compilation_revision,
                    volume_number,
                    arc_number,
                    new_revision,
                ),
            ).fetchone()
            run = self._run_from_row(conn, updated_row)
            item = self._arc_candidate_from_row(
                restored_row,
                current_compilation_revision=compilation_revision,
                current_candidate_revision=int(
                    updated_row["candidate_revision"] or 0
                ),
            )
            conn.commit()
        return run, item, invalidated_chapter_count

    def update_arc_candidate(
        self,
        novel_id: str,
        run_id: str,
        user_id: str,
        *,
        expected_revision: int,
        compilation_revision: int,
        volume_number: int,
        arc_number: int,
        result: PlannerGenerateResult,
        edit_summary: str,
    ) -> tuple[BlueprintRun, BlueprintArcCandidateItem, int]:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            run_row = self._row(conn, novel_id, run_id, user_id)
            self._assert_revision(run_row, expected_revision)
            if run_row["status"] != "ready":
                raise BlueprintRunConflictError(
                    "Blueprint Run status cannot edit Arc candidate: "
                    f"{run_row['status']}"
                )
            if (
                run_row["accepted_story_bible_revision"] is not None
                or run_row["accepted_novel_plan_revision"] is not None
            ):
                raise BlueprintRunConflictError(
                    "Arc candidate cannot be edited after authoritative "
                    "acceptance has started."
                )
            if int(run_row["full_book_compilation_revision"] or 0) != int(
                compilation_revision
            ):
                raise BlueprintRunConflictError(
                    "Only the current full-book compilation can be edited."
                )
            latest = conn.execute(
                """
                SELECT * FROM blueprint_arc_candidates
                WHERE run_id = ? AND compilation_revision = ?
                  AND volume_number = ? AND arc_number = ?
                ORDER BY candidate_revision DESC LIMIT 1
                """,
                (
                    run_id,
                    compilation_revision,
                    volume_number,
                    arc_number,
                ),
            ).fetchone()
            if latest is None or latest["status"] != "ready":
                raise BlueprintRunConflictError(
                    "Arc editing requires a current ready candidate."
                )
            result_json = _json_dump(result)
            digest = hashlib.sha256(result_json.encode("utf-8")).hexdigest()
            if digest == latest["snapshot_digest"]:
                raise BlueprintRunConflictError(
                    "Edited Arc candidate matches the current revision."
                )
            new_revision = int(latest["candidate_revision"]) + 1
            now = _utc_now()
            conn.execute(
                """
                INSERT INTO blueprint_arc_candidates (
                    run_id, compilation_revision,
                    source_candidate_revision,
                    volume_number, arc_number, candidate_revision,
                    target_chapter_start, target_chapter_end,
                    status, operation_id, lease_expires_at,
                    result_json, snapshot_digest,
                    restored_from_candidate_revision, edit_summary,
                    error, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'ready', ?, ?, ?, ?,
                          NULL, ?, NULL, ?, ?)
                """,
                (
                    run_id,
                    compilation_revision,
                    int(latest["source_candidate_revision"]),
                    volume_number,
                    arc_number,
                    new_revision,
                    int(latest["target_chapter_start"]),
                    int(latest["target_chapter_end"]),
                    str(uuid.uuid4()),
                    now,
                    result_json,
                    digest,
                    str(edit_summary or "").strip(),
                    now,
                    now,
                ),
            )
            invalidated_chapter_count = int(
                conn.execute(
                    """
                    SELECT COUNT(*) AS count
                    FROM blueprint_chapter_candidates AS candidate
                    JOIN (
                        SELECT chapter_number,
                               MAX(candidate_revision) AS latest_revision
                        FROM blueprint_chapter_candidates
                        WHERE run_id = ? AND compilation_revision = ?
                          AND volume_number = ? AND arc_number = ?
                        GROUP BY chapter_number
                    ) AS latest
                      ON latest.chapter_number = candidate.chapter_number
                     AND latest.latest_revision =
                         candidate.candidate_revision
                    WHERE candidate.run_id = ?
                      AND candidate.compilation_revision = ?
                      AND candidate.volume_number = ?
                      AND candidate.arc_number = ?
                      AND candidate.status = 'ready'
                      AND candidate.arc_candidate_revision != ?
                    """,
                    (
                        run_id,
                        compilation_revision,
                        volume_number,
                        arc_number,
                        run_id,
                        compilation_revision,
                        volume_number,
                        arc_number,
                        new_revision,
                    ),
                ).fetchone()["count"]
            )
            conn.execute(
                """
                UPDATE blueprint_runs
                SET revision = revision + 1, error = NULL, updated_at = ?
                WHERE run_id = ?
                """,
                (now, run_id),
            )
            self._insert_event(
                conn,
                run_id,
                "blueprint_arc_candidate_updated",
                payload={
                    "compilation_revision": compilation_revision,
                    "volume_number": volume_number,
                    "arc_number": arc_number,
                    "candidate_revision": new_revision,
                    "parent_candidate_revision": int(
                        latest["candidate_revision"]
                    ),
                    "invalidated_chapter_count": invalidated_chapter_count,
                    "edit_summary": str(edit_summary or "").strip(),
                },
            )
            updated_row = self._row(conn, novel_id, run_id, user_id)
            restored_row = conn.execute(
                """
                SELECT * FROM blueprint_arc_candidates
                WHERE run_id = ? AND compilation_revision = ?
                  AND volume_number = ? AND arc_number = ?
                  AND candidate_revision = ?
                """,
                (
                    run_id,
                    compilation_revision,
                    volume_number,
                    arc_number,
                    new_revision,
                ),
            ).fetchone()
            run = self._run_from_row(conn, updated_row)
            item = self._arc_candidate_from_row(
                restored_row,
                current_compilation_revision=compilation_revision,
                current_candidate_revision=int(
                    updated_row["candidate_revision"] or 0
                ),
            )
            conn.commit()
        return run, item, invalidated_chapter_count

    def claim_arc_candidate_batch(
        self,
        novel_id: str,
        run_id: str,
        user_id: str,
        *,
        expected_revision: int,
        compilation_revision: int,
        source_candidate_revision: int,
        allocations: list[BlueprintArcAllocation],
        max_items: int,
        retry_failed: bool,
        lease_seconds: int,
    ) -> tuple[BlueprintRun, str | None, list[BlueprintArcCandidateItem]]:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = self._row(conn, novel_id, run_id, user_id)
            self._assert_revision(row, expected_revision)
            now = _utc_now()
            status = row["status"]
            if status == "building_arc_candidates":
                if (row["lease_expires_at"] or "") > now:
                    raise BlueprintRunConflictError(
                        "Blueprint Arc candidate batch is already running."
                    )
                conn.execute(
                    """
                    UPDATE blueprint_arc_candidates
                    SET status = 'failed',
                        error = 'Arc candidate generation lease expired.',
                        updated_at = ?
                    WHERE run_id = ? AND operation_id = ?
                      AND status = 'generating'
                    """,
                    (now, run_id, row["operation_id"]),
                )
            if status == "building_chapter_candidates":
                now = _utc_now()
                if (row["lease_expires_at"] or "") > now:
                    raise BlueprintRunConflictError(
                        "Active Chapter candidate batch cannot be cancelled "
                        "until its lease expires."
                    )
                conn.execute(
                    """
                    UPDATE blueprint_chapter_candidates
                    SET status = 'failed',
                        error = 'Chapter batch cancelled after lease expiry.',
                        updated_at = ?
                    WHERE run_id = ? AND operation_id = ?
                      AND status = 'generating'
                    """,
                    (now, run_id, row["operation_id"]),
                )
            elif status != "ready":
                raise BlueprintRunConflictError(
                    "Blueprint Run status cannot generate Arc candidates: "
                    f"{status}"
                )
            if (
                int(row["full_book_compilation_revision"] or 0)
                != compilation_revision
                or int(row["candidate_revision"] or 0)
                != source_candidate_revision
            ):
                raise BlueprintRunConflictError(
                    "Blueprint compilation changed before Arc batch claim."
                )
            if (
                row["accepted_story_bible_revision"] is not None
                or row["accepted_novel_plan_revision"] is not None
            ):
                raise BlueprintRunConflictError(
                    "Arc candidates must be generated before authoritative "
                    "acceptance starts."
                )

            operation_id = str(uuid.uuid4())
            lease_expires_at = (
                datetime.now(timezone.utc)
                + timedelta(seconds=max(int(lease_seconds), 30))
            ).isoformat()
            selected_rows: list[sqlite3.Row] = []
            for allocation in allocations:
                latest = conn.execute(
                    """
                    SELECT * FROM blueprint_arc_candidates
                    WHERE run_id = ? AND compilation_revision = ?
                      AND volume_number = ? AND arc_number = ?
                    ORDER BY candidate_revision DESC
                    LIMIT 1
                    """,
                    (
                        run_id,
                        compilation_revision,
                        allocation.volume_number,
                        allocation.arc_number,
                    ),
                ).fetchone()
                if latest is not None and latest["status"] == "ready":
                    continue
                if (
                    latest is not None
                    and latest["status"] == "failed"
                    and not retry_failed
                ):
                    continue
                if (
                    latest is not None
                    and latest["status"] == "generating"
                    and (latest["lease_expires_at"] or "") > now
                ):
                    continue
                candidate_revision = (
                    int(latest["candidate_revision"]) + 1
                    if latest is not None
                    else 1
                )
                conn.execute(
                    """
                    INSERT INTO blueprint_arc_candidates (
                        run_id, compilation_revision,
                        source_candidate_revision,
                        volume_number, arc_number, candidate_revision,
                        target_chapter_start, target_chapter_end,
                        status, operation_id, lease_expires_at,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'generating',
                              ?, ?, ?, ?)
                    """,
                    (
                        run_id,
                        compilation_revision,
                        source_candidate_revision,
                        allocation.volume_number,
                        allocation.arc_number,
                        candidate_revision,
                        allocation.target_chapter_start,
                        allocation.target_chapter_end,
                        operation_id,
                        lease_expires_at,
                        now,
                        now,
                    ),
                )
                selected_rows.append(
                    conn.execute(
                        """
                        SELECT * FROM blueprint_arc_candidates
                        WHERE run_id = ? AND compilation_revision = ?
                          AND volume_number = ? AND arc_number = ?
                          AND candidate_revision = ?
                        """,
                        (
                            run_id,
                            compilation_revision,
                            allocation.volume_number,
                            allocation.arc_number,
                            candidate_revision,
                        ),
                    ).fetchone()
                )
                if len(selected_rows) >= max_items:
                    break

            if not selected_rows:
                if status == "building_arc_candidates":
                    conn.execute(
                        """
                        UPDATE blueprint_runs
                        SET status = 'ready', operation_id = NULL,
                            lease_expires_at = NULL,
                            revision = revision + 1, updated_at = ?
                        WHERE run_id = ?
                        """,
                        (now, run_id),
                    )
                updated = self._row(conn, novel_id, run_id, user_id)
                run = self._run_from_row(conn, updated)
                conn.commit()
                return run, None, []

            conn.execute(
                """
                UPDATE blueprint_runs
                SET status = 'building_arc_candidates',
                    operation_id = ?, lease_expires_at = ?,
                    revision = revision + 1, updated_at = ?
                WHERE run_id = ?
                """,
                (operation_id, lease_expires_at, now, run_id),
            )
            self._insert_event(
                conn,
                run_id,
                "blueprint_arc_batch_started",
                payload={
                    "compilation_revision": compilation_revision,
                    "source_candidate_revision": source_candidate_revision,
                    "claimed_count": len(selected_rows),
                    "coordinates": [
                        {
                            "volume_number": int(item["volume_number"]),
                            "arc_number": int(item["arc_number"]),
                            "candidate_revision": int(
                                item["candidate_revision"]
                            ),
                        }
                        for item in selected_rows
                    ],
                },
            )
            updated = self._row(conn, novel_id, run_id, user_id)
            run = self._run_from_row(conn, updated)
            items = [
                self._arc_candidate_from_row(
                    item,
                    current_compilation_revision=compilation_revision,
                    current_candidate_revision=source_candidate_revision,
                )
                for item in selected_rows
            ]
            conn.commit()
        return run, operation_id, items

    @staticmethod
    def _commit_candidate(conn: sqlite3.Connection) -> None:
        """Give an already validated candidate one more commit on a busy journal."""
        try:
            conn.commit()
        except sqlite3.OperationalError as exc:
            # A reader can outlast the busy timeout at COMMIT. SQLite keeps
            # this transaction open on SQLITE_BUSY, including its lease check,
            # result digest and one completion event. Never replay the writes.
            if getattr(exc, "sqlite_errorcode", None) != sqlite3.SQLITE_BUSY or not conn.in_transaction:
                raise
            conn.commit()

    def complete_arc_candidate(
        self,
        novel_id: str,
        run_id: str,
        user_id: str,
        *,
        operation_id: str,
        item: BlueprintArcCandidateItem,
        result: PlannerGenerateResult,
    ) -> None:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            self._row(conn, novel_id, run_id, user_id)
            row = conn.execute(
                """
                SELECT * FROM blueprint_arc_candidates
                WHERE run_id = ? AND compilation_revision = ?
                  AND volume_number = ? AND arc_number = ?
                  AND candidate_revision = ?
                """,
                (
                    run_id,
                    item.compilation_revision,
                    item.volume_number,
                    item.arc_number,
                    item.candidate_revision,
                ),
            ).fetchone()
            if (
                row is None
                or row["status"] != "generating"
                or row["operation_id"] != operation_id
            ):
                raise BlueprintRunConflictError(
                    "Arc candidate generation lease was replaced."
                )
            result_json = _json_dump(result)
            digest = hashlib.sha256(
                result_json.encode("utf-8")
            ).hexdigest()
            now = _utc_now()
            conn.execute(
                """
                UPDATE blueprint_arc_candidates
                SET status = 'ready', result_json = ?,
                    snapshot_digest = ?, error = NULL, updated_at = ?
                WHERE run_id = ? AND compilation_revision = ?
                  AND volume_number = ? AND arc_number = ?
                  AND candidate_revision = ?
                """,
                (
                    result_json,
                    digest,
                    now,
                    run_id,
                    item.compilation_revision,
                    item.volume_number,
                    item.arc_number,
                    item.candidate_revision,
                ),
            )
            self._insert_event(
                conn,
                run_id,
                "blueprint_arc_candidate_completed",
                payload={
                    "compilation_revision": item.compilation_revision,
                    "volume_number": item.volume_number,
                    "arc_number": item.arc_number,
                    "candidate_revision": item.candidate_revision,
                },
            )
            self._commit_candidate(conn)

    def fail_arc_candidate(
        self,
        novel_id: str,
        run_id: str,
        user_id: str,
        *,
        operation_id: str,
        item: BlueprintArcCandidateItem,
        error: str,
    ) -> None:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            self._row(conn, novel_id, run_id, user_id)
            now = _utc_now()
            message = str(error or "Arc candidate generation failed")[:4000]
            cursor = conn.execute(
                """
                UPDATE blueprint_arc_candidates
                SET status = 'failed', error = ?, updated_at = ?
                WHERE run_id = ? AND compilation_revision = ?
                  AND volume_number = ? AND arc_number = ?
                  AND candidate_revision = ?
                  AND operation_id = ? AND status = 'generating'
                """,
                (
                    message,
                    now,
                    run_id,
                    item.compilation_revision,
                    item.volume_number,
                    item.arc_number,
                    item.candidate_revision,
                    operation_id,
                ),
            )
            if cursor.rowcount != 1:
                raise BlueprintRunConflictError(
                    "Arc candidate generation lease was replaced."
                )
            self._insert_event(
                conn,
                run_id,
                "blueprint_arc_candidate_failed",
                payload={
                    "compilation_revision": item.compilation_revision,
                    "volume_number": item.volume_number,
                    "arc_number": item.arc_number,
                    "candidate_revision": item.candidate_revision,
                    "error": message,
                },
            )
            conn.commit()

    def finalize_arc_candidate_batch(
        self,
        novel_id: str,
        run_id: str,
        user_id: str,
        *,
        operation_id: str,
        compilation_revision: int,
    ) -> BlueprintRun:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = self._row(conn, novel_id, run_id, user_id)
            if (
                row["status"] != "building_arc_candidates"
                or row["operation_id"] != operation_id
            ):
                raise BlueprintRunConflictError(
                    "Blueprint Arc batch lease was replaced."
                )
            counts = {
                item["status"]: int(item["count"])
                for item in conn.execute(
                    """
                    SELECT status, COUNT(*) AS count
                    FROM blueprint_arc_candidates
                    WHERE run_id = ? AND compilation_revision = ?
                      AND operation_id = ?
                    GROUP BY status
                    """,
                    (run_id, compilation_revision, operation_id),
                ).fetchall()
            }
            if counts.get("generating"):
                raise BlueprintRunConflictError(
                    "Blueprint Arc batch still has generating items."
                )
            now = _utc_now()
            conn.execute(
                """
                UPDATE blueprint_runs
                SET status = 'ready', operation_id = NULL,
                    lease_expires_at = NULL,
                    revision = revision + 1, updated_at = ?
                WHERE run_id = ?
                """,
                (now, run_id),
            )
            self._insert_event(
                conn,
                run_id,
                "blueprint_arc_batch_completed",
                payload={
                    "compilation_revision": compilation_revision,
                    "ready_count": counts.get("ready", 0),
                    "failed_count": counts.get("failed", 0),
                },
            )
            updated = self._row(conn, novel_id, run_id, user_id)
            run = self._run_from_row(conn, updated)
            conn.commit()
        return run

    @staticmethod
    def _current_arc_candidate_revisions(
        conn: sqlite3.Connection,
        run_id: str,
        compilation_revision: int,
    ) -> dict[tuple[int, int], int]:
        rows = conn.execute(
            """
            SELECT candidate.volume_number, candidate.arc_number,
                   candidate.candidate_revision, candidate.status
            FROM blueprint_arc_candidates AS candidate
            JOIN (
                SELECT volume_number, arc_number,
                       MAX(candidate_revision) AS latest_revision
                FROM blueprint_arc_candidates
                WHERE run_id = ? AND compilation_revision = ?
                GROUP BY volume_number, arc_number
            ) AS latest
              ON latest.volume_number = candidate.volume_number
             AND latest.arc_number = candidate.arc_number
             AND latest.latest_revision = candidate.candidate_revision
            WHERE candidate.run_id = ?
              AND candidate.compilation_revision = ?
            """,
            (
                run_id,
                compilation_revision,
                run_id,
                compilation_revision,
            ),
        ).fetchall()
        return {
            (int(row["volume_number"]), int(row["arc_number"])): int(
                row["candidate_revision"]
            )
            for row in rows
            if row["status"] == "ready"
        }

    def list_chapter_candidates(
        self,
        novel_id: str,
        run_id: str,
        user_id: str,
        *,
        compilation_revision: int | None = None,
    ) -> list[BlueprintChapterCandidateItem]:
        with self._connect() as conn:
            run_row = self._row(conn, novel_id, run_id, user_id)
            current_compilation_revision = int(
                run_row["full_book_compilation_revision"] or 0
            )
            selected_compilation_revision = int(
                compilation_revision or current_compilation_revision
            )
            current_arc_revisions = self._current_arc_candidate_revisions(
                conn,
                run_id,
                current_compilation_revision,
            )
            rows = conn.execute(
                """
                SELECT candidate.*
                FROM blueprint_chapter_candidates AS candidate
                JOIN (
                    SELECT run_id, compilation_revision, chapter_number,
                           MAX(candidate_revision) AS latest_revision
                    FROM blueprint_chapter_candidates
                    WHERE run_id = ? AND compilation_revision = ?
                    GROUP BY run_id, compilation_revision, chapter_number
                ) AS latest
                  ON latest.run_id = candidate.run_id
                 AND latest.compilation_revision =
                     candidate.compilation_revision
                 AND latest.chapter_number = candidate.chapter_number
                 AND latest.latest_revision =
                     candidate.candidate_revision
                ORDER BY candidate.chapter_number
                """,
                (run_id, selected_compilation_revision),
            ).fetchall()
            return [
                self._chapter_candidate_from_row(
                    row,
                    current_compilation_revision=(
                        current_compilation_revision
                    ),
                    current_candidate_revision=int(
                        run_row["candidate_revision"] or 0
                    ),
                    current_arc_revisions=current_arc_revisions,
                )
                for row in rows
            ]

    def list_chapter_candidate_history(
        self,
        novel_id: str,
        run_id: str,
        user_id: str,
        *,
        compilation_revision: int,
        chapter_number: int,
    ) -> list[BlueprintChapterCandidateItem]:
        with self._connect() as conn:
            run_row = self._row(conn, novel_id, run_id, user_id)
            current_compilation_revision = int(
                run_row["full_book_compilation_revision"] or 0
            )
            current_arc_revisions = self._current_arc_candidate_revisions(
                conn,
                run_id,
                current_compilation_revision,
            )
            rows = conn.execute(
                """
                SELECT * FROM blueprint_chapter_candidates
                WHERE run_id = ? AND compilation_revision = ?
                  AND chapter_number = ?
                ORDER BY candidate_revision DESC
                """,
                (run_id, int(compilation_revision), int(chapter_number)),
            ).fetchall()
            return [
                self._chapter_candidate_from_row(
                    row,
                    current_compilation_revision=(
                        current_compilation_revision
                    ),
                    current_candidate_revision=int(
                        run_row["candidate_revision"] or 0
                    ),
                    current_arc_revisions=current_arc_revisions,
                )
                for row in rows
            ]

    def restore_chapter_candidate_revision(
        self,
        novel_id: str,
        run_id: str,
        user_id: str,
        *,
        expected_revision: int,
        compilation_revision: int,
        chapter_number: int,
        candidate_revision: int,
        edit_summary: str,
    ) -> tuple[BlueprintRun, BlueprintChapterCandidateItem]:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            run_row = self._row(conn, novel_id, run_id, user_id)
            self._assert_revision(run_row, expected_revision)
            if run_row["status"] != "ready":
                raise BlueprintRunConflictError(
                    "Blueprint Run status cannot restore Chapter candidate: "
                    f"{run_row['status']}"
                )
            if (
                run_row["accepted_story_bible_revision"] is not None
                or run_row["accepted_novel_plan_revision"] is not None
            ):
                raise BlueprintRunConflictError(
                    "Chapter candidate cannot be restored after "
                    "authoritative acceptance has started."
                )
            if int(run_row["full_book_compilation_revision"] or 0) != int(
                compilation_revision
            ):
                raise BlueprintRunConflictError(
                    "Only the current full-book compilation can be restored."
                )
            target = conn.execute(
                """
                SELECT * FROM blueprint_chapter_candidates
                WHERE run_id = ? AND compilation_revision = ?
                  AND chapter_number = ? AND candidate_revision = ?
                """,
                (
                    run_id,
                    compilation_revision,
                    chapter_number,
                    candidate_revision,
                ),
            ).fetchone()
            if target is None:
                raise BlueprintRunNotFoundError(
                    f"{run_id}:chapter:{chapter_number}:"
                    f"r{candidate_revision}"
                )
            if target["status"] != "ready" or not target["result_json"]:
                raise BlueprintRunConflictError(
                    "Only a ready Chapter candidate revision can be restored."
                )
            current_arc_revisions = self._current_arc_candidate_revisions(
                conn,
                run_id,
                compilation_revision,
            )
            coordinate = (
                int(target["volume_number"]),
                int(target["arc_number"]),
            )
            if current_arc_revisions.get(coordinate) != int(
                target["arc_candidate_revision"]
            ):
                raise BlueprintRunConflictError(
                    "Chapter revision is bound to an outdated Arc candidate; "
                    "regenerate the Chapter instead of restoring it."
                )
            latest = conn.execute(
                """
                SELECT * FROM blueprint_chapter_candidates
                WHERE run_id = ? AND compilation_revision = ?
                  AND chapter_number = ?
                ORDER BY candidate_revision DESC LIMIT 1
                """,
                (run_id, compilation_revision, chapter_number),
            ).fetchone()
            assert latest is not None
            if int(latest["candidate_revision"]) == int(candidate_revision):
                raise BlueprintRunConflictError(
                    "Selected Chapter candidate revision is already current."
                )
            new_revision = int(latest["candidate_revision"]) + 1
            now = _utc_now()
            operation_id = str(uuid.uuid4())
            conn.execute(
                """
                INSERT INTO blueprint_chapter_candidates (
                    run_id, compilation_revision,
                    source_candidate_revision,
                    volume_number, arc_number,
                    arc_candidate_revision, candidate_arc_id,
                    chapter_number, candidate_revision,
                    target_word_count, story_stage, rhythm,
                    status, operation_id, lease_expires_at,
                    result_json, snapshot_digest,
                    restored_from_candidate_revision, edit_summary,
                    error, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'ready',
                          ?, ?, ?, ?, ?, ?, NULL, ?, ?)
                """,
                (
                    run_id,
                    compilation_revision,
                    int(target["source_candidate_revision"]),
                    coordinate[0],
                    coordinate[1],
                    int(target["arc_candidate_revision"]),
                    target["candidate_arc_id"],
                    chapter_number,
                    new_revision,
                    int(target["target_word_count"]),
                    target["story_stage"],
                    target["rhythm"],
                    operation_id,
                    now,
                    target["result_json"],
                    target["snapshot_digest"],
                    candidate_revision,
                    str(edit_summary or "").strip(),
                    now,
                    now,
                ),
            )
            conn.execute(
                """
                UPDATE blueprint_runs
                SET revision = revision + 1, error = NULL, updated_at = ?
                WHERE run_id = ?
                """,
                (now, run_id),
            )
            self._insert_event(
                conn,
                run_id,
                "blueprint_chapter_candidate_restored",
                payload={
                    "compilation_revision": compilation_revision,
                    "chapter_number": chapter_number,
                    "candidate_revision": new_revision,
                    "restored_from_candidate_revision": candidate_revision,
                    "edit_summary": str(edit_summary or "").strip(),
                },
            )
            updated_row = self._row(conn, novel_id, run_id, user_id)
            restored_row = conn.execute(
                """
                SELECT * FROM blueprint_chapter_candidates
                WHERE run_id = ? AND compilation_revision = ?
                  AND chapter_number = ? AND candidate_revision = ?
                """,
                (
                    run_id,
                    compilation_revision,
                    chapter_number,
                    new_revision,
                ),
            ).fetchone()
            run = self._run_from_row(conn, updated_row)
            item = self._chapter_candidate_from_row(
                restored_row,
                current_compilation_revision=compilation_revision,
                current_candidate_revision=int(
                    updated_row["candidate_revision"] or 0
                ),
                current_arc_revisions=current_arc_revisions,
            )
            conn.commit()
        return run, item

    def update_chapter_candidate(
        self,
        novel_id: str,
        run_id: str,
        user_id: str,
        *,
        expected_revision: int,
        compilation_revision: int,
        chapter_number: int,
        result: PlannerGenerateResult,
        edit_summary: str,
    ) -> tuple[BlueprintRun, BlueprintChapterCandidateItem]:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            run_row = self._row(conn, novel_id, run_id, user_id)
            self._assert_revision(run_row, expected_revision)
            if run_row["status"] != "ready":
                raise BlueprintRunConflictError(
                    "Blueprint Run status cannot edit Chapter candidate: "
                    f"{run_row['status']}"
                )
            if (
                run_row["accepted_story_bible_revision"] is not None
                or run_row["accepted_novel_plan_revision"] is not None
            ):
                raise BlueprintRunConflictError(
                    "Chapter candidate cannot be edited after "
                    "authoritative acceptance has started."
                )
            if int(run_row["full_book_compilation_revision"] or 0) != int(
                compilation_revision
            ):
                raise BlueprintRunConflictError(
                    "Only the current full-book compilation can be edited."
                )
            latest = conn.execute(
                """
                SELECT * FROM blueprint_chapter_candidates
                WHERE run_id = ? AND compilation_revision = ?
                  AND chapter_number = ?
                ORDER BY candidate_revision DESC LIMIT 1
                """,
                (run_id, compilation_revision, chapter_number),
            ).fetchone()
            if latest is None or latest["status"] != "ready":
                raise BlueprintRunConflictError(
                    "Chapter editing requires a current ready candidate."
                )
            current_arc_revisions = self._current_arc_candidate_revisions(
                conn,
                run_id,
                compilation_revision,
            )
            coordinate = (
                int(latest["volume_number"]),
                int(latest["arc_number"]),
            )
            if current_arc_revisions.get(coordinate) != int(
                latest["arc_candidate_revision"]
            ):
                raise BlueprintRunConflictError(
                    "Chapter candidate is stale against its Arc; regenerate "
                    "it before editing."
                )
            result_json = _json_dump(result)
            digest = hashlib.sha256(result_json.encode("utf-8")).hexdigest()
            if digest == latest["snapshot_digest"]:
                raise BlueprintRunConflictError(
                    "Edited Chapter candidate matches the current revision."
                )
            new_revision = int(latest["candidate_revision"]) + 1
            now = _utc_now()
            conn.execute(
                """
                INSERT INTO blueprint_chapter_candidates (
                    run_id, compilation_revision,
                    source_candidate_revision,
                    volume_number, arc_number,
                    arc_candidate_revision, candidate_arc_id,
                    chapter_number, candidate_revision,
                    target_word_count, story_stage, rhythm,
                    status, operation_id, lease_expires_at,
                    result_json, snapshot_digest,
                    restored_from_candidate_revision, edit_summary,
                    error, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'ready',
                          ?, ?, ?, ?, NULL, ?, NULL, ?, ?)
                """,
                (
                    run_id,
                    compilation_revision,
                    int(latest["source_candidate_revision"]),
                    coordinate[0],
                    coordinate[1],
                    int(latest["arc_candidate_revision"]),
                    latest["candidate_arc_id"],
                    chapter_number,
                    new_revision,
                    int(latest["target_word_count"]),
                    latest["story_stage"],
                    latest["rhythm"],
                    str(uuid.uuid4()),
                    now,
                    result_json,
                    digest,
                    str(edit_summary or "").strip(),
                    now,
                    now,
                ),
            )
            conn.execute(
                """
                UPDATE blueprint_runs
                SET revision = revision + 1, error = NULL, updated_at = ?
                WHERE run_id = ?
                """,
                (now, run_id),
            )
            self._insert_event(
                conn,
                run_id,
                "blueprint_chapter_candidate_updated",
                payload={
                    "compilation_revision": compilation_revision,
                    "chapter_number": chapter_number,
                    "candidate_revision": new_revision,
                    "parent_candidate_revision": int(
                        latest["candidate_revision"]
                    ),
                    "edit_summary": str(edit_summary or "").strip(),
                },
            )
            updated_row = self._row(conn, novel_id, run_id, user_id)
            updated_candidate_row = conn.execute(
                """
                SELECT * FROM blueprint_chapter_candidates
                WHERE run_id = ? AND compilation_revision = ?
                  AND chapter_number = ? AND candidate_revision = ?
                """,
                (
                    run_id,
                    compilation_revision,
                    chapter_number,
                    new_revision,
                ),
            ).fetchone()
            run = self._run_from_row(conn, updated_row)
            item = self._chapter_candidate_from_row(
                updated_candidate_row,
                current_compilation_revision=compilation_revision,
                current_candidate_revision=int(
                    updated_row["candidate_revision"] or 0
                ),
                current_arc_revisions=current_arc_revisions,
            )
            conn.commit()
        return run, item

    def claim_chapter_candidate_batch(
        self,
        novel_id: str,
        run_id: str,
        user_id: str,
        *,
        expected_revision: int,
        compilation_revision: int,
        source_candidate_revision: int,
        allocations: list[BlueprintChapterAllocation],
        ready_arcs: dict[tuple[int, int], BlueprintArcCandidateItem],
        candidate_arc_ids: dict[tuple[int, int], str],
        max_items: int,
        retry_failed: bool,
        lease_seconds: int,
    ) -> tuple[
        BlueprintRun,
        str | None,
        list[BlueprintChapterCandidateItem],
    ]:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = self._row(conn, novel_id, run_id, user_id)
            self._assert_revision(row, expected_revision)
            now = _utc_now()
            status = row["status"]
            if status == "building_chapter_candidates":
                if (row["lease_expires_at"] or "") > now:
                    raise BlueprintRunConflictError(
                        "Blueprint Chapter candidate batch is already "
                        "running."
                    )
                conn.execute(
                    """
                    UPDATE blueprint_chapter_candidates
                    SET status = 'failed',
                        error = 'Chapter candidate generation lease expired.',
                        updated_at = ?
                    WHERE run_id = ? AND operation_id = ?
                      AND status = 'generating'
                    """,
                    (now, run_id, row["operation_id"]),
                )
            elif status != "ready":
                raise BlueprintRunConflictError(
                    "Blueprint Run status cannot generate Chapter "
                    f"candidates: {status}"
                )
            if (
                int(row["full_book_compilation_revision"] or 0)
                != compilation_revision
                or int(row["candidate_revision"] or 0)
                != source_candidate_revision
            ):
                raise BlueprintRunConflictError(
                    "Blueprint compilation changed before Chapter batch "
                    "claim."
                )
            if (
                row["accepted_story_bible_revision"] is not None
                or row["accepted_novel_plan_revision"] is not None
            ):
                raise BlueprintRunConflictError(
                    "Chapter candidates must be generated before "
                    "authoritative acceptance starts."
                )

            current_arc_revisions = self._current_arc_candidate_revisions(
                conn,
                run_id,
                compilation_revision,
            )
            for coordinate, arc in ready_arcs.items():
                if (
                    current_arc_revisions.get(coordinate)
                    != arc.candidate_revision
                ):
                    raise BlueprintRunConflictError(
                        "Story Arc candidate changed before Chapter batch "
                        f"claim: V{coordinate[0]}/A{coordinate[1]}"
                    )

            operation_id = str(uuid.uuid4())
            lease_expires_at = (
                datetime.now(timezone.utc)
                + timedelta(seconds=max(int(lease_seconds), 30))
            ).isoformat()
            selected_rows: list[sqlite3.Row] = []
            for allocation in allocations:
                coordinate = (
                    allocation.volume_number,
                    allocation.arc_number,
                )
                arc = ready_arcs.get(coordinate)
                if arc is None:
                    continue
                latest = conn.execute(
                    """
                    SELECT * FROM blueprint_chapter_candidates
                    WHERE run_id = ? AND compilation_revision = ?
                      AND chapter_number = ?
                    ORDER BY candidate_revision DESC LIMIT 1
                    """,
                    (
                        run_id,
                        compilation_revision,
                        allocation.chapter_number,
                    ),
                ).fetchone()
                same_arc = (
                    latest is not None
                    and int(latest["arc_candidate_revision"])
                    == arc.candidate_revision
                )
                if (
                    latest is not None
                    and latest["status"] == "ready"
                    and same_arc
                ):
                    continue
                if (
                    latest is not None
                    and latest["status"] == "failed"
                    and same_arc
                    and not retry_failed
                ):
                    continue
                if (
                    latest is not None
                    and latest["status"] == "generating"
                    and (latest["lease_expires_at"] or "") > now
                ):
                    continue
                candidate_revision = (
                    int(latest["candidate_revision"]) + 1
                    if latest is not None
                    else 1
                )
                conn.execute(
                    """
                    INSERT INTO blueprint_chapter_candidates (
                        run_id, compilation_revision,
                        source_candidate_revision,
                        volume_number, arc_number,
                        arc_candidate_revision, candidate_arc_id,
                        chapter_number, candidate_revision,
                        target_word_count, story_stage, rhythm,
                        status, operation_id, lease_expires_at,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                              'generating', ?, ?, ?, ?)
                    """,
                    (
                        run_id,
                        compilation_revision,
                        source_candidate_revision,
                        coordinate[0],
                        coordinate[1],
                        arc.candidate_revision,
                        candidate_arc_ids[coordinate],
                        allocation.chapter_number,
                        candidate_revision,
                        allocation.target_word_count,
                        allocation.story_stage,
                        allocation.rhythm,
                        operation_id,
                        lease_expires_at,
                        now,
                        now,
                    ),
                )
                selected_rows.append(
                    conn.execute(
                        """
                        SELECT * FROM blueprint_chapter_candidates
                        WHERE run_id = ? AND compilation_revision = ?
                          AND chapter_number = ?
                          AND candidate_revision = ?
                        """,
                        (
                            run_id,
                            compilation_revision,
                            allocation.chapter_number,
                            candidate_revision,
                        ),
                    ).fetchone()
                )
                if len(selected_rows) >= max_items:
                    break

            if not selected_rows:
                if status == "building_chapter_candidates":
                    conn.execute(
                        """
                        UPDATE blueprint_runs
                        SET status = 'ready', operation_id = NULL,
                            lease_expires_at = NULL,
                            revision = revision + 1, updated_at = ?
                        WHERE run_id = ?
                        """,
                        (now, run_id),
                    )
                updated = self._row(conn, novel_id, run_id, user_id)
                run = self._run_from_row(conn, updated)
                conn.commit()
                return run, None, []

            conn.execute(
                """
                UPDATE blueprint_runs
                SET status = 'building_chapter_candidates',
                    operation_id = ?, lease_expires_at = ?,
                    revision = revision + 1, updated_at = ?
                WHERE run_id = ?
                """,
                (operation_id, lease_expires_at, now, run_id),
            )
            self._insert_event(
                conn,
                run_id,
                "blueprint_chapter_batch_started",
                payload={
                    "compilation_revision": compilation_revision,
                    "source_candidate_revision": source_candidate_revision,
                    "claimed_count": len(selected_rows),
                    "chapter_numbers": [
                        int(item["chapter_number"])
                        for item in selected_rows
                    ],
                },
            )
            updated = self._row(conn, novel_id, run_id, user_id)
            run = self._run_from_row(conn, updated)
            items = [
                self._chapter_candidate_from_row(
                    item,
                    current_compilation_revision=compilation_revision,
                    current_candidate_revision=source_candidate_revision,
                    current_arc_revisions=current_arc_revisions,
                )
                for item in selected_rows
            ]
            conn.commit()
        return run, operation_id, items

    def complete_chapter_candidate(
        self,
        novel_id: str,
        run_id: str,
        user_id: str,
        *,
        operation_id: str,
        item: BlueprintChapterCandidateItem,
        result: PlannerGenerateResult,
    ) -> None:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            self._row(conn, novel_id, run_id, user_id)
            result_json = _json_dump(result)
            digest = hashlib.sha256(
                result_json.encode("utf-8")
            ).hexdigest()
            now = _utc_now()
            cursor = conn.execute(
                """
                UPDATE blueprint_chapter_candidates
                SET status = 'ready', result_json = ?,
                    snapshot_digest = ?, error = NULL, updated_at = ?
                WHERE run_id = ? AND compilation_revision = ?
                  AND chapter_number = ? AND candidate_revision = ?
                  AND operation_id = ? AND status = 'generating'
                """,
                (
                    result_json,
                    digest,
                    now,
                    run_id,
                    item.compilation_revision,
                    item.chapter_number,
                    item.candidate_revision,
                    operation_id,
                ),
            )
            if cursor.rowcount != 1:
                raise BlueprintRunConflictError(
                    "Chapter candidate generation lease was replaced."
                )
            self._insert_event(
                conn,
                run_id,
                "blueprint_chapter_candidate_completed",
                payload={
                    "compilation_revision": item.compilation_revision,
                    "chapter_number": item.chapter_number,
                    "candidate_revision": item.candidate_revision,
                },
            )
            self._commit_candidate(conn)

    def fail_chapter_candidate(
        self,
        novel_id: str,
        run_id: str,
        user_id: str,
        *,
        operation_id: str,
        item: BlueprintChapterCandidateItem,
        error: str,
    ) -> None:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            self._row(conn, novel_id, run_id, user_id)
            now = _utc_now()
            message = str(error or "Chapter candidate generation failed")[
                :4000
            ]
            cursor = conn.execute(
                """
                UPDATE blueprint_chapter_candidates
                SET status = 'failed', error = ?, updated_at = ?
                WHERE run_id = ? AND compilation_revision = ?
                  AND chapter_number = ? AND candidate_revision = ?
                  AND operation_id = ? AND status = 'generating'
                """,
                (
                    message,
                    now,
                    run_id,
                    item.compilation_revision,
                    item.chapter_number,
                    item.candidate_revision,
                    operation_id,
                ),
            )
            if cursor.rowcount != 1:
                raise BlueprintRunConflictError(
                    "Chapter candidate generation lease was replaced."
                )
            self._insert_event(
                conn,
                run_id,
                "blueprint_chapter_candidate_failed",
                payload={
                    "compilation_revision": item.compilation_revision,
                    "chapter_number": item.chapter_number,
                    "candidate_revision": item.candidate_revision,
                    "error": message,
                },
            )
            conn.commit()

    def finalize_chapter_candidate_batch(
        self,
        novel_id: str,
        run_id: str,
        user_id: str,
        *,
        operation_id: str,
        compilation_revision: int,
    ) -> BlueprintRun:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = self._row(conn, novel_id, run_id, user_id)
            if (
                row["status"] != "building_chapter_candidates"
                or row["operation_id"] != operation_id
            ):
                raise BlueprintRunConflictError(
                    "Blueprint Chapter batch lease was replaced."
                )
            counts = {
                item["status"]: int(item["count"])
                for item in conn.execute(
                    """
                    SELECT status, COUNT(*) AS count
                    FROM blueprint_chapter_candidates
                    WHERE run_id = ? AND compilation_revision = ?
                      AND operation_id = ?
                    GROUP BY status
                    """,
                    (run_id, compilation_revision, operation_id),
                ).fetchall()
            }
            if counts.get("generating"):
                raise BlueprintRunConflictError(
                    "Blueprint Chapter batch still has generating items."
                )
            now = _utc_now()
            conn.execute(
                """
                UPDATE blueprint_runs
                SET status = 'ready', operation_id = NULL,
                    lease_expires_at = NULL,
                    revision = revision + 1, updated_at = ?
                WHERE run_id = ?
                """,
                (now, run_id),
            )
            self._insert_event(
                conn,
                run_id,
                "blueprint_chapter_batch_completed",
                payload={
                    "compilation_revision": compilation_revision,
                    "ready_count": counts.get("ready", 0),
                    "failed_count": counts.get("failed", 0),
                },
            )
            updated = self._row(conn, novel_id, run_id, user_id)
            run = self._run_from_row(conn, updated)
            conn.commit()
        return run

    def claim_full_book_acceptance(
        self,
        novel_id: str,
        run_id: str,
        user_id: str,
        *,
        expected_revision: int,
        compilation_revision: int,
        source_candidate_revision: int,
        lease_seconds: int,
    ) -> tuple[BlueprintRun, str | None]:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = self._row(conn, novel_id, run_id, user_id)
            self._assert_revision(row, expected_revision)
            if bool(row["full_book_acceptance_complete"]):
                run = self._run_from_row(conn, row)
                conn.commit()
                return run, None
            now = _utc_now()
            if row["status"] == "accepting_full_book":
                if (row["lease_expires_at"] or "") > now:
                    raise BlueprintRunConflictError(
                        "Full-book acceptance is already running."
                    )
            elif row["status"] != "accepted":
                raise BlueprintRunConflictError(
                    "Full-book acceptance requires accepted Story Bible "
                    f"and Novel Plan: {row['status']}"
                )
            if (
                row["accepted_story_bible_revision"] is None
                or row["accepted_novel_plan_revision"] is None
            ):
                raise BlueprintRunConflictError(
                    "Full-book acceptance requires Bible/Plan checkpoints."
                )
            if (
                int(row["full_book_compilation_revision"] or 0)
                != compilation_revision
                or int(row["candidate_revision"] or 0)
                != source_candidate_revision
            ):
                raise BlueprintRunConflictError(
                    "Blueprint package changed before full-book acceptance."
                )
            operation_id = str(uuid.uuid4())
            lease_expires_at = (
                datetime.now(timezone.utc)
                + timedelta(seconds=max(int(lease_seconds), 30))
            ).isoformat()
            conn.execute(
                """
                UPDATE blueprint_runs
                SET status = 'accepting_full_book', operation_id = ?,
                    lease_expires_at = ?, error = NULL,
                    revision = revision + 1, updated_at = ?
                WHERE run_id = ?
                """,
                (operation_id, lease_expires_at, now, run_id),
            )
            self._insert_event(
                conn,
                run_id,
                "blueprint_full_book_acceptance_started",
                payload={
                    "compilation_revision": compilation_revision,
                    "source_candidate_revision": source_candidate_revision,
                },
            )
            updated = self._row(conn, novel_id, run_id, user_id)
            run = self._run_from_row(conn, updated)
            conn.commit()
        return run, operation_id

    def record_full_book_acceptance_item(
        self,
        novel_id: str,
        run_id: str,
        user_id: str,
        *,
        operation_id: str,
        compilation_revision: int,
        target_type: str,
        coordinate_key: str,
        candidate_digest: str,
        authoritative_id: str,
        authoritative_revision: int,
    ) -> None:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            run_row = self._row(conn, novel_id, run_id, user_id)
            if (
                run_row["status"] != "accepting_full_book"
                or run_row["operation_id"] != operation_id
            ):
                raise BlueprintRunConflictError(
                    "Full-book acceptance lease was replaced."
                )
            existing = conn.execute(
                """
                SELECT * FROM blueprint_full_book_acceptance
                WHERE run_id = ? AND compilation_revision = ?
                  AND target_type = ? AND coordinate_key = ?
                """,
                (
                    run_id,
                    compilation_revision,
                    target_type,
                    coordinate_key,
                ),
            ).fetchone()
            values = (
                candidate_digest,
                authoritative_id,
                int(authoritative_revision),
            )
            if existing is not None:
                actual = (
                    existing["candidate_digest"],
                    existing["authoritative_id"],
                    int(existing["authoritative_revision"]),
                )
                if actual != values:
                    raise BlueprintRunConflictError(
                        "Full-book acceptance checkpoint conflict: "
                        f"{target_type}:{coordinate_key}"
                    )
                conn.commit()
                return
            now = _utc_now()
            conn.execute(
                """
                INSERT INTO blueprint_full_book_acceptance (
                    run_id, compilation_revision, target_type,
                    coordinate_key, candidate_digest,
                    authoritative_id, authoritative_revision,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    compilation_revision,
                    target_type,
                    coordinate_key,
                    candidate_digest,
                    authoritative_id,
                    int(authoritative_revision),
                    now,
                    now,
                ),
            )
            self._insert_event(
                conn,
                run_id,
                "blueprint_full_book_item_accepted",
                payload={
                    "compilation_revision": compilation_revision,
                    "target_type": target_type,
                    "coordinate_key": coordinate_key,
                    "authoritative_id": authoritative_id,
                    "authoritative_revision": authoritative_revision,
                },
            )
            conn.commit()

    def finalize_full_book_acceptance(
        self,
        novel_id: str,
        run_id: str,
        user_id: str,
        *,
        operation_id: str,
        compilation_revision: int,
        expected_arc_count: int,
        expected_chapter_count: int,
    ) -> BlueprintRun:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = self._row(conn, novel_id, run_id, user_id)
            if (
                row["status"] != "accepting_full_book"
                or row["operation_id"] != operation_id
            ):
                raise BlueprintRunConflictError(
                    "Full-book acceptance lease was replaced."
                )
            counts = {
                item["target_type"]: int(item["count"])
                for item in conn.execute(
                    """
                    SELECT target_type, COUNT(*) AS count
                    FROM blueprint_full_book_acceptance
                    WHERE run_id = ? AND compilation_revision = ?
                    GROUP BY target_type
                    """,
                    (run_id, compilation_revision),
                ).fetchall()
            }
            if (
                counts.get("story_arc", 0) != expected_arc_count
                or counts.get("chapter_plan", 0)
                != expected_chapter_count
            ):
                raise BlueprintRunConflictError(
                    "Full-book acceptance checkpoints are incomplete: "
                    f"arcs={counts.get('story_arc', 0)}/"
                    f"{expected_arc_count}, chapters="
                    f"{counts.get('chapter_plan', 0)}/"
                    f"{expected_chapter_count}"
                )
            now = _utc_now()
            conn.execute(
                """
                UPDATE blueprint_runs
                SET status = 'accepted', operation_id = NULL,
                    lease_expires_at = NULL, error = NULL,
                    full_book_acceptance_complete = 1,
                    accepted_story_arc_count = ?,
                    accepted_chapter_plan_count = ?,
                    revision = revision + 1, updated_at = ?,
                    accepted_at = COALESCE(accepted_at, ?)
                WHERE run_id = ?
                """,
                (
                    expected_arc_count,
                    expected_chapter_count,
                    now,
                    now,
                    run_id,
                ),
            )
            self._insert_event(
                conn,
                run_id,
                "blueprint_full_book_acceptance_completed",
                payload={
                    "compilation_revision": compilation_revision,
                    "accepted_story_arc_count": expected_arc_count,
                    "accepted_chapter_plan_count": expected_chapter_count,
                },
            )
            updated = self._row(conn, novel_id, run_id, user_id)
            run = self._run_from_row(conn, updated)
            conn.commit()
        return run

    def fail_full_book_acceptance(
        self,
        novel_id: str,
        run_id: str,
        user_id: str,
        *,
        operation_id: str,
        error: str,
    ) -> BlueprintRun:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = self._row(conn, novel_id, run_id, user_id)
            if (
                row["status"] != "accepting_full_book"
                or row["operation_id"] != operation_id
            ):
                raise BlueprintRunConflictError(
                    "Full-book acceptance lease was replaced."
                )
            now = _utc_now()
            message = str(error or "Full-book acceptance failed")[:4000]
            conn.execute(
                """
                UPDATE blueprint_runs
                SET status = 'accepted', operation_id = NULL,
                    lease_expires_at = NULL, error = ?,
                    revision = revision + 1, updated_at = ?
                WHERE run_id = ?
                """,
                (message, now, run_id),
            )
            self._insert_event(
                conn,
                run_id,
                "blueprint_full_book_acceptance_failed",
                payload={"error": message},
            )
            updated = self._row(conn, novel_id, run_id, user_id)
            run = self._run_from_row(conn, updated)
            conn.commit()
        return run

    def create(
        self,
        *,
        novel_id: str,
        user_id: str,
        source_revisions: BlueprintSourceRevisions,
        book_brief: BookBrief,
        request: BlueprintGenerateRequest,
        idempotency_key: str | None,
    ) -> tuple[BlueprintRun, bool]:
        normalized_key = (idempotency_key or "").strip() or None
        # Idempotency compares the exact JSON stored when a run was created.
        # Preserve the original representation when no override is requested.
        request_json = _json_dump(request.model_dump(
            mode="json",
            exclude={"chapter_plan_max_tokens"} if request.chapter_plan_max_tokens is None else set(),
        ))
        brief_json = _json_dump(book_brief)

        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if normalized_key is not None:
                existing = conn.execute(
                    """
                    SELECT * FROM blueprint_runs
                    WHERE idempotency_key = ?
                    """,
                    (normalized_key,),
                ).fetchone()
                if existing is not None:
                    exact_match = (
                        existing["novel_id"] == novel_id
                        and existing["user_id"] == user_id
                        and existing["request_json"] == request_json
                        and existing["book_brief_json"] == brief_json
                        and int(existing["source_project_revision"])
                        == source_revisions.project_revision
                        and int(existing["source_story_bible_revision"])
                        == source_revisions.story_bible_revision
                        and int(existing["source_novel_plan_revision"])
                        == source_revisions.novel_plan_revision
                    )
                    if not exact_match:
                        raise BlueprintRunConflictError(
                            "Idempotency key is already bound to a "
                            "different Blueprint Run request or source."
                        )
                    run = self._run_from_row(conn, existing)
                    conn.commit()
                    return run, True

            run_id = str(uuid.uuid4())
            now = _utc_now()
            conn.execute(
                """
                INSERT INTO blueprint_runs (
                    run_id,
                    novel_id,
                    user_id,
                    status,
                    revision,
                    source_project_revision,
                    source_story_bible_revision,
                    source_novel_plan_revision,
                    book_brief_json,
                    request_json,
                    idempotency_key,
                    created_at,
                    updated_at
                ) VALUES (?, ?, ?, 'pending_story_bible', 1, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    novel_id,
                    user_id,
                    source_revisions.project_revision,
                    source_revisions.story_bible_revision,
                    source_revisions.novel_plan_revision,
                    brief_json,
                    request_json,
                    normalized_key,
                    now,
                    now,
                ),
            )
            self._insert_event(
                conn,
                run_id,
                "blueprint_run_created",
                payload={
                    "source_revisions": source_revisions.model_dump(),
                },
            )
            row = self._row(conn, novel_id, run_id, user_id)
            run = self._run_from_row(conn, row)
            conn.commit()
        return run, False

    def get(
        self,
        novel_id: str,
        run_id: str,
        user_id: str,
    ) -> BlueprintRun:
        with self._connect() as conn:
            row = self._row(conn, novel_id, run_id, user_id)
            return self._run_from_row(conn, row)

    def list(
        self,
        novel_id: str,
        user_id: str,
        *,
        limit: int = 100,
    ) -> list[BlueprintRun]:
        normalized_limit = min(max(int(limit), 1), 500)
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM blueprint_runs
                WHERE novel_id = ? AND user_id = ?
                ORDER BY created_at DESC, run_id ASC
                LIMIT ?
                """,
                (novel_id, user_id, normalized_limit),
            ).fetchall()
            return [self._run_from_row(conn, row) for row in rows]

    def list_candidate_revisions(
        self,
        novel_id: str,
        run_id: str,
        user_id: str,
        *,
        limit: int = 100,
    ) -> list[BlueprintCandidateRevisionSummary]:
        normalized_limit = min(max(int(limit), 1), 500)
        with self._connect() as conn:
            self._row(conn, novel_id, run_id, user_id)
            rows = conn.execute(
                """
                SELECT * FROM blueprint_candidate_revisions
                WHERE run_id = ?
                ORDER BY candidate_revision DESC
                LIMIT ?
                """,
                (run_id, normalized_limit),
            ).fetchall()
            return [
                self._candidate_revision_from_row(
                    row,
                    include_snapshot=False,
                )
                for row in rows
            ]

    def get_candidate_revision(
        self,
        novel_id: str,
        run_id: str,
        user_id: str,
        candidate_revision: int,
    ) -> BlueprintCandidateRevision:
        with self._connect() as conn:
            self._row(conn, novel_id, run_id, user_id)
            row = conn.execute(
                """
                SELECT * FROM blueprint_candidate_revisions
                WHERE run_id = ? AND candidate_revision = ?
                """,
                (run_id, int(candidate_revision)),
            ).fetchone()
            if row is None:
                raise BlueprintRunNotFoundError(
                    f"{run_id}:candidate-revision:{candidate_revision}"
                )
            result = self._candidate_revision_from_row(
                row,
                include_snapshot=True,
            )
            assert isinstance(result, BlueprintCandidateRevision)
            return result

    def update_candidate(
        self,
        novel_id: str,
        run_id: str,
        user_id: str,
        *,
        expected_revision: int,
        story_bible_result: StoryBibleGenerateResult,
        novel_plan_result: PlannerGenerateResult | None,
        coverage: BlueprintCoverageReport | None,
        updated_targets: list[str],
        changed_paths: list[str],
        edit_summary: str = "",
    ) -> BlueprintRun:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = self._row(conn, novel_id, run_id, user_id)
            self._assert_revision(row, expected_revision)
            status = row["status"]
            if status not in {"pending_novel_plan", "ready"}:
                raise BlueprintRunConflictError(
                    "Blueprint Run status cannot edit candidates: "
                    f"{status}"
                )
            if status == "ready" and (
                novel_plan_result is None or coverage is None
            ):
                raise ValueError(
                    "Ready Blueprint candidate requires Novel Plan and coverage."
                )
            if status == "pending_novel_plan" and coverage is not None:
                raise ValueError(
                    "Coverage cannot exist before Novel Plan generation."
                )

            now = _utc_now()
            candidate_revision = self._insert_candidate_revision(
                conn,
                row,
                story_bible_result=story_bible_result,
                novel_plan_result=novel_plan_result,
                coverage=coverage,
                kind="edited",
                changed_paths=changed_paths,
                edit_summary=edit_summary,
                created_at=now,
            )
            conn.execute(
                """
                UPDATE blueprint_runs
                SET story_bible_result_json = ?,
                    novel_plan_result_json = ?,
                    coverage_json = ?,
                    candidate_revision = ?,
                    error = NULL,
                    revision = revision + 1,
                    updated_at = ?
                WHERE run_id = ?
                """,
                (
                    _json_dump(story_bible_result),
                    (
                        _json_dump(novel_plan_result)
                        if novel_plan_result is not None
                        else None
                    ),
                    _json_dump(coverage) if coverage is not None else None,
                    candidate_revision,
                    now,
                    run_id,
                ),
            )
            event_payload: dict[str, Any] = {
                "targets": list(updated_targets),
                "candidate_revision": candidate_revision,
                "changed_paths": list(changed_paths),
            }
            if edit_summary.strip():
                event_payload["edit_summary"] = edit_summary.strip()
            if coverage is not None:
                event_payload["coverage"] = {
                    "covered_count": coverage.covered_count,
                    "conflict_count": coverage.conflict_count,
                    "unresolved_count": coverage.unresolved_count,
                }
            self._insert_event(
                conn,
                run_id,
                "blueprint_candidate_updated",
                payload=event_payload,
            )
            updated = self._row(conn, novel_id, run_id, user_id)
            run = self._run_from_row(conn, updated)
            conn.commit()
        return run

    def update_coverage(
        self,
        novel_id: str,
        run_id: str,
        user_id: str,
        *,
        expected_revision: int,
        coverage: BlueprintCoverageReport,
        changed_paths: list[str],
    ) -> BlueprintRun:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = self._row(conn, novel_id, run_id, user_id)
            self._assert_revision(row, expected_revision)
            if row["status"] != "ready":
                raise BlueprintRunConflictError(
                    "Blueprint Run status cannot revalidate coverage: "
                    f"{row['status']}"
                )
            now = _utc_now()
            story_result = StoryBibleGenerateResult.model_validate(
                _json_load(row["story_bible_result_json"], {})
            )
            plan_result = PlannerGenerateResult.model_validate(
                _json_load(row["novel_plan_result_json"], {})
            )
            candidate_revision = self._insert_candidate_revision(
                conn,
                row,
                story_bible_result=story_result,
                novel_plan_result=plan_result,
                coverage=coverage,
                kind="revalidated",
                changed_paths=changed_paths,
                created_at=now,
            )
            conn.execute(
                """
                UPDATE blueprint_runs
                SET coverage_json = ?,
                    candidate_revision = ?,
                    error = NULL,
                    revision = revision + 1,
                    updated_at = ?
                WHERE run_id = ?
                """,
                (
                    _json_dump(coverage),
                    candidate_revision,
                    now,
                    run_id,
                ),
            )
            self._insert_event(
                conn,
                run_id,
                "blueprint_candidate_revalidated",
                payload={
                    "candidate_revision": candidate_revision,
                    "changed_paths": list(changed_paths),
                    "validator_version": coverage.validator_version,
                    "covered_count": coverage.covered_count,
                    "conflict_count": coverage.conflict_count,
                    "unresolved_count": coverage.unresolved_count,
                },
            )
            updated = self._row(conn, novel_id, run_id, user_id)
            run = self._run_from_row(conn, updated)
            conn.commit()
        return run

    def restore_candidate_revision(
        self,
        novel_id: str,
        run_id: str,
        user_id: str,
        *,
        expected_revision: int,
        restored_from_candidate_revision: int,
        story_bible_result: StoryBibleGenerateResult,
        novel_plan_result: PlannerGenerateResult | None,
        coverage: BlueprintCoverageReport | None,
        changed_paths: list[str],
        edit_summary: str = "",
    ) -> BlueprintRun:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = self._row(conn, novel_id, run_id, user_id)
            self._assert_revision(row, expected_revision)
            if row["status"] not in {"pending_novel_plan", "ready"}:
                raise BlueprintRunConflictError(
                    "Blueprint Run status cannot restore candidates: "
                    f"{row['status']}"
                )
            if (
                row["accepted_story_bible_revision"] is not None
                or row["accepted_novel_plan_revision"] is not None
            ):
                raise BlueprintRunConflictError(
                    "Blueprint candidate cannot be restored after "
                    "authoritative acceptance has started."
                )
            source = conn.execute(
                """
                SELECT snapshot_digest
                FROM blueprint_candidate_revisions
                WHERE run_id = ? AND candidate_revision = ?
                """,
                (run_id, int(restored_from_candidate_revision)),
            ).fetchone()
            if source is None:
                raise BlueprintRunNotFoundError(
                    f"{run_id}:candidate-revision:"
                    f"{restored_from_candidate_revision}"
                )
            digest = self._candidate_snapshot_digest(
                story_bible_result,
                novel_plan_result,
                coverage,
            )
            if digest != source["snapshot_digest"]:
                raise BlueprintRunConflictError(
                    "Candidate revision snapshot changed during restore."
                )

            now = _utc_now()
            candidate_revision = self._insert_candidate_revision(
                conn,
                row,
                story_bible_result=story_bible_result,
                novel_plan_result=novel_plan_result,
                coverage=coverage,
                kind="restored",
                changed_paths=changed_paths,
                edit_summary=edit_summary,
                restored_from_candidate_revision=(
                    restored_from_candidate_revision
                ),
                created_at=now,
            )
            next_status = (
                "ready"
                if novel_plan_result is not None
                else "pending_novel_plan"
            )
            conn.execute(
                """
                UPDATE blueprint_runs
                SET story_bible_result_json = ?,
                    novel_plan_result_json = ?,
                    coverage_json = ?,
                    candidate_revision = ?,
                    status = ?,
                    operation_id = NULL,
                    lease_expires_at = NULL,
                    error = NULL,
                    revision = revision + 1,
                    updated_at = ?,
                    completed_at = ?
                WHERE run_id = ?
                """,
                (
                    _json_dump(story_bible_result),
                    (
                        _json_dump(novel_plan_result)
                        if novel_plan_result is not None
                        else None
                    ),
                    _json_dump(coverage) if coverage is not None else None,
                    candidate_revision,
                    next_status,
                    now,
                    now if next_status == "ready" else None,
                    run_id,
                ),
            )
            event_payload: dict[str, Any] = {
                "candidate_revision": candidate_revision,
                "restored_from_candidate_revision": (
                    restored_from_candidate_revision
                ),
                "changed_paths": list(changed_paths),
                "status": next_status,
            }
            if edit_summary.strip():
                event_payload["edit_summary"] = edit_summary.strip()
            self._insert_event(
                conn,
                run_id,
                "blueprint_candidate_restored",
                payload=event_payload,
            )
            updated = self._row(conn, novel_id, run_id, user_id)
            run = self._run_from_row(conn, updated)
            conn.commit()
        return run

    def claim_stage(
        self,
        novel_id: str,
        run_id: str,
        user_id: str,
        *,
        expected_revision: int,
        lease_seconds: int = 600,
    ) -> tuple[BlueprintRun, str, str]:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = self._row(conn, novel_id, run_id, user_id)
            self._assert_revision(row, expected_revision)
            now = _utc_now()
            status = row["status"]
            if status.startswith("generating_"):
                expires = row["lease_expires_at"] or ""
                if expires > now:
                    raise BlueprintRunConflictError(
                        "Blueprint Run stage is already being generated."
                    )
                stage = status.removeprefix("generating_")
            elif status.startswith("pending_"):
                stage = status.removeprefix("pending_")
            else:
                raise BlueprintRunConflictError(
                    f"Blueprint Run status cannot be resumed: {status}"
                )

            operation_id = str(uuid.uuid4())
            generating_status = f"generating_{stage}"
            lease_expires_at = (
                datetime.now(timezone.utc)
                + timedelta(seconds=max(int(lease_seconds), 1))
            ).isoformat()
            conn.execute(
                """
                UPDATE blueprint_runs
                SET status = ?,
                    operation_id = ?,
                    lease_expires_at = ?,
                    error = NULL,
                    revision = revision + 1,
                    updated_at = ?
                WHERE run_id = ?
                """,
                (
                    generating_status,
                    operation_id,
                    lease_expires_at,
                    now,
                    run_id,
                ),
            )
            self._insert_event(
                conn,
                run_id,
                "blueprint_stage_started",
                payload={"stage": stage},
            )
            updated = self._row(conn, novel_id, run_id, user_id)
            run = self._run_from_row(conn, updated)
            conn.commit()
        return run, operation_id, stage

    def complete_stage(
        self,
        novel_id: str,
        run_id: str,
        user_id: str,
        *,
        operation_id: str,
        stage: str,
        result: StoryBibleGenerateResult | PlannerGenerateResult,
        coverage: BlueprintCoverageReport | None = None,
    ) -> BlueprintRun:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = self._row(conn, novel_id, run_id, user_id)
            expected_status = f"generating_{stage}"
            if (
                row["status"] != expected_status
                or row["operation_id"] != operation_id
            ):
                raise BlueprintRunConflictError(
                    "Blueprint Run generation lease was replaced or expired."
                )

            now = _utc_now()
            if stage == "story_bible":
                assert isinstance(result, StoryBibleGenerateResult)
                next_status = "pending_novel_plan"
                candidate_revision = self._insert_candidate_revision(
                    conn,
                    row,
                    story_bible_result=result,
                    novel_plan_result=None,
                    coverage=None,
                    kind="generated_story_bible",
                    changed_paths=["story_bible"],
                    created_at=now,
                )
                assignments = (
                    "story_bible_result_json = ?, "
                    "candidate_revision = ?"
                )
                values: list[Any] = [
                    _json_dump(result),
                    candidate_revision,
                ]
                completed_at = None
            elif stage == "novel_plan":
                if coverage is None:
                    raise ValueError(
                        "Novel Plan completion requires coverage report."
                    )
                assert isinstance(result, PlannerGenerateResult)
                story_result = StoryBibleGenerateResult.model_validate(
                    _json_load(row["story_bible_result_json"], {})
                )
                candidate_revision = self._insert_candidate_revision(
                    conn,
                    row,
                    story_bible_result=story_result,
                    novel_plan_result=result,
                    coverage=coverage,
                    kind="generated_novel_plan",
                    changed_paths=["novel_plan", "coverage"],
                    created_at=now,
                )
                next_status = "ready"
                assignments = (
                    "novel_plan_result_json = ?, coverage_json = ?, "
                    "candidate_revision = ?"
                )
                values = [
                    _json_dump(result),
                    _json_dump(coverage),
                    candidate_revision,
                ]
                completed_at = now
            else:
                raise ValueError(f"Unknown Blueprint stage: {stage}")

            values.extend(
                [next_status, now, completed_at, run_id]
            )
            conn.execute(
                f"""
                UPDATE blueprint_runs
                SET {assignments},
                    status = ?,
                    operation_id = NULL,
                    lease_expires_at = NULL,
                    error = NULL,
                    revision = revision + 1,
                    updated_at = ?,
                    completed_at = ?
                WHERE run_id = ?
                """,
                tuple(values),
            )
            self._insert_event(
                conn,
                run_id,
                "blueprint_stage_completed",
                payload={
                    "stage": stage,
                    "status": next_status,
                    "candidate_revision": candidate_revision,
                },
            )
            updated = self._row(conn, novel_id, run_id, user_id)
            run = self._run_from_row(conn, updated)
            conn.commit()
        return run

    def fail_stage(
        self,
        novel_id: str,
        run_id: str,
        user_id: str,
        *,
        operation_id: str,
        stage: str,
        error: str,
        error_type: str | None = None,
        failure_class: str | None = None,
        rejected_candidate: dict[str, Any] | None = None,
        rejected_candidates: list[dict[str, Any]] | None = None,
        review_attempts: list[dict[str, Any]] | None = None,
    ) -> BlueprintRun:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = self._row(conn, novel_id, run_id, user_id)
            if (
                row["status"] != f"generating_{stage}"
                or row["operation_id"] != operation_id
            ):
                raise BlueprintRunConflictError(
                    "Blueprint Run generation lease was replaced or expired."
                )
            now = _utc_now()
            message = str(error or "Blueprint generation failed")[:4000]
            conn.execute(
                """
                UPDATE blueprint_runs
                SET status = ?,
                    operation_id = NULL,
                    lease_expires_at = NULL,
                    error = ?,
                    revision = revision + 1,
                    updated_at = ?
                WHERE run_id = ?
                """,
                (f"pending_{stage}", message, now, run_id),
            )
            event_payload: dict[str, Any] = {
                "stage": stage,
                "error": message,
            }
            if error_type:
                event_payload["error_type"] = error_type[:128]
            if failure_class in {"candidate_validation", "structured_output"}:
                event_payload["failure_class"] = failure_class
            if review_attempts:
                event_payload["grounding_review_attempts"] = review_attempts
            candidates_to_store = list(rejected_candidates or [])
            if rejected_candidate is not None:
                candidates_to_store.append(rejected_candidate)
            candidate_records = []
            for ordinal, candidate in enumerate(candidates_to_store, start=1):
                if not isinstance(candidate, dict):
                    continue
                candidate_json = _json_dump(candidate)
                candidate_digest = hashlib.sha256(
                    candidate_json.encode("utf-8")
                ).hexdigest()
                candidate_value = json.loads(candidate_json)
                candidate_records.append(
                    {
                        "ordinal": ordinal,
                        "sha256": candidate_digest,
                        "candidate": candidate_value,
                    }
                )
            if candidate_records:
                latest = candidate_records[-1]
                event_payload["rejected_candidate_sha256"] = latest["sha256"]
                event_payload["rejected_candidate"] = latest["candidate"]
                if len(candidate_records) > 1:
                    event_payload["rejected_candidates"] = candidate_records
            self._insert_event(
                conn,
                run_id,
                "blueprint_stage_failed",
                payload=event_payload,
            )
            updated = self._row(conn, novel_id, run_id, user_id)
            run = self._run_from_row(conn, updated)
            conn.commit()
        return run

    def claim_acceptance(
        self,
        novel_id: str,
        run_id: str,
        user_id: str,
        *,
        expected_revision: int,
        lease_seconds: int = 600,
    ) -> tuple[BlueprintRun, str, str]:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = self._row(conn, novel_id, run_id, user_id)
            self._assert_revision(row, expected_revision)
            now = _utc_now()
            status = row["status"]
            if status in {"accepting_story_bible", "accepting_novel_plan"}:
                expires = row["lease_expires_at"] or ""
                if expires > now:
                    raise BlueprintRunConflictError(
                        "Blueprint acceptance is already running."
                    )
                stage = status.removeprefix("accepting_")
            elif status == "ready":
                stage = "story_bible"
            elif status == "pending_novel_plan_acceptance":
                stage = "novel_plan"
            else:
                raise BlueprintRunConflictError(
                    "Blueprint Run status cannot be accepted: "
                    f"{status}"
                )

            operation_id = str(uuid.uuid4())
            lease_expires_at = (
                datetime.now(timezone.utc)
                + timedelta(seconds=max(int(lease_seconds), 1))
            ).isoformat()
            conn.execute(
                """
                UPDATE blueprint_runs
                SET status = ?,
                    operation_id = ?,
                    lease_expires_at = ?,
                    error = NULL,
                    revision = revision + 1,
                    updated_at = ?
                WHERE run_id = ?
                """,
                (
                    f"accepting_{stage}",
                    operation_id,
                    lease_expires_at,
                    now,
                    run_id,
                ),
            )
            self._insert_event(
                conn,
                run_id,
                "blueprint_acceptance_stage_started",
                payload={"stage": stage},
            )
            updated = self._row(conn, novel_id, run_id, user_id)
            run = self._run_from_row(conn, updated)
            conn.commit()
        return run, operation_id, stage

    def complete_acceptance(
        self,
        novel_id: str,
        run_id: str,
        user_id: str,
        *,
        operation_id: str,
        stage: str,
        accepted_revision: int,
    ) -> BlueprintRun:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = self._row(conn, novel_id, run_id, user_id)
            if (
                row["status"] != f"accepting_{stage}"
                or row["operation_id"] != operation_id
            ):
                raise BlueprintRunConflictError(
                    "Blueprint acceptance lease was replaced or expired."
                )

            now = _utc_now()
            if stage == "story_bible":
                next_status = "pending_novel_plan_acceptance"
                assignment = "accepted_story_bible_revision = ?"
                accepted_at = None
            elif stage == "novel_plan":
                next_status = "accepted"
                assignment = "accepted_novel_plan_revision = ?"
                accepted_at = now
            else:
                raise ValueError(
                    f"Unknown Blueprint acceptance stage: {stage}"
                )

            conn.execute(
                f"""
                UPDATE blueprint_runs
                SET {assignment},
                    status = ?,
                    operation_id = NULL,
                    lease_expires_at = NULL,
                    error = NULL,
                    accepted_at = COALESCE(?, accepted_at),
                    revision = revision + 1,
                    updated_at = ?
                WHERE run_id = ?
                """,
                (
                    accepted_revision,
                    next_status,
                    accepted_at,
                    now,
                    run_id,
                ),
            )
            self._insert_event(
                conn,
                run_id,
                "blueprint_acceptance_stage_completed",
                payload={
                    "stage": stage,
                    "accepted_revision": accepted_revision,
                    "status": next_status,
                },
            )
            updated = self._row(conn, novel_id, run_id, user_id)
            run = self._run_from_row(conn, updated)
            conn.commit()
        return run

    def fail_acceptance(
        self,
        novel_id: str,
        run_id: str,
        user_id: str,
        *,
        operation_id: str,
        stage: str,
        error: str,
    ) -> BlueprintRun:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = self._row(conn, novel_id, run_id, user_id)
            if (
                row["status"] != f"accepting_{stage}"
                or row["operation_id"] != operation_id
            ):
                raise BlueprintRunConflictError(
                    "Blueprint acceptance lease was replaced or expired."
                )
            retry_status = (
                "ready"
                if stage == "story_bible"
                else "pending_novel_plan_acceptance"
            )
            now = _utc_now()
            message = str(error or "Blueprint acceptance failed")[:4000]
            conn.execute(
                """
                UPDATE blueprint_runs
                SET status = ?,
                    operation_id = NULL,
                    lease_expires_at = NULL,
                    error = ?,
                    revision = revision + 1,
                    updated_at = ?
                WHERE run_id = ?
                """,
                (retry_status, message, now, run_id),
            )
            self._insert_event(
                conn,
                run_id,
                "blueprint_acceptance_stage_failed",
                payload={"stage": stage, "error": message},
            )
            updated = self._row(conn, novel_id, run_id, user_id)
            run = self._run_from_row(conn, updated)
            conn.commit()
        return run

    def cancel(
        self,
        novel_id: str,
        run_id: str,
        user_id: str,
        *,
        expected_revision: int,
    ) -> BlueprintRun:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = self._row(conn, novel_id, run_id, user_id)
            self._assert_revision(row, expected_revision)
            status = row["status"]
            if status == "cancelled":
                run = self._run_from_row(conn, row)
                conn.commit()
                return run
            if (
                status.startswith("accepting_")
                or status == "pending_novel_plan_acceptance"
                or status == "accepted"
            ):
                raise BlueprintRunConflictError(
                    "Blueprint Run cannot be cancelled after authoritative "
                    "acceptance has started."
                )
            if status == "building_arc_candidates":
                now = _utc_now()
                if (row["lease_expires_at"] or "") > now:
                    raise BlueprintRunConflictError(
                        "Active Arc candidate batch cannot be cancelled "
                        "until its lease expires."
                    )
                conn.execute(
                    """
                    UPDATE blueprint_arc_candidates
                    SET status = 'failed',
                        error = 'Arc batch cancelled after lease expiry.',
                        updated_at = ?
                    WHERE run_id = ? AND operation_id = ?
                      AND status = 'generating'
                    """,
                    (now, run_id, row["operation_id"]),
                )
            if status.startswith("generating_"):
                now = _utc_now()
                if (row["lease_expires_at"] or "") > now:
                    raise BlueprintRunConflictError(
                        "Active Blueprint generation cannot be cancelled "
                        "until its lease expires."
                    )
            now = _utc_now()
            conn.execute(
                """
                UPDATE blueprint_runs
                SET status = 'cancelled',
                    operation_id = NULL,
                    lease_expires_at = NULL,
                    revision = revision + 1,
                    updated_at = ?,
                    completed_at = ?
                WHERE run_id = ?
                """,
                (now, now, run_id),
            )
            self._insert_event(conn, run_id, "blueprint_run_cancelled")
            updated = self._row(conn, novel_id, run_id, user_id)
            run = self._run_from_row(conn, updated)
            conn.commit()
        return run
