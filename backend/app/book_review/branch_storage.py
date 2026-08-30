from __future__ import annotations

import json
import os
import re
import sqlite3
import uuid

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .schemas import (
    BookRevisionActionAuthorization,
    BookRevisionActionCoordinator,
    BookRevisionAssessmentActionResult,
    BookRevisionBranch,
)


class BookRevisionBranchNotFoundError(LookupError):
    pass


class BookRevisionBranchConflictError(RuntimeError):
    pass


class BookRevisionAuthorizationNotFoundError(LookupError):
    pass


class BookRevisionCoordinatorNotFoundError(LookupError):
    pass


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _lease_owner_token(value: str | None) -> str:
    """Keep the private lease token useful for operations without arbitrary text."""
    owner = re.sub(r"[^A-Za-z0-9_.-]+", "_", (value or "api").strip())
    return owner[:64] or "api"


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
                CREATE TABLE IF NOT EXISTS book_revision_action_authorizations (
                    authorization_id TEXT PRIMARY KEY,
                    novel_id TEXT NOT NULL,
                    branch_id TEXT NOT NULL,
                    revision INTEGER NOT NULL DEFAULT 1,
                    status TEXT NOT NULL DEFAULT 'active',
                    assessment_digest TEXT NOT NULL,
                    plan_digest TEXT NOT NULL,
                    actions_json TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    revoked_at TEXT,
                    revocation_reason TEXT NOT NULL DEFAULT '',
                    revocation_idempotency_key TEXT,
                    FOREIGN KEY(novel_id) REFERENCES novel_projects(novel_id) ON DELETE CASCADE,
                    FOREIGN KEY(branch_id) REFERENCES book_revision_branches(branch_id) ON DELETE CASCADE,
                    UNIQUE(branch_id, idempotency_key)
                );
                CREATE INDEX IF NOT EXISTS idx_book_revision_action_authorizations
                ON book_revision_action_authorizations(novel_id, branch_id, created_at DESC);
                CREATE TABLE IF NOT EXISTS book_revision_action_coordinators (
                    coordinator_id TEXT PRIMARY KEY,
                    novel_id TEXT NOT NULL,
                    branch_id TEXT NOT NULL,
                    revision INTEGER NOT NULL DEFAULT 1,
                    status TEXT NOT NULL DEFAULT 'ready',
                    authorization_id TEXT NOT NULL,
                    authorization_revision INTEGER NOT NULL,
                    assessment_digest TEXT NOT NULL,
                    latest_assessment_digest TEXT NOT NULL,
                    plan_digest TEXT NOT NULL,
                    actions_json TEXT NOT NULL,
                    current_action_index INTEGER NOT NULL DEFAULT 0,
                    current_action_attempt INTEGER NOT NULL DEFAULT 0,
                    max_attempts_per_action INTEGER NOT NULL DEFAULT 3,
                    steps_json TEXT NOT NULL DEFAULT '[]',
                    writes_performed INTEGER NOT NULL DEFAULT 0,
                    blockers_json TEXT NOT NULL DEFAULT '[]',
                    source_digest TEXT NOT NULL,
                    active_action_key TEXT,
                    lease_token TEXT,
                    lease_expires_at TEXT,
                    idempotency_key TEXT NOT NULL,
                    last_advance_idempotency_key TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    completed_at TEXT,
                    FOREIGN KEY(novel_id) REFERENCES novel_projects(novel_id) ON DELETE CASCADE,
                    FOREIGN KEY(branch_id) REFERENCES book_revision_branches(branch_id) ON DELETE CASCADE,
                    FOREIGN KEY(authorization_id) REFERENCES book_revision_action_authorizations(authorization_id),
                    UNIQUE(branch_id, idempotency_key)
                );
                CREATE INDEX IF NOT EXISTS idx_book_revision_action_coordinators
                ON book_revision_action_coordinators(novel_id, branch_id, created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_book_revision_action_coordinators_worker
                ON book_revision_action_coordinators(updated_at ASC, coordinator_id ASC);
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

    @staticmethod
    def _authorization_from_row(row: sqlite3.Row) -> BookRevisionActionAuthorization:
        status = str(row["status"])
        if status == "active":
            try:
                expires_at = datetime.fromisoformat(str(row["expires_at"]))
                if expires_at.tzinfo is None:
                    status = "expired"
                elif expires_at <= datetime.now(timezone.utc):
                    status = "expired"
            except (TypeError, ValueError):
                # An unreadable expiry must never remain executable.
                status = "expired"
        return BookRevisionActionAuthorization(
            authorization_id=str(row["authorization_id"]),
            branch_id=str(row["branch_id"]),
            novel_id=str(row["novel_id"]),
            revision=int(row["revision"]),
            status=status,
            assessment_digest=str(row["assessment_digest"]),
            plan_digest=str(row["plan_digest"]),
            actions=list(_json_load(row["actions_json"], []) or []),
            expires_at=str(row["expires_at"]),
            idempotency_key=str(row["idempotency_key"]),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
            revoked_at=(str(row["revoked_at"]) if row["revoked_at"] else None),
            revocation_reason=str(row["revocation_reason"] or ""),
            authorizes_manuscript_acceptance=False,
        )

    def create_action_authorization(
        self,
        authorization: BookRevisionActionAuthorization,
    ) -> tuple[BookRevisionActionAuthorization, bool]:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute(
                "SELECT * FROM book_revision_action_authorizations "
                "WHERE novel_id = ? AND branch_id = ? AND idempotency_key = ?",
                (
                    authorization.novel_id,
                    authorization.branch_id,
                    authorization.idempotency_key,
                ),
            ).fetchone()
            if existing is not None:
                stored = self._authorization_from_row(existing)
                if (
                    stored.assessment_digest != authorization.assessment_digest
                    or stored.plan_digest != authorization.plan_digest
                    or stored.actions != authorization.actions
                    or stored.expires_at != authorization.expires_at
                ):
                    conn.rollback()
                    raise BookRevisionBranchConflictError(
                        "Authorization idempotency key already exists with different inputs."
                    )
                conn.commit()
                return stored, True
            conn.execute(
                """
                INSERT INTO book_revision_action_authorizations (
                    authorization_id, novel_id, branch_id, revision, status,
                    assessment_digest, plan_digest, actions_json, expires_at,
                    idempotency_key, created_at, updated_at, revoked_at,
                    revocation_reason, revocation_idempotency_key
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, '', NULL)
                """,
                (
                    authorization.authorization_id,
                    authorization.novel_id,
                    authorization.branch_id,
                    authorization.revision,
                    "active",
                    authorization.assessment_digest,
                    authorization.plan_digest,
                    _json_dump(authorization.actions),
                    authorization.expires_at,
                    authorization.idempotency_key,
                    authorization.created_at,
                    authorization.updated_at,
                ),
            )
            row = conn.execute(
                "SELECT * FROM book_revision_action_authorizations "
                "WHERE authorization_id = ?",
                (authorization.authorization_id,),
            ).fetchone()
            conn.commit()
        assert row is not None
        return self._authorization_from_row(row), False

    def get_action_authorization_by_key(
        self,
        novel_id: str,
        branch_id: str,
        idempotency_key: str,
    ) -> BookRevisionActionAuthorization | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM book_revision_action_authorizations "
                "WHERE novel_id = ? AND branch_id = ? AND idempotency_key = ?",
                (novel_id, branch_id, idempotency_key),
            ).fetchone()
        return self._authorization_from_row(row) if row is not None else None

    def get_action_authorization(
        self,
        novel_id: str,
        branch_id: str,
        authorization_id: str,
    ) -> BookRevisionActionAuthorization:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM book_revision_action_authorizations "
                "WHERE novel_id = ? AND branch_id = ? AND authorization_id = ?",
                (novel_id, branch_id, authorization_id),
            ).fetchone()
        if row is None:
            raise BookRevisionAuthorizationNotFoundError(
                f"Book revision action authorization not found: {authorization_id}"
            )
        return self._authorization_from_row(row)

    def list_action_authorizations(
        self,
        novel_id: str,
        branch_id: str,
        *,
        limit: int = 100,
    ) -> list[BookRevisionActionAuthorization]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM book_revision_action_authorizations "
                "WHERE novel_id = ? AND branch_id = ? "
                "ORDER BY created_at DESC, rowid DESC LIMIT ?",
                (novel_id, branch_id, min(max(int(limit), 1), 500)),
            ).fetchall()
        return [self._authorization_from_row(row) for row in rows]

    def revoke_action_authorization(
        self,
        novel_id: str,
        branch_id: str,
        authorization_id: str,
        *,
        expected_revision: int,
        idempotency_key: str,
        reason: str,
    ) -> tuple[BookRevisionActionAuthorization, bool]:
        now = _utc_now()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT * FROM book_revision_action_authorizations "
                "WHERE novel_id = ? AND branch_id = ? AND authorization_id = ?",
                (novel_id, branch_id, authorization_id),
            ).fetchone()
            if row is None:
                conn.rollback()
                raise BookRevisionAuthorizationNotFoundError(
                    f"Book revision action authorization not found: {authorization_id}"
                )
            if str(row["status"]) == "revoked":
                if (
                    str(row["revocation_idempotency_key"] or "") == idempotency_key
                    and str(row["revocation_reason"] or "") == reason
                ):
                    conn.commit()
                    return self._authorization_from_row(row), True
                conn.rollback()
                raise BookRevisionBranchConflictError(
                    "Book revision action authorization is already revoked."
                )
            current = self._authorization_from_row(row)
            if current.status == "expired":
                conn.rollback()
                raise BookRevisionBranchConflictError(
                    "Expired book revision action authorization cannot be revoked."
                )
            if current.revision != expected_revision:
                conn.rollback()
                raise BookRevisionBranchConflictError(
                    "Book revision action authorization revision conflict: "
                    f"expected={expected_revision}, current={current.revision}."
                )
            conn.execute(
                """
                UPDATE book_revision_action_authorizations
                SET revision = revision + 1, status = 'revoked',
                    updated_at = ?, revoked_at = ?, revocation_reason = ?,
                    revocation_idempotency_key = ?
                WHERE authorization_id = ? AND novel_id = ? AND branch_id = ?
                """,
                (
                    now,
                    now,
                    reason,
                    idempotency_key,
                    authorization_id,
                    novel_id,
                    branch_id,
                ),
            )
            updated = conn.execute(
                "SELECT * FROM book_revision_action_authorizations "
                "WHERE authorization_id = ?",
                (authorization_id,),
            ).fetchone()
            conn.commit()
        assert updated is not None
        return self._authorization_from_row(updated), False

    @staticmethod
    def _coordinator_from_row(row: sqlite3.Row) -> BookRevisionActionCoordinator:
        actions = list(_json_load(row["actions_json"], []) or [])
        current_action_index = int(row["current_action_index"])
        coordinator = BookRevisionActionCoordinator(
            coordinator_id=str(row["coordinator_id"]),
            branch_id=str(row["branch_id"]),
            novel_id=str(row["novel_id"]),
            revision=int(row["revision"]),
            status=str(row["status"]),
            authorization_id=str(row["authorization_id"]),
            authorization_revision=int(row["authorization_revision"]),
            authorization_status="active",
            assessment_digest=str(row["assessment_digest"]),
            latest_assessment_digest=str(row["latest_assessment_digest"]),
            plan_digest=str(row["plan_digest"]),
            actions=actions,
            current_action_index=current_action_index,
            current_action_attempt=int(row["current_action_attempt"]),
            max_attempts_per_action=int(row["max_attempts_per_action"]),
            steps=list(_json_load(row["steps_json"], []) or []),
            next_action=(
                actions[current_action_index]
                if current_action_index < len(actions)
                else None
            ),
            writes_performed=bool(row["writes_performed"]),
            candidate_only=True,
            manuscript_acceptance_performed=False,
            authorizes_manuscript_acceptance=False,
            blockers=list(_json_load(row["blockers_json"], []) or []),
            lease_expires_at=(
                str(row["lease_expires_at"])
                if row["lease_expires_at"]
                else None
            ),
            idempotency_key=str(row["idempotency_key"]),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
            completed_at=(
                str(row["completed_at"]) if row["completed_at"] else None
            ),
        )
        coordinator._source_digest = str(row["source_digest"])
        coordinator._active_action_key = (
            str(row["active_action_key"])
            if row["active_action_key"]
            else None
        )
        coordinator._lease_token = (
            str(row["lease_token"]) if row["lease_token"] else None
        )
        coordinator._last_advance_idempotency_key = (
            str(row["last_advance_idempotency_key"])
            if row["last_advance_idempotency_key"]
            else None
        )
        return coordinator

    def create_action_coordinator(
        self,
        coordinator: BookRevisionActionCoordinator,
    ) -> tuple[BookRevisionActionCoordinator, bool]:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute(
                "SELECT * FROM book_revision_action_coordinators "
                "WHERE novel_id = ? AND branch_id = ? AND idempotency_key = ?",
                (
                    coordinator.novel_id,
                    coordinator.branch_id,
                    coordinator.idempotency_key,
                ),
            ).fetchone()
            if existing is not None:
                stored = self._coordinator_from_row(existing)
                if (
                    stored.authorization_id != coordinator.authorization_id
                    or stored.authorization_revision
                    != coordinator.authorization_revision
                    or stored.assessment_digest != coordinator.assessment_digest
                    or stored.plan_digest != coordinator.plan_digest
                    or stored.actions != coordinator.actions
                    or stored.max_attempts_per_action
                    != coordinator.max_attempts_per_action
                    or stored._source_digest != coordinator._source_digest
                ):
                    conn.rollback()
                    raise BookRevisionBranchConflictError(
                        "Coordinator idempotency key already exists with different inputs."
                    )
                conn.commit()
                return stored, True
            conn.execute(
                """
                INSERT INTO book_revision_action_coordinators (
                    coordinator_id, novel_id, branch_id, revision, status,
                    authorization_id, authorization_revision,
                    assessment_digest, latest_assessment_digest, plan_digest,
                    actions_json, current_action_index, current_action_attempt,
                    max_attempts_per_action, steps_json, writes_performed,
                    blockers_json, source_digest, active_action_key,
                    lease_token, lease_expires_at, idempotency_key,
                    last_advance_idempotency_key, created_at, updated_at,
                    completed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                          NULL, NULL, NULL, ?, NULL, ?, ?, NULL)
                """,
                (
                    coordinator.coordinator_id,
                    coordinator.novel_id,
                    coordinator.branch_id,
                    coordinator.revision,
                    coordinator.status,
                    coordinator.authorization_id,
                    coordinator.authorization_revision,
                    coordinator.assessment_digest,
                    coordinator.latest_assessment_digest,
                    coordinator.plan_digest,
                    _json_dump(coordinator.actions),
                    coordinator.current_action_index,
                    coordinator.current_action_attempt,
                    coordinator.max_attempts_per_action,
                    _json_dump(
                        [item.model_dump(mode="json") for item in coordinator.steps]
                    ),
                    int(coordinator.writes_performed),
                    _json_dump(
                        [item.model_dump(mode="json") for item in coordinator.blockers]
                    ),
                    coordinator._source_digest,
                    coordinator.idempotency_key,
                    coordinator.created_at,
                    coordinator.updated_at,
                ),
            )
            row = conn.execute(
                "SELECT * FROM book_revision_action_coordinators "
                "WHERE coordinator_id = ?",
                (coordinator.coordinator_id,),
            ).fetchone()
            conn.commit()
        assert row is not None
        return self._coordinator_from_row(row), False

    def get_action_coordinator(
        self,
        novel_id: str,
        branch_id: str,
        coordinator_id: str,
    ) -> BookRevisionActionCoordinator:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM book_revision_action_coordinators "
                "WHERE novel_id = ? AND branch_id = ? AND coordinator_id = ?",
                (novel_id, branch_id, coordinator_id),
            ).fetchone()
        if row is None:
            raise BookRevisionCoordinatorNotFoundError(
                f"Book revision action coordinator not found: {coordinator_id}"
            )
        return self._coordinator_from_row(row)

    def get_action_coordinator_by_key(
        self,
        novel_id: str,
        branch_id: str,
        idempotency_key: str,
    ) -> BookRevisionActionCoordinator | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM book_revision_action_coordinators "
                "WHERE novel_id = ? AND branch_id = ? AND idempotency_key = ?",
                (novel_id, branch_id, idempotency_key),
            ).fetchone()
        return self._coordinator_from_row(row) if row is not None else None

    def list_action_coordinators(
        self,
        novel_id: str,
        branch_id: str,
        *,
        limit: int = 100,
    ) -> list[BookRevisionActionCoordinator]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM book_revision_action_coordinators "
                "WHERE novel_id = ? AND branch_id = ? "
                "ORDER BY created_at DESC, rowid DESC LIMIT ?",
                (novel_id, branch_id, min(max(int(limit), 1), 500)),
            ).fetchall()
        return [self._coordinator_from_row(row) for row in rows]

    def list_action_coordinators_for_worker(
        self,
        *,
        limit: int = 100,
        now: datetime | None = None,
        after_updated_at: str | None = None,
        after_coordinator_id: str | None = None,
    ) -> list[BookRevisionActionCoordinator]:
        """List coordinator ticks that may be picked up by a scheduler.

        Waiting rows are returned for the service-level nested-action lease
        check. Running rows are returned only when their durable coordinator
        lease has an explicit expiry in the past; malformed timestamps are
        intentionally excluded and therefore remain fail-closed.  The
        optional keyset cursor lets a bounded worker scan past a full storage
        page without relying on OFFSET while rows update their timestamps.
        """
        current = now or datetime.now(timezone.utc)
        now_iso = current.isoformat()
        page_limit = min(max(int(limit), 1), 500)
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM book_revision_action_coordinators
                WHERE (
                        status IN ('ready', 'waiting')
                        OR (
                            status = 'running'
                            AND lease_expires_at IS NOT NULL
                            AND lease_expires_at <= ?
                        )
                   )
                   AND (
                        ? IS NULL
                        OR updated_at > ?
                        OR (updated_at = ? AND coordinator_id > ?)
                   )
                ORDER BY updated_at ASC, coordinator_id ASC
                LIMIT ?
                """,
                (
                    now_iso,
                    after_updated_at,
                    after_updated_at,
                    after_updated_at,
                    after_coordinator_id or "",
                    page_limit,
                ),
            ).fetchall()
        return [self._coordinator_from_row(row) for row in rows]

    @staticmethod
    def _coordinator_lease_active(coordinator: BookRevisionActionCoordinator) -> bool:
        if not coordinator.lease_expires_at:
            return False
        try:
            expires_at = datetime.fromisoformat(coordinator.lease_expires_at)
            if expires_at.tzinfo is None:
                return True
            return expires_at > datetime.now(timezone.utc)
        except (TypeError, ValueError):
            return True

    def claim_action_coordinator(
        self,
        novel_id: str,
        branch_id: str,
        coordinator_id: str,
        *,
        expected_revision: int,
        idempotency_key: str,
        lease_seconds: int,
        lease_owner: str | None = None,
    ) -> tuple[BookRevisionActionCoordinator, bool, bool]:
        """Claim one coordinator tick.

        Returns ``(coordinator, idempotent, claimed)``.  An active duplicate
        observes the in-flight lease; the same key may recover it only after
        expiry.  A different key must always pass optimistic revision.
        """
        now = datetime.now(timezone.utc)
        expires_at = now + timedelta(seconds=max(int(lease_seconds), 1))
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT * FROM book_revision_action_coordinators "
                "WHERE novel_id = ? AND branch_id = ? AND coordinator_id = ?",
                (novel_id, branch_id, coordinator_id),
            ).fetchone()
            if row is None:
                conn.rollback()
                raise BookRevisionCoordinatorNotFoundError(
                    f"Book revision action coordinator not found: {coordinator_id}"
                )
            current = self._coordinator_from_row(row)
            same_transition = (
                current._last_advance_idempotency_key == idempotency_key
            )
            if same_transition and current.status != "running":
                conn.commit()
                return current.model_copy(update={"idempotent": True}), True, False
            if (
                current.status == "running"
                and self._coordinator_lease_active(current)
            ):
                if same_transition:
                    conn.commit()
                    return current.model_copy(update={"idempotent": True}), True, False
                conn.rollback()
                raise BookRevisionBranchConflictError(
                    "Book revision coordinator already has an active advance lease."
                )
            if not same_transition and current.revision != expected_revision:
                conn.rollback()
                raise BookRevisionBranchConflictError(
                    "Book revision coordinator revision conflict: "
                    f"expected={expected_revision}, current={current.revision}."
                )
            if current.status in {"completed", "failed", "cancelled"}:
                conn.rollback()
                raise BookRevisionBranchConflictError(
                    f"Book revision coordinator is terminal: {current.status}."
                )
            attempt = current.current_action_attempt
            active_action_key = current._active_action_key
            if active_action_key is None:
                attempt += 1
                active_action_key = (
                    f"book-revision-coordinator-step:{coordinator_id}:"
                    f"{current.current_action_index}:attempt:{attempt}"
                )
            lease_token = (
                "book_revision_coordinator_lease_"
                f"{_lease_owner_token(lease_owner)}_{uuid.uuid4().hex}"
            )
            conn.execute(
                """
                UPDATE book_revision_action_coordinators
                SET revision = revision + 1, status = 'running',
                    current_action_attempt = ?, active_action_key = ?,
                    lease_token = ?, lease_expires_at = ?,
                    last_advance_idempotency_key = ?, updated_at = ?
                WHERE coordinator_id = ? AND novel_id = ? AND branch_id = ?
                """,
                (
                    attempt,
                    active_action_key,
                    lease_token,
                    expires_at.isoformat(),
                    idempotency_key,
                    now.isoformat(),
                    coordinator_id,
                    novel_id,
                    branch_id,
                ),
            )
            claimed_row = conn.execute(
                "SELECT * FROM book_revision_action_coordinators "
                "WHERE coordinator_id = ?",
                (coordinator_id,),
            ).fetchone()
            conn.commit()
        assert claimed_row is not None
        return self._coordinator_from_row(claimed_row), same_transition, True

    def refresh_action_coordinator_lease(
        self,
        novel_id: str,
        branch_id: str,
        coordinator_id: str,
        *,
        expected_revision: int,
        lease_token: str,
        lease_seconds: int,
    ) -> BookRevisionActionCoordinator:
        """Extend a running coordinator lease without changing its revision."""
        now = datetime.now(timezone.utc)
        expires_at = now + timedelta(seconds=max(int(lease_seconds), 1))
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            cursor = conn.execute(
                """
                UPDATE book_revision_action_coordinators
                SET lease_expires_at = ?, updated_at = ?
                WHERE coordinator_id = ? AND novel_id = ? AND branch_id = ?
                  AND revision = ? AND status = 'running' AND lease_token = ?
                """,
                (
                    expires_at.isoformat(),
                    now.isoformat(),
                    coordinator_id,
                    novel_id,
                    branch_id,
                    expected_revision,
                    lease_token,
                ),
            )
            if cursor.rowcount != 1:
                conn.rollback()
                raise BookRevisionBranchConflictError(
                    "Book revision coordinator heartbeat lost its lease."
                )
            row = conn.execute(
                "SELECT * FROM book_revision_action_coordinators "
                "WHERE coordinator_id = ?",
                (coordinator_id,),
            ).fetchone()
            conn.commit()
        assert row is not None
        return self._coordinator_from_row(row)

    def finish_action_coordinator_tick(
        self,
        coordinator: BookRevisionActionCoordinator,
        *,
        expected_revision: int,
        lease_token: str,
    ) -> BookRevisionActionCoordinator:
        now = _utc_now()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            cursor = conn.execute(
                """
                UPDATE book_revision_action_coordinators
                SET revision = revision + 1, status = ?,
                    latest_assessment_digest = ?, current_action_index = ?,
                    current_action_attempt = ?, steps_json = ?,
                    writes_performed = ?, blockers_json = ?,
                    active_action_key = ?, lease_token = NULL,
                    lease_expires_at = NULL, updated_at = ?, completed_at = ?
                WHERE coordinator_id = ? AND novel_id = ? AND branch_id = ?
                  AND revision = ? AND status = 'running' AND lease_token = ?
                """,
                (
                    coordinator.status,
                    coordinator.latest_assessment_digest,
                    coordinator.current_action_index,
                    coordinator.current_action_attempt,
                    _json_dump(
                        [item.model_dump(mode="json") for item in coordinator.steps]
                    ),
                    int(coordinator.writes_performed),
                    _json_dump(
                        [item.model_dump(mode="json") for item in coordinator.blockers]
                    ),
                    coordinator._active_action_key,
                    now,
                    coordinator.completed_at,
                    coordinator.coordinator_id,
                    coordinator.novel_id,
                    coordinator.branch_id,
                    expected_revision,
                    lease_token,
                ),
            )
            if cursor.rowcount != 1:
                conn.rollback()
                raise BookRevisionBranchConflictError(
                    "Book revision coordinator advance lease was lost."
                )
            row = conn.execute(
                "SELECT * FROM book_revision_action_coordinators "
                "WHERE coordinator_id = ?",
                (coordinator.coordinator_id,),
            ).fetchone()
            conn.commit()
        assert row is not None
        return self._coordinator_from_row(row)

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
