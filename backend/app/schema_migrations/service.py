from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import uuid

from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from app.schema_version import CURRENT_SCHEMA_VERSION, LEGACY_SCHEMA_VERSION
from app.version import APP_VERSION

from .contracts import AUTHORITIES, SchemaAuthority
from .schemas import (
    AuthorityMigrationStatus,
    SchemaMigrationStatus,
    SchemaUpgradeResult,
)


class SchemaMigrationError(RuntimeError):
    pass


class SchemaMigrationService:
    CURRENT_VERSION = CURRENT_SCHEMA_VERSION
    LEGACY_VERSION = LEGACY_SCHEMA_VERSION
    LEDGER_TABLE = "novelforge_schema_migrations"
    MIGRATION_NAME = "baseline_explicit_schema_version"
    MIGRATION_NAMES = {
        1: MIGRATION_NAME,
        2: "accepted_story_state_ledger",
        3: "scene_revision_history",
        4: "book_review_finding_ledger",
        5: "book_revision_branches",
        6: "book_revision_assessment_actions",
        7: "book_revision_action_authorizations",
        8: "book_revision_action_coordinators",
        9: "immutable_book_brief_history",
    }
    SQLITE_ROLLBACK_JOURNAL_MAGIC = bytes.fromhex("d9d505f920a163d7")

    @classmethod
    def _checksum(
        cls,
        authority: str,
        version: int = 1,
    ) -> str:
        name = cls.MIGRATION_NAMES[version]
        value = (
            f"{authority}:{version}:{name}"
        )
        return hashlib.sha256(value.encode("utf-8")).hexdigest()

    @staticmethod
    def _safe_root(data_root: str | Path | None) -> Path | None:
        if data_root is None:
            return None
        raw = Path(data_root).expanduser()
        if raw.is_symlink():
            raise SchemaMigrationError(
                "Migration data root must not be a symbolic link."
            )
        root = raw.resolve()
        if not root.is_dir():
            raise SchemaMigrationError(
                "Migration data root must be an existing directory."
            )
        return root

    @staticmethod
    def _ensure_database_file(path: Path, database: str) -> None:
        if path.is_symlink() or not path.is_file():
            raise SchemaMigrationError(
                f"Schema authority is missing or invalid: {database}"
            )

    @staticmethod
    def _connect_readonly(path: Path) -> sqlite3.Connection:
        connection = sqlite3.connect(
            f"file:{path.as_posix()}?mode=ro",
            uri=True,
            timeout=30.0,
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    @classmethod
    def _has_hot_rollback_journal(cls, path: Path) -> bool:
        journal = path.with_name(f"{path.name}-journal")
        if journal.is_symlink():
            return True
        try:
            if not journal.is_file() or journal.stat().st_size <= 512:
                return False
            with journal.open("rb") as handle:
                return handle.read(len(cls.SQLITE_ROLLBACK_JOURNAL_MAGIC)) == (
                    cls.SQLITE_ROLLBACK_JOURNAL_MAGIC
                )
        except OSError:
            # An unreadable sidecar must not be hidden behind a generic schema
            # error or trigger a recovery attempt during service startup.
            return True

    @staticmethod
    def _sha256_file(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    def recover_rollback_journal(
        self,
        *,
        data_root: str | Path,
        database: str,
        backup_dir: str | Path,
        offline_confirmed: bool = False,
        recovery_confirmed: bool = False,
    ) -> dict[str, object]:
        """Back up one authority DB and let SQLite recover its hot rollback journal."""

        if not offline_confirmed:
            raise SchemaMigrationError(
                "Offline maintenance must be explicitly confirmed before journal recovery."
            )
        if not recovery_confirmed:
            raise SchemaMigrationError(
                "SQLite rollback-journal recovery must be explicitly confirmed."
            )
        root = self._safe_root(data_root)
        if root is None:
            raise SchemaMigrationError("A valid schema data root is required.")
        authority = next(
            (item for item in AUTHORITIES if item.filename == database),
            None,
        )
        if authority is None:
            raise SchemaMigrationError(
                "Rollback-journal recovery only supports a named schema authority."
            )
        target = root / authority.filename
        self._ensure_database_file(target, authority.filename)
        journal = target.with_name(f"{target.name}-journal")
        if journal.is_symlink() or not journal.is_file():
            raise SchemaMigrationError(
                f"SQLite rollback journal is missing: {journal.name}"
            )
        for suffix in ("-wal", "-shm"):
            sidecar = target.with_name(f"{target.name}{suffix}")
            if sidecar.exists() or sidecar.is_symlink():
                raise SchemaMigrationError(
                    f"SQLite {suffix[1:].upper()} sidecar exists; refusing rollback-journal recovery."
                )

        requested_backup = Path(backup_dir).expanduser()
        if requested_backup.name in {"", ".", ".."}:
            raise SchemaMigrationError("A new dedicated backup directory is required.")
        try:
            backup_parent = requested_backup.parent.resolve(strict=True)
        except OSError as exc:
            raise SchemaMigrationError(
                "The parent directory for the journal recovery backup must exist."
            ) from exc
        backup = backup_parent / requested_backup.name
        if backup.exists() or backup.is_symlink():
            raise SchemaMigrationError(
                "Journal recovery backup directory already exists; refusing to overwrite it."
            )
        if backup in {root, target, journal}:
            raise SchemaMigrationError("Journal recovery backup path is unsafe.")

        before = {
            target.name: self._sha256_file(target),
            journal.name: self._sha256_file(journal),
        }
        try:
            backup.mkdir(mode=0o700)
            for source in (target, journal):
                destination = backup / source.name
                with source.open("rb") as reader, destination.open("xb") as writer:
                    for chunk in iter(lambda: reader.read(1024 * 1024), b""):
                        writer.write(chunk)
                    writer.flush()
                    os.fsync(writer.fileno())
                if self._sha256_file(destination) != before[source.name]:
                    raise SchemaMigrationError(
                        f"Journal recovery backup hash mismatch: {source.name}"
                    )
            if any(
                self._sha256_file(source) != before[source.name]
                for source in (target, journal)
            ):
                raise SchemaMigrationError(
                    "SQLite source changed while creating the recovery backup; no recovery was attempted."
                )
        except SchemaMigrationError:
            raise
        except OSError as exc:
            raise SchemaMigrationError(
                f"Could not create the journal recovery backup: {backup}"
            ) from exc

        manifest_path = backup / "recovery.json"
        manifest: dict[str, object] = {
            "format": "novelforge-sqlite-rollback-recovery",
            "format_version": 1,
            "authority": authority.key,
            "database": authority.filename,
            "backup_files": before,
            "offline_confirmed": True,
            "recovery_confirmed": True,
            "recovery_status": "backup_verified_recovery_not_started",
        }

        def persist_manifest() -> None:
            temporary = backup / f".recovery.json.tmp.{uuid.uuid4().hex}"
            encoded = (
                json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2)
                + "\n"
            )
            try:
                with temporary.open("x", encoding="utf-8", newline="\n") as handle:
                    handle.write(encoded)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temporary, manifest_path)
            finally:
                temporary.unlink(missing_ok=True)

        persist_manifest()
        try:
            with closing(sqlite3.connect(target, timeout=30.0)) as connection:
                connection.execute("PRAGMA busy_timeout = 30000")
                integrity = [
                    str(row[0])
                    for row in connection.execute("PRAGMA integrity_check")
                ]
                foreign_key_violations = [
                    tuple(row)
                    for row in connection.execute("PRAGMA foreign_key_check")
                ]
                schema_version = int(
                    connection.execute("PRAGMA user_version").fetchone()[0]
                )
            if integrity != ["ok"]:
                raise SchemaMigrationError(
                    "SQLite recovery completed but integrity_check did not pass; "
                    f"verified backup: {backup}"
                )
            if foreign_key_violations:
                raise SchemaMigrationError(
                    "SQLite recovery completed but foreign_key_check found violations; "
                    f"verified backup: {backup}"
                )
            if schema_version < self.LEGACY_VERSION or schema_version > self.CURRENT_VERSION:
                raise SchemaMigrationError(
                    "SQLite recovery completed but schema version is unsupported; "
                    f"verified backup: {backup}"
                )
            # The original startup failure occurs on this exact read-only gate.
            with closing(self._connect_readonly(target)) as connection:
                readonly_schema_version = int(
                    connection.execute("PRAGMA user_version").fetchone()[0]
                )
            if readonly_schema_version != schema_version:
                raise SchemaMigrationError(
                    "SQLite recovered schema version changed during read-only verification; "
                    f"verified backup: {backup}"
                )
        except SchemaMigrationError:
            manifest["recovery_status"] = "recovered_but_validation_failed"
            manifest["validation_error"] = "see command error; verified backup retained"
            persist_manifest()
            raise
        except sqlite3.DatabaseError as exc:
            manifest["recovery_status"] = "recovery_failed_or_validation_failed"
            manifest["validation_error"] = type(exc).__name__
            persist_manifest()
            raise SchemaMigrationError(
                "SQLite rollback-journal recovery or validation failed; "
                f"the verified raw backup was retained at {backup}"
            ) from exc

        database_after = self._sha256_file(target)
        journal_remaining = journal.exists()
        manifest.update(
            {
                "recovery_status": "recovered_and_verified",
                "schema_version": schema_version,
                "integrity_check": integrity,
                "foreign_key_violation_count": len(foreign_key_violations),
                "database_sha256_after": database_after,
                "journal_remaining": journal_remaining,
            }
        )
        persist_manifest()
        return {
            "operation": "recover-rollback-journal",
            "authority": authority.key,
            "database": authority.filename,
            "database_sha256_before": before[target.name],
            "database_sha256_after": database_after,
            "journal_sha256_before": before[journal.name],
            "journal_remaining": journal_remaining,
            "schema_version": schema_version,
            "integrity_check": integrity,
            "foreign_key_violation_count": len(foreign_key_violations),
            "backup_dir": str(backup),
            "recovery_status": manifest["recovery_status"],
        }

    @classmethod
    def _contract_error(
        cls,
        connection: sqlite3.Connection,
        authority: SchemaAuthority,
        *,
        full_integrity: bool,
        schema_version: int | None = None,
    ) -> str | None:
        if full_integrity:
            integrity = [
                str(row[0])
                for row in connection.execute("PRAGMA integrity_check")
            ]
            if integrity != ["ok"]:
                return "integrity_check_failed"
            if connection.execute("PRAGMA foreign_key_check").fetchone():
                return "foreign_key_check_failed"

        tables = {
            str(row[0])
            for row in connection.execute(
                "SELECT name FROM sqlite_master "
                "WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )
        }
        version_two_tables = {
            "chapter_state_deltas",
            "novel_state_snapshots",
            "manuscript_story_state_projections",
            "story_state_plans",
        }
        version_two_indexes = {
            "idx_story_snapshot_current",
            "idx_story_state_delta_replay",
            "idx_story_state_projection_status",
            "idx_story_state_plan_current",
        }
        version_three_tables = {
            "workflow_scene_revisions",
        }
        version_three_indexes = {
            "idx_workflow_scene_revisions_run",
        }
        version_four_tables = {
            "book_review_findings",
            "book_review_finding_events",
        }
        version_four_indexes = {
            "idx_book_review_findings_snapshot",
            "idx_book_review_finding_events",
        }
        version_five_tables = {"book_revision_branches"}
        version_five_indexes = {"idx_book_revision_branches_novel"}
        version_six_tables = {"book_revision_assessment_actions"}
        version_six_indexes = {"idx_book_revision_assessment_actions"}
        version_seven_tables = {"book_revision_action_authorizations"}
        version_seven_indexes = {"idx_book_revision_action_authorizations"}
        version_eight_tables = {"book_revision_action_coordinators"}
        version_eight_indexes = {
            "idx_book_revision_action_coordinators",
            "idx_book_revision_action_coordinators_worker",
        }
        version_nine_tables = {"book_brief_revisions", "book_brief_project_sources"}
        version_nine_indexes = {"idx_book_brief_revisions_time", "idx_book_brief_sources_revision"}
        required_tables = authority.required_columns.items()
        if authority.key == "novels" and schema_version is not None and schema_version < 2:
            required_tables = (
                (table, columns)
                for table, columns in required_tables
                if table not in version_two_tables
            )
        if authority.key == "workflow" and schema_version is not None and schema_version < 3:
            required_tables = (
                (table, columns)
                for table, columns in required_tables
                if table not in version_three_tables
            )
        if authority.key == "novels" and schema_version is not None and schema_version < 4:
            required_tables = (
                (table, columns)
                for table, columns in required_tables
                if table not in version_four_tables
            )
        if authority.key == "novels" and schema_version is not None and schema_version < 5:
            required_tables = (
                (table, columns)
                for table, columns in required_tables
                if table not in version_five_tables
            )
        if authority.key == "novels" and schema_version is not None and schema_version < 6:
            required_tables = (
                (table, columns)
                for table, columns in required_tables
                if table not in version_six_tables
            )
        if authority.key == "novels" and schema_version is not None and schema_version < 7:
            required_tables = (
                (table, columns)
                for table, columns in required_tables
                if table not in version_seven_tables
            )
        if authority.key == "novels" and schema_version is not None and schema_version < 8:
            required_tables = (
                (table, columns)
                for table, columns in required_tables
                if table not in version_eight_tables
            )
        if authority.key == "novels" and schema_version is not None and schema_version < 9:
            required_tables = (
                (table, columns) for table, columns in required_tables
                if table not in version_nine_tables
            )
        for table, required_columns in required_tables:
            if table not in tables:
                return f"missing_table:{table}"
            actual_columns = {
                str(row[1])
                for row in connection.execute(
                    f'PRAGMA table_info("{table}")'
                )
            }
            missing = sorted(required_columns - actual_columns)
            if missing:
                return f"missing_column:{table}.{missing[0]}"
        indexes = {
            str(row[0])
            for row in connection.execute(
                "SELECT name FROM sqlite_master "
                "WHERE type='index' AND name NOT LIKE 'sqlite_%'"
            )
        }
        required_indexes = authority.required_indexes
        if authority.key == "novels" and schema_version is not None and schema_version < 2:
            required_indexes = required_indexes - version_two_indexes
        if authority.key == "workflow" and schema_version is not None and schema_version < 3:
            required_indexes = required_indexes - version_three_indexes
        if authority.key == "novels" and schema_version is not None and schema_version < 4:
            required_indexes = required_indexes - version_four_indexes
        if authority.key == "novels" and schema_version is not None and schema_version < 5:
            required_indexes = required_indexes - version_five_indexes
        if authority.key == "novels" and schema_version is not None and schema_version < 6:
            required_indexes = required_indexes - version_six_indexes
        if authority.key == "novels" and schema_version is not None and schema_version < 7:
            required_indexes = required_indexes - version_seven_indexes
        if authority.key == "novels" and schema_version is not None and schema_version < 8:
            required_indexes = required_indexes - version_eight_indexes
        missing_indexes = sorted(required_indexes - indexes)
        if authority.key == "novels" and schema_version is not None and schema_version < 9:
            missing_indexes = sorted(set(missing_indexes) - version_nine_indexes)
        if missing_indexes:
            return f"missing_index:{missing_indexes[0]}"
        required_triggers = authority.required_triggers
        if authority.key == "novels" and schema_version is not None and schema_version < 9:
            required_triggers = frozenset()
        triggers = {str(row[0]) for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='trigger'"
        )}
        missing_triggers = sorted(required_triggers - triggers)
        if missing_triggers:
            return f"missing_trigger:{missing_triggers[0]}"
        return None

    @classmethod
    def _ledger_error(
        cls,
        connection: sqlite3.Connection,
        authority: SchemaAuthority,
        current_version: int,
    ) -> str | None:
        table = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name = ?",
            (cls.LEDGER_TABLE,),
        ).fetchone()
        if current_version == cls.LEGACY_VERSION:
            return (
                None
                if table is None
                else "migration_ledger_unexpected_for_legacy"
            )
        if table is None:
            return "migration_ledger_missing"
        rows = connection.execute(
            f"SELECT authority, version, name, checksum "
            f"FROM {cls.LEDGER_TABLE} ORDER BY version"
        ).fetchall()
        if len(rows) != current_version:
            return "migration_ledger_version_mismatch"
        expected_versions = list(range(1, current_version + 1))
        if [int(row["version"]) for row in rows] != expected_versions:
            return "migration_ledger_sequence_invalid"
        for row in rows:
            version = int(row["version"])
            expected_name = cls.MIGRATION_NAMES.get(version)
            if expected_name is None:
                return "migration_ledger_version_unknown"
            if (
                str(row["authority"]) != authority.key
                or str(row["name"]) != expected_name
                or str(row["checksum"])
                != cls._checksum(authority.key, version)
            ):
                return "migration_ledger_checksum_mismatch"
        return None

    def _authority_status(
        self,
        authority: SchemaAuthority,
        path: Path,
        *,
        full_integrity: bool = True,
    ) -> AuthorityMigrationStatus:
        if path.is_symlink() or not path.is_file():
            return AuthorityMigrationStatus(
                authority=authority.key,
                database=authority.filename,
                current_version=0,
                target_version=self.CURRENT_VERSION,
                state="missing",
                contract_valid=False,
                ledger_valid=False,
                detail="database_missing_or_invalid",
            )
        try:
            with closing(self._connect_readonly(path)) as connection:
                current_version = int(
                    connection.execute("PRAGMA user_version").fetchone()[0]
                )
                contract_error = self._contract_error(
                    connection,
                    authority,
                    full_integrity=full_integrity,
                    schema_version=current_version,
                )
                ledger_error = self._ledger_error(
                    connection,
                    authority,
                    current_version,
                )
        except sqlite3.DatabaseError:
            return AuthorityMigrationStatus(
                authority=authority.key,
                database=authority.filename,
                current_version=0,
                target_version=self.CURRENT_VERSION,
                state="schema_incomplete",
                contract_valid=False,
                ledger_valid=False,
                detail="database_invalid",
            )

        if current_version > self.CURRENT_VERSION:
            state = "unsupported_newer"
            detail = "database_version_is_newer_than_application"
        elif contract_error is not None:
            state = "schema_incomplete"
            detail = contract_error
        elif ledger_error is not None:
            state = "schema_incomplete"
            detail = ledger_error
        elif current_version == self.CURRENT_VERSION:
            state = "current"
            detail = None
        else:
            state = "upgrade_required"
            detail = None

        return AuthorityMigrationStatus(
            authority=authority.key,
            database=authority.filename,
            current_version=current_version,
            target_version=self.CURRENT_VERSION,
            state=state,
            contract_valid=contract_error is None,
            ledger_valid=ledger_error is None,
            detail=detail,
        )

    def _status(
        self,
        *,
        data_root: str | Path | None = None,
        full_integrity: bool,
    ) -> SchemaMigrationStatus:
        root = self._safe_root(data_root)
        statuses = [
            self._authority_status(
                authority,
                authority.resolve_path(root),
                full_integrity=full_integrity,
            )
            for authority in AUTHORITIES
        ]
        return SchemaMigrationStatus(
            target_version=self.CURRENT_VERSION,
            authorities=statuses,
            ready=all(item.state == "current" for item in statuses),
        )

    def status(
        self,
        *,
        data_root: str | Path | None = None,
    ) -> SchemaMigrationStatus:
        return self._status(
            data_root=data_root,
            full_integrity=True,
        )

    @staticmethod
    def _bootstrap_authority(
        authority: SchemaAuthority,
        path: Path,
    ) -> None:
        value = str(path)
        if authority.key == "novels":
            from app.manuscripts.storage import ManuscriptStorage
            from app.novels.storage import NovelProjectStorage

            NovelProjectStorage(value)
            ManuscriptStorage(value)
        elif authority.key == "workflow":
            from app.orchestrator.storage import NovelOrchestrationStorage
            from app.workflows.async_queue import WorkflowAsyncQueue

            WorkflowAsyncQueue(value)
            NovelOrchestrationStorage(value)
        elif authority.key == "memory":
            from app.memory.storage.sqlite import SQLiteMemoryStorage

            SQLiteMemoryStorage(value)
        elif authority.key == "external_knowledge":
            from app.knowledge.storage import SQLiteExternalKnowledgeStorage

            SQLiteExternalKnowledgeStorage(value)
        elif authority.key == "temporal_graph":
            from app.temporal_graph.storage import TemporalGraphStorage

            TemporalGraphStorage(value)
        else:
            raise SchemaMigrationError(
                f"Unknown schema authority: {authority.key}"
            )

    def _apply_version_1(
        self,
        connection: sqlite3.Connection,
        authority: SchemaAuthority,
    ) -> None:
        _ = connection, authority

    def _apply_version_2(
        self,
        connection: sqlite3.Connection,
        authority: SchemaAuthority,
    ) -> None:
        if authority.key != "novels":
            return
        from app.story_state.storage import STORY_STATE_SCHEMA_SQL

        for statement in STORY_STATE_SCHEMA_SQL.split(";"):
            if statement.strip():
                connection.execute(statement)
        manuscript_columns = {
            row["name"]
            for row in connection.execute(
                "PRAGMA table_info(manuscript_revisions)"
            ).fetchall()
        }
        if (
            manuscript_columns
            and "story_state_proposal_json" not in manuscript_columns
        ):
            connection.execute(
                "ALTER TABLE manuscript_revisions "
                "ADD COLUMN story_state_proposal_json TEXT"
            )

    def _apply_version_3(
        self,
        connection: sqlite3.Connection,
        authority: SchemaAuthority,
    ) -> None:
        if authority.key != "workflow":
            return
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS workflow_scene_revisions (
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
                    REFERENCES workflow_runs(run_id)
                    ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_workflow_scene_revisions_run
            ON workflow_scene_revisions(run_id, scene_order, retry_index);
            """
        )

    def _apply_version_4(
        self,
        connection: sqlite3.Connection,
        authority: SchemaAuthority,
    ) -> None:
        if authority.key != "novels":
            return
        connection.executescript(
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
                UNIQUE(novel_id, snapshot_token, code, path, evidence_digest)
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

    def _apply_version_5(
        self,
        connection: sqlite3.Connection,
        authority: SchemaAuthority,
    ) -> None:
        if authority.key != "novels":
            return
        connection.executescript(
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
            """
        )

    def _apply_version_6(
        self,
        connection: sqlite3.Connection,
        authority: SchemaAuthority,
    ) -> None:
        if authority.key != "novels":
            return
        connection.executescript(
            """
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

    def _apply_version_7(
        self,
        connection: sqlite3.Connection,
        authority: SchemaAuthority,
    ) -> None:
        if authority.key != "novels":
            return
        connection.executescript(
            """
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
            """
        )

    def _apply_version_8(
        self,
        connection: sqlite3.Connection,
        authority: SchemaAuthority,
    ) -> None:
        if authority.key != "novels":
            return
        connection.executescript(
            """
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

    def _apply_version_9(
        self,
        connection: sqlite3.Connection,
        authority: SchemaAuthority,
    ) -> None:
        if authority.key == "novels":
            from app.novels.storage import NovelProjectStorage

            # execute(), not executescript(): keep DDL and baseline in the migration transaction.
            NovelProjectStorage._initialize_book_brief_history(connection)

    def _upgrade_authority(
        self,
        authority: SchemaAuthority,
        path: Path,
    ) -> bool:
        try:
            connection = sqlite3.connect(path, timeout=30.0)
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("PRAGMA busy_timeout = 30000")
            connection.isolation_level = None
            connection.execute("BEGIN IMMEDIATE")
            current_version = int(
                connection.execute("PRAGMA user_version").fetchone()[0]
            )
            if current_version == self.CURRENT_VERSION:
                connection.rollback()
                return False
            if current_version < self.LEGACY_VERSION or current_version < 0:
                raise SchemaMigrationError(
                    f"Unsupported schema version: {authority.filename}"
                )
            if current_version not in range(
                self.LEGACY_VERSION,
                self.CURRENT_VERSION,
            ):
                raise SchemaMigrationError(
                    f"Unsupported schema version: {authority.filename}"
                )
            if current_version == self.LEGACY_VERSION:
                connection.execute(
                    f"""
                    CREATE TABLE {self.LEDGER_TABLE} (
                        authority TEXT NOT NULL,
                        version INTEGER NOT NULL,
                        name TEXT NOT NULL,
                        checksum TEXT NOT NULL,
                        applied_at TEXT NOT NULL,
                        application_version TEXT NOT NULL,
                        PRIMARY KEY(authority, version)
                    )
                    """
                )
            for version in range(current_version + 1, self.CURRENT_VERSION + 1):
                apply = getattr(self, f"_apply_version_{version}")
                apply(connection, authority)
                connection.execute(
                    f"INSERT INTO {self.LEDGER_TABLE} ("
                    "authority, version, name, checksum, applied_at, "
                    "application_version) VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        authority.key,
                        version,
                        self.MIGRATION_NAMES[version],
                        self._checksum(authority.key, version),
                        datetime.now(timezone.utc).isoformat(),
                        APP_VERSION,
                    ),
                )
            connection.execute(
                f"PRAGMA user_version = {self.CURRENT_VERSION}"
            )
            connection.commit()
            return True
        except SchemaMigrationError:
            if "connection" in locals():
                connection.rollback()
            raise
        except Exception as exc:
            if "connection" in locals():
                connection.rollback()
            raise SchemaMigrationError(
                f"Schema migration failed: {authority.filename}"
            ) from exc
        finally:
            if "connection" in locals():
                connection.close()

    def upgrade(
        self,
        *,
        data_root: str | Path,
        backup_dir: str | Path,
        offline_confirmed: bool = False,
    ) -> SchemaUpgradeResult:
        if not offline_confirmed:
            raise SchemaMigrationError(
                "Offline maintenance must be explicitly confirmed."
            )
        root = self._safe_root(data_root)
        assert root is not None
        from app.backup.service import BackupError, BackupService

        try:
            backup = BackupService().verify(backup_dir)
        except BackupError as exc:
            raise SchemaMigrationError(
                "A valid NovelForge backup is required before migration."
            ) from exc

        paths = {
            authority.key: authority.resolve_path(root)
            for authority in AUTHORITIES
        }
        for authority in AUTHORITIES:
            self._ensure_database_file(
                paths[authority.key],
                authority.filename,
            )
            status = self._authority_status(
                authority,
                paths[authority.key],
            )
            if status.state == "unsupported_newer":
                raise SchemaMigrationError(
                    f"Database is newer than this application: "
                    f"{authority.filename}"
                )
            if (
                status.current_version == self.CURRENT_VERSION
                and status.state != "current"
            ):
                raise SchemaMigrationError(
                    f"Current schema metadata is invalid: "
                    f"{authority.filename}"
                )

        for authority in AUTHORITIES:
            status = self._authority_status(
                authority,
                paths[authority.key],
            )
            if status.current_version == self.LEGACY_VERSION:
                self._bootstrap_authority(
                    authority,
                    paths[authority.key],
                )

        preflight = self.status(data_root=root)
        invalid = [
            item
            for item in preflight.authorities
            if item.state not in {"upgrade_required", "current"}
        ]
        if invalid:
            raise SchemaMigrationError(
                f"Schema preflight failed: {invalid[0].database} "
                f"({invalid[0].detail})"
            )

        upgraded: list[str] = []
        already_current: list[str] = []
        for authority in AUTHORITIES:
            changed = self._upgrade_authority(
                authority,
                paths[authority.key],
            )
            if changed:
                upgraded.append(authority.key)
            else:
                already_current.append(authority.key)

        verified = self.verify(data_root=root)
        return SchemaUpgradeResult(
            backup_id=backup.backup_id,
            target_version=self.CURRENT_VERSION,
            upgraded=upgraded,
            already_current=already_current,
            authorities=verified.authorities,
        )

    def verify(
        self,
        *,
        data_root: str | Path | None = None,
    ) -> SchemaMigrationStatus:
        result = self.status(data_root=data_root)
        invalid = [
            item for item in result.authorities if item.state != "current"
        ]
        if invalid:
            raise SchemaMigrationError(
                f"Schema verification failed: {invalid[0].database} "
                f"({invalid[0].state})"
            )
        return result

    def assert_no_newer_versions(self) -> None:
        for authority in AUTHORITIES:
            path = authority.resolve_path()
            if not path.exists():
                continue
            self._ensure_database_file(path, authority.filename)
            if self._has_hot_rollback_journal(path):
                raise SchemaMigrationError(
                    "Runtime SQLite rollback journal requires offline recovery: "
                    f"{authority.filename}. Stop all database writers, preserve the "
                    "database and journal, then use the explicitly confirmed "
                    "schema recover-rollback-journal command."
                )
            try:
                with closing(self._connect_readonly(path)) as connection:
                    version = int(
                        connection.execute(
                            "PRAGMA user_version"
                        ).fetchone()[0]
                    )
            except sqlite3.DatabaseError as exc:
                raise SchemaMigrationError(
                    f"Runtime schema is invalid: {authority.filename}"
                ) from exc
            if version > self.CURRENT_VERSION:
                raise SchemaMigrationError(
                    f"Runtime schema is newer than this application: "
                    f"{authority.filename}"
                )

    def assert_runtime_compatible(self) -> SchemaMigrationStatus:
        result = self._status(
            full_integrity=False,
        )
        incompatible = [
            item
            for item in result.authorities
            if item.state
            not in {"current", "upgrade_required"}
        ]
        if incompatible:
            item = incompatible[0]
            raise SchemaMigrationError(
                f"Runtime schema is incompatible: {item.database} "
                f"({item.state})"
            )
        return result
