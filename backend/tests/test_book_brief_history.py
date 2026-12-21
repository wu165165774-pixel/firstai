from __future__ import annotations

import hashlib
import sqlite3
from sqlite_test_utils import sqlite_connection
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.novels.briefs import BRIEF_HISTORY_TRIGGERS
from app.novels.schemas import BookBriefUpdate, NovelProjectCreate, NovelProjectUpdate
from app.novels.service import NovelProjectService
from app.novels.storage import (
    NovelProjectNotFoundError, NovelProjectStorage, NovelRevisionConflictError,
)


class BookBriefHistoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "novels.db"
        self.storage = NovelProjectStorage(str(self.path))
        self.service = NovelProjectService(self.storage)
        self.project = self.storage.create_project(NovelProjectCreate(
            user_id="writer", title="山河", premise="少年寻找故乡", target_word_count=80000,
        ))
        self.novel_id = self.project.novel_id

    def revisions(self, **kwargs):
        return self.storage.list_book_brief_revisions(self.novel_id, **kwargs)

    def source(self, revision):
        return self.storage.get_book_brief_project_source(self.novel_id, revision)

    def update(self, **kwargs):
        current = self.storage.get_project(self.novel_id)
        return self.storage.update_project(self.novel_id, NovelProjectUpdate(
            expected_revision=current.revision, **kwargs,
        ))

    def remove_history(self):
        # Only the temporary fixture is transformed into a pre-v9 DB.
        with sqlite_connection(self.path) as conn:
            for trigger in BRIEF_HISTORY_TRIGGERS:
                conn.execute(f"DROP TRIGGER {trigger}")
            conn.execute("DROP TABLE book_brief_project_sources")
            conn.execute("DROP TABLE book_brief_revisions")

    def test_create_has_independent_revision_and_source(self):
        brief = self.revisions()[0]
        self.assertEqual(brief.revision, 1)
        self.assertEqual(brief.source_project_revision, 1)
        self.assertEqual(brief.origin, "project_create")
        self.assertEqual(brief.snapshot, self.service.get_book_brief(self.novel_id))
        self.assertEqual(self.source(1).brief_revision, 1)
        self.assertEqual(self.source(1).content_hash, brief.content_hash)

    def test_typed_brief_update_preserves_previous_snapshot(self):
        original = self.revisions()[0].model_dump(mode="json")
        self.service.update_book_brief(self.novel_id, BookBriefUpdate(
            expected_project_revision=1, audience="成年读者", tones=["克制"],
            chapter_target_word_count=4000,
        ))
        history = self.revisions()
        self.assertEqual([r.revision for r in history], [2, 1])
        self.assertEqual(history[0].snapshot.estimated_chapter_count, 20)
        self.assertEqual(history[1].model_dump(mode="json"), original)

    def test_direct_project_changes_also_record_brief(self):
        self.update(title="山河新篇", constraints=["不重生"])
        self.assertEqual(self.revisions()[0].snapshot.title, "山河新篇")
        self.assertEqual(self.source(2).brief_revision, 2)

    def test_status_and_unrelated_metadata_reuse_content_revision(self):
        self.update(status="writing")
        self.update(metadata={"operator_note": "not author intent"})
        self.assertEqual(len(self.revisions()), 1)
        self.assertEqual([self.source(n).brief_revision for n in (1, 2, 3)], [1, 1, 1])
        self.assertEqual(self.revisions()[0].snapshot.project_revision, 1)
        self.assertEqual(self.service.get_book_brief(self.novel_id).project_revision, 3)

    def test_same_value_and_empty_patch_do_not_create_content_revision(self):
        self.update(title=self.project.title)
        self.storage.update_project(self.novel_id, NovelProjectUpdate(expected_revision=2))
        self.assertEqual(len(self.revisions()), 1)
        self.assertEqual(self.storage.get_project(self.novel_id).revision, 2)
        self.assertEqual(self.source(2).brief_revision, 1)
        with self.assertRaises(NovelProjectNotFoundError):
            self.source(3)

    def test_change_back_is_a_new_revision_not_historical_reuse(self):
        self.update(title="新标题")
        self.update(title=self.project.title)
        history = self.revisions()
        self.assertEqual([r.revision for r in history], [3, 2, 1])
        self.assertEqual(history[0].content_hash, history[2].content_hash)
        self.assertNotEqual(history[0].snapshot_hash, history[2].snapshot_hash)

    def test_pagination_is_newest_first(self):
        self.update(title="二")
        self.update(title="三")
        self.assertEqual([r.revision for r in self.revisions(limit=1, offset=1)], [2])
        self.assertEqual(self.revisions(offset=3), [])

    def test_stale_write_changes_neither_project_nor_history(self):
        self.update(title="二")
        with self.assertRaises(NovelRevisionConflictError):
            self.service.update_book_brief(self.novel_id, BookBriefUpdate(
                expected_project_revision=1, title="stale",
            ))
        self.assertEqual(self.storage.get_project(self.novel_id).title, "二")
        self.assertEqual(len(self.revisions()), 2)

    def test_record_failure_rolls_back_project_and_history(self):
        original = self.storage._record_book_brief

        def fail_after_insert(*args, **kwargs):
            original(*args, **kwargs)
            raise RuntimeError("injected after history write")

        with patch.object(self.storage, "_record_book_brief", side_effect=fail_after_insert):
            with self.assertRaisesRegex(RuntimeError, "injected"):
                self.update(title="rollback")
        self.assertEqual(self.storage.get_project(self.novel_id), self.project)
        self.assertEqual(len(self.revisions()), 1)
        with self.assertRaises(NovelProjectNotFoundError):
            self.source(2)

    def test_record_failure_rolls_back_project_creation(self):
        with patch.object(self.storage, "_record_book_brief", side_effect=RuntimeError("injected")):
            with self.assertRaises(RuntimeError):
                self.storage.create_project(NovelProjectCreate(user_id="writer", title="失败"))
        self.assertEqual(len(self.storage.list_projects()), 1)

    def test_concurrent_cas_has_exactly_one_winner(self):
        other = NovelProjectStorage(str(self.path))

        def write(storage):
            try:
                storage.update_project(self.novel_id, NovelProjectUpdate(expected_revision=1, title="并发"))
                return "ok"
            except NovelRevisionConflictError:
                return "conflict"

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(write, [self.storage, other]))
        self.assertCountEqual(results, ["ok", "conflict"])
        self.assertEqual(len(self.revisions()), 2)
        self.assertEqual(self.source(2).brief_revision, 2)

    def test_sql_mutation_of_history_and_sources_is_rejected(self):
        for table in ("book_brief_revisions", "book_brief_project_sources"):
            for sql in (f"UPDATE {table} SET novel_id=novel_id", f"DELETE FROM {table}"):
                with self.subTest(sql=sql), sqlite_connection(self.path) as conn:
                    with self.assertRaisesRegex(sqlite3.IntegrityError, "immutable"):
                        conn.execute(sql)
        self.assertEqual(len(self.revisions()), 1)

    def test_project_lifecycle_delete_can_cascade(self):
        with sqlite_connection(self.path) as conn:
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("DELETE FROM novel_projects WHERE novel_id=?", (self.novel_id,))
            for table in ("book_brief_revisions", "book_brief_project_sources"):
                self.assertEqual(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0)

    def test_reads_do_not_write_database(self):
        before = hashlib.sha256(self.path.read_bytes()).hexdigest()
        self.revisions()
        self.source(1)
        self.storage.get_book_brief_revision(self.novel_id, 1)
        self.assertEqual(hashlib.sha256(self.path.read_bytes()).hexdigest(), before)

    def test_missing_records_are_not_reconstructed(self):
        for novel, revision in ((self.novel_id, 99), ("missing", 1)):
            with self.assertRaises(NovelProjectNotFoundError):
                self.storage.get_book_brief_revision(novel, revision)

    def test_legacy_constructor_does_not_silently_migrate(self):
        self.remove_history()
        old = NovelProjectStorage(str(self.path))
        self.assertEqual(old.get_project(self.novel_id).revision, 1)
        with self.assertRaisesRegex(NovelRevisionConflictError, "explicit schema v9"):
            old.list_book_brief_revisions(self.novel_id)
        with self.assertRaises(NovelRevisionConflictError):
            self.update(title="blocked")
        self.assertEqual(old.get_project(self.novel_id), self.project)

    def test_missing_immutable_trigger_fails_closed(self):
        with sqlite_connection(self.path) as conn:
            conn.execute("DROP TRIGGER trg_book_brief_sources_immutable_update")
        with self.assertRaisesRegex(NovelRevisionConflictError, "triggers"):
            self.update(title="blocked")

    def test_corrupt_snapshot_is_a_domain_conflict(self):
        with sqlite_connection(self.path) as conn:
            conn.execute("DROP TRIGGER trg_book_brief_revisions_immutable_update")
            conn.execute("UPDATE book_brief_revisions SET snapshot_json='{' ")
            # Restore the trigger so only the snapshot integrity gate is tested.
            from app.novels.briefs import BRIEF_HISTORY_STATEMENTS
            for statement in BRIEF_HISTORY_STATEMENTS:
                conn.execute(statement)
        with self.assertRaisesRegex(NovelRevisionConflictError, "snapshot"):
            self.revisions()

    def test_wrong_hash_is_a_domain_conflict(self):
        with sqlite_connection(self.path) as conn:
            conn.execute("DROP TRIGGER trg_book_brief_revisions_immutable_update")
            conn.execute("UPDATE book_brief_revisions SET content_hash='wrong'")
            from app.novels.briefs import BRIEF_HISTORY_STATEMENTS
            for statement in BRIEF_HISTORY_STATEMENTS:
                conn.execute(statement)
        with self.assertRaisesRegex(NovelRevisionConflictError, "integrity"):
            self.source(1)

    def test_api_read_envelopes_pagination_and_missing(self):
        from app.api.v1 import novels
        with patch.object(novels, "service", self.service):
            app = FastAPI()
            app.include_router(novels.router, prefix="/api/v1")
            with TestClient(app) as client:
                base = f"/api/v1/novels/{self.novel_id}/book-brief"
                self.assertEqual(client.get(f"{base}/revisions").json()["data"][0]["revision"], 1)
                self.assertEqual(client.get(f"{base}/revisions/1").json()["data"]["snapshot"]["title"], "山河")
                self.assertEqual(client.get(f"{base}/sources/1").json()["data"]["brief_revision"], 1)
                self.assertEqual(client.get(f"{base}/revisions?offset=1").json()["data"], [])
                for suffix in ("revisions/99", "sources/99"):
                    self.assertEqual(client.get(f"{base}/{suffix}").status_code, 404)
                self.assertEqual(client.get(f"{base}/revisions?limit=101").status_code, 422)
                self.remove_history()
                self.assertEqual(client.get(f"{base}/revisions").status_code, 409)
                self.assertEqual(client.patch(f"/api/v1/novels/{self.novel_id}", json={"title": "blocked"}).status_code, 409)
                self.assertEqual(client.post("/api/v1/novels", json={"user_id": "writer", "title": "blocked"}).status_code, 409)
