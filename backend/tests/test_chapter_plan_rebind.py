from datetime import datetime, timedelta, timezone
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.novels.schemas import ChapterPlanUpdate
from app.orchestrator.plan_rebind import EVENT, HEAD, rebind_chapter_plans
from app.orchestrator.schemas import ChapterPlanRebindRequest
from app.orchestrator.storage import NovelOrchestrationConflictError
from scripts.r8_edition_state_recovery import _attempt_ledger
from test_novel_orchestrator import NovelOrchestratorFixture


class PlanRebindTests(NovelOrchestratorFixture, unittest.TestCase):
    def stop(self, limit=3):
        current = self.create(
            workflow={
                "production_mode": "authorized_auto", "authorization_id": "plan-rebind-test",
                "authorization_revision": 1,
                "authorization_expires_at": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
            }, queue={"max_chapter_attempts": limit, "max_attempts": 3},
        )
        self.root = current.steps[0].workflow_run_id
        self.assertEqual(self.queue.claim_next(worker_id="test", lease_seconds=30)[0], self.root)
        self.queue.run_storage.fail_run(self.root, "temporary failure")
        self.queue.mark_failed(self.root)
        self.stopped = self.import_candidate(current)
        self.assertEqual(self.stopped.status, "failed")
        self.ids = (current.novel_id, current.orchestration_id)
        self.arguments = dict(expected_revision=self.stopped.revision, reason="重新安排终局冲突。",
                              user_id=self.project.user_id)
        self.parent = {"chapter_runs": [], "workflow": {"max_chapter_attempts": limit}}

    def change(self, number=1, **updates):
        source = self.chapters[number - 1]
        return self.novel_service.update_chapter_plan(
            self.project.novel_id, source.chapter_plan_id, ChapterPlanUpdate(
                expected_revision=source.revision, **(updates or {"title": f"校订第{number}章"}),
            ),
        )

    def bind(self, digest=None, **kwargs):
        payload = ChapterPlanRebindRequest(**{
            **self.arguments, "action": "apply" if digest else "preview", "preview_sha256": digest, **kwargs,
        })
        return rebind_chapter_plans(self.service, *self.ids, payload)

    def current(self):
        return self.service.get(*self.ids)

    def test_old_failed_job_remains_immutable_and_child_uses_only_remaining_attempts(self):
        self.stop()
        old_run = self.queue.run_storage.get_run(self.root)
        old_ledger = _attempt_ledger(self.parent, self.stopped, self.queue.run_storage)
        changed = self.change()
        self.change(3)
        preview = self.bind()
        self.assertFalse(preview["applied"])
        self.assertEqual(self.stopped, self.current())
        self.assertEqual([item["remaining_attempts"] for item in preview["receipt"]["changes"]], [2, 3])
        applied = self.bind(preview["sha256"])
        bound = self.current()
        self.assertEqual(bound.revision, self.stopped.revision + 1)
        self.assertEqual(bound.metadata[HEAD], applied["sha256"])
        self.assertEqual(bound.steps[1], self.stopped.steps[1])
        self.assertEqual(bound.status, "failed")
        self.assertEqual(bound.workflow, self.stopped.workflow)
        self.assertEqual(bound.queue, self.stopped.queue)
        self.assertEqual(bound.steps[0].chapter_title, changed.title)
        self.assertEqual(bound.steps[0].workflow_run_id, self.root)
        recovery = self.service.assess_recovery(*self.ids)
        self.assertTrue(recovery.retry_allowed)
        self.assertFalse(recovery.evidence["draft_resumable"])
        self.assertEqual(recovery.evidence["replanned_draft"],
                         {"from_revision": 1, "to_revision": 2, "remaining_attempts": 2})
        self.assertEqual(_attempt_ledger(self.parent, bound, self.queue.run_storage, novels=self.novel_service),
                         old_ledger)
        with self.assertRaises(NovelOrchestrationConflictError):
            self.bind(preview["sha256"])
        queued = self.service.retry(*self.ids, expected_revision=bound.revision)
        new_id = queued.steps[0].workflow_run_id
        self.assertNotEqual(new_id, self.root)
        child = self.queue.run_storage.get_run(new_id)
        self.assertEqual(child["root_run_id"], self.root)
        self.assertEqual(child["parent_run_id"], self.root)
        self.assertEqual(child["request"]["chapter_plan_revision"], changed.revision)
        self.assertNotIn("resumed_from_run_id", child["request"]["metadata"])
        self.assertFalse(child["latest_content"])
        self.assertEqual(self.queue.get_control(new_id)["max_attempts"], 2)
        self.assertEqual(self.queue.run_storage.get_run(self.root), old_run)
        self.complete_workflow(queued, content="证" * 1000, committee=True)
        accepted = self.import_candidate(queued)
        self.assertEqual(accepted.accepted_chapters, 1)
        self.assertEqual(len(_attempt_ledger(self.parent, accepted, self.queue.run_storage,
                                             novels=self.novel_service)), 2)

    def test_rebind_cannot_reopen_exhausted_budget(self):
        self.stop(limit=1)
        self.change()
        self.bind(self.bind()["sha256"])
        bound = self.current()
        assessment = self.service.assess_recovery(*self.ids)
        self.assertFalse(assessment.retry_allowed)
        self.assertIn("chapter_attempt_limit_reached", assessment.reasons)
        with self.assertRaisesRegex(NovelOrchestrationConflictError, "chapter_attempt_limit"):
            self.service.retry(*self.ids, expected_revision=bound.revision)
        self.assertEqual(self.current(), bound)

    def test_two_revisions_preserve_the_same_ledger_and_seal_the_old_job(self):
        self.stop()
        old_request = self.service._workflow_request(self.stopped, self.stopped.steps[0])
        self.chapters[0] = self.change()
        self.bind(self.bind()["sha256"])
        first = self.current()
        with self.assertRaisesRegex(ValueError, "superseded"):
            self.queue.retry_run(self.root, reset_attempts=False, request=old_request)
        with self.assertRaisesRegex(ValueError, "owning orchestration"):
            self.queue.retry_run(self.root, reset_attempts=False,
                                 request=self.service._workflow_request(first, first.steps[0]))
        self.change(title="二次修订")
        self.arguments["expected_revision"] = first.revision
        preview = self.bind()
        self.assertEqual(preview["receipt"]["previous_sha256"], first.metadata[HEAD])
        self.assertEqual(preview["receipt"]["changes"][0]["attempts"], {})
        self.bind(preview["sha256"])
        second = self.current()
        queued = self.service.retry(*self.ids, expected_revision=second.revision)
        child = self.queue.run_storage.get_run(queued.steps[0].workflow_run_id)
        self.assertEqual((child["root_run_id"], child["request"]["chapter_plan_revision"]), (self.root, 3))
        self.assertEqual(self.queue.get_control(child["run_id"])["max_attempts"], 2)

    def test_cannot_lose_a_source_or_copy_the_original_acceptance(self):
        self.stop()
        self.chapters[2] = self.change(3, continuity_dependencies=["第1章的海图"])
        self.bind(self.bind()["sha256"])
        first = self.current()
        self.arguments["expected_revision"] = first.revision
        self.change(3, continuity_dependencies=["第2章的海图"])
        with self.assertRaisesRegex(NovelOrchestrationConflictError, "continuity sources"):
            self.bind()
        self.change(2, metadata={"novelforge_blueprint_full_book_acceptance": {"approved": True}})
        with self.assertRaisesRegex(NovelOrchestrationConflictError, "original Blueprint"):
            self.bind()
        self.assertEqual(self.current(), first)

    def test_revised_plan_does_not_authorize_rewriting_a_previously_accepted_step(self):
        self.stop()
        queued = self.service.retry(*self.ids, expected_revision=self.stopped.revision)
        self.complete_workflow(queued, content="证" * 1000, committee=True)
        accepted = self.import_candidate(queued)
        self.assertEqual(accepted.accepted_chapters, 1)
        queued_next = self.import_candidate(accepted)
        next_id = queued_next.steps[1].workflow_run_id
        self.assertEqual(self.queue.claim_next(worker_id="test", lease_seconds=30)[0], next_id)
        self.queue.run_storage.fail_run(next_id, "temporary failure")
        self.queue.mark_failed(next_id)
        failed = self.import_candidate(queued_next)
        self.change(1)
        with self.assertRaisesRegex(NovelOrchestrationConflictError, "accepted chapter"):
            self.bind(expected_revision=failed.revision)
        self.assertEqual(self.current(), failed)

    def test_superseded_snapshot_and_event_must_still_be_verifiable(self):
        self.stop()
        self.change()
        self.bind(self.bind()["sha256"])
        bound = self.current()
        with self.novel_service.storage._connect() as conn:
            conn.execute("UPDATE chapter_plan_revisions SET snapshot_json=json_set(snapshot_json, '$.title', '伪造') "
                         "WHERE chapter_plan_id=? AND revision=1", (bound.steps[0].chapter_plan_id,))
            conn.commit()
        with self.assertRaisesRegex(NovelOrchestrationConflictError, "snapshot changed"):
            self.service.retry(*self.ids, expected_revision=bound.revision)
        with self.storage._connect() as conn:
            conn.execute("DELETE FROM novel_orchestration_events WHERE event_type=?", (EVENT,))
            conn.commit()
        with self.assertRaisesRegex(NovelOrchestrationConflictError, "Missing Chapter Plan"):
            self.service.retry(*self.ids, expected_revision=bound.revision)

    def test_api_confirmation_does_not_grant_generation_after_revocation(self):
        self.stop()
        self.change()
        from app.api.v1 import orchestrations

        app = FastAPI()
        app.include_router(orchestrations.router)
        url = f"/novels/{self.ids[0]}/orchestrations/{self.ids[1]}/chapter-plan-rebind"
        with patch.object(orchestrations, "service", self.service), TestClient(app) as client:
            preview = client.post(url, json=dict(self.arguments, action="preview")).json()["data"]
            self.assertFalse(preview["receipt"]["authorized_for_generation"])
            response = client.post(url, json=dict(self.arguments, action="apply", preview_sha256=preview["sha256"]))
            self.assertTrue(response.json()["data"]["applied"])
        bound = self.current()
        self.assertEqual(bound.status, "failed")
        revoked = self.service.revoke_authorization(*self.ids, expected_revision=bound.revision)
        assessment = self.service.assess_recovery(*self.ids)
        self.assertFalse(assessment.retry_allowed)
        self.assertIn("plan_rebind_authorization_required", assessment.reasons)
        with self.assertRaisesRegex(NovelOrchestrationConflictError, "authorization"):
            self.service.retry(*self.ids, expected_revision=revoked.revision)
        self.assertEqual(self.current(), revoked)

    def test_plan_change_does_not_clear_a_pending_review_with_spare_attempts(self):
        self.stop()
        with self.queue.run_storage._connect() as conn:
            conn.execute("UPDATE workflow_runs SET workflow_status='review_required' WHERE run_id=?", (self.root,))
            conn.commit()
        self.change()
        self.bind(self.bind()["sha256"])
        bound = self.current()
        assessment = self.service.assess_recovery(*self.ids)
        self.assertIn("workflow_review_required", assessment.reasons)
        self.assertFalse(assessment.retry_allowed)
        self.assertEqual(assessment.recommended_action, "none")
        with self.assertRaisesRegex(NovelOrchestrationConflictError, "outstanding review"):
            self.service.retry(*self.ids, expected_revision=bound.revision)
        self.assertEqual(self.current(), bound)

    def test_preview_drift_and_rollback(self):
        self.stop()
        self.change()
        digest = self.bind()["sha256"]
        self.change(2)
        with self.assertRaisesRegex(NovelOrchestrationConflictError, "preview changed"):
            self.bind(digest)
        latest = self.bind()["sha256"]
        with patch.object(self.storage, "_insert_event", side_effect=RuntimeError("interrupted")):
            with self.assertRaisesRegex(RuntimeError, "interrupted"):
                self.bind(latest)
        self.assertEqual(self.current(), self.stopped)
        self.bind(latest)
        self.assertEqual(self.current().steps[1].chapter_plan_revision, 2)

    def test_failed_enqueue_does_not_leave_an_unattached_job(self):
        self.stop()
        self.change()
        self.bind(self.bind()["sha256"])
        bound = self.current()
        with patch.object(self.storage, "attach_workflow", side_effect=RuntimeError("interrupted")):
            with self.assertRaisesRegex(RuntimeError, "interrupted"):
                self.service.retry(*self.ids, expected_revision=bound.revision)
        self.assertEqual(self.current(), bound)
        self.assertEqual(len(_attempt_ledger(self.parent, bound, self.queue.run_storage, novels=self.novel_service)), 1)
        self.assertEqual(self.service.retry(*self.ids, expected_revision=bound.revision).status, "waiting_for_workflow")

    def test_old_attempt_or_plan_tampering_prevents_retry(self):
        self.stop()
        self.change()
        self.bind(self.bind()["sha256"])
        bound = self.current()
        with self.queue.run_storage._connect() as conn:
            conn.execute("UPDATE workflow_runs SET latest_content='changed' WHERE run_id=?", (self.root,))
            conn.commit()
        with self.assertRaisesRegex(NovelOrchestrationConflictError, "evidence changed"):
            self.service.retry(*self.ids, expected_revision=bound.revision)
        with self.assertRaisesRegex(NovelOrchestrationConflictError, "evidence changed"):
            _attempt_ledger(self.parent, bound, self.queue.run_storage, novels=self.novel_service)
        self.assertEqual(self.current(), bound)

    def test_request_ownership_and_immutable_word_budget(self):
        self.stop()
        self.change(target_word_count=1001)
        from app.api.v1 import orchestrations

        app = FastAPI()
        app.include_router(orchestrations.router)
        url = f"/novels/{self.ids[0]}/orchestrations/{self.ids[1]}/chapter-plan-rebind"
        with patch.object(orchestrations, "service", self.service), TestClient(app) as client:
            self.assertEqual(client.post(url, json=dict(self.arguments, action="apply")).status_code, 422)
            denied = client.post(url, json=dict(self.arguments, action="preview", user_id="wrong"))
            self.assertEqual(denied.status_code, 409)
            self.assertIn("own", denied.text)
            invalid = client.post(url, json=dict(self.arguments, action="preview"))
            self.assertEqual(invalid.status_code, 409)
            self.assertIn("word budget", invalid.text)
        self.assertEqual(self.current(), self.stopped)
