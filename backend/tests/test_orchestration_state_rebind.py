from __future__ import annotations

import json
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.api.v1 import orchestrations as api
from app.orchestrator.schemas import NovelOrchestrationStateRebindRequest
from app.orchestrator.state_rebind import rebind_state_reassessment
from app.orchestrator.storage import NovelOrchestrationConflictError
from app.story_state.schemas import StoryStatePlan, StoryStateSource
from app.workflows.run_schemas import WorkflowStateReassessmentRequest
from app.workflows.run_service import WorkflowRunService
from test_novel_orchestrator import NovelOrchestratorFixture
from test_workflow_runs import make_result, review_json


class OrchestrationStateRebindTests(NovelOrchestratorFixture, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.content = "岚核对纸本和数据库，获得第一份证据。" + "".join(chr(0x3400+i) for i in range(1400))
        created = self.create(end_chapter_number=2, workflow={
            "use_memory": False, "auto_rewrite": False,
            "minimum_overall_score": 0, "minimum_dimension_score": 0,
            "production_mode": "authorized_auto", "authorization_id": "rebind-approval",
            "authorization_revision": 1,
            "authorization_expires_at": (datetime.now(timezone.utc)+timedelta(hours=1)).isoformat(),
        })
        self.parent_id = self.complete_workflow(created, content=self.content, committee=True)
        ready = self.import_candidate(created)
        queued = self.service.advance(self.project.novel_id, ready.orchestration_id,
                                      expected_revision=ready.revision)
        self.second_parent_id = self.complete_workflow(
            queued, committee=True,
            content="岚发现第二份证据。" + "".join(chr(0x4000+i) for i in range(1400)),
        )
        with patch.object(self.service, "_try_auto_accept", side_effect=lambda d, s: d):
            self.waiting = self.import_candidate(queued)
        self.chapter_id = self.waiting.steps[0].manuscript_chapter_id
        self.story = self.grounding.story_state_service
        self.plan = self.story.storage.save_plan(StoryStatePlan(
            novel_id=self.project.novel_id, plan_revision=1,
            source=StoryStateSource(source_type="full_book_blueprint", source_id="rebind-blueprint", source_revision=1),
            threads=[{"thread_id": "T-MAIN", "thread_type": "mainline", "title": "查证",
                      "objective": "追查原件", "open_chapter": 1,
                      "resolution_chapter_start": 3, "resolution_chapter_end": 3}],
        ))
        source = self.manuscript_service.get_chapter(self.project.novel_id, self.chapter_id)
        data = json.loads(review_json(approved=True))
        data["story_state_proposal"] = {"thread_changes": [{
            "thread_id": "T-MAIN", "after": "introduced", "progress_summary": "发现第一份证据",
            "evidence": {"excerpt": "岚核对纸本和数据库", "reason": "原文首次查证", "confidence": .95},
        }]}
        self.manager = SimpleNamespace(execute=AsyncMock(return_value=make_result(
            agent="review", content=json.dumps(data, ensure_ascii=False),
        )))
        run_service = WorkflowRunService(self.manager, self.queue.run_storage, self.grounding)
        self.child = await run_service.reassess_state(self.parent_id, WorkflowStateReassessmentRequest(
            manuscript_chapter_id=self.chapter_id, manuscript_revision=source.latest.revision,
            expected_manuscript_revision=source.chapter.revision, content_sha256=source.latest.content_hash,
            state_plan_id=self.plan.plan_id, state_plan_revision=1, state_plan_digest=self.plan.plan_digest,
        ))
        self.assertTrue(self.child.quality_gate_passed, self.child.result.quality_gate_reasons)

    def rebind(self, action, detail=None, **changes):
        detail = detail or self.waiting
        request = NovelOrchestrationStateRebindRequest(**{
            "action": action, "expected_revision": detail.revision, "sequence_no": 1,
            "workflow_run_id": self.child.run_id, "confirm": True, **changes,
        })
        return rebind_state_reassessment(self.service, self.project.novel_id,
                                        detail.orchestration_id, request)

    async def test_prepare_apply_preserves_body_history_cursor_and_budget(self):
        before = self.manuscript_service.get_chapter(self.project.novel_id, self.chapter_id)
        prepared = self.rebind("prepare")
        self.assertEqual(prepared.status, "paused")
        self.assertEqual(self.manuscript_service.get_chapter(self.project.novel_id, self.chapter_id), before)
        self.assertEqual(self.rebind("prepare"), prepared)
        with self.assertRaisesRegex(NovelOrchestrationConflictError, "prepared"):
            self.service.resume(self.project.novel_id, prepared.orchestration_id,
                                expected_revision=prepared.revision)
        applied = self.rebind("apply", prepared)
        after = self.manuscript_service.get_chapter(self.project.novel_id, self.chapter_id)
        self.assertEqual(after.accepted.content, before.accepted.content)
        self.assertEqual(applied.steps[0].accepted_revision, after.accepted.revision)
        self.assertEqual(applied.steps[0].workflow_attempt, 2)
        self.assertEqual(applied.current_sequence_no, self.waiting.current_sequence_no)
        self.assertEqual(applied.accepted_chapters, 1)
        self.assertEqual(len([e for e in applied.events if e.event_type == "chapter_auto_accepted"]), 2)
        self.assertEqual(self.rebind("apply", prepared), applied)
        self.assertEqual(self.manager.execute.await_count, 1)
        with self.assertRaisesRegex(NovelOrchestrationConflictError, "projections"):
            self.service.resume(self.project.novel_id, applied.orchestration_id,
                                expected_revision=applied.revision)
        self.story.process_revision_job(self.project.novel_id, self.chapter_id, after.accepted.revision)
        from app.orchestrator.state_rebind import assert_rebind_projections
        assert_rebind_projections(self.service, applied)

    async def test_crash_after_import_is_resumable_without_duplicate_candidate(self):
        prepared = self.rebind("prepare")
        original = self.manuscript_service.import_workflow_candidate

        def crash(*args, **kwargs):
            original(*args, **kwargs)
            raise RuntimeError("crash after import")

        with patch.object(self.manuscript_service, "import_workflow_candidate", side_effect=crash):
            with self.assertRaisesRegex(RuntimeError, "crash after import"):
                self.rebind("apply", prepared)
        imported = self.manuscript_service.get_chapter(self.project.novel_id, self.chapter_id)
        self.assertEqual(self.service.get(self.project.novel_id, prepared.orchestration_id), prepared)
        applied = self.rebind("apply", prepared)
        self.assertEqual(applied.steps[0].candidate_revision, imported.latest.revision)

    async def test_crash_after_accept_is_recovered_with_original_audit_retained(self):
        prepared = self.rebind("prepare")
        original = self.manuscript_service.accept_revision

        def crash(*args, **kwargs):
            original(*args, **kwargs)
            raise RuntimeError("crash after accept")

        with patch.object(self.manuscript_service, "accept_revision", side_effect=crash):
            with self.assertRaisesRegex(RuntimeError, "crash after accept"):
                self.rebind("apply", prepared)
        accepted = self.manuscript_service.get_chapter(self.project.novel_id, self.chapter_id)
        self.assertEqual(accepted.accepted.source_workflow_run_id, self.child.run_id)
        self.assertEqual(self.service.get(self.project.novel_id, prepared.orchestration_id), prepared)
        applied = self.rebind("apply", prepared)
        event = next(e for e in applied.events if e.event_type == "chapter_auto_accepted"
                     and e.payload.get("workflow_run_id") == self.child.run_id)
        self.assertTrue(event.payload["recovered_acceptance"])

    async def test_revoked_authorization_blocks_apply_before_import(self):
        prepared = self.rebind("prepare")
        revoked = self.service.revoke_authorization(self.project.novel_id, prepared.orchestration_id,
                                                    expected_revision=prepared.revision)
        with self.assertRaises(NovelOrchestrationConflictError):
            self.rebind("apply", revoked)
        self.assertEqual(self.manuscript_service.get_chapter(self.project.novel_id, self.chapter_id).chapter.latest_revision, 1)

    async def test_wrong_run_revision_and_unprepared_apply_are_rejected(self):
        for changes in ({"workflow_run_id": self.parent_id}, {"sequence_no": 2}, {"expected_revision": 1}):
            with self.subTest(changes=changes):
                with self.assertRaises(NovelOrchestrationConflictError):
                    self.rebind("prepare", **changes)
        with self.assertRaisesRegex(NovelOrchestrationConflictError, "intent"):
            self.rebind("apply")

    async def test_changed_plan_after_prepare_blocks_apply(self):
        prepared = self.rebind("prepare")
        self.story.storage.save_plan(self.plan.plan.model_copy(update={
            "plan_revision": 2, "source": StoryStateSource(source_type="full_book_blueprint", source_id="new", source_revision=2),
        }))
        with self.assertRaisesRegex(NovelOrchestrationConflictError, "plan changed"):
            self.rebind("apply", prepared)

    async def test_pending_candidate_rebind_does_not_accept_or_advance_early(self):
        applied = self.rebind("apply", self.rebind("prepare"))
        self.story.process_revision_job(self.project.novel_id, self.chapter_id,
                                       applied.steps[0].accepted_revision)
        chapter_id = applied.steps[1].manuscript_chapter_id
        second = self.manuscript_service.get_chapter(self.project.novel_id, chapter_id)
        manager = SimpleNamespace(execute=AsyncMock(return_value=make_result(
            agent="review", content=review_json(approved=True),
        )))
        child = await WorkflowRunService(manager, self.queue.run_storage, self.grounding).reassess_state(
            self.second_parent_id, WorkflowStateReassessmentRequest(
                manuscript_chapter_id=chapter_id, manuscript_revision=second.latest.revision,
                expected_manuscript_revision=second.chapter.revision, content_sha256=second.latest.content_hash,
                state_plan_id=self.plan.plan_id, state_plan_revision=1, state_plan_digest=self.plan.plan_digest,
            ),
        )
        self.assertTrue(child.quality_gate_passed, child.result.quality_gate_reasons)
        prepared = self.rebind("prepare", applied, sequence_no=2, workflow_run_id=child.run_id)
        rebound = self.rebind("apply", prepared, sequence_no=2, workflow_run_id=child.run_id)
        self.assertEqual(rebound.accepted_chapters, 1)
        self.assertEqual(rebound.steps[1].status, "candidate_ready")
        self.assertIsNone(self.manuscript_service.get_chapter(self.project.novel_id, chapter_id).accepted)
        self.assertEqual(rebound.steps[1].workflow_run_id, child.run_id)
        self.assertEqual(rebound.paused_from_status, "waiting_for_acceptance")

    async def test_concurrent_apply_has_one_binding_and_one_new_acceptance_event(self):
        from concurrent.futures import ThreadPoolExecutor

        prepared = self.rebind("prepare")

        def apply():
            try:
                return self.rebind("apply", prepared)
            except NovelOrchestrationConflictError:
                return None

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(lambda _: apply(), range(2)))
        self.assertTrue(any(result is not None for result in results))
        final = self.service.get(self.project.novel_id, prepared.orchestration_id)
        self.assertEqual(len([e for e in final.events if e.event_type == "state_rebind_applied"]), 1)
        self.assertEqual(len([e for e in final.events if e.event_type == "chapter_auto_accepted"]), 2)

    async def test_later_manual_acceptance_blocks_rebinding_prior_chapter(self):
        self.accept_candidate(self.waiting)
        with self.assertRaisesRegex(NovelOrchestrationConflictError, "later accepted"):
            self.rebind("prepare")

    async def test_expired_authorization_and_changed_run_block_apply(self):
        prepared = self.rebind("prepare")
        with patch("app.orchestrator.service.datetime") as clock:
            clock.now.return_value = datetime.now(timezone.utc) + timedelta(days=1)
            with self.assertRaisesRegex(NovelOrchestrationConflictError, "authorization_expired"):
                self.rebind("apply", prepared)
        original = self.queue.run_storage.get_run

        def altered(run_id):
            run = original(run_id)
            if run_id == self.child.run_id:
                run["result"]["metadata"]["unexpected_change"] = True
            return run

        with patch.object(self.queue.run_storage, "get_run", side_effect=altered):
            with self.assertRaisesRegex(NovelOrchestrationConflictError, "prepared intent"):
                self.rebind("apply", prepared)

    async def test_route_requires_confirmation_and_does_not_start_worker(self):
        app = FastAPI()
        app.include_router(api.router, prefix="/api/v1")
        request = {"action": "prepare", "sequence_no": 1, "workflow_run_id": self.child.run_id,
                   "expected_revision": self.waiting.revision, "confirm": True}
        path = f"/api/v1/novels/{self.project.novel_id}/orchestrations/{self.waiting.orchestration_id}/state-reassessment-rebind"
        with patch.object(api, "service", self.service), patch.object(api, "_ensure_worker") as worker:
            with TestClient(app) as client:
                invalid = client.post(path, json={**request, "confirm": False})
                self.assertEqual(invalid.status_code, 422)
                result = client.post(path, json=request)
                self.assertEqual(result.status_code, 200, result.text)
                conflict = client.post(path, json={**request, "action": "apply", "expected_revision": 1})
                self.assertEqual(conflict.status_code, 409)
            worker.assert_not_called()
        with self.assertRaises(ValidationError):
            NovelOrchestrationStateRebindRequest(**request, minimum_overall_score=0)
