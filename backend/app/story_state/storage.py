from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import uuid

from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .schemas import (
    ChapterStateDelta,
    ChapterStateDeltaRecord,
    NovelStateSnapshot,
    StoryStateProjectionResult,
    StoryStateProjectionJob,
    StoryStatePlan,
    StoryStatePlanRecord,
    StoryStateScheduleRepairSource,
    StoryStateScheduleRepairPreviewRequest,
)


class StoryStateNotFoundError(LookupError):
    pass


class StoryStateConflictError(RuntimeError):
    pass


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _json_dump(value: Any) -> str:
    if hasattr(value, "model_dump"):
        value = value.model_dump(mode="json")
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


STORY_STATE_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS chapter_state_deltas (
    delta_id TEXT PRIMARY KEY,
    novel_id TEXT NOT NULL,
    manuscript_chapter_id TEXT NOT NULL,
    manuscript_revision INTEGER NOT NULL,
    chapter_number INTEGER NOT NULL,
    delta_digest TEXT NOT NULL,
    delta_json TEXT NOT NULL,
    status TEXT NOT NULL,
    invalidated_by_delta_id TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY(novel_id)
        REFERENCES novel_projects(novel_id)
        ON DELETE CASCADE,
    FOREIGN KEY(manuscript_chapter_id, manuscript_revision)
        REFERENCES manuscript_revisions(
            manuscript_chapter_id, revision
        ) ON DELETE CASCADE,
    UNIQUE(manuscript_chapter_id, manuscript_revision),
    CHECK (
        status IN ('validated', 'needs_revalidation', 'retracted')
    )
);

CREATE INDEX IF NOT EXISTS idx_story_state_delta_replay
ON chapter_state_deltas(
    novel_id, status, chapter_number,
    manuscript_chapter_id, manuscript_revision, delta_id
);

