from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

from app.orchestrator.redraft import (
    AppendixCorrection, EmptyDraftReplay, verify_empty_completion,
    CrashReplayDecision, ObligationRedraftDecision, RedraftDecision, apply_redraft, prepare_redraft,
)
from app.orchestrator.storage import NovelOrchestrationConflictError
from app.workflows.schemas import ChapterWorkflowResult
from app.workflows.rejected_review import recover_rejection, rejected_review_checkpoint
from app.workflows.run_service import CheckpointAgentManager
from scripts.r8_edition_state_recovery import _attempt_ledger, load_redraft_decision
from test_novel_orchestrator import NovelOrchestratorFixture


class RejectedReviewTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_unambiguous_negative_first_review_can_resume(self):
        content = "他翻了两次册子。"
        report = {
            "approved": False, "summary": "重复动作",
            "scores": {key: 74 for key in ("continuity", "character_consistency", "world_consistency",
                                            "plot_logic", "prose_quality", "pacing", "overall")},
            "issues": [{"severity": "major", "category": "prose", "issue": "重复", "evidence": content,
                        "impact": "重复", "recommendation": "合并"}],
            "story_state_proposal": {"foreshadow_changes": [
                {"foreshadow_id": "FS-3", "after": "seeded", "evidence": {"excerpt": content, "reason": "记录"}}
            ]},
        }
        valid = json.dumps(report, ensure_ascii=False)
        raw = valid.replace('"}}]', '"}]')
        self.assertEqual(recover_rejection(raw), valid)
        for invalid in (valid, raw.replace("false", "true"), raw[:-1],
                        raw.replace('"approved": false', '"approved": true, "approved": false'),
                        raw.replace("foreshadow_changes", "unrelated")):
            self.assertIsNone(recover_rejection(invalid))
        decision = {"rejected_run_id": "parent", "root_run_id": "root", "chapter_number": 8,
                    "rejected_sha256": hashlib.sha256(content.encode()).hexdigest(),
                    "review_sha256": hashlib.sha256(raw.encode()).hexdigest(), "excerpts": [content]}
        parent = {"run_id": "parent", "root_run_id": "root", "latest_content": content,
                  "workflow_status": "review_parse_failed", "execution_status": "resumable",
                  "quality_gate_passed": False, "result": {
                      "metadata": {"failed_stage": "review_parse", "failed_round": 1},
                      "final_content": content, "review_raw": raw, "workflow_steps": [
                          {"stage": "review", "finish_reason": "stop", "provider": "deepseek",
                           "success": True, "content": raw}]}}
        for key, value in (("review_sha256", "0"*64), ("excerpts", ["不存在"]), ("rejected_run_id", "wrong")):
            with self.subTest(key=key), self.assertRaises(ValueError):
                rejected_review_checkpoint(parent, {**decision, key: value})
        fixed = rejected_review_checkpoint(parent, decision)
        delegate = AsyncMock()
        manager = CheckpointAgentManager(delegate, content, "parent", rejected_review=fixed)
        self.assertEqual((await manager.execute(agent_name="chapter", context=None)).content, content)
        replay = await manager.execute(agent_name="review", context=None)
        self.assertFalse(json.loads(replay.content)["approved"])
        self.assertTrue(replay.metadata["replayed_rejection"])
        delegate.execute.assert_not_awaited()
        await manager.execute(agent_name="review", context=None)
        delegate.execute.assert_awaited_once()
        parent["result"]["workflow_steps"].insert(0, {"stage": "rewrite"})
        with self.assertRaises(ValueError):
            rejected_review_checkpoint(parent, decision)


