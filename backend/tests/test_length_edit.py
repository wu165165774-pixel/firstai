from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta, timezone
import hashlib
import json
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from app.orchestrator.redraft import DialogueReviewDecision, LengthEditDecision, apply_redraft, prepare_redraft
from app.orchestrator.storage import NovelOrchestrationConflictError
from app.workflows.async_executor import AsyncWorkflowExecutor
from app.workflows.chapter_workflow import ChapterWorkflow
from app.workflows.length_edit import RESIDUAL, LengthEditSource, result_digest
from app.workflows.dialogue_revision import DIALOGUE
from app.workflows.paragraph_revision import ParagraphRevision
from app.workflows.run_service import WorkflowRunService
from app.chapter_length import character_count
from app.workflows.schemas import ChapterWorkflowRequest
from scripts.r8_edition_state_recovery import _attempt_ledger
from test_chapter_workflow import make_result, review_json
from test_novel_orchestrator import NovelOrchestratorFixture


class TestLengthEdit(NovelOrchestratorFixture, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        now = datetime.now(timezone.utc)
        detail = self.create(end_chapter_number=1, workflow={
            "production_mode": "authorized_auto", "authorization_id": "grant",
            "authorization_revision": 1, "authorization_expires_at": (now + timedelta(hours=2)).isoformat(),
            "provider": "deepseek", "model": "deepseek-flash", "auto_rewrite": False,
        }, queue={"max_chapter_attempts": 1})
        step = detail.steps[0]
        self.original_id = step.workflow_run_id
        self.lines = ["".join(chr(0x5400 + i*100 + j) for j in range(100)) for i in range(13)]
        self.lines[3] = "“看这里。”" + self.lines[3][6:]
        self.early, self.late = "她把木尺收入了袖中", "阿岚这才把木尺收进袖里"
        self.note = "往复问答重复介绍了同一处痕迹，建议重排对话的次序。"
        for n, sentence in ((5, "“还要量吗？”" + self.early + "。"), (9, self.late + "。")):
            self.lines[n-1] = sentence + self.lines[n-1][len(sentence):]
        self.text = "\n\n".join(self.lines)
        self.manager = SimpleNamespace(execute=AsyncMock(side_effect=[
            make_result(agent="chapter", content=self.text),
            make_result(agent="review", content=review_json(approved=True, score=89).replace("Approved.", self.note)),
        ]))
        self.grounding = self.service.grounding_service
        source = self.queue.run_storage.get_run(self.original_id)
        result = await ChapterWorkflow(self.manager, grounding_service=self.grounding).run(
            ChapterWorkflowRequest.model_validate(source["request"]),
        )
        self.assertEqual(result.quality_gate_reasons,
                         ["chapter_boundary:content_length_above_boundary:1300:1200"])
        self.queue.run_storage.finalize_run(self.original_id, result)
        self.queue.mark_terminal(self.original_id)
        self.stopped = self.import_candidate(detail)
        self.source = self.queue.run_storage.get_run(self.original_id)
        self.grant = LengthEditDecision(
            action="compact_reviewed_chapter_once", authorization_id="grant", authorization_revision=1,
            decision_id="edit", decided_by="supervisor", expires_at=now + timedelta(hours=1),
            novel_id=detail.novel_id, user_id=detail.user_id, orchestration_id=detail.orchestration_id,
            expected_revision=self.stopped.revision, chapter_number=1, chapter_plan_id=step.chapter_plan_id,
            chapter_plan_revision=step.chapter_plan_revision, spent_attempts=1, root_run_id=self.original_id,
            rejected_run_id=self.original_id, rejected_sha256=hashlib.sha256(self.text.encode()).hexdigest(),
            result_sha256=result_digest(self.source["result"]), terminal_sha256="a"*64, excerpts=[self.lines[0]],
            reason="只需压缩", editorial_direction="不改变事件", review_reasoning_effort="none",
        )

    async def run_edit(self, score=90):
        queued = apply_redraft(self.service, self.stopped, self.grant)
        self.assertEqual(apply_redraft(self.service, queued, self.grant), queued)
        rid = queued.steps[0].workflow_run_id
        request = ChapterWorkflowRequest.model_validate(self.queue.run_storage.get_run(rid)["request"])
        manager = SimpleNamespace(execute=AsyncMock(side_effect=[
            make_result(agent="rewrite", content=json.dumps({
                str(n): self.lines[n-1][-50:] for n in (1, 4, 2, 3, 5, 13)
            }, ensure_ascii=False)),
            make_result(agent="review", content=review_json(approved=True, score=score)),
        ]))
        executor = AsyncWorkflowExecutor(manager, db_path=self.workflow_db, grounding_service=self.grounding)
        self.queue.claim_next(worker_id=executor._worker_id, lease_seconds=60, only_run_id=rid)
        await executor._execute(rid, request)
        self.assertEqual([c.kwargs["agent_name"] for c in manager.execute.await_args_list], ["rewrite", "review"])
        self.assertEqual(self.queue.run_storage.get_run(self.original_id), self.source)
        child = self.queue.run_storage.get_run(rid)
        self.assertEqual(child["root_run_id"], self.original_id)
        self.assertEqual(child["parent_run_id"], self.original_id)
        self.assertEqual(child["result"]["workflow_steps"][0]["metadata"]["revised_paragraphs"], [2, 3])
        self.assertEqual(child["latest_content"].split("\n\n")[3:], self.lines[3:])
        self.assertIn(child["latest_content"], manager.execute.await_args_list[-1].kwargs["context"].instruction)
        edit_context, review_context = (c.kwargs["context"] for c in manager.execute.await_args_list)
        self.assertTrue(any(m.metadata.get("source") == "narration_edit_contract" for m in edit_context.messages))
        self.assertFalse(any(m.metadata.get("source") == "narration_edit_contract" for m in review_context.messages))
        return queued, child

    async def test_single_claim_fresh_review_and_ledger(self):
        queued, child = await self.run_edit()
        self.assertTrue(child["quality_gate_passed"], child["result"]["quality_gate_reasons"])
        parent = {"chapter_runs": [], "workflow": {"max_chapter_attempts": 1}, "reviewed_redrafts": [
            {"decision": self.grant.model_dump(mode="json"), "workflow_run_id": child["run_id"]},
        ]}
        self.assertEqual(len(_attempt_ledger(parent, queued, self.queue.run_storage)), 2)
        parent["reviewed_redrafts"].clear()
        with self.assertRaisesRegex(RuntimeError, "cumulative"):
            _attempt_ledger(parent, queued, self.queue.run_storage)

    async def test_retained_source_edit_blocks_retry_independently_of_chapter_counter(self):
        run = deepcopy(self.source)
        reason = "continuity_edit_quality_regression"
        run["result"]["metadata"]["termination_reason"] = reason
        run["result"]["quality_gate_reasons"] = ["continuity:primary:overall:90->79"]
        run["result"]["committee_report"] = {}
        run["workflow_status"] = "max_revisions_reached"
        with patch.object(self.service.workflow_queue.run_storage, "get_run", return_value=run), \
             patch.object(self.service, "_chapter_attempts", return_value=SimpleNamespace(charged=0, active=False)):
            assessment = self.service.assess_recovery(self.stopped.novel_id, self.stopped.orchestration_id)
        self.assertNotIn("chapter_attempt_limit_reached", assessment.reasons)
        self.assertIn(reason, assessment.reasons)
        self.assertEqual(assessment.evidence["continuity_edit_regressions"], run["result"]["quality_gate_reasons"])
        self.assertFalse(assessment.retry_allowed)
        self.assertEqual(assessment.recommended_action, "none")

    async def test_score_regression_stops_even_above_normal_threshold(self):
        queued, child = await self.run_edit(score=88)
        self.assertFalse(child["quality_gate_passed"])
        self.assertIn("length_edit:review:overall:89->88", child["result"]["quality_gate_reasons"])
        terminal = self.import_candidate(queued)
        self.assertEqual(terminal.accepted_chapters, 0)
        self.assertIn("length_edit_quality_regression", terminal.error)
        assessment = self.service.assess_recovery(terminal.novel_id, terminal.orchestration_id)
        self.assertFalse(assessment.retry_allowed)
        self.assertEqual(assessment.recommended_action, "none")
        self.assertIn("length_edit_quality_regression", assessment.reasons)
        self.assertEqual(assessment.evidence["draft_non_whitespace_characters"], 1200)
        self.assertIn("length_edit:review:overall:89->88", assessment.evidence["length_edit_regressions"])
        with self.assertRaisesRegex(NovelOrchestrationConflictError, "length_edit_quality_regression"):
            self.service.retry(terminal.novel_id, terminal.orchestration_id, expected_revision=terminal.revision)
        # Neither a fresh queue request nor a sync override can discard the floor.
        with self.assertRaisesRegex(ValueError, "original quality evidence"):
            self.queue.enqueue(ChapterWorkflowRequest.model_validate(self.source["request"]),
                               resume_from_run_id=child["run_id"])
        with self.assertRaisesRegex(ValueError, "original quality evidence"):
            await WorkflowRunService(self.manager, self.queue.run_storage, self.grounding).resume(
                child["run_id"], {"auto_rewrite": True},
            )
        with self.assertRaises(NovelOrchestrationConflictError):
            prepare_redraft(self.service, terminal, self.grant.model_copy(update={
                "expected_revision": terminal.revision, "decision_id": "repeat",
                "rejected_run_id": child["run_id"], "spent_attempts": 2,
            }))

    async def dialogue_decision(self):
        queued, failed = await self.run_edit(score=88)
        terminal = self.import_candidate(queued)
        grant = DialogueReviewDecision.model_validate({
            **self.grant.model_dump(), "action": DIALOGUE, "decision_id": "resolve-prop",
            "expected_revision": terminal.revision, "spent_attempts": 2,
            "terminal_sha256": "b"*64, "rejected_run_id": failed["run_id"],
            "rejected_sha256": hashlib.sha256(failed["latest_content"].encode()).hexdigest(),
            "result_sha256": result_digest(failed["result"]), "base_run_id": self.source["run_id"],
            "base_result_sha256": result_digest(self.source["result"]), "object_term": "木尺",
            "review_excerpt": self.note, "superseded_action": self.early, "retained_action": self.late,
            "passages": [{"start": 5, "end": 7, "required": ["量"], "objective": "消除提前收起木尺的动作"}],
        })
        return terminal, failed, grant

    async def test_authorized_dialogue_resolution_replays_raw_reply_and_all_charges(self):
        stopped, failed, grant = await self.dialogue_decision()
        queued = apply_redraft(self.service, stopped, grant)
        self.assertEqual(apply_redraft(self.service, queued, grant), queued)
        rid = queued.steps[0].workflow_run_id
        run = self.queue.run_storage.get_run
        request = ChapterWorkflowRequest.model_validate(run(rid)["request"])
        scope = LengthEditSource.load(failed, request, get_run=run)
        replacement = "“量过了。”" + self.lines[5] + self.lines[6][:60]
        raw = json.dumps({"5": replacement}, ensure_ascii=False)
        manager = SimpleNamespace(execute=AsyncMock(side_effect=[
            make_result(agent="rewrite", content=raw),
            make_result(agent="review", content=review_json(approved=True, score=92)),
        ]))
        executor = AsyncWorkflowExecutor(manager, db_path=self.workflow_db, grounding_service=self.grounding)
        self.queue.claim_next(worker_id=executor._worker_id, lease_seconds=60, only_run_id=rid)
        await executor._execute(rid, request)
        self.assertEqual(manager.execute.await_count, 2)
        child = run(rid)
        self.assertTrue(child["quality_gate_passed"], child["result"]["quality_gate_reasons"])
        self.assertEqual(child["parent_run_id"], failed["run_id"])
        self.assertEqual(child["root_run_id"], self.original_id)
        self.assertEqual(child["latest_content"].split("\n\n"), self.lines[:4] + [replacement] + self.lines[7:])
        first, second = [call.kwargs["context"] for call in manager.execute.await_args_list]
        self.assertTrue(any(m.metadata.get("source") == "dialogue_revision_contract" for m in first.messages))
        self.assertNotIn(self.early, second.instruction)
        self.assertIn(child["latest_content"], second.instruction)
        scope.verify_dialogue_result(child)
        altered = deepcopy(child)
        altered["result"]["workflow_steps"][0]["metadata"]["raw_selection"] = raw.replace("量过", "量完")
        with self.assertRaises(ValueError):
            scope.verify_dialogue_result(altered)
        with self.assertRaisesRegex(ValueError, "original quality evidence"):
            self.queue.enqueue(request, resume_from_run_id=failed["run_id"])
        ledger = {"chapter_runs": [], "workflow": {"max_chapter_attempts": 1}, "reviewed_redrafts": [
            {"decision": self.grant.model_dump(mode="json"), "workflow_run_id": failed["run_id"]},
            {"decision": grant.model_dump(mode="json"), "workflow_run_id": rid}]}
        self.assertEqual(len(_attempt_ledger(ledger, queued, self.queue.run_storage)), 3)
        ledger["reviewed_redrafts"].pop()
        with self.assertRaisesRegex(RuntimeError, "cumulative"):
            _attempt_ledger(ledger, queued, self.queue.run_storage)
        self.assertEqual(self.import_candidate(queued).accepted_chapters, 1)

    async def test_dialogue_resolution_cannot_target_locked_evidence_or_invent_a_previous_diagnosis(self):
        stopped, failed, grant = await self.dialogue_decision()
        for change in ({"review_excerpt": "不存在的旧评语且不能用于新的决定"}, {"spent_attempts": 1},
                       {"base_result_sha256": "c"*64}, {"terminal_sha256": "a"*64},
                       {"base_run_id": failed["run_id"]}, {"object_term": "竹签"},
                       {"passages": [{**grant.passages[0].model_dump(), "end": 9}]},
                       {"passages": [grant.passages[0]]*2}, {"excerpts": [self.early]}):
            changed = DialogueReviewDecision.model_validate({**grant.model_dump(), **change})
            with self.subTest(change=change), self.assertRaises(NovelOrchestrationConflictError):
                prepare_redraft(self.service, stopped, changed)
        request = prepare_redraft(self.service, stopped, grant)
        scope = LengthEditSource.load(failed, request, get_run=self.queue.run_storage.get_run)
        self.assertEqual(scope.floor.primary["overall"], 89)
        for raw in ('{}', '{"5":"量","5":"量"}', '{"4":"量"}', '{"5":42}', '{"5":"“量过。”"}',
                    json.dumps({"5": self.lines[4] + self.lines[5][:80]}),
                    json.dumps({"5": "“量过。”" + self.lines[6]*2})):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                scope.selection.apply(raw)

    async def test_reject_tampered_result_or_mixed_failures_before_call(self):
        for key, value in (("result_sha256", "0"*64), ("spent_attempts", 0), ("excerpts", ("unknown",))):
            with self.subTest(key=key), self.assertRaises(NovelOrchestrationConflictError):
                prepare_redraft(self.service, self.stopped, self.grant.model_copy(update={key: value}))
        req = prepare_redraft(self.service, self.stopped, self.grant)
        with self.assertRaisesRegex(ValueError, "authorized source"):
            await ChapterWorkflow(self.manager, grounding_service=self.grounding).run(req)
        source = deepcopy(self.source)
        source["result"]["quality_gate_reasons"].append("review_not_approved")
        req.metadata["reviewed_redraft"]["result_sha256"] = result_digest(source["result"])
        with self.assertRaises(ValueError):
            LengthEditSource.load(source, req)
        self.assertEqual(self.manager.execute.await_count, 2)

    async def test_legacy_migration_replays_proof_once_and_charges_both_jobs(self):
        queued = apply_redraft(self.service, self.stopped, self.grant)
        rid = queued.steps[0].workflow_run_id
        req = ChapterWorkflowRequest.model_validate(self.queue.run_storage.get_run(rid)["request"])
        manager = SimpleNamespace(execute=AsyncMock(side_effect=[
            make_result(agent="rewrite", content=json.dumps({"2": self.lines[1][:75]})),
            make_result(agent="review", content=review_json(approved=True, score=89)),
            make_result(agent="rewrite", content=json.dumps({"3": self.lines[2][:55]})),
            make_result(agent="review", content=review_json(approved=True, score=89)),
        ]))
        executor = AsyncWorkflowExecutor(manager, db_path=self.workflow_db, grounding_service=self.grounding)
        self.queue.claim_next(worker_id=executor._worker_id, lease_seconds=60, only_run_id=rid)
        old_apply = ParagraphRevision.apply
        with patch.object(ParagraphRevision, "apply", lambda obj, raw: old_apply(obj, raw, replay_legacy=True)):
            await executor._execute(rid, req)
        child = self.queue.run_storage.get_run(rid)
        terminal = self.import_candidate(queued)
        def grant_for(entry, detail, attempts):
            return self.grant.model_copy(update={
                "action": RESIDUAL, "decision_id": f"migration-{attempts}", "spent_attempts": attempts,
                "terminal_sha256": str(attempts)*64, "expected_revision": detail.revision,
                "rejected_run_id": entry["run_id"], "result_sha256": result_digest(entry["result"]),
                "rejected_sha256": hashlib.sha256(entry["latest_content"].encode()).hexdigest(),
            })
        second = grant_for(child, terminal, 2)
        request = prepare_redraft(self.service, terminal, second)
        for index, key, new_value in (
            (0, "source_sha256", "b"*64), (0, "locked_paragraphs", []), (0, "narration_spans", {}),
            (0, "remaining_characters", 1200), (0, "raw_selection", "{}"), (-1, "length_edit_quality", {}),
        ):
            with self.subTest(key=key), self.assertRaises(ValueError):
                fake, retry = deepcopy(child), deepcopy(request)
                fake["result"]["workflow_steps"][index]["metadata"][key] = new_value
                retry.metadata["reviewed_redraft"]["result_sha256"] = result_digest(fake["result"])
                LengthEditSource.load(fake, retry, get_run=self.queue.run_storage.get_run)
        resumed = apply_redraft(self.service, terminal, second)
        self.assertEqual(apply_redraft(self.service, resumed, second), resumed)
        last = resumed.steps[0].workflow_run_id
        self.queue.claim_next(worker_id=executor._worker_id, lease_seconds=60, only_run_id=last)
        await executor._execute(last, request)
        final = self.queue.run_storage.get_run(last)
        self.assertEqual(final["parent_run_id"], rid)
        self.assertEqual(character_count(final["latest_content"]), 1230)
        parent = {"chapter_runs": [], "workflow": {"max_chapter_attempts": 1}, "reviewed_redrafts": [
            {"decision": self.grant.model_dump(mode="json"), "workflow_run_id": rid},
            {"decision": second.model_dump(mode="json"), "workflow_run_id": last},
        ]}
        self.assertEqual(len(_attempt_ledger(parent, resumed, self.queue.run_storage)), 3)
        stopped = self.import_candidate(resumed)
        with self.assertRaises(NovelOrchestrationConflictError):
            prepare_redraft(self.service, stopped, grant_for(final, stopped, 3))
        self.assertEqual(manager.execute.await_count, 4)


class TestNarration(unittest.TestCase):
    def test_embedded_questions_and_records_cannot_be_paraphrased(self):
        plain = "石沿上的霜" * 10 + "。"
        parts = ("头\n", "谁站在旁边？队里还有谁？"+plain+"\n", "她写下：今日无事。"+plain+"\n",
                 plain+"\n", "那三天"+plain+"\n", plain+"\n", "尾")
        size = character_count("".join(parts))
        sel = ParagraphRevision(parts, frozenset({1, 7}), size-35, size-10)
        self.assertEqual(list(sel.spans()), [4, 5, 6])
        text, _ = sel.apply(json.dumps({
            "2": plain[15:], "3": plain[15:], "4": "谁？"+plain[15:], "5": "两天"+plain[15:], "6": plain[20:],
        }))
        self.assertEqual(text, "".join(parts[:5]) + plain[20:] + "\n尾")

    def test_preserve_nested_quotes_across_paragraphs_numbers_and_original_offsets(self):
        segment = "石沿上的霜" * 10 + "。"
        parts = ("开头\n", "  “原话‘内层’。” " + segment + " 「别动。」\r\n",
                 "“跨段\n", segment + "”\n", "第12页" + segment + "\n", segment + "\n", "结尾")
        size = character_count("".join(parts))
        selection = ParagraphRevision(parts, frozenset({1, 6, 7}), size-30, size-12)
        self.assertEqual(list(selection.spans()), [2])
        self.assertNotIn("原话", selection.instruction())
        self.assertNotIn("第12页", selection.instruction())
        for payload in ({"3": segment}, {"4": segment}, {"2": "短句。"}, {"2": "123" + segment[18:]},
                        {"2": "「造句」" + segment[18:]}, {"2": segment[15:-1]+"？"}):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                selection.apply(json.dumps(payload))
        text, audit = selection.apply(json.dumps({"6": segment[15:], "2": segment[15:]}))
        self.assertEqual(text, "".join(parts).replace(segment, segment[15:], 1))
        self.assertEqual(audit["revised_paragraphs"], [2])
        self.assertEqual(audit["remaining_characters"], size-15)

    def test_choose_fewest_edits_and_preserve_unbalanced_quotes(self):
        parts = ("开头\n", "文"*60+"\n", "字"*60+"\n", "句"*60+"\n", "结束")
        sel = ParagraphRevision(parts, frozenset({1, 5}), 140, 162)
        raw = {"3": "字"*35, "2": "文"*43, "4": "句"*37}
        for payload in (raw, dict(reversed(raw.items()))):
            _, audit = sel.apply(json.dumps(payload))
            self.assertEqual(audit["revised_paragraphs"], [4])
        self.assertFalse(ParagraphRevision(("“", *parts), frozenset(), 140, 162).can_fit())
        # Taking the largest reduction first would overshoot an exact boundary.
        tight = ParagraphRevision(parts, frozenset({1, 5}), 144, 144)
        self.assertEqual(tight.apply(json.dumps(raw))[1]["revised_paragraphs"], [2, 4])
