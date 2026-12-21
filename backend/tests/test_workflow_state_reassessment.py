from __future__ import annotations

import asyncio
import hashlib
import json
import sqlite3
from sqlite_test_utils import sqlite_connection
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI, HTTPException
from pydantic import ValidationError

from app.api.v1 import workflows as api
from app.manuscripts.schemas import ManuscriptAcceptRequest, ManuscriptImportRequest
from app.manuscripts.service import ManuscriptService
from app.manuscripts.storage import ManuscriptConflictError
from app.story_state.schemas import StoryStatePlan, StoryStateSource
from app.workflows.grounding import ChapterWorkflowGroundingConflictError, ChapterWorkflowGroundingService
from app.workflows.run_schemas import WorkflowStateReassessmentRequest
from app.workflows.run_service import WorkflowRunService
from app.workflows.schemas import ChapterWorkflowRequest, ChapterWorkflowResult, ReviewReport
from app.workflows.storage import WorkflowRunStorage
from test_story_state import StoryStateFixture
from test_workflow_runs import make_result, review_json


class WorkflowStateReassessmentTests(StoryStateFixture, unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        super().setUp()
        self.workflow_path = self.db_path + ".workflows"
        self.workflow_storage = WorkflowRunStorage(self.workflow_path)
        self.manuscripts = ManuscriptService(
            self.manuscript_storage, self.workflow_storage, self.novel_service,
        )
        self.grounding = ChapterWorkflowGroundingService(
            self.novel_service, self.manuscript_storage, self.story_storage, self.service,
        )
        self.content = "岚在北塔发现原件。" + "".join(chr(0x3400 + i) for i in range(1400))
        self.request = ChapterWorkflowRequest(
            user_id=self.project.user_id, novel_id=self.project.novel_id,
            chapter_plan_id=self.chapter_plans[1].chapter_plan_id,
            chapter_plan_revision=1, instruction="遵循已接受章节计划。", use_memory=False,
        )
        original = self.workflow_storage.create_run(self.request)
        report = ReviewReport.model_validate_json(review_json(approved=True))
        report.candidate_facts = [self._original_fact()]
        metadata = self.grounding.resolve(self.request).metadata
        self.parent = self.workflow_storage.finalize_run(original["run_id"], ChapterWorkflowResult(
            status="completed", final_content=self.content, draft=self.content,
            quality_gate_passed=True, review_report=report, quality_scores=report.scores,
            metadata=metadata,
        ))
        imported = self.manuscripts.import_workflow_candidate(
            self.project.novel_id, ManuscriptImportRequest(workflow_run_id=self.parent["run_id"]),
        )
        self.chapter_id = imported.chapter.manuscript_chapter_id
        self.manuscripts.accept_revision(
            self.project.novel_id, self.chapter_id, imported.chapter.latest_revision,
            ManuscriptAcceptRequest(expected_manuscript_revision=imported.chapter.revision),
        )
        self.state_plan = self.story_storage.save_plan(StoryStatePlan(
            novel_id=self.project.novel_id, plan_revision=1,
            source=StoryStateSource(source_type="full_book_blueprint", source_id="test-blueprint", source_revision=1),
            threads=[{"thread_id": "T-MAIN", "thread_type": "mainline", "title": "追查原件",
                      "objective": "核清原件来源", "open_chapter": 1,
                      "resolution_chapter_start": 3, "resolution_chapter_end": 3}],
        ))
        self.manager = SimpleNamespace(execute=AsyncMock(return_value=make_result(
            agent="review", content=self._review(),
        )))
        self.run_service = WorkflowRunService(
            self.manager, self.workflow_storage, self.grounding,
        )

    def tearDown(self):
        super().tearDown()
        for suffix in ("", "-wal", "-shm", "-journal"):
            Path(self.workflow_path + suffix).unlink(missing_ok=True)

    def _review(self, *, approved=True, thread="T-MAIN", excerpt="岚在北塔发现原件。"):
        data = json.loads(review_json(approved=approved))
        evidence = {"excerpt": excerpt, "reason": "原文展示首次发现", "confidence": 0.95}
        data["story_state_proposal"] = {
            "thread_changes": [{"thread_id": thread, "after": "introduced",
                                "progress_summary": "岚首次发现原件，调查主线启动。", "evidence": evidence}],
            "world_changes": [{"state_type": "location", "subject_entity_id": "char_lan",
                               "key": "current_location", "after": "loc_tower", "evidence": evidence}],
        }
        data["candidate_facts"] = [{
            "fact_id": "NEW-FACT", "fact_type": "event", "subject_entity_id": "char_lan",
            "value": "不允许顺便接入的新事实", "evidence": excerpt, "chapter_number": 1,
            "knowledge_scope": "WORLD_TRUTH", "confidence": 0.95,
        }]
        return json.dumps(data, ensure_ascii=False)

    def _original_fact(self):
        from app.consistency.schemas import ConsistencyFactCandidate

        return ConsistencyFactCandidate(
            fact_id="ORIGINAL-FACT", fact_type="event", subject_entity_id="char_lan",
            value="发现原件", evidence="岚在北塔发现原件。", chapter_number=1,
        )

    def _payload(self, **changes):
        chapter = self.manuscripts.get_chapter(self.project.novel_id, self.chapter_id).chapter
        return WorkflowStateReassessmentRequest(**{
            "manuscript_chapter_id": self.chapter_id, "manuscript_revision": 1,
            "expected_manuscript_revision": chapter.revision,
            "content_sha256": hashlib.sha256(self.content.encode()).hexdigest(),
            "state_plan_id": self.state_plan.plan_id, "state_plan_revision": 1,
            "state_plan_digest": self.state_plan.plan_digest, **changes,
        })

    async def _run(self, **changes):
        return await self.run_service.reassess_state(self.parent["run_id"], self._payload(**changes))

    async def test_review_only_candidate_keeps_prose_facts_and_history(self):
        before = hashlib.sha256(Path(self.db_path).read_bytes()).hexdigest()
        child = await self._run()
        self.assertTrue(child.quality_gate_passed, child.result.quality_gate_reasons)
        self.assertEqual(child.workflow_type, "state_reassessment")
        self.assertEqual(child.parent_run_id, self.parent["run_id"])
        self.assertEqual(child.root_run_id, self.parent["root_run_id"])
        self.assertEqual(child.latest_content, self.content)
        self.assertEqual(child.result.review_report.candidate_facts, [self._original_fact()])
        proposal = child.result.review_report.story_state_proposal
        self.assertEqual([item.thread_id for item in proposal.thread_changes], ["T-MAIN"])
        self.assertEqual(proposal.world_changes, [])
        self.assertIn("NEW-FACT", child.result.review_raw)
        step = next(item for item in child.result.workflow_steps if item.stage == "review")
        self.assertEqual(step.metadata["state_reassessment_policy"]["discarded_candidate_facts"][0]["fact_id"], "NEW-FACT")
        self.manager.execute.assert_awaited_once()
        self.assertEqual(self.manager.execute.await_args.kwargs["agent_name"], "review")
        self.assertEqual(child.request.minimum_overall_score, self.request.minimum_overall_score)
        self.assertEqual(child.request.minimum_dimension_score, self.request.minimum_dimension_score)
        self.assertEqual(child.request.review_reasoning_effort, "none")
        self.assertEqual(child.request.review_max_tokens, 8000)
        self.assertEqual(self.workflow_storage.get_run(self.parent["run_id"]), self.parent)
        self.assertEqual(hashlib.sha256(Path(self.db_path).read_bytes()).hexdigest(), before)

    async def test_same_attempt_is_idempotent_and_concurrent_safe(self):
        original_execute = self.manager.execute.side_effect
        entered, release = asyncio.Event(), asyncio.Event()

        async def slow_review(**kwargs):
            entered.set()
            await release.wait()
            return make_result(agent="review", content=self._review())

        self.manager.execute.side_effect = slow_review
        first = asyncio.create_task(self._run())
        await entered.wait()
        replay = await self._run()
        self.assertEqual(replay.execution_status, "running")
        with self.assertRaisesRegex(ValueError, "already active"):
            await self._run(attempt=2)
        release.set()
        completed = await first
        again = await self._run()
        self.assertEqual(again.run_id, completed.run_id)
        self.manager.execute.assert_awaited_once()
        self.manager.execute.side_effect = original_execute

    async def test_stale_source_binding_rejected_without_model_calls(self):
        for changes in ({"content_sha256": "0" * 64}, {"state_plan_digest": "0" * 64},
                        {"state_plan_revision": 2}, {"expected_manuscript_revision": 999}):
            with self.subTest(changes=changes), self.assertRaises(ManuscriptConflictError):
                await self._run(**changes)
        self.manager.execute.assert_not_awaited()
        self.assertEqual(len(self.workflow_storage.list_runs(novel_id=self.project.novel_id)), 1)

    async def test_lower_score_remains_failed_and_cannot_resume_or_import(self):
        self.manager.execute.return_value = make_result(agent="review", content=self._review(approved=False))
        child = await self._run()
        self.assertFalse(child.quality_gate_passed)
        self.assertEqual(child.latest_content, self.content)
        self.assertTrue(child.result.review_raw)
        with self.assertRaisesRegex(ValueError, "bounded review-only"):
            await self.run_service.resume(child.run_id, {})
        with self.assertRaises(ManuscriptConflictError):
            self.manuscripts.import_workflow_candidate(
                self.project.novel_id, ManuscriptImportRequest(workflow_run_id=child.run_id),
            )
        second = await self._run(attempt=2)
        self.assertFalse(second.quality_gate_passed)
        self.assertEqual(self.manager.execute.await_count, 2)

    async def test_unknown_registry_preserves_raw_failure_and_does_not_accept(self):
        self.manager.execute.return_value = make_result(agent="review", content=self._review(thread="UNKNOWN"))
        child = await self._run()
        self.assertFalse(child.quality_gate_passed)
        self.assertIn("UNKNOWN", child.result.review_raw)
        self.assertEqual(self.manuscripts.get_chapter(self.project.novel_id, self.chapter_id).chapter.accepted_revision, 1)

    async def test_truncated_empty_review_preserves_real_failure_not_fact_drift(self):
        response = make_result(agent="review", content="")
        response.finish_reason = "length"
        self.manager.execute.return_value = response
        child = await self._run()
        self.assertFalse(child.quality_gate_passed)
        self.assertEqual(child.result.status, "review_failed")
        self.assertIn("truncated", child.result.metadata["error"])
        self.assertNotIn("state_reassessment_validation_error", child.result.metadata)
        self.assertGreater(child.result.usage.total_tokens, 0)
        self.manager.execute.assert_awaited_once()

    async def test_existing_lineage_budget_is_not_reset(self):
        for _ in range(2):
            other = self.workflow_storage.create_run(
                self.request, parent_run_id=self.parent["run_id"], root_run_id=self.parent["root_run_id"],
            )
            self.workflow_storage.fail_run(other["run_id"], "previous attempt")
        with self.assertRaisesRegex(ValueError, "cumulative"):
            await self._run()
        self.manager.execute.assert_not_awaited()

    async def test_mid_review_plan_drift_cannot_produce_importable_success(self):
        async def review(**kwargs):
            self.story_storage.save_plan(self.state_plan.plan.model_copy(update={"plan_revision": 2,
                "source": StoryStateSource(source_type="full_book_blueprint", source_id="changed", source_revision=2)}))
            return make_result(agent="review", content=self._review())
        self.manager.execute.side_effect = review
        with self.assertRaisesRegex(ManuscriptConflictError, "plan changed"):
            await self._run()
        children = self.workflow_storage.list_runs(root_run_id=self.parent["root_run_id"])
        self.assertIn("failed", [child["execution_status"] for child in children])
        failed = next(item for item in children if item["execution_status"] == "failed")
        self.assertTrue(self.workflow_storage.get_run(failed["run_id"])["result"]["review_raw"])

    async def test_queue_attempts_count_toward_the_same_budget(self):
        with sqlite_connection(self.workflow_path) as conn:
            conn.execute("CREATE TABLE workflow_run_jobs(run_id TEXT PRIMARY KEY, attempt_count INTEGER)")
            conn.execute("INSERT INTO workflow_run_jobs VALUES (?, 3)", (self.parent["run_id"],))
        with self.assertRaisesRegex(ValueError, "cumulative"):
            await self._run()
        self.manager.execute.assert_not_awaited()

    async def test_candidate_can_be_imported_and_accepted_by_existing_apis(self):
        child = await self._run()
        imported = self.manuscripts.import_workflow_candidate(
            self.project.novel_id, ManuscriptImportRequest(
                workflow_run_id=child.run_id,
                expected_manuscript_revision=self.manuscripts.get_chapter(self.project.novel_id, self.chapter_id).chapter.revision,
            ),
        )
        self.assertEqual(imported.chapter.accepted_revision, 1)
        replay = self.manuscripts.import_workflow_candidate(
            self.project.novel_id, ManuscriptImportRequest(workflow_run_id=child.run_id),
        )
        self.assertTrue(replay.deduplicated)
        accepted = self.manuscripts.accept_revision(
            self.project.novel_id, self.chapter_id, imported.chapter.latest_revision,
            ManuscriptAcceptRequest(expected_manuscript_revision=imported.chapter.revision),
        )
        self.assertEqual(accepted.accepted_revision.content, self.content)
        self.assertEqual(accepted.accepted_revision.candidate_facts, [self._original_fact()])
        projected = self.service.project_accepted_facts(
            self.project.novel_id, self.chapter_id, imported.chapter.latest_revision,
        )
        self.assertIsNotNone(projected)
        snapshot = self.story_storage.build_snapshot_before(self.project.novel_id, 2)
        self.assertEqual(snapshot.thread_states["T-MAIN"], "introduced")

    async def test_chapter_plan_change_after_review_blocks_import(self):
        from app.novels.schemas import ChapterPlanUpdate

        child = await self._run()
        plan = self.chapter_plans[1]
        self.novel_service.update_chapter_plan(
            self.project.novel_id, plan.chapter_plan_id,
            ChapterPlanUpdate(expected_revision=plan.revision, summary="新的章节计划"),
        )
        with self.assertRaises((ManuscriptConflictError, ChapterWorkflowGroundingConflictError)):
            self.manuscripts.import_workflow_candidate(
                self.project.novel_id, ManuscriptImportRequest(workflow_run_id=child.run_id),
            )

    async def test_plan_change_between_service_check_and_import_write_is_rejected(self):
        child = await self._run()
        original_import = self.manuscript_storage.import_workflow_candidate

        def changed(candidate, **kwargs):
            self.story_storage.save_plan(self.state_plan.plan.model_copy(update={"plan_revision": 2,
                "source": StoryStateSource(source_type="full_book_blueprint", source_id="race", source_revision=2)}))
            return original_import(candidate, **kwargs)

        with patch.object(self.manuscript_storage, "import_workflow_candidate", side_effect=changed):
            with self.assertRaisesRegex(ManuscriptConflictError, "write transaction"):
                self.manuscripts.import_workflow_candidate(
                    self.project.novel_id, ManuscriptImportRequest(
                        workflow_run_id=child.run_id, expected_manuscript_revision=2,
                    ),
                )
        self.assertEqual(self.manuscripts.get_chapter(self.project.novel_id, self.chapter_id).chapter.latest_revision, 1)

    async def test_plan_change_between_service_check_and_accept_write_is_rejected(self):
        child = await self._run()
        imported = self.manuscripts.import_workflow_candidate(
            self.project.novel_id, ManuscriptImportRequest(workflow_run_id=child.run_id, expected_manuscript_revision=2),
        )
        original_accept = self.manuscript_storage.accept_revision

        def changed(*args, **kwargs):
            self.story_storage.save_plan(self.state_plan.plan.model_copy(update={"plan_revision": 2,
                "source": StoryStateSource(source_type="full_book_blueprint", source_id="race", source_revision=2)}))
            return original_accept(*args, **kwargs)

        with patch.object(self.manuscript_storage, "accept_revision", side_effect=changed):
            with self.assertRaisesRegex(ManuscriptConflictError, "write transaction"):
                self.manuscripts.accept_revision(
                    self.project.novel_id, self.chapter_id, imported.chapter.latest_revision,
                    ManuscriptAcceptRequest(expected_manuscript_revision=imported.chapter.revision),
                )
        self.assertEqual(self.manuscripts.get_chapter(self.project.novel_id, self.chapter_id).chapter.accepted_revision, 1)

    async def test_import_rechecks_state_plan_and_preserves_accepted_source(self):
        child = await self._run()
        imported = self.manuscripts.import_workflow_candidate(
            self.project.novel_id, ManuscriptImportRequest(
                workflow_run_id=child.run_id,
                expected_manuscript_revision=self.manuscripts.get_chapter(self.project.novel_id, self.chapter_id).chapter.revision,
            ),
        )
        self.assertEqual(imported.chapter.accepted_revision, 1)
        self.assertEqual(imported.imported_revisions[-1].content, self.content)
        self.story_storage.save_plan(self.state_plan.plan.model_copy(update={"plan_revision": 2,
            "source": StoryStateSource(source_type="full_book_blueprint", source_id="changed", source_revision=2)}))
        with self.assertRaisesRegex(ManuscriptConflictError, "plan changed"):
            self.manuscripts.accept_revision(
                self.project.novel_id, self.chapter_id, imported.chapter.latest_revision,
                ManuscriptAcceptRequest(expected_manuscript_revision=imported.chapter.revision),
            )
        self.assertEqual(self.manuscripts.get_chapter(self.project.novel_id, self.chapter_id).chapter.accepted_revision, 1)

    def test_schema_and_route_expose_no_quality_or_prose_overrides(self):
        for changes in ({"attempt": 3}, {"minimum_overall_score": 0}, {"content": "替换正文"}):
            with self.subTest(changes=changes), self.assertRaises(ValidationError):
                self._payload(**changes)
        app = FastAPI()
        app.include_router(api.router)
        self.assertIn("/workflows/runs/{run_id}/state-reassessment", app.openapi()["paths"])

    async def test_api_conflicts_map_to_409(self):
        with patch.object(api, "_run_service", return_value=self.run_service):
            with self.assertRaises(HTTPException) as caught:
                await api.reassess_workflow_state(self.parent["run_id"], self._payload(content_sha256="0" * 64), None)
        self.assertEqual(caught.exception.status_code, 409)
