from __future__ import annotations

import unittest
from unittest.mock import patch
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from app.api.v1 import book_review as book_review_api
from app.book_review.schemas import BookReviewFindingUpdateRequest
from app.book_review.branch_service import BookRevisionBranchService
from app.book_review.branch_storage import BookRevisionBranchStorage
from app.book_review.coordinator_worker import BookRevisionCoordinatorWorker
from app.book_review.schemas import (
    BookEditorialRevisionRequest,
    BookRevisionAssessmentActionRequest,
    BookRevisionAssessmentBatchRequest,
    BookRevisionActionCoordinatorAdvanceRequest,
    BookRevisionActionCoordinatorStartRequest,
    BookRevisionActionAuthorizationCreateRequest,
    BookRevisionActionAuthorizationRevokeRequest,
    BookRevisionAuthorizedBatchRequest,
    BookRevisionBranchCreateRequest,
)
from app.book_review.service import BookReviewService
from app.manuscripts.schemas import ManuscriptAcceptRequest
from app.manuscripts.storage import ManuscriptConflictError
from app.novels.schemas import ChapterPlanUpdate, StoryArcUpdate
from app.workflows.async_queue import WorkflowAsyncQueue
from app.workflows.grounding import (
    ChapterWorkflowGroundingConflictError,
    ChapterWorkflowGroundingService,
)
from app.workflows.schemas import ChapterWorkflowRequest
from test_manuscripts import ManuscriptFixture


