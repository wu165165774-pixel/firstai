from __future__ import annotations

import copy
import hashlib
import json
import sqlite3
from sqlite_test_utils import sqlite_connection
import tempfile
import unittest
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock

from scripts.r8_blueprint_evidence import (
    edition_evidence_lock, load_edition_resume_evidence,
    load_edition_terminal_recovery_source, save_edition_evidence,
)
from scripts.r8_edition_resume import chapter_generation_attempt_count
from scripts.r8_edition_state_recovery import (
    derive_recovery_checkpoint, validate_recorded_acceptances,
)


class EditionStateRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        (self.root / "evidence").mkdir()
        self.source = self.root / "evidence" / "terminal.json"
        expiry = datetime.now(timezone.utc) + timedelta(hours=1)
        self.policy = NS(production_mode="authorized_auto", authorization_id="grant",
                         authorization_revision=1, authorization_expires_at=expiry,
                         model="deepseek-flash")
        step = NS(sequence_no=1, chapter_number=1, status="accepted", accepted_revision=6,
                  candidate_revision=6, workflow_run_id="review2", manuscript_chapter_id="manuscript",
                  chapter_plan_id="plan", chapter_plan_revision=1, arc_id="arc", arc_revision=1)
        self.detail = NS(novel_id="novel", user_id="owner", orchestration_id="orchestration",
                         status="ready", revision=14, accepted_chapters=1, current_sequence_no=2,
                         workflow=self.policy, steps=[step], events=[NS(
                             event_type="chapter_auto_accepted", chapter_sequence_no=1, payload={
                                 "accepted_revision": 6, "workflow_run_id": "review2",
                                 "acceptance_mode": "authorized_auto", "authorization_id": "grant",
                                 "authorization_revision": 1, "authorization_expires_at": expiry.isoformat(),
                             })])
        text = "正文逐字不变，人物首次出场。"
        self.revision = NS(revision=6, content=text, content_hash=hashlib.sha256(text.encode()).hexdigest(),
                           source_workflow_run_id="review2", source_chapter_plan_id="plan",
                           source_chapter_plan_revision=1, source_story_arc_id="arc",
                           source_story_arc_revision=1, source_project_revision=2,
                           source_story_bible_revision=3, source_novel_plan_revision=2,
                           candidate_facts=["original"])
        self.manuscripts = Mock()
        self.manuscripts.workflow_storage.get_run.return_value = {
            "run_id": "review2", "novel_id": "novel", "user_id": "owner",
            "execution_status": "succeeded", "workflow_status": "completed",
            "workflow_type": "state_reassessment", "quality_gate_passed": True, "latest_content": text,
            "result": {"final_content": text},
        }
        self.manuscripts.get_chapter.return_value = NS(
            chapter=NS(accepted_revision=6), accepted=self.revision,
        )
        self.before = copy.deepcopy(self.revision)
        self.before.revision = 5
        self.before.source_workflow_run_id = "production"
        self.manuscripts.get_revision.side_effect = lambda novel, chapter, revision: (
            self.before if revision == 5 else self.revision)
        self.detail.events.append(NS(
            event_type="state_rebind_applied", chapter_sequence_no=1, payload={
                "source_step": {"accepted_revision": 5}, "accepted_revision": 6,
                "source_content_sha256": self.revision.content_hash,
            },
        ))
        self.manuscripts.storage.get_fact_projection.return_value = NS(status="completed")
        self.manuscripts.has_incomplete_fact_projections.return_value = False
        self.story = Mock()
        self.story.storage.find_projection_job.return_value = NS(status="completed")
        self.binding = {"novel_id": "novel", "workflow": {"max_chapter_attempts": 3},
                        "runner_sources": {"edition_runner_sha256": "a" * 64}}
        self.parent = {
            "schema_version": 2, "run_binding": copy.deepcopy(self.binding),
            "run_binding_sha256": self.digest(self.binding), "novel_id": "novel", "user_id": "owner",
            "idempotency_key": "stable-key", "orchestration_id": "orchestration",
            "workflow": {"max_chapter_attempts": 3}, "source_project_revision": 2,
            "source_story_bible_revision": 3, "source_novel_plan_revision": 2,
            "production_authorization": {"authorization_id": "grant", "authorization_revision": 1,
                                         "authorization_expires_at": expiry.isoformat()},
            "result": "blocked", "checkpoint_status": "terminal_blocked", "finished_at": "earlier",
            "terminal_error": "story_state_overdue", "edition": None, "exports": {},
            "events": [{"stage": "historical_failure"}], "accepted_chapters": [{
                "sequence_no": 1, "manuscript_chapter_id": "manuscript", "accepted_revision": 5,
            }], "chapter_runs": [{"sequence_no": 1, "chapter_number": 1,
                                      "workflow_run_id": "production", "workflow_attempt": 1}],
        }
        self.db_path = self.root / "workflows.db"
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE workflow_runs(run_id TEXT, root_run_id TEXT, parent_run_id TEXT,
                    novel_id TEXT, user_id TEXT, request_json TEXT, result_json TEXT,
                    execution_status TEXT, workflow_status TEXT, quality_gate_passed INTEGER,
                    workflow_type TEXT, latest_content TEXT, error TEXT, created_at TEXT);
                CREATE TABLE workflow_run_jobs(run_id TEXT, attempt_count INTEGER, queue_status TEXT);
                CREATE TABLE novel_orchestrations(orchestration_id TEXT, revision INTEGER, idempotency_key TEXT);
                INSERT INTO novel_orchestrations VALUES ('orchestration',14,'stable-key');
            """)
            for number, run_id in enumerate(("production", "review1", "review2")):
                request = {"provider": "deepseek", "model": "deepseek-flash", "chapter_plan_id": "plan",
                           "chapter_plan_revision": 1, "metadata": {"orchestration_id": "orchestration",
                                                                    "orchestration_sequence_no": 1}}
                db.execute("INSERT INTO workflow_runs VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
                    run_id, "production", None if not number else "production", "novel", "owner",
                    json.dumps(request), "{}", "failed" if number == 1 else "succeeded",
                    "completed", int(number != 1), "chapter_production" if not number else "state_reassessment",
                    text, None, str(number),
                ))
                if number == 0:
                    db.execute("INSERT INTO workflow_run_jobs VALUES (?,1,'completed')", (run_id,))
        self.storage = NS(_connect=self.connect)
        self.seal()

    @staticmethod
    def digest(value):
        return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                         separators=(",", ":")).encode()).hexdigest()

    @contextmanager
    def connect(self):
        with sqlite_connection(self.db_path) as db:
            db.row_factory = sqlite3.Row
            yield db

    def seal(self):
        save_edition_evidence(self.source, self.parent, create_only=not self.source.exists())
        self.sha = hashlib.sha256(self.source.read_bytes()).hexdigest()
        self.output = self.root / "evidence" / f"edition_recovered_{self.sha}.json"

    def derive(self, **overrides):
        kwargs = dict(parent=self.parent, current_binding=self.binding, detail=self.detail,
                      expected_revision=14, manuscripts=self.manuscripts, story_state=self.story,
                      run_storage=self.storage, source_path=self.source, parent_sha256=self.sha,
                      output=self.output, root=self.root, confirm=True)
        kwargs.update(overrides)
        return derive_recovery_checkpoint(**kwargs)

    def test_legacy_null_result_needs_sealed_derived_failure_and_exact_freeze_event(self):
        self.parent.update(
            result=None, state_recovery={"parent_sha256": "a"*64},
            terminal_error="failed edit", orchestration_terminal={"status": "failed", "error": "failed edit"},
            events=[{"stage": "edition_freeze_blocked", "orchestration_status": "failed",
                     "runner_result": None, "blockers": ["orchestration_failed"]}],
        )
        def read_parent():
            self.seal()
            return load_edition_terminal_recovery_source(
                self.root, self.source, expected_sha256=self.sha, output=self.output, confirm=True,
            )
        self.assertIsNone(read_parent()["result"])
        for key, value in (("result", "pass"), ("state_recovery", None), ("terminal_error", "other"),
                           ("events", []), ("events", [{"stage": "edition_freeze_blocked"}]),
                           ("edition", {"id": "already-frozen"}), ("finished_at", None)):
            old = self.parent[key]
            with self.subTest(key=key), self.assertRaises(RuntimeError):
                self.parent[key] = value
                read_parent()
            self.parent[key] = old

    def test_recovery_preserves_parent_history_and_counts_failed_reviews(self):
        before = self.source.read_bytes()
        self.binding["runner_sources"]["edition_runner_sha256"] = "b" * 64
        checkpoint = self.derive()
        self.assertEqual(self.source.read_bytes(), before)
        self.assertEqual(checkpoint["events"][0], self.parent["events"][0])
        self.assertEqual(checkpoint["state_recovery"]["parent_accepted_chapters"], self.parent["accepted_chapters"])
        self.assertEqual(checkpoint["accepted_chapters"][0]["accepted_revision"], 6)
        self.assertEqual(chapter_generation_attempt_count(checkpoint["chapter_runs"], 1), 3)
        self.assertEqual(load_edition_resume_evidence(self.output)["idempotency_key"], "stable-key")
        with self.assertRaisesRegex(RuntimeError, "Terminal"):
            load_edition_resume_evidence(self.source)
        self.manuscripts.accept_revision.assert_not_called()
        with self.assertRaisesRegex(RuntimeError, "already exists"):
            self.derive()

    def test_binding_changes_other_than_explicit_source_upgrade_are_rejected(self):
        self.binding["novel_id"] = "another"
        with self.assertRaisesRegex(RuntimeError, "frozen run binding"):
            self.derive()
        self.assertFalse(self.output.exists())

    def test_expected_revision_owner_and_ready_state_are_required(self):
        for key, value in (("revision", 15), ("user_id", "other"), ("status", "paused")):
            detail = copy.deepcopy(self.detail)
            setattr(detail, key, value)
            with self.subTest(key=key), self.assertRaisesRegex(RuntimeError, "exact ready"):
                self.derive(detail=detail)

    def test_revoked_or_expired_authorization_is_rejected(self):
        self.policy.production_mode = "supervised"
        with self.assertRaisesRegex(RuntimeError, "authorization changed"):
            self.derive()
        self.policy.production_mode = "authorized_auto"
        self.parent["production_authorization"]["authorization_expires_at"] = (
            datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
        self.seal()
        with self.assertRaisesRegex(RuntimeError, "expired"):
            self.derive()

    def test_queue_retries_cannot_be_hidden_to_clear_budget(self):
        with self.connect() as db:
            db.execute("UPDATE workflow_run_jobs SET attempt_count=2")
        with self.assertRaisesRegex(RuntimeError, "cumulative"):
            self.derive()

    def test_legacy_counter_reset_does_not_hide_immutable_queue_claims(self):
        with self.connect() as db:
            db.execute("CREATE TABLE workflow_run_events(run_id TEXT, event_type TEXT)")
            db.executemany("INSERT INTO workflow_run_events VALUES (?,?)",
                           [("production", "run_claimed")] * 2)
        with self.assertRaisesRegex(RuntimeError, "cumulative"):
            self.derive()

    def test_active_missing_or_wrong_lineage_is_rejected(self):
        for sql in ("UPDATE workflow_runs SET execution_status='running' WHERE run_id='review1'",
                    "DELETE FROM workflow_runs WHERE run_id='production'",
                    "UPDATE workflow_runs SET root_run_id='missing' WHERE run_id='review2'"):
            with self.subTest(sql=sql), self.connect() as db:
                db.execute("SAVEPOINT scenario")
                db.execute(sql)
                # The helper opens a second read connection; commit the fixture
                # mutation, then restore it from the original rows below.
                db.commit()
                with self.assertRaises(RuntimeError):
                    self.derive()
            # Each scenario is independent and the fixture is entirely temporary.
            self.tearDown_fixture_and_rebuild()

    def test_detached_cyclic_and_cross_root_attempts_cannot_be_reused(self):
        from app.workflows.attempts import lineage_attempts

        for sql in (
            "UPDATE workflow_runs SET parent_run_id=NULL WHERE run_id='review1'",
            "UPDATE workflow_runs SET parent_run_id=run_id WHERE run_id='review1'",
            "UPDATE workflow_runs SET parent_run_id=CASE run_id WHEN 'review1' THEN 'review2' "
            "ELSE 'review1' END WHERE run_id!='production'",
            "UPDATE workflow_runs SET root_run_id='review1', parent_run_id=NULL, "
            "workflow_type='chapter_production' WHERE run_id='review1'; "
            "UPDATE workflow_runs SET parent_run_id='review1' WHERE run_id='review2'",
        ):
            with self.subTest(sql=sql), self.connect() as db:
                db.executescript(sql)
                db.commit()
                with self.assertRaisesRegex(ValueError, "lineage"):
                    lineage_attempts(db, {"production", "review1"})
                with self.assertRaisesRegex(RuntimeError, "lineage"):
                    self.derive()
                self.assertFalse(self.output.exists())
            self.tearDown_fixture_and_rebuild()

    def test_recovery_rejects_drift_from_checkpointed_root(self):
        self.parent["chapter_runs"][0]["root_run_id"] = "different"
        self.seal()
        with self.assertRaisesRegex(RuntimeError, "changed root"):
            self.derive()

    def tearDown_fixture_and_rebuild(self):
        self.temp.cleanup()
        self.setUp()

    def test_projection_body_and_source_drift_block_recovery(self):
        self.manuscripts.has_incomplete_fact_projections.return_value = True
        with self.assertRaisesRegex(RuntimeError, "fact_projection_unsettled"):
            self.derive()
        self.manuscripts.has_incomplete_fact_projections.return_value = False
        self.story.storage.find_projection_job.return_value = NS(status="pending")
        with self.assertRaisesRegex(RuntimeError, "projections"):
            self.derive()
        self.story.storage.find_projection_job.return_value = NS(status="completed")
        self.revision.content = "tampered"
        with self.assertRaisesRegex(RuntimeError, "content or planning"):
            self.derive()

    def test_missing_or_duplicate_automatic_acceptance_audit_is_rejected(self):
        self.detail.events.append(copy.deepcopy(self.detail.events[0]))
        with self.assertRaisesRegex(RuntimeError, "exactly one"):
            self.derive()

    def test_same_prose_without_applied_rebind_audit_is_not_a_recovery(self):
        self.detail.events = [self.detail.events[0]]
        with self.assertRaisesRegex(RuntimeError, "same-root applied"):
            self.derive()

    def test_recorded_acceptances_are_revalidated_before_worker_start(self):
        checkpoint = self.derive()
        validate_recorded_acceptances(checkpoint, self.detail, self.manuscripts, self.story)
        self.detail.steps[0].accepted_revision = 7
        with self.assertRaises(RuntimeError):
            validate_recorded_acceptances(checkpoint, self.detail, self.manuscripts, self.story)

    def test_same_body_with_superseded_review_is_not_resumable(self):
        checkpoint = self.derive()
        source = self.manuscripts.workflow_storage.get_run.return_value
        source["result"].update(metadata={"story_state_validation_enabled": True},
                                review_report={"story_state_proposal": {"thread_changes": [
                                    {"thread_id": "old", "after": "resolved"},
                                ]}})
        with self.assertRaisesRegex(RuntimeError, "final registry"):
            validate_recorded_acceptances(checkpoint, self.detail, self.manuscripts, self.story)

    def test_source_hash_confirmation_and_content_addressed_path_are_required(self):
        for overrides in ({"parent_sha256": "0" * 64}, {"confirm": False},
                          {"output": self.root / "elsewhere.json"},
                          {"source_path": self.root.parent / "outside.json"}):
            with self.subTest(overrides=overrides), self.assertRaises(RuntimeError):
                self.derive(**overrides)
        self.assertFalse(self.output.exists())

    def test_linked_source_is_rejected(self):
        link = self.root / "linked.json"
        try:
            link.symlink_to(self.source)
        except OSError:
            self.skipTest("Host does not allow symlinks")
        with self.assertRaisesRegex(RuntimeError, "links"):
            self.derive(source_path=link)

    def test_same_run_lock_prevents_parallel_drivers(self):
        lock = self.root / "evidence" / "run_lock"
        with edition_evidence_lock(lock):
            with self.assertRaisesRegex(RuntimeError, "already being advanced"):
                with edition_evidence_lock(lock):
                    self.fail("Concurrent driver entered")
