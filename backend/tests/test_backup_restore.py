import io
import json
import sqlite3
from sqlite_test_utils import sqlite_connection
import tempfile
import unittest

from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import faiss
import numpy as np

from app.backup.cli import main as backup_cli_main
from app.backup.schemas import BackupManifest
from app.backup.service import (
    BackupError,
    BackupService,
)


class BackupRestoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.data_root = self.root / "data"
        self.output_root = self.root / "backups"
        self.data_root.mkdir()
        self._create_authoritative_data()
        self.service = BackupService()

    def tearDown(self) -> None:
        self.temp.cleanup()

    def _create_authoritative_data(self) -> None:
        for index, name in enumerate(BackupService.SQLITE_FILES, start=1):
            path = self.data_root / name
            with sqlite_connection(path) as conn:
                conn.execute(
                    "CREATE TABLE sample (id INTEGER PRIMARY KEY, value TEXT)"
                )
                conn.execute(
                    "INSERT INTO sample(value) VALUES (?)",
                    (f"value-{index}",),
                )
                conn.execute(f"PRAGMA user_version = {index}")

        vector_root = self.data_root / "vector_db"
        vector_root.mkdir()
        memory_index = faiss.IndexFlatIP(4)
        memory_index.add(
            np.array([[1.0, 0.0, 0.0, 0.0]], dtype="float32")
        )
        faiss.write_index(memory_index, str(vector_root / "memory.index"))
        (vector_root / "memory_ids.json").write_text(
            '{"0":"memory-1"}',
            encoding="utf-8",
        )
        knowledge_index = faiss.IndexFlatIP(4)
        knowledge_index.add(
            np.array([[0.0, 1.0, 0.0, 0.0]], dtype="float32")
        )
        faiss.write_index(
            knowledge_index,
            str(vector_root / "external_knowledge.index"),
        )
        (vector_root / "external_knowledge_ids.json").write_text(
            '{"0":"chunk-1"}',
            encoding="utf-8",
        )
        (self.data_root / "unrelated.log").write_text(
            "must not be backed up",
            encoding="utf-8",
        )

    def _backup(self) -> Path:
        return self.service.create(
            data_root=self.data_root,
            output_root=self.output_root,
            backup_id="backup-test",
            offline_confirmed=True,
        ).backup_dir

    def test_create_requires_explicit_offline_confirmation(self) -> None:
        with self.assertRaisesRegex(BackupError, "explicitly confirmed"):
            self.service.create(
                data_root=self.data_root,
                output_root=self.output_root,
                backup_id="not-confirmed",
            )

    def _create_blueprint_run(self, filename: str):
        from app.blueprints.schemas import BlueprintGenerateRequest, BlueprintSourceRevisions
        from app.blueprints.storage import BlueprintRunStorage
        from app.novels.schemas import BookBrief

        path = self.data_root / filename
        storage = BlueprintRunStorage(db_path=str(path))
        brief = BookBrief(
            novel_id="novel-1", project_revision=2, title="恢复检查",
            genre="悬疑", premise="调查一次事故", language="zh-CN",
            target_word_count=80000, is_ready_for_outline=True,
            updated_at="2026-11-28T00:00:00Z",
        )
        run, reused = storage.create(
            novel_id=brief.novel_id, user_id="author-1", book_brief=brief,
            source_revisions=BlueprintSourceRevisions(
                project_revision=2, story_bible_revision=1, novel_plan_revision=1,
            ),
            request=BlueprintGenerateRequest(user_id="author-1"),
            idempotency_key="recoverable-blueprint",
        )
        self.assertFalse(reused)
        return run

    def test_backup_restore_preserves_real_blueprint_checkpoint_and_events(self) -> None:
        from app.blueprints.storage import BlueprintRunStorage

        run = self._create_blueprint_run("blueprint_runs.db")
        backup = self._backup()
        self.assertEqual(self.service.verify(backup).checked_files, 10)
        restored_root = self.root / "with-blueprint"
        self.service.restore(backup_dir=backup, target_root=restored_root, execute=True)
        restored = BlueprintRunStorage(db_path=str(restored_root / "blueprint_runs.db"))
        self.assertEqual(
            restored.get(run.novel_id, run.run_id, run.user_id).model_dump(),
            run.model_dump(),
        )
        replay, reused = restored.create(
            novel_id=run.novel_id, user_id=run.user_id, book_brief=run.book_brief,
            source_revisions=run.source_revisions, request=run.request,
            idempotency_key="recoverable-blueprint",
        )
        self.assertTrue(reused)
        self.assertEqual(replay.run_id, run.run_id)

    def test_custom_blueprint_filename_is_normalized_without_losing_checkpoint(self) -> None:
        from app.blueprints.storage import BlueprintRunStorage

        run = self._create_blueprint_run("blueprint_runs_20261128T051920.db")
        result = self.service.create(
            data_root=self.data_root, output_root=self.output_root,
            backup_id="custom-blueprint", offline_confirmed=True,
            blueprint_db_path="blueprint_runs_20261128T051920.db",
        )
        self.assertTrue((result.backup_dir / "files" / "blueprint_runs.db").is_file())
        self.assertNotIn(str(self.data_root), result.manifest.model_dump_json())
        restored_root = self.root / "custom-restored"
        self.service.restore(backup_dir=result.backup_dir, target_root=restored_root, execute=True)
        restored = BlueprintRunStorage(db_path=str(restored_root / "blueprint_runs.db"))
        self.assertEqual(restored.get(run.novel_id, run.run_id, run.user_id).model_dump(), run.model_dump())

    def test_explicit_blueprint_must_exist_and_stay_inside_data_root(self) -> None:
        for candidate in (self.root / "outside.db", self.data_root / "missing.db", self.data_root / "novels.db"):
            with self.subTest(path=candidate):
                with self.assertRaises(BackupError):
                    self.service.create(
                        data_root=self.data_root, output_root=self.output_root,
                        backup_id="rejected", offline_confirmed=True,
                        blueprint_db_path=candidate,
                    )
        self.assertFalse(self.output_root.exists())

    def test_tampered_blueprint_backup_cannot_be_restored(self) -> None:
        self._create_blueprint_run("blueprint_runs.db")
        backup = self._backup()
        with sqlite_connection(backup / "files" / "blueprint_runs.db") as conn:
            conn.execute("UPDATE blueprint_runs SET status = 'cancelled'")
        target = self.root / "must-not-restore"
        with self.assertRaisesRegex(BackupError, "checksum|size mismatch"):
            self.service.restore(backup_dir=backup, target_root=target, execute=True)
        self.assertFalse(target.exists())

    def test_cli_includes_custom_blueprint_database(self) -> None:
        self._create_blueprint_run("candidate.db")
        captured = io.StringIO()
        with redirect_stdout(captured):
            exit_code = backup_cli_main([
                "create", "--data-root", str(self.data_root),
                "--output-root", str(self.output_root), "--backup-id", "cli-candidate",
                "--blueprint-db", "candidate.db", "--confirm-offline",
            ])
        self.assertEqual(exit_code, 0)
        self.assertEqual(json.loads(captured.getvalue())["checked_files"], 10)
        self.assertTrue((self.output_root / "cli-candidate" / "files" / "blueprint_runs.db").is_file())

    def test_create_captures_authorities_and_manifest_only(self) -> None:
        backup_dir = self._backup()
        manifest = BackupManifest.model_validate_json(
            (backup_dir / "manifest.json").read_text(encoding="utf-8")
        )

        self.assertEqual(manifest.consistency_mode, "offline_required")
        self.assertEqual(len(manifest.files), 9)
        self.assertNotIn(str(self.data_root), manifest.model_dump_json())
        self.assertEqual(
            {item.relative_path for item in manifest.files},
            {
                *BackupService.SQLITE_FILES,
                *BackupService.FAISS_FILES,
            },
        )
        self.assertFalse(
            (backup_dir / "files" / "unrelated.log").exists()
        )
        sqlite_entries = [
            item for item in manifest.files if item.kind == "sqlite"
        ]
        self.assertEqual(
            [item.sqlite_user_version for item in sqlite_entries],
            [1, 2, 3, 4, 5],
        )
        index_entries = [
            item for item in manifest.files if item.kind == "faiss_index"
        ]
        self.assertEqual(
            [
                (item.faiss_dimension, item.faiss_count)
                for item in index_entries
            ],
            [(4, 1), (4, 1)],
        )
        self.assertTrue(self.service.verify(backup_dir).valid)

    def test_create_falls_back_when_directory_replace_is_unsupported(
        self,
    ) -> None:
        with patch(
            "app.backup.service.os.replace",
            side_effect=OSError("directory rename unsupported"),
        ):
            backup_dir = self._backup()

        self.assertTrue((backup_dir / "manifest.json").is_file())
        self.assertTrue(self.service.verify(backup_dir).valid)

    def test_verify_detects_changed_or_extra_files(self) -> None:
        backup_dir = self._backup()
        target = backup_dir / "files" / "vector_db" / "memory.index"
        target.write_bytes(b"tampered")

        with self.assertRaisesRegex(
            BackupError,
            "size mismatch|checksum",
        ):
            self.service.verify(backup_dir)

        source = self.data_root / "vector_db" / "memory.index"
        target.write_bytes(source.read_bytes())
        (backup_dir / "files" / "extra.txt").write_text(
            "extra",
            encoding="utf-8",
        )
        with self.assertRaisesRegex(BackupError, "unmanifested"):
            self.service.verify(backup_dir)

    def test_restore_defaults_to_dry_run_then_restores_new_root(self) -> None:
        backup_dir = self._backup()
        restore_root = self.root / "restored"

        dry_run = self.service.restore(
            backup_dir=backup_dir,
            target_root=restore_root,
        )
        self.assertTrue(dry_run.dry_run)
        self.assertFalse(restore_root.exists())

        restored = self.service.restore(
            backup_dir=backup_dir,
            target_root=restore_root,
            execute=True,
        )
        self.assertFalse(restored.dry_run)
        self.assertEqual(restored.restored_files, 9)
        with sqlite_connection(restore_root / "novels.db") as conn:
            value = conn.execute("SELECT value FROM sample").fetchone()[0]
        self.assertEqual(value, "value-1")
        self.assertEqual(
            faiss.read_index(
                str(restore_root / "vector_db" / "memory.index")
            ).ntotal,
            1,
        )

    def test_restore_refuses_existing_target(self) -> None:
        backup_dir = self._backup()
        restore_root = self.root / "existing"
        restore_root.mkdir()

        with self.assertRaisesRegex(BackupError, "must not exist"):
            self.service.restore(
                backup_dir=backup_dir,
                target_root=restore_root,
                execute=True,
            )

    def test_partial_faiss_pair_is_rejected(self) -> None:
        (
            self.data_root
            / "vector_db"
            / "external_knowledge_ids.json"
        ).unlink()
        with self.assertRaisesRegex(BackupError, "incomplete FAISS pair"):
            self.service.create(
                data_root=self.data_root,
                output_root=self.output_root,
                backup_id="partial-index",
                offline_confirmed=True,
            )

    def test_faiss_count_must_match_mapping(self) -> None:
        (self.data_root / "vector_db" / "memory_ids.json").write_text(
            "{}",
            encoding="utf-8",
        )
        with self.assertRaisesRegex(BackupError, "count does not match"):
            self.service.create(
                data_root=self.data_root,
                output_root=self.output_root,
                backup_id="count-mismatch",
                offline_confirmed=True,
            )

    def test_manifest_path_traversal_is_rejected(self) -> None:
        backup_dir = self._backup()
        manifest_path = backup_dir / "manifest.json"
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
        payload["files"][0]["relative_path"] = "../outside.db"
        manifest_path.write_text(json.dumps(payload), encoding="utf-8")

        with self.assertRaisesRegex(BackupError, "manifest"):
            self.service.verify(backup_dir)

    def test_manifest_cannot_omit_an_authoritative_database(self) -> None:
        backup_dir = self._backup()
        manifest_path = backup_dir / "manifest.json"
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
        payload["files"] = [
            item
            for item in payload["files"]
            if item["relative_path"] != "novels.db"
        ]
        (backup_dir / "files" / "novels.db").unlink()
        manifest_path.write_text(json.dumps(payload), encoding="utf-8")

        with self.assertRaisesRegex(BackupError, "SQLite authority"):
            self.service.verify(backup_dir)

    def test_missing_faiss_pair_is_marked_for_rebuild(self) -> None:
        vector_root = self.data_root / "vector_db"
        (vector_root / "external_knowledge.index").unlink()
        (vector_root / "external_knowledge_ids.json").unlink()

        result = self.service.create(
            data_root=self.data_root,
            output_root=self.output_root,
            backup_id="rebuild-index",
            offline_confirmed=True,
        )
        self.assertEqual(
            result.manifest.rebuild_required,
            ["external_knowledge_vector"],
        )
        self.assertEqual(result.verification.checked_files, 7)

    def test_cli_create_verify_and_restore_dry_run(self) -> None:
        output = io.StringIO()
        with redirect_stdout(output):
            exit_code = backup_cli_main(
                [
                    "create",
                    "--data-root",
                    str(self.data_root),
                    "--output-root",
                    str(self.output_root),
                    "--backup-id",
                    "cli-backup",
                    "--confirm-offline",
                ]
            )
        self.assertEqual(exit_code, 0)
        created = json.loads(output.getvalue())
        self.assertEqual(created["operation"], "create")
        self.assertEqual(created["checked_files"], 9)

        backup_dir = self.output_root / "cli-backup"
        output = io.StringIO()
        with redirect_stdout(output):
            exit_code = backup_cli_main(["verify", str(backup_dir)])
        self.assertEqual(exit_code, 0)
        self.assertTrue(json.loads(output.getvalue())["valid"])

        restore_root = self.root / "cli-restore"
        output = io.StringIO()
        with redirect_stdout(output):
            exit_code = backup_cli_main(
                [
                    "restore",
                    str(backup_dir),
                    "--target-root",
                    str(restore_root),
                ]
            )
        self.assertEqual(exit_code, 0)
        self.assertTrue(json.loads(output.getvalue())["dry_run"])
        self.assertFalse(restore_root.exists())


if __name__ == "__main__":
    unittest.main()