class BookReviewTests(ManuscriptFixture, unittest.TestCase):
    def test_public_operation_conflicting_with_plan_blocks_freeze_even_after_chapter_approval(self):
        beat = self.chapter_two.scene_beats[0]
        mandate = "由她携原手机在众人视线外操作，播放一次。"
        self.chapter_two = self.novel_service.update_chapter_plan(
            self.project.novel_id, self.chapter_two.chapter_plan_id,
            ChapterPlanUpdate(expected_revision=self.chapter_two.revision,
                              scene_beats=[beat.model_copy(update={"summary": mandate})]),
        )
        self._accept(self.chapter_one, self._long_content("前章核对资料")[:1200])
        conflict = "她取出手机，在里面大家看得见的地方按下播放键。"
        self._accept(self.chapter_two, "她点头。\n\n" + conflict + "\n" + "乙" * 1160)
        reviews = BookReviewService(novel_service=self.novel_service, manuscript_service=self.service,
                                    workflow_storage=self.workflow_storage)
        report = reviews.review(self.project.novel_id)
        self.assertEqual(report.status, "review_required")
        finding, = report.findings
        self.assertEqual(finding.code, "visible_device_operation")
        self.assertEqual(finding.expected, mandate)
        self.assertEqual(finding.observed, {"paragraph": 2, "excerpt": conflict})

    def test_unchanged_registration_with_two_times_routes_to_revision(self):
        self.chapter_two = self.novel_service.update_chapter_plan(
            self.project.novel_id, self.chapter_two.chapter_plan_id,
            ChapterPlanUpdate(expected_revision=self.chapter_two.revision,
                              continuity_dependencies=["听证室场次仍按本人登记进行。"]),
        )
        self._accept(self.chapter_one, "听证登记完成。\n下周二晚上七点到八点，排上了。\n" + "甲" * 1180)
        self._accept(self.chapter_two, "医院改期得本人。\n登记的是社区听证室，下午四点到六点。\n" + "乙" * 1180)
        reviews = BookReviewService(novel_service=self.novel_service, manuscript_service=self.service,
                                    workflow_storage=self.workflow_storage)
        novel = self.project.novel_id
        report = reviews.review(novel)
        self.assertEqual(report.status, "review_required")
        self.assertEqual(report.summary.review_required_chapters, [2])
        finding, = report.findings
        self.assertEqual(finding.code, "registered_schedule_changed")
        self.assertEqual(finding.expected["paragraph"], 2)
        self.assertEqual(finding.observed["slot"], "四点到六点")
        self.assertEqual(finding.finding_id, reviews.review(novel).findings[0].finding_id)
        service = BookRevisionBranchService(novel_service=self.novel_service, manuscript_service=self.service,
                                            review_service=reviews, storage=BookRevisionBranchStorage(self.novel_db))
        branch, _ = service.create(novel, BookRevisionBranchCreateRequest(
            snapshot_token=report.snapshot_token, expected_project_revision=report.project_revision,
            finding_ids=[finding.finding_id], idempotency_key="schedule-review",
        ))
        self.assertEqual(branch.impact.direct_chapter_numbers, [2])

    def test_schedule_check_distinguishes_offers_meetings_and_oral_corrections(self):
        from app.workflows.continuity_sources import registered_slot_change
        earlier = "听证登记完成。\n晚上七点到八点，排上了。"
        later = "登记的是听证室，下午四点到六点。"
        deps = ["听证场次仍按原登记进行。"]
        for old, new in (
            ("听证室七点到八点有一格。", later),
            ("听证室七点到八点可以，或者九点到十点。", later),
            (earlier, "昨天说的是九点，登记的是听证室七点到八点。"),
            (earlier, "听证已改期，逐一通知了居民。\n" + later),
            (earlier, "登记的是另一场讲座，下午四点到六点。"),
            (earlier, "登记的是听证室，19:00到20:00。"),
        ):
            with self.subTest(new=new):
                self.assertIsNone(registered_slot_change(deps, {16: old, 18: new}, 18))
        self.assertIsNone(registered_slot_change([], {16: earlier, 18: later}, 18))

    def test_next_chapter_checking_yesterdays_registered_copy_cannot_revert_an_interval(self):
        from app.workflows.continuity_sources import registered_slot_change
        earlier = "登记的是社区听证室，晚上七点到八点。"
        opening = "她走进听证室。\n她对照登记表复印件，四点到六点，又看了看昨天抄下的时段。"

        def compare(body, dep="承接第十八章记录", prior=earlier):
            return registered_slot_change([dep], {18: prior, 19: body}, 19,
                                          previous_dependencies=["听证室场次仍按登记走。"])

        before, after = compare(opening)
        self.assertEqual((before["paragraph"], after["paragraph"]), (1, 2))
        self.assertEqual(after["slot"], "四点到六点")
        self.assertEqual(compare(opening, prior=earlier + "她问：“谁做记录？”"), (
            {**before, "excerpt": earlier + "她问：“谁做记录？”"}, after,
        ))
        self.assertIsNone(compare(opening, prior=earlier.rstrip("。") + "可以吗？"))
        prior = "明天晚上七点到八点，听证室，我来核登记。"
        self.assertIsNone(compare(opening, prior=prior))
        self.assertEqual(compare(opening, prior=prior + "\n他拿出登记表。")[0]["slot"], "七点到八点")
        two_lines = "登记表摊在桌上。答复核对，明天七点到八点。\n他翻过登记表：“社区听证室。”"
        self.assertEqual(compare(opening, prior=two_lines)[0]["paragraph"], 1)
        self.assertIsNone(compare(opening, prior=two_lines.replace("社区听证室", "另有听证室")))
        self.assertIsNone(compare(opening, dep="承接第十七章"))
        self.assertIsNone(compare(opening.replace("昨天", "上月")))
        self.assertIsNone(compare(opening.replace("四点到六点", "七点到八点")))
        self.assertIsNone(compare(opening.replace("登记表", "另一场的登记表")))
        self.assertIsNone(compare(opening.replace("听证", "面试")))
        self.assertIsNone(compare(opening, prior="周二听证室七点到八点有一格。"))
        self.assertIsNone(compare(opening + "\n听证时段已改期，昨天通知全体。"))

    def test_explicit_recall_of_single_playback_keeps_its_period(self):
        from app.workflows.continuity_sources import playback_period_change
        link = "承接第十九章：录音已在听证室用原手机播放一次。"
        text = "社区听证室。\n按登记，晚上七点到八点。\n她播放了录音。"
        later = "下午放录音那部手机，还在你手里？"

        def compare(after=later, before=text, dependency=link):
            return playback_period_change([dependency], {19: before, 20: after}, 20)

        earlier, recalled = compare()
        self.assertEqual((earlier["paragraph"], earlier["period"]), (2, "晚上"))
        self.assertEqual((recalled["paragraph"], recalled["period"]), (1, "下午"))
        self.assertIsNone(compare(later.replace("下午", "晚上")))
        self.assertIsNone(compare(dependency="承接第19章：她在听证室听过录音。"))
        self.assertIsNone(compare("不是下午放录音。"))
        self.assertIsNone(compare("她下午领了药，问起播放录音的手机。"))
        self.assertIsNone(compare(before=text + "\n听证登记改期。"))
        self.assertIsNone(compare(before=text.replace("晚上", "")))
        self.assertIsNone(compare(before=text.replace("听证室", "会议室")))
        for short in ("周二晚", "星期六晚", "当晚", "明晚"):
            with self.subTest(short=short):
                booked = text.replace("晚上", short)
                self.assertEqual(compare(before=booked)[0]["period"], "晚上")
                self.assertIsNone(compare(later.replace("下午", "今晚"), before=booked))
                self.assertEqual(compare(later.replace("下午", "昨晚"),
                                         before=text.replace("晚上", "下午"))[1]["period"], "晚上")
        for vague in ("最晚", "早晚", "晚"):
            self.assertIsNone(compare(before=text.replace("晚上", vague)))

    def test_missing_or_broken_review_evidence_cannot_freeze_a_complete_book(self):
        self._accept(self.chapter_one, self._long_content("第一章推进")[:1200])
        self._accept(self.chapter_two, self._long_content("第二章推进")[:1200])
        reviews = BookReviewService(
            novel_service=self.novel_service, manuscript_service=self.service,
            workflow_storage=self.workflow_storage,
        )
        self.assertEqual(reviews.review(self.project.novel_id).status, "pass")
        scores = {key: 90 for key in (
            "continuity", "character_consistency", "world_consistency", "plot_logic",
            "prose_quality", "pacing", "emotion", "originality", "overall",
        )}
        for committee in ({}, [], {"quality_vector": scores},
                          {"decision": "pass", "quality_vector": scores, "findings": "bad"}):
            run = {"workflow_status": "completed", "result": {"committee_report": committee}}
            with self.subTest(committee=committee), patch.object(self.workflow_storage, "get_run", return_value=run):
                report = reviews.review(self.project.novel_id)
                self.assertEqual(report.status, "review_required")
                self.assertEqual(report.summary.quality_missing_chapters, [1, 2])
        with patch.object(self.workflow_storage, "get_run", side_effect=KeyError("missing")):
            report = reviews.review(self.project.novel_id)
            self.assertEqual(report.status, "review_required")
            self.assertEqual(report.summary.quality_missing_chapters, [1, 2])

    def test_committee_score_below_threshold_is_not_rounded_up_before_review(self):
        self._accept(self.chapter_one, self._long_content("第一章推进")[:1200])
        scores = {key: 90 for key in (
            "continuity", "character_consistency", "world_consistency", "plot_logic",
            "prose_quality", "pacing", "emotion", "originality",
        )}
        run = {"workflow_status": "completed", "result": {
            "committee_report": {"decision": "pass", "quality_vector": {**scores, "overall": 79.99999}},
        }}
        with patch.object(self.workflow_storage, "get_run", return_value=run):
            report = BookReviewService(
                novel_service=self.novel_service, manuscript_service=self.service,
            ).review(self.project.novel_id)
        self.assertIn("chapter_quality_dimension_below_threshold", [f.code for f in report.findings])

    def test_incomplete_review_does_not_age_obligations_through_unwritten_plans(self):
        self._accept(self.chapter_one, "甲" * 1200)
        reviews = BookReviewService(novel_service=self.novel_service, manuscript_service=self.service,
                                    workflow_storage=self.workflow_storage)
        state = reviews.story_state_service
        with patch.object(state, "obligation_report", wraps=state.obligation_report) as check:
            report = reviews.review(self.project.novel_id)
            check.assert_called_once_with(self.project.novel_id, as_of_chapter=1)
            self.assertEqual(report.status, "not_ready")
            self.assertEqual(report.summary.missing_acceptance_chapters, [2])
            self._accept(self.chapter_two, "乙" * 1200)
            reviews.review(self.project.novel_id)
            check.assert_called_with(self.project.novel_id, as_of_chapter=2)

    def test_length_revision_uses_frozen_source_and_enforces_book_review_limits(self):
        self._accept(self.chapter_one, "甲" * 1441)
        self._accept(self.chapter_two, "乙" * 900)
        reviews = BookReviewService(novel_service=self.novel_service, manuscript_service=self.service,
                                    workflow_storage=self.workflow_storage)
        report = reviews.review(self.project.novel_id)
        service = BookRevisionBranchService(novel_service=self.novel_service, manuscript_service=self.service,
                                            review_service=reviews, storage=BookRevisionBranchStorage(self.novel_db))
        novel = self.project.novel_id
        branch, _ = service.create(novel, BookRevisionBranchCreateRequest(
            snapshot_token=report.snapshot_token, expected_project_revision=report.project_revision,
            finding_ids=[f.finding_id for f in report.findings if f.code == "chapter_word_count_out_of_range"],
            idempotency_key="length-repair",
        ))
        tasks = service.execution_plan(novel, branch.branch_id).tasks
        self.assertEqual([t.chapter_number for t in tasks], [1, 2])
        grounding = ChapterWorkflowGroundingService(
            self.novel_service, manuscript_storage=self.manuscript_storage, workflow_storage=self.workflow_storage,
        )
        for task in tasks:
            request = ChapterWorkflowRequest(
                user_id=self.project.user_id, novel_id=novel, instruction=task.instruction,
                chapter_plan_id=task.chapter_plan_id, chapter_plan_revision=task.chapter_plan_revision,
            )
            prepared = service.prepare_workflow_request(novel, branch.branch_id, task.task_id, request)
            self.assertEqual(bool(prepared.metadata.get("book_revision_compact_output_contract")),
                             task.chapter_number == 1)
            self.assertIn("最多 1440", prepared.instruction)
            resolved = grounding.resolve(prepared)
            self.assertEqual(resolved.book_length_floor is not None, task.chapter_number == 1)
            boundary = resolved.metadata["chapter_boundary_contract"]
            self.assertEqual(boundary["minimum_non_whitespace_characters"], 1200)
            self.assertEqual(boundary["maximum_non_whitespace_characters"], 1440)
            prepared.metadata["chapter_boundary_contract"] = {
                "maximum_non_whitespace_characters": 1350, "required_terms": ["保留"],
            }
            tighter = grounding.resolve(prepared).metadata["chapter_boundary_contract"]
            self.assertEqual(tighter["maximum_non_whitespace_characters"], 1350)
            self.assertEqual(tighter["required_terms"], ["保留"])
            prepared.metadata["chapter_boundary_contract"] = {"minimum_non_whitespace_characters": 1500}
            with self.assertRaisesRegex(ChapterWorkflowGroundingConflictError, "length window"):
                grounding.resolve(prepared)

    def test_length_only_finding_marks_the_chapter_and_arc_for_review(self):
        self._accept(self.chapter_one, "甲" * 1441)
        self._accept(self.chapter_two, "乙" * 1440)
        report = BookReviewService(
            novel_service=self.novel_service, manuscript_service=self.service,
            workflow_storage=self.workflow_storage,
        ).review(self.project.novel_id)
        self.assertEqual(report.summary.review_required_chapters, [1])
        self.assertEqual([item.review_required for item in report.chapters], [True, False])
        self.assertEqual(report.arcs[0].status, "review_required")
        self.assertIn("chapter_word_count_out_of_range", [item.code for item in report.findings])
        self.assertNotIn("chapter_review_required", [item.code for item in report.findings])

    def test_low_chapter_score_is_not_hidden_by_book_average(self):
        self._accept(self.chapter_one, self._long_content("第一章推进")[:1200])
        self._accept(self.chapter_two, self._long_content("第二章推进")[:1200])
        vector = {key: 95 for key in (
            "continuity", "character_consistency", "world_consistency",
            "plot_logic", "prose_quality", "pacing", "emotion",
            "originality", "overall",
        )}
        low_vector = {**vector, "pacing": 60, "overall": 75}
        runs = [
            {"workflow_status": "completed", "result": {"committee_report": {
                "decision": "pass", "quality_vector": quality,
                "findings": [], "critic_failures": [], "hard_gate_failures": [],
            }}}
            for quality in (low_vector, vector)
        ]
        with patch.object(self.workflow_storage, "get_run", side_effect=runs):
            report = BookReviewService(
                novel_service=self.novel_service, manuscript_service=self.service,
                workflow_storage=self.workflow_storage,
            ).review(self.project.novel_id)
        self.assertEqual(report.summary.quality_vector["pacing"], 77.5)
        self.assertEqual(report.summary.quality_vector["overall"], 85)
        self.assertEqual(report.summary.review_required_chapters, [1])
        self.assertTrue(report.chapters[0].review_required)
        self.assertEqual(report.arcs[0].status, "review_required")
        self.assertEqual({item.path for item in report.findings
                          if item.code == "chapter_quality_dimension_below_threshold"}, {
            "chapters[1].quality_vector.pacing",
            "chapters[1].quality_vector.overall",
        })

    def test_incomplete_or_invalid_committee_scores_require_review(self):
        self._accept(self.chapter_one, self._long_content("第一章推进"))
        valid = {key: 90 for key in (
            "continuity", "character_consistency", "world_consistency",
            "plot_logic", "prose_quality", "pacing", "emotion",
            "originality", "overall",
        )}
        for value in (None, float("nan"), float("inf"), -1, 101, True, "broken"):
            with self.subTest(value=value):
                vector = {**valid, "pacing": value}
                run = {"workflow_status": "completed", "result": {"committee_report": {
                    "decision": "pass", "quality_vector": vector,
                }}}
                with patch.object(self.workflow_storage, "get_run", return_value=run):
                    report = BookReviewService(
                        novel_service=self.novel_service, manuscript_service=self.service,
                        workflow_storage=self.workflow_storage,
                    ).review(self.project.novel_id)
                self.assertEqual(report.summary.quality_missing_chapters, [1])
                self.assertEqual(report.summary.review_required_chapters, [1])
                self.assertNotIn("pacing", report.chapters[0].quality_vector)
                self.assertEqual(report.summary.quality_evaluated_chapters, 0)
                self.assertTrue(any(item.code == "quality_evidence_missing"
                                    for item in report.findings))

    @staticmethod
    def _long_content(label: str) -> str:
        return (f"{label}。" * 260).strip()

    def _accept(self, chapter, content: str):
        run_id = self.create_workflow(
            chapter=chapter,
            contents=[content],
        )
        imported = self.import_run(run_id)
        self.service.accept_revision(
            self.project.novel_id,
            imported.chapter.manuscript_chapter_id,
            imported.imported_revisions[-1].revision,
            ManuscriptAcceptRequest(
                expected_manuscript_revision=imported.chapter.revision,
            ),
        )

    def _prepare_action_coordinator(self, *, max_attempts: int = 3):
        """Build a ready coordinator using only the existing branch APIs."""
        repeated = "重复段落" * 50
        self._accept(self.chapter_one, repeated)
        self._accept(self.chapter_two, repeated)
        review_service = BookReviewService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
            workflow_storage=self.workflow_storage,
        )
        report = review_service.review(self.project.novel_id)
        finding = next(
            item
            for item in report.findings
            if item.code == "cross_chapter_exact_repetition"
        )
        branch_service = BookRevisionBranchService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
            review_service=review_service,
            storage=BookRevisionBranchStorage(self.novel_db),
        )
        branch, _ = branch_service.create(
            self.project.novel_id,
            BookRevisionBranchCreateRequest(
                snapshot_token=report.snapshot_token,
                expected_project_revision=report.project_revision,
                finding_ids=[finding.finding_id],
                idempotency_key="coordinator-branch",
            ),
        )
        for task in branch_service.execution_plan(
            self.project.novel_id, branch.branch_id
        ).tasks:
            chapter = self.chapter_one if task.chapter_number == 1 else self.chapter_two
            run_id = self.create_workflow(
                chapter=chapter,
                contents=[self._long_content(f"协调器修订第 {task.chapter_number} 章")],
                request_metadata=task.workflow_metadata,
                result_metadata=task.workflow_metadata,
            )
            current = next(
                item
                for item in self.service.list_chapters(self.project.novel_id)
                if item.chapter_number == task.chapter_number
            )
            imported = self.import_run(run_id, expected=current.revision)
            self.service.accept_revision(
                self.project.novel_id,
                imported.chapter.manuscript_chapter_id,
                imported.imported_revisions[-1].revision,
                ManuscriptAcceptRequest(
                    expected_manuscript_revision=imported.chapter.revision,
                ),
            )

        plan = branch_service.assessment_action_plan(
            self.project.novel_id, branch.branch_id
        )
        ready_actions = [item.action for item in plan.steps if item.status == "ready"]
        self.assertTrue(ready_actions)
        authorization, _ = branch_service.create_action_authorization(
            self.project.novel_id,
            branch.branch_id,
            BookRevisionActionAuthorizationCreateRequest(
                assessment_digest=plan.assessment_digest,
                plan_digest=plan.plan_digest,
                actions=[ready_actions[0]],
                expires_at=(datetime.now(timezone.utc) + timedelta(minutes=30)).isoformat(),
                idempotency_key="coordinator-authorization",
            ),
        )
        coordinator, deduplicated = branch_service.create_action_coordinator(
            self.project.novel_id,
            branch.branch_id,
            BookRevisionActionCoordinatorStartRequest(
                authorization_id=authorization.authorization_id,
                authorization_revision=authorization.revision,
                assessment_digest=plan.assessment_digest,
                plan_digest=plan.plan_digest,
                actions=authorization.actions,
                max_attempts_per_action=max_attempts,
                idempotency_key="coordinator-start",
            ),
        )
        self.assertFalse(deduplicated)
        return branch_service, branch, authorization, coordinator

    def test_action_coordinator_advances_one_step_and_is_idempotent(self):
        branch_service, branch, authorization, coordinator = (
            self._prepare_action_coordinator()
        )
        action = __import__("asyncio").run(
            branch_service.advance_action_coordinator(
                self.project.novel_id,
                branch.branch_id,
                coordinator.coordinator_id,
                BookRevisionActionCoordinatorAdvanceRequest(
                    expected_revision=coordinator.revision,
                    idempotency_key="coordinator-advance-1",
                ),
            )
        )
        self.assertEqual(action.status, "completed")
        self.assertEqual(action.current_action_index, 1)
        self.assertEqual(action.next_action, None)
        self.assertEqual(len(action.steps), 1)
        self.assertEqual(action.steps[0].status, "completed")
        self.assertEqual(action.authorization_status, "active")
        self.assertFalse(action.manuscript_acceptance_performed)
        self.assertFalse(action.authorizes_manuscript_acceptance)

        replay = __import__("asyncio").run(
            branch_service.advance_action_coordinator(
                self.project.novel_id,
                branch.branch_id,
                coordinator.coordinator_id,
                BookRevisionActionCoordinatorAdvanceRequest(
                    expected_revision=action.revision,
                    idempotency_key="coordinator-advance-1",
                ),
            )
        )
        self.assertTrue(replay.idempotent)
        self.assertEqual(replay.revision, action.revision)
        self.assertEqual(replay.steps, action.steps)

    def test_action_coordinator_heartbeat_keeps_long_step_owned(self):
        branch_service, branch, _authorization, coordinator = (
            self._prepare_action_coordinator()
        )
        heartbeat_service = BookRevisionBranchService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
            review_service=branch_service.review_service,
            storage=branch_service.storage,
            assessment_action_lease_seconds=1,
        )
        original_execute = heartbeat_service.execute_assessment_action
        observed_expiry = []

        async def slow_success(novel_id, branch_id, payload):
            import asyncio

            await asyncio.sleep(1.2)
            active = heartbeat_service.storage.get_action_coordinator(
                novel_id, branch_id, coordinator.coordinator_id
            )
            observed_expiry.append(active.lease_expires_at)
            return SimpleNamespace(
                status="completed",
                action_id="slow-completed",
                assessment_digest=payload.assessment_digest,
                result={},
                blockers=[],
                writes_performed=False,
            )

        heartbeat_service.execute_assessment_action = slow_success
        try:
            result = __import__("asyncio").run(
                heartbeat_service.advance_action_coordinator(
                    self.project.novel_id,
                    branch.branch_id,
                    coordinator.coordinator_id,
                    BookRevisionActionCoordinatorAdvanceRequest(
                        expected_revision=coordinator.revision,
                        idempotency_key="coordinator-heartbeat",
                    ),
                )
            )
        finally:
            heartbeat_service.execute_assessment_action = original_execute
        self.assertEqual(result.status, "completed")
        self.assertEqual(len(observed_expiry), 1)
        self.assertGreater(
            datetime.fromisoformat(observed_expiry[0]), datetime.now(timezone.utc)
        )

    def test_action_coordinator_worker_advances_persisted_ready_row(self):
        branch_service, branch, _authorization, coordinator = (
            self._prepare_action_coordinator()
        )
        worker = BookRevisionCoordinatorWorker(
            branch_service=branch_service,
            batch_size=10,
            enabled=True,
        )

        first = __import__("asyncio").run(worker.run_once())
        self.assertEqual(first.scanned, 1)
        self.assertEqual(first.attempted, 1)
        self.assertEqual(first.completed, 1)

        stored = branch_service.get_action_coordinator(
            self.project.novel_id,
            branch.branch_id,
            coordinator.coordinator_id,
        )
        self.assertEqual(stored.status, "completed")
        self.assertEqual(stored.current_action_index, 1)
        self.assertEqual(len(stored.steps), 1)
        second = __import__("asyncio").run(worker.run_once())
        self.assertEqual(second.scanned, 0)
        self.assertEqual(second.attempted, 0)

    def test_action_coordinator_stops_after_max_attempts(self):
        branch_service, branch, _authorization, coordinator = (
            self._prepare_action_coordinator(max_attempts=2)
        )
        original_execute = branch_service.execute_assessment_action

        async def always_fail(novel_id, branch_id, payload):
            return SimpleNamespace(
                status="failed",
                action_id=f"failed-{payload.idempotency_key}",
                assessment_digest=payload.assessment_digest,
                result={},
                blockers=[],
                writes_performed=False,
            )

        branch_service.execute_assessment_action = always_fail
        try:
            first = __import__("asyncio").run(
                branch_service.advance_action_coordinator(
                    self.project.novel_id,
                    branch.branch_id,
                    coordinator.coordinator_id,
                    BookRevisionActionCoordinatorAdvanceRequest(
                        expected_revision=coordinator.revision,
                        idempotency_key="coordinator-fail-1",
                    ),
                )
            )
            self.assertEqual(first.status, "ready")
            self.assertEqual(first.current_action_attempt, 1)
            self.assertEqual(first.current_action_index, 0)
            self.assertTrue(first.blockers == [])

            second = __import__("asyncio").run(
                branch_service.advance_action_coordinator(
                    self.project.novel_id,
                    branch.branch_id,
                    coordinator.coordinator_id,
                    BookRevisionActionCoordinatorAdvanceRequest(
                        expected_revision=first.revision,
                        idempotency_key="coordinator-fail-2",
                    ),
                )
            )
            self.assertEqual(second.status, "failed")
            self.assertEqual(second.current_action_attempt, 2)
            self.assertEqual(second.current_action_index, 0)
            self.assertEqual(second.steps[-1].status, "failed")
        finally:
            branch_service.execute_assessment_action = original_execute

        with self.assertRaisesRegex(RuntimeError, "terminal"):
            __import__("asyncio").run(
                branch_service.advance_action_coordinator(
                    self.project.novel_id,
                    branch.branch_id,
                    coordinator.coordinator_id,
                    BookRevisionActionCoordinatorAdvanceRequest(
                        expected_revision=second.revision,
                        idempotency_key="coordinator-fail-3",
                    ),
                )
            )

    def test_action_coordinator_fails_closed_when_authorization_is_revoked(self):
        branch_service, branch, authorization, coordinator = (
            self._prepare_action_coordinator()
        )
        revoked, _ = branch_service.revoke_action_authorization(
            self.project.novel_id,
            branch.branch_id,
            authorization.authorization_id,
            BookRevisionActionAuthorizationRevokeRequest(
                expected_revision=authorization.revision,
                idempotency_key="coordinator-revoke",
                reason="作者暂停书级自动修订",
            ),
        )
        self.assertEqual(revoked.status, "revoked")

        with self.assertRaisesRegex(RuntimeError, "authorization"):
            __import__("asyncio").run(
                branch_service.advance_action_coordinator(
                    self.project.novel_id,
                    branch.branch_id,
                    coordinator.coordinator_id,
                    BookRevisionActionCoordinatorAdvanceRequest(
                        expected_revision=coordinator.revision,
                        idempotency_key="coordinator-after-revoke",
                    ),
                )
            )
        stored = branch_service.get_action_coordinator(
            self.project.novel_id, branch.branch_id, coordinator.coordinator_id
        )
        self.assertEqual(stored.status, "ready")
        self.assertEqual(stored.authorization_status, "revoked")
        self.assertEqual(stored.revision, coordinator.revision)

    def test_book_review_counts_only_accepted_chapters_and_is_read_only(self):
        self._accept(self.chapter_one, self._long_content("第一章推进"))
        self.create_workflow(
            chapter=self.chapter_two,
            contents=[self._long_content("第二章候选")],
        )
        before_project = self.novel_service.get_project(self.project.novel_id)
        report = BookReviewService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
            workflow_storage=self.workflow_storage,
        ).review(self.project.novel_id)
        with self.novel_service.storage._connect() as conn:
            self.assertEqual(
                conn.execute(
                    "SELECT COUNT(*) FROM book_review_findings"
                ).fetchone()[0],
                0,
            )

        self.assertEqual(report.status, "not_ready")
        self.assertEqual(report.summary.planned_chapters, 2)
        self.assertEqual(report.summary.accepted_chapters, 1)
        self.assertEqual(report.summary.completion_ratio, 0.5)
        self.assertEqual(report.summary.missing_acceptance_chapters, [2])
        self.assertEqual(report.snapshot_token, BookReviewService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
            workflow_storage=self.workflow_storage,
        ).review(self.project.novel_id).snapshot_token)
        self.assertEqual(
            self.novel_service.get_project(self.project.novel_id).revision,
            before_project.revision,
        )

    def test_book_review_detects_cross_chapter_exact_repetition(self):
        repeated = "重复段落" * 50
        self._accept(self.chapter_one, repeated)
        self._accept(self.chapter_two, repeated)
        report = BookReviewService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
            workflow_storage=self.workflow_storage,
        ).review(self.project.novel_id)

        self.assertEqual(report.status, "review_required")
        self.assertTrue(report.summary.duplicate_chapter_pairs)
        self.assertTrue(
            any(item.code == "cross_chapter_exact_repetition" for item in report.findings)
        )

    def test_book_review_source_mismatch_is_blocking(self):
        self._accept(self.chapter_one, self._long_content("第一章推进"))
        with self.novel_service.storage._connect() as conn:
            conn.execute(
                """
                UPDATE manuscript_revisions
                SET source_chapter_plan_revision = source_chapter_plan_revision + 1
                WHERE manuscript_chapter_id = (
                    SELECT manuscript_chapter_id
                    FROM manuscript_chapters
                    WHERE novel_id = ? AND chapter_number = 1
                ) AND revision = 1
                """,
                (self.project.novel_id,),
            )
            conn.commit()

        report = BookReviewService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
            workflow_storage=self.workflow_storage,
        ).review(self.project.novel_id)
        finding = next(
            item for item in report.findings if item.code == "accepted_source_mismatch"
        )
        self.assertTrue(finding.blocking)
        self.assertEqual(report.status, "not_ready")

    def test_book_review_verified_historical_source_survives_arc_refresh(self):
        self._accept(self.chapter_one, self._long_content("第一章推进"))
        self.novel_service.update_story_arc(
            self.project.novel_id, self.arc.arc_id,
            StoryArcUpdate(
                expected_revision=self.arc.revision,
                target_chapter_end=2,
                closing_state="第二章结束后关闭弧段。",
            ),
        )
        self.novel_service.update_chapter_plan(
            self.project.novel_id, self.chapter_one.chapter_plan_id,
            ChapterPlanUpdate(
                expected_revision=self.chapter_one.revision,
                metadata={"source_revision_refresh_round": 1},
            ),
        )
        report = BookReviewService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
            workflow_storage=self.workflow_storage,
        ).review(self.project.novel_id)
        self.assertFalse(any(
            item.code == "accepted_source_mismatch" for item in report.findings
        ))

    def test_book_review_changed_chapter_contract_still_blocks_historical_source(self):
        self._accept(self.chapter_one, self._long_content("第一章推进"))
        self.novel_service.update_chapter_plan(
            self.project.novel_id, self.chapter_one.chapter_plan_id,
            ChapterPlanUpdate(
                expected_revision=self.chapter_one.revision,
                objective="改写第一章目标。",
            ),
        )
        report = BookReviewService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
            workflow_storage=self.workflow_storage,
        ).review(self.project.novel_id)
        finding = next(
            item for item in report.findings
            if item.code == "accepted_source_mismatch"
        )
        self.assertTrue(finding.blocking)

    def test_book_review_counts_non_whitespace_chapter_characters(self):
        content = ("潮位上升。\n\n" * 260).strip()
        self._accept(self.chapter_one, content)
        report = BookReviewService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
            workflow_storage=self.workflow_storage,
        ).review(self.project.novel_id)
        self.assertEqual(
            report.chapters[0].actual_word_count,
            sum(not char.isspace() for char in content),
        )

    def test_book_review_allows_target_retune_without_changing_chapter_story(self):
        self._accept(self.chapter_one, self._long_content("第一章推进"))
        self.novel_service.update_chapter_plan(
            self.project.novel_id, self.chapter_one.chapter_plan_id,
            ChapterPlanUpdate(
                expected_revision=self.chapter_one.revision,
                target_word_count=1400,
            ),
        )
        report = BookReviewService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
            workflow_storage=self.workflow_storage,
        ).review(self.project.novel_id)
        self.assertFalse(any(
            item.code == "accepted_source_mismatch" for item in report.findings
        ))

    def test_book_review_revision_guard_and_api_route(self):
        report_service = BookReviewService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
            workflow_storage=self.workflow_storage,
        )
        with self.assertRaisesRegex(RuntimeError, "revision changed"):
            report_service.review(
                self.project.novel_id,
                expected_project_revision=self.project.revision + 1,
            )

        previous = book_review_api.service
        book_review_api.service = report_service
        try:
            response = __import__("asyncio").run(
                book_review_api.review_book(
                    self.project.novel_id,
                    expected_project_revision=None,
                )
            )
            self.assertEqual(response.data.novel_id, self.project.novel_id)
            self.assertEqual(book_review_api.router.routes[0].path, "/novels/{novel_id}/book-review")
        finally:
            book_review_api.service = previous

    def test_finding_handling_is_snapshot_bound_and_optimistic(self):
        repeated = "重复段落" * 50
        self._accept(self.chapter_one, repeated)
        self._accept(self.chapter_two, repeated)
        report = BookReviewService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
            workflow_storage=self.workflow_storage,
        ).review(self.project.novel_id)
        finding = next(
            item for item in report.findings
            if item.code == "cross_chapter_exact_repetition"
        )
        service = BookReviewService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
            workflow_storage=self.workflow_storage,
        )
        updated = service.update_finding(
            self.project.novel_id,
            finding.finding_id,
            snapshot_token=report.snapshot_token,
            expected_revision=finding.handling_revision,
            status="acknowledged",
            note="安排书级修订分支处理",
        )
        self.assertEqual(updated.handling_status, "acknowledged")
        self.assertEqual(updated.handling_revision, 1)
        self.assertEqual(updated.handling_note, "安排书级修订分支处理")
        listed = service.list_findings(
            self.project.novel_id,
            snapshot_token=report.snapshot_token,
        )
        listed_finding = next(
            item for item in listed if item.finding_id == finding.finding_id
        )
        self.assertEqual(listed_finding.handling_status, "acknowledged")
        with self.assertRaisesRegex(RuntimeError, "handling revision changed"):
            service.update_finding(
                self.project.novel_id,
                finding.finding_id,
                snapshot_token=report.snapshot_token,
                expected_revision=0,
                status="resolved",
            )
        with self.assertRaisesRegex(RuntimeError, "snapshot token is stale"):
            service.update_finding(
                self.project.novel_id,
                finding.finding_id,
                snapshot_token="stale-token",
                expected_revision=1,
                status="resolved",
            )

    def test_finding_state_does_not_make_book_review_pass(self):
        repeated = "重复段落" * 50
        self._accept(self.chapter_one, repeated)
        self._accept(self.chapter_two, repeated)
        service = BookReviewService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
            workflow_storage=self.workflow_storage,
        )
        report = service.review(self.project.novel_id)
        finding = report.findings[0]
        service.update_finding(
            self.project.novel_id,
            finding.finding_id,
            snapshot_token=report.snapshot_token,
            expected_revision=0,
            status="wont_fix",
        )
        refreshed = service.review(self.project.novel_id)
        self.assertEqual(refreshed.status, "review_required")
        current = next(item for item in refreshed.findings if item.finding_id == finding.finding_id)
        self.assertEqual(current.handling_status, "wont_fix")

    def test_handled_finding_becomes_stale_after_snapshot_changes(self):
        repeated = "重复段落" * 50
        self._accept(self.chapter_one, repeated)
        self._accept(self.chapter_two, repeated)
        service = BookReviewService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
            workflow_storage=self.workflow_storage,
        )
        report = service.review(self.project.novel_id)
        finding = next(
            item for item in report.findings
            if item.code == "cross_chapter_exact_repetition"
        )
        service.update_finding(
            self.project.novel_id,
            finding.finding_id,
            snapshot_token=report.snapshot_token,
            expected_revision=0,
            status="acknowledged",
        )

        detail = self.service.get_chapter(
            self.project.novel_id,
            next(
                item.manuscript_chapter_id
                for item in self.service.list_chapters(self.project.novel_id)
                if item.chapter_number == 1
            ),
        )
        run_id = self.create_workflow(
            chapter=self.chapter_one,
            contents=[self._long_content("第一章新修订")],
        )
        imported = self.import_run(run_id, expected=detail.chapter.revision)
        self.service.accept_revision(
            self.project.novel_id,
            imported.chapter.manuscript_chapter_id,
            imported.imported_revisions[-1].revision,
            ManuscriptAcceptRequest(
                expected_manuscript_revision=imported.chapter.revision,
            ),
        )
        refreshed = service.review(self.project.novel_id)
        stale = next(
            item for item in refreshed.stale_findings
            if item.finding_id == finding.finding_id
        )
        self.assertNotEqual(refreshed.snapshot_token, report.snapshot_token)
        self.assertTrue(stale.stale)
        self.assertEqual(stale.handling_status, "acknowledged")

    def test_finding_api_handlers_are_snapshot_and_revision_bound(self):
        repeated = "重复段落" * 50
        self._accept(self.chapter_one, repeated)
        self._accept(self.chapter_two, repeated)
        service = BookReviewService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
            workflow_storage=self.workflow_storage,
        )
        report = service.review(self.project.novel_id)
        finding = report.findings[0]
        previous = book_review_api.service
        book_review_api.service = service
        try:
            listed = __import__("asyncio").run(
                book_review_api.list_book_review_findings(
                    self.project.novel_id,
                    snapshot_token=report.snapshot_token,
                )
            )
            self.assertTrue(any(item.finding_id == finding.finding_id for item in listed.data))
            updated = __import__("asyncio").run(
                book_review_api.update_book_review_finding(
                    self.project.novel_id,
                    finding.finding_id,
                    BookReviewFindingUpdateRequest(
                        snapshot_token=report.snapshot_token,
                        expected_revision=0,
                        status="resolved",
                    ),
                )
            )
            self.assertEqual(updated.data.handling_status, "resolved")
        finally:
            book_review_api.service = previous

    def test_revision_branch_is_candidate_only_and_computes_downstream_impact(self):
        repeated = "重复段落" * 50
        self._accept(self.chapter_one, repeated)
        self._accept(self.chapter_two, repeated)
        review_service = BookReviewService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
            workflow_storage=self.workflow_storage,
        )
        report = review_service.review(self.project.novel_id)
        finding = next(
            item for item in report.findings
            if item.code == "cross_chapter_exact_repetition"
        )
        branch_service = BookRevisionBranchService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
            review_service=review_service,
            storage=BookRevisionBranchStorage(self.novel_db),
        )
        before = [
            self.service.get_chapter(
                self.project.novel_id, item.manuscript_chapter_id
            )
            for item in self.service.list_chapters(self.project.novel_id)
        ]
        branch, deduplicated = branch_service.create(
            self.project.novel_id,
            BookRevisionBranchCreateRequest(
                snapshot_token=report.snapshot_token,
                expected_project_revision=report.project_revision,
                finding_ids=[finding.finding_id],
                instruction="删除重复段落并保持第二章承接。",
                idempotency_key="book-revision-repeat-1",
            ),
        )
        self.assertFalse(deduplicated)
        self.assertTrue(branch.candidate_only)
        self.assertFalse(branch.writes_performed)
        self.assertEqual(branch.impact.direct_chapter_numbers, [1, 2])
        self.assertEqual(branch.impact.continuity_recheck_chapters, [1, 2])
        self.assertEqual(branch.impact.story_state_replay_from_chapter, 1)
        self.assertEqual(len(branch.source_chapters), 2)
        execution = branch_service.execution_plan(
            self.project.novel_id,
            branch.branch_id,
        )
        self.assertTrue(execution.candidate_only)
        self.assertFalse(execution.writes_performed)
        self.assertEqual(execution.ready_count, 2)
        self.assertEqual(execution.blocked_count, 0)
        self.assertEqual(
            [item.chapter_number for item in execution.tasks],
            [1, 2],
        )
        self.assertTrue(all(item.status == "ready" for item in execution.tasks))
        self.assertTrue(all(item.source_content_hash for item in execution.tasks))
        self.assertTrue(all(item.task_id.startswith("book_revision_task_") for item in execution.tasks))
        after = [
            self.service.get_chapter(
                self.project.novel_id, item.manuscript_chapter_id
            )
            for item in self.service.list_chapters(self.project.novel_id)
        ]
        self.assertEqual(before, after)
        duplicate, deduplicated = branch_service.create(
            self.project.novel_id,
            BookRevisionBranchCreateRequest(
                snapshot_token=report.snapshot_token,
                expected_project_revision=report.project_revision,
                finding_ids=[finding.finding_id],
                instruction="删除重复段落并保持第二章承接。",
                idempotency_key="book-revision-repeat-1",
            ),
        )
        self.assertTrue(deduplicated)
        self.assertEqual(duplicate.branch_id, branch.branch_id)

    def test_revision_task_instruction_preserves_plan_boundary_and_terminal_closing(self):
        repeated = "重复段落" * 50
        self._accept(self.chapter_one, repeated)
        self._accept(self.chapter_two, repeated)
        review_service = BookReviewService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
            workflow_storage=self.workflow_storage,
        )
        report = review_service.review(self.project.novel_id)
        finding = next(
            item for item in report.findings
            if item.code == "cross_chapter_exact_repetition"
        )
        branch_service = BookRevisionBranchService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
            review_service=review_service,
            storage=BookRevisionBranchStorage(self.novel_db),
        )
        branch, _ = branch_service.create(
            self.project.novel_id,
            BookRevisionBranchCreateRequest(
                snapshot_token=report.snapshot_token,
                expected_project_revision=report.project_revision,
                finding_ids=[finding.finding_id],
                instruction="只压缩重复，保持原章节收束。",
                idempotency_key="revision-instruction-contract",
            ),
        )
        task = branch_service.execution_plan(
            self.project.novel_id, branch.branch_id
        ).tasks[0]
        self.assertIn("不得新增计划外观察", task.instruction)
        self.assertIn("closing_state", task.instruction)
        self.assertIn("只保留一次完整呈现", task.instruction)
        self.assertIn("不得追加离场、下一步或解释", task.instruction)

    def test_post_acceptance_assessment_is_read_only_before_candidate_acceptance(self):
        repeated = "重复段落" * 50
        self._accept(self.chapter_one, repeated)
        self._accept(self.chapter_two, repeated)
        review_service = BookReviewService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
            workflow_storage=self.workflow_storage,
        )
        report = review_service.review(self.project.novel_id)
        finding = next(
            item for item in report.findings
            if item.code == "cross_chapter_exact_repetition"
        )
        branch_service = BookRevisionBranchService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
            review_service=review_service,
            storage=BookRevisionBranchStorage(self.novel_db),
        )
        before = [
            self.service.get_chapter(
                self.project.novel_id,
                item.manuscript_chapter_id,
            )
            for item in self.service.list_chapters(self.project.novel_id)
        ]
        branch, _ = branch_service.create(
            self.project.novel_id,
            BookRevisionBranchCreateRequest(
                snapshot_token=report.snapshot_token,
                expected_project_revision=report.project_revision,
                finding_ids=[finding.finding_id],
                idempotency_key="assessment-before-acceptance",
            ),
        )
        assessment = branch_service.post_acceptance_assessment(
            self.project.novel_id,
            branch.branch_id,
        )
        self.assertEqual(assessment.status, "awaiting_acceptance")
        self.assertEqual(assessment.branch_candidate_accepted_chapter_numbers, [])
        self.assertEqual(assessment.candidate_pending_acceptance_chapter_numbers, [])
        self.assertIn("generate_candidate", assessment.recommended_actions)
        self.assertTrue(assessment.candidate_only)
        self.assertFalse(assessment.writes_performed)
        after = [
            self.service.get_chapter(
                self.project.novel_id,
                item.manuscript_chapter_id,
            )
            for item in self.service.list_chapters(self.project.novel_id)
        ]
        self.assertEqual(before, after)

    def test_post_acceptance_assessment_detects_pending_branch_candidate(self):
        repeated = "重复段落" * 50
        self._accept(self.chapter_one, repeated)
        self._accept(self.chapter_two, repeated)
        review_service = BookReviewService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
            workflow_storage=self.workflow_storage,
        )
        report = review_service.review(self.project.novel_id)
        finding = next(
            item for item in report.findings
            if item.code == "cross_chapter_exact_repetition"
        )
        branch_service = BookRevisionBranchService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
            review_service=review_service,
            storage=BookRevisionBranchStorage(self.novel_db),
        )
        branch, _ = branch_service.create(
            self.project.novel_id,
            BookRevisionBranchCreateRequest(
                snapshot_token=report.snapshot_token,
                expected_project_revision=report.project_revision,
                finding_ids=[finding.finding_id],
                idempotency_key="assessment-pending-candidate",
            ),
        )
        task = branch_service.execution_plan(
            self.project.novel_id,
            branch.branch_id,
        ).tasks[0]
        run_id = self.create_workflow(
            chapter=self.chapter_one,
            contents=[self._long_content("书级修订候选")],
            request_metadata=task.workflow_metadata,
            result_metadata=task.workflow_metadata,
        )
        current = next(
            item for item in self.service.list_chapters(self.project.novel_id)
            if item.chapter_number == 1
        )
        self.import_run(run_id, expected=current.revision)
        assessment = branch_service.post_acceptance_assessment(
            self.project.novel_id,
            branch.branch_id,
        )
        chapter = next(item for item in assessment.chapters if item.chapter_number == 1)
        self.assertEqual(assessment.status, "awaiting_acceptance")
        self.assertEqual(chapter.acceptance_status, "candidate_pending_acceptance")
        self.assertEqual(assessment.candidate_pending_acceptance_chapter_numbers, [1])
        self.assertIn("accept_candidate", assessment.recommended_actions)

    def test_post_acceptance_assessment_requires_recheck_after_branch_acceptance(self):
        repeated = "重复段落" * 50
        self._accept(self.chapter_one, repeated)
        self._accept(self.chapter_two, repeated)
        review_service = BookReviewService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
            workflow_storage=self.workflow_storage,
        )
        report = review_service.review(self.project.novel_id)
        finding = next(
            item for item in report.findings
            if item.code == "cross_chapter_exact_repetition"
        )
        branch_service = BookRevisionBranchService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
            review_service=review_service,
            storage=BookRevisionBranchStorage(self.novel_db),
        )
        branch, _ = branch_service.create(
            self.project.novel_id,
            BookRevisionBranchCreateRequest(
                snapshot_token=report.snapshot_token,
                expected_project_revision=report.project_revision,
                finding_ids=[finding.finding_id],
                idempotency_key="assessment-after-acceptance",
            ),
        )
        task = next(
            item for item in branch_service.execution_plan(
                self.project.novel_id,
                branch.branch_id,
            ).tasks
            if item.chapter_number == 1
        )
        run_id = self.create_workflow(
            chapter=self.chapter_one,
            contents=[self._long_content("已接受书级修订")],
            request_metadata=task.workflow_metadata,
            result_metadata=task.workflow_metadata,
        )
        current = next(
            item for item in self.service.list_chapters(self.project.novel_id)
            if item.chapter_number == 1
        )
        imported = self.import_run(run_id, expected=current.revision)
        self.service.accept_revision(
            self.project.novel_id,
            imported.chapter.manuscript_chapter_id,
            imported.imported_revisions[-1].revision,
            ManuscriptAcceptRequest(
                expected_manuscript_revision=imported.chapter.revision,
            ),
        )
        assessment = branch_service.post_acceptance_assessment(
            self.project.novel_id,
            branch.branch_id,
        )
        chapter = next(item for item in assessment.chapters if item.chapter_number == 1)
        self.assertEqual(assessment.status, "recheck_required")
        self.assertEqual(assessment.branch_candidate_accepted_chapter_numbers, [1])
        self.assertEqual(chapter.acceptance_status, "branch_candidate_accepted")
        self.assertEqual(assessment.continuity_recheck_chapter_numbers, [1, 2])
        self.assertEqual(assessment.story_state_replay_from_chapter, 1)
        self.assertTrue(assessment.story_state_replay_required)
        self.assertIn("run_continuity_recheck", assessment.recommended_actions)
        self.assertIn("replay_story_state", assessment.recommended_actions)
        self.assertFalse(assessment.writes_performed)
        continuity = branch_service.continuity_recheck_report(
            self.project.novel_id,
            branch.branch_id,
        )
        self.assertEqual(continuity.checked_chapter_numbers, [1, 2])
        self.assertIn(continuity.status, {"pass", "review_required"})
        self.assertNotIn(
            "book_review_snapshot_not_refreshed",
            {item.code for item in continuity.blockers},
        )
        self.assertEqual(len(continuity.report_digest), 64)
        self.assertTrue(continuity.candidate_only)
        self.assertFalse(continuity.writes_performed)

    def test_editorial_branch_requires_exact_citations_and_preserves_report(self):
        one, two = "我一次都没有去过那里。", "我那一次就坐在靠窗的位置。"
        self._accept(self.chapter_one, (one + "\n\n" + "甲" * 1200)[:1202])
        self._accept(self.chapter_two, ("乙" * 1188 + "\n" + two))
        novel = self.project.novel_id
        reviews = BookReviewService(novel_service=self.novel_service, manuscript_service=self.service,
                                    workflow_storage=self.workflow_storage)
        service = BookRevisionBranchService(novel_service=self.novel_service, manuscript_service=self.service,
                                             review_service=reviews, storage=BookRevisionBranchStorage(self.novel_db))
        report = reviews.review(novel)
        self.assertEqual(report.status, "pass")
        a = dict(chapter_number=1, paragraph=1, quote=one)
        b = dict(chapter_number=2, paragraph=2, quote=two)
        inputs = dict(snapshot_token=report.snapshot_token, expected_project_revision=report.project_revision,
                      chapter_number=1, observation="同一人的两份陈述没有解释差异。", citations=[a, b],
                      instruction="核实第一处陈述，不提前剧透。", idempotency_key="editor-check")
        def request(**kwargs):
            return BookEditorialRevisionRequest.model_validate({**inputs, **kwargs})
        for citations in ([a, a], [b, a], [a], [a, {**a, "paragraph": 2}]):
            with self.subTest(citations=citations), self.assertRaises(ValueError):
                request(citations=citations)
        for edit in (dict(snapshot_token="stale"), dict(citations=[a, {**b, "quote": one}]),
                     dict(citations=[a, {**b, "paragraph": 1}]),
                     dict(citations=[a, {**b, "quote": "乙" * 12, "paragraph": 1}])):
            with self.subTest(edit=edit), self.assertRaises(RuntimeError):
                service.create(novel, request(**edit))
        self.assertEqual(service.list(novel), [])
        branch, duplicate = service.create(novel, request())
        self.assertFalse(duplicate)
        self.assertTrue(service.create(novel, request())[1])
        self.assertEqual(branch.impact.direct_chapter_numbers, [1])
        self.assertEqual(branch.impact.continuity_recheck_chapters, [1, 2])
        self.assertEqual(reviews.review(novel).findings, report.findings)
        task, = service.execution_plan(novel, branch.branch_id).tasks
        self.assertEqual(task.status, "ready")
        self.assertIn(one, task.instruction)
        self.assertNotIn(two, task.instruction)
        self.assertEqual(task.editorial_paragraphs, [1])
        request_payload = ChapterWorkflowRequest(
            novel_id=novel, user_id=self.project.user_id, instruction=task.instruction,
            chapter_plan_id=task.chapter_plan_id, chapter_plan_revision=task.chapter_plan_revision,
            provider="deepseek", auto_rewrite=False, max_revision_rounds=0,
        )
        prepare = lambda req: service.prepare_workflow_request(novel, branch.branch_id, task.task_id, req)
        prepared = prepare(request_payload)
        self.assertNotIn("book_revision_passages", request_payload.metadata)
        self.assertFalse(task.matches_editorial_scope(request_payload.metadata))
        self.assertTrue(task.matches_editorial_scope(prepared.metadata))
        self.assertEqual(prepared, prepare(prepared))
        span, = prepared.metadata["book_revision_passages"]["spans"]
        self.assertEqual((span["start"], span["end"], span["aim"]), (1, 1, len(one)))
        span["end"] = 2
        with self.assertRaisesRegex(RuntimeError, "cited paragraphs"):
            prepare(prepared)
        with self.assertRaises(RuntimeError):
            service.create(novel, request(observation="替换原编辑意见后不能复用相同幂等键。"))
        original = self.service.get_chapter
        def drift(novel_id, chapter_id):
            result = original(novel_id, chapter_id)
            if result.chapter.chapter_number == 2:
                result.accepted.content += "!"
            return result
        with patch.object(self.service, "get_chapter", side_effect=drift):
            task, = service.execution_plan(novel, branch.branch_id).tasks
            self.assertIn("editorial_source_changed", [b.code for b in task.blockers])

    def test_revision_branch_rejects_stale_snapshot_and_unknown_finding(self):
        self._accept(self.chapter_one, self._long_content("第一章推进"))
        review_service = BookReviewService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
            workflow_storage=self.workflow_storage,
        )
        report = review_service.review(self.project.novel_id)
        branch_service = BookRevisionBranchService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
            review_service=review_service,
            storage=BookRevisionBranchStorage(self.novel_db),
        )
        with self.assertRaisesRegex(RuntimeError, "snapshot token is stale"):
            branch_service.create(
                self.project.novel_id,
                BookRevisionBranchCreateRequest(
                    snapshot_token="stale",
                    expected_project_revision=report.project_revision,
                    finding_ids=[report.findings[0].finding_id],
                    idempotency_key="stale-branch",
                ),
            )
        with self.assertRaisesRegex(RuntimeError, "not present"):
            branch_service.create(
                self.project.novel_id,
                BookRevisionBranchCreateRequest(
                    snapshot_token=report.snapshot_token,
                    expected_project_revision=report.project_revision,
                    finding_ids=["missing-finding"],
                    idempotency_key="missing-finding-branch",
                ),
            )

    def test_revision_branch_api_handlers_return_candidate_only_plan(self):
        repeated = "重复段落" * 50
        self._accept(self.chapter_one, repeated)
        self._accept(self.chapter_two, repeated)
        review_service = BookReviewService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
            workflow_storage=self.workflow_storage,
        )
        report = review_service.review(self.project.novel_id)
        finding = next(
            item for item in report.findings
            if item.code == "cross_chapter_exact_repetition"
        )
        branch_service = BookRevisionBranchService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
            review_service=review_service,
            storage=BookRevisionBranchStorage(self.novel_db),
        )
        previous_review = book_review_api.service
        previous_branch = book_review_api.branch_service
        book_review_api.service = review_service
        book_review_api.branch_service = branch_service
        try:
            created = __import__("asyncio").run(
                book_review_api.create_book_revision_branch(
                    self.project.novel_id,
                    BookRevisionBranchCreateRequest(
                        snapshot_token=report.snapshot_token,
                        expected_project_revision=report.project_revision,
                        finding_ids=[finding.finding_id],
                        idempotency_key="api-revision-branch",
                    ),
                )
            )
            self.assertTrue(created.data.candidate_only)
            listed = __import__("asyncio").run(
                book_review_api.list_book_revision_branches(
                    self.project.novel_id,
                )
            )
            self.assertEqual(listed.data[0].branch_id, created.data.branch_id)
            detail = __import__("asyncio").run(
                book_review_api.get_book_revision_branch(
                    self.project.novel_id,
                    created.data.branch_id,
                )
            )
            self.assertEqual(detail.data.branch_id, created.data.branch_id)
            execution = __import__("asyncio").run(
                book_review_api.get_book_revision_execution_plan(
                    self.project.novel_id,
                    created.data.branch_id,
                )
            )
            self.assertEqual(execution.data.ready_count, 2)
            self.assertTrue(execution.data.workflow_import_required)
            from app.main import app
            self.assertIn(
                "/api/v1/novels/{novel_id}/book-review/revision-branches/"
                "{branch_id}/tasks/{task_id}/enqueue",
                app.openapi().get("paths", {}),
            )
        finally:
            book_review_api.service = previous_review
            book_review_api.branch_service = previous_branch

    def test_post_acceptance_assessment_api_is_read_only(self):
        repeated = "重复段落" * 50
        self._accept(self.chapter_one, repeated)
        self._accept(self.chapter_two, repeated)
        review_service = BookReviewService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
            workflow_storage=self.workflow_storage,
        )
        report = review_service.review(self.project.novel_id)
        finding = next(
            item for item in report.findings
            if item.code == "cross_chapter_exact_repetition"
        )
        branch_service = BookRevisionBranchService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
            review_service=review_service,
            storage=BookRevisionBranchStorage(self.novel_db),
        )
        branch, _ = branch_service.create(
            self.project.novel_id,
            BookRevisionBranchCreateRequest(
                snapshot_token=report.snapshot_token,
                expected_project_revision=report.project_revision,
                finding_ids=[finding.finding_id],
                idempotency_key="assessment-api",
            ),
        )
        previous_review = book_review_api.service
        previous_branch = book_review_api.branch_service
        book_review_api.service = review_service
        book_review_api.branch_service = branch_service
        try:
            response = __import__("asyncio").run(
                book_review_api.get_book_revision_post_acceptance_assessment(
                    self.project.novel_id,
                    branch.branch_id,
                )
            )
            self.assertEqual(response.data.status, "awaiting_acceptance")
            action_plan = __import__("asyncio").run(
                book_review_api.get_book_revision_assessment_action_plan(
                    self.project.novel_id,
                    branch.branch_id,
                )
            )
            self.assertEqual(action_plan.data.status, "awaiting_acceptance")
            self.assertEqual(action_plan.data.steps, [])
            self.assertTrue(action_plan.data.candidate_only)
            self.assertFalse(action_plan.data.writes_performed)
            from app.main import app
            self.assertIn(
                "/api/v1/novels/{novel_id}/book-review/revision-branches/"
                "{branch_id}/post-acceptance-assessment",
                app.openapi().get("paths", {}),
            )
            self.assertIn(
                "/api/v1/novels/{novel_id}/book-review/revision-branches/"
                "{branch_id}/post-acceptance-assessment/action-plan",
                app.openapi().get("paths", {}),
            )
            self.assertIn(
                "/api/v1/novels/{novel_id}/book-review/revision-branches/"
                "{branch_id}/post-acceptance-assessment/continuity-recheck",
                app.openapi().get("paths", {}),
            )
        finally:
            book_review_api.service = previous_review
            book_review_api.branch_service = previous_branch

    def test_post_acceptance_action_requires_current_assessment_digest(self):
        repeated = "重复段落" * 50
        self._accept(self.chapter_one, repeated)
        self._accept(self.chapter_two, repeated)
        review_service = BookReviewService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
            workflow_storage=self.workflow_storage,
        )
        report = review_service.review(self.project.novel_id)
        finding = next(item for item in report.findings if item.code == "cross_chapter_exact_repetition")
        branch_service = BookRevisionBranchService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
            review_service=review_service,
            storage=BookRevisionBranchStorage(self.novel_db),
        )
        branch, _ = branch_service.create(
            self.project.novel_id,
            BookRevisionBranchCreateRequest(
                snapshot_token=report.snapshot_token,
                expected_project_revision=report.project_revision,
                finding_ids=[finding.finding_id],
                idempotency_key="assessment-action-digest",
            ),
        )
        assessment = branch_service.post_acceptance_assessment(
            self.project.novel_id, branch.branch_id
        )
        with self.assertRaisesRegex(RuntimeError, "stale"):
            __import__("asyncio").run(
                branch_service.execute_assessment_action(
                    self.project.novel_id,
                    branch.branch_id,
                    BookRevisionAssessmentActionRequest(
                        assessment_digest="0" * 64,
                        action="refresh_book_review",
                        idempotency_key="digest-mismatch",
                    ),
                )
            )
        action_request = BookRevisionAssessmentActionRequest(
            assessment_digest=assessment.assessment_digest,
            action="refresh_book_review",
            idempotency_key="refresh-action",
        )
        first = __import__("asyncio").run(
            branch_service.execute_assessment_action(
                self.project.novel_id, branch.branch_id, action_request
            )
        )
        second = __import__("asyncio").run(
            branch_service.execute_assessment_action(
                self.project.novel_id, branch.branch_id, action_request
            )
        )
        self.assertEqual(first.status, "completed")
        self.assertTrue(second.idempotent)
        self.assertEqual(first.action_id, second.action_id)
        self.assertEqual(len(branch_service.list_assessment_actions(
            self.project.novel_id, branch.branch_id
        )), 1)

    def test_post_acceptance_action_api_is_explicit_and_audited(self):
        repeated = "重复段落" * 50
        self._accept(self.chapter_one, repeated)
        self._accept(self.chapter_two, repeated)
        review_service = BookReviewService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
            workflow_storage=self.workflow_storage,
        )
        report = review_service.review(self.project.novel_id)
        finding = next(item for item in report.findings if item.code == "cross_chapter_exact_repetition")
        branch_service = BookRevisionBranchService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
            review_service=review_service,
            storage=BookRevisionBranchStorage(self.novel_db),
        )
        branch, _ = branch_service.create(
            self.project.novel_id,
            BookRevisionBranchCreateRequest(
                snapshot_token=report.snapshot_token,
                expected_project_revision=report.project_revision,
                finding_ids=[finding.finding_id],
                idempotency_key="assessment-action-api",
            ),
        )
        assessment = branch_service.post_acceptance_assessment(
            self.project.novel_id, branch.branch_id
        )
        previous_review = book_review_api.service
        previous_branch = book_review_api.branch_service
        book_review_api.service = review_service
        book_review_api.branch_service = branch_service
        try:
            response = __import__("asyncio").run(
                book_review_api.execute_book_revision_assessment_action(
                    self.project.novel_id,
                    branch.branch_id,
                    BookRevisionAssessmentActionRequest(
                        assessment_digest=assessment.assessment_digest,
                        action="refresh_book_review",
                        idempotency_key="api-refresh-action",
                    ),
                )
            )
            self.assertEqual(response.data.status, "completed")
            from app.main import app
            paths = app.openapi().get("paths", {})
            action_path = "/api/v1/novels/{novel_id}/book-review/revision-branches/{branch_id}/post-acceptance-assessment/actions"
            self.assertIn(action_path, paths)
            self.assertIn("post", paths[action_path])
            batch_path = "/api/v1/novels/{novel_id}/book-review/revision-branches/{branch_id}/post-acceptance-assessment/action-plan/execute"
            self.assertIn(batch_path, paths)
            self.assertIn("post", paths[batch_path])
            history = __import__("asyncio").run(
                book_review_api.list_book_revision_assessment_actions(
                    self.project.novel_id, branch.branch_id
                )
            )
            self.assertEqual(len(history.data), 1)
        finally:
            book_review_api.service = previous_review
            book_review_api.branch_service = previous_branch

    def test_post_acceptance_action_batch_is_plan_bound_and_stops_safely(self):
        repeated = "重复段落" * 50
        self._accept(self.chapter_one, repeated)
        self._accept(self.chapter_two, repeated)
        review_service = BookReviewService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
            workflow_storage=self.workflow_storage,
        )
        report = review_service.review(self.project.novel_id)
        finding = next(
            item for item in report.findings
            if item.code == "cross_chapter_exact_repetition"
        )
        branch_service = BookRevisionBranchService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
            review_service=review_service,
            storage=BookRevisionBranchStorage(self.novel_db),
        )
        branch, _ = branch_service.create(
            self.project.novel_id,
            BookRevisionBranchCreateRequest(
                snapshot_token=report.snapshot_token,
                expected_project_revision=report.project_revision,
                finding_ids=[finding.finding_id],
                idempotency_key="assessment-batch",
            ),
        )
        for task in branch_service.execution_plan(
            self.project.novel_id, branch.branch_id
        ).tasks:
            run_id = self.create_workflow(
                chapter=(
                    self.chapter_one
                    if task.chapter_number == 1
                    else self.chapter_two
                ),
                contents=[self._long_content(f"批量修订第 {task.chapter_number} 章")],
                request_metadata=task.workflow_metadata,
                result_metadata=task.workflow_metadata,
            )
            current = next(
                item for item in self.service.list_chapters(self.project.novel_id)
                if item.chapter_number == task.chapter_number
            )
            imported = self.import_run(run_id, expected=current.revision)
            self.service.accept_revision(
                self.project.novel_id,
                imported.chapter.manuscript_chapter_id,
                imported.imported_revisions[-1].revision,
                ManuscriptAcceptRequest(
                    expected_manuscript_revision=imported.chapter.revision,
                ),
            )

        plan = branch_service.assessment_action_plan(
            self.project.novel_id, branch.branch_id
        )
        self.assertEqual(plan.status, "ready")
        first_action = next(item for item in plan.steps if item.status == "ready")
        ready_actions = [item.action for item in plan.steps if item.status == "ready"]
        self.assertGreaterEqual(len(ready_actions), 2)
        failed_calls = []
        original_execute = branch_service.execute_assessment_action

        async def fail_first_action(novel_id, branch_id, action_payload):
            failed_calls.append(action_payload.action)
            return SimpleNamespace(
                status="failed",
                action_id="nested-failed",
                assessment_digest=action_payload.assessment_digest,
                result={},
                blockers=[],
                writes_performed=False,
            )

        branch_service.execute_assessment_action = fail_first_action
        try:
            failed_batch = __import__("asyncio").run(
                branch_service.execute_assessment_action_batch(
                    self.project.novel_id,
                    branch.branch_id,
                    BookRevisionAssessmentBatchRequest(
                        assessment_digest=plan.assessment_digest,
                        plan_digest=plan.plan_digest,
                        actions=ready_actions[:2],
                        idempotency_key="assessment-batch-stop",
                        confirm_plan=True,
                    ),
                )
            )
        finally:
            branch_service.execute_assessment_action = original_execute
        self.assertEqual(failed_batch.status, "failed")
        self.assertEqual(len(failed_batch.steps), 1)
        self.assertEqual(failed_batch.steps[0].status, "failed")
        self.assertEqual(failed_calls, [ready_actions[0]])

        payload = BookRevisionAssessmentBatchRequest(
            assessment_digest=plan.assessment_digest,
            plan_digest=plan.plan_digest,
            actions=[first_action.action],
            idempotency_key="assessment-batch-run",
            confirm_plan=True,
        )
        first = __import__("asyncio").run(
            branch_service.execute_assessment_action_batch(
                self.project.novel_id, branch.branch_id, payload
            )
        )
        self.assertEqual(first.status, "completed")
        self.assertEqual(first.actions, [first_action.action])
        self.assertEqual(first.steps[0].status, "completed")
        self.assertTrue(first.manuscript_acceptance_performed is False)
        previous_review = book_review_api.service
        previous_branch = book_review_api.branch_service
        book_review_api.service = review_service
        book_review_api.branch_service = branch_service
        try:
            api_batch = __import__("asyncio").run(
                book_review_api.execute_book_revision_assessment_action_batch(
                    self.project.novel_id, branch.branch_id, payload
                )
            )
            self.assertEqual(api_batch.data.status, "completed")
            self.assertTrue(api_batch.data.idempotent)
        finally:
            book_review_api.service = previous_review
            book_review_api.branch_service = previous_branch
        duplicate = __import__("asyncio").run(
            branch_service.execute_assessment_action_batch(
                self.project.novel_id, branch.branch_id, payload
            )
        )
        self.assertTrue(duplicate.idempotent)
        self.assertEqual(duplicate.batch_id, first.batch_id)
        history = branch_service.list_assessment_actions(
            self.project.novel_id, branch.branch_id
        )
        self.assertEqual(
            sum(item.action == "run_post_acceptance_batch" for item in history),
            2,
        )
        batch_history = [
            item for item in history if item.action == "run_post_acceptance_batch"
        ]
        self.assertTrue(all(item._lease_refreshed_at for item in batch_history))
        self.assertTrue(
            all("_lease_refreshed_at" not in item.result for item in batch_history)
        )

        with self.assertRaisesRegex(RuntimeError, "stale"):
            __import__("asyncio").run(
                branch_service.execute_assessment_action_batch(
                    self.project.novel_id,
                    branch.branch_id,
                    payload.model_copy(
                        update={
                            "assessment_digest": "0" * 64,
                            "idempotency_key": "assessment-batch-stale",
                        }
                    ),
                )
            )

    def test_post_acceptance_action_authorization_is_scoped_revocable_and_audited(self):
        repeated = "重复段落" * 50
        self._accept(self.chapter_one, repeated)
        self._accept(self.chapter_two, repeated)
        review_service = BookReviewService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
            workflow_storage=self.workflow_storage,
        )
        report = review_service.review(self.project.novel_id)
        finding = next(
            item for item in report.findings
            if item.code == "cross_chapter_exact_repetition"
        )
        branch_service = BookRevisionBranchService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
            review_service=review_service,
            storage=BookRevisionBranchStorage(self.novel_db),
        )
        branch, _ = branch_service.create(
            self.project.novel_id,
            BookRevisionBranchCreateRequest(
                snapshot_token=report.snapshot_token,
                expected_project_revision=report.project_revision,
                finding_ids=[finding.finding_id],
                idempotency_key="authorized-assessment-batch",
            ),
        )
        for task in branch_service.execution_plan(
            self.project.novel_id, branch.branch_id
        ).tasks:
            chapter = (
                self.chapter_one
                if task.chapter_number == 1
                else self.chapter_two
            )
            run_id = self.create_workflow(
                chapter=chapter,
                contents=[self._long_content(f"授权修订第 {task.chapter_number} 章")],
                request_metadata=task.workflow_metadata,
                result_metadata=task.workflow_metadata,
            )
            current = next(
                item for item in self.service.list_chapters(self.project.novel_id)
                if item.chapter_number == task.chapter_number
            )
            imported = self.import_run(run_id, expected=current.revision)
            self.service.accept_revision(
                self.project.novel_id,
                imported.chapter.manuscript_chapter_id,
                imported.imported_revisions[-1].revision,
                ManuscriptAcceptRequest(
                    expected_manuscript_revision=imported.chapter.revision,
                ),
            )

        plan = branch_service.assessment_action_plan(
            self.project.novel_id, branch.branch_id
        )
        ready_actions = [item.action for item in plan.steps if item.status == "ready"]
        self.assertTrue(ready_actions)
        create_payload = BookRevisionActionAuthorizationCreateRequest(
            assessment_digest=plan.assessment_digest,
            plan_digest=plan.plan_digest,
            actions=[ready_actions[0]],
            expires_at=(
                datetime.now(timezone.utc) + timedelta(minutes=30)
            ).isoformat(),
            idempotency_key="branch-action-authorization",
        )
        authorization, deduplicated = branch_service.create_action_authorization(
            self.project.novel_id, branch.branch_id, create_payload
        )
        self.assertFalse(deduplicated)
        self.assertEqual(authorization.status, "active")
        self.assertEqual(authorization.revision, 1)
        self.assertEqual(authorization.actions, [ready_actions[0]])
        self.assertFalse(authorization.authorizes_manuscript_acceptance)
        repeated_authorization, deduplicated = (
            branch_service.create_action_authorization(
                self.project.novel_id, branch.branch_id, create_payload
            )
        )
        self.assertTrue(deduplicated)
        self.assertEqual(
            repeated_authorization.authorization_id,
            authorization.authorization_id,
        )

        execute_payload = BookRevisionAuthorizedBatchRequest(
            authorization_id=authorization.authorization_id,
            authorization_revision=authorization.revision,
            assessment_digest=authorization.assessment_digest,
            plan_digest=authorization.plan_digest,
            actions=authorization.actions,
            idempotency_key="authorized-batch-execution",
        )
        result = __import__("asyncio").run(
            branch_service.execute_authorized_assessment_action_batch(
                self.project.novel_id, branch.branch_id, execute_payload
            )
        )
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.execution_mode, "authorized")
        self.assertEqual(result.authorization_id, authorization.authorization_id)
        self.assertEqual(result.authorization_revision, 1)
        self.assertFalse(result.manuscript_acceptance_performed)
        ledger = branch_service.storage.get_assessment_action_by_key(
            self.project.novel_id,
            branch.branch_id,
            execute_payload.idempotency_key,
        )
        self.assertEqual(ledger.result["execution_mode"], "authorized")
        self.assertEqual(
            ledger.result["authorization_id"], authorization.authorization_id
        )
        replayed_create, replayed_create_deduplicated = (
            branch_service.create_action_authorization(
                self.project.novel_id, branch.branch_id, create_payload
            )
        )
        self.assertTrue(replayed_create_deduplicated)
        self.assertEqual(
            replayed_create.authorization_id,
            authorization.authorization_id,
        )

        revoke_payload = BookRevisionActionAuthorizationRevokeRequest(
            expected_revision=1,
            idempotency_key="revoke-branch-action-authorization",
            reason="作者撤销后续执行权限",
        )
        revoked, revoke_deduplicated = branch_service.revoke_action_authorization(
            self.project.novel_id,
            branch.branch_id,
            authorization.authorization_id,
            revoke_payload,
        )
        self.assertFalse(revoke_deduplicated)
        self.assertEqual(revoked.status, "revoked")
        self.assertEqual(revoked.revision, 2)
        replay = __import__("asyncio").run(
            branch_service.execute_authorized_assessment_action_batch(
                self.project.novel_id, branch.branch_id, execute_payload
            )
        )
        self.assertTrue(replay.idempotent)
        self.assertEqual(replay.batch_id, result.batch_id)
        with self.assertRaisesRegex(RuntimeError, "authorization"):
            __import__("asyncio").run(
                branch_service.execute_authorized_assessment_action_batch(
                    self.project.novel_id,
                    branch.branch_id,
                    execute_payload.model_copy(
                        update={"idempotency_key": "revoked-new-execution"}
                    ),
                )
            )
        repeated_revoke, revoke_deduplicated = (
            branch_service.revoke_action_authorization(
                self.project.novel_id,
                branch.branch_id,
                authorization.authorization_id,
                revoke_payload,
            )
        )
        self.assertTrue(revoke_deduplicated)
        self.assertEqual(repeated_revoke.revision, 2)

        previous_review = book_review_api.service
        previous_branch = book_review_api.branch_service
        book_review_api.service = review_service
        book_review_api.branch_service = branch_service
        try:
            listed = __import__("asyncio").run(
                book_review_api.list_book_revision_action_authorizations(
                    self.project.novel_id, branch.branch_id
                )
            )
            self.assertEqual(len(listed.data), 1)
            from app.main import app
            paths = app.openapi().get("paths", {})
            authorization_path = "/api/v1/novels/{novel_id}/book-review/revision-branches/{branch_id}/post-acceptance-assessment/action-plan/authorizations"
            authorized_execute_path = "/api/v1/novels/{novel_id}/book-review/revision-branches/{branch_id}/post-acceptance-assessment/action-plan/authorized-execute"
            coordinator_path = "/api/v1/novels/{novel_id}/book-review/revision-branches/{branch_id}/post-acceptance-assessment/coordinators"
            coordinator_detail_path = coordinator_path + "/{coordinator_id}"
            coordinator_advance_path = coordinator_detail_path + "/advance"
            self.assertIn("post", paths[authorization_path])
            self.assertIn("get", paths[authorization_path])
            self.assertIn("post", paths[authorized_execute_path])
            self.assertIn("post", paths[coordinator_path])
            self.assertIn("get", paths[coordinator_path])
            self.assertIn("get", paths[coordinator_detail_path])
            self.assertIn("post", paths[coordinator_advance_path])
        finally:
            book_review_api.service = previous_review
            book_review_api.branch_service = previous_branch

    def test_post_acceptance_action_authorization_rejects_unsafe_expiry(self):
        with self.assertRaisesRegex(RuntimeError, "timezone"):
            BookRevisionBranchService._normalize_authorization_expiry(
                datetime.now().isoformat()
            )
        with self.assertRaisesRegex(RuntimeError, "future"):
            BookRevisionBranchService._normalize_authorization_expiry(
                (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
            )
        with self.assertRaisesRegex(RuntimeError, "24 hours"):
            BookRevisionBranchService._normalize_authorization_expiry(
                (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
            )

    def test_post_acceptance_projection_action_continues_after_chapter_failure(self):
        repeated = "重复段落" * 50
        self._accept(self.chapter_one, repeated)
        self._accept(self.chapter_two, repeated)
        review_service = BookReviewService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
            workflow_storage=self.workflow_storage,
        )
        report = review_service.review(self.project.novel_id)
        finding = next(
            item for item in report.findings
            if item.code == "cross_chapter_exact_repetition"
        )
        branch_service = BookRevisionBranchService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
            review_service=review_service,
            storage=BookRevisionBranchStorage(self.novel_db),
        )
        branch, _ = branch_service.create(
            self.project.novel_id,
            BookRevisionBranchCreateRequest(
                snapshot_token=report.snapshot_token,
                expected_project_revision=report.project_revision,
                finding_ids=[finding.finding_id],
                idempotency_key="assessment-action-partial-failure",
            ),
        )
        for task in branch_service.execution_plan(
            self.project.novel_id, branch.branch_id
        ).tasks:
            run_id = self.create_workflow(
                chapter=(
                    self.chapter_one
                    if task.chapter_number == 1
                    else self.chapter_two
                ),
                contents=[self._long_content(f"书级修订第 {task.chapter_number} 章")],
                request_metadata=task.workflow_metadata,
                result_metadata=task.workflow_metadata,
            )
            current = next(
                item for item in self.service.list_chapters(self.project.novel_id)
                if item.chapter_number == task.chapter_number
            )
            imported = self.import_run(run_id, expected=current.revision)
            self.service.accept_revision(
                self.project.novel_id,
                imported.chapter.manuscript_chapter_id,
                imported.imported_revisions[-1].revision,
                ManuscriptAcceptRequest(
                    expected_manuscript_revision=imported.chapter.revision,
                ),
            )
        assessment = branch_service.post_acceptance_assessment(
            self.project.novel_id, branch.branch_id
        )

        class PartialFailureProjection:
            def __init__(self):
                self.calls = []

            async def project_revision(self, novel_id, manuscript_chapter_id, revision):
                self.calls.append(manuscript_chapter_id)
                if len(self.calls) == 1:
                    raise RuntimeError("vector temporarily unavailable")
                return SimpleNamespace(status="completed")

        projection = PartialFailureProjection()
        branch_service.fact_projection_service = projection
        action = __import__("asyncio").run(
            branch_service.execute_assessment_action(
                self.project.novel_id,
                branch.branch_id,
                BookRevisionAssessmentActionRequest(
                    assessment_digest=assessment.assessment_digest,
                    action="retry_fact_projection",
                    idempotency_key="partial-failure-action",
                ),
            )
        )
        self.assertEqual(action.status, "failed")
        self.assertTrue(action.writes_performed)
        self.assertEqual(action.result["projection_status"], {"1": "failed", "2": "completed"})
        self.assertEqual(len(projection.calls), 2)
        self.assertEqual(
            [(item.code, item.chapter_number) for item in action.blockers],
            [("action_execution_failed", 1)],
        )

    def test_post_acceptance_projection_retry_resumes_from_prior_checkpoint(self):
        repeated = "重复段落" * 50
        self._accept(self.chapter_one, repeated)
        self._accept(self.chapter_two, repeated)
        review_service = BookReviewService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
            workflow_storage=self.workflow_storage,
        )
        report = review_service.review(self.project.novel_id)
        finding = next(
            item for item in report.findings
            if item.code == "cross_chapter_exact_repetition"
        )
        branch_service = BookRevisionBranchService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
            review_service=review_service,
            storage=BookRevisionBranchStorage(self.novel_db),
        )
        branch, _ = branch_service.create(
            self.project.novel_id,
            BookRevisionBranchCreateRequest(
                snapshot_token=report.snapshot_token,
                expected_project_revision=report.project_revision,
                finding_ids=[finding.finding_id],
                idempotency_key="assessment-action-checkpoint",
            ),
        )
        for task in branch_service.execution_plan(
            self.project.novel_id, branch.branch_id
        ).tasks:
            run_id = self.create_workflow(
                chapter=(
                    self.chapter_one
                    if task.chapter_number == 1
                    else self.chapter_two
                ),
                contents=[self._long_content(f"书级修订第 {task.chapter_number} 章")],
                request_metadata=task.workflow_metadata,
                result_metadata=task.workflow_metadata,
            )
            current = next(
                item for item in self.service.list_chapters(self.project.novel_id)
                if item.chapter_number == task.chapter_number
            )
            imported = self.import_run(run_id, expected=current.revision)
            self.service.accept_revision(
                self.project.novel_id,
                imported.chapter.manuscript_chapter_id,
                imported.imported_revisions[-1].revision,
                ManuscriptAcceptRequest(
                    expected_manuscript_revision=imported.chapter.revision,
                ),
            )
        assessment = branch_service.post_acceptance_assessment(
            self.project.novel_id, branch.branch_id
        )
        action_plan = branch_service.assessment_action_plan(
            self.project.novel_id,
            branch.branch_id,
        )
        self.assertEqual(
            [item.action for item in action_plan.steps],
            [
                "retry_fact_projection",
                "retry_story_state_projection",
                "run_continuity_recheck",
                "replay_story_state",
                "refresh_book_review",
            ],
        )
        self.assertEqual(action_plan.status, "ready")
        self.assertTrue(all(item.sequence > 0 for item in action_plan.steps))
        self.assertTrue(action_plan.candidate_only)
        self.assertFalse(action_plan.writes_performed)
        self.assertEqual(
            action_plan.plan_digest,
            branch_service.assessment_action_plan(
                self.project.novel_id,
                branch.branch_id,
            ).plan_digest,
        )

        class CheckpointProjection:
            def __init__(self):
                self.calls = []
                self.fail_first = True

            async def project_revision(self, novel_id, manuscript_chapter_id, revision):
                self.calls.append(manuscript_chapter_id)
                if self.fail_first:
                    self.fail_first = False
                    if len(self.calls) == 1:
                        raise RuntimeError("temporary projection failure")
                return SimpleNamespace(status="completed")

        projection = CheckpointProjection()
        branch_service.fact_projection_service = projection
        first = __import__("asyncio").run(
            branch_service.execute_assessment_action(
                self.project.novel_id,
                branch.branch_id,
                BookRevisionAssessmentActionRequest(
                    assessment_digest=assessment.assessment_digest,
                    action="retry_fact_projection",
                    idempotency_key="checkpoint-attempt-1",
                ),
            )
        )
        self.assertEqual(first.status, "failed")
        self.assertEqual(first.result["projection_status"], {"1": "failed", "2": "completed"})

        # A fresh retry key must observe the active processing lease instead
        # of starting a second projection worker.  Restore the failed
        # checkpoint afterwards so the following cross-assessment resume
        # assertion exercises the normal takeover path.
        active = first.model_copy(
            update={
                "status": "processing",
                "created_at": "2000-01-01T00:00:00+00:00",
                "completed_at": None,
            }
        )
        active._checkpoint_source_digest = first._checkpoint_source_digest
        active._lease_refreshed_at = datetime.now(timezone.utc).isoformat()
        branch_service.storage.update_assessment_action(active)
        with branch_service.storage._connect() as conn:
            conn.execute(
                "UPDATE book_revision_assessment_actions "
                "SET created_at = ?, completed_at = NULL "
                "WHERE action_id = ?",
                (active.created_at, active.action_id),
            )
            conn.commit()
        storage_race = active.model_copy(
            update={
                "action_id": "book_revision_action_storage_race",
                "idempotency_key": "checkpoint-storage-race",
            }
        )
        storage_race._checkpoint_source_digest = active._checkpoint_source_digest
        claimed = branch_service.storage.save_assessment_action(
            storage_race,
            lease_seconds=branch_service.assessment_action_lease_seconds,
        )
        self.assertTrue(claimed.idempotent)
        self.assertEqual(claimed.action_id, first.action_id)
        active_retry = __import__("asyncio").run(
            branch_service.execute_assessment_action(
                self.project.novel_id,
                branch.branch_id,
                BookRevisionAssessmentActionRequest(
                    assessment_digest=assessment.assessment_digest,
                    action="retry_fact_projection",
                    idempotency_key="checkpoint-active-retry",
                ),
            )
        )
        self.assertEqual(active_retry.status, "processing")
        self.assertTrue(active_retry.idempotent)
        self.assertEqual(active_retry.action_id, first.action_id)
        self.assertEqual(len(projection.calls), 2)
        branch_service.storage.update_assessment_action(first)

        original_assessment = branch_service.post_acceptance_assessment
        branch_service.post_acceptance_assessment = lambda novel_id, branch_id: (
            original_assessment(novel_id, branch_id).model_copy(
                update={"assessment_digest": "b" * 64}
            )
        )
        refreshed_assessment = branch_service.post_acceptance_assessment(
            self.project.novel_id, branch.branch_id
        )
        second = __import__("asyncio").run(
            branch_service.execute_assessment_action(
                self.project.novel_id,
                branch.branch_id,
                BookRevisionAssessmentActionRequest(
                    assessment_digest=refreshed_assessment.assessment_digest,
                    action="retry_fact_projection",
                    idempotency_key="checkpoint-attempt-2",
                ),
            )
        )
        self.assertEqual(second.status, "completed")
        self.assertEqual(second.result["projection_status"], {"1": "completed", "2": "completed"})
        self.assertEqual(len(projection.calls), 3)

        stale = second.model_copy(
            update={
                "status": "processing",
                "created_at": "2000-01-01T00:00:00+00:00",
                "completed_at": None,
            }
        )
        stale._checkpoint_source_digest = second._checkpoint_source_digest
        stale._lease_refreshed_at = stale.created_at
        branch_service.storage.update_assessment_action(stale)
        with branch_service.storage._connect() as conn:
            conn.execute(
                "UPDATE book_revision_assessment_actions "
                "SET created_at = ?, completed_at = NULL "
                "WHERE action_id = ?",
                (stale.created_at, stale.action_id),
            )
            conn.commit()
        takeover = __import__("asyncio").run(
            branch_service.execute_assessment_action(
                self.project.novel_id,
                branch.branch_id,
                BookRevisionAssessmentActionRequest(
                    assessment_digest=refreshed_assessment.assessment_digest,
                    action="retry_fact_projection",
                    idempotency_key="checkpoint-expired-retry",
                ),
            )
        )
        self.assertEqual(takeover.status, "completed")
        self.assertEqual(takeover.result["projection_status"], {"1": "completed", "2": "completed"})
        self.assertEqual(len(projection.calls), 3)
        self.assertEqual(
            len(branch_service.list_assessment_actions(self.project.novel_id, branch.branch_id)),
            3,
        )
        history = branch_service.list_assessment_actions(
            self.project.novel_id, branch.branch_id
        )
        self.assertTrue(all("_checkpoint_source_digest" not in item.result for item in history))
        self.assertTrue(all("_lease_refreshed_at" not in item.result for item in history))
        self.assertTrue(all(item._checkpoint_source_digest for item in history))
        self.assertTrue(all(item._lease_refreshed_at for item in history))
        expired = next(item for item in history if item.action_id == second.action_id)
        self.assertEqual(expired.status, "failed")
        self.assertIn("action_lease_expired", {item.code for item in expired.blockers})
        branch_service.post_acceptance_assessment = original_assessment

    def test_revision_execution_plan_blocks_changed_accepted_source(self):
        repeated = "重复段落" * 50
        self._accept(self.chapter_one, repeated)
        self._accept(self.chapter_two, repeated)
        review_service = BookReviewService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
            workflow_storage=self.workflow_storage,
        )
        report = review_service.review(self.project.novel_id)
        finding = next(
            item for item in report.findings
            if item.code == "cross_chapter_exact_repetition"
        )
        branch_service = BookRevisionBranchService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
            review_service=review_service,
            storage=BookRevisionBranchStorage(self.novel_db),
        )
        branch, _ = branch_service.create(
            self.project.novel_id,
            BookRevisionBranchCreateRequest(
                snapshot_token=report.snapshot_token,
                expected_project_revision=report.project_revision,
                finding_ids=[finding.finding_id],
                idempotency_key="changed-source-branch",
            ),
        )
        replacement_run = self.create_workflow(
            chapter=self.chapter_one,
            contents=[self._long_content("第一章修订后")],
        )
        current_chapter = next(
            item for item in self.service.list_chapters(self.project.novel_id)
            if item.chapter_plan_id == self.chapter_one.chapter_plan_id
        )
        current_manuscript = self.service.get_chapter(
            self.project.novel_id,
            current_chapter.manuscript_chapter_id,
        )
        imported = self.import_run(
            replacement_run,
            expected=current_manuscript.chapter.revision,
        )
        self.service.accept_revision(
            self.project.novel_id,
            imported.chapter.manuscript_chapter_id,
            imported.imported_revisions[-1].revision,
            ManuscriptAcceptRequest(
                expected_manuscript_revision=imported.chapter.revision,
            ),
        )

        execution = branch_service.execution_plan(
            self.project.novel_id,
            branch.branch_id,
        )
        first = next(item for item in execution.tasks if item.chapter_number == 1)
        second = next(item for item in execution.tasks if item.chapter_number == 2)
        self.assertEqual(first.status, "blocked")
        self.assertIn("accepted_source_changed", [item.code for item in first.blockers])
        self.assertEqual(second.status, "ready")
        self.assertEqual(execution.ready_count, 1)
        self.assertEqual(execution.blocked_count, 1)

    def test_revision_task_enqueue_is_bound_and_idempotent(self):
        repeated = "重复段落" * 50
        self._accept(self.chapter_one, repeated)
        self._accept(self.chapter_two, repeated)
        review_service = BookReviewService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
            workflow_storage=self.workflow_storage,
        )
        report = review_service.review(self.project.novel_id)
        finding = next(
            item for item in report.findings
            if item.code == "cross_chapter_exact_repetition"
        )
        queue = WorkflowAsyncQueue(self.workflow_db)
        branch_service = BookRevisionBranchService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
            review_service=review_service,
            storage=BookRevisionBranchStorage(self.novel_db),
            workflow_queue=queue,
        )
        branch, _ = branch_service.create(
            self.project.novel_id,
            BookRevisionBranchCreateRequest(
                snapshot_token=report.snapshot_token,
                expected_project_revision=report.project_revision,
                finding_ids=[finding.finding_id],
                idempotency_key="enqueue-branch",
            ),
        )
        task = branch_service.execution_plan(
            self.project.novel_id,
            branch.branch_id,
        ).tasks[0]
        request = ChapterWorkflowRequest(
            user_id=self.project.user_id,
            novel_id=self.project.novel_id,
            instruction=task.instruction,
            chapter_plan_id=task.chapter_plan_id,
            chapter_plan_revision=task.chapter_plan_revision,
        )
        result = branch_service.enqueue_task(
            self.project.novel_id,
            branch.branch_id,
            task.task_id,
            request,
            idempotency_key="enqueue-task",
        )
        duplicate = branch_service.enqueue_task(
            self.project.novel_id,
            branch.branch_id,
            task.task_id,
            request,
            idempotency_key="enqueue-task",
        )
        self.assertFalse(result.deduplicated)
        self.assertTrue(duplicate.deduplicated)
        self.assertEqual(result.workflow_run_id, duplicate.workflow_run_id)
        stored = queue.run_storage.get_run(result.workflow_run_id)
        metadata = stored["request"]["metadata"]
        self.assertEqual(metadata["book_revision_branch_id"], branch.branch_id)
        self.assertEqual(metadata["book_revision_task_id"], task.task_id)
        self.assertTrue(result.candidate_only)
        self.assertFalse(result.authority_writes_performed)

    def test_revision_task_enqueue_rejects_stale_source(self):
        repeated = "重复段落" * 50
        self._accept(self.chapter_one, repeated)
        self._accept(self.chapter_two, repeated)
        review_service = BookReviewService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
            workflow_storage=self.workflow_storage,
        )
        report = review_service.review(self.project.novel_id)
        finding = next(
            item for item in report.findings
            if item.code == "cross_chapter_exact_repetition"
        )
        branch_service = BookRevisionBranchService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
            review_service=review_service,
            storage=BookRevisionBranchStorage(self.novel_db),
            workflow_queue=WorkflowAsyncQueue(self.workflow_db),
        )
        branch, _ = branch_service.create(
            self.project.novel_id,
            BookRevisionBranchCreateRequest(
                snapshot_token=report.snapshot_token,
                expected_project_revision=report.project_revision,
                finding_ids=[finding.finding_id],
                idempotency_key="enqueue-stale-branch",
            ),
        )
        task = branch_service.execution_plan(
            self.project.novel_id,
            branch.branch_id,
        ).tasks[0]
        replacement = self.create_workflow(
            chapter=self.chapter_one,
            contents=[self._long_content("新正文")],
        )
        chapter = next(
            item for item in self.service.list_chapters(self.project.novel_id)
            if item.chapter_number == 1
        )
        imported = self.import_run(replacement, expected=chapter.revision)
        self.service.accept_revision(
            self.project.novel_id,
            imported.chapter.manuscript_chapter_id,
            imported.imported_revisions[-1].revision,
            ManuscriptAcceptRequest(
                expected_manuscript_revision=imported.chapter.revision,
            ),
        )
        request = ChapterWorkflowRequest(
            user_id=self.project.user_id,
            novel_id=self.project.novel_id,
            instruction=task.instruction,
            chapter_plan_id=task.chapter_plan_id,
            chapter_plan_revision=task.chapter_plan_revision,
        )
        with self.assertRaisesRegex(RuntimeError, "blocked"):
            branch_service.enqueue_task(
                self.project.novel_id,
                branch.branch_id,
                task.task_id,
                request,
            )

    def test_revision_task_worker_grounding_rechecks_accepted_source(self):
        repeated = "重复段落" * 50
        self._accept(self.chapter_one, repeated)
        self._accept(self.chapter_two, repeated)
        review_service = BookReviewService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
            workflow_storage=self.workflow_storage,
        )
        report = review_service.review(self.project.novel_id)
        finding = next(
            item for item in report.findings
            if item.code == "cross_chapter_exact_repetition"
        )
        queue = WorkflowAsyncQueue(self.workflow_db)
        branch_service = BookRevisionBranchService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
            review_service=review_service,
            storage=BookRevisionBranchStorage(self.novel_db),
            workflow_queue=queue,
        )
        branch, _ = branch_service.create(
            self.project.novel_id,
            BookRevisionBranchCreateRequest(
                snapshot_token=report.snapshot_token,
                expected_project_revision=report.project_revision,
                finding_ids=[finding.finding_id],
                idempotency_key="worker-gate-branch",
            ),
        )
        task = branch_service.execution_plan(
            self.project.novel_id,
            branch.branch_id,
        ).tasks[0]
        submitted = branch_service.enqueue_task(
            self.project.novel_id,
            branch.branch_id,
            task.task_id,
            ChapterWorkflowRequest(
                user_id=self.project.user_id,
                novel_id=self.project.novel_id,
                instruction=task.instruction,
                chapter_plan_id=task.chapter_plan_id,
                chapter_plan_revision=task.chapter_plan_revision,
            ),
        )
        queued_request = ChapterWorkflowRequest.model_validate(
            queue.run_storage.get_run(submitted.workflow_run_id)["request"]
        )
        grounded = ChapterWorkflowGroundingService(
            self.novel_service,
            manuscript_storage=self.manuscript_storage,
        ).resolve(queued_request)
        self.assertIn(repeated, grounded.book_revision_source_content)
        replacement = self.create_workflow(
            chapter=self.chapter_one,
            contents=[self._long_content("队列等待时替换")],
        )
        current = next(
            item for item in self.service.list_chapters(self.project.novel_id)
            if item.chapter_number == 1
        )
        imported = self.import_run(replacement, expected=current.revision)
        self.service.accept_revision(
            self.project.novel_id,
            imported.chapter.manuscript_chapter_id,
            imported.imported_revisions[-1].revision,
            ManuscriptAcceptRequest(
                expected_manuscript_revision=imported.chapter.revision,
            ),
        )
        with self.assertRaises(ChapterWorkflowGroundingConflictError):
            ChapterWorkflowGroundingService(
                self.novel_service,
                manuscript_storage=self.manuscript_storage,
            ).resolve(queued_request)

    def _length_revision_task(self, *, quote=None):
        if quote:
            run_id = self.create_workflow(contents=[quote + "甲" * 1441], candidate_facts=[{
                "fact_id": "FACT-001", "fact_type": "event", "subject_name": "档案员",
                "predicate": "发现", "evidence": quote, "chapter_number": 1,
            }])
            original = self.import_run(run_id)
            self.service.accept_revision(
                self.project.novel_id, original.chapter.manuscript_chapter_id, original.imported_revisions[-1].revision,
                ManuscriptAcceptRequest(expected_manuscript_revision=original.chapter.revision),
            )
        else:
            self._accept(self.chapter_one, "甲" * 1441)
        reviews = BookReviewService(novel_service=self.novel_service, manuscript_service=self.service,
                                    workflow_storage=self.workflow_storage)
        novel = self.project.novel_id
        report = reviews.review(novel)
        branches = BookRevisionBranchService(novel_service=self.novel_service, manuscript_service=self.service,
                                             review_service=reviews, storage=BookRevisionBranchStorage(self.novel_db))
        branch, _ = branches.create(novel, BookRevisionBranchCreateRequest(
            snapshot_token=report.snapshot_token, expected_project_revision=report.project_revision,
            finding_ids=[f.finding_id for f in report.findings if f.code == "chapter_word_count_out_of_range"],
            idempotency_key="stale-after-import",
        ))
        return branches.execution_plan(novel, branch.branch_id).tasks[0]

    def test_reduction_rechecks_text_length_and_approved_evidence_at_both_boundaries(self):
        quote = "档案员发现被删除的记录。"
        task = self._length_revision_task(quote=quote)
        novel, source_id = self.project.novel_id, task.manuscript_chapter_id
        before = self.service.get_chapter(novel, source_id)

        def make_run(content):
            return self.create_workflow(contents=[content], request_metadata=task.workflow_metadata,
                                        result_metadata=task.workflow_metadata)

        for content, problem in (("乙" * 1300, "citation"), (quote + "乙" * 1441, "length"),
                                 (quote + "乙 " * 1120, "length")):
            with self.subTest(problem=problem), self.assertRaisesRegex(ManuscriptConflictError, problem):
                self.import_run(make_run(content), expected=before.chapter.revision)
        valid = make_run(quote + "乙" * 1300)
        original_get = self.workflow_storage.get_run

        def changed_source(run_id):
            data = original_get(run_id)
            if run_id == before.accepted.source_workflow_run_id:
                data["latest_content"] = "被替换的旧稿"
            return data

        with patch.object(self.workflow_storage, "get_run", side_effect=changed_source):
            with self.assertRaisesRegex(ManuscriptConflictError, "source changed"):
                self.import_run(valid, expected=before.chapter.revision)
        self.assertEqual(self.service.get_chapter(novel, source_id), before)
        pending = self.import_run(valid, expected=before.chapter.revision)
        revision = pending.imported_revisions[-1].revision
        request = ManuscriptAcceptRequest(expected_manuscript_revision=pending.chapter.revision)

        def lowered_score(run_id):
            data = original_get(run_id)
            if run_id == valid:
                result = data["result"]
                for scores in (result["quality_scores"], result["review_report"]["scores"],
                               result["review_history"][-1]["scores"]):
                    scores["prose_quality"] = 87
            return data

        with patch.object(self.workflow_storage, "get_run", side_effect=lowered_score):
            with self.assertRaisesRegex(ManuscriptConflictError, "primary review"):
                self.service.accept_revision(novel, source_id, revision, request)
        self.assertEqual(self.service.get_chapter(novel, source_id).accepted, before.accepted)
        self.assertTrue(self.service.accept_revision(novel, source_id, revision, request).changed)

    def _pending_length_revision(self):
        task = self._length_revision_task()
        novel = self.project.novel_id
        source_id = task.manuscript_chapter_id
        candidate_id = self.create_workflow(
            chapter=self.chapter_one, contents=["乙" * 1300],
            request_metadata=task.workflow_metadata, result_metadata=task.workflow_metadata,
        )
        pending = self.import_run(candidate_id, expected=self.service.get_chapter(novel, source_id).chapter.revision)
        return novel, source_id, pending

    def test_revision_acceptance_needs_workflow_but_replay_does_not(self):
        novel, source_id, pending = self._pending_length_revision()
        revision = pending.imported_revisions[-1].revision
        request = ManuscriptAcceptRequest(expected_manuscript_revision=pending.chapter.revision)
        before = self.service.get_chapter(novel, source_id)
        with patch.object(self.workflow_storage, "get_run", side_effect=KeyError("missing")):
            with self.assertRaisesRegex(ManuscriptConflictError, "unavailable"):
                self.service.accept_revision(novel, source_id, revision, request)
        self.assertEqual(self.service.get_chapter(novel, source_id), before)
        result = self.service.accept_revision(novel, source_id, revision, request)
        self.assertTrue(result.changed)
        with patch.object(self.workflow_storage, "get_run", side_effect=KeyError("missing")):
            replay = self.service.accept_revision(
                novel, source_id, revision,
                ManuscriptAcceptRequest(expected_manuscript_revision=result.chapter.revision),
            )
        self.assertFalse(replay.changed)

    def test_reduction_cannot_hide_a_declining_committee_score_behind_an_ordinary_pass(self):
        from app.workflows.book_scene_source import accepted_length_floor, verify_book_reduction
        from app.workflows.schemas import ChapterWorkflowResult

        novel, source_id, pending = self._pending_length_revision()
        baseline = self.service.get_chapter(novel, source_id).accepted
        source = self.workflow_storage.get_run(baseline.source_workflow_run_id)
        revised = self.workflow_storage.get_run(pending.imported_revisions[-1].source_workflow_run_id)
        scores = {**baseline.quality_scores, "originality": 90, "emotion": 88}

        def set_committee(run, **changes):
            panel = {"quality_vector": {**scores, **changes}, "decision": "pass"}
            run["result"].update(committee_report=panel, committee_history=[panel])

        set_committee(source)
        floor = accepted_length_floor(source, baseline)
        with self.assertRaises(ValueError):
            verify_book_reduction(floor, ChapterWorkflowResult.model_validate(revised["result"]))
        set_committee(revised, originality=89, overall=95)
        with self.assertRaisesRegex(ValueError, "committee quality"):
            verify_book_reduction(floor, ChapterWorkflowResult.model_validate(revised["result"]))
        set_committee(revised)
        verify_book_reduction(floor, ChapterWorkflowResult.model_validate(revised["result"]))
        source["result"]["committee_history"] = []
        with self.assertRaisesRegex(ValueError, "committee evidence"):
            accepted_length_floor(source, baseline)

    def test_revision_import_rejects_mismatched_request_and_destination(self):
        task = self._length_revision_task()
        source = self.service.get_chapter(self.project.novel_id, task.manuscript_chapter_id)
        for chapter, changed in (
            (self.chapter_one, {"book_review_snapshot_token": "different"}),
            (self.chapter_two, {}),
        ):
            with self.subTest(chapter=chapter.chapter_number):
                run = self.create_workflow(
                    chapter=chapter, contents=["乙" * 1300],
                    request_metadata={**task.workflow_metadata, **changed},
                    result_metadata=task.workflow_metadata,
                )
                with self.assertRaisesRegex(ManuscriptConflictError, "Book revision"):
                    self.import_run(run, expected=source.chapter.revision if changed else None)
        self.assertEqual(self.service.get_chapter(self.project.novel_id, task.manuscript_chapter_id), source)

    def test_revision_acceptance_rechecks_baseline_even_at_current_cursor(self):
        novel, source_id, pending = self._pending_length_revision()
        other = self.import_run(self.create_workflow(chapter=self.chapter_one, contents=["丙" * 1250]),
                                expected=pending.chapter.revision)
        self.service.accept_revision(novel, source_id, other.imported_revisions[-1].revision,
                                     ManuscriptAcceptRequest(expected_manuscript_revision=other.chapter.revision))
        current = self.service.get_chapter(novel, source_id)
        with self.assertRaisesRegex(ManuscriptConflictError, "blocked|baseline"):
            self.service.accept_revision(novel, source_id, pending.imported_revisions[-1].revision,
                                         ManuscriptAcceptRequest(expected_manuscript_revision=current.chapter.revision))
        self.assertEqual(self.service.get_chapter(novel, source_id).accepted, current.accepted)

    def test_revision_task_import_rechecks_accepted_source(self):
        repeated = "重复段落" * 50
        self._accept(self.chapter_one, repeated)
        self._accept(self.chapter_two, repeated)
        review_service = BookReviewService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
            workflow_storage=self.workflow_storage,
        )
        report = review_service.review(self.project.novel_id)
        finding = next(
            item for item in report.findings
            if item.code == "cross_chapter_exact_repetition"
        )
        branch_service = BookRevisionBranchService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
            review_service=review_service,
            storage=BookRevisionBranchStorage(self.novel_db),
        )
        branch, _ = branch_service.create(
            self.project.novel_id,
            BookRevisionBranchCreateRequest(
                snapshot_token=report.snapshot_token,
                expected_project_revision=report.project_revision,
                finding_ids=[finding.finding_id],
                idempotency_key="import-gate-branch",
            ),
        )
        task = branch_service.execution_plan(
            self.project.novel_id,
            branch.branch_id,
        ).tasks[0]
        revision_run = self.create_workflow(
            chapter=self.chapter_one,
            contents=[self._long_content("待导入修订")],
            request_metadata=task.workflow_metadata,
            result_metadata={
                **task.workflow_metadata,
                "book_revision_source_validated": True,
            },
        )
        replacement = self.create_workflow(
            chapter=self.chapter_one,
            contents=[self._long_content("导入前替换")],
        )
        current = next(
            item for item in self.service.list_chapters(self.project.novel_id)
            if item.chapter_number == 1
        )
        imported = self.import_run(replacement, expected=current.revision)
        self.service.accept_revision(
            self.project.novel_id,
            imported.chapter.manuscript_chapter_id,
            imported.imported_revisions[-1].revision,
            ManuscriptAcceptRequest(
                expected_manuscript_revision=imported.chapter.revision,
            ),
        )
        with self.assertRaisesRegex(ManuscriptConflictError, "blocked"):
            self.import_run(
                revision_run,
                expected=imported.chapter.revision + 1,
            )


if __name__ == "__main__":
    unittest.main()