class RedraftTests(NovelOrchestratorFixture, unittest.TestCase):
    def test_transition_correction_requires_legacy_weak_transition_and_same_text_parse_failure(self):
        from app.orchestrator.redraft import TransitionCorrectionDecision, check_transition_correction
        from app.workflows.length_edit import result_digest

        reference = self.decision
        registry = "FS-3"
        target = "交接人改变了立场。"
        reason = f"story_state_obligation:{registry}:foreshadow_payoff_due"
        metadata = {"story_state_obligation_plan_revision": 2, "story_state_obligation_targets": {registry: target}}
        report = {"approved": True, "issues": [], "story_state_proposal": {"foreshadow_changes": [{
            "foreshadow_id": registry, "after": "reinforced", "evidence": {"excerpt": reference.excerpts[0]},
        }]}}
        attempts = [{"stage": "review", "metadata": {"missing_story_state_obligation_ids": [registry]}}
                    for _ in range(2)]
        stored = self.queue.run_storage.get_run(self.run_id)
        old_result = {"status": "max_revisions_reached", "metadata": metadata, "final_content": self.text,
                      "review_report": report, "review_history": [report, report], "workflow_steps": attempts,
                      "quality_gate_reasons": [reason], "committee_report": {
                          "decision": "targeted_rewrite", "hard_gate_failures": [reason]}}
        failed = {"status": "review_parse_failed", "metadata": metadata, "final_content": self.text,
                  "workflow_steps": [{"stage": "draft", "finish_reason": "checkpoint", "content": self.text},
                                     {"stage": "review", "metadata": {"review_parse_error": "invalid"}}]}
        previous = {**stored, "workflow_status": old_result["status"], "result": old_result}
        parent = {**stored, "run_id": "child", "parent_run_id": self.run_id, "workflow_status": failed["status"],
                  "request": {**stored["request"], "metadata": {"resumed_from_run_id": self.run_id}},
                  "result": failed}
        decision = TransitionCorrectionDecision(
            **{**reference.model_dump(), "action": "reject_misreported_transition_once", "rejected_run_id": "child"},
            plan_revision=2, registry_id=registry, planned_target=target, reviewed_run_id=self.run_id,
            reviewed_result_sha256=result_digest(old_result), failed_result_sha256=result_digest(failed),
            closing_state="交接人换了立场。",
        )
        check_transition_correction(parent, previous, decision)
        for changed in ({"latest_content": "另一稿"}, {"root_run_id": "other"}, {"quality_gate_passed": True},
                        {"parent_run_id": "other"}, {"result": {**failed, "review_report": report}}):
            with self.subTest(changed=list(changed)), self.assertRaises(NovelOrchestrationConflictError):
                check_transition_correction({**parent, **changed}, previous, decision)
        attempts[0]["metadata"]["incomplete_registry_transitions"] = {registry: "reinforced"}
        with self.assertRaises(NovelOrchestrationConflictError):
            check_transition_correction(parent, previous, decision.model_copy(update={
                "reviewed_result_sha256": result_digest(old_result),
            }))

    def test_missing_target_needs_matching_review_deadline_and_a_separate_decision(self):
        detail = self.create(end_chapter_number=1, workflow=self.detail.workflow.model_dump(),
                             queue={"max_chapter_attempts": 1})
        run_id = detail.steps[0].workflow_run_id
        reason = "story_state_obligation:FS-3:foreshadow_payoff_due"
        self.queue.run_storage.finalize_run(run_id, ChapterWorkflowResult(
            status="max_revisions_reached", draft=self.text, final_content=self.text,
            metadata={"termination_reason": "max_revisions_reached", "story_state_obligation_plan_revision": 2},
            review_report={
                "approved": False, "summary": "需修订",
                "scores": {key: 65 for key in ("continuity", "character_consistency", "world_consistency",
                                                "plot_logic", "prose_quality", "pacing", "overall")},
                "issues": [{"severity": "major", "category": "foreshadow_payoff", "issue": "未兑现FS-3",
                            "evidence": self.text, "impact": "缺少兑现", "recommendation": "核实承诺"}],
            },
            quality_gate_reasons=[reason],
            committee_report={"decision": "targeted_rewrite", "hard_gate_failures": [reason]},
        ))
        self.queue.mark_terminal(run_id)
        stopped = self.import_candidate(detail)
        self.assertEqual(stopped.status, "failed")
        base = self.decision.model_copy(update={
            "root_run_id": run_id, "rejected_run_id": run_id, "expected_revision": stopped.revision,
            "orchestration_id": stopped.orchestration_id,
        })
        with self.assertRaises(NovelOrchestrationConflictError):
            prepare_redraft(self.service, stopped, base)
        decision = ObligationRedraftDecision(
            **{**base.model_dump(), "action": "reject_misgrounded_draft_once"},
            plan_revision=2, registry_id="FS-3", planned_target="失主认出旧物",
        )
        with self.assertRaises(NovelOrchestrationConflictError):
            prepare_redraft(self.service, stopped, decision)
        issue = {"issue_type": "foreshadow_payoff_due", "registry_id": "FS-3",
                 "planned_target": decision.planned_target, "proposal_required": True}
        context = {"mode": "planned_obligations", "issues": [issue], "actionable_issues": [issue],
                   "plan_revision": 2, "overdue_count": 0, "due_count": 1}
        with patch.object(self.service.grounding_service, "_story_state_obligation_context", return_value=context):
            for field, value in (("planned_target", "别的伏笔"), ("plan_revision", 1),
                                 ("excerpts", ("他翻开了",)), ("registry_id", "FS-2")):
                with self.subTest(field=field), self.assertRaises(NovelOrchestrationConflictError):
                    prepare_redraft(self.service, stopped, decision.model_copy(update={field: value}))
            fresh = apply_redraft(self.service, stopped, decision)
            self.assertEqual(apply_redraft(self.service, fresh, decision), fresh)
        child = self.queue.run_storage.get_run(fresh.steps[0].workflow_run_id)
        self.assertEqual((child["parent_run_id"], child["root_run_id"]), (run_id, run_id))
        self.assertEqual(self.queue.get_control(child["run_id"])["max_attempts"], 1)
        self.assertEqual(fresh.accepted_chapters, 0)

    def setUp(self):
        super().setUp()
        now = datetime.now(timezone.utc)
        self.detail = self.create(end_chapter_number=1, workflow={
            "production_mode": "authorized_auto", "authorization_id": "original",
            "authorization_revision": 1, "authorization_expires_at": (now + timedelta(hours=2)).isoformat(),
            "review_reasoning_effort": "low",
        }, queue={"max_chapter_attempts": 1})
        self.step = self.detail.steps[0]
        self.run_id = self.step.workflow_run_id
        self.text = "他翻开了册子。他翻开了册子。"
        self.queue.run_storage.finalize_run(self.run_id, ChapterWorkflowResult(
            status="review_required", draft=self.text, final_content=self.text,
            quality_gate_passed=False,
            metadata={"termination_reason": "specialist_review_scope_requires_human_review"},
        ))
        self.queue.mark_terminal(self.run_id)
        self.decision = RedraftDecision(
            action="reject_and_redraft_once", decision_id="reject-one", decided_by="test supervisor",
            expires_at=now + timedelta(hours=1), authorization_id="original", authorization_revision=1,
            novel_id=self.detail.novel_id, user_id=self.detail.user_id,
            orchestration_id=self.detail.orchestration_id, expected_revision=self.detail.revision,
            chapter_number=1, chapter_plan_id=self.step.chapter_plan_id,
            chapter_plan_revision=self.step.chapter_plan_revision,
            root_run_id=self.run_id, rejected_run_id=self.run_id,
            rejected_sha256=hashlib.sha256(self.text.encode()).hexdigest(), terminal_sha256="a"*64,
            spent_attempts=1, excerpts=[self.text], reason="重复动作",
            editorial_direction="同一个动作只写一次。", review_reasoning_effort="none",
        )

    def test_rejection_preserves_original_and_runs_fresh_under_one_claim(self):
        before = self.queue.run_storage.get_run(self.run_id)
        fresh = apply_redraft(self.service, self.detail, self.decision)
        self.assertEqual(apply_redraft(self.service, fresh, self.decision), fresh)
        self.assertEqual(fresh.accepted_chapters, 0)
        self.assertEqual(fresh.queue, self.detail.queue)
        self.assertEqual(fresh.workflow, self.detail.workflow)
        self.assertEqual(before, self.queue.run_storage.get_run(self.run_id))
        child_id = fresh.steps[0].workflow_run_id
        child = self.queue.run_storage.get_run(child_id)
        self.assertEqual((child["parent_run_id"], child["root_run_id"]), (self.run_id, self.run_id))
        self.assertEqual(self.queue.get_control(child_id)["max_attempts"], 1)
        self.assertNotIn("resumed_from_run_id", child["request"]["metadata"])
        self.assertEqual(child["request"]["review_reasoning_effort"], "none")
        self.assertEqual(child["request"]["minimum_overall_score"], 80)
        self.assertEqual(child["request"]["minimum_dimension_score"], 70)
        self.assertEqual(child["request"]["metadata"]["reviewed_redraft"],
                         fresh.events[-1].payload["reviewed_redraft"])
        self.complete_workflow(fresh, approved=False)
        stopped = self.import_candidate(fresh)
        self.assertEqual(stopped.status, "failed")
        with self.assertRaisesRegex(NovelOrchestrationConflictError, "chapter_attempt_limit_reached"):
            self.service.retry(stopped.novel_id, stopped.orchestration_id, expected_revision=stopped.revision)
        parent = {"chapter_runs": [], "workflow": {"max_chapter_attempts": 1}}
        with self.assertRaisesRegex(RuntimeError, "cumulative"):
            _attempt_ledger(parent, stopped, self.queue.run_storage)
        parent["reviewed_redrafts"] = [{"decision": self.decision.model_dump(mode="json"),
                                         "workflow_run_id": child_id}]
        self.assertEqual(len(_attempt_ledger(parent, stopped, self.queue.run_storage)), 2)

    def test_empty_completion_must_be_single_thinking_only_step_without_any_partial_draft(self):
        from copy import deepcopy
        edit = AppendixCorrection.model_validate({
            **self.decision.model_dump(), "action": "edit_before_rejected_extension", "decision_id": "edit",
            "base_sha256": self.decision.rejected_sha256, "extension_excerpt": "他又独自开始了下一轮调查。",
            "review_sha256": "1"*64, "closing_state": "岚获得新证据。",
        })
        decision = EmptyDraftReplay.model_validate({
            **edit.model_dump(), "action": "recover_empty_completion_once", "decision_id": "transport",
            "crashed_run_id": "dead", "spent_attempts": 2, "expected_revision": edit.expected_revision+2,
        })
        old = {
            "metadata": {"reviewed_redraft": edit.model_dump(mode="json")},
            "instruction": "原始编辑任务", "provider": "deepseek", "model": "deepseek-flash",
            "chapter_reasoning_effort": "low", "minimum_overall_score": 80,
        }
        replacement = {
            **old, "chapter_reasoning_effort": "none",
            "metadata": {"reviewed_redraft": decision.model_dump(mode="json"),
                         "orchestration_revision": decision.expected_revision},
        }
        failed = {
            "request": old, "run_id": "dead", "root_run_id": decision.root_run_id,
            "parent_run_id": decision.rejected_run_id, "execution_status": "dead_letter",
            "workflow_status": "draft_failed", "resumable": False, "quality_gate_passed": False,
            "latest_content": "", "result": {
                "status": "draft_failed", "draft": "", "final_content": "", "revision_rounds": 0,
                "metadata": {"effective_chapter_max_tokens": 12000}, "workflow_steps": [{
                    "stage": "draft", "finish_reason": "length", "success": True, "content": "",
                    "completion_tokens": 12000, "provider": "deepseek", "model": "deepseek-flash",
                    "metadata": {"thinking_enabled": True},
                }],
            },
        }
        verify_empty_completion(failed, decision, replacement)
        for location, changes in (
            ("run", {"latest_content": "半句"}), ("result", {"review_raw": "审核"}),
            ("result", {"draft": "正文"}), ("step", {"content": "返回过正文"}),
            ("step", {"completion_tokens": 500}), ("step", {"metadata": {"thinking_enabled": False}}),
            ("replacement", {"instruction": "换稿"}), ("replacement", {"minimum_overall_score": 70}),
            ("replacement", {"chapter_reasoning_effort": "low"}),
        ):
            with self.subTest(location=location, changes=changes), self.assertRaises(NovelOrchestrationConflictError):
                source, new = deepcopy(failed), deepcopy(replacement)
                {"run": source, "result": source["result"], "step": source["result"]["workflow_steps"][0],
                 "replacement": new}[location].update(changes)
                verify_empty_completion(source, decision, new)

    def test_rejected_extension_can_only_receive_one_commissioned_edit_and_new_review(self):
        first = apply_redraft(self.service, self.detail, self.decision)
        run_id = first.steps[0].workflow_run_id
        self.queue.claim_next(worker_id="test", lease_seconds=60, only_run_id=run_id)
        extension = "他又独自开始了下一轮调查。"
        body = self.text + "\n\n" + extension
        raw = '{"approved":false}'
        self.queue.run_storage.finalize_run(run_id, ChapterWorkflowResult(
            status="review_required", draft=self.text, final_content=body, revision_rounds=1,
            review_raw=raw,
            review_report={
                "approved": False, "summary": "收束后追加新事件",
                "scores": {key: 65 for key in ("continuity", "character_consistency", "world_consistency",
                                                "plot_logic", "prose_quality", "pacing", "overall")},
            },
            workflow_steps=[
                {"stage": "rewrite", "round_index": 1, "provider": "deepseek", "agent": "rewrite",
                 "success": True, "finish_reason": "stop", "content": text, "metadata": {"rewrite_mode": mode}}
                for mode, text in (("full_revision", self.text), ("stagnation_recovery_continuation", body))
            ],
            metadata={"termination_reason": "specialist_review_scope_requires_human_review"},
            committee_report={"decision": "review_required", "rewrite_scope": {"scope": "review"}},
        ))
        self.queue.mark_terminal(run_id)
        stopped = self.import_candidate(first)
        edit = AppendixCorrection.model_validate({
            **self.decision.model_dump(), "action": "edit_before_rejected_extension",
            "decision_id": "independent-edit", "expected_revision": stopped.revision,
            "spent_attempts": 2, "rejected_run_id": run_id,
            "rejected_sha256": hashlib.sha256(body.encode()).hexdigest(),
            "base_sha256": self.decision.rejected_sha256, "extension_excerpt": extension,
            "review_sha256": hashlib.sha256(raw.encode()).hexdigest(), "closing_state": "岚获得新证据。",
        })
        for key, value in (("base_sha256", "0"*64), ("review_sha256", "0"*64),
                           ("extension_excerpt", self.text), ("closing_state", "别的结尾"),
                           ("excerpts", (extension,)), ("spent_attempts", 1)):
            with self.subTest(key=key), self.assertRaises(NovelOrchestrationConflictError):
                prepare_redraft(self.service, stopped, edit.model_copy(update={key: value}))
        edited = apply_redraft(self.service, stopped, edit)
        child_id = edited.steps[0].workflow_run_id
        request = self.queue.run_storage.get_run(child_id)["request"]
        self.assertFalse(request["auto_rewrite"])
        self.assertEqual(request["chapter_reasoning_effort"], "none")
        self.assertEqual(request["max_revision_rounds"], 0)
        self.assertEqual(request["minimum_overall_score"], 80)
        self.assertIn(self.text, request["instruction"])
        self.assertNotIn(extension, request["instruction"])
        self.assertEqual(self.queue.get_control(child_id)["max_attempts"], 1)
        self.assertEqual(apply_redraft(self.service, edited, edit), edited)
        self.complete_workflow(edited, approved=False)
        terminal = self.import_candidate(edited)
        self.assertEqual(terminal.accepted_chapters, 0)
        with self.assertRaises(NovelOrchestrationConflictError):
            prepare_redraft(self.service, terminal, edit.model_copy(update={
                "decision_id": "again", "expected_revision": terminal.revision,
                "rejected_run_id": child_id, "spent_attempts": 3,
            }))
        ledger = {"chapter_runs": [], "workflow": {"max_chapter_attempts": 1},
                  "reviewed_redrafts": [{"decision": decision.model_dump(mode="json"), "workflow_run_id": rid}
                                        for decision, rid in ((self.decision, run_id), (edit, child_id))]}
        self.assertEqual(len(_attempt_ledger(ledger, terminal, self.queue.run_storage)), 3)
        ledger["reviewed_redrafts"].pop()
        with self.assertRaisesRegex(RuntimeError, "cumulative"):
            _attempt_ledger(ledger, terminal, self.queue.run_storage)

    def test_rejection_never_turns_a_fresh_draft_into_automatic_approval(self):
        fresh = apply_redraft(self.service, self.detail, self.decision)
        self.complete_workflow(fresh, committee=False)
        waiting = self.import_candidate(fresh)
        self.assertEqual(waiting.status, "waiting_for_acceptance")
        self.assertEqual(waiting.events[-1].event_type, "auto_acceptance_blocked")
        self.assertEqual(waiting.accepted_chapters, 0)

    def test_single_crash_replay_needs_independent_decision_exact_error_and_fixed_source(self):
        fresh = apply_redraft(self.service, self.detail, self.decision)
        run_id = fresh.steps[0].workflow_run_id
        error = "'ProposedCharacterStateDelta' object has no attribute 'evidence'"
        self.queue.claim_next(worker_id="test", lease_seconds=60, only_run_id=run_id)
        self.queue.handle_failure(run_id, worker_id="test", error=error)
        with self.assertRaisesRegex(ValueError, "owning orchestration"):
            self.queue.retry_run(run_id, reset_attempts=False)
        replayed = self.queue.replay_dead_letters([run_id])
        self.assertEqual(replayed["replayed_count"], 0)
        self.assertEqual(replayed["skipped"][0]["reason"], "orchestration_recovery_required")
        stopped = self.import_candidate(fresh)
        self.assertEqual((stopped.status, stopped.error), ("failed", error))
        workflow_path = Path(__file__).resolve().parents[1] / "app/workflows/chapter_workflow.py"
        replay = CrashReplayDecision.model_validate({
            **self.decision.model_dump(), "action": "replay_crashed_redraft_once",
            "decision_id": "technical", "expected_revision": stopped.revision,
            "spent_attempts": 2, "crashed_run_id": run_id, "crash_error": error,
            "fixed_workflow_sha256": hashlib.sha256(workflow_path.read_bytes()).hexdigest(),
        })
        for key, value in (("fixed_workflow_sha256", "0"*64), ("crashed_run_id", self.run_id),
                           ("editorial_direction", "change"), ("decision_id", self.decision.decision_id)):
            with self.subTest(key=key), self.assertRaises(NovelOrchestrationConflictError):
                prepare_redraft(self.service, stopped, replay.model_copy(update={key: value}))
        child = apply_redraft(self.service, stopped, replay)
        child_id = child.steps[0].workflow_run_id
        self.assertEqual(self.queue.get_control(run_id)["queue_status"], "dead_letter")
        self.assertEqual(self.queue.run_storage.get_run(child_id)["parent_run_id"], run_id)
        self.assertEqual(self.queue.get_control(child_id)["max_attempts"], 1)
        self.assertEqual(apply_redraft(self.service, child, replay), child)
        self.complete_workflow(child, approved=False)
        terminal = self.import_candidate(child)
        self.assertEqual(terminal.status, "failed")
        with self.assertRaises(NovelOrchestrationConflictError):
            prepare_redraft(self.service, terminal, replay.model_copy(update={
                "decision_id": "next", "expected_revision": terminal.revision, "crashed_run_id": child_id,
            }))
        parent = {"chapter_runs": [], "workflow": {"max_chapter_attempts": 1},
                  "reviewed_redrafts": [{"decision": decision.model_dump(mode="json"), "workflow_run_id": rid}
                                        for decision, rid in ((self.decision, run_id), (replay, child_id))]}
        self.assertEqual(len(_attempt_ledger(parent, terminal, self.queue.run_storage)), 3)
        parent["reviewed_redrafts"].pop()
        with self.assertRaisesRegex(RuntimeError, "cumulative"):
            _attempt_ledger(parent, terminal, self.queue.run_storage)

    def test_reject_changed_scope_and_quote_before_enqueue(self):
        for key, value in {
            "expires_at": datetime.now(timezone.utc) - timedelta(minutes=1),
            "authorization_id": "revoked", "rejected_sha256": "0"*64,
            "root_run_id": "other", "chapter_number": 2, "user_id": "someone-else",
            "expected_revision": 12, "spent_attempts": 0, "excerpts": ("他翻开了……册子。",),
        }.items():
            with self.subTest(key=key), self.assertRaises(NovelOrchestrationConflictError):
                prepare_redraft(self.service, self.detail, self.decision.model_copy(update={key: value}))
        self.assertEqual(len(self.queue.run_storage.list_runs(root_run_id=self.run_id)), 1)

    def test_early_review_rejection_spends_one_existing_attempt_without_approval(self):
        from app.orchestrator.redraft import DECISION_ADAPTER
        from app.workflows.length_edit import result_digest

        detail = self.create(end_chapter_number=1, workflow=self.detail.workflow.model_dump(),
                             queue={"max_chapter_attempts": 3})
        run_id = detail.steps[0].workflow_run_id
        reason = "review_evidence_not_in_current_content:1"
        self.queue.run_storage.finalize_run(run_id, ChapterWorkflowResult(
            status="review_required", draft=self.text, final_content=self.text,
            metadata={"termination_reason": "specialist_review_scope_requires_human_review"},
            quality_gate_reasons=[reason, "review_not_approved"],
            review_report={
                "approved": False, "summary": "退回",
                "scores": {k: 65 for k in ("continuity", "character_consistency", "world_consistency",
                                           "plot_logic", "prose_quality", "pacing", "overall")},
                "issues": [{"severity": "major", "category": "prose", "issue": "重复",
                            "evidence": quote, "impact": "重复", "recommendation": "重写"}
                           for quote in (self.text, "这句引文不在稿内。")],
            },
            committee_report={"decision": "review_required", "rewrite_scope": {"scope": "review"}},
        ))
        self.queue.mark_terminal(run_id)
        stopped = self.import_candidate(detail)
        self.assertEqual(stopped.status, "failed")
        parent = self.queue.run_storage.get_run(run_id)
        base = self.decision.model_copy(update={
            "root_run_id": run_id, "rejected_run_id": run_id, "expected_revision": stopped.revision,
            "orchestration_id": stopped.orchestration_id,
        })
        with self.assertRaises(NovelOrchestrationConflictError):
            prepare_redraft(self.service, stopped, base)
        decision = DECISION_ADAPTER.validate_python({
            **base.model_dump(), "action": "reject_review_within_budget_once",
            "rejected_result_sha256": result_digest(parent["result"]),
        })
        for change in ({"rejected_result_sha256": "a"*64}, {"spent_attempts": 2},
                       {"excerpts": ("这句引文不在稿内。",)}):
            with self.subTest(change=change), self.assertRaises(NovelOrchestrationConflictError):
                prepare_redraft(self.service, stopped, decision.model_copy(update=change))
        for change in ({"status": "waiting_for_workflow"}, {"error": "other"},
                       {"queue": stopped.queue.model_copy(update={"max_chapter_attempts": 1})}):
            with self.subTest(change=change), self.assertRaises(NovelOrchestrationConflictError):
                prepare_redraft(self.service, stopped.model_copy(update=change), decision)
        fresh = apply_redraft(self.service, stopped, decision)
        self.assertEqual(apply_redraft(self.service, fresh, decision), fresh)
        self.assertEqual(fresh.queue.max_chapter_attempts, 3)
        self.assertEqual(fresh.steps[0].workflow_attempt, 2)
        self.assertEqual(fresh.accepted_chapters, 0)
        self.assertEqual(self.queue.run_storage.get_run(run_id), parent)
        child = self.queue.run_storage.get_run(fresh.steps[0].workflow_run_id)
        self.assertEqual(child["parent_run_id"], run_id)
        self.assertEqual(self.queue.get_control(child["run_id"])["max_attempts"], 1)
        self.assertFalse(child["quality_gate_passed"])
        self.assertNotIn("resumed_from_run_id", child["request"]["metadata"])
        self.assertEqual(child["request"]["metadata"]["reviewed_redraft"], decision.model_dump(mode="json"))
        self.assertEqual(fresh.events[-1].payload["reviewed_redraft"], decision.model_dump(mode="json"))

    def test_transaction_rolls_back_if_orchestration_changed(self):
        with patch.object(self.storage, "attach_workflow", side_effect=RuntimeError("interrupt")):
            with self.assertRaisesRegex(RuntimeError, "interrupt"):
                apply_redraft(self.service, self.detail, self.decision)
        self.assertEqual(len(self.queue.run_storage.list_runs(root_run_id=self.run_id)), 1)
        self.assertEqual(self.service.get(self.detail.novel_id, self.detail.orchestration_id), self.detail)
        self.assertEqual(apply_redraft(self.service, self.detail, self.decision).steps[0].workflow_attempt, 2)

    def test_separate_confirmed_decision_is_bound_to_parent_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root / "evidence").mkdir()
            raw = json.dumps(self.decision.model_dump(mode="json")).encode()
            digest = hashlib.sha256(raw).hexdigest()
            path = root / "evidence" / f"redraft_{digest}.json"
            path.write_bytes(raw)
            kwargs = dict(digest=digest, terminal_sha256="a"*64, confirm=True)
            self.assertEqual(load_redraft_decision(root, **kwargs), self.decision)
            with self.assertRaisesRegex(RuntimeError, "different terminal"):
                load_redraft_decision(root, **{**kwargs, "terminal_sha256": "b"*64})
            with self.assertRaisesRegex(RuntimeError, "confirmation"):
                load_redraft_decision(root, **{**kwargs, "confirm": False})
            path.write_bytes(raw + b" ")
            with self.assertRaisesRegex(RuntimeError, "mismatch"):
                load_redraft_decision(root, **kwargs)