CREATE TABLE IF NOT EXISTS novel_state_snapshots (
    snapshot_id TEXT PRIMARY KEY,
    novel_id TEXT NOT NULL,
    snapshot_revision INTEGER NOT NULL,
    through_chapter INTEGER NOT NULL,
    source_digest TEXT NOT NULL,
    snapshot_json TEXT NOT NULL,
    is_current INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    FOREIGN KEY(novel_id)
        REFERENCES novel_projects(novel_id)
        ON DELETE CASCADE,
    UNIQUE(novel_id, snapshot_revision),
    CHECK (is_current IN (0, 1))
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_story_snapshot_current
ON novel_state_snapshots(novel_id)
WHERE is_current = 1;

CREATE TABLE IF NOT EXISTS story_state_plans (
    plan_id TEXT PRIMARY KEY,
    novel_id TEXT NOT NULL,
    plan_revision INTEGER NOT NULL,
    source_type TEXT NOT NULL,
    source_id TEXT NOT NULL,
    source_revision INTEGER NOT NULL,
    plan_digest TEXT NOT NULL,
    plan_json TEXT NOT NULL,
    is_current INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    FOREIGN KEY(novel_id)
        REFERENCES novel_projects(novel_id)
        ON DELETE CASCADE,
    UNIQUE(novel_id, plan_revision),
    UNIQUE(novel_id, source_type, source_id, source_revision),
    CHECK (is_current IN (0, 1))
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_story_state_plan_current
ON story_state_plans(novel_id)
WHERE is_current = 1;

CREATE TABLE IF NOT EXISTS manuscript_story_state_projections (
    projection_id TEXT PRIMARY KEY,
    novel_id TEXT NOT NULL,
    manuscript_chapter_id TEXT NOT NULL,
    manuscript_revision INTEGER NOT NULL,
    chapter_number INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    delta_id TEXT,
    snapshot_revision INTEGER,
    invalidated_delta_count INTEGER NOT NULL DEFAULT 0,
    last_error TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    completed_at TEXT,
    FOREIGN KEY(novel_id)
        REFERENCES novel_projects(novel_id)
        ON DELETE CASCADE,
    FOREIGN KEY(manuscript_chapter_id, manuscript_revision)
        REFERENCES manuscript_revisions(
            manuscript_chapter_id, revision
        ) ON DELETE CASCADE,
    UNIQUE(manuscript_chapter_id, manuscript_revision),
    CHECK (
        status IN (
            'pending', 'processing', 'completed', 'no_change', 'failed'
        )
    )
);

CREATE INDEX IF NOT EXISTS idx_story_state_projection_status
ON manuscript_story_state_projections(
    status, novel_id, chapter_number, created_at
);
"""


class StoryStateStorage:
    """Accepted-only Story State ledger and immutable snapshot storage."""

    def __init__(self, db_path: str | None = None) -> None:
        self.db_path = db_path or os.getenv(
            "NOVELFORGE_NOVEL_DB_PATH",
            "/app/data/novels.db",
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
            conn.executescript(STORY_STATE_SCHEMA_SQL)
            conn.commit()

    @staticmethod
    def _delta_digest(delta: ChapterStateDelta) -> str:
        return hashlib.sha256(
            _json_dump(delta).encode("utf-8")
        ).hexdigest()

    @staticmethod
    def _delta_from_row(row: sqlite3.Row) -> ChapterStateDeltaRecord:
        return ChapterStateDeltaRecord(
            delta=ChapterStateDelta.model_validate(
                _json_load(row["delta_json"], {})
            ),
            delta_digest=row["delta_digest"],
            status=row["status"],
            invalidated_by_delta_id=row["invalidated_by_delta_id"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    @staticmethod
    def _snapshot_from_row(row: sqlite3.Row) -> NovelStateSnapshot:
        return NovelStateSnapshot.model_validate(
            _json_load(row["snapshot_json"], {})
        )

    @staticmethod
    def _projection_job_from_row(
        row: sqlite3.Row,
    ) -> StoryStateProjectionJob:
        return StoryStateProjectionJob(
            projection_id=row["projection_id"],
            novel_id=row["novel_id"],
            manuscript_chapter_id=row["manuscript_chapter_id"],
            manuscript_revision=int(row["manuscript_revision"]),
            chapter_number=int(row["chapter_number"]),
            status=row["status"],
            attempts=int(row["attempts"]),
            delta_id=row["delta_id"],
            snapshot_revision=(
                int(row["snapshot_revision"])
                if row["snapshot_revision"] is not None
                else None
            ),
            invalidated_delta_count=int(row["invalidated_delta_count"]),
            last_error=row["last_error"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            completed_at=row["completed_at"],
        )

    @staticmethod
    def _plan_from_row(row: sqlite3.Row) -> StoryStatePlanRecord:
        return StoryStatePlanRecord(
            plan_id=row["plan_id"],
            plan=StoryStatePlan.model_validate(
                _json_load(row["plan_json"], {})
            ),
            plan_digest=row["plan_digest"],
            is_current=bool(row["is_current"]),
            created_at=row["created_at"],
        )

    @staticmethod
    def _source_value(
        delta: ChapterStateDelta,
        evidence: Any,
    ) -> dict[str, Any]:
        return {
            "evidence": evidence.model_dump(mode="json"),
            "source": delta.source.model_dump(mode="json"),
            "delta_id": delta.delta_id,
        }

    @classmethod
    def _apply_delta(
        cls,
        state: dict[str, Any],
        delta: ChapterStateDelta,
    ) -> None:
        for group in delta.character_changes:
            character = state["character_states"].setdefault(
                group.character_entity_id,
                {},
            )
            for change in group.changes:
                current = character.get(change.field)
                expected = current.get("value", "") if current else ""
                if expected != change.before:
                    raise StoryStateConflictError(
                        "CharacterState before-value mismatch: "
                        f"{group.character_entity_id}.{change.field}; "
                        f"expected={expected!r}, delta={change.before!r}"
                    )
                character[change.field] = {
                    "value": change.after,
                    "perspective": change.perspective,
                    "knowledge_holder_entity_id": (
                        change.knowledge_holder_entity_id
                    ),
                    **cls._source_value(delta, change.evidence),
                }

        for change in delta.relationship_changes:
            key = (
                f"{change.from_character_entity_id}->"
                f"{change.to_character_entity_id}"
            )
            relationship = state["relationship_states"].setdefault(
                key,
                {"metrics": {}},
            )
            metrics = relationship.setdefault("metrics", {})
            for metric in change.metric_changes:
                current = metrics.get(metric.metric)
                expected = (
                    float(current["value"])
                    if current is not None
                    else metric.before
                )
                if abs(expected - metric.before) > 1e-9:
                    raise StoryStateConflictError(
                        "RelationshipState before-value mismatch: "
                        f"{key}.{metric.metric}"
                    )
                metrics[metric.metric] = {
                    "value": metric.after,
                    **cls._source_value(delta, metric.evidence),
                }
            for field, before, after in (
                (
                    "public_relationship",
                    change.public_relationship_before,
                    change.public_relationship_after,
                ),
                (
                    "hidden_intention",
                    change.hidden_intention_before,
                    change.hidden_intention_after,
                ),
            ):
                if before == after:
                    continue
                current = relationship.get(field)
                expected = current.get("value", "") if current else before
                if expected != before:
                    raise StoryStateConflictError(
                        f"RelationshipState before-value mismatch: {key}.{field}"
                    )
                relationship[field] = {
                    "value": after,
                    **cls._source_value(delta, change.evidence),
                }

        for change in delta.knowledge_changes:
            holder = change.knowledge_holder_entity_id or "reader"
            key = f"{change.perspective}:{holder}:{change.proposition_id}"
            current = state["knowledge_states"].get(key)
            expected = current.get("status", "unknown") if current else "unknown"
            if expected != change.before:
                raise StoryStateConflictError(
                    f"KnowledgeState before-value mismatch: {key}"
                )
            state["knowledge_states"][key] = {
                "statement": change.statement,
                "status": change.after,
                "perspective": change.perspective,
                "knowledge_holder_entity_id": (
                    change.knowledge_holder_entity_id
                ),
                **cls._source_value(delta, change.evidence),
            }

        for change in delta.world_changes:
            key = f"{change.state_type}:{change.subject_entity_id}:{change.key}"
            current = state["world_states"].get(key)
            expected = current.get("value", "") if current else ""
            if expected != change.before:
                raise StoryStateConflictError(
                    f"WorldState before-value mismatch: {key}"
                )
            state["world_states"][key] = {
                "value": change.after,
                "perspective": change.perspective,
                **cls._source_value(delta, change.evidence),
            }

        registry_changes = (
            (
                "foreshadow_states",
                delta.foreshadow_changes,
                "foreshadow_id",
                "planned",
            ),
            (
                "question_states",
                delta.question_changes,
                "question_id",
                "planned",
            ),
            (
                "thread_states",
                delta.thread_changes,
                "thread_id",
                "planned",
            ),
        )
        for state_key, changes, identifier_field, initial in registry_changes:
            registry = state[state_key]
            for change in changes:
                identifier = getattr(change, identifier_field)
                expected = registry.get(identifier, initial)
                if expected != change.before:
                    raise StoryStateConflictError(
                        f"{state_key} before-value mismatch: {identifier}"
                    )
                registry[identifier] = change.after

    @classmethod
    def _build_snapshot(
        cls,
        novel_id: str,
        snapshot_revision: int,
        rows: list[sqlite3.Row],
    ) -> NovelStateSnapshot:
        state: dict[str, Any] = {
            "character_states": {},
            "relationship_states": {},
            "knowledge_states": {},
            "world_states": {},
            "foreshadow_states": {},
            "question_states": {},
            "thread_states": {},
        }
        applied_delta_ids: list[str] = []
        for row in rows:
            delta = ChapterStateDelta.model_validate(
                _json_load(row["delta_json"], {})
            )
            cls._apply_delta(state, delta)
            applied_delta_ids.append(delta.delta_id)
        source_digest = hashlib.sha256(
            _json_dump(
                [
                    {
                        "delta_id": row["delta_id"],
                        "delta_digest": row["delta_digest"],
                    }
                    for row in rows
                ]
            ).encode("utf-8")
        ).hexdigest()
        return NovelStateSnapshot(
            novel_id=novel_id,
            snapshot_revision=snapshot_revision,
            through_chapter=(
                max(int(row["chapter_number"]) for row in rows)
                if rows
                else 0
            ),
            applied_delta_ids=applied_delta_ids,
            source_digest=source_digest,
            **state,
        )

    def _active_delta_rows(
        self,
        conn: sqlite3.Connection,
        novel_id: str,
    ) -> list[sqlite3.Row]:
        return conn.execute(
            """
            SELECT delta.*
            FROM chapter_state_deltas AS delta
            JOIN manuscript_chapters AS chapter
              ON chapter.manuscript_chapter_id =
                 delta.manuscript_chapter_id
             AND chapter.accepted_revision = delta.manuscript_revision
            WHERE delta.novel_id = ? AND delta.status = 'validated'
            ORDER BY delta.chapter_number,
                     delta.manuscript_chapter_id,
                     delta.manuscript_revision,
                     delta.delta_id
            """,
            (novel_id,),
        ).fetchall()

    @staticmethod
    def _reconcile_accepted_revisions(
        conn: sqlite3.Connection,
        novel_id: str,
        now: str,
    ) -> int:
        earliest = conn.execute(
            """
            SELECT MIN(delta.chapter_number) AS chapter_number
            FROM chapter_state_deltas AS delta
            JOIN manuscript_chapters AS chapter
              ON chapter.manuscript_chapter_id =
                 delta.manuscript_chapter_id
            WHERE delta.novel_id = ? AND delta.status != 'retracted'
              AND (
                  chapter.accepted_revision IS NULL
                  OR chapter.accepted_revision != delta.manuscript_revision
              )
            """,
            (novel_id,),
        ).fetchone()
        if earliest is None or earliest["chapter_number"] is None:
            return 0
        earliest_chapter = int(earliest["chapter_number"])
        retracted = conn.execute(
            """
            UPDATE chapter_state_deltas
            SET status = 'retracted',
                invalidated_by_delta_id = 'accepted_revision_changed',
                updated_at = ?
            WHERE novel_id = ? AND status != 'retracted'
              AND EXISTS (
                  SELECT 1 FROM manuscript_chapters AS chapter
                  WHERE chapter.manuscript_chapter_id =
                        chapter_state_deltas.manuscript_chapter_id
                    AND (
                        chapter.accepted_revision IS NULL
                        OR chapter.accepted_revision !=
                           chapter_state_deltas.manuscript_revision
                    )
              )
            """,
            (now, novel_id),
        ).rowcount
        invalidated = conn.execute(
            """
            UPDATE chapter_state_deltas
            SET status = 'needs_revalidation',
                invalidated_by_delta_id = 'accepted_revision_changed',
                updated_at = ?
            WHERE novel_id = ? AND chapter_number > ?
              AND status = 'validated'
            """,
            (now, novel_id, earliest_chapter),
        ).rowcount
        return int(retracted + invalidated)

    def _rebuild_snapshot(
        self,
        conn: sqlite3.Connection,
        novel_id: str,
        now: str,
    ) -> NovelStateSnapshot:
        rows = self._active_delta_rows(conn, novel_id)
        current_row = conn.execute(
            """
            SELECT * FROM novel_state_snapshots
            WHERE novel_id = ? AND is_current = 1
            """,
            (novel_id,),
        ).fetchone()
        next_revision = (
            int(current_row["snapshot_revision"]) + 1
            if current_row is not None
            else 1
        )
        snapshot = self._build_snapshot(novel_id, next_revision, rows)
        if (
            current_row is not None
            and current_row["source_digest"] == snapshot.source_digest
        ):
            return self._snapshot_from_row(current_row)
        conn.execute(
            """
            UPDATE novel_state_snapshots
            SET is_current = 0
            WHERE novel_id = ? AND is_current = 1
            """,
            (novel_id,),
        )
        conn.execute(
            """
            INSERT INTO novel_state_snapshots (
                snapshot_id, novel_id, snapshot_revision,
                through_chapter, source_digest, snapshot_json,
                is_current, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, 1, ?)
            """,
            (
                f"snapshot_{uuid.uuid4().hex}",
                novel_id,
                snapshot.snapshot_revision,
                snapshot.through_chapter,
                snapshot.source_digest,
                _json_dump(snapshot),
                now,
            ),
        )
        return snapshot

    def project_validated_delta(
        self,
        delta: ChapterStateDelta,
    ) -> StoryStateProjectionResult:
        digest = self._delta_digest(delta)
        now = _utc_now()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            accepted = conn.execute(
                """
                SELECT chapter.novel_id, chapter.chapter_number,
                       chapter.accepted_revision
                FROM manuscript_chapters AS chapter
                WHERE chapter.manuscript_chapter_id = ?
                """,
                (delta.manuscript_chapter_id,),
            ).fetchone()
            if accepted is None:
                raise StoryStateNotFoundError(
                    "Manuscript Chapter not found: "
                    f"{delta.manuscript_chapter_id}"
                )
            if (
                accepted["novel_id"] != delta.novel_id
                or int(accepted["chapter_number"]) != delta.chapter_number
                or accepted["accepted_revision"] is None
                or int(accepted["accepted_revision"])
                != delta.manuscript_revision
            ):
                raise StoryStateConflictError(
                    "ChapterStateDelta source is not the current accepted "
                    "Manuscript revision."
                )
            pending_before = conn.execute(
                """
                SELECT chapter_number FROM chapter_state_deltas
                WHERE novel_id = ? AND chapter_number < ?
                  AND status = 'needs_revalidation'
                ORDER BY chapter_number
                LIMIT 1
                """,
                (delta.novel_id, delta.chapter_number),
            ).fetchone()
            if pending_before is not None:
                raise StoryStateConflictError(
                    "An earlier ChapterStateDelta requires revalidation "
                    "before this chapter can be projected: chapter "
                    f"{pending_before['chapter_number']}."
                )
            coordinate = conn.execute(
                """
                SELECT * FROM chapter_state_deltas
                WHERE manuscript_chapter_id = ? AND manuscript_revision = ?
                """,
                (delta.manuscript_chapter_id, delta.manuscript_revision),
            ).fetchone()
            existing = conn.execute(
                "SELECT * FROM chapter_state_deltas WHERE delta_id = ?",
                (delta.delta_id,),
            ).fetchone()
            if (
                existing is not None
                and existing["delta_digest"] != digest
                and not (
                    existing["status"] == "needs_revalidation"
                    and coordinate is not None
                    and coordinate["delta_id"] == delta.delta_id
                )
            ):
                raise StoryStateConflictError(
                    f"Stable ChapterStateDelta ID collision: {delta.delta_id}"
                )
            if coordinate is not None and coordinate["delta_id"] != delta.delta_id:
                raise StoryStateConflictError(
                    "Accepted Manuscript revision already has a different "
                    "ChapterStateDelta."
                )
            if existing is not None and existing["status"] == "validated":
                snapshot = self._rebuild_snapshot(conn, delta.novel_id, now)
                record = self._delta_from_row(existing)
                conn.commit()
                return StoryStateProjectionResult(
                    delta=record,
                    snapshot=snapshot,
                    invalidated_delta_count=0,
                    idempotent=True,
                )

            retracted = conn.execute(
                """
                UPDATE chapter_state_deltas
                SET status = 'retracted', invalidated_by_delta_id = ?,
                    updated_at = ?
                WHERE novel_id = ? AND manuscript_chapter_id = ?
                  AND manuscript_revision != ?
                  AND status != 'retracted'
                """,
                (
                    delta.delta_id,
                    now,
                    delta.novel_id,
                    delta.manuscript_chapter_id,
                    delta.manuscript_revision,
                ),
            ).rowcount
            invalidated_later = conn.execute(
                """
                UPDATE chapter_state_deltas
                SET status = 'needs_revalidation',
                    invalidated_by_delta_id = ?, updated_at = ?
                WHERE novel_id = ? AND chapter_number > ?
                  AND status = 'validated'
                """,
                (
                    delta.delta_id,
                    now,
                    delta.novel_id,
                    delta.chapter_number,
                ),
            ).rowcount
            if existing is None:
                conn.execute(
                    """
                    INSERT INTO chapter_state_deltas (
                        delta_id, novel_id, manuscript_chapter_id,
                        manuscript_revision, chapter_number,
                        delta_digest, delta_json, status,
                        invalidated_by_delta_id, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 'validated', NULL, ?, ?)
                    """,
                    (
                        delta.delta_id,
                        delta.novel_id,
                        delta.manuscript_chapter_id,
                        delta.manuscript_revision,
                        delta.chapter_number,
                        digest,
                        _json_dump(delta),
                        now,
                        now,
                    ),
                )
            else:
                conn.execute(
                    """
                    UPDATE chapter_state_deltas
                    SET delta_digest = ?, delta_json = ?, status = 'validated',
                        invalidated_by_delta_id = NULL, updated_at = ?
                    WHERE delta_id = ?
                    """,
                    (digest, _json_dump(delta), now, delta.delta_id),
                )
            snapshot = self._rebuild_snapshot(conn, delta.novel_id, now)
            row = conn.execute(
                "SELECT * FROM chapter_state_deltas WHERE delta_id = ?",
                (delta.delta_id,),
            ).fetchone()
            record = self._delta_from_row(row)
            conn.commit()
        return StoryStateProjectionResult(
            delta=record,
            snapshot=snapshot,
            invalidated_delta_count=int(retracted + invalidated_later),
            idempotent=False,
        )

    def get_current_snapshot(self, novel_id: str) -> NovelStateSnapshot:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            changed = self._reconcile_accepted_revisions(
                conn,
                novel_id,
                _utc_now(),
            )
            if changed:
                snapshot = self._rebuild_snapshot(conn, novel_id, _utc_now())
                conn.commit()
                return snapshot
            row = conn.execute(
                """
                SELECT * FROM novel_state_snapshots
                WHERE novel_id = ? AND is_current = 1
                """,
                (novel_id,),
            ).fetchone()
            conn.commit()
        if row is None:
            raise StoryStateNotFoundError(
                f"Novel State Snapshot not found: {novel_id}"
            )
        return self._snapshot_from_row(row)

    def build_snapshot_before(
        self,
        novel_id: str,
        chapter_number: int,
    ) -> NovelStateSnapshot:
        """Build an ephemeral state from valid accepted deltas before a chapter."""

        with self._connect() as conn:
            rows = [
                row
                for row in self._active_delta_rows(conn, novel_id)
                if int(row["chapter_number"]) < chapter_number
            ]
        return self._build_snapshot(novel_id, 1, rows)

    def build_grounding_snapshot_before(
        self,
        novel_id: str,
        chapter_number: int,
    ) -> NovelStateSnapshot:
        """Return prior occurred state only when all earlier work is valid."""

        now = _utc_now()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            changed = self._reconcile_accepted_revisions(
                conn,
                novel_id,
                now,
            )
            if changed:
                self._rebuild_snapshot(conn, novel_id, now)
            pending = conn.execute(
                """
                SELECT job.chapter_number, job.status
                FROM manuscript_story_state_projections AS job
                JOIN manuscript_chapters AS chapter
                  ON chapter.manuscript_chapter_id =
                     job.manuscript_chapter_id
                 AND chapter.accepted_revision = job.manuscript_revision
                WHERE job.novel_id = ? AND job.chapter_number < ?
                  AND job.status IN ('pending', 'processing', 'failed')
                ORDER BY job.chapter_number
                LIMIT 1
                """,
                (novel_id, chapter_number),
            ).fetchone()
            if pending is not None:
                raise StoryStateConflictError(
                    "Earlier accepted Story State is not ready for "
                    f"grounding: chapter {pending['chapter_number']} "
                    f"is {pending['status']}."
                )
            invalid = conn.execute(
                """
                SELECT chapter_number FROM chapter_state_deltas
                WHERE novel_id = ? AND chapter_number < ?
                  AND status = 'needs_revalidation'
                ORDER BY chapter_number
                LIMIT 1
                """,
                (novel_id, chapter_number),
            ).fetchone()
            if invalid is not None:
                raise StoryStateConflictError(
                    "Earlier ChapterStateDelta requires revalidation before "
                    f"grounding: chapter {invalid['chapter_number']}."
                )
            rows = [
                row
                for row in self._active_delta_rows(conn, novel_id)
                if int(row["chapter_number"]) < chapter_number
            ]
            conn.commit()
        return self._build_snapshot(novel_id, 1, rows)

    def recent_grounding_sources(
        self, snapshot: NovelStateSnapshot,
    ) -> list[tuple[ChapterStateDelta, dict[str, Any]]]:
        """Read recent applied changes and their still-accepted prose in one statement."""
        ids = snapshot.applied_delta_ids[-24:]
        if not ids:
            return []
        placeholders = ",".join("?" for _ in ids)
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT d.delta_id, d.delta_digest, d.delta_json, c.chapter_number,
                       c.manuscript_chapter_id, c.accepted_revision, r.content, r.content_hash
                FROM chapter_state_deltas d
                JOIN manuscript_chapters c
                  ON c.manuscript_chapter_id = d.manuscript_chapter_id
                 AND c.novel_id = d.novel_id AND c.chapter_number = d.chapter_number
                 AND c.accepted_revision = d.manuscript_revision
                JOIN manuscript_revisions r
                  ON r.manuscript_chapter_id = c.manuscript_chapter_id
                 AND r.revision = c.accepted_revision
                WHERE d.novel_id = ? AND d.status = 'validated'
                  AND d.delta_id IN ({placeholders})
                ORDER BY d.chapter_number, d.manuscript_chapter_id, d.manuscript_revision, d.delta_id
                """, (snapshot.novel_id, *ids),
            ).fetchall()
        if [r["delta_id"] for r in rows] != ids:
            raise StoryStateConflictError("Accepted grounding sources changed after snapshot.")
        sources = []
        for row in rows:
            delta = ChapterStateDelta.model_validate_json(row["delta_json"])
            if (delta.novel_id != snapshot.novel_id or delta.delta_id != row["delta_id"]
                    or delta.chapter_number != row["chapter_number"]
                    or delta.chapter_number > snapshot.through_chapter
                    or delta.manuscript_chapter_id != row["manuscript_chapter_id"]
                    or delta.manuscript_revision != row["accepted_revision"]
                    or self._delta_digest(delta) != row["delta_digest"]):
                raise StoryStateConflictError("Accepted grounding delta does not match its source.")
            sources.append((delta, dict(row)))
        return sources

    def list_deltas(
        self,
        novel_id: str,
        *,
        limit: int = 500,
    ) -> list[ChapterStateDeltaRecord]:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            changed = self._reconcile_accepted_revisions(
                conn,
                novel_id,
                _utc_now(),
            )
            if changed:
                self._rebuild_snapshot(conn, novel_id, _utc_now())
            rows = conn.execute(
                """
                SELECT * FROM chapter_state_deltas
                WHERE novel_id = ?
                ORDER BY chapter_number, manuscript_chapter_id,
                         manuscript_revision, delta_id
                LIMIT ?
                """,
                (novel_id, min(max(int(limit), 1), 5000)),
            ).fetchall()
            conn.commit()
        return [self._delta_from_row(row) for row in rows]

    def find_plan_by_source(
        self,
        novel_id: str,
        *,
        source_type: str,
        source_id: str,
        source_revision: int,
    ) -> StoryStatePlanRecord | None:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM story_state_plans
                WHERE novel_id = ? AND source_type = ?
                  AND source_id = ? AND source_revision = ?
                """,
                (novel_id, source_type, source_id, source_revision),
            ).fetchone()
        return self._plan_from_row(row) if row is not None else None

    def next_plan_revision(self, novel_id: str) -> int:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT COALESCE(MAX(plan_revision), 0) + 1 AS next_revision
                FROM story_state_plans WHERE novel_id = ?
                """,
                (novel_id,),
            ).fetchone()
        return int(row["next_revision"])

    def _schedule_repair_candidate(
        self, conn: sqlite3.Connection, novel_id: str,
        request: StoryStateScheduleRepairPreviewRequest, *, allow_replay: bool = False,
    ) -> StoryStatePlan:
        from app.novels.storage import NovelProjectStorage
        from .schedule import character_schedule_repair_candidate

        base_row = conn.execute(
            "SELECT * FROM story_state_plans WHERE novel_id=? AND plan_id=?",
            (novel_id, request.expected_plan_id),
        ).fetchone()
        current_row = conn.execute(
            "SELECT * FROM story_state_plans WHERE novel_id=? AND is_current=1", (novel_id,),
        ).fetchone()
        if base_row is None or current_row is None:
            raise StoryStateConflictError("Schedule repair base plan no longer matches.")
        base = self._plan_from_row(base_row)
        current = self._plan_from_row(current_row)
        if (base.plan.plan_revision != request.expected_plan_revision
                or base.plan_digest != request.expected_plan_digest):
            raise StoryStateConflictError("Schedule repair base revision/digest mismatch.")
        replay = (
            allow_replay and isinstance(current.plan.source, StoryStateScheduleRepairSource)
            and current.plan.source.source_id == base.plan_id
            and current.plan.source.source_revision == base.plan.plan_revision
            and current.plan.source.base_plan_digest == base.plan_digest
        )
        if current.plan_id != base.plan_id and not replay:
            raise StoryStateConflictError("Schedule repair current plan revision conflict.")
        book_end = max((item.resolution_chapter_end for item in base.plan.threads), default=0)
        rows = conn.execute(
            """
            SELECT c.*, p.revision AS current_project_revision,
                   b.revision AS current_story_bible_revision,
                   pl.revision AS current_novel_plan_revision,
                   a.revision AS current_story_arc_revision,
                   a.volume_number AS current_volume_number, a.arc_number AS current_arc_number
            FROM chapter_plans c
            JOIN novel_projects p ON p.novel_id=c.novel_id
            JOIN story_bibles b ON b.novel_id=c.novel_id
            JOIN novel_plans pl ON pl.novel_id=c.novel_id
            JOIN story_arcs a ON a.novel_id=c.novel_id AND a.arc_id=c.arc_id
            WHERE c.novel_id=? AND c.chapter_number<=?
              AND COALESCE(json_extract(c.metadata_json, '$.archived'), 0)!=1
            ORDER BY c.chapter_number, c.chapter_plan_id
            """, (novel_id, book_end),
        ).fetchall()
        try:
            candidate = character_schedule_repair_candidate(
                base, [NovelProjectStorage._chapter_plan_from_row(row) for row in rows],
            )
        except ValueError as exc:
            raise StoryStateConflictError(str(exc)) from exc
        if not replay:
            # Inspect accepted ledgers, not just a potentially stale snapshot.
            changed_ids = {
                new.thread_id for old, new in zip(base.plan.threads, candidate.threads, strict=True)
                if old.open_chapter != new.open_chapter
            }
            deltas = conn.execute(
                "SELECT delta_json FROM chapter_state_deltas WHERE novel_id=? AND status!='retracted'",
                (novel_id,),
            ).fetchall()
            if any(
                change.get("thread_id") in changed_ids
                for row in deltas for change in json.loads(row[0]).get("thread_changes", [])
            ):
                raise StoryStateConflictError("Schedule repair cannot move an already occurred character thread.")
        return candidate

    def preview_character_schedule_repair(
        self, novel_id: str, request: StoryStateScheduleRepairPreviewRequest, *, allow_replay: bool = False,
    ) -> StoryStatePlan:
        with self._connect() as conn:
            conn.execute("BEGIN")
            candidate = self._schedule_repair_candidate(conn, novel_id, request, allow_replay=allow_replay)
            conn.commit()
        return candidate

    def save_plan(self, plan: StoryStatePlan) -> StoryStatePlanRecord:
        digest = hashlib.sha256(
            _json_dump(plan).encode("utf-8")
        ).hexdigest()
        source = plan.source
        identity = {
            "novel_id": plan.novel_id,
            "source_type": source.source_type,
            "source_id": source.source_id,
            "source_revision": source.source_revision,
        }
        plan_id = "story_plan_" + hashlib.sha256(
            _json_dump(identity).encode("utf-8")
        ).hexdigest()[:40]
        now = _utc_now()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if isinstance(source, StoryStateScheduleRepairSource):
                expected = self._schedule_repair_candidate(
                    conn, plan.novel_id, StoryStateScheduleRepairPreviewRequest(
                        expected_plan_id=source.source_id, expected_plan_revision=source.source_revision,
                        expected_plan_digest=source.base_plan_digest,
                    ), allow_replay=True,
                )
                if expected.model_dump(mode="json") != plan.model_dump(mode="json"):
                    raise StoryStateConflictError("Schedule repair candidate/source changed before atomic save.")
            existing = conn.execute(
                """
                SELECT * FROM story_state_plans
                WHERE novel_id = ? AND source_type = ?
                  AND source_id = ? AND source_revision = ?
                """,
                (
                    plan.novel_id,
                    source.source_type,
                    source.source_id,
                    source.source_revision,
                ),
            ).fetchone()
            if existing is not None:
                if existing["plan_digest"] != digest:
                    raise StoryStateConflictError(
                        "Stable StoryStatePlan source has different content: "
                        f"{source.source_id}:r{source.source_revision}"
                    )
                conn.commit()
                return self._plan_from_row(existing)
            latest = conn.execute(
                """
                SELECT COALESCE(MAX(plan_revision), 0) AS latest_revision
                FROM story_state_plans WHERE novel_id = ?
                """,
                (plan.novel_id,),
            ).fetchone()
            expected_revision = int(latest["latest_revision"]) + 1
            if plan.plan_revision != expected_revision:
                raise StoryStateConflictError(
                    "StoryStatePlan revision conflict: "
                    f"expected={expected_revision}, "
                    f"actual={plan.plan_revision}."
                )
            conn.execute(
                """
                UPDATE story_state_plans SET is_current = 0
                WHERE novel_id = ? AND is_current = 1
                """,
                (plan.novel_id,),
            )
            conn.execute(
                """
                INSERT INTO story_state_plans (
                    plan_id, novel_id, plan_revision,
                    source_type, source_id, source_revision,
                    plan_digest, plan_json, is_current, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
                """,
                (
                    plan_id,
                    plan.novel_id,
                    plan.plan_revision,
                    source.source_type,
                    source.source_id,
                    source.source_revision,
                    digest,
                    _json_dump(plan),
                    now,
                ),
            )
            row = conn.execute(
                "SELECT * FROM story_state_plans WHERE plan_id = ?",
                (plan_id,),
            ).fetchone()
            conn.commit()
        return self._plan_from_row(row)

    def get_current_plan(self, novel_id: str) -> StoryStatePlanRecord:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM story_state_plans
                WHERE novel_id = ? AND is_current = 1
                """,
                (novel_id,),
            ).fetchone()
        if row is None:
            raise StoryStateNotFoundError(
                f"StoryStatePlan not found: {novel_id}"
            )
        return self._plan_from_row(row)

    def find_projection_job(
        self,
        novel_id: str,
        manuscript_chapter_id: str,
        manuscript_revision: int,
    ) -> StoryStateProjectionJob | None:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM manuscript_story_state_projections
                WHERE novel_id = ? AND manuscript_chapter_id = ?
                  AND manuscript_revision = ?
                """,
                (
                    novel_id,
                    manuscript_chapter_id,
                    manuscript_revision,
                ),
            ).fetchone()
        return self._projection_job_from_row(row) if row is not None else None

    def get_projection_job(
        self,
        projection_id: str,
    ) -> StoryStateProjectionJob:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM manuscript_story_state_projections
                WHERE projection_id = ?
                """,
                (projection_id,),
            ).fetchone()
        if row is None:
            raise StoryStateNotFoundError(
                f"Story State Projection not found: {projection_id}"
            )
        return self._projection_job_from_row(row)

    def list_projection_jobs(
        self,
        novel_id: str,
        *,
        limit: int = 500,
    ) -> list[StoryStateProjectionJob]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM manuscript_story_state_projections
                WHERE novel_id = ?
                ORDER BY chapter_number, manuscript_revision, created_at
                LIMIT ?
                """,
                (novel_id, min(max(int(limit), 1), 5000)),
            ).fetchall()
        return [self._projection_job_from_row(row) for row in rows]

    def list_incomplete_projection_ids(
        self,
        *,
        limit: int = 1000,
    ) -> list[str]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT job.projection_id
                FROM manuscript_story_state_projections AS job
                JOIN manuscript_chapters AS chapter
                  ON chapter.manuscript_chapter_id =
                     job.manuscript_chapter_id
                 AND chapter.accepted_revision = job.manuscript_revision
                WHERE job.status IN ('pending', 'failed')
                ORDER BY job.novel_id, job.chapter_number,
                         job.manuscript_revision, job.created_at
                LIMIT ?
                """,
                (min(max(int(limit), 1), 5000),),
            ).fetchall()
        return [str(row["projection_id"]) for row in rows]

    def recover_processing_projections(self) -> int:
        now = _utc_now()
        with self._connect() as conn:
            cursor = conn.execute(
                """
                UPDATE manuscript_story_state_projections
                SET status = 'failed',
                    last_error = 'Projection interrupted before completion.',
                    updated_at = ?
                WHERE status = 'processing'
                """,
                (now,),
            )
            conn.commit()
        return int(cursor.rowcount)

    def claim_projection(
        self,
        projection_id: str,
    ) -> StoryStateProjectionJob | None:
        now = _utc_now()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                """
                SELECT * FROM manuscript_story_state_projections
                WHERE projection_id = ?
                """,
                (projection_id,),
            ).fetchone()
            if row is None:
                raise StoryStateNotFoundError(
                    f"Story State Projection not found: {projection_id}"
                )
            if row["status"] in {"processing", "completed", "no_change"}:
                conn.commit()
                return None
            current = conn.execute(
                """
                SELECT accepted_revision FROM manuscript_chapters
                WHERE manuscript_chapter_id = ?
                """,
                (row["manuscript_chapter_id"],),
            ).fetchone()
            if (
                current is None
                or current["accepted_revision"] is None
                or int(current["accepted_revision"])
                != int(row["manuscript_revision"])
            ):
                conn.execute(
                    """
                    UPDATE manuscript_story_state_projections
                    SET status = 'failed', last_error = ?, updated_at = ?
                    WHERE projection_id = ?
                    """,
                    (
                        "Projection source Manuscript revision is no longer "
                        "accepted.",
                        now,
                        projection_id,
                    ),
                )
                conn.commit()
                return None
            earlier = conn.execute(
                """
                SELECT prior.chapter_number
                FROM manuscript_story_state_projections AS prior
                JOIN manuscript_chapters AS chapter
                  ON chapter.manuscript_chapter_id =
                     prior.manuscript_chapter_id
                 AND chapter.accepted_revision = prior.manuscript_revision
                WHERE prior.novel_id = ?
                  AND prior.chapter_number < ?
                  AND prior.status IN ('pending', 'processing', 'failed')
                ORDER BY prior.chapter_number
                LIMIT 1
                """,
                (row["novel_id"], int(row["chapter_number"])),
            ).fetchone()
            if earlier is not None:
                raise StoryStateConflictError(
                    "An earlier Story State Projection must finish first: "
                    f"chapter {earlier['chapter_number']}."
                )
            conn.execute(
                """
                UPDATE manuscript_story_state_projections
                SET status = 'processing', attempts = attempts + 1,
                    last_error = '', updated_at = ?
                WHERE projection_id = ?
                """,
                (now, projection_id),
            )
            updated = conn.execute(
                """
                SELECT * FROM manuscript_story_state_projections
                WHERE projection_id = ?
                """,
                (projection_id,),
            ).fetchone()
            conn.commit()
        return self._projection_job_from_row(updated)

    def complete_projection(
        self,
        projection_id: str,
        result: StoryStateProjectionResult | None,
    ) -> StoryStateProjectionJob:
        now = _utc_now()
        with self._connect() as conn:
            cursor = conn.execute(
                """
                UPDATE manuscript_story_state_projections
                SET status = ?, delta_id = ?, snapshot_revision = ?,
                    invalidated_delta_count = ?, last_error = '',
                    completed_at = ?, updated_at = ?
                WHERE projection_id = ? AND status = 'processing'
                """,
                (
                    "completed" if result is not None else "no_change",
                    result.delta.delta.delta_id if result is not None else None,
                    (
                        result.snapshot.snapshot_revision
                        if result is not None
                        else None
                    ),
                    (
                        result.invalidated_delta_count
                        if result is not None
                        else 0
                    ),
                    now,
                    now,
                    projection_id,
                ),
            )
            if cursor.rowcount != 1:
                raise StoryStateConflictError(
                    "Story State Projection status changed while processing: "
                    f"{projection_id}"
                )
            row = conn.execute(
                """
                SELECT * FROM manuscript_story_state_projections
                WHERE projection_id = ?
                """,
                (projection_id,),
            ).fetchone()
            conn.commit()
        return self._projection_job_from_row(row)

    def fail_projection(
        self,
        projection_id: str,
        error: str,
    ) -> StoryStateProjectionJob:
        now = _utc_now()
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE manuscript_story_state_projections
                SET status = 'failed', last_error = ?, updated_at = ?
                WHERE projection_id = ? AND status = 'processing'
                """,
                (str(error)[:8000], now, projection_id),
            )
            row = conn.execute(
                """
                SELECT * FROM manuscript_story_state_projections
                WHERE projection_id = ?
                """,
                (projection_id,),
            ).fetchone()
            conn.commit()
        if row is None:
            raise StoryStateNotFoundError(
                f"Story State Projection not found: {projection_id}"
            )
        return self._projection_job_from_row(row)
