import hashlib
import json
import unittest
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

from app.workflows.chapter_workflow import ChapterWorkflow
from app.workflows.continuity_repair import ContinuityRepair, SceneCorrection, SourceConflict
from app.workflows.continuity_sources import ContinuitySource
from app.workflows.continuity_patch import PatchPlan, Passage, ProofIssue, SceneReference
from app.chapter_length import ChapterLength
from app.workflows.grounding import ChapterWorkflowGrounding
from app.workflows.schemas import ChapterWorkflowRequest
from test_chapter_workflow import make_result, review_json


def source(number, text):
    return ContinuitySource(number, 3, f"m{number}", hashlib.sha256(text.encode()).hexdigest(), text, "选择")


class ContinuityRepairTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.first = source(1, "甲在三月签下了保结。\n原件留在东门。")
        self.second = source(2, "乙亲自在南城交回铜牌。")
        self.sources = (self.first, self.second)
        self.old = "他把灯压低。\n有人说甲在五月烧毁了契约。\n有人说乙在北城交回银条。"
        self.a = SourceConflict(
            chapter=1, revision=3, scene=1, content_sha256=self.first.content_hash,
            original_paragraphs=(1, 2), original_quote="甲在三月签下了保结",
            rejected_quote="甲在五月烧毁了契约", anchors=("三月", "东门"), explanation="原件在东门，时间不对。",
        )
        self.b = SourceConflict(
            chapter=2, revision=3, scene=2, content_sha256=self.second.content_hash,
            original_paragraphs=(1,), original_quote="乙亲自在南城交回铜牌",
            rejected_quote="乙在北城交回银条", anchors=("南城", "铜牌"), explanation="交回的是铜牌，地点不对。",
        )
        self.repair = ContinuityRepair(conflicts=(self.a, self.b), keep_paragraphs=(1,), withdraw=("银条",))
        self.edit = SceneCorrection(self.repair, self.old, ("交代原件。", "交代去向。"), (1,),
                                    (("overall", 70.0),), (("overall", 70.0),))

    def test_source_changes_double_billing_and_rejected_material_fail_closed(self):
        first, second = self.edit.bind(self.sources, 2)
        self.assertIn("他把灯压低", first)
        self.assertIn("东门", first)
        self.assertNotIn("南城", first)
        self.assertNotIn("五月", first)
        self.assertIn("南城", second)
        self.assertNotIn("银条", second)
        for bank in ((), (self.second,), (replace(self.first, content="假"), self.second),
                     (replace(self.first, revision=4), self.second)):
            with self.assertRaises(ValueError):
                self.edit.bind(bank, 2)
        for change in ({"anchors": ("三月", "烧毁")}, {"original_quote": "是第三份原件。"},
                       {"original_paragraphs": (1,)}, {"rejected_quote": "不在旧稿的句子。"}):
            with self.assertRaises(ValueError):
                self.a.model_copy(update=change).resolve(self.first, self.old)
        with self.assertRaises(ValueError):
            self.repair.model_copy(update={"keep_paragraphs": (2,)}).materials(self.sources, self.old)
        with self.assertRaises(ValueError):
            self.a.resolve(self.first, self.old * 2)
        with self.assertRaises(ValueError):
            ContinuityRepair(conflicts=(self.a, self.a), keep_paragraphs=(1,))
        with self.assertRaises(ValueError):
            replace(self.edit, keep_by_scene=(3,)).bind(self.sources, 2)

    def test_final_review_rechecks_grouping_order_and_retracted_claims(self):
        check = self.repair.violations
        self.assertFalse(check("东门三月，南城铜牌。"))
        self.assertTrue(check("南城铜牌，东门三月。"))
        self.assertTrue(check("东门三月，南城铜牌。银条。"))
        self.assertTrue(check("三月" + "甲" * 390 + "东门，南城铜牌。"))
        self.assertFalse(check("三月" + "甲" * 390 + "三月东门，南城铜牌。"))

    def workflow(self, responses):
        grounding = ChapterWorkflowGrounding(
            message="[PLAN]", metadata={"chapter_number": 3, "active_entity_ids": []},
            target_word_count=2200, scene_beats=("原件", "去向"), continuity_sources=self.sources,
        )
        self.manager = SimpleNamespace(execute=AsyncMock(side_effect=responses))
        self.grounding = grounding
        return ChapterWorkflow(
            self.manager, scene_correction=self.edit,
            grounding_service=SimpleNamespace(has_binding=lambda r: True, resolve=lambda r: grounding),
            consistency_service=SimpleNamespace(
                build_constraints=lambda *a, **k: SimpleNamespace(constraints=[]),
                render_constraints=lambda *a, **k: "", check=lambda *a, **k: SimpleNamespace(conflicts=[]),
            ),
        )

    def request(self, **kwargs):
        return ChapterWorkflowRequest(user_id="u", novel_id="n", instruction="校订", provider="deepseek",
                                      auto_rewrite=False, max_revision_rounds=0, **kwargs)

    async def test_missing_anchor_consumes_existing_scene_budget_then_reviews_whole_text(self):
        prose = "".join(chr(0x3400 + i) for i in range(2300))
        wrong = make_result(agent="chapter", content="东门。" + prose[:1100])
        good = make_result(agent="chapter", content="三月东门。" + prose[:1100])
        final = make_result(agent="chapter", content="南城铜牌。" + prose[1100:])
        review = make_result(agent="review", content=review_json(approved=True))
        workflow = self.workflow([wrong, good, final, review])
        result = await workflow.run(self.request(scene_retry_attempts=1))
        self.assertTrue(result.quality_gate_passed, result.quality_gate_reasons)
        self.assertFalse(result.workflow_steps[0].metadata["scene_candidate_committed"])
        self.assertTrue(result.workflow_steps[1].metadata["scene_candidate_committed"])
        contexts = [call.kwargs["context"] for call in self.manager.execute.await_args_list]
        self.assertIn("漏了现场原词 三月", contexts[1].instruction)
        self.assertIn("三月东门。", contexts[2].instruction)
        self.assertIn(result.final_content, contexts[-1].instruction)
        self.assertNotIn("本场校订要求", contexts[-1].instruction)
        self.edit = replace(self.edit, primary=(("overall", 100.0),), committee=(("overall", 100.0),))
        regressed = await self.workflow([good, final, review]).run(self.request())
        self.assertFalse(regressed.quality_gate_passed)
        self.assertEqual(regressed.metadata["termination_reason"], "continuity_edit_quality_regression")
        self.assertTrue(any(reason.startswith("continuity:primary:overall:100->")
                            for reason in regressed.quality_gate_reasons))
        self.assertTrue(any(reason.startswith("continuity:committee:overall:100->")
                            for reason in regressed.quality_gate_reasons))
        failed = await self.workflow([wrong]).run(self.request(scene_retry_attempts=0))
        self.assertFalse(failed.quality_gate_passed)
        self.assertEqual(failed.metadata["termination_reason"], "scene_retry_budget_exhausted")
        self.assertEqual(self.manager.execute.await_count, 1)
        with self.assertRaises(ValueError):
            await self.workflow([]).run(self.request(metadata={"disable_segmented_draft": True}))

    def test_scene_prefix_remains_bounded_and_unrelated_books_keep_the_existing_handoff(self):
        self.workflow([])
        earlier = "不能混入" + "甲" * 300 + "开头已经交出原件" + "乙" * 4600 + "刚才的动作"
        for sources in (self.sources, ()):
            prompt, _ = ChapterWorkflow._segmented_draft_instruction(
                grounding=replace(self.grounding, continuity_sources=sources), segment_index=2,
                previous_segment=earlier,
            )
            self.assertNotIn("不能混入", prompt)
            self.assertIn("刚才的动作", prompt)
            self.assertEqual("开头已经交出原件" in prompt, bool(sources))

    def patch_case(self):
        start, a, b = self.old.splitlines()
        self.old = "\n\n".join((start + "木门上那道深深的印子还在。", a, b, "众人站在岸上等候归来的那一条船。"))
        plan = PatchPlan(ends=(2, 4), passages=(
            Passage(start=2, end=2, aim=1100, objective="交代月份。"),
            Passage(start=3, end=3, aim=1100, objective="交代铜牌。"),
        ))
        self.edit = replace(self.edit, original=self.old, keep_by_scene=(1, 2), patches=plan,
                            repair=self.repair.model_copy(update={"keep_paragraphs": (1, 4)}))
        return plan

    async def test_patch_retries_repeated_opening_without_rewriting_committed_prose(self):
        self.patch_case()
        sentence = "闸板没有抬。"
        a = "三月东门。" + "".join(chr(0x3400 + i) for i in range(1090)) + "。\n\n" + sentence
        b = "南城铜牌。" + "".join(chr(0x5000 + i) for i in range(1100))
        for recover in (True, False):
            replies = [make_result(agent="chapter", content=json.dumps(obj, ensure_ascii=False))
                       for obj in ({"2": a}, {"3": sentence + b}, {"3": b if recover else sentence + b})]
            if recover:
                replies.append(make_result(agent="review", content=review_json(approved=True)))
            result = await self.workflow(replies).run(self.request(scene_retry_attempts=1))
            first, rejected, last = result.workflow_steps[:3]
            self.assertTrue(first.metadata["scene_candidate_committed"])
            self.assertFalse(rejected.metadata["scene_candidate_committed"])
            self.assertIn("repeated_scene_boundary_narration", rejected.metadata["segment_contract_violations"])
            self.assertIn("上场末句已写入正文", self.manager.execute.await_args_list[2].kwargs["context"].instruction)
            self.assertEqual(last.metadata["scene_candidate_committed"], recover)
            self.assertEqual(result.draft.count(sentence), 1)
            self.assertEqual(result.quality_gate_passed, recover)
            if not recover:
                self.assertEqual(result.draft, first.content)
                self.assertEqual(result.metadata["termination_reason"], "scene_retry_budget_exhausted")

    async def test_legacy_edit_is_bound_to_sources_retained_review_and_protected_ledger(self):
        from app.orchestrator.redraft import DECISION_ADAPTER, SourceEditDecision
        from app.workflows.committee import ReviewCommittee
        from app.workflows.continuity_repair import SOURCE_EDIT, source_fingerprint
        from app.workflows.length_edit import reject_unbound_length_resume, result_digest
        from app.workflows.schemas import ChapterWorkflowResult, WorkflowStep
        from app.workflows.async_queue import WorkflowAsyncQueue
        from app.manuscripts.service import ManuscriptService
        from app.manuscripts.storage import ManuscriptConflictError
        import tempfile
        from pathlib import Path

        plan = self.patch_case()
        expiry = datetime.now(timezone.utc) + timedelta(days=1)
        meta = dict(orchestration_id="o", orchestration_revision=10, orchestration_sequence_no=3,
                    max_chapter_attempts=3, production_authorization=dict(
                        production_mode="authorized_auto", authorization_id="a", authorization_revision=1,
                        authorization_expires_at=expiry.isoformat()))
        old_meta = dict(**meta, chapter_number=3, chapter_plan_id="plan", chapter_plan_revision=2,
                        story_arc_id="arc", story_arc_revision=1, novel_plan_revision=1,
                        source_story_bible_revision=1, source_project_revision=1, scene_plan_source_digest="scene",
                        story_state_source_digest="state", accepted_manuscript_revisions=[3, 3], target_word_count=2200)
        current = dict(old_meta, accepted_dependency_sources=[
            dict(chapter_number=s.chapter, revision=s.revision, content_sha256=s.content_hash)
            for s in self.sources])
        request = self.request(chapter_plan_id="plan", chapter_plan_revision=2, metadata=meta, model="deepseek-flash",
                               review_reasoning_effort="none")
        reason = "story_state_obligation:FS-1:foreshadow_payoff_due"
        raw = review_json(approved=True)
        review, _ = ChapterWorkflow._parse_review_salvaging_candidate_facts(raw, chapter_number=3)
        committee = ReviewCommittee.evaluate(review, deterministic_gate_reasons=[reason]).model_dump(mode="json")
        original = ChapterWorkflowResult(
            status="max_revisions_reached", final_content=self.old, quality_gate_reasons=[reason],
            quality_gate_passed=False, metadata=old_meta, quality_scores=review.scores,
            review_report=review, review_history=[review], review_raw=raw, review_raw_history=[raw],
            committee_report=committee, committee_history=[committee], workflow_steps=[WorkflowStep(
                stage="review", success=True, agent="review", provider="deepseek", model=request.model,
                finish_reason="stop", content=raw, metadata={"committee_report": committee})],
        ).model_dump(mode="json")
        parent = dict(run_id="failed", root_run_id="root", user_id="u", novel_id="n",
                      workflow_type="chapter_production", workflow_status="max_revisions_reached",
                      execution_status="resumable", resumable=True, quality_gate_passed=False,
                      request=request.model_dump(mode="json"), result=original, latest_content=self.old)
        decision = SourceEditDecision(
            action=SOURCE_EDIT, decision_id="unique", decided_by="editor", expires_at=expiry,
            authorization_id="a", authorization_revision=1, novel_id="n", user_id="u", orchestration_id="o",
            expected_revision=10, chapter_number=3, chapter_plan_id="plan", chapter_plan_revision=2,
            root_run_id="root", rejected_run_id="failed", rejected_sha256=hashlib.sha256(self.old.encode()).hexdigest(),
            terminal_sha256="1"*64, spent_attempts=3, excerpts=(self.a.rejected_quote, self.b.rejected_quote),
            reason="两处有原文依据的冲突", editorial_direction="只改错处", review_reasoning_effort="none",
            result_sha256=result_digest(original), sources_sha256=source_fingerprint(current),
            repair=self.edit.repair, patches=plan, directions=self.edit.directions,
        )
        proof = decision.model_dump(mode="json")
        self.assertEqual(DECISION_ADAPTER.validate_python(proof), decision)
        request = request.model_copy(update={"metadata": {**meta, "reviewed_redraft": proof}})
        with self.assertRaises(ValueError), tempfile.TemporaryDirectory() as directory:
            WorkflowAsyncQueue(str(Path(directory) / "runs.db")).enqueue(request)
        with self.assertRaises(ValueError):
            reject_unbound_length_resume({"request": request.model_dump(mode="json")})
        for update in ({"auto_rewrite": True}, {"minimum_overall_score": 70}, {"model": "different"}):
            with self.assertRaises(ValueError):
                decision.load(parent, request.model_copy(update=update))
        with self.assertRaises(ValueError):
            decision.check_context(parent, {**current, "scene_plan_source_digest": "other"})
        tampered = deepcopy(parent)
        tampered["result"]["metadata"].update(current)
        with self.assertRaises(ValueError):
            decision.load(tampered, request)
        workflow = self.workflow([])
        with self.assertRaises(ValueError):
            await workflow.run(request)
        decision.check_context(parent, current)
        self.edit = decision.load(parent, request)
        prose = "".join(chr(0x3400 + i) for i in range(2200))
        replies = [make_result(agent="chapter", content=json.dumps(obj, ensure_ascii=False))
                   for obj in ({"2": "三月东门。" + prose[:1100]}, {"3": "南城铜牌。" + prose[1100:]})]
        replies.append(make_result(agent="review", content=raw))
        for reply in replies:
            reply.provider, reply.model = "deepseek", request.model
        workflow = self.workflow(replies)
        self.grounding.metadata.update(current)
        result = await workflow.run(request)
        self.assertTrue(result.quality_gate_passed, result.quality_gate_reasons)
        child = dict(parent_run_id="failed", root_run_id="root", workflow_type="chapter_production",
                     request=request.model_dump(mode="json"), result=result.model_dump(mode="json"),
                     quality_gate_passed=True, latest_content=result.final_content)
        ManuscriptService._verify_source_edit(child, lambda _: parent)
        for key, value in (("parent_run_id", "new"), ("root_run_id", "new"), ("latest_content", "new")):
            with self.assertRaises(ManuscriptConflictError):
                ManuscriptService._verify_source_edit({**child, key: value}, lambda _: parent)
        child["result"]["workflow_steps"][0]["metadata"]["patch_raw"] = "{}"
        with self.assertRaises(ManuscriptConflictError):
            ManuscriptService._verify_source_edit(child, lambda _: parent)

    def test_patch_cannot_cross_locks_split_scenes_or_silently_overwrite_text(self):
        plan = self.patch_case()
        length = ChapterLength.for_plan(2200, auto=True)
        for keep, mapping, ends in (((1, 2, 4), (1, 1, 2), (2, 4)), ((1, 4), (2, 2), (2, 4)),
                                    ((1, 4), (1, 2), (1, 4)), ((1, 4), (1, 2), (2, 3))):
            with self.assertRaises(ValueError):
                plan.model_copy(update={"ends": ends}).bind(self.old, keep, mapping, length, 2)
        patch = plan.bind(self.old, (1, 4), (1, 2), length, 2)
        for raw in ('{"2":"甲","2":"乙"}', '{"1":"甲","2":"乙"}', '{}', '{"2":"“没完"}',
                    '{"2":true}', '{"2":"# 批注"}', '{"2":"众人站在岸上等候归来的那一条船。"}'):
            with self.assertRaises(ValueError):
                patch.apply(1, raw)
        with self.assertRaises(ValueError):
            patch.check_size(1, "甲" * 2180)
        with self.assertRaises(ValueError):
            patch.check_size(2, "甲" * 2199)

    def test_patch_context_is_verified_scene_specific_and_enforces_the_exact_output_keys(self):
        plan = self.patch_case()
        ref = SceneReference(scene=2, chapter=1, revision=3, sha256=self.first.content_hash, paragraphs=(2,))
        restricted = plan.passages[1].model_copy(update={"excluded": ("已销毁",)})
        plan = plan.model_copy(update={"references": (ref,), "passages": (plan.passages[0], restricted)})
        first, second = replace(self.edit, patches=plan).bind(self.sources, 2)
        self.assertIn("原件留在东门", second)
        self.assertNotIn("甲在三月", second)
        self.assertNotIn("南城", first)
        for update in ({"paragraphs": (0,)}, {"paragraphs": (3,)}, {"scene": 3}, {"revision": 1},
                       {"sha256": "0"*64}, {"chapter": 4}):
            with self.assertRaises(ValueError):
                plan.model_copy(update={"references": (ref.model_copy(update=update),)}).context(self.sources)
        patch = plan.bind(self.old, (1, 4), (1, 2), ChapterLength.for_plan(2200, auto=True), 2)
        self.assertTrue(patch.instruction(2, 1200).endswith('{"3": ""}'))
        with self.assertRaisesRegex(ValueError, "精确为 3"):
            patch.apply(2, '{"2":"南城铜牌。"}')
        with self.assertRaisesRegex(ValueError, "禁止"):
            patch.apply(2, '{"3":"南城铜牌已销毁。"}')

    async def test_patch_replays_raw_responses_and_rejects_changes_to_protected_prose(self):
        plan = self.patch_case()
        prose = "".join(chr(0x3400 + i) for i in range(2200))
        a, b = "三月东门。" + prose[:1100], "南城铜牌。" + prose[1100:]
        replies = [make_result(agent="chapter", content=json.dumps(obj, ensure_ascii=False))
                   for obj in ({"1": "改首段。"}, {"2": a}, {"3": b})]
        workflow = self.workflow([*replies, make_result(agent="review", content=review_json(approved=True))])
        result = await workflow.run(self.request(scene_retry_attempts=1))
        first, _, _, last = self.old.split("\n\n")
        self.assertTrue(result.quality_gate_passed, result.quality_gate_reasons)
        self.assertEqual(result.final_content, "\n\n".join((first, a, b, last)))
        self.assertEqual(len(result.workflow_steps), 4)
        patch = plan.bind(self.old, (1, 4), (1, 2), ChapterLength.for_plan(2200, auto=True), 2)
        patch.replay(result.workflow_steps, result.final_content)
        self.assertEqual(self.edit.verify_patch_result(patch, result), [])
        with self.assertRaises(ValueError):
            self.edit.verify_patch_result(patch, result.model_copy(update={"review_raw_history": []}))
        with self.assertRaises(ValueError):
            patch.replay(result.workflow_steps, result.final_content[1:])
        result.workflow_steps[1].metadata["patch_raw"] = '{"2":"不同的文字"}'
        with self.assertRaises(ValueError):
            patch.replay(result.workflow_steps, result.final_content)

    async def test_proof_replays_mixed_dialogue_slots_with_original_quote_boundaries(self):
        quote = "“原件呢？”她问，“几时交的？”"
        issue = ProofIssue(start=2, quote=quote, finding="让当事人追问交割时点。")
        self.assertEqual(issue.dialogue_slots(), ("原件呢？", "她问，", "几时交的？"))
        slots = ["原件还在吗？", "她指着册子问，", "哪一天交的？"]
        for invalid in ([], slots[:2], [*slots, "多写一句"], ["谁？", None, "谁？"],
                        ["谁？", "", "谁？"], ["“谁？”", "她问，", "谁？"], ["谁？", "她\n问，", "谁？"]):
            with self.assertRaises(ValueError):
                issue.assemble_dialogue(invalid)
        plan = self.patch_case().model_copy(update={"proof_issues": (issue,)})
        self.edit = replace(self.edit, patches=plan)
        prose = "".join(chr(0x3400 + i) for i in range(2200))
        replies = [make_result(agent="chapter", content=json.dumps(obj, ensure_ascii=False))
                   for obj in ({"2": quote + "\n\n三月东门。" + prose[:1100]}, {"3": "南城铜牌。" + prose[1100:]})]
        replies.extend([make_result(agent="rewrite", content=json.dumps({"2": slots}, ensure_ascii=False)),
                        make_result(agent="review", content=review_json(approved=True))])
        result = await self.workflow(replies).run(self.request())
        self.assertTrue(result.quality_gate_passed, result.quality_gate_reasons)
        prompt = self.manager.execute.await_args_list[2].kwargs["context"].instruction
        self.assertIn('"2": ["", "", ""]', prompt)
        self.assertIn("叙述与说话人", prompt)
        self.assertEqual(result.final_content, result.draft.replace(quote, "“原件还在吗？”她指着册子问，“哪一天交的？”"))
        patch = plan.bind(self.old, (1, 4), (1, 2), ChapterLength.for_plan(2200, auto=True), 2)
        self.assertEqual(self.edit.verify_patch_result(patch, result), [])

    async def test_proof_only_changes_generated_paragraphs_then_rechecks_the_full_scene(self):
        issue = ProofIssue(start=2, quote="三月东门。", finding="交代原件的去向。")
        plan = self.patch_case().model_copy(update={"proof_issues": (issue,)})
        plan = plan.model_copy(update={"passages": (
            plan.passages[0].model_copy(update={"excluded": ("交付副本",)}),
            plan.passages[1].model_copy(update={"excluded": ("只限后场的词",)}),
        )})
        self.edit = replace(self.edit, patches=plan)
        prose = "".join(chr(0x3400 + i) for i in range(2200))
        a, b = "三月东门。\n\n" + prose[:1100], "南城铜牌。" + prose[1100:]
        replies = [make_result(agent="chapter", content=json.dumps(obj, ensure_ascii=False))
                   for obj in ({"2": a}, {"3": b})]
        first, _, _, last = self.old.split("\n\n")
        good = "三月，原件在东门。"
        valid = {"2": good}
        for replacement in ({"1": "新门"}, {"4": ""}, {"2": "五月"}, {"2": ["三月", good]},
                            {"2": "三月在东门交付副本。"},
                            {"2": "三月\n又起一段。"}, {"2": "甲" * 181}, {"2": "三月东门。"}, valid):
            workflow = self.workflow([
                *replies, make_result(agent="rewrite", content=json.dumps(replacement, ensure_ascii=False)),
                make_result(agent="review", content=review_json(approved=True)),
            ])
            result = await workflow.run(self.request())
            self.assertEqual(result.draft, "\n\n".join((first, a, b, last)))
            if replacement == valid:
                self.assertTrue(result.quality_gate_passed, result.metadata)
                prompt = self.manager.execute.await_args_list[2].kwargs["context"].instruction
                self.assertNotIn("三月东门。", prompt)
                self.assertIn("〔空2〕", prompt)
                self.assertIn("交付副本", prompt)
                self.assertNotIn("只限后场的词", prompt)
                self.assertEqual(result.final_content, result.draft.replace("三月东门。", good))
                self.assertEqual(result.revision_rounds, 1)
                self.assertIn(result.final_content, self.manager.execute.await_args_list[-1].kwargs["context"].instruction)
                patch = plan.bind(self.old, (1, 4), (1, 2), ChapterLength.for_plan(2200, auto=True), 2)
                self.assertEqual(self.edit.verify_patch_result(patch, result), [])
                for issues in ((issue, issue), (issue.model_copy(update={"quote": "旧稿没有此句"}),)):
                    unsafe = replace(patch, plan=plan.model_copy(update={"proof_issues": issues}))
                    with self.assertRaises(ValueError):
                        unsafe.proof_instruction(result.workflow_steps, result.draft)
                result.workflow_steps[2].metadata["proof_raw"] = "{}"
                with self.assertRaises(ValueError):
                    self.edit.verify_patch_result(patch, result)
            else:
                self.assertFalse(result.quality_gate_passed)
                self.assertEqual(result.metadata["termination_reason"], "continuity_proof_failed")
                self.assertEqual(self.manager.execute.await_count, 3)
