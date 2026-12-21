from __future__ import annotations

import json
import unittest

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from app.workflows.chapter_workflow import (
    ChapterWorkflow,
    ReviewOutputParseError,
)
from app.workflows.grounding import (
    ChapterWorkflowGrounding,
)
from app.workflows.quality import (
    build_revision_diff,
)
from app.workflows.schemas import (
    ChapterWorkflowRequest,
    TrackedIssue,
)
from app.scene_engine import SceneContract
from app.prose_contract import prose_naturalness_contract


def make_result(
    *,
    agent: str,
    content: str,
    success: bool = True,
    finish_reason: str = "stop",
    prompt_tokens: int = 10,
    completion_tokens: int = 20,
    latency_ms: float = 5.0,
):
    return SimpleNamespace(
        agent=agent,
        success=success,
        content=content,
        provider="test",
        model="test-model",
        finish_reason=finish_reason,
        usage=SimpleNamespace(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=(
                prompt_tokens
                + completion_tokens
            ),
        ),
        latency_ms=latency_ms,
        metadata={
            "test": True
        },
    )


def issue_payload(
    *,
    severity: str = "major",
    issue_id: str = "",
    category: str = "continuity",
    issue: str = "A conflict exists.",
    evidence: str = "Known memory.",
    impact: str = "Breaks continuity.",
    recommendation: str = (
        "Revise the conflict."
    ),
) -> dict:

    return {
        "issue_id": issue_id,
        "severity": severity,
        "category": category,
        "issue": issue,
        "evidence": evidence,
        "impact": impact,
        "recommendation": recommendation,
    }


def score_payload(
    score: float,
) -> dict:

    return {
        "continuity": score,
        "character_consistency": score,
        "world_consistency": score,
        "plot_logic": score,
        "prose_quality": score,
        "pacing": score,
        "overall": score,
    }


def review_json(
    *,
    approved: bool,
    issues: list[dict] | None = None,
    score: float | None = None,
    include_scores: bool = True,
) -> str:

    if issues is None:
        issues = []

    if score is None:
        score = (
            90.0
            if approved
            else 60.0
        )

    payload = {
        "approved": approved,
        "summary": (
            "Approved."
            if approved
            else "Revision required."
        ),
        "issues": issues,
    }

    if include_scores:
        payload["scores"] = (
            score_payload(
                score
            )
        )

    return json.dumps(
        payload
    )


class ChapterWorkflowTests(
    unittest.IsolatedAsyncioTestCase
):

    def _request(
        self,
        **updates,
    ) -> ChapterWorkflowRequest:

        payload = {
            "user_id": "user001",
            "novel_id": "novel001",
            "instruction": (
                "Write a complete chapter."
            ),
        }

        payload.update(
            updates
        )

        return ChapterWorkflowRequest(
            **payload
        )

    @staticmethod
    def _grounded_workflow(
        manager,
        *,
        target_word_count: int,
        accepted: tuple[tuple[int, str], ...] = (),
        closing_state: str = "",
        scene_beats: tuple[str, ...] = (),
        segment_messages: tuple[str, ...] = (),
        segment_contracts: tuple[dict, ...] = (),
    ) -> ChapterWorkflow:
        grounding = ChapterWorkflowGrounding(
            message="[PLAN]",
            metadata={
                "chapter_number": 2,
                "active_entity_ids": [],
                "planning_freshness_validated": True,
            },
            target_word_count=target_word_count,
            closing_state=closing_state,
            scene_beats=scene_beats,
            segment_messages=segment_messages,
            segment_contracts=segment_contracts,
            accepted_manuscript_continuity=accepted,
        )
        grounding_service = SimpleNamespace(
            has_binding=lambda request: True,
            resolve=lambda request: grounding,
        )
        consistency_service = SimpleNamespace(
            build_constraints=lambda *args, **kwargs: SimpleNamespace(
                constraints=[]
            ),
            render_constraints=lambda *args, **kwargs: "",
            check=lambda *args, **kwargs: SimpleNamespace(conflicts=[]),
        )
        return ChapterWorkflow(
            manager,
            grounding_service=grounding_service,
            consistency_service=consistency_service,
        )

    def test_review_max_tokens_defaults_to_3600(self) -> None:
        request = self._request()
        self.assertEqual(request.review_max_tokens, 3600)

    async def test_truncated_prose_cannot_be_graded_even_on_transport_success(self):
        for stage, text in (("draft", ""), ("draft", "未完"), ("rewrite", "修改到一半")):
            with self.subTest(stage=stage, text=text):
                calls = []
                if stage == "rewrite":
                    calls += [make_result(agent="chapter", content="原稿"),
                              make_result(agent="review", content=review_json(approved=False))]
                truncated = make_result(agent=stage, content=text, finish_reason="length",
                                        completion_tokens=12000)
                truncated.metadata["thinking_enabled"] = True
                calls.append(truncated)
                manager = SimpleNamespace(execute=AsyncMock(side_effect=calls))
                result = await ChapterWorkflow(manager).run(self._request(provider="deepseek"))
                self.assertFalse(result.quality_gate_passed)
                self.assertEqual(manager.execute.await_count, len(calls))
                self.assertEqual(result.metadata["termination_reason"], f"{stage}_token_limit_reached")
                self.assertIn("completion_tokens=12000", result.metadata["error"])
                self.assertIn("thinking_enabled=True", result.metadata["error"])
                self.assertEqual(result.workflow_steps[-1].content, text)
                self.assertFalse(result.workflow_steps[-1].success)
                if stage == "rewrite":
                    self.assertEqual(result.final_content, "原稿")

    def test_book_revision_source_is_a_replacement_baseline_for_all_agents(self) -> None:
        for source in ("本章旧版，只读字段仍待核。", ""):
            grounding = ChapterWorkflowGrounding(
                message="[PLAN]", metadata={"chapter_number": 2},
                book_revision_source_content=source,
                accepted_manuscript_continuity=((1, "前章已提交申请。"),),
            )
            for stage in ("draft", "review", "rewrite", "critic"):
                with self.subTest(source=bool(source), stage=stage):
                    context = ChapterWorkflow._context(
                        self._request(), grounding=grounding,
                        instruction="当前候选", stage=stage, round_index=1,
                        reasoning_effort="none", temperature=0, max_tokens=1000,
                    )
                    self.assertEqual(
                        context.response_format,
                        "json_object" if stage in {"review", "critic"} else None,
                    )
                    baseline = [m for m in context.messages if m.metadata.get("source")
                                == "book_revision_accepted_manuscript"]
                    self.assertEqual(len(baseline), int(bool(source)))
                    if source:
                        self.assertIn("same chapter", baseline[0].content)
                        self.assertIn("not two consecutive events", baseline[0].content)
                        self.assertIn("within the current candidate", baseline[0].content)
                        self.assertIn("other chapters", baseline[0].content)
                        self.assertIn("Do not invent", baseline[0].content)
                        if stage in {"review", "critic"}:
                            self.assertIn("exact quote from the current candidate", baseline[0].content)
                            self.assertNotIn("output a complete replacement", baseline[0].content)
                        elif stage == "rewrite":
                            self.assertIn("Edit the current DRAFT_BEGIN", baseline[0].content)
                    handoff = next(m for m in context.messages if m.metadata.get("source")
                                   == "accepted_manuscript_handoff")
                    self.assertIn("前章已提交申请。", handoff.content)

    def test_compact_revision_budget_uses_current_content_without_contaminating_reviews(self):
        from app.workflows.paragraph_revision import LengthQualityFloor

        metadata = {
            "book_revision_compact_output_contract": True,
            "chapter_boundary_contract": {
                "minimum_non_whitespace_characters": 4000,
                "maximum_non_whitespace_characters": 4800,
            },
        }
        request = self._request(metadata=metadata)
        grounding = ChapterWorkflowGrounding(
            message="plan", metadata=metadata, target_word_count=4000,
            book_revision_source_content="原句" + "甲\n " * 6167,
            book_revision_source_excerpts=(("THREAD-1", "原句"),),
            book_length_floor=LengthQualityFloor({}, {}, frozenset({"原句", "原句甲", "甲\n 甲"})),
        )
        initial = ChapterWorkflow._draft_instruction("修订", grounding)
        self.assertIn("editing_aim=4200", initial)
        self.assertIn("planned_net_cut=1969", initial)
        self.assertIn("minimum_net_cut=1369", initial)
        for stage in ("draft", "rewrite", "review", "critic"):
            context = ChapterWorkflow._context(
                request, grounding=grounding, instruction="候选", stage=stage, round_index=1,
                reasoning_effort="none", temperature=0, max_tokens=1000,
            )
            sources = {m.metadata.get("source") for m in context.messages}
            for source in ("book_revision_source_excerpts", "book_revision_compact_output",
                           "book_revision_preserved_quotes"):
                self.assertEqual(source in sources, stage in {"draft", "rewrite"})
            if stage in {"draft", "rewrite"}:
                message = next(m for m in context.messages if m.metadata.get("source")
                               == "book_revision_preserved_quotes")
                self.assertEqual(json.loads(message.content.splitlines()[-1]), ["原句甲", "甲\n 甲"])
        review = ChapterWorkflow._parse_review(review_json(approved=True, score=90))
        for size, cut in ((4859, 659), (4712, 512), (4100, 0), (3800, None)):
            prompt = ChapterWorkflow._rewrite_instruction(
                "乙 " * size, review, [], 1, request, target_word_count=4000,
            )
            if cut is None:
                self.assertNotIn("REVISION_LENGTH_BUDGET", prompt)
            else:
                self.assertIn(f"planned_net_cut={cut}\n", prompt)
                self.assertIn(f"minimum_net_cut={max(0, size-4800)}\n", prompt)
                self.assertNotIn("Reach the target with new consequential prose", prompt)

    def test_short_auto_revision_uses_the_current_net_gap_and_respects_the_ceiling(self):
        metadata = {"production_authorization": {"production_mode": "authorized_auto"}}
        review = ChapterWorkflow._parse_review(review_json(approved=True, score=89))

        def prompt(size, **extra):
            return ChapterWorkflow._rewrite_instruction(
                "乙 \n" * size, review, [], 2, self._request(metadata={**metadata, **extra}),
                target_word_count=4000,
            )

        for size in (3094, 3353, 3805):
            with self.subTest(size=size):
                text = prompt(size)
                self.assertIn(f"source_non_whitespace_characters={size}\n", text)
                self.assertIn(f"minimum_net_growth={4000 - size}\n", text)
                self.assertIn(f"planned_net_growth={4250 - size}\n", text)
                self.assertIn("editing_aim=4250\n", text)
                self.assertIn("hard_maximum=4800\n", text)
                self.assertIn("收束前", text)
                self.assertNotIn("planned_net_cut=", text)
        tight = prompt(3805, chapter_boundary_contract={"maximum_non_whitespace_characters": 4050})
        self.assertIn("editing_aim=4025\n", tight)
        self.assertIn("hard_maximum=4050\n", tight)
        for text in (prompt(0), prompt(4000), prompt(4801),
                     prompt(3805, book_revision_compact_output_contract=True)):
            self.assertNotIn("minimum_net_growth=", text)

    def test_in_range_auto_revision_reports_room_for_cuts_without_demanding_padding(self):
        review = ChapterWorkflow._parse_review(review_json(approved=False, score=78))
        auto = {"production_authorization": {"production_mode": "authorized_auto"}}

        def prompt(size, metadata=auto, **kwargs):
            return ChapterWorkflow._rewrite_instruction(
                "乙 \n" * size, review, [], 1, self._request(metadata=metadata),
                target_word_count=4000, **kwargs,
            )

        for size in (4000, 4002, 4102, 4255, 4800):
            with self.subTest(size=size):
                text = prompt(size)
                self.assertIn(f"source_non_whitespace_characters={size}\n", text)
                self.assertIn(f"maximum_net_cut={size - 4000}\n", text)
                self.assertIn("hard_maximum=4800\n", text)
                self.assertIn("可修改范围内", text)
                self.assertIn("收束前", text)
                self.assertNotIn("planned_net_cut=", text)
                self.assertNotIn("minimum_net_growth=", text)
                self.assertNotIn("Reach the target with new consequential prose", text)
        boundary = {"chapter_boundary_contract": {
            "minimum_non_whitespace_characters": 4100, "maximum_non_whitespace_characters": 4200,
        }}
        tight = prompt(4102, {**auto, **boundary})
        self.assertIn("maximum_net_cut=2\n", tight)
        self.assertIn("hard_maximum=4200\n", tight)
        for text in (prompt(3999), prompt(4801), prompt(4102, boundary),
                     prompt(4102, {**auto, "book_revision_compact_output_contract": True}),
                     prompt(4102, cross_chapter_repetition={"excerpt": "重复"})):
            self.assertNotIn("maximum_net_cut=", text)

    async def test_length_only_auto_edit_stays_inside_the_existing_rewrite_budget(self):
        lines = ["".join(chr(0x5400 + n*50 + i) for i in range(50)) for n in range(8)]
        source = "\n".join(lines)
        metadata = {"production_authorization": {"production_mode": "authorized_auto"}}
        for enabled, rounds in ((False, 0), (True, 0), (True, 1)):
            with self.subTest(enabled=enabled, rounds=rounds):
                manager = SimpleNamespace(execute=AsyncMock(side_effect=[
                    make_result(agent="chapter", content=source),
                    make_result(agent="review", content=review_json(approved=True)),
                    make_result(agent="rewrite", content=json.dumps({"2": lines[1][:29]})),
                    make_result(agent="review", content=review_json(approved=True)),
                ]))
                workflow = self._grounded_workflow(manager, target_word_count=280)
                result = await workflow.run(self._request(
                    chapter_plan_id="p", chapter_plan_revision=1, metadata=metadata,
                    auto_rewrite=enabled, max_revision_rounds=rounds, rewrite_reasoning_effort="low",
                ))
                self.assertEqual(result.quality_gate_passed, bool(rounds))
                self.assertEqual(manager.execute.await_count, 2 + 2*rounds)
                if rounds:
                    context = manager.execute.await_args_list[2].kwargs["context"]
                    self.assertEqual(context.response_format, "json_object")
                    self.assertEqual(context.reasoning_effort, "none")
                    self.assertEqual(result.final_content.splitlines(), [lines[0], lines[1][:29], *lines[2:]])
                else:
                    self.assertEqual(result.final_content, source)
                    self.assertIn("chapter_boundary:content_length_above_boundary:400:380",
                                  result.quality_gate_reasons)

    async def test_paragraph_selection_spends_one_round_and_rechecks_the_actual_prose(self):
        from dataclasses import replace
        lines = ["".join(chr(0x5200 + n*50 + i) for i in range(50)) for n in range(8)]
        source = "\n\n".join(lines)
        edits = {"2": lines[1][:25], "3": lines[2][:25], "6": lines[5][:30]}
        revised = "\n\n".join(edits.get(str(n), line) for n, line in enumerate(lines, 1))
        metadata = {
            "book_revision_compact_output_contract": True,
            "chapter_boundary_contract": {
                "minimum_non_whitespace_characters": 280,
                "maximum_non_whitespace_characters": 330,
                "required_terms": [lines[4][:8]],
            },
        }
        request = self._request(chapter_plan_id="p", chapter_plan_revision=1,
                                max_revision_rounds=1, metadata=metadata)
        for raw, approved in (
            (json.dumps({"5": lines[4][:25], **edits, "7": "低于下限"}), True),
            (json.dumps(edits), False),
            ('{"1":"不可动","8":"不可动","5":"不可动"}', None),
            ('{"2":"重复","3":"段落","2":"段号"}', None),
            ('{"2":false}', None),
            ('{"300":"越界"}', None),
            ('{"2":""}', None),
            ('{"2":"禁止\\n拆分"}', None),
        ):
            with self.subTest(raw=raw, approved=approved):
                manager = SimpleNamespace(execute=AsyncMock(side_effect=[
                    make_result(agent="chapter", content=source),
                    make_result(agent="review", content=review_json(approved=True)),
                    make_result(agent="rewrite", content=raw),
                    make_result(agent="review", content=review_json(approved=bool(approved))),
                ]))
                workflow = self._grounded_workflow(manager, target_word_count=280)
                base = workflow._grounding_service.resolve(request)
                workflow._grounding_service.resolve = lambda _: replace(
                    base, metadata={**base.metadata, **metadata}, book_revision_source_content=source,
                )
                result = await workflow.run(request)
                context = manager.execute.await_args_list[2].kwargs["context"]
                self.assertEqual(context.response_format, "json_object")
                self.assertNotIn(lines[4], context.instruction)
                self.assertIn("[2|50字|目标", context.instruction)
                self.assertNotIn("ACCEPTED_SOURCE_BEGIN", "".join(m.content for m in context.messages))
                step = next(s for s in result.workflow_steps if s.stage == "rewrite")
                self.assertEqual(step.metadata["raw_selection"], raw)
                self.assertEqual(result.quality_gate_passed, bool(approved))
                if approved is None:
                    self.assertEqual(manager.execute.await_count, 3)
                    self.assertEqual(result.final_content, source)
                    self.assertEqual(result.metadata["termination_reason"], "invalid_paragraph_selection")
                else:
                    self.assertEqual(manager.execute.await_count, 4)
                    self.assertEqual(step.content, revised)
                    self.assertEqual(step.metadata["revised_paragraphs"], [2, 3, 6])
                    self.assertEqual(result.revision_rounds, 1)
                    self.assertIn(revised, manager.execute.await_args_list[3].kwargs["context"].instruction)

    async def test_compact_book_revision_repairs_length_by_replacement_not_append(self) -> None:
        draft = "".join(chr(0x5300 + i) for i in range(100))
        replacement = "".join(chr(0x5500 + i) for i in range(260))
        for contract in (
            {"book_revision_compact_output_contract": True},
            {"book_revision_terminal_contract": "在身份待核处结束。"},
            {},
        ):
            with self.subTest(contract=contract):
                manager = SimpleNamespace(execute=AsyncMock(side_effect=[
                    make_result(agent="chapter", content=draft),
                    make_result(agent="review", content=review_json(approved=True, score=95)),
                    make_result(agent="rewrite", content=replacement),
                    make_result(agent="review", content=review_json(approved=True, score=95)),
                ]))
                result = await self._grounded_workflow(
                    manager, target_word_count=250, closing_state="" if contract else "尚未递交申请",
                ).run(
                    self._request(chapter_plan_id="chapter-plan-2", chapter_plan_revision=1,
                                  max_revision_rounds=1, metadata=contract)
                )
                self.assertTrue(result.quality_gate_passed)
                self.assertEqual(result.final_content, replacement)
                self.assertNotIn("target_additional_non_whitespace_characters=",
                                 manager.execute.await_args_list[2].kwargs["context"].instruction)
                self.assertFalse(any(s.metadata.get("rewrite_mode") in
                                     {"continuation_expansion", "stagnation_recovery_continuation"}
                                     for s in result.workflow_steps))

    def test_reviewer_does_not_receive_stale_quotes_from_an_earlier_revision(self):
        issue = TrackedIssue(
            issue_id="ISSUE-001", category="continuity", severity="major", status="open",
            first_seen_round=1, last_seen_round=1, issue="旧稿说她已出发",
            evidence="她大步走远。", impact="提前行动", recommendation="把这句删掉",
        )
        text = ChapterWorkflow._review_instruction("她留在原地。", 2, [issue], self._request(), 8)
        self.assertIn("ISSUE-001", text)
        self.assertIn("continuity", text)
        self.assertNotIn("她大步走远", text)
        self.assertNotIn("旧稿说她已出发", text)
        self.assertIn("她留在原地。", text)
        self.assertEqual(issue.evidence, "她大步走远。")

    def test_review_and_rewrite_bind_payoff_to_promise_without_forcing_early_targets(self):
        request = self._request()
        review = ChapterWorkflow._parse_review(review_json(approved=True))
        due = {
            "issue_type": "foreshadow_payoff_due", "registry_id": "FS-3",
            "current_chapter_actionable": True, "proposal_required": True,
            "planned_target": "认出失主，不揭晓去向",
        }
        obligations = (due, {**due, "registry_id": "FS-4", "planned_target": "后章去向",
                             "proposal_required": False})
        for prompt in (
            ChapterWorkflow._review_instruction("正文", 1, [], request, 3,
                                                story_state_obligations=obligations),
            ChapterWorkflow._rewrite_instruction("正文", review, [], 1, request,
                                                 story_state_obligations=obligations),
        ):
            self.assertIn("认出失主，不揭晓去向", prompt)
            self.assertNotIn("后章去向", prompt)

    def test_thread_prompts_distinguish_entry_from_deadlines_in_all_stages(self):
        request = self._request()
        review = ChapterWorkflow._parse_review(review_json(approved=True))
        intro = dict(issue_type="thread_introduction_due", registry_id="THREAD-A",
                     planned_target="两人最终同意合奏", proposal_required=True)
        end = dict(intro, issue_type="thread_resolution_due", registry_id="THREAD-B")
        obligations = (intro, end, dict(end, registry_id="THREAD-C", proposal_required=False),
                       dict(intro, registry_id="THREAD-D", current_chapter_actionable=False))
        ctx = ChapterWorkflow._context(
            request, grounding=ChapterWorkflowGrounding(
                message="[PLAN]", metadata={}, story_state_obligations=obligations,
            ), instruction="写作", stage="draft", round_index=1,
            reasoning_effort="none", temperature=0, max_tokens=1000,
        )
        for prompt in (
            next(m.content for m in ctx.messages if m.metadata.get("source") == "thread_stage"),
            ChapterWorkflow._review_instruction("正文", 1, [], request, 1,
                                                story_state_obligations=obligations),
            ChapterWorkflow._rewrite_instruction("正文", review, [], 1, request,
                                                 story_state_obligations=obligations),
        ):
            self.assertIn("本章引入（THREAD-A）", prompt)
            self.assertIn("章纲留给后章", prompt)
            self.assertIn("本章收束（THREAD-B）", prompt)
            self.assertIn("本章仍然生效的具体结果", prompt)
            self.assertIn("不能让已经离场的人无故返回", prompt)
            self.assertIn("不得用前章引文替代本章证据", prompt)
            self.assertNotIn("THREAD-C", prompt)
            self.assertNotIn("THREAD-D", prompt)
        same = ChapterWorkflow._thread_tasks((intro, dict(end, registry_id="THREAD-A")))
        self.assertNotIn("本章引入", same)
        self.assertIn("本章收束（THREAD-A）", same)
        question = dict(end, issue_type="question_resolution_due", registry_id="NQ-1")
        self.assertIn("NQ-1", ChapterWorkflow._thread_tasks([question]))
        self.assertNotIn("NQ-1", ChapterWorkflow._thread_tasks([dict(question, proposal_required=False)]))
        prompt = ChapterWorkflow._review_instruction("那声“喂”落下了。", 1, [], request, 1)
        self.assertIn("不要给引文另加外层引号", prompt)
        report = review_json(approved=False, issues=[{
            "category": "prose", "severity": "major", "issue": "重复",
            "evidence": "“那声‘喂’落下了。”", "impact": "重复", "recommendation": "删除重复",
        }])
        audit = ChapterWorkflow._review_evidence_audit(
            ChapterWorkflow._parse_review(report), "那声“喂”落下了。",
        )
        self.assertEqual(audit["gate_reasons"], ["review_evidence_not_in_current_content:0"])

    def test_open_resolution_window_invites_current_proof_without_creating_a_deadline(self):
        item = dict(registry_id="THREAD-GUEST", issue_type="thread_resolution_due",
                    due_chapter_start=18, due_chapter_end=20, current_chapter_actionable=True,
                    planned_target="交还票据并确认事情办完", proposal_required=False)
        optional = (item, dict(item, registry_id="NQ-SIDE", issue_type="question_resolution_due"))

        def prompt(chapter, items):
            return ChapterWorkflow._review_instruction(
                "她把票据交回窗口，拿走了结清收条。", 1, [], self._request(), chapter,
                story_state_obligations=items,
            )

        for chapter in (18, 19):
            text = prompt(chapter, optional)
            self.assertIn("OPEN_RESOLUTION_WINDOWS", text)
            rows = json.loads(text.split("OPEN_RESOLUTION_WINDOWS\n", 1)[1].splitlines()[0])
            self.assertEqual(rows, [
                {"registry_id": "THREAD-GUEST", "array": "thread_changes", "planned_target": item["planned_target"]},
                {"registry_id": "NQ-SIDE", "array": "question_changes", "planned_target": item["planned_target"]},
            ])
            self.assertIn("foreshadow_changes 和 world_changes 不会自动完成人物线", text)
            self.assertIn("没有兑现不扣分", text)
            self.assertNotIn("CURRENT_REQUIRED_REGISTRY_TARGETS\n", text)
            self.assertFalse(ChapterWorkflow._missing_story_state_obligation_ids(None, optional))
        for n, items in ((17, optional), (20, optional), (21, optional), (None, optional),
                         (19, [dict(item, current_chapter_actionable=False)]),
                         (19, [dict(item, issue_type="foreshadow_payoff_due")]),
                         (20, [dict(item, proposal_required=True)])):
            self.assertNotIn("OPEN_RESOLUTION_WINDOWS", prompt(n, items))

    def test_optional_resolution_targets_stay_separate_from_required_clue(self):
        shared = dict(due_chapter_start=18, due_chapter_end=20, current_chapter_actionable=True,
                      issue_type="thread_resolution_due", proposal_required=False)
        items = [
            dict(shared, registry_id="THREAD-LONG", planned_target="一段前提" * 800 + "还须完成最后交接"),
            dict(shared, registry_id="THREAD-READER", planned_target="本人归还旧书并完成注销"),
            dict(shared, registry_id="FS-RETURN", issue_type="foreshadow_payoff_due",
                 planned_target="柜台收到书", due_chapter_end=19, proposal_required=True),
        ]
        prompt = ChapterWorkflow._review_instruction(
            "柜台收了书。她还在等注销回执。", 0, [], self._request(), 19, story_state_obligations=items,
        )
        optional = json.loads(prompt.split("OPEN_RESOLUTION_WINDOWS\n", 1)[1].splitlines()[0])
        self.assertEqual([row["registry_id"] for row in optional], ["THREAD-LONG", "THREAD-READER"])
        self.assertNotIn("planned_target", optional[0])
        self.assertEqual(optional[1]["planned_target"], "本人归还旧书并完成注销")
        required = prompt.split("CURRENT_REQUIRED_REGISTRY_TARGETS\n")[1].split(
            "CURRENT_REQUIRED_REGISTRY_TARGETS_END", 1,
        )[0]
        self.assertIn("FS-RETURN", required)
        self.assertNotIn("THREAD-READER", required)
        self.assertIn("只完成部分条件不能报 resolved", prompt)
        self.assertLess(prompt.index("OPEN_RESOLUTION_WINDOWS"), prompt.rindex("CHAPTER_BEGIN"))
        self.assertEqual(ChapterWorkflow._missing_story_state_obligation_ids(None, items), ["FS-RETURN"])

    def test_naturalness_guidance_covers_production_paths_without_relaxing_contracts(self) -> None:
        grounding = ChapterWorkflowGrounding(
            message="[PLAN]",
            metadata={},
            target_word_count=1200,
            scene_beats=("在库房观察审计记录后停下", "仅确认资产条目"),
        )
        request = self._request(instruction="保持冷峻文风，只读核对。")
        review = ChapterWorkflow._parse_review(review_json(approved=True))
        prompts = (
            ChapterWorkflow._draft_instruction(request.instruction, None),
            ChapterWorkflow._draft_instruction(request.instruction, grounding),
            ChapterWorkflow._segmented_draft_instruction(
                grounding=grounding, segment_index=1, previous_segment="",
                author_instruction=request.instruction,
            )[0],
            ChapterWorkflow._segmented_continuation_instruction(
                grounding=grounding, segment_index=1, segment_content="已有观察",
                segment_target=600, continuation_call=1,
            ),
            ChapterWorkflow._continuation_expansion_instruction(
                "已有观察", target_word_count=1200, continuation_call=1,
                maximum_continuation_calls=3,
            )[0],
            ChapterWorkflow._rewrite_instruction("待修正文", review, [], 1, request),
        )
        for prompt in prompts:
            with self.subTest(prompt=prompt[:40]):
                self.assertIn(prose_naturalness_contract(), prompt)
                self.assertIn("CAUSAL_BRIDGE_CONTRACT", prompt)
                self.assertIn("地点改变时，交代角色为何去、如何得知目的地", prompt)
                self.assertIn("条件性怀疑在获得新证据前仍必须保持为怀疑", prompt)
                self.assertIn("盘问、指控和回应的前提必须先由当前正文", prompt)
                self.assertIn("推理结论要逐步连接到可观察证据", prompt)
                self.assertIn("主观意图判断要和可观察动作分开措辞", prompt)
                self.assertIn("不为修辞强行拼接", prompt)
                self.assertIn("连续短句之间必须有清晰的动作、感知对象和因果或并列关系", prompt)
                self.assertIn("避免把‘停下/停住’一类动作后单独接", prompt)
        self.assertIn(request.instruction, prompts[0])
        self.assertIn(request.instruction, prompts[2])
        self.assertIn("DETERMINISTIC_CHAPTER_CONTRACT", prompts[1])
        self.assertIn("CURRENT_SCENE_BEAT_BEGIN", prompts[2])
        self.assertIn("SEGMENT_LENGTH_CONTRACT", prompts[2])
        self.assertIn("minimum_overall_score=80", ChapterWorkflow._review_instruction(
            "待审正文", 1, [], request,
        ))
        self.assertIn(prose_naturalness_contract(review=True), ChapterWorkflow._review_instruction(
            "待审正文", 1, [], request,
        ))
        self.assertIn(prose_naturalness_contract(review=True), ChapterWorkflow._critic_instruction(
            "待审正文", review, "prose",
        ))
        self.assertNotIn("PROSE_NATURALNESS_CONTRACT", ChapterWorkflow._critic_instruction(
            "待审正文", review, "plot",
        ))

    def test_late_book_prompt_contract_is_present_only_after_cutoff(self) -> None:
        early = ChapterWorkflowGrounding(
            message="[PLAN]",
            metadata={
                "chapter_number": 36,
                "late_book_foreshadow_policy": {
                    "total_chapters": 40,
                    "cutoff_chapter": 36,
                    "current_chapter": 36,
                    "is_late_book": False,
                },
            },
        )
        late = early.__class__(
            message="[PLAN]",
            metadata={
                **early.metadata,
                "chapter_number": 37,
                "late_book_foreshadow_policy": {
                    **early.metadata["late_book_foreshadow_policy"],
                    "current_chapter": 37,
                    "is_late_book": True,
                },
            },
        )
        early_prompt = ChapterWorkflow._draft_instruction("正文", early)
        late_prompt = ChapterWorkflow._draft_instruction("正文", late)
        self.assertNotIn("LATE_BOOK_FORESHADOW_CONTRACT", early_prompt)
        self.assertIn("LATE_BOOK_FORESHADOW_CONTRACT", late_prompt)
        self.assertIn("already seeded in accepted prior chapters", late_prompt)

    async def test_late_book_new_seed_cannot_be_salvaged_into_high_score_pass(self):
        from app.story_state.storage import StoryStateConflictError
        from app.story_state.service import late_book_foreshadow_policy

        content = "她看见铜铃上的新刻痕。"
        payload = json.loads(review_json(approved=True, score=95))
        payload["story_state_proposal"] = {"foreshadow_changes": [{
            "foreshadow_id": "FS-LATE", "after": "reinforced",
            "evidence": {"excerpt": content, "reason": "首次线索"},
        }]}
        manager = SimpleNamespace(execute=AsyncMock(side_effect=[
            make_result(agent="chapter", content=content),
            make_result(agent="review", content=json.dumps(payload)),
        ]))
        workflow = self._grounded_workflow(manager, target_word_count=0)
        grounding = workflow._grounding_service.resolve(self._request())
        grounding.metadata.update({
            "chapter_number": 40, "story_state_validation_enabled": True,
            "late_book_foreshadow_policy": late_book_foreshadow_policy(
                chapter_number=40, total_chapters=40),
            "occurred_foreshadow_ids": [],
        })
        workflow._grounding_service.story_state_service = SimpleNamespace(
            validate_proposal=Mock(side_effect=StoryStateConflictError(
                "late_book_new_foreshadow_forbidden: FS-LATE")),
        )
        result = await workflow.run(self._request(auto_rewrite=False))
        self.assertFalse(result.quality_gate_passed)
        self.assertIn("late_book_new_foreshadow_forbidden:FS-LATE", result.quality_gate_reasons)
        self.assertIsNotNone(result.review_report.story_state_proposal)
        # The same protection applies to an entirely unregistered ID.
        workflow._grounding_service.story_state_service.validate_proposal.side_effect = (
            StoryStateConflictError("Foreshadow transition is not authorized")
        )
        filtered, dropped = workflow._filter_invalid_story_state_proposal(
            request=self._request(), grounding=grounding, content=content,
            proposal=result.review_report.story_state_proposal,
        )
        self.assertIsNotNone(filtered)
        self.assertEqual(dropped, [])

    async def test_approved_review_skips_rewrite(
        self,
    ) -> None:

        manager = SimpleNamespace()
        manager.execute = AsyncMock(
            side_effect=[
                make_result(
                    agent="chapter",
                    content="Draft chapter.",
                ),
                make_result(
                    agent="review",
                    content=review_json(
                        approved=True
                    ),
                ),
            ]
        )

        result = await ChapterWorkflow(
            manager
        ).run(
            self._request()
        )

        self.assertEqual(
            result.status,
            "completed",
        )
        self.assertTrue(
            result.quality_gate_passed
        )
        self.assertEqual(
            result.revision_rounds,
            0,
        )
        self.assertEqual(
            len(result.review_history),
            1,
        )
        self.assertEqual(
            result.quality_scores.overall,
            90.0,
        )
        self.assertEqual(
            len(result.workflow_steps),
            2,
        )

    async def test_explicit_chapter_boundary_is_a_quality_gate(self) -> None:
        manager = SimpleNamespace()
        manager.execute = AsyncMock(
            side_effect=[
                make_result(
                    agent="chapter",
                    content=(
                        "沈璃确认结论并转向账户持有人。"
                        "随后她决定打电话。"
                    ),
                ),
                make_result(
                    agent="review",
                    content=review_json(approved=True, score=95),
                ),
            ]
        )

        result = await self._grounded_workflow(
            manager,
            target_word_count=0,
        ).run(
            self._request(
                auto_rewrite=False,
                metadata={
                    "chapter_boundary_contract": {
                        "closing_markers": ["转向账户持有人"],
                        "post_closing_forbidden_terms": ["打电话"],
                    }
                },
            )
        )

        self.assertFalse(result.quality_gate_passed)
        self.assertIn(
            "chapter_boundary:post_closing_event:打电话",
            result.quality_gate_reasons,
        )
        context = manager.execute.await_args_list[0].kwargs["context"]
        self.assertTrue(
            any(
                message.metadata.get("source") == "chapter_boundary_contract"
                for message in context.messages
            )
        )

    async def test_required_quote_blocks_model_approval_after_compression(self) -> None:
        for quote in ("", "来源栏：目录页生成时统一写入。"):
            with self.subTest(quote=quote):
                manager = SimpleNamespace(execute=AsyncMock(side_effect=[
                    make_result(agent="chapter", content="她只读核对名册。" + quote),
                    make_result(agent="review", content=review_json(approved=True, score=95)),
                ]))
                result = await self._grounded_workflow(manager, target_word_count=0).run(
                    self._request(auto_rewrite=False, metadata={"chapter_boundary_contract": {
                        "required_terms": ["目录页生成时统一写入"],
                    }}),
                )
                self.assertEqual(result.quality_gate_passed, bool(quote))
                if not quote:
                    self.assertIn("chapter_boundary:missing_required_term:目录页生成时统一写入",
                                  result.quality_gate_reasons)

    async def test_final_gate_rechecks_accepted_scene_requirements_after_rewrite(self) -> None:
        for quote in ("", "她在生成日志来源栏读到：目录页生成时统一写入。"):
            with self.subTest(quote=quote):
                manager = SimpleNamespace(execute=AsyncMock(side_effect=[
                    make_result(agent="chapter", content="她核对名册，来源栏写着目录页生成时统一写入。"),
                    make_result(agent="review", content=review_json(approved=False, score=80)),
                    make_result(agent="rewrite", content="她按批准范围核对日志，收好回执。" + quote),
                    make_result(agent="review", content=review_json(approved=True, score=95)),
                ]))
                workflow = self._grounded_workflow(manager, target_word_count=0,
                    segment_contracts=({"required_terms": ["目录页生成时统一写入"]},))
                result = await workflow.run(self._request(max_revision_rounds=1, auto_rewrite=True))
                self.assertEqual(result.quality_gate_passed, bool(quote))
                self.assertEqual(result.revision_rounds, 1)
                self.assertTrue(result.review_history[-1].approved)
                if not quote:
                    self.assertIn("scene_requirement:1:missing_required_term:目录页生成时统一写入",
                                  result.quality_gate_reasons)
                prompt = manager.execute.await_args_list[2].kwargs["context"].instruction
                self.assertIn("SCENE_REQUIREMENT_RETENTION_CONTRACT", prompt)
                self.assertIn("目录页生成时统一写入", prompt)

    async def test_final_gate_checks_compiled_state_and_closing_markers(self) -> None:
        scene = SceneContract(
            scene_id="scene-plan-2-1", chapter_plan_id="chapter-plan-2",
            chapter_plan_revision=1, chapter_number=2, order=1, beat_id="beat-1",
            title="核对来源", surface_objective="读取生成日志",
            turning_point="取得来源", opening_state="来源未知", exit_state="来源已核",
            required_changes=[{"change_type": "knowledge", "summary": "取得来源",
                               "evidence_target": "生成日期：二十年前"}],
            required_terms=["目录页生成时统一写入"],
            state_change_markers=["来源已核", "取得来源"],
            closing_state_markers=["账户持有人待核"],
            forbidden_terms=["下一场发现"], target_word_count=0, source_digest="a" * 64,
        )
        # Scene-local prohibitions must not be applied to the entire chapter.
        content = "她读到目录页生成时统一写入，取得来源。账户持有人待核。下一场发现。"
        for marker, suffix in (("", "required_state_change_missing"),
                               ("生成日期：二十年前", "")):
            with self.subTest(marker=marker):
                manager = SimpleNamespace(execute=AsyncMock(side_effect=[
                    make_result(agent="chapter", content=content + marker),
                    make_result(agent="review", content=review_json(approved=True)),
                ]))
                result = await self._grounded_workflow(manager, target_word_count=0,
                    segment_contracts=({"scene_contract": scene.model_dump(mode="json")},)
                ).run(self._request(auto_rewrite=False))
                self.assertEqual(result.quality_gate_passed, bool(marker))
                if suffix:
                    self.assertIn("scene_requirement:1:" + suffix + ":生成日期：二十年前",
                                  result.quality_gate_reasons)

    async def test_missing_plan_requirement_triggers_rewrite_despite_model_approval(self) -> None:
        manager = SimpleNamespace(execute=AsyncMock(side_effect=[
            make_result(agent="chapter", content="她只读核对了名册用途。"),
            make_result(agent="review", content=review_json(approved=True, score=95)),
            make_result(agent="rewrite", content="她在获准的生成日志中读到：目录页生成时统一写入。"),
            make_result(agent="review", content=review_json(approved=True, score=95)),
        ]))
        result = await self._grounded_workflow(manager, target_word_count=0,
            segment_contracts=({"required_terms": ["目录页生成时统一写入"]},)
        ).run(self._request(max_revision_rounds=1))
        self.assertTrue(result.quality_gate_passed)
        self.assertEqual(result.revision_rounds, 1)
        self.assertIn("scene_requirement:1:missing_required_term:目录页生成时统一写入",
                      result.committee_history[0]["hard_gate_failures"])
        self.assertIn("目录页生成时统一写入", result.final_content)

    async def test_malformed_compiled_requirement_fails_closed(self) -> None:
        manager = SimpleNamespace(execute=AsyncMock(side_effect=[
            make_result(agent="chapter", content="她读完日志。"),
            make_result(agent="review", content=review_json(approved=True, score=95)),
        ]))
        result = await self._grounded_workflow(manager, target_word_count=0,
            segment_contracts=({"scene_contract": {"scene_id": "incomplete"}},)
        ).run(self._request(auto_rewrite=False))
        self.assertFalse(result.quality_gate_passed)
        self.assertIn("scene_requirement:1:contract_invalid", result.quality_gate_reasons)

    def test_boundary_issue_is_removed_only_when_current_text_passes_contract(self) -> None:
        payload = json.loads(review_json(approved=False, score=65))
        payload["issues"] = [
            {
                "issue_id": "ISSUE-001",
                "severity": "critical",
                "category": "chapter_boundary_violation",
                "issue": "收束标记之后仍有正文内容。",
                "evidence": "收束句之后仍有叙述。",
                "impact": "章节边界失效。",
                "recommendation": "删除收束句后的叙述。",
            },
            {
                "issue_id": "ISSUE-002",
                "severity": "major",
                "category": "opening_continuity",
                "issue": "开篇重复上一章结尾。",
                "evidence": "当前正文的重复开篇。",
                "impact": "时间线倒退。",
                "recommendation": "承接前章后的新动作。",
            },
        ]
        report = ChapterWorkflow._parse_review(
            json.dumps(payload, ensure_ascii=False),
            chapter_number=2,
        )
        request = self._request(
            metadata={
                "chapter_boundary_contract": {
                    "closing_markers": ["调查目标转向账户持有人"],
                    "closing_must_be_terminal": True,
                }
            }
        )

        filtered, removed = ChapterWorkflow._filter_unverified_boundary_issues(
            request,
            "正文仍有待修复问题。调查目标转向账户持有人。",
            report,
        )

        self.assertEqual(len(removed), 1)
        self.assertEqual(
            [issue.category for issue in filtered.issues],
            ["opening_continuity"],
        )
        self.assertIn("通过显式章节边界校验", filtered.summary)

    def test_review_evidence_audit_fails_closed_on_previous_draft_quote(self) -> None:
        payload = json.loads(review_json(approved=False, score=65))
        payload["issues"] = [issue_payload(
            issue_id="STALE-001",
            evidence="上一轮草稿才有的句子",
        )]
        report = ChapterWorkflow._parse_review(
            json.dumps(payload, ensure_ascii=False),
            chapter_number=2,
        )
        audit = ChapterWorkflow._review_evidence_audit(
            report,
            "当前候选正文只有这一句。",
        )
        self.assertFalse(audit["issues"][0]["evidence_matched"])
        self.assertEqual(
            audit["gate_reasons"],
            ["review_evidence_not_in_current_content:0"],
        )
        self.assertEqual(len(audit["content_sha256"]), 64)

    async def test_invalid_review_evidence_blocks_production_candidate(self) -> None:
        payload = json.loads(review_json(approved=True, score=95))
        payload["issues"] = [issue_payload(
            issue_id="STALE-001",
            evidence="上一轮草稿才有的句子",
        )]
        manager = SimpleNamespace(execute=AsyncMock(side_effect=[
            make_result(agent="chapter", content="当前候选正文只有这一句。"),
            make_result(agent="review", content=json.dumps(payload, ensure_ascii=False)),
        ]))
        result = await self._grounded_workflow(
            manager,
            target_word_count=0,
        ).run(self._request(auto_rewrite=False, review_retry_attempts=0))
        self.assertFalse(result.quality_gate_passed)
        self.assertIn(
            "review_evidence_not_in_current_content:0",
            result.quality_gate_reasons,
        )
        review_steps = [step for step in result.workflow_steps if step.stage == "review"]
        self.assertEqual(len(review_steps), 1)
        audit = review_steps[0].metadata["review_evidence_audit"]
        self.assertEqual(audit["gate_reasons"], ["review_evidence_not_in_current_content:0"])
        self.assertFalse(result.quality_gate_passed)

    async def test_invalid_review_evidence_requires_human_review_before_rewrite(self) -> None:
        payload = json.loads(review_json(approved=True, score=95))
        payload["issues"] = [issue_payload(
            issue_id="STALE-001",
            evidence="上一轮草稿才有的句子",
        )]
        manager = SimpleNamespace(execute=AsyncMock(side_effect=[
            make_result(agent="chapter", content="当前候选正文只有这一句。"),
            make_result(agent="review", content=json.dumps(payload, ensure_ascii=False)),
        ]))

        result = await self._grounded_workflow(
            manager,
            target_word_count=0,
        ).run(self._request(auto_rewrite=True, review_retry_attempts=0))

        self.assertEqual(result.status, "review_required")
        self.assertFalse(result.quality_gate_passed)
        self.assertEqual(result.final_content, "当前候选正文只有这一句。")
        self.assertEqual(manager.execute.await_count, 2)
        self.assertEqual(
            result.metadata["termination_reason"],
            "specialist_review_scope_requires_human_review",
        )
        self.assertEqual(
            result.metadata["specialist_rewrite_scope"]["scope"],
            "review",
        )

    async def test_invalid_review_evidence_is_corrected_before_auto_rewrite(self) -> None:
        invalid = json.loads(review_json(approved=False, score=65))
        invalid["issues"] = [issue_payload(
            issue_id="ISSUE-001",
            evidence="This quote is not in the chapter.",
        )]
        corrected = json.loads(review_json(approved=False, score=65))
        corrected["issues"] = [issue_payload(
            issue_id="ISSUE-001",
            evidence="Current candidate.",
        )]
        manager = SimpleNamespace(execute=AsyncMock(side_effect=[
            make_result(agent="chapter", content="Current candidate."),
            make_result(agent="review", content=json.dumps(invalid, ensure_ascii=False)),
            make_result(agent="review", content=json.dumps(corrected, ensure_ascii=False)),
            make_result(agent="rewrite", content="Revised candidate."),
            make_result(agent="review", content=review_json(approved=True, score=95)),
        ]))

        result = await ChapterWorkflow(manager).run(
            self._request(review_retry_attempts=1)
        )

        self.assertTrue(result.quality_gate_passed)
        self.assertEqual(result.final_content, "Revised candidate.")
        self.assertEqual(manager.execute.await_count, 5)
        review_steps = [step for step in result.workflow_steps if step.stage == "review"]
        self.assertTrue(review_steps[0].metadata["evidence_correction_retry_requested"])
        self.assertEqual(
            review_steps[0].metadata["review_evidence_audit_retry"]["gate_reasons"],
            ["review_evidence_not_in_current_content:0"],
        )

    def test_boundary_issue_is_kept_when_current_text_violates_contract(self) -> None:
        payload = json.loads(review_json(approved=False, score=65))
        payload["issues"] = [
            {
                "issue_id": "ISSUE-001",
                "severity": "critical",
                "category": "chapter_boundary_violation",
                "issue": "收束标记之后仍有正文内容。",
                "evidence": "收束句之后仍有叙述。",
                "impact": "章节边界失效。",
                "recommendation": "删除收束句后的叙述。",
            }
        ]
        report = ChapterWorkflow._parse_review(
            json.dumps(payload, ensure_ascii=False),
            chapter_number=2,
        )
        request = self._request(
            metadata={
                "chapter_boundary_contract": {
                    "closing_markers": ["调查目标转向账户持有人"],
                    "closing_must_be_terminal": True,
                }
            }
        )

        filtered, removed = ChapterWorkflow._filter_unverified_boundary_issues(
            request,
            "正文。调查目标转向账户持有人。然后继续叙述。",
            report,
        )

        self.assertEqual(removed, [])
        self.assertEqual(len(filtered.issues), 1)

    def test_non_contract_boundary_issue_is_not_filtered(self) -> None:
        payload = json.loads(review_json(approved=False, score=65))
        payload["issues"] = [
            {
                "issue_id": "ISSUE-001",
                "severity": "major",
                "category": "chapter_boundary_violation",
                "issue": "当前正文的场景位置与计划坐标冲突。",
                "evidence": "计划指定库房，正文写到码头。",
                "impact": "空间连续性不成立。",
                "recommendation": "按计划坐标修订场景。",
            }
        ]
        report = ChapterWorkflow._parse_review(
            json.dumps(payload, ensure_ascii=False),
            chapter_number=2,
        )
        request = self._request(
            metadata={
                "chapter_boundary_contract": {
                    "closing_markers": ["调查目标转向账户持有人"],
                    "closing_must_be_terminal": True,
                }
            }
        )

        filtered, removed = ChapterWorkflow._filter_unverified_boundary_issues(
            request,
            "正文。调查目标转向账户持有人。",
            report,
        )

        self.assertEqual(removed, [])
        self.assertEqual(len(filtered.issues), 1)

    def test_item_release_comparison_uses_only_current_nearby_passages(self) -> None:
        from app.workflows.continuity_sources import item_release_comparison
        text = "她把笔撂下。纸提起来照过灯，她收起画纸。\n\n她推开窗，左手还捏着那支画图的小笔。"
        prompt = ChapterWorkflow._review_instruction(text, 1, [], self._request())
        note = item_release_comparison(text)
        self.assertIn("先核实是否同一人、同一件物品", note)
        self.assertEqual(json.loads(note.splitlines()[-1]), [
            [[1, "把笔撂下"], "。纸提起来照过灯，她收起画纸。\n她推开窗，左手", [2, "还捏着那支画图的小笔"]],
        ])
        self.assertIn("逐字引用", note)
        self.assertIn(note, prompt.split("CHAPTER_BEGIN\n" + text)[0])
        self.assertTrue(prompt.endswith("CHAPTER_BEGIN\n" + text + "\nCHAPTER_END"))
        self.assertIn("仍握着那把雨伞", item_release_comparison("他将雨伞放下，右手仍握着那把雨伞。"))
        self.assertLessEqual(len(item_release_comparison(text * 200)), 1000)
        for sample in (
            "她把笔撂下。她又拿起笔，左手还捏着那支笔。",
            "她把笔撂下。她把笔又拾了起来，左手还捏着那支笔。",
            "她没有把笔撂下，左手还捏着那支笔。",
            "她把笔撂下，左手还捏着那支毛刷。",
            "她把笔撂下。他还捏着另一支笔。",
            "她把笔撂下。她左手还捏着那支笔筒。",
            "她把笔撂下。\n" + "风声。" * 150 + "左手还捏着那支笔。",
            "她把笔撂下。\n\n天亮。\n她抬眼。\n左手还捏着那支笔。",
        ):
            with self.subTest(sample=sample[:20]):
                self.assertEqual(item_release_comparison(sample), "")

    def test_review_instruction_requires_current_candidate_evidence(self) -> None:
        instruction = ChapterWorkflow._review_instruction(
            "正文。",
            2,
            [],
            self._request(),
        )
        self.assertIn("CURRENT_CANDIDATE_EVIDENCE_CONTRACT", instruction)
        self.assertIn("Previous review findings are hypotheses", instruction)

    def test_lexical_boundary_does_not_disprove_semantic_contradiction(self) -> None:
        payload = json.loads(review_json(approved=False, score=65))
        payload["issues"] = [
            {
                "issue_id": "ISSUE-001", "severity": "major",
                "category": "chapter_boundary_violation",
                "issue": "结尾标记与正文已披露的代号直接矛盾。",
                "evidence": "代号栏：MW—四一七。代号具体字符仍未知。",
                "impact": "角色知识状态不一致。",
                "recommendation": "使结尾与实际发现一致。",
            },
            {
                "issue_id": "ISSUE-002", "severity": "major",
                "category": "chapter_boundary_violation",
                "issue": "收束标记之后仍有正文内容。",
                "evidence": "收束句之后仍有叙述。",
                "impact": "章节边界失效。",
                "recommendation": "删除收束句后的叙述。",
            },
            {
                "issue_id": "ISSUE-003", "severity": "major",
                "category": "chapter_boundary_violation",
                "issue": "场景地点未承接规划。",
                "evidence": "计划指定库房，正文写到码头。",
                "impact": "空间连续性失效。",
                "recommendation": "按计划地点修订。",
            },
        ]
        report = ChapterWorkflow._parse_review(json.dumps(payload, ensure_ascii=False), chapter_number=26)
        request = self._request(metadata={"chapter_boundary_contract": {
            "closing_markers": ["代号具体字符仍未知"], "closing_must_be_terminal": True,
        }})
        filtered, removed = ChapterWorkflow._filter_unverified_boundary_issues(
            request, "代号栏：MW—四一七。代号具体字符仍未知。", report,
        )
        self.assertEqual([issue.issue_id for issue in removed], ["ISSUE-002"])
        self.assertEqual([issue.issue_id for issue in filtered.issues], ["ISSUE-001", "ISSUE-003"])
        self.assertEqual(len(report.issues), 3)

    async def test_hybrid_committee_runs_independent_specialists(self) -> None:
        critics = [
            "continuity",
            "character",
            "plot",
            "emotion",
            "pacing",
            "prose",
            "originality",
        ]
        manager = SimpleNamespace()
        manager.execute = AsyncMock(
            side_effect=[
                make_result(agent="chapter", content="Draft chapter."),
                make_result(
                    agent="review",
                    content=review_json(approved=True, score=95.0),
                ),
                *[
                    make_result(
                        agent=f"critic_{critic}",
                        content=json.dumps(
                            {
                                "critic": critic,
                                "score": 93,
                                "summary": "clean",
                                "findings": [],
                            }
                        ),
                    )
                    for critic in critics
                ],
            ]
        )

        result = await ChapterWorkflow(manager).run(
            self._request(
                critic_mode="hybrid",
                max_revision_rounds=0,
            )
        )

        self.assertEqual(result.status, "completed")
        self.assertTrue(result.quality_gate_passed)
        self.assertEqual(
            [step.agent for step in result.workflow_steps if step.stage == "critic"],
            [f"critic_{critic}" for critic in critics],
        )
        self.assertEqual(result.committee_report["critic_mode"], "hybrid")

    def test_cross_chapter_cleanup_removes_only_copied_sequence(self) -> None:
        repeated = "这是一段已经发表且不应复制到下一章的连续正文" * 4
        content = "新章节开头。" + repeated + "新的后续行动。"
        cleaned, occurrences, removed, repetition = (
            ChapterWorkflow._remove_cross_chapter_repetition(
                content,
                ChapterWorkflowGrounding(
                    message="[PLAN]",
                    metadata={"chapter_number": 2},
                    accepted_manuscript_continuity=(
                        (1, "前章开头。" + repeated + "前章结尾。"),
                    ),
                ),
            )
        )
        self.assertEqual(occurrences, 1)
        self.assertGreaterEqual(removed, len(repeated))
        self.assertIsNotNone(repetition)
        self.assertNotIn(repeated, cleaned)
        self.assertIn("新章节开头。", cleaned)
        self.assertIn("新的后续行动。", cleaned)

    async def test_targeted_rewrite_rechecks_only_affected_specialist(self) -> None:
        critics = [
            "continuity",
            "character",
            "plot",
            "emotion",
            "pacing",
            "prose",
            "originality",
        ]
        first_review = review_json(approved=True, score=90.0)
        manager = SimpleNamespace()
        manager.execute = AsyncMock(
            side_effect=[
                make_result(agent="chapter", content="Draft chapter."),
                make_result(agent="review", content=first_review),
                *[
                    make_result(
                        agent=f"critic_{critic}",
                        content=json.dumps(
                            {
                                "critic": critic,
                                "score": 88,
                                "summary": "targeted",
                                "findings": (
                                    [
                                        {
                                            "code": "flat_reaction",
                                            "severity": "major",
                                            "category": "emotion",
                                            "issue": "情绪转折缺少可观察反应。",
                                            "evidence": "她只是感到难过。",
                                            "recommendation": "补充具体反应。",
                                            "confidence": 0.9,
                                            "scene_id": "scene-1",
                                            "rewrite_scope": "scene",
                                        }
                                    ]
                                    if critic == "emotion"
                                    else []
                                ),
                            }
                        ),
                    )
                    for critic in critics
                ],
                make_result(agent="rewrite", content="Rewritten chapter."),
                make_result(
                    agent="review",
                    content=review_json(approved=True, score=90.0),
                ),
                make_result(
                    agent="critic_emotion",
                    content=json.dumps(
                        {
                            "critic": "emotion",
                            "score": 92,
                            "summary": "fixed",
                            "findings": [],
                        }
                    ),
                ),
            ]
        )

        result = await ChapterWorkflow(manager).run(
            self._request(
                critic_mode="hybrid",
                max_revision_rounds=1,
            )
        )

        self.assertEqual(result.status, "completed")
        self.assertTrue(result.quality_gate_passed)
        critic_steps = [
            step for step in result.workflow_steps if step.stage == "critic"
        ]
        self.assertEqual(
            [step.agent for step in critic_steps],
            [f"critic_{critic}" for critic in critics] + ["critic_emotion"],
        )
        self.assertEqual(
            result.committee_history[-1]["evaluated_critic_names"],
            ["emotion"],
        )
        self.assertIn(
            "continuity",
            result.committee_history[-1]["protected_quality_dimensions"],
        )

    async def test_hybrid_critic_budget_shortage_fails_closed_before_model_calls(self) -> None:
        manager = SimpleNamespace()
        manager.execute = AsyncMock(
            side_effect=[
                make_result(agent="chapter", content="Draft chapter."),
                make_result(
                    agent="review",
                    content=review_json(approved=True, score=95.0),
                ),
            ]
        )

        result = await ChapterWorkflow(manager).run(
            self._request(
                critic_mode="hybrid",
                critic_budget_tokens=1,
                max_revision_rounds=0,
            )
        )

        self.assertEqual(result.status, "review_required")
        self.assertFalse(result.quality_gate_passed)
        self.assertEqual(manager.execute.await_count, 2)
        self.assertTrue(
            any(
                item.startswith("plot:critic_budget_insufficient")
                for item in result.committee_report["critic_failures"]
            )
        )
        self.assertEqual(result.metadata["critic_budget_tokens"], 1)
        self.assertEqual(result.metadata["critic_usage"]["total_tokens"], 0)

    async def test_explicit_length_band_keeps_quality_thresholds_and_legacy_target(self):
        for actual, boundary, score, expected_pass in (
            (995, {"minimum_non_whitespace_characters": 900, "maximum_non_whitespace_characters": 1500}, 95, True),
            (995, {}, 95, False),
            (899, {"minimum_non_whitespace_characters": 900, "maximum_non_whitespace_characters": 1500}, 95, False),
            (1501, {"minimum_non_whitespace_characters": 900, "maximum_non_whitespace_characters": 1500}, 95, False),
            (995, {"minimum_non_whitespace_characters": 900, "maximum_non_whitespace_characters": 1500}, 50, False),
        ):
            with self.subTest(actual=actual, boundary=boundary, score=score):
                content = "".join(chr(0x4E00 + i) for i in range(actual))
                manager = SimpleNamespace(execute=AsyncMock(side_effect=[
                    make_result(agent="chapter", content=content),
                    make_result(agent="review", content=review_json(approved=True, score=score)),
                ]))
                result = await self._grounded_workflow(manager, target_word_count=1000).run(
                    self._request(
                        chapter_plan_id="chapter-plan-2", chapter_plan_revision=1, auto_rewrite=False,
                        metadata={"chapter_boundary_contract": boundary},
                    )
                )
                self.assertEqual(result.quality_gate_passed, expected_pass)
                if actual == 995 and not boundary:
                    self.assertIn("content_length_below_target:995:1000", result.quality_gate_reasons)
                if actual == 899:
                    self.assertTrue(any("content_length_below_boundary:899:900" in reason for reason in result.quality_gate_reasons))

    async def test_grounded_short_chapter_cannot_pass_high_scores(
        self,
    ) -> None:
        manager = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    make_result(agent="chapter", content="短正文。"),
                    make_result(
                        agent="review",
                        content=review_json(approved=True, score=95),
                    ),
                ]
            )
        )

        result = await self._grounded_workflow(
            manager,
            target_word_count=3000,
        ).run(
            self._request(
                chapter_plan_id="chapter-plan-2",
                chapter_plan_revision=1,
                provider="openai",
                model="gpt-compatible-model",
                auto_rewrite=False,
                chapter_max_tokens=1600,
                rewrite_max_tokens=1600,
            )
        )

        self.assertEqual(result.status, "completed")
        self.assertFalse(result.quality_gate_passed)
        self.assertIn(
            "content_length_below_target:4:3000",
            result.quality_gate_reasons,
        )
        self.assertEqual(result.metadata["target_word_count"], 3000)
        self.assertEqual(result.metadata["content_non_whitespace_chars"], 4)
        self.assertEqual(result.metadata["effective_chapter_max_tokens"], 6000)
        self.assertEqual(result.metadata["effective_rewrite_max_tokens"], 2400)
        draft_context = manager.execute.await_args_list[0].kwargs["context"]
        self.assertEqual(draft_context.max_tokens, 6000)
        self.assertIn(
            "target_non_whitespace_characters=3000",
            draft_context.instruction,
        )
        self.assertIn("Cover every scene beat", draft_context.instruction)

    async def test_cloud_rewrite_budget_is_capped_for_proxy_timeout(self) -> None:
        manager = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    make_result(agent="chapter", content="短正文。"),
                    make_result(
                        agent="review",
                        content=review_json(approved=True, score=95),
                    ),
                ]
            )
        )

        result = await self._grounded_workflow(
            manager,
            target_word_count=4000,
        ).run(
            self._request(
                provider="openai",
                model="gpt-compatible-model",
                auto_rewrite=False,
                chapter_max_tokens=1600,
                rewrite_max_tokens=1600,
            )
        )

        self.assertFalse(result.quality_gate_passed)
        self.assertEqual(result.metadata["effective_rewrite_max_tokens"], 2400)
        self.assertTrue(result.metadata["cloud_rewrite_token_cap_applied"])

    def test_cloud_review_budget_caps_initial_and_retry_requests(self) -> None:
        request = self._request(
            provider="openai",
            model="gpt-compatible-model",
            review_max_tokens=3600,
        )

        self.assertEqual(
            ChapterWorkflow._effective_review_tokens(request, retry=False),
            2400,
        )
        self.assertEqual(
            ChapterWorkflow._effective_review_tokens(request, retry=True),
            2400,
        )

        local_request = self._request(
            provider="qwen_local",
            review_max_tokens=3600,
        )
        self.assertEqual(
            ChapterWorkflow._effective_review_tokens(
                local_request,
                retry=False,
            ),
            3600,
        )
        self.assertEqual(
            ChapterWorkflow._effective_review_tokens(
                local_request,
                retry=True,
            ),
            6000,
        )

        deepseek_request = self._request(
            provider="deepseek",
            review_max_tokens=3600,
        )
        self.assertEqual(
            ChapterWorkflow._effective_review_tokens(
                deepseek_request,
                retry=False,
            ),
            6000,
        )
        self.assertEqual(
            ChapterWorkflow._effective_review_tokens(
                deepseek_request,
                retry=True,
            ),
            8000,
        )
        self.assertEqual(
            ChapterWorkflow._effective_generation_tokens(
                configured_tokens=1600,
                target_word_count=0,
                provider="deepseek",
            ),
            12000,
        )

    def test_deepseek_review_budget_applies_to_compatible_and_default_models(self) -> None:
        with patch("app.workflows.chapter_workflow.get_settings", return_value=SimpleNamespace(openai_model="deepseek-v4.1-flash")):
            for model in (None, "deepseek-v4.1-flash", "vendor/DeepSeek-chat"):
                with self.subTest(model=model):
                    request = self._request(provider="openai", model=model, review_max_tokens=3600)
                    self.assertEqual(ChapterWorkflow._effective_review_tokens(request, retry=False), 6000)
                    self.assertEqual(ChapterWorkflow._effective_review_tokens(request, retry=True), 8000)
            # An explicit non-DeepSeek override still uses the proxy cap.
            request = self._request(provider="openai", model="gpt-compatible-model")
            self.assertEqual(ChapterWorkflow._effective_review_tokens(request, retry=False), 2400)

    async def test_compatible_deepseek_generation_uses_production_budget(self) -> None:
        manager = SimpleNamespace(execute=AsyncMock(side_effect=[
            make_result(agent="chapter", content="短正文。"),
            make_result(agent="review", content=review_json(approved=True, score=95)),
        ]))
        result = await self._grounded_workflow(manager, target_word_count=4000).run(
            self._request(
                provider="openai", model="deepseek-v4.1-flash",
                auto_rewrite=False, chapter_max_tokens=1600, rewrite_max_tokens=1600,
            )
        )
        self.assertFalse(result.quality_gate_passed)
        self.assertEqual(result.metadata["effective_chapter_max_tokens"], 12000)
        self.assertEqual(result.metadata["effective_rewrite_max_tokens"], 40000)
        self.assertFalse(result.metadata["cloud_rewrite_token_cap_applied"])
        self.assertEqual(ChapterWorkflow._effective_generation_call_tokens(
            provider="openai", model="deepseek-v4.1-flash",
            effective_tokens=12000, target_tokens=2400,
        ), 12000)
        self.assertEqual(ChapterWorkflow._effective_segment_generation_tokens(
            provider="openai", model="deepseek-v4.1-flash",
            effective_tokens=12000, target_tokens=2400, retry_index=1,
        ), 24000)

    def test_deepseek_generation_budget_accounts_for_reasoning_tokens(self) -> None:
        self.assertEqual(
            ChapterWorkflow._effective_generation_call_tokens(
                provider="deepseek",
                effective_tokens=8000,
                target_tokens=2400,
            ),
            8000,
        )
        self.assertEqual(
            ChapterWorkflow._effective_generation_call_tokens(
                provider="openai",
                model="gpt-compatible-model",
                effective_tokens=8000,
                target_tokens=2400,
            ),
            2400,
        )
        self.assertEqual(
            ChapterWorkflow._effective_generation_call_tokens(
                provider="deepseek",
                effective_tokens=4000,
                target_tokens=2400,
            ),
            4000,
        )

    def test_deepseek_scene_retry_reserves_extra_reasoning_headroom(self) -> None:
        self.assertEqual(
            ChapterWorkflow._effective_segment_generation_tokens(
                provider="deepseek",
                effective_tokens=8000,
                target_tokens=2400,
                retry_index=0,
            ),
            8000,
        )
        self.assertEqual(
            ChapterWorkflow._effective_segment_generation_tokens(
                provider="deepseek",
                effective_tokens=8000,
                target_tokens=2400,
                retry_index=1,
            ),
            24000,
        )
        self.assertEqual(
            ChapterWorkflow._effective_segment_generation_tokens(
                provider="openai",
                model="gpt-compatible-model",
                effective_tokens=8000,
                target_tokens=2400,
                retry_index=1,
            ),
            2400,
        )

    async def test_deepseek_rewrite_is_not_capped_by_proxy_budget(self) -> None:
        manager = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    make_result(agent="chapter", content="短正文。"),
                    make_result(
                        agent="review",
                        content=review_json(approved=True, score=95),
                    ),
                ]
            )
        )

        result = await self._grounded_workflow(
            manager,
            target_word_count=4000,
        ).run(
            self._request(
                provider="deepseek",
                auto_rewrite=False,
                chapter_max_tokens=6000,
                rewrite_max_tokens=6000,
            )
        )

        self.assertFalse(result.quality_gate_passed)
        self.assertEqual(result.metadata["effective_rewrite_max_tokens"], 40000)
        self.assertFalse(result.metadata["cloud_rewrite_token_cap_applied"])

    def test_deepseek_full_rewrite_reserves_output_headroom(self) -> None:
        deepseek_request = self._request(
            provider="deepseek",
            rewrite_max_tokens=6000,
        )
        self.assertEqual(
            ChapterWorkflow._effective_rewrite_tokens(
                deepseek_request,
                effective_tokens=8000,
            ),
            40000,
        )

        qwen_request = self._request(
            provider="qwen_local",
            rewrite_max_tokens=6000,
        )
        self.assertEqual(
            ChapterWorkflow._effective_rewrite_tokens(
                qwen_request,
                effective_tokens=8000,
            ),
            8000,
        )

    async def test_grounded_short_chapter_rewrites_to_target(
        self,
    ) -> None:
        expanded = "".join(
            f"第{index}个动作推动了场景并产生新的后果。"
            for index in range(180)
        )
        manager = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    make_result(agent="chapter", content="短正文。"),
                    make_result(
                        agent="review",
                        content=review_json(approved=True, score=95),
                    ),
                    make_result(agent="rewrite", content=expanded),
                    make_result(
                        agent="review",
                        content=review_json(approved=True, score=95),
                    ),
                ]
            )
        )

        result = await self._grounded_workflow(
            manager,
            target_word_count=3000,
        ).run(
            self._request(
                chapter_plan_id="chapter-plan-2",
                chapter_plan_revision=1,
                provider="openai",
                model="gpt-compatible-model",
                chapter_max_tokens=1600,
                rewrite_max_tokens=1600,
            )
        )

        self.assertEqual(result.status, "completed")
        self.assertTrue(result.quality_gate_passed)
        self.assertEqual(result.final_content, expanded)
        rewrite_context = manager.execute.await_args_list[2].kwargs["context"]
        self.assertEqual(rewrite_context.max_tokens, 2400)
        self.assertIn(
            "target_non_whitespace_characters=3000",
            rewrite_context.instruction,
        )
        self.assertIn(
            "distribute the length across all grounded scene beats",
            rewrite_context.instruction,
        )
        self.assertIn("DRAFT_BEGIN", rewrite_context.instruction)
        self.assertEqual(
            result.workflow_steps[2].metadata["rewrite_mode"],
            "full_revision",
        )

    async def test_long_grounded_chapter_drafts_each_scene_beat_separately(
        self,
    ) -> None:
        segments = [
            "".join(chr(0x3400 + group * 850 + index) for index in range(800))
            for group in range(3)
        ]
        manager = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    *[
                        make_result(agent="chapter", content=segment)
                        for segment in segments
                    ],
                    make_result(
                        agent="review",
                        content=review_json(approved=True, score=95),
                    ),
                ]
            )
        )

        result = await self._grounded_workflow(
            manager,
            target_word_count=2200,
            accepted=((1, "前章结束状态。"),),
            closing_state="在渡船开航前决定改道。",
            scene_beats=(
                '{"order":1,"summary":"第一节拍"}',
                '{"order":2,"summary":"第二节拍"}',
                '{"order":3,"summary":"第三节拍"}',
            ),
            segment_messages=("[SEGMENT-1]", "[SEGMENT-2]", "[SEGMENT-3]"),
        ).run(
            self._request(
                chapter_plan_id="chapter-plan-2",
                chapter_plan_revision=1,
                instruction="第三人称限知；实体只使用登记名称；不得把暗号写成超自然现象。",
            )
        )

        self.assertTrue(result.quality_gate_passed)
        self.assertEqual(manager.execute.await_count, 4)
        self.assertEqual(result.final_content, "\n\n".join(segments))
        self.assertTrue(result.metadata["segmented_draft_used"])
        self.assertEqual(result.metadata["segmented_draft_segments"], 3)
        for index, step in enumerate(result.workflow_steps[:3], start=1):
            self.assertEqual(
                step.metadata["draft_mode"],
                "chapter_plan_scene_segments",
            )
            self.assertEqual(step.metadata["segment_index"], index)
        first_context = manager.execute.await_args_list[0].kwargs["context"]
        second_context = manager.execute.await_args_list[1].kwargs["context"]
        self.assertFalse(
            any(
                message.metadata.get("source")
                == "accepted_manuscript_handoff"
                for message in first_context.messages
            )
        )
        self.assertEqual(first_context.messages[0].content, "[SEGMENT-1]")
        self.assertEqual(second_context.messages[0].content, "[SEGMENT-2]")
        self.assertFalse(
            any(
                message.metadata.get("source")
                == "accepted_manuscript_handoff"
                for message in second_context.messages
            )
        )
        self.assertIn("scene beat 2 of 3", second_context.instruction)
        self.assertIn("PREVIOUS_SEGMENT_BEGIN", second_context.instruction)
        for index, call in enumerate(manager.execute.await_args_list):
            context = call.kwargs["context"]
            timing = [m.content for m in context.messages if m.metadata.get("source") == "chapter_timing"]
            self.assertEqual(bool(timing), index >= 2)
            if timing:
                self.assertIn("在渡船开航前决定改道。", timing[0])
                self.assertEqual("逐字引用越界原句" in timing[0], index == 3)
        for call in manager.execute.await_args_list[:3]:
            instruction = call.kwargs["context"].instruction
            self.assertIn("第三人称限知；实体只使用登记名称", instruction)
            self.assertNotIn("Preserve first-person POV", instruction)
            self.assertIn("do not execute later beats early", instruction)

    async def test_book_revision_partitions_only_a_verified_source_and_reviews_the_whole(self):
        import hashlib
        from copy import deepcopy
        from dataclasses import replace
        from app.workflows.book_scene_source import BookSceneSource

        old = ["".join(chr(0x3400 + i*1000 + j) for j in range(960)) for i in range(3)]
        current = [p[:800] for p in old]
        request = self._request(chapter_plan_id="chapter-plan-2", chapter_plan_revision=1)
        manager = SimpleNamespace(execute=AsyncMock(side_effect=[
            *[make_result(agent="chapter", content=s) for s in old],
            make_result(agent="review", content=review_json(approved=True, score=91)),
        ]))
        workflow = self._grounded_workflow(
            manager, target_word_count=2200, scene_beats=("A", "B", "C"),
            segment_messages=("plan 1", "plan 2", "plan 3"),
        )
        original = await workflow.run(request)
        self.assertTrue(original.quality_gate_passed)
        raw = original.model_dump(mode="json")
        raw["metadata"]["scene_plan_source_digest"] = "a"*64
        scenes = []
        for i, step in enumerate(raw["workflow_steps"][:3], 1):
            scenes.append(SimpleNamespace(scene_id=f"s{i}"))
            step["metadata"].update(scene_order=i, scene_id=f"s{i}", source_digest="a"*64)
        plan = SimpleNamespace(source_digest="a"*64, scenes=scenes)
        accepted = SimpleNamespace(
            content=original.final_content, source_workflow_run_id="source",
            content_hash=hashlib.sha256(original.final_content.encode()).hexdigest(),
            quality_scores=original.review_report.scores.model_dump(),
        )
        run = dict(workflow_type="chapter_production", run_id="source", novel_id=request.novel_id,
                   execution_status="succeeded", quality_gate_passed=True, result=raw,
                   latest_content=accepted.content)
        source = BookSceneSource.verified(run, accepted, plan, request.novel_id)
        self.assertEqual(source.scenes, tuple(old))
        for key, value in (("scene_order", 3), ("scene_candidate_content_hash", "x"), ("scene_id", "s9")):
            corrupt = deepcopy(run)
            corrupt["result"]["workflow_steps"][0]["metadata"][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                BookSceneSource.verified(corrupt, accepted, plan, request.novel_id)
        edited = deepcopy(run)
        edited["result"]["revision_rounds"] = 1
        self.assertIsNone(BookSceneSource.verified(edited, accepted, plan, request.novel_id))
        base = workflow._grounding_service.resolve(request)
        workflow._grounding_service.resolve = lambda _: replace(
            base, book_revision_source_content=accepted.content, book_scene_source=source,
        )
        manager.execute.reset_mock()
        manager.execute.side_effect = [
            *[make_result(agent="chapter", content=s) for s in current],
            make_result(agent="review", content=review_json(approved=True, score=90)),
        ]
        result = await workflow.run(request)
        self.assertFalse(result.quality_gate_passed)
        self.assertEqual(result.metadata["termination_reason"], "length_edit_quality_regression")
        self.assertEqual(manager.execute.await_count, 4)
        for i, call in enumerate(manager.execute.await_args_list[:3]):
            context = call.kwargs["context"]
            messages = "".join(m.content for m in context.messages)
            self.assertIn(old[i], messages)
            self.assertNotIn(old[(i+1)%3], messages)
            self.assertNotIn("output a complete replacement chapter", messages)
        review = manager.execute.await_args_list[-1].kwargs["context"]
        self.assertNotIn(accepted.content, "".join(m.content for m in review.messages))
        self.assertNotIn(old[0], "".join(m.content for m in review.messages))
        self.assertEqual(result.workflow_steps[-1].metadata["length_edit_quality"]["original_review"],
                         accepted.quality_scores)
        self.assertIn("\n\n".join(current), review.instruction)

    async def test_segmented_draft_does_not_retry_insufficient_balance(self) -> None:
        manager = SimpleNamespace(
            execute=AsyncMock(
                side_effect=RuntimeError(
                    "Error code: 402 - Insufficient Balance"
                )
            )
        )

        result = await self._grounded_workflow(
            manager,
            target_word_count=2200,
            scene_beats=("beat-1", "beat-2", "beat-3"),
            segment_messages=("[SEGMENT-1]", "[SEGMENT-2]", "[SEGMENT-3]"),
        ).run(self._request(scene_retry_attempts=2))

        self.assertEqual(result.status, "draft_failed")
        self.assertEqual(manager.execute.await_count, 1, result.metadata)
        self.assertEqual(result.metadata["scene_retry_attempts"], 2)
        self.assertEqual(
            result.metadata["termination_reason"],
            "provider_insufficient_balance",
        )
        self.assertIn("Error code: 402", result.metadata["error"])

    async def test_segmented_top_up_stops_on_insufficient_balance(self) -> None:
        manager = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    make_result(agent="chapter", content="短场景开头。" + "甲" * 120),
                    RuntimeError("Error code: 402 - Insufficient Balance"),
                ]
            )
        )

        result = await self._grounded_workflow(
            manager,
            target_word_count=2200,
            scene_beats=("beat-1", "beat-2"),
            segment_messages=("[SEGMENT-1]", "[SEGMENT-2]"),
        ).run(self._request(scene_retry_attempts=2))

        self.assertEqual(result.status, "draft_failed")
        self.assertEqual(manager.execute.await_count, 2)
        self.assertEqual(
            result.metadata["termination_reason"],
            "provider_insufficient_balance",
        )
        self.assertIn("Error code: 402", result.metadata["error"])

    async def test_metadata_can_disable_segmented_draft_for_isolated_probe(
        self,
    ) -> None:
        content = "完整单次草稿。" + "".join(
            chr(0x3400 + index) for index in range(2400)
        )
        manager = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    make_result(agent="chapter", content=content),
                    make_result(
                        agent="review",
                        content=review_json(approved=True, score=95),
                    ),
                ]
            )
        )

        result = await self._grounded_workflow(
            manager,
            target_word_count=2200,
            scene_beats=("beat-1", "beat-2", "beat-3"),
            segment_messages=("[SEGMENT-1]", "[SEGMENT-2]", "[SEGMENT-3]"),
        ).run(
            self._request(metadata={"disable_segmented_draft": True})
        )

        self.assertTrue(result.quality_gate_passed)
        self.assertEqual(manager.execute.await_count, 2)
        self.assertEqual(result.final_content, content)
        self.assertFalse(result.metadata["segmented_draft_used"])

    async def test_short_scene_segments_receive_bounded_same_scene_continuations(
        self,
    ) -> None:
        initial_segments = [
            "第一场先发现封条异常并停下。" + "甲" * 120,
            "第二场带着证据转身离开。" + "乙" * 120,
        ]
        continuations = [
            "第一场新的检验动作产生后果。"
            + "".join(chr(0x3400 + index) for index in range(700)),
            "第一场角色据此作出新的决定。"
            + "".join(chr(0x3800 + index) for index in range(700)),
            "第二场门外阻力迫使她改变路线。"
            + "".join(chr(0x3C00 + index) for index in range(700)),
            "第二场她完成选择并留下后果。"
            + "".join(chr(0x4000 + index) for index in range(700)),
        ]
        manager = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    make_result(agent="chapter", content=initial_segments[0]),
                    make_result(agent="chapter", content=continuations[0]),
                    make_result(agent="chapter", content=continuations[1]),
                    make_result(agent="chapter", content=initial_segments[1]),
                    make_result(agent="chapter", content=continuations[2]),
                    make_result(agent="chapter", content=continuations[3]),
                    make_result(
                        agent="review",
                        content=review_json(approved=True, score=95),
                    ),
                ]
            )
        )

        result = await self._grounded_workflow(
            manager,
            target_word_count=2200,
            scene_beats=("beat-1", "beat-2"),
            segment_messages=("[1]", "[2]"),
        ).run(
            self._request(
                chapter_plan_id="chapter-plan-2",
                chapter_plan_revision=1,
            )
        )

        self.assertTrue(result.quality_gate_passed)
        self.assertEqual(manager.execute.await_count, 7)
        continuation_steps = [
            step
            for step in result.workflow_steps
            if step.metadata.get("draft_mode") == "chapter_plan_scene_continuation"
        ]
        self.assertEqual(len(continuation_steps), 3)
        self.assertEqual(
            {step.metadata["segment_index"] for step in continuation_steps},
            {1, 2},
        )
        self.assertGreaterEqual(
            len("".join(result.final_content.split())),
            2200,
        )

    async def test_scene_end_reply_cannot_append_or_waive_the_chapter_length_gate(self):
        prior = "旧事不必回放。" + "".join(chr(0x5000 + i) for i in range(1090)) + "她已合账。"
        scene = "她收好凭单。" + "".join(chr(0x6000 + i) for i in range(660)) + "她走下台阶。"
        for reply in ("[[SCENE_COMPLETE]]", "她又回到账桌。\n[[SCENE_COMPLETE]]"):
            with self.subTest(reply=reply):
                manager = SimpleNamespace(execute=AsyncMock(side_effect=[
                    make_result(agent="chapter", content=prior),
                    make_result(agent="chapter", content=scene),
                    make_result(agent="chapter", content=reply),
                    make_result(agent="review", content=review_json(approved=True)),
                ]))
                result = await self._grounded_workflow(
                    manager, target_word_count=2200, closing_state="离开楼门",
                    scene_beats=("合账", "收好凭单离开"), segment_messages=("[1]", "[2]"),
                ).run(self._request(auto_rewrite=False))
                self.assertEqual(result.draft, prior + "\n\n" + scene)
                self.assertEqual(result.final_content, result.draft)
                self.assertFalse(result.quality_gate_passed)
                self.assertTrue(any(reason.startswith("content_length_below_target:")
                                    for reason in result.quality_gate_reasons))
                self.assertEqual(manager.execute.await_count, 4)
                prompt = manager.execute.await_args_list[2].kwargs["context"].instruction
                self.assertIn("她已合账。", prompt)
                self.assertNotIn("旧事不必回放。", prompt)
                self.assertIn(scene, prompt)
                self.assertIn("[[SCENE_COMPLETE]]", prompt)
                step = result.workflow_steps[2]
                self.assertEqual(step.metadata["scene_completion_reply"], reply)
                self.assertFalse(step.metadata["scene_candidate_committed"])
                self.assertEqual(step.metadata["appended_non_whitespace_characters"], 0)
                self.assertEqual(step.success, reply == "[[SCENE_COMPLETE]]")
                self.assertEqual(step.content, "")

    async def test_final_scene_stops_continuation_after_chapter_target(self) -> None:
        closing_marker = "桥面上传来一声新的碎屑滚落声。"
        first_segment = "第一场完成了必要的交涉。" + "".join(
            chr(0x5000 + index) for index in range(1300)
        )
        final_segment = "最后一场继续行动。" + "".join(
            chr(0x6000 + index) for index in range(400)
        )
        final_continuation = closing_marker + "".join(
            chr(0x7000 + index) for index in range(500)
        )
        manager = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    make_result(agent="chapter", content=first_segment),
                    make_result(agent="chapter", content=final_segment),
                    make_result(agent="chapter", content=final_continuation),
                    make_result(
                        agent="review",
                        content=review_json(approved=True, score=95),
                    ),
                ]
            )
        )

        result = await self._grounded_workflow(
            manager,
            target_word_count=2200,
            scene_beats=("beat-1", "beat-2"),
            segment_messages=("[1]", "[2]"),
        ).run(
            self._request(
                chapter_plan_id="chapter-plan-2",
                chapter_plan_revision=1,
                auto_rewrite=False,
            )
        )

        self.assertEqual(manager.execute.await_count, 4)
        self.assertIn(closing_marker, result.final_content)
        continuation_steps = [
            step
            for step in result.workflow_steps
            if step.metadata.get("draft_mode")
            == "chapter_plan_scene_continuation"
        ]
        self.assertEqual(
            len(continuation_steps),
            1,
            [
                (step.stage, step.agent, step.metadata)
                for step in result.workflow_steps
            ],
        )

    def test_final_scene_closing_marker_is_detected(self) -> None:
        scene = SceneContract(
            scene_id="scene-final",
            chapter_plan_id="chapter-plan-2",
            chapter_plan_revision=1,
            chapter_number=2,
            order=1,
            beat_id="beat-1",
            title="结束",
            pov_character_id="char-lan",
            opening_state="开始",
            exit_state="结束",
            surface_objective="结束当前行动",
            turning_point="结束",
            required_changes=[
                {"change_type": "decision", "summary": "结束当前行动"}
            ],
            closing_state_markers=["最终声响"],
            target_word_count=100,
            source_digest="a" * 64,
        )
        grounding = ChapterWorkflowGrounding(
            message="[PLAN]",
            metadata={},
            scene_beats=("beat-1",),
            segment_contracts=(
                {"scene_contract": scene.model_dump(mode="json")},
            ),
        )

        self.assertTrue(
            ChapterWorkflow._final_scene_closing_marker_present(
                grounding,
                1,
                "落叶之后，\n最终声响。",
            )
        )
        self.assertEqual(
            ChapterWorkflow._final_scene_closing_marker_violations(
                grounding,
                1,
                "落叶之后，\n最终声响。",
            ),
            [],
        )
        self.assertEqual(
            ChapterWorkflow._final_scene_closing_marker_violations(
                grounding,
                1,
                "最终声响。之后她又回头看了一眼。",
            ),
            ["closing_marker_not_terminal"],
        )
        self.assertEqual(
            ChapterWorkflow._final_scene_closing_marker_violations(
                grounding,
                1,
                "最终声响。她离开。最终声响。",
            ),
            ["closing_marker_repeated"],
        )

    def test_segment_targets_match_scene_contract_or_exact_plan_total(self) -> None:
        for targets, expected in (
            ((), [1334, 1333, 1333]),
            ((900, 1250, 1850), [900, 1250, 1850]),
            ((900, 1250), [1334, 1333, 1333]),
        ):
            grounding = ChapterWorkflowGrounding(
                message="[PLAN]", metadata={}, target_word_count=4000,
                scene_beats=("a", "b", "c"),
                segment_contracts=tuple(
                    {"scene_contract": {"target_word_count": n}} for n in targets
                ),
            )
            prompts = [ChapterWorkflow._segmented_draft_instruction(
                grounding=grounding, segment_index=i, previous_segment="上 场\n" * (i - 1),
            ) for i in range(1, 4)]
            self.assertEqual([n for _, n in prompts], expected)
            self.assertIn("chapter_remaining_to_target=3996", prompts[-1][0])
            self.assertNotIn("Do not stop before reaching", prompts[0][0])

    def test_overnight_scene_continues_completed_work_only_at_the_transition(self):
        grounding = ChapterWorkflowGrounding(
            message="[PLAN]", metadata={}, target_word_count=4000,
            scene_beats=("她把样品封好。", "过了一夜，她回到实验室检查样品。", "午后两人分头回家。"),
        )
        for i in range(1, 4):
            prompt, _ = ChapterWorkflow._segmented_draft_instruction(
                grounding=grounding, segment_index=i, previous_segment="样品已经封好。" if i > 1 else "",
            )
            self.assertEqual("隔夜后的实际状态" in prompt, i == 2)

    def test_only_the_planned_participant_scene_gets_identity_and_pov_guidance(self):
        from app.workflows.grounding import ChapterWorkflowGroundingService
        plan = SimpleNamespace(character_arcs=[
            SimpleNamespace(character_id="c2", character_name="秦禾", role="司簿", end_state="后文结局",
                            start_state="悄悄留副本", desire="保住账册"),
            SimpleNamespace(character_id="c3", character_name="江元", role="画师"),
        ])
        scenes = [SimpleNamespace(participant_ids=ids) for ids in (["c1"], ["c2", "c3"], ["c2"])]
        obligations = {"actionable_issues": [
            {"registry_id": "THREAD-CHAR-c2", "issue_type": "thread_introduction_due"},
            {"registry_id": "THREAD-CHAR-c3", "issue_type": "thread_resolution_due"},
        ]}
        assigned = ChapterWorkflowGroundingService._scene_introductions(plan, scenes, obligations)
        self.assertEqual(assigned, [[], [{"name": "秦禾", "role": "司簿",
                                        "start_state": "悄悄留副本", "desire": "保住账册"}], []])
        grounding = ChapterWorkflowGrounding(
            message="plan", metadata={}, target_word_count=4000, scene_beats=("A","B","C"),
            segment_contracts=tuple({"character_introductions": current,
                                     "scene_contract": {"pov_character_name": "徐照"}} for current in assigned),
        )
        for i in range(1, 4):
            prompt, _ = ChapterWorkflow._segmented_draft_instruction(
                grounding=grounding, segment_index=i, previous_segment="",
            )
            self.assertIn("本场视角人物是徐照", prompt)
            self.assertEqual("司簿" in prompt, i == 2)
            self.assertEqual("悄悄留副本" in prompt, i == 2)
            self.assertEqual("保住账册" in prompt, i == 2)
            self.assertNotIn("后文结局", prompt)
            self.assertNotIn("江元", prompt)

    def test_segment_budget_redistributes_by_remaining_dramatic_weight(self) -> None:
        from app.chapter_length import ChapterLength, SceneBudget
        length = ChapterLength.for_plan(4000, auto=True)
        weights = (1000, 1000, 2000)
        for prefix, target, aim, preferred, later in (
            (1600, 800, 883, 967, 1600), (700, 1100, 1183, 1267, 2200),
            (4801, 0, 0, 0, 0),
        ):
            with self.subTest(prefix=prefix):
                b = SceneBudget.for_prefix(length, weights, 2, prefix)
                self.assertEqual((b.target, b.aim, b.preferred, b.later), (target, aim, preferred, later))
                self.assertEqual(b.hard_remaining, max(0, 4800-prefix))
        bounded = ChapterLength.for_plan(4000, auto=True, maximum=4150)
        last = SceneBudget.for_prefix(bounded, weights, 3, 3797)
        self.assertEqual((last.target, last.preferred, last.later), (203, 353, 0))
        self.assertNotIn("给后续场景", last.guidance())

    def test_explicit_boundary_separates_minimum_writing_aim_and_absolute_maximum(self) -> None:
        from app.chapter_length import SceneBudget

        metadata = {
            "chapter_boundary_contract": {
                "minimum_non_whitespace_characters": 3300,
                "writing_aim_non_whitespace_characters": 4100,
                "preferred_maximum_non_whitespace_characters": 4500,
                "maximum_non_whitespace_characters": 8000,
            }
        }
        length = ChapterWorkflow._chapter_length(3300, metadata)
        self.assertEqual(
            (length.target, length.writing_aim, length.preferred_maximum, length.maximum),
            (3300, 4100, 4500, 8000),
        )
        budget = SceneBudget.for_prefix(length, (300,) * 11, 1, 0)
        self.assertEqual(
            (budget.target, budget.aim, budget.preferred, budget.later, budget.hard_remaining),
            (300, 373, 409, 3000, 8000),
        )
        self.assertIn("scene_writing_aim=373", budget.guidance())
        self.assertIn("scene_preferred_maximum=409", budget.guidance())

        repair_budget = length.revision_guidance("甲" * 2674, compact=False)
        self.assertIn("editing_aim=4100", repair_budget)
        self.assertIn("minimum_net_growth=626", repair_budget)
        self.assertIn("planned_net_growth=1426", repair_budget)
        self.assertIn("hard_maximum=8000", repair_budget)

        automatic = ChapterWorkflow._chapter_length(
            3300,
            {
                **metadata,
                "production_authorization": {"production_mode": "authorized_auto"},
            },
        )
        self.assertEqual(automatic.maximum, 8000)

    def test_auto_scene_prompt_uses_committed_prefix_and_preserves_contracts(self) -> None:
        from app.chapter_length import ChapterLength
        length = ChapterLength.for_plan(4000, auto=True)
        contracts = tuple({"scene_contract": {"target_word_count": n}} for n in (1000, 1000, 2000))
        grounding = ChapterWorkflowGrounding(
            message="[PLAN]", metadata={}, target_word_count=4000,
            scene_beats=("前场", "中场", "最后的决定"), segment_contracts=contracts,
        )
        for retry in ([], ["preserve_location"]):
            prompt, target = ChapterWorkflow._segmented_draft_instruction(
                grounding=grounding, segment_index=2, previous_segment="已 写\n"*800,
                length=length, validation_feedback=retry,
            )
            self.assertEqual(target, 800)
            self.assertIn("scene_writing_aim=883", prompt)
            self.assertIn("later_scenes_planned_characters=1600", prompt)
            self.assertIn("chapter_remaining_before_hard_maximum=3200", prompt)
        prompt, target = ChapterWorkflow._segmented_draft_instruction(
            grounding=grounding, segment_index=3, previous_segment="已"*4900, length=length,
        )
        self.assertEqual(target, 0)
        self.assertIn("最后的决定", prompt)
        self.assertIn("禁止跳场或截尾", prompt)
        self.assertEqual(contracts[1]["scene_contract"]["target_word_count"], 1000)

    def test_auto_production_catches_book_review_overrun_before_acceptance(self) -> None:
        report = ChapterWorkflow._parse_review(review_json(approved=True, score=95))
        for target, limit in ((4000, 4800), (7500, 8000)):
            grounding = ChapterWorkflowGrounding(
                message="[PLAN]", metadata={}, target_word_count=target,
            )
            metadata = {"production_authorization": {"production_mode": "authorized_auto"}}
            request = self._request(metadata=metadata)
            text = "".join(chr(0x5000 + i) for i in range(limit)) + "\n\t "
            self.assertEqual(ChapterWorkflow._quality_gate_reasons(
                report, [], request, text, grounding,
            ), [])
            reasons = ChapterWorkflow._quality_gate_reasons(
                report, [], request, text + "甲", grounding,
            )
            self.assertEqual(reasons, [
                f"chapter_boundary:content_length_above_boundary:{limit + 1}:{limit}"
            ])
            self.assertEqual(ChapterWorkflow._quality_gate_reasons(
                report, [], self._request(), text + "甲", grounding,
            ), [])
            rewrite = ChapterWorkflow._rewrite_instruction(
                text + "甲", report, [], 1, request, target_word_count=target,
                deterministic_gate_reasons=reasons,
            )
            self.assertIn(f'"maximum_non_whitespace_characters": {limit}', rewrite)
            self.assertIn("Compress the existing scenes", rewrite)
            if target == 4000:
                self.assertIn("preferred_maximum_non_whitespace_characters=4500", rewrite)

    async def test_quoted_counts_are_repaired_together_and_reviewed_again(self) -> None:
        original = "戏牌上就两个字：陈守山。\n“主顾认的就那六个字——‘绘景陈守山’。”"
        replacement = "戏牌上就三个字：陈守山。\n“主顾认的就那五个字——‘绘景陈守山’。”"
        manager = SimpleNamespace(execute=AsyncMock(side_effect=[
            make_result(agent="chapter", content=original),
            make_result(agent="review", content=review_json(approved=True)),
            make_result(agent="rewrite", content=replacement),
            make_result(agent="review", content=review_json(approved=True)),
        ]))
        result = await self._grounded_workflow(manager, target_word_count=30).run(self._request())
        self.assertTrue(result.quality_gate_passed, result.quality_gate_reasons)
        self.assertEqual(result.final_content, replacement)
        calls = manager.execute.await_args_list
        self.assertEqual([c.kwargs["agent_name"] for c in calls], ["chapter", "review", "rewrite", "review"])
        prompt = calls[2].kwargs["context"].instruction
        self.assertIn("quoted_character_count:两个字：陈守山:3", prompt)
        self.assertIn("quoted_character_count:六个字——‘绘景陈守山’:5", prompt)
        self.assertIn("保留姓名、署名与原话", prompt)
        self.assertIn(replacement, calls[3].kwargs["context"].instruction)

    async def test_auto_overrun_requires_a_complete_rewrite_and_second_review(self) -> None:
        original = "".join(chr(0x5000 + i) for i in range(4801))
        replacement = original[:4200]
        manager = SimpleNamespace(execute=AsyncMock(side_effect=[
            make_result(agent="chapter", content=original),
            make_result(agent="review", content=review_json(approved=True)),
            make_result(agent="rewrite", content=replacement),
            make_result(agent="review", content=review_json(approved=True)),
        ]))
        result = await self._grounded_workflow(manager, target_word_count=4000).run(
            self._request(metadata={"production_authorization": {"production_mode": "authorized_auto"}})
        )
        self.assertTrue(result.quality_gate_passed, result.quality_gate_reasons)
        self.assertEqual(result.final_content, replacement)
        calls = manager.execute.await_args_list
        self.assertEqual([c.kwargs["agent_name"] for c in calls], ["chapter", "review", "rewrite", "review"])
        self.assertIn("Compress the existing scenes", calls[2].kwargs["context"].instruction)
        self.assertIn(replacement, calls[3].kwargs["context"].instruction)

    def test_scene_handoff_allows_brief_replies_and_different_openings(self) -> None:
        from app.scene_engine.handoff import repeats_closing_dialogue

        quote = "“可单子上写的，只是缝。”"
        self.assertTrue(repeats_closing_dialogue("她说，" + quote, "\n" + quote + "\r\n他摇头。"))
        self.assertFalse(repeats_closing_dialogue("“嗯。”", "“嗯。”\n他摇头。"))
        self.assertFalse(repeats_closing_dialogue(quote, "“可单子上写的，只是线。”"))
        self.assertFalse(repeats_closing_dialogue(quote, "他摇头。\n" + quote))
        self.assertFalse(repeats_closing_dialogue(quote, quote + "她反问。"))

    def test_scene_handoff_only_flags_complete_repeated_narration(self) -> None:
        from app.scene_engine.handoff import repeats_closing_narration

        line = "闸板没有抬。"
        for prefix in ("", "井里一片漆黑。", "他没有应声。\r\n　"):
            self.assertTrue(repeats_closing_narration(prefix + line + "\n", "\n" + line + "石阶上有脚步声。"))
        for previous, candidate in (
            ("另一扇" + line, line), (line, "闸板没有抬起。"), (line, "井下很静。" + line),
            ("“" + line + "”", "“" + line + "”他又说了一遍。"), ("风停了。", "风停了。"),
            ("门外有人说：" + line, line), ("闸板没有抬", line),
        ):
            self.assertFalse(repeats_closing_narration(previous, candidate))

    async def test_scene_retry_handles_inserted_clauses_between_repeated_actions(self) -> None:
        from app.scene_engine.handoff import repeats_closing_narration

        close = "雨声又起，桥上送信的少年拖着脚一步步往前走。"
        replay = "雨声又起，桥边的灯晃了两下，送信的少年拖着脚一步步往前走。"
        self.assertTrue(repeats_closing_narration(close, replay))
        self.assertTrue(repeats_closing_narration(close.replace("桥上", ""), replay))
        for other in (
            replay.replace("雨声又起", "天色渐亮"), replay.replace("送信", "送水"),
            replay.replace("往前走", "往回走"), replay.replace("送信", "桥下送信"),
            replay.replace("桥边", "次日桥边"), replay.replace("桥边", "她想起桥边"),
            replay.replace("桥边", "假如桥边"), replay.replace("桥边", "又过了两天，桥边"),
            "她拿起伞。" + replay, "“" + replay + "”", replay.replace("。", "，却没走远。"),
        ):
            with self.subTest(other=other):
                self.assertFalse(repeats_closing_narration(close, other))
        self.assertFalse(repeats_closing_narration("雨声又起，他走了。", "雨声又起，门开了，他走了。"))
        prefix = "".join(chr(0x5000 + i) for i in range(1100)) + "。" + close
        ending = "".join(chr(0x6000 + i) for i in range(1100))
        manager = SimpleNamespace(execute=AsyncMock(side_effect=[
            make_result(agent="chapter", content=prefix),
            make_result(agent="chapter", content=replay + ending),
            make_result(agent="chapter", content=ending),
            make_result(agent="review", content=review_json(approved=True)),
        ]))
        result = await self._grounded_workflow(
            manager, target_word_count=2200, scene_beats=("a", "b"), segment_messages=("[1]", "[2]"),
        ).run(self._request(scene_retry_attempts=1))
        self.assertTrue(result.quality_gate_passed)
        self.assertNotIn(replay, result.draft)
        self.assertEqual(result.draft.count(close), 1)
        self.assertIn("repeated_scene_boundary_narration",
                      result.workflow_steps[1].metadata["scene_validation"]["violation_codes"])
        self.assertIn("插入", manager.execute.await_args_list[2].kwargs["context"].instruction)

    def test_rewrite_recognizes_replayed_actions_outside_repetition_category(self):
        for category, finding, expected in (
            ("pacing", "开头与上章结尾的对话几乎逐句重演。", True),
            ("prose_quality", "第二次出现时同义重复，没有新后果。", True),
            ("pacing", "收尾复述先前的决定。", True),
            ("prose_clarity", "连续两次原样作答，问答在原地打转。", True),
            ("pacing", "结尾推进太快。", False),
            ("prose_quality", "量词使用不当。", False),
        ):
            with self.subTest(finding=finding):
                review = ChapterWorkflow._parse_review(review_json(approved=False, issues=[
                    issue_payload(category=category, issue_id="ISSUE-001", issue=finding, evidence="重复。")
                ]))
                text = ChapterWorkflow._rewrite_instruction("甲" * 4000, review, [], 1, self._request(),
                                                            target_word_count=4000)
                self.assertEqual("保留一次完整的动作" in text, expected)

    def test_repetition_rewrite_preserves_the_single_cause_and_word_budget(self):
        for category in ("repetition", "continuity"):
            review = ChapterWorkflow._parse_review(review_json(
                approved=False, issues=[issue_payload(category=category, issue_id="ISSUE-001")],
            ))
            text = ChapterWorkflow._rewrite_instruction(
                "甲" * 3720, review, [], 1,
                self._request(metadata={"production_authorization": {"production_mode": "authorized_auto"}}),
                target_word_count=4000,
            )
            self.assertEqual("保留一次完整的动作" in text, category == "repetition")
            self.assertEqual("前章已完成" in text, category == "repetition")
            self.assertEqual("检查整章" in text, category == "repetition")
            self.assertIn("minimum_net_growth=280", text)

    async def test_repeated_dialogue_retries_only_current_scene_or_keeps_prefix(self) -> None:
        quote = "“可单子上写的，只是缝。”"
        prefix = "".join(chr(0x5000 + i) for i in range(1100)) + "他说，" + quote
        ending = "".join(chr(0x6000 + i) for i in range(1100))
        for recover in (True, False):
            results = [
                make_result(agent="chapter", content=prefix),
                make_result(agent="chapter", content=quote + "\n\n她没回答。"),
                make_result(agent="chapter", content=ending if recover else quote + "\n" + ending),
            ]
            if recover:
                results.append(make_result(agent="review", content=review_json(approved=True)))
            manager = SimpleNamespace(execute=AsyncMock(side_effect=results))
            result = await self._grounded_workflow(
                manager, target_word_count=2200, scene_beats=("a", "b"),
                segment_messages=("[1]", "[2]"),
            ).run(self._request(scene_retry_attempts=1))
            steps = [step for step in result.workflow_steps if step.stage == "draft"]
            self.assertEqual([s.metadata["segment_index"] for s in steps], [1, 2, 2])
            self.assertFalse(steps[1].metadata["scene_candidate_committed"])
            self.assertEqual(steps[1].metadata["segmented_continuation_calls"], 0)
            self.assertIn("repeated_scene_boundary_dialogue",
                          steps[1].metadata["scene_validation"]["violation_codes"])
            self.assertEqual(result.quality_gate_passed, recover)
            self.assertEqual(result.draft.count(quote), 1)
            if not recover:
                self.assertEqual(result.draft, prefix)
                self.assertEqual(result.metadata["termination_reason"], "scene_retry_budget_exhausted")

    async def test_deepseek_segment_calls_receive_reasoning_headroom(self) -> None:
        segments = tuple(
            "".join(
                chr(0x5000 + group * 1300 + index)
                for index in range(1200)
            )
            for group in range(2)
        )
        manager = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    make_result(agent="chapter", content=segments[0]),
                    make_result(agent="chapter", content=segments[1]),
                    make_result(
                        agent="review",
                        content=review_json(approved=True, score=95),
                    ),
                ]
            )
        )

        result = await self._grounded_workflow(
            manager,
            target_word_count=2200,
            scene_beats=("beat-1", "beat-2"),
            segment_messages=("[1]", "[2]"),
        ).run(
            self._request(
                provider="deepseek",
                chapter_plan_id="chapter-plan-2",
                chapter_plan_revision=1,
            )
        )

        self.assertTrue(result.quality_gate_passed)
        self.assertEqual(manager.execute.await_count, 3)
        self.assertEqual(
            [
                call.kwargs["context"].max_tokens
                for call in manager.execute.await_args_list[:2]
            ],
            [12000, 12000],
        )
        self.assertEqual(
            manager.execute.await_args_list[2].kwargs["context"].max_tokens,
            6000,
        )

    async def test_deepseek_truncated_scene_retry_uses_larger_budget(self) -> None:
        scene_one = "".join(
            f"第一场第{index}个动作推进调查并留下新的证据。"
            for index in range(90)
        )
        scene_two = "".join(
            f"第二场第{index}个动作改变局势并带来新的选择。"
            for index in range(90)
        )
        manager = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    make_result(
                        agent="chapter",
                        content="",
                        finish_reason="length",
                    ),
                    make_result(agent="chapter", content=scene_one),
                    make_result(agent="chapter", content=scene_two),
                    make_result(
                        agent="review",
                        content=review_json(approved=True, score=95),
                    ),
                ]
            )
        )

        result = await self._grounded_workflow(
            manager,
            target_word_count=2200,
            scene_beats=("beat-1", "beat-2"),
            segment_messages=("[1]", "[2]"),
        ).run(
            self._request(
                provider="deepseek",
                chapter_plan_id="chapter-plan-2",
                chapter_plan_revision=1,
            )
        )

        self.assertTrue(result.quality_gate_passed)
        self.assertEqual(manager.execute.await_count, 4)
        self.assertEqual(
            [
                call.kwargs["context"].max_tokens
                for call in manager.execute.await_args_list
            ],
            [12000, 24000, 12000, 6000],
        )

    async def test_failed_scene_continuation_keeps_valid_segment_candidate(
        self,
    ) -> None:
        """An optional top-up failure must not abort the whole chapter draft."""
        manager = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    make_result(agent="chapter", content="第一场发现异常。"),
                    RuntimeError("temporary chapter provider failure"),
                    make_result(
                        agent="chapter",
                        content="第二场带着证据离开。" + "乙" * 1200,
                    ),
                    make_result(
                        agent="review",
                        content=review_json(approved=True, score=95),
                    ),
                ]
            )
        )

        result = await self._grounded_workflow(
            manager,
            target_word_count=2200,
            scene_beats=("beat-1", "beat-2"),
            segment_messages=("[1]", "[2]"),
        ).run(
            self._request(
                chapter_plan_id="chapter-plan-2",
                chapter_plan_revision=1,
                auto_rewrite=False,
            )
        )

        self.assertEqual(result.status, "completed")
        self.assertFalse(result.quality_gate_passed)
        self.assertIn("第一场发现异常。", result.final_content)
        self.assertIn("第二场带着证据离开。", result.final_content)
        self.assertEqual(manager.execute.await_count, 4)
        first_scene = result.workflow_steps[0]
        self.assertEqual(first_scene.metadata["segmented_continuation_calls"], 0)
        self.assertEqual(
            first_scene.metadata["segmented_continuation_errors"],
            ["temporary chapter provider failure"],
        )

    def test_review_requires_world_rule_evidence_not_assumed_illegality(self) -> None:
        instruction = ChapterWorkflow._review_instruction(
            "她记录了旧文件上已经存在的刮改痕迹。",
            1, [], self._request(), 1,
        )
        self.assertIn("WORLD_RULE_EVIDENCE_CONTRACT", instruction)
        self.assertIn("pre-existing tampering is not a new modification", instruction)
        self.assertIn("actual contradiction must still block approval", instruction)
        self.assertIn("Set approved to false", instruction)

    async def test_scene_retry_does_not_commit_invalid_candidate(self) -> None:
        source_digest = "a" * 64
        first_contract = SceneContract(
            scene_id="scene-1",
            chapter_plan_id="chapter-plan-2",
            chapter_plan_revision=1,
            chapter_number=2,
            order=1,
            beat_id="beat-1",
            title="核对",
            pov_character_id="char-lan",
            participant_ids=["char-lan"],
            required_terms=["蓝色封条"],
            opening_state="开始",
            exit_state="发现",
            surface_objective="核对封条",
            turning_point="发现封条",
            required_changes=[
                {"change_type": "knowledge", "summary": "发现封条"}
            ],
            target_word_count=500,
            source_digest=source_digest,
        )
        second_contract = first_contract.model_copy(
            update={
                "scene_id": "scene-2",
                "order": 2,
                "beat_id": "beat-2",
                "required_terms": [],
                "opening_state": "发现",
                "exit_state": "离开",
            }
        )
        bad = "这一段没有满足场景要求。"
        good = (
            "岚看见蓝色封条，确认记录被动过。"
            + "".join(f"线索{i}在档案边缘留下不同刻痕。" for i in range(120))
        )
        second = (
            "岚带着证据离开档案室。"
            + "".join(f"门外{i}的风声逼近，新的决定必须立刻完成。" for i in range(120))
        )
        manager = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    make_result(agent="chapter", content=bad),
                    make_result(agent="chapter", content=good),
                    make_result(agent="chapter", content=second),
                    make_result(
                        agent="review",
                        content=review_json(approved=True, score=95),
                    ),
                ]
            )
        )
        workflow = self._grounded_workflow(
            manager,
            target_word_count=2200,
            scene_beats=("beat-1", "beat-2"),
            segment_messages=("[1]", "[2]"),
            segment_contracts=(
                {"scene_contract": first_contract.model_dump(mode="json")},
                {"scene_contract": second_contract.model_dump(mode="json")},
            ),
        )

        result = await workflow.run(
            self._request(
                chapter_plan_id="chapter-plan-2",
                chapter_plan_revision=1,
                scene_retry_attempts=1,
            )
        )

        self.assertTrue(result.quality_gate_passed)
        self.assertNotIn(bad, result.final_content)
        self.assertIn(good, result.final_content)
        self.assertEqual(manager.execute.await_count, 4)
        self.assertFalse(result.workflow_steps[0].metadata["scene_candidate_committed"])
        self.assertTrue(result.workflow_steps[1].metadata["scene_candidate_committed"])
        self.assertEqual(result.workflow_steps[0].metadata["scene_retry_index"], 0)
        self.assertEqual(result.workflow_steps[1].metadata["scene_retry_index"], 1)

    def test_segment_contract_blocks_missing_forbidden_and_future_terms(
        self,
    ) -> None:
        grounding = ChapterWorkflowGrounding(
            message="[PLAN]",
            metadata={"chapter_number": 2},
            scene_beats=("beat-1", "beat-2"),
            segment_contracts=(
                {
                    "required_terms": ["金红命纹"],
                    "forbidden_terms": ["旧开场"],
                },
                {
                    "reserved_terms": ["幽冥谷坐标"],
                },
            ),
        )

        violations = ChapterWorkflow._segment_contract_violations(
            grounding,
            1,
            "旧开场提前写出了幽冥谷坐标。",
        )

        self.assertEqual(
            violations,
            [
                "missing_required_term:金红命纹",
                "forbidden_term:旧开场",
                "future_term_leakage:幽冥谷坐标",
            ],
        )

    def test_continuation_overlap_is_trimmed_before_append(self) -> None:
        overlap = "暮色压低城墙他握紧密钥继续走向尚未开启的北门"
        existing = "不可重复的章节开头。" + overlap
        continuation = (
            "  暮色压低城墙 他握紧密钥继续走向尚未开启的北门\n"
            "守门人终于说出新的通行暗号。"
        )

        trimmed, overlap_characters = (
            ChapterWorkflow._trim_continuation_overlap(
                existing,
                continuation,
            )
        )

        self.assertEqual(
            trimmed,
            "守门人终于说出新的通行暗号。",
        )
        self.assertEqual(
            overlap_characters,
            ChapterWorkflow._content_character_count(overlap),
        )

    def test_continuation_meta_note_is_removed_before_append(self) -> None:
        combined, _, appended, _, _ = (
            ChapterWorkflow._append_continuation_without_repetition(
                "已有正文。",
                (
                    "新的因果动作继续推进。\n\n"
                    "（注：当前段落已达到目标字符数）"
                ),
            )
        )

        self.assertEqual(combined, "已有正文。\n\n新的因果动作继续推进。")
        self.assertEqual(appended, 11)

    def test_intra_chapter_repetition_cleanup_removes_later_copy(
        self,
    ) -> None:
        repeated = "".join(chr(0x5000 + index) for index in range(90))
        content = (
            "不可重复的开场。"
            + repeated
            + "\n\n场景发生新的变化。\n\n"
            + repeated
            + "\n\n不可重复的结尾。"
        )

        cleaned, occurrences, removed_characters = (
            ChapterWorkflow._remove_intra_chapter_repetition(content)
        )

        self.assertEqual(occurrences, 1)
        self.assertEqual(removed_characters, 90)
        self.assertEqual(cleaned.count(repeated), 1)
        self.assertIsNone(
            ChapterWorkflow._intra_chapter_repetition(cleaned)
        )

    async def test_short_continuations_continue_within_one_revision(self) -> None:
        draft = "".join(chr(0x4E00 + index) for index in range(100))
        overlap = draft[-30:]
        first_new = "".join(chr(0x5100 + index) for index in range(60))
        second_new = "".join(chr(0x5200 + index) for index in range(80))
        manager = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    make_result(agent="chapter", content=draft),
                    make_result(
                        agent="review",
                        content=review_json(approved=True, score=95),
                    ),
                    make_result(
                        agent="rewrite",
                        content=overlap + first_new,
                    ),
                    make_result(agent="rewrite", content=second_new),
                    make_result(
                        agent="review",
                        content=review_json(approved=True, score=95),
                    ),
                ]
            )
        )

        result = await self._grounded_workflow(
            manager,
            target_word_count=240,
        ).run(
            self._request(
                chapter_plan_id="chapter-plan-2",
                chapter_plan_revision=1,
                max_revision_rounds=1,
            )
        )

        first_version = draft + "\n\n" + first_new
        final_version = first_version + "\n\n" + second_new
        self.assertEqual(result.status, "completed")
        self.assertTrue(result.quality_gate_passed)
        self.assertEqual(result.revision_rounds, 1)
        self.assertEqual(result.final_content, final_version)
        self.assertEqual(manager.execute.await_count, 5)
        self.assertEqual(result.workflow_steps[2].content, first_version)
        self.assertEqual(result.workflow_steps[3].content, final_version)
        self.assertEqual(result.workflow_steps[2].attempt_index, 1)
        self.assertEqual(result.workflow_steps[3].attempt_index, 2)
        self.assertEqual(
            result.workflow_steps[2].metadata[
                "trimmed_overlap_non_whitespace_characters"
            ],
            30,
        )
        self.assertEqual(
            result.workflow_steps[2].metadata[
                "appended_non_whitespace_characters"
            ],
            60,
        )
        self.assertEqual(
            result.workflow_steps[3].metadata[
                "appended_non_whitespace_characters"
            ],
            80,
        )
        first_context = manager.execute.await_args_list[2].kwargs["context"]
        second_context = manager.execute.await_args_list[3].kwargs["context"]
        self.assertIn(
            "target_additional_non_whitespace_characters=140",
            first_context.instruction,
        )
        self.assertIn(
            "target_additional_non_whitespace_characters=80",
            second_context.instruction,
        )

    def test_continuation_expansion_is_disabled_by_explicit_boundary(self) -> None:
        report = ChapterWorkflow._parse_review(
            review_json(approved=True, score=95),
            chapter_number=3,
        )

        self.assertTrue(
            ChapterWorkflow._can_expand_by_continuation(
                report,
                [],
                [],
                ["content_length_below_target:100:250"],
                content_character_count=100,
                target_word_count=250,
            )
        )
        self.assertFalse(
            ChapterWorkflow._can_expand_by_continuation(
                report,
                [],
                [],
                ["content_length_below_target:100:250"],
                content_character_count=100,
                target_word_count=250,
                explicit_boundary_contract=True,
            )
        )

    async def test_boundary_contract_skips_stagnation_continuation_recovery(
        self,
    ) -> None:
        shared_evidence = "她仍在核对。"
        draft = shared_evidence + "初稿" * 60
        rewrite_one = shared_evidence + "第一轮修订" * 55 + "调查目标转向账户持有人。"
        rewrite_two = shared_evidence + "第二轮修订" * 55 + "调查目标——账户持有人。"
        issue = issue_payload(
            issue_id="ISSUE-BOUNDARY-001",
            category="plot_logic",
            issue="The chapter needs a clearer causal transition.",
            evidence=shared_evidence,
            recommendation="Add the transition before the terminal closing state.",
        )
        rejected_review = review_json(
            approved=False,
            issues=[issue],
            score=95,
        )
        manager = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    make_result(agent="chapter", content=draft),
                    make_result(agent="review", content=rejected_review),
                    make_result(agent="rewrite", content=rewrite_one),
                    make_result(agent="review", content=rejected_review),
                    make_result(agent="rewrite", content=rewrite_two),
                    make_result(agent="review", content=rejected_review),
                ]
            )
        )

        result = await self._grounded_workflow(
            manager,
            target_word_count=250,
        ).run(
            self._request(
                chapter_plan_id="chapter-plan-3",
                chapter_plan_revision=1,
                max_revision_rounds=2,
                metadata={
                    "chapter_boundary_contract": {
                        "closing_markers": ["调查目标转向账户持有人"],
                        "closing_marker_alternatives": ["调查目标——账户持有人"],
                        "closing_must_be_terminal": True,
                    }
                },
            )
        )

        self.assertEqual(result.status, "max_revisions_reached")
        self.assertEqual(manager.execute.await_count, 6)
        self.assertFalse(
            any(
                step.metadata.get("rewrite_mode")
                == "stagnation_recovery_continuation"
                for step in result.workflow_steps
            )
        )

    async def test_appended_content_cleans_meta_then_runs_gates(self) -> None:
        draft = "".join(chr(0x5300 + index) for index in range(100))
        repeated = "".join(chr(0x5400 + index) for index in range(90))
        fresh_continuation = "".join(
            chr(0x5500 + index) for index in range(60)
        )
        continuation = (
            "**Revised Chapter:**\n"
            + repeated
            + "\n\n"
            + repeated
        )
        manager = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    make_result(agent="chapter", content=draft),
                    make_result(
                        agent="review",
                        content=review_json(approved=True, score=95),
                    ),
                    make_result(agent="rewrite", content=continuation),
                    make_result(
                        agent="rewrite",
                        content=fresh_continuation,
                    ),
                    make_result(
                        agent="review",
                        content=review_json(approved=True, score=95),
                    ),
                ]
            )
        )

        result = await self._grounded_workflow(
            manager,
            target_word_count=250,
        ).run(
            self._request(
                chapter_plan_id="chapter-plan-2",
                chapter_plan_revision=1,
                max_revision_rounds=1,
            )
        )

        self.assertEqual(result.status, "completed")
        self.assertTrue(result.quality_gate_passed)
        self.assertNotIn(
            "content_length_below_target",
            "\n".join(result.quality_gate_reasons),
        )
        self.assertNotIn("meta_output_detected", result.quality_gate_reasons)
        self.assertFalse(
            any(
                reason.startswith("intra_chapter_repetition:")
                for reason in result.quality_gate_reasons
            )
        )
        self.assertEqual(
            result.workflow_steps[3].content,
            result.final_content,
        )
        self.assertEqual(
            result.workflow_steps[2].metadata[
                "post_append_repetition_cleanup_occurrences"
            ],
            1,
        )

    async def test_repetition_cleanup_then_continuation_can_pass(
        self,
    ) -> None:
        draft = "".join(chr(0x5600 + index) for index in range(100))
        repeated = "".join(chr(0x5700 + index) for index in range(90))
        fresh_continuation = "".join(
            chr(0x5800 + index) for index in range(80)
        )
        manager = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    make_result(agent="chapter", content=draft),
                    make_result(
                        agent="review",
                        content=review_json(approved=True, score=95),
                    ),
                    make_result(
                        agent="rewrite",
                        content=repeated + "\n\n" + repeated,
                    ),
                    make_result(
                        agent="rewrite",
                        content=fresh_continuation,
                    ),
                    make_result(
                        agent="review",
                        content=review_json(approved=True, score=95),
                    ),
                ]
            )
        )

        result = await self._grounded_workflow(
            manager,
            target_word_count=250,
        ).run(
            self._request(
                chapter_plan_id="chapter-plan-2",
                chapter_plan_revision=1,
                max_revision_rounds=2,
            )
        )

        self.assertEqual(result.status, "completed")
        self.assertTrue(result.quality_gate_passed)
        self.assertEqual(result.revision_rounds, 1)
        self.assertEqual(manager.execute.await_count, 5)
        self.assertIsNone(
            ChapterWorkflow._intra_chapter_repetition(
                result.final_content
            )
        )
        self.assertGreaterEqual(
            ChapterWorkflow._content_character_count(
                result.final_content
            ),
            250,
        )
        self.assertEqual(
            result.workflow_steps[2].metadata[
                "post_append_repetition_cleanup_occurrences"
            ],
            1,
        )
        final_rewrite_step = result.workflow_steps[-2]
        self.assertTrue(
            final_rewrite_step.metadata[
                "deterministic_repetition_cleanup_applied"
            ]
        )

    async def test_cleanup_compensation_can_exceed_four_continuation_calls(
        self,
    ) -> None:
        draft = "".join(chr(0x5C00 + index) for index in range(100))
        repeated_segments = [
            "".join(
                chr(0x5D00 + group * 0x100 + index)
                for index in range(90)
            )
            for group in range(4)
        ]
        fresh_continuation = "".join(
            chr(0x6200 + index) for index in range(90)
        )
        manager = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    make_result(agent="chapter", content=draft),
                    make_result(
                        agent="review",
                        content=review_json(approved=True, score=95),
                    ),
                    *[
                        make_result(
                            agent="rewrite",
                            content=segment + "\n\n" + segment,
                        )
                        for segment in repeated_segments
                    ],
                    make_result(
                        agent="rewrite",
                        content=fresh_continuation,
                    ),
                    make_result(
                        agent="review",
                        content=review_json(approved=True, score=95),
                    ),
                ]
            )
        )

        result = await self._grounded_workflow(
            manager,
            target_word_count=550,
        ).run(
            self._request(
                chapter_plan_id="chapter-plan-2",
                chapter_plan_revision=1,
                max_revision_rounds=1,
            )
        )

        self.assertEqual(result.status, "completed")
        self.assertTrue(result.quality_gate_passed)
        self.assertEqual(manager.execute.await_count, 8)
        self.assertIsNone(
            ChapterWorkflow._intra_chapter_repetition(
                result.final_content
            )
        )
        self.assertGreaterEqual(
            ChapterWorkflow._content_character_count(result.final_content),
            550,
        )
        for continuation_step in result.workflow_steps[2:6]:
            self.assertEqual(
                continuation_step.metadata[
                    "post_append_repetition_cleanup_occurrences"
                ],
                1,
            )
            self.assertEqual(
                continuation_step.metadata[
                    "net_appended_non_whitespace_characters"
                ],
                90,
            )
        compensation_step = result.workflow_steps[6]
        self.assertEqual(compensation_step.metadata["continuation_call"], 5)
        self.assertEqual(
            compensation_step.metadata["maximum_continuation_calls"],
            8,
        )

    async def test_rejected_duplicate_continuation_changes_next_prompt(
        self,
    ) -> None:
        draft = "".join(chr(0x6300 + index) for index in range(600))
        rejected_duplicate = draft[:90]
        fresh_continuation = "".join(
            chr(0x6600 + index) for index in range(150)
        )
        manager = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    make_result(agent="chapter", content=draft),
                    make_result(
                        agent="review",
                        content=review_json(approved=True, score=95),
                    ),
                    make_result(
                        agent="rewrite",
                        content=rejected_duplicate,
                    ),
                    make_result(
                        agent="rewrite",
                        content=fresh_continuation,
                    ),
                    make_result(
                        agent="review",
                        content=review_json(approved=True, score=95),
                    ),
                ]
            )
        )

        result = await self._grounded_workflow(
            manager,
            target_word_count=750,
        ).run(
            self._request(
                chapter_plan_id="chapter-plan-2",
                chapter_plan_revision=1,
                max_revision_rounds=1,
            )
        )

        self.assertEqual(result.status, "completed")
        self.assertTrue(result.quality_gate_passed)
        self.assertEqual(manager.execute.await_count, 5)
        first_context = manager.execute.await_args_list[2].kwargs["context"]
        retry_context = manager.execute.await_args_list[3].kwargs["context"]
        self.assertNotIn(
            "DUPLICATE_RETRY_CONTRACT",
            first_context.instruction,
        )
        self.assertIn(
            "DUPLICATE_RETRY_CONTRACT",
            retry_context.instruction,
        )
        self.assertIn(
            "previous_duplicate_attempts=1",
            retry_context.instruction,
        )
        self.assertNotIn(rejected_duplicate, retry_context.instruction)
        self.assertIn(
            "required_progression_strategy=advance a consequential dialogue",
            retry_context.instruction,
        )
        self.assertEqual(first_context.temperature, 0.5)
        self.assertEqual(retry_context.temperature, 0.65)

    async def test_stagnated_short_full_rewrite_uses_continuation_recovery(
        self,
    ) -> None:
        draft = "".join(chr(0x5900 + index) for index in range(100))
        revised = "".join(chr(0x5A00 + index) for index in range(150))
        continuation = "".join(
            chr(0x5B00 + index) for index in range(120)
        )
        issue = issue_payload(
            issue_id="ISSUE-001",
            category="world_rule",
            issue="The consequence of overusing the sigil is unclear.",
            evidence=draft[:2],
            recommendation=(
                "Show the character suffering the established consequence."
            ),
        )
        revised_issue = {**issue, "evidence": revised[:2]}
        manager = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    make_result(agent="chapter", content=draft),
                    make_result(
                        agent="review",
                        content=review_json(
                            approved=True,
                            issues=[issue],
                            score=95,
                        ),
                    ),
                    make_result(agent="rewrite", content=revised),
                    make_result(
                        agent="review",
                        content=review_json(
                            approved=True,
                            issues=[revised_issue],
                            score=95,
                        ),
                    ),
                    make_result(agent="rewrite", content=revised),
                    make_result(agent="rewrite", content=continuation),
                    make_result(
                        agent="review",
                        content=review_json(approved=True, score=95),
                    ),
                ]
            )
        )

        result = await self._grounded_workflow(
            manager,
            target_word_count=250,
        ).run(
            self._request(
                chapter_plan_id="chapter-plan-2",
                chapter_plan_revision=1,
                max_revision_rounds=2,
            )
        )

        self.assertEqual(result.status, "completed")
        self.assertTrue(result.quality_gate_passed)
        self.assertEqual(result.revision_rounds, 2)
        self.assertEqual(manager.execute.await_count, 7)
        recovery_step = result.workflow_steps[-2]
        self.assertEqual(
            recovery_step.metadata["rewrite_mode"],
            "stagnation_recovery_continuation",
        )
        self.assertIn(
            "REQUIRED_REPAIRS_BEGIN",
            manager.execute.await_args_list[5]
            .kwargs["context"]
            .instruction,
        )
        self.assertIn(
            "ISSUE-001",
            manager.execute.await_args_list[5]
            .kwargs["context"]
            .instruction,
        )

    async def test_short_full_rewrite_uses_continuation_recovery_even_when_new(
        self,
    ) -> None:
        draft = "".join(chr(0x6A00 + index) for index in range(120))
        short_rewrite = "".join(chr(0x6B00 + index) for index in range(90))
        short_rewrite_round_two = "".join(
            chr(0x6D00 + index) for index in range(90)
        )
        continuation = "".join(chr(0x6C00 + index) for index in range(220))
        issue = issue_payload(
            issue_id="ISSUE-001",
            category="pacing",
            issue="The chapter needs a concrete consequence.",
            evidence=draft[:2],
            recommendation="Show the consequence before ending the scene.",
        )
        short_rewrite_issue = {
            **issue,
            "evidence": short_rewrite[:2],
        }
        manager = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    make_result(agent="chapter", content=draft),
                    make_result(
                        agent="review",
                        content=review_json(
                            approved=True,
                            issues=[issue],
                            score=95,
                        ),
                    ),
                    make_result(agent="rewrite", content=short_rewrite),
                    make_result(
                        agent="review",
                        content=review_json(
                            approved=True,
                            issues=[short_rewrite_issue],
                            score=95,
                        ),
                    ),
                    make_result(
                        agent="rewrite",
                        content=short_rewrite_round_two,
                    ),
                    make_result(agent="rewrite", content=continuation),
                    make_result(
                        agent="review",
                        content=review_json(approved=True, score=95),
                    ),
                ]
            )
        )

        result = await self._grounded_workflow(
            manager,
            target_word_count=250,
        ).run(
            self._request(
                chapter_plan_id="chapter-plan-2",
                chapter_plan_revision=1,
                max_revision_rounds=2,
            )
        )

        self.assertEqual(result.status, "completed")
        self.assertTrue(result.quality_gate_passed)
        self.assertEqual(manager.execute.await_count, 7)
        self.assertTrue(result.final_content)
        self.assertIn(continuation, result.final_content)
        self.assertTrue(
            any(
                step.metadata.get("rewrite_mode")
                == "stagnation_recovery_continuation"
                for step in result.workflow_steps
            )
        )

    async def test_full_rewrite_removes_meta_labels_and_repeated_passages(
        self,
    ) -> None:
        draft = "".join(chr(0x6E00 + index) for index in range(260))
        clean_rewrite = "".join(
            chr(0x7000 + index) for index in range(260)
        )
        repeated_rewrite = (
            "（新增段落）\n\n"
            + clean_rewrite
            + "\n\n"
            + clean_rewrite
        )
        issue = issue_payload(
            issue_id="ISSUE-001",
            category="pacing",
            issue="The scene needs a concrete consequence.",
            evidence=draft[:2],
            recommendation="Show the consequence before the ending.",
        )
        manager = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    make_result(agent="chapter", content=draft),
                    make_result(
                        agent="review",
                        content=review_json(
                            approved=True,
                            issues=[issue],
                            score=95,
                        ),
                    ),
                    make_result(agent="rewrite", content=repeated_rewrite),
                    make_result(
                        agent="review",
                        content=review_json(approved=True, score=95),
                    ),
                ]
            )
        )

        result = await self._grounded_workflow(
            manager,
            target_word_count=250,
        ).run(
            self._request(
                chapter_plan_id="chapter-plan-2",
                chapter_plan_revision=1,
                max_revision_rounds=1,
            )
        )

        self.assertEqual(result.status, "completed")
        self.assertTrue(result.quality_gate_passed)
        self.assertEqual(result.final_content, clean_rewrite)
        self.assertNotIn("新增段落", result.final_content)
        cleanup_step = result.workflow_steps[-2]
        self.assertEqual(
            cleanup_step.metadata["rewrite_mode"],
            "deterministic_repetition_cleanup",
        )
        self.assertEqual(
            cleanup_step.metadata["removed_repetition_occurrences"],
            1,
        )

    async def test_intra_chapter_repetition_and_meta_output_block_high_scores(
        self,
    ) -> None:
        repeated = (
            "他推开石门，看见火光沿墙逐盏亮起，随即决定独自穿过长廊。"
            "身后的同伴叫住他，他却只留下约定的暗号，继续走向钟楼。"
            "钟声落下之前，他必须找到藏在顶层的名单并决定是否公开真相。"
        )
        content = "**Revised Chapter:**\n\n" + repeated + "\n\n" + repeated
        manager = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    make_result(agent="chapter", content=content),
                    make_result(
                        agent="review",
                        content=review_json(approved=True, score=95),
                    ),
                ]
            )
        )

        result = await self._grounded_workflow(
            manager,
            target_word_count=0,
        ).run(
            self._request(
                chapter_plan_id="chapter-plan-2",
                chapter_plan_revision=1,
                auto_rewrite=False,
            )
        )

        self.assertFalse(result.quality_gate_passed)
        self.assertTrue(
            any(
                reason.startswith("intra_chapter_repetition:")
                for reason in result.quality_gate_reasons
            )
        )
        self.assertNotIn("meta_output_detected", result.quality_gate_reasons)
        self.assertGreaterEqual(
            result.metadata["intra_chapter_repetition"]["character_count"],
            80,
        )
        self.assertIsNone(result.metadata["meta_output_prefix"])
        self.assertNotIn("Revised Chapter", result.final_content)

    def test_explicit_deadline_follows_scene_top_up_and_review_without_disclosing_outcome(self):
        state = "第6章次日收工前，证人交还凭证。"
        plan = ChapterWorkflowGrounding(
            message="[PLAN]", metadata={}, scene_beats=("等船。", "证人交还凭证。"),
            target_word_count=3200, closing_state=state,
        )
        draft, _ = ChapterWorkflow._segmented_draft_instruction(
            grounding=plan, segment_index=1, previous_segment="",
        )
        extra = ChapterWorkflow._segmented_continuation_instruction(
            grounding=plan, segment_index=1, segment_content="她在河边。", segment_target=900,
            continuation_call=1,
        )
        for text in (draft, extra):
            self.assertIn("结尾时收工尚未发生", text)
            self.assertNotIn("交还凭证", text)
            self.assertNotIn("approved=false", text)
        review = ChapterWorkflow._review_instruction("她关上窗。", 0, [], self._request(), closing_state=state)
        self.assertIn("核对有无已经结束当天工作", review)
        self.assertIn("若正文已越界", review)
        self.assertTrue(review.endswith("CHAPTER_BEGIN\n她关上窗。\nCHAPTER_END"))
        for text in ("当日收工后，回家。", "她站在众人面前，等待消息。", "收工前的担心已消失。",
                     "同日午后，回想开船前的那场雨。", "入夜前后，获悉消息。", "前一日。", ""):
            self.assertEqual(ChapterWorkflow._closing_deadline(text), "")
        for text in ("入夜前，仍未启程。", "第3章收工后一夜过去、次日清早到当日入夜前，船还没来。"):
            self.assertIn("入夜尚未发生", ChapterWorkflow._closing_deadline(text))

    def test_chapter_timing_keeps_only_whole_applicable_states(self):
        from dataclasses import replace

        first = "前夜尚未离港。" + "岸上有人。" * 50 + "不得换日。"
        last = "船离岸前，证人交还凭证。"
        plan = ChapterWorkflowGrounding(
            message="[PLAN]", metadata={}, scene_beats=("a", "b", "c"),
            opening_state=first, closing_state=last,
        )
        for index, opening, closing in [(1, True, False), (2, False, False), (3, False, True),
                                       (None, True, True)]:
            text = ChapterWorkflow._chapter_timing(plan, segment_index=index, review=False)
            self.assertEqual(first in text, opening)
            self.assertEqual(last in text, closing)
            self.assertEqual(bool(text), opening or closing)
        single = replace(plan, scene_beats=("a",))
        text = ChapterWorkflow._chapter_timing(single, segment_index=1, review=True)
        self.assertIn(first, text)
        self.assertIn(last, text)
        self.assertIn("仍按重大连续性问题退回", text)
        oversized = replace(plan, opening_state=first * 8)
        self.assertEqual(ChapterWorkflow._chapter_timing(oversized, segment_index=1, review=False), "")

    async def test_previous_accepted_ending_has_reserved_handoff_context(
        self,
    ) -> None:
        accepted = (
            "PREVIOUS-OPENING-MARKER"
            + "中段状态持续推进。" * 160
            + "柜门别开。"
            + "收拾工具。" * 112
            + "PREVIOUS-ENDING-MARKER"
        )
        manager = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    make_result(
                        agent="chapter",
                        content="新章从上一章的最终选择之后继续推进。",
                    ),
                    make_result(
                        agent="review",
                        content=review_json(approved=True, score=95),
                    ),
                ]
            )
        )

        result = await self._grounded_workflow(
            manager,
            target_word_count=0,
            accepted=((1, accepted),),
        ).run(
            self._request(
                chapter_plan_id="chapter-plan-2",
                chapter_plan_revision=1,
                auto_rewrite=False,
            )
        )

        self.assertTrue(result.quality_gate_passed)
        for call in manager.execute.await_args_list:
            context = call.kwargs["context"]
            handoff = next(
                message
                for message in context.messages
                if message.metadata.get("source")
                == "accepted_manuscript_handoff"
            )
            self.assertIn("PREVIOUS-ENDING-MARKER", handoff.content)
            self.assertIn("柜门别开。", handoff.content)
            self.assertNotIn("PREVIOUS-OPENING-MARKER", handoff.content)
            self.assertEqual(
                context.metadata["previous_chapter_handoff_chapter_number"],
                1,
            )
            self.assertLessEqual(
                context.metadata["previous_chapter_handoff_chars"],
                ChapterWorkflow._previous_chapter_handoff_chars,
            )
            self.assertIn("reference-only", handoff.content)
        review_context = manager.execute.await_args_list[1].kwargs["context"]
        self.assertIn(
            "OPENING_CONTINUITY_CONTRACT",
            review_context.instruction,
        )
        self.assertIn(
            "CANDIDATE_FACT_ENTITY_ID_CONTRACT",
            review_context.instruction,
        )
        self.assertIn(
            "CHAPTER_PLAN_REVIEW_AUTHORITY",
            review_context.instruction,
        )
        self.assertIn(
            "CHAPTER_PLAN_BOUNDARY_AND_PADDING_CONTRACT",
            review_context.instruction,
        )

    async def test_immutable_evidence_contract_is_high_priority_grounding_context(
        self,
    ) -> None:
        manager = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    make_result(
                        agent="chapter",
                        content="主角只用扫描仪记录铜铃的既有刻痕。",
                    ),
                    make_result(
                        agent="review",
                        content=review_json(approved=True, score=95),
                    ),
                ]
            )
        )

        result = await self._grounded_workflow(
            manager,
            target_word_count=0,
        ).run(
            self._request(
                metadata={"immutable_evidence_contract": "observe_only_v1"},
                chapter_plan_id="chapter-plan-2",
                chapter_plan_revision=1,
                auto_rewrite=False,
            )
        )

        self.assertTrue(result.quality_gate_passed)
        context = manager.execute.await_args_list[0].kwargs["context"]
        contract = next(
            message
            for message in context.messages
            if message.metadata.get("source") == "immutable_evidence_contract"
        )
        self.assertEqual(contract.metadata["priority"], "P0.2")
        self.assertIn("Never touch, pick up", contract.content)
        self.assertIn("observation-only interpretation", contract.content)

    async def test_immutable_evidence_contract_blocks_current_mutation(
        self,
    ) -> None:
        manager = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    make_result(
                        agent="chapter",
                        content="她伸手触碰铜铃，又把铜铃放回原位。",
                    ),
                    make_result(
                        agent="review",
                        content=review_json(approved=True, score=95),
                    ),
                ]
            )
        )

        result = await self._grounded_workflow(
            manager,
            target_word_count=0,
        ).run(
            self._request(
                metadata={"immutable_evidence_contract": "observe_only_v1"},
                chapter_plan_id="chapter-plan-2",
                chapter_plan_revision=1,
                auto_rewrite=False,
            )
        )

        self.assertFalse(result.quality_gate_passed)
        self.assertFalse(result.review_report.approved)
        immutable_issue = next(
            issue
            for issue in result.review_report.issues
            if issue.category == "world_rule"
            and "immutable evidence" in issue.issue
        )
        self.assertIn(
            "触碰,放回",
            immutable_issue.evidence,
        )

    async def test_immutable_evidence_contract_allows_observation_and_history(
        self,
    ) -> None:
        manager = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    make_result(
                        agent="chapter",
                        content=(
                            "她用扫描仪记录铜铃的既有刻痕，发现此前有人触碰过。"
                        ),
                    ),
                    make_result(
                        agent="review",
                        content=review_json(approved=True, score=95),
                    ),
                ]
            )
        )

        result = await self._grounded_workflow(
            manager,
            target_word_count=0,
        ).run(
            self._request(
                metadata={"immutable_evidence_contract": "observe_only_v1"},
                chapter_plan_id="chapter-plan-2",
                chapter_plan_revision=1,
                auto_rewrite=False,
            )
        )

        self.assertTrue(result.quality_gate_passed)
        self.assertTrue(result.review_report.approved)

    async def test_immutable_evidence_contract_allows_unrelated_prop_action(
        self,
    ) -> None:
        manager = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    make_result(
                        agent="chapter",
                        content=(
                            "陈馆长重新拿起红笔，问起人事档案的负责人。"
                            "审计页写着：操作类型：记录修改。"
                        ),
                    ),
                    make_result(
                        agent="review",
                        content=review_json(approved=True, score=95),
                    ),
                ]
            )
        )

        result = await self._grounded_workflow(
            manager,
            target_word_count=0,
        ).run(
            self._request(
                metadata={"immutable_evidence_contract": "observe_only_v1"},
                chapter_plan_id="chapter-plan-2",
                chapter_plan_revision=1,
                auto_rewrite=False,
            )
        )

        self.assertTrue(result.quality_gate_passed)
        self.assertTrue(result.review_report.approved)

    async def test_immutable_evidence_contract_allows_historical_audit_action(
        self,
    ) -> None:
        manager = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    make_result(
                        agent="chapter",
                        content=(
                            "只读审计记录显示，03:41:19 的操作类型为记录修改。"
                            "同一权限账户改写了事故档案借阅记录。"
                        ),
                    ),
                    make_result(
                        agent="review",
                        content=review_json(approved=True, score=95),
                    ),
                ]
            )
        )

        result = await self._grounded_workflow(
            manager,
            target_word_count=0,
        ).run(
            self._request(
                metadata={"immutable_evidence_contract": "observe_only_v1"},
                chapter_plan_id="chapter-plan-2",
                chapter_plan_revision=1,
                auto_rewrite=False,
            )
        )

        self.assertTrue(result.quality_gate_passed)
        self.assertTrue(result.review_report.approved)

    async def test_immutable_evidence_contract_allows_read_only_change_history(
        self,
    ) -> None:
        manager = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    make_result(
                        agent="chapter",
                        content=(
                            "她在只读界面检索账户字段的修改记录，"
                            "第一条是历史审计条目。"
                        ),
                    ),
                    make_result(
                        agent="review",
                        content=review_json(approved=True, score=95),
                    ),
                ]
            )
        )

        result = await self._grounded_workflow(
            manager,
            target_word_count=0,
        ).run(
            self._request(
                metadata={"immutable_evidence_contract": "observe_only_v1"},
                chapter_plan_id="chapter-plan-2",
                chapter_plan_revision=1,
                auto_rewrite=False,
            )
        )

        self.assertTrue(result.quality_gate_passed)
        self.assertTrue(result.review_report.approved)

    async def test_paraphrased_previous_opening_blocks_high_scores(
        self,
    ) -> None:
        accepted = (
            "青铜鼎蒸腾的雾气突然凝滞，我听见自己骨骼深处传来细碎的裂帛声。"
            "指尖抚过腰间玉佩，那枚刻着混沌纹路的玉坠正在发烫。"
            "三日前在幽冥谷深处截断命运线时，命纹术已经抽空灵脉。"
            "\n\n上一章随后发生了许多不同事件，并以一个尚未解决的选择结束。"
        )
        current = (
            "青铜鼎的雾气在子时凝滞成冰晶，我听见骨骼深处传来细碎的裂帛声。"
            "指尖抚过腰间玉佩，那枚被封印的命纹符文正在渗出暗红血珠。"
            "三日前在幽冥谷截断命运线时，本该消失的碎片正在经脉中游走。"
            "\n\n本章随后展开新的事件。"
        )
        manager = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    make_result(agent="chapter", content=current),
                    make_result(
                        agent="review",
                        content=review_json(approved=True, score=95),
                    ),
                ]
            )
        )

        result = await self._grounded_workflow(
            manager,
            target_word_count=0,
            accepted=((1, accepted),),
        ).run(
            self._request(
                chapter_plan_id="chapter-plan-2",
                chapter_plan_revision=1,
                auto_rewrite=False,
            )
        )

        self.assertFalse(result.quality_gate_passed)
        self.assertTrue(
            any(
                reason.startswith(
                    "cross_chapter_opening_repetition:1:"
                )
                for reason in result.quality_gate_reasons
            )
        )
        self.assertGreaterEqual(
            result.metadata["cross_chapter_opening_repetition"]["similarity"],
            ChapterWorkflow._cross_chapter_opening_repeat_min_similarity,
        )

    async def test_chinese_meta_note_does_not_hide_opening_repetition(
        self,
    ) -> None:
        accepted = (
            "青铜鼎蒸腾的雾气突然凝滞，我听见自己骨骼深处传来细碎的裂帛声。"
            "指尖抚过腰间玉佩，那枚刻着混沌纹路的玉坠正在发烫。"
            "三日前在幽冥谷深处截断命运线时，命纹术已经抽空灵脉。"
        )
        current = (
            "（注：以下内容严格遵循规划，采用第一人称视角）\n\n"
            "青铜鼎的雾气突然凝滞成冰，我听见骨骼深处传来细碎的裂帛声。"
            "指尖抚过腰间玉佩，那枚被封印的命纹符文正在渗出暗红血珠。"
            "三日前在幽冥谷截断命运线时，碎片正在经脉中游走。"
        )
        manager = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    make_result(agent="chapter", content=current),
                    make_result(
                        agent="review",
                        content=review_json(approved=True, score=95),
                    ),
                ]
            )
        )

        result = await self._grounded_workflow(
            manager,
            target_word_count=0,
            accepted=((1, accepted),),
        ).run(
            self._request(
                chapter_plan_id="chapter-plan-2",
                chapter_plan_revision=1,
                auto_rewrite=False,
            )
        )

        self.assertNotIn("meta_output_detected", result.quality_gate_reasons)
        self.assertNotIn("（注：", result.final_content)
        self.assertTrue(
            any(
                reason.startswith("cross_chapter_opening_repetition:1:")
                for reason in result.quality_gate_reasons
            )
        )

    async def test_static_transition_can_explicitly_allow_opening_repetition(
        self,
    ) -> None:
        accepted = (
            "修复室的工作台上摊着受潮档案。沈璃拿起刷子，继续此前的除尘动作。"
            "申请仍无结果，登记值对应的身份仍待核。"
        )
        current = (
            "修复室的工作台上摊着受潮档案。沈璃拿起刷子，继续此前的除尘动作。"
            "申请仍无结果，登记值对应的身份仍待核。"
        )
        manager = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    make_result(agent="chapter", content=current),
                    make_result(
                        agent="review",
                        content=review_json(approved=True, score=95),
                    ),
                ]
            )
        )

        result = await self._grounded_workflow(
            manager,
            target_word_count=0,
            accepted=((1, accepted),),
        ).run(
            self._request(
                chapter_plan_id="chapter-plan-2",
                chapter_plan_revision=1,
                auto_rewrite=False,
                metadata={"allow_cross_chapter_opening_repetition": True},
            )
        )

        self.assertNotIn(
            "cross_chapter_opening_repetition:1:0.2538",
            result.quality_gate_reasons,
        )
        self.assertFalse(
            any(
                reason.startswith("cross_chapter_opening_repetition:")
                for reason in result.quality_gate_reasons
            )
        )

    async def test_single_copied_opening_sentence_with_paraphrase_is_blocked(
        self,
    ) -> None:
        accepted = (
            "青铜鼎蒸腾的雾气突然凝滞，我听见自己骨骼深处传来细碎的裂帛声。"
            "指尖抚过腰间玉佩，那枚刻着混沌纹路的玉坠正在发烫。"
            "三日前在幽冥谷深处截断游方道人命运线时，命纹刻印术抽空了灵脉。"
            "柳清渊从廊柱阴影中走来，手中握着破碎的命纹符文。"
        )
        current = (
            "青铜鼎的雾气在这一刻凝滞成冰，我听见自己骨骼深处传来细碎的裂帛声。"
            "那声音像古老咒文在血管里苏醒，又像命运线在伤口上撕扯。"
            "柳清渊的符文在掌心燃烧，金红光芒沿着手臂蔓延。"
            "他抬起手，将四周的雾气分割成无数碎片。"
            "\n\n（注：当前段落已经达到目标字符数）"
        )
        manager = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    make_result(agent="chapter", content=current),
                    make_result(
                        agent="review",
                        content=review_json(approved=True, score=98),
                    ),
                ]
            )
        )

        result = await self._grounded_workflow(
            manager,
            target_word_count=0,
            accepted=((1, accepted),),
        ).run(
            self._request(
                chapter_plan_id="chapter-plan-2",
                chapter_plan_revision=1,
                auto_rewrite=False,
            )
        )

        self.assertTrue(
            any(
                reason.startswith("cross_chapter_opening_repetition:1:")
                for reason in result.quality_gate_reasons
            )
        )
        self.assertNotIn("meta_output_detected", result.quality_gate_reasons)
        self.assertNotIn("（注：", result.final_content)

    async def test_draft_title_is_removed_before_review_and_delivery(
        self,
    ) -> None:
        prose = "命纹撞进胸口，他随即推门走进隔壁密室。"
        manager = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    make_result(
                        agent="chapter",
                        content="【裂隙回响】\n\n" + prose,
                    ),
                    make_result(
                        agent="review",
                        content=review_json(approved=True, score=95),
                    ),
                ]
            )
        )

        result = await self._grounded_workflow(
            manager,
            target_word_count=0,
        ).run(
            self._request(
                chapter_plan_id="chapter-plan-2",
                chapter_plan_revision=1,
                auto_rewrite=False,
            )
        )

        self.assertEqual(result.final_content, prose)
        review_instruction = manager.execute.await_args_list[1].kwargs[
            "context"
        ].instruction
        self.assertNotIn("裂隙回响", review_instruction)

    def test_generic_leading_generation_note_is_removed(self) -> None:
        content = (
            "（以下为符合所有规则的完整章节修订，已通过质量阈值验证）\n\n"
            "命纹撞入胸口，新的行动随即发生。"
        )

        self.assertEqual(
            ChapterWorkflow._remove_meta_output_blocks(content),
            "命纹撞入胸口，新的行动随即发生。",
        )
        self.assertEqual(
            ChapterWorkflow._remove_meta_output_blocks(
                "裂隙回响\n\n命纹撞入胸口，新的行动随即发生。"
            ),
            "命纹撞入胸口，新的行动随即发生。",
        )
        self.assertEqual(
            ChapterWorkflow._remove_meta_output_blocks(
                "（本章共计4128个非空格字符，通过以下方式达成目标：\n"
                "1. 增加动作描写\n2. 强化冲突\n）\n\n"
                "命纹撞入胸口，新的行动随即发生。"
            ),
            "命纹撞入胸口，新的行动随即发生。",
        )

    async def test_cross_chapter_repetition_blocks_high_scores(
        self,
    ) -> None:
        repeated = "这是一段不应在相邻章节中逐字复制的连续正文" * 4
        manager = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    make_result(
                        agent="chapter",
                        content="新章节开头。" + repeated + "新章节结尾。",
                    ),
                    make_result(
                        agent="review",
                        content=review_json(approved=True, score=95),
                    ),
                ]
            )
        )

        result = await self._grounded_workflow(
            manager,
            target_word_count=0,
            accepted=((1, "前章开头。" + repeated + "前章结尾。"),),
        ).run(
            self._request(
                chapter_plan_id="chapter-plan-2",
                chapter_plan_revision=1,
                auto_rewrite=False,
            )
        )

        self.assertFalse(result.quality_gate_passed)
        self.assertTrue(
            any(
                reason.startswith("cross_chapter_repetition:1:")
                for reason in result.quality_gate_reasons
            )
        )
        self.assertEqual(
            result.metadata["cross_chapter_repetition"]["chapter_number"],
            1,
        )

    async def test_cross_chapter_repetition_requests_fresh_full_rewrite(
        self,
    ) -> None:
        repeated = "这是一段已经发表且不应复制到下一章的连续正文" * 4
        manager = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    make_result(
                        agent="chapter",
                        content="新章节开头。" + repeated + "旧结尾。",
                    ),
                    make_result(
                        agent="review",
                        content=review_json(approved=True, score=95),
                    ),
                    make_result(
                        agent="rewrite",
                        content="承接最终动作后，人物作出新的选择并进入下一场景。",
                    ),
                    make_result(
                        agent="review",
                        content=review_json(approved=True, score=95),
                    ),
                ]
            )
        )

        result = await self._grounded_workflow(
            manager,
            target_word_count=0,
            accepted=((1, "前章开头。" + repeated + "前章结尾。"),),
        ).run(
            self._request(
                chapter_plan_id="chapter-plan-2",
                chapter_plan_revision=1,
                max_revision_rounds=1,
            )
        )

        rewrite_context = manager.execute.await_args_list[2].kwargs["context"]
        self.assertIn("discard the entire draft", rewrite_context.instruction)
        self.assertIn("complete replacement chapter", rewrite_context.instruction)
        self.assertTrue(result.quality_gate_passed)

    def test_untrusted_candidate_fact_entity_ids_are_sanitized(self) -> None:
        captured = {}

        def check(*args, **kwargs):
            captured["request"] = args[1]
            return SimpleNamespace(conflicts=[])

        workflow = ChapterWorkflow(
            SimpleNamespace(),
            consistency_service=SimpleNamespace(check=check),
        )
        report = ChapterWorkflow._parse_review(
            json.dumps(
                {
                    "approved": True,
                    "summary": "Approved.",
                    "scores": score_payload(95),
                    "issues": [],
                    "candidate_facts": [
                        {
                            "fact_id": "FACT-001",
                            "fact_type": "event",
                            "subject_entity_id": "char-main",
                            "subject_name": "主角",
                            "predicate": "experienced",
                            "object_entity_id": "evt-invented",
                            "object_name": "抽象事件",
                            "value": "发生",
                            "evidence": "主角经历了抽象事件。",
                            "chapter_number": 2,
                            "change_type": "assertion",
                            "confidence": 1.0,
                            "knowledge_scope": "WORLD_TRUTH",
                            "knowledge_holder_entity_id": "char-main",
                        },
                        {
                            "fact_id": "FACT-002",
                            "fact_type": "location",
                            "subject_entity_id": "char-main",
                            "subject_name": "主角",
                            "predicate": "located_at",
                            "object_entity_id": "loc-invented",
                            "object_name": "未注册密室",
                            "value": "present",
                            "evidence": "主角进入未注册密室。",
                            "chapter_number": 2,
                            "change_type": "assertion",
                            "confidence": 1.0,
                            "knowledge_scope": "WORLD_TRUTH",
                            "knowledge_holder_entity_id": "char-main",
                        },
                    ],
                },
                ensure_ascii=False,
            ),
            chapter_number=2,
        )
        grounding = ChapterWorkflowGrounding(
            message="[PLAN]",
            metadata={
                "chapter_number": 2,
                "active_entity_ids": ["char-main"],
                "active_location_ids": [],
            },
        )

        workflow._apply_consistency_review(
            request=self._request(),
            grounding=grounding,
            content="主角经历了抽象事件。主角进入未注册密室。",
            report=report,
            conflict_history=[],
        )

        facts = captured["request"].candidate_facts
        self.assertEqual(len(facts), 1)
        self.assertEqual(facts[0].fact_type, "event")
        self.assertIsNone(facts[0].object_entity_id)
        self.assertIsNone(facts[0].object_name)

    def test_unknown_relationship_candidate_is_dropped(self) -> None:
        workflow = ChapterWorkflow(
            SimpleNamespace(),
            consistency_service=SimpleNamespace(
                check=lambda *args, **kwargs: SimpleNamespace(conflicts=[])
            ),
        )
        report = ChapterWorkflow._parse_review(
            json.dumps(
                {
                    "approved": True,
                    "summary": "Approved.",
                    "scores": score_payload(95),
                    "issues": [],
                    "candidate_facts": [
                        {
                            "fact_id": "FACT-REL",
                            "fact_type": "relationship",
                            "subject_entity_id": "char-main",
                            "subject_name": "主角",
                            "predicate": "关联",
                            "object_entity_id": "tech-invented",
                            "object_name": "未注册装置",
                            "value": "连接",
                            "evidence": "主角触碰装置。",
                            "chapter_number": 2,
                            "change_type": "assertion",
                            "confidence": 1.0,
                            "knowledge_scope": "WORLD_TRUTH",
                            "knowledge_holder_entity_id": "char-main",
                        }
                    ],
                },
                ensure_ascii=False,
            ),
            chapter_number=2,
        )
        grounding = ChapterWorkflowGrounding(
            message="[PLAN]",
            metadata={
                "chapter_number": 2,
                "active_entity_ids": ["char-main"],
                "active_location_ids": [],
            },
        )
        workflow._apply_consistency_review(
            request=self._request(),
            grounding=grounding,
            content="主角触碰装置。",
            report=report,
            conflict_history=[],
        )
        self.assertEqual(report.candidate_facts, [])

    def test_character_knowledge_assertion_candidate_is_dropped(self) -> None:
        captured = {}

        def check(*args, **kwargs):
            captured["request"] = args[1]
            return SimpleNamespace(conflicts=[])

        workflow = ChapterWorkflow(
            SimpleNamespace(),
            consistency_service=SimpleNamespace(check=check),
        )
        report = ChapterWorkflow._parse_review(
            json.dumps(
                {
                    "approved": True,
                    "summary": "Approved.",
                    "scores": score_payload(95),
                    "issues": [],
                    "candidate_facts": [
                        {
                            "fact_id": "FACT-KNOWLEDGE",
                            "fact_type": "event",
                            "subject_entity_id": "char-main",
                            "subject_name": "主角",
                            "predicate": "",
                            "object_entity_id": None,
                            "object_name": None,
                            "value": "generic observation",
                            "evidence": "主角看见记录。",
                            "chapter_number": 2,
                            "change_type": "assertion",
                            "confidence": 1.0,
                            "knowledge_scope": "CHARACTER_KNOWLEDGE",
                            "knowledge_holder_entity_id": "char-main",
                        }
                    ],
                },
                ensure_ascii=False,
            ),
            chapter_number=2,
        )
        grounding = ChapterWorkflowGrounding(
            message="[PLAN]",
            metadata={
                "chapter_number": 2,
                "active_entity_ids": ["char-main"],
                "active_location_ids": [],
            },
        )

        workflow._apply_consistency_review(
            request=self._request(),
            grounding=grounding,
            content="主角看见记录。",
            report=report,
            conflict_history=[],
        )

        self.assertEqual(captured["request"].candidate_facts, [])
        self.assertEqual(report.candidate_facts, [])

    def test_character_knowledge_transition_without_learning_evidence_is_dropped(
        self,
    ) -> None:
        captured = {}

        def check(*args, **kwargs):
            captured["request"] = args[1]
            return SimpleNamespace(conflicts=[])

        workflow = ChapterWorkflow(
            SimpleNamespace(),
            consistency_service=SimpleNamespace(check=check),
        )
        report = ChapterWorkflow._parse_review(
            json.dumps(
                {
                    "approved": True,
                    "summary": "Approved.",
                    "scores": score_payload(95),
                    "issues": [],
                    "candidate_facts": [
                        {
                            "fact_id": "FACT-UNSUPPORTED-KNOWLEDGE",
                            "fact_type": "event",
                            "subject_entity_id": "char-main",
                            "value": "The same account wrote both records.",
                            "evidence": "同一账户写入两条记录。",
                            "chapter_number": 2,
                            "change_type": "transition",
                            "confidence": 1.0,
                            "knowledge_scope": "CHARACTER_KNOWLEDGE",
                            "knowledge_holder_entity_id": "char-main",
                        }
                    ],
                },
                ensure_ascii=False,
            ),
            chapter_number=2,
        )
        grounding = ChapterWorkflowGrounding(
            message="[PLAN]",
            metadata={
                "chapter_number": 2,
                "active_entity_ids": ["char-main"],
                "active_location_ids": [],
            },
        )

        workflow._apply_consistency_review(
            request=self._request(),
            grounding=grounding,
            content="她看见审计页。同一账户写入两条记录。",
            report=report,
            conflict_history=[],
        )

        self.assertEqual(captured["request"].candidate_facts, [])
        self.assertEqual(report.candidate_facts, [])

    def test_character_knowledge_transition_with_learning_evidence_is_checked(
        self,
    ) -> None:
        captured = {}

        def check(*args, **kwargs):
            captured["request"] = args[1]
            return SimpleNamespace(conflicts=[])

        workflow = ChapterWorkflow(
            SimpleNamespace(),
            consistency_service=SimpleNamespace(check=check),
        )
        report = ChapterWorkflow._parse_review(
            json.dumps(
                {
                    "approved": True,
                    "summary": "Approved.",
                    "scores": score_payload(95),
                    "issues": [],
                    "candidate_facts": [
                        {
                            "fact_id": "FACT-LEARNED",
                            "fact_type": "event",
                            "subject_entity_id": "char-main",
                            "value": "The same account wrote both records.",
                            "evidence": "她发现同一账户写入两条记录。",
                            "chapter_number": 2,
                            "change_type": "transition",
                            "confidence": 1.0,
                            "knowledge_scope": "CHARACTER_KNOWLEDGE",
                            "knowledge_holder_entity_id": "char-main",
                        }
                    ],
                },
                ensure_ascii=False,
            ),
            chapter_number=2,
        )
        grounding = ChapterWorkflowGrounding(
            message="[PLAN]",
            metadata={
                "chapter_number": 2,
                "active_entity_ids": ["char-main"],
                "active_location_ids": [],
            },
        )

        workflow._apply_consistency_review(
            request=self._request(),
            grounding=grounding,
            content="她发现同一账户写入两条记录。",
            report=report,
            conflict_history=[],
        )

        self.assertEqual(len(captured["request"].candidate_facts), 1)
        self.assertEqual(len(report.candidate_facts), 1)

    def test_named_relationship_retains_the_object_id_resolved_by_consistency(self):
        text = "她说墨是旧同事。"
        def check(novel_id, payload):
            fact, = payload.candidate_facts
            self.assertEqual(fact.object_name, "墨")
            self.assertIsNone(fact.object_entity_id)
            return SimpleNamespace(conflicts=[], candidate_facts=[fact.model_copy(update={
                "object_entity_id": "char_mo", "subject_name": "岚",
            })])

        workflow = ChapterWorkflow(SimpleNamespace(), consistency_service=SimpleNamespace(check=check))
        report = ChapterWorkflow._parse_review(json.dumps({
            "approved": True, "summary": "通过", "scores": score_payload(92), "issues": [],
            "candidate_facts": [{"fact_id": "f", "fact_type": "relationship", "predicate": "同事",
                "subject_entity_id": "char_lan", "object_name": "墨", "evidence": text}],
        }), chapter_number=2)
        grounding = ChapterWorkflowGrounding(
            message="[PLAN]", metadata={"chapter_number": 2, "active_entity_ids": ["char_lan"]},
        )
        workflow._apply_consistency_review(request=self._request(), grounding=grounding, content=text,
                                           report=report, conflict_history=[])
        fact, = report.candidate_facts
        self.assertEqual(fact.object_entity_id, "char_mo")
        self.assertIsNone(fact.subject_name)
        self.assertEqual(fact.evidence, text)

    def test_authorized_entity_ids_drop_descriptive_names(self) -> None:
        captured = {}

        def check(*args, **kwargs):
            captured["request"] = args[1]
            return SimpleNamespace(conflicts=[])

        workflow = ChapterWorkflow(
            SimpleNamespace(),
            consistency_service=SimpleNamespace(check=check),
        )
        report = ChapterWorkflow._parse_review(
            json.dumps(
                {
                    "approved": True,
                    "summary": "Approved.",
                    "scores": score_payload(95),
                    "issues": [],
                    "candidate_facts": [
                        {
                            "fact_id": "FACT-LOCATION",
                            "fact_type": "location",
                            "subject_entity_id": "char-main",
                            "subject_name": "叙事描述中的人物",
                            "predicate": "located_at",
                            "object_entity_id": "loc-main",
                            "object_name": "描述性地点名",
                            "value": "present",
                            "evidence": "主角在地点停留。",
                            "chapter_number": 2,
                            "change_type": "assertion",
                            "confidence": 1.0,
                            "knowledge_scope": "WORLD_TRUTH",
                            "knowledge_holder_entity_id": None,
                        }
                    ],
                },
                ensure_ascii=False,
            ),
            chapter_number=2,
        )
        grounding = ChapterWorkflowGrounding(
            message="[PLAN]",
            metadata={
                "chapter_number": 2,
                "active_entity_ids": ["char-main", "loc-main"],
                "active_location_ids": ["loc-main"],
            },
        )

        workflow._apply_consistency_review(
            request=self._request(),
            grounding=grounding,
            content="主角在地点停留。",
            report=report,
            conflict_history=[],
        )

        fact = captured["request"].candidate_facts[0]
        self.assertIsNone(fact.subject_name)
        self.assertIsNone(fact.object_name)

    def test_unknown_subject_candidate_is_dropped(self) -> None:
        """A descriptive subject name must not become a canonical entity conflict."""
        captured = {}

        def check(*args, **kwargs):
            captured["request"] = args[1]
            return SimpleNamespace(conflicts=[])

        workflow = ChapterWorkflow(
            SimpleNamespace(),
            consistency_service=SimpleNamespace(check=check),
        )
        report = ChapterWorkflow._parse_review(
            json.dumps(
                {
                    "approved": True,
                    "summary": "Approved.",
                    "scores": score_payload(95),
                    "issues": [],
                    "candidate_facts": [
                        {
                            "fact_id": "FACT-UNKNOWN-SUBJECT",
                            "fact_type": "event",
                            "subject_entity_id": None,
                            "subject_name": "未注册装置运行",
                            "predicate": "revealed",
                            "object_entity_id": None,
                            "object_name": None,
                            "value": "设备运行",
                            "evidence": "设备运行并发出信号。",
                            "chapter_number": 2,
                            "change_type": "assertion",
                            "confidence": 1.0,
                            "knowledge_scope": "WORLD_TRUTH",
                            "knowledge_holder_entity_id": None,
                        }
                    ],
                },
                ensure_ascii=False,
            ),
            chapter_number=2,
        )
        grounding = ChapterWorkflowGrounding(
            message="[PLAN]",
            metadata={
                "chapter_number": 2,
                "active_entity_ids": ["char-main"],
                "active_location_ids": [],
            },
        )

        workflow._apply_consistency_review(
            request=self._request(),
            grounding=grounding,
            content="设备运行并发出信号。",
            report=report,
            conflict_history=[],
        )

        self.assertEqual(captured["request"].candidate_facts, [])
        self.assertEqual(report.candidate_facts, [])
        self.assertTrue(report.approved)

    def test_untrusted_unknown_entity_review_issue_is_dropped(self) -> None:
        workflow = ChapterWorkflow(
            SimpleNamespace(),
            consistency_service=SimpleNamespace(
                check=lambda *args, **kwargs: SimpleNamespace(conflicts=[])
            ),
        )
        report = ChapterWorkflow._parse_review(
            json.dumps(
                {
                    "approved": True,
                    "summary": "Approved.",
                    "scores": score_payload(95),
                    "issues": [
                        {
                            "issue_id": "ISSUE-001",
                            "severity": "critical",
                            "category": "consistency",
                            "issue": "subject entity does not exist: obj_001",
                            "evidence": "CONFLICT-001",
                            "impact": "invalid candidate fact",
                            "recommendation": "Use an existing canonical entity ID.",
                        }
                    ],
                    "candidate_facts": [],
                },
                ensure_ascii=False,
            ),
            chapter_number=2,
        )
        grounding = ChapterWorkflowGrounding(
            message="[PLAN]",
            metadata={
                "chapter_number": 2,
                "active_entity_ids": ["char-main"],
                "active_location_ids": [],
            },
        )
        workflow._apply_consistency_review(
            request=self._request(),
            grounding=grounding,
            content="主角发现线索。",
            report=report,
            conflict_history=[],
        )
        self.assertEqual(report.issues, [])
        self.assertTrue(report.approved)

    def test_explicit_compliance_observation_is_not_tracked_as_issue(self) -> None:
        report = ChapterWorkflow._parse_review(
            json.dumps(
                {
                    "approved": True,
                    "summary": "符合证据规则。",
                    "scores": score_payload(95),
                    "issues": [
                        {
                            "issue_id": "ISSUE-COMPLIANCE",
                            "severity": "critical",
                            "category": "world_rule",
                            "issue": "本章未再出现对受保护物证的当前物理操作。",
                            "evidence": "物证保持原始状态，符合调查证据规则。",
                            "impact": "符合 IMMUTABLE_EVIDENCE_CONTRACT。",
                            "recommendation": "无需修改。",
                        }
                    ],
                },
                ensure_ascii=False,
            )
        )
        self.assertEqual(report.issues, [])

    def test_real_defect_with_compliance_word_remains_actionable(self) -> None:
        report = ChapterWorkflow._parse_review(
            json.dumps(
                {
                    "approved": False,
                    "summary": "需要修复。",
                    "scores": score_payload(60),
                    "issues": [
                        {
                            "issue_id": "ISSUE-DEFECT",
                            "severity": "critical",
                            "category": "world_rule",
                            "issue": "虽然规则要求只读，但本章实际修改了物证记录。",
                            "evidence": "写入并覆盖原有记录。",
                            "impact": "违反证据规则。",
                            "recommendation": "无需修改。",
                        }
                    ],
                },
                ensure_ascii=False,
            )
        )
        self.assertEqual(len(report.issues), 1)
        self.assertEqual(report.issues[0].issue_id, "ISSUE-DEFECT")

    def test_candidate_fact_with_non_exact_evidence_is_dropped(self) -> None:
        workflow = ChapterWorkflow(
            SimpleNamespace(),
            consistency_service=SimpleNamespace(
                check=lambda *args, **kwargs: SimpleNamespace(conflicts=[])
            ),
        )
        report = ChapterWorkflow._parse_review(
            json.dumps(
                {
                    "approved": True,
                    "summary": "Approved.",
                    "scores": score_payload(95),
                    "issues": [],
                    "candidate_facts": [
                        {
                            "fact_id": "FACT-001",
                            "fact_type": "event",
                            "subject_entity_id": "char-main",
                            "subject_name": "主角",
                            "predicate": "发现",
                            "object_entity_id": None,
                            "object_name": None,
                            "value": "线索",
                            "evidence": "模型编造的不存在片段",
                            "chapter_number": 2,
                            "change_type": "assertion",
                            "confidence": 1.0,
                            "knowledge_scope": "WORLD_TRUTH",
                            "knowledge_holder_entity_id": "char-main",
                        }
                    ],
                },
                ensure_ascii=False,
            ),
            chapter_number=2,
        )
        grounding = ChapterWorkflowGrounding(
            message="[PLAN]",
            metadata={
                "chapter_number": 2,
                "active_entity_ids": ["char-main"],
                "active_location_ids": [],
            },
        )

        workflow._apply_consistency_review(
            request=self._request(),
            grounding=grounding,
            content="主角发现了线索。",
            report=report,
            conflict_history=[],
        )

        self.assertEqual(report.candidate_facts, [])

    async def test_rewrite_is_re_reviewed(
        self,
    ) -> None:

        manager = SimpleNamespace()
        manager.execute = AsyncMock(
            side_effect=[
                make_result(
                    agent="chapter",
                    content="Draft chapter.",
                ),
                make_result(
                    agent="review",
                    content=review_json(
                        approved=False,
                        issues=[
                            issue_payload(evidence="Draft chapter.")
                        ],
                    ),
                ),
                make_result(
                    agent="rewrite",
                    content="Revised chapter.",
                ),
                make_result(
                    agent="review",
                    content=review_json(
                        approved=True
                    ),
                ),
            ]
        )

        result = await ChapterWorkflow(
            manager
        ).run(
            self._request()
        )

        self.assertEqual(
            result.status,
            "completed",
        )
        self.assertTrue(
            result.quality_gate_passed
        )
        self.assertTrue(
            result.revision_applied
        )
        self.assertEqual(
            result.revision_rounds,
            1,
        )
        self.assertEqual(
            result.final_content,
            "Revised chapter.",
        )
        self.assertEqual(
            [
                step.stage
                for step in result.workflow_steps
            ],
            [
                "draft",
                "review",
                "rewrite",
                "review",
            ],
        )
        self.assertEqual(
            [
                step.round_index
                for step in result.workflow_steps
            ],
            [
                0,
                1,
                1,
                2,
            ],
        )
        self.assertEqual(
            len(result.revision_diffs),
            1,
        )
        self.assertTrue(
            result.revision_diffs[
                0
            ].changed
        )

    async def test_two_revision_rounds_can_pass(
        self,
    ) -> None:

        manager = SimpleNamespace()
        manager.execute = AsyncMock(
            side_effect=[
                make_result(
                    agent="chapter",
                    content="Draft.",
                ),
                make_result(
                    agent="review",
                    content=review_json(
                        approved=False,
                        issues=[
                            issue_payload(evidence="Draft.")
                        ],
                    ),
                ),
                make_result(
                    agent="rewrite",
                    content="Revision one.",
                ),
                make_result(
                    agent="review",
                    content=review_json(
                        approved=False,
                        issues=[
                            issue_payload(
                                issue_id=(
                                    "ISSUE-001"
                                ),
                                evidence="Revision one.",
                            )
                        ],
                    ),
                ),
                make_result(
                    agent="rewrite",
                    content="Revision two.",
                ),
                make_result(
                    agent="review",
                    content=review_json(
                        approved=True
                    ),
                ),
            ]
        )

        result = await ChapterWorkflow(
            manager
        ).run(
            self._request(
                max_revision_rounds=2
            )
        )

        self.assertEqual(
            result.status,
            "completed",
        )
        self.assertTrue(
            result.quality_gate_passed
        )
        self.assertEqual(
            result.revision_rounds,
            2,
        )
        self.assertEqual(
            len(result.review_history),
            3,
        )
        self.assertEqual(
            len(result.workflow_steps),
            6,
        )
        self.assertEqual(
            result.usage.total_tokens,
            180,
        )
        self.assertEqual(
            len(result.revision_diffs),
            2,
        )

    async def test_max_revision_limit_stops_loop(
        self,
    ) -> None:

        manager = SimpleNamespace()
        manager.execute = AsyncMock(
            side_effect=[
                make_result(
                    agent="chapter",
                    content="Draft.",
                ),
                make_result(
                    agent="review",
                    content=review_json(
                        approved=False,
                        issues=[
                            issue_payload(evidence="Draft.")
                        ],
                    ),
                ),
                make_result(
                    agent="rewrite",
                    content="Revision one.",
                ),
                make_result(
                    agent="review",
                    content=review_json(
                        approved=False,
                        issues=[
                            issue_payload(
                                issue_id=(
                                    "ISSUE-001"
                                ),
                                evidence="Revision one.",
                            )
                        ],
                    ),
                ),
            ]
        )

        result = await ChapterWorkflow(
            manager
        ).run(
            self._request(
                max_revision_rounds=1
            )
        )

        self.assertEqual(
            result.status,
            "max_revisions_reached",
        )
        self.assertFalse(
            result.quality_gate_passed
        )
        self.assertEqual(
            result.revision_rounds,
            1,
        )
        self.assertEqual(
            result.final_content,
            "Revision one.",
        )
        self.assertEqual(
            manager.execute.await_count,
            4,
        )

    async def test_fixable_max_revision_round_can_use_one_grace_retry(self) -> None:
        manager = SimpleNamespace()
        manager.execute = AsyncMock(
            side_effect=[
                make_result(
                    agent="chapter",
                    content="".join(chr(0x4E00 + i) for i in range(100)),
                ),
                make_result(
                    agent="review",
                    content=review_json(approved=True, score=95),
                ),
                make_result(
                    agent="rewrite",
                    content="".join(chr(0x5200 + i) for i in range(1100)),
                ),
                make_result(
                    agent="review",
                    content=review_json(approved=True, score=95),
                ),
                make_result(
                    agent="rewrite",
                    content="".join(chr(0x6000 + i) for i in range(2000)),
                ),
                make_result(
                    agent="review",
                    content=review_json(approved=True, score=95),
                ),
            ]
        )

        result = await self._grounded_workflow(
            manager,
            target_word_count=2000,
        ).run(
            self._request(max_revision_rounds=1)
        )

        self.assertEqual(result.status, "completed")
        self.assertTrue(result.quality_gate_passed)
        self.assertEqual(result.revision_rounds, 2)
        self.assertEqual(manager.execute.await_count, 6)

    async def test_auto_rewrite_can_be_disabled(
        self,
    ) -> None:

        manager = SimpleNamespace()
        manager.execute = AsyncMock(
            side_effect=[
                make_result(
                    agent="chapter",
                    content="Draft.",
                ),
                make_result(
                    agent="review",
                    content=review_json(
                        approved=False,
                        issues=[
                            issue_payload(evidence="Draft.")
                        ],
                    ),
                ),
            ]
        )

        result = await ChapterWorkflow(
            manager
        ).run(
            self._request(
                auto_rewrite=False
            )
        )

        self.assertEqual(
            result.status,
            "completed",
        )
        self.assertFalse(
            result.quality_gate_passed
        )
        self.assertEqual(
            result.metadata[
                "termination_reason"
            ],
            "auto_rewrite_disabled",
        )
        self.assertEqual(
            manager.execute.await_count,
            2,
        )

    async def test_approved_minor_advisory_does_not_force_rewrite(self) -> None:
        manager = SimpleNamespace()
        manager.execute = AsyncMock(
            side_effect=[
                make_result(agent="chapter", content="Draft."),
                make_result(
                    agent="review",
                    content=review_json(
                        approved=True,
                        score=92.0,
                        issues=[
                            issue_payload(
                                severity="minor",
                                category="prose_quality",
                                issue="Optional stylistic suggestion.",
                                evidence="Draft.",
                                recommendation="Polish if desired.",
                            )
                        ],
                    ),
                ),
            ]
        )

        result = await ChapterWorkflow(manager).run(self._request())

        self.assertTrue(result.quality_gate_passed)
        self.assertEqual(manager.execute.await_count, 2)
        self.assertEqual(result.review_report.issues, [])
        self.assertEqual(result.unresolved_issue_ids, [])

    async def test_final_gate_honors_committee_score_floor_in_deterministic_mode(self) -> None:
        for pacing, passed in ((78, False), (80, True)):
            with self.subTest(pacing=pacing):
                payload = json.loads(review_json(approved=True, score=90))
                payload["scores"]["pacing"] = pacing
                manager = SimpleNamespace(execute=AsyncMock(side_effect=[
                    make_result(agent="chapter", content="Draft."),
                    make_result(agent="review", content=json.dumps(payload)),
                ]))
                result = await ChapterWorkflow(manager).run(self._request(
                    auto_rewrite=False, minimum_overall_score=80, minimum_dimension_score=70,
                    critic_mode="deterministic",
                ))
                self.assertEqual(result.quality_gate_passed, passed)
                self.assertEqual(result.committee_report["quality_vector"]["overall"], pacing)
                if not passed:
                    self.assertIn("committee:score:overall", result.quality_gate_reasons)

    async def test_zero_revision_limit_is_safe(
        self,
    ) -> None:

        manager = SimpleNamespace()
        manager.execute = AsyncMock(
            side_effect=[
                make_result(
                    agent="chapter",
                    content="Draft.",
                ),
                make_result(
                    agent="review",
                    content=review_json(
                        approved=False,
                        issues=[
                            issue_payload(evidence="Draft.")
                        ],
                    ),
                ),
            ]
        )

        result = await ChapterWorkflow(
            manager
        ).run(
            self._request(
                max_revision_rounds=0
            )
        )

        self.assertEqual(
            result.status,
            "max_revisions_reached",
        )
        self.assertEqual(
            result.revision_rounds,
            0,
        )
        self.assertEqual(
            manager.execute.await_count,
            2,
        )

    async def test_empty_review_retries_without_reasoning(
        self,
    ) -> None:

        manager = SimpleNamespace()
        manager.execute = AsyncMock(
            side_effect=[
                make_result(
                    agent="chapter",
                    content="Draft.",
                ),
                make_result(
                    agent="review",
                    content="",
                ),
                make_result(
                    agent="review",
                    content=review_json(
                        approved=True
                    ),
                ),
            ]
        )

        result = await ChapterWorkflow(
            manager
        ).run(
            self._request(
                review_retry_attempts=1,
                review_reasoning_effort=(
                    "medium"
                ),
                review_retry_reasoning_effort=(
                    "none"
                ),
                review_max_tokens=900,
            )
        )

        self.assertEqual(
            result.status,
            "completed",
        )
        self.assertTrue(
            result.quality_gate_passed
        )
        self.assertEqual(
            manager.execute.await_count,
            3,
        )
        self.assertEqual(
            [
                step.stage
                for step in result.workflow_steps
            ],
            [
                "draft",
                "review",
                "review",
            ],
        )
        self.assertEqual(
            [
                step.attempt_index
                for step in result.workflow_steps
            ],
            [
                1,
                1,
                2,
            ],
        )

        retry_context = (
            manager.execute
            .await_args_list[2]
            .kwargs["context"]
        )

        self.assertEqual(
            retry_context.reasoning_effort,
            "none",
        )
        self.assertGreaterEqual(
            retry_context.max_tokens,
            2400,
        )

    async def test_review_does_not_retry_insufficient_balance(self) -> None:
        manager = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    make_result(agent="chapter", content="Draft."),
                    RuntimeError("Error code: 402 - Insufficient Balance"),
                ]
            )
        )

        result = await ChapterWorkflow(manager).run(
            self._request(review_retry_attempts=2)
        )

        self.assertEqual(result.status, "review_failed")
        self.assertEqual(manager.execute.await_count, 2)
        self.assertIn("Error code: 402", result.metadata["error"])
        self.assertEqual(
            result.metadata["termination_reason"],
            "provider_insufficient_balance",
        )

    async def test_length_continuation_stops_on_insufficient_balance(self) -> None:
        manager = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    make_result(agent="chapter", content="甲" * 100),
                    make_result(
                        agent="review",
                        content=review_json(approved=True, score=95),
                    ),
                    RuntimeError("Error code: 402 - Insufficient Balance"),
                ]
            )
        )

        result = await self._grounded_workflow(
            manager,
            target_word_count=250,
        ).run(self._request())

        self.assertEqual(result.status, "rewrite_failed")
        self.assertEqual(manager.execute.await_count, 3)
        self.assertEqual(
            result.metadata["termination_reason"],
            "provider_insufficient_balance",
        )
        self.assertIn("Error code: 402", result.metadata["error"])

    async def test_review_retry_limit_stops_safely(
        self,
    ) -> None:

        manager = SimpleNamespace()
        manager.execute = AsyncMock(
            side_effect=[
                make_result(
                    agent="chapter",
                    content="Draft.",
                ),
                make_result(
                    agent="review",
                    content="",
                ),
                make_result(
                    agent="review",
                    content="",
                ),
            ]
        )

        result = await ChapterWorkflow(
            manager
        ).run(
            self._request(
                review_retry_attempts=1
            )
        )

        self.assertEqual(
            result.status,
            "review_failed",
        )
        self.assertEqual(
            result.metadata[
                "termination_reason"
            ],
            "review_retries_exhausted",
        )
        self.assertEqual(
            len(result.workflow_steps),
            3,
        )
        self.assertEqual(
            result.final_content,
            "Draft.",
        )

    async def test_truncated_review_retries_without_reasoning(
        self,
    ) -> None:

        truncated_review = make_result(
            agent="review",
            content='{"approved": true',
        )
        truncated_review.finish_reason = "length"

        manager = SimpleNamespace()
        manager.execute = AsyncMock(
            side_effect=[
                make_result(
                    agent="chapter",
                    content="Draft.",
                ),
                truncated_review,
                make_result(
                    agent="review",
                    content=review_json(
                        approved=True
                    ),
                ),
            ]
        )

        result = await ChapterWorkflow(
            manager
        ).run(
            self._request(
                review_retry_attempts=1,
                review_reasoning_effort=(
                    "medium"
                ),
                review_retry_reasoning_effort=(
                    "none"
                ),
                review_max_tokens=900,
            )
        )

        self.assertEqual(
            result.status,
            "completed",
        )
        self.assertTrue(
            result.quality_gate_passed
        )
        self.assertEqual(
            manager.execute.await_count,
            3,
        )
        self.assertTrue(
            result.workflow_steps[1]
            .metadata[
                "review_output_truncated"
            ]
        )
        self.assertFalse(
            result.workflow_steps[2]
            .metadata[
                "review_output_truncated"
            ]
        )

        retry_context = (
            manager.execute
            .await_args_list[2]
            .kwargs["context"]
        )
        self.assertEqual(
            retry_context.reasoning_effort,
            "none",
        )
        self.assertGreaterEqual(
            retry_context.max_tokens,
            2400,
        )

    async def test_invalid_review_fact_retries_with_validation_error(
        self,
    ) -> None:

        invalid_payload = json.loads(
            review_json(approved=True)
        )
        invalid_payload["candidate_facts"] = [
            {
                "fact_id": "FACT-001",
                "fact_type": "life_state",
                "subject_name": "萧景琰",
                "value": "突破命运枷锁",
                "evidence": "萧景琰突破命运枷锁。",
            }
        ]

        manager = SimpleNamespace()
        manager.execute = AsyncMock(
            side_effect=[
                make_result(
                    agent="chapter",
                    content="Draft.",
                ),
                make_result(
                    agent="review",
                    content=json.dumps(
                        invalid_payload
                    ),
                ),
                make_result(
                    agent="review",
                    content=review_json(
                        approved=True
                    ),
                ),
            ]
        )

        result = await ChapterWorkflow(
            manager
        ).run(
            self._request(
                review_retry_attempts=1,
                review_max_tokens=1200,
            )
        )

        self.assertEqual(
            result.status,
            "completed",
        )
        self.assertTrue(
            result.quality_gate_passed
        )
        self.assertEqual(
            manager.execute.await_count,
            3,
        )
        self.assertIn(
            "life_state value must be alive or dead",
            result.workflow_steps[1].metadata[
                "review_parse_error"
            ],
        )

        retry_context = (
            manager.execute
            .await_args_list[2]
            .kwargs["context"]
        )
        self.assertIn(
            "PREVIOUS_REVIEW_VALIDATION_ERROR",
            retry_context.instruction,
        )
        self.assertIn(
            "life_state value must be alive or dead",
            retry_context.instruction,
        )
        self.assertGreaterEqual(
            retry_context.max_tokens,
            2400,
        )

    async def test_final_review_retry_drops_only_invalid_candidate_facts(
        self,
    ) -> None:
        payload = json.loads(review_json(approved=True))
        payload["candidate_facts"] = [
            {
                "fact_id": "FACT-001",
                "fact_type": "event",
                "subject_name": "萧景琰",
                "value": "发现命纹线索",
                "evidence": "萧景琰发现了命纹线索。",
            },
            {
                "fact_id": "FACT-002",
                "fact_type": "location",
                "subject_name": "萧景琰",
                "value": "幽冥谷",
                "evidence": "萧景琰进入幽冥谷。",
            },
        ]
        invalid_review = json.dumps(payload)
        manager = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    make_result(agent="chapter", content="Draft."),
                    make_result(agent="review", content=invalid_review),
                    make_result(agent="review", content=invalid_review),
                ]
            )
        )

        result = await ChapterWorkflow(manager).run(
            self._request(
                review_retry_attempts=1,
                review_max_tokens=1200,
            )
        )

        self.assertEqual(result.status, "completed")
        self.assertTrue(result.quality_gate_passed)
        self.assertEqual(manager.execute.await_count, 3)
        self.assertEqual(len(result.review_report.candidate_facts), 1)
        self.assertEqual(
            result.review_report.candidate_facts[0].fact_id,
            "FACT-001",
        )
        final_review_step = result.workflow_steps[2]
        self.assertTrue(
            final_review_step.metadata["candidate_fact_salvage_used"]
        )
        self.assertEqual(
            final_review_step.metadata["dropped_candidate_fact_count"],
            1,
        )
        self.assertIn(
            "location fact requires an object entity",
            final_review_step.metadata["dropped_candidate_fact_errors"][0],
        )

    async def test_final_review_retry_drops_invalid_optional_story_state_proposal(
        self,
    ) -> None:
        payload = json.loads(review_json(approved=True))
        payload["story_state_proposal"] = {
            "character_changes": [
                {
                    "character_id": "char-main",
                    "field": "emotion",
                    "old_value": "平静",
                    "new_value": "警惕",
                    "evidence": "主角握紧了钥匙。",
                }
            ],
            "relationship_changes": [],
            "foreshadow_changes": [],
            "question_changes": [],
            "thread_changes": [],
        }
        invalid_review = json.dumps(payload, ensure_ascii=False)
        manager = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    make_result(agent="chapter", content="Draft."),
                    make_result(agent="review", content=invalid_review),
                    make_result(agent="review", content=invalid_review),
                ]
            )
        )

        result = await ChapterWorkflow(manager).run(
            self._request(
                review_retry_attempts=1,
                review_max_tokens=1200,
            )
        )

        self.assertEqual(result.status, "completed")
        self.assertTrue(result.quality_gate_passed)
        self.assertIsNone(result.review_report.story_state_proposal)
        final_review_step = result.workflow_steps[2]
        self.assertTrue(
            final_review_step.metadata["review_optional_payload_salvage_used"]
        )
        self.assertTrue(
            any(
                item.startswith("story_state_proposal:")
                for item in final_review_step.metadata[
                    "review_optional_payload_salvage_errors"
                ]
            )
        )

    def test_review_salvage_preserves_valid_registry_state_changes(
        self,
    ) -> None:
        payload = json.loads(review_json(approved=True))
        payload["story_state_proposal"] = {
            "character_changes": [
                {
                    "character_id": "char-main",
                    "field": "emotion",
                    "value": "警惕",
                    "evidence": "主角握紧了钥匙。",
                }
            ],
            "relationship_changes": [],
            "foreshadow_changes": [
                {
                    "fact_id": "FS-PLAN-002",
                    "status": "seeded",
                    "evidence": "铜铃裂痕与旧码头刻痕完全重合。",
                    "reason": "正文首次铺设对应线索。",
                    "confidence": 0.9,
                }
            ],
            "question_changes": [
                {
                    "registry_id": "NQ-MAIN-001",
                    "status": "open",
                    "evidence": "究竟是谁启动了记忆清除装置？",
                    "reason": "正文向读者明确提出问题。",
                }
            ],
            "thread_changes": [
                {
                    "registry_id": "THREAD-MAINLINE",
                    "status": "introduced",
                    "progress_summary": "调查记忆清除装置的主线开始。",
                    "evidence": "沈璃决定追查记忆清除装置。",
                    "reason": "正文明确作出调查决定。",
                }
            ],
        }

        report, errors = (
            ChapterWorkflow._parse_review_salvaging_candidate_facts(
                json.dumps(payload, ensure_ascii=False),
                chapter_number=2,
            )
        )

        self.assertIsNotNone(report.story_state_proposal)
        proposal = report.story_state_proposal
        self.assertEqual(proposal.character_changes, [])
        self.assertEqual(
            proposal.foreshadow_changes[0].foreshadow_id,
            "FS-PLAN-002",
        )
        self.assertEqual(
            proposal.question_changes[0].question_id,
            "NQ-MAIN-001",
        )
        self.assertEqual(
            proposal.thread_changes[0].thread_id,
            "THREAD-MAINLINE",
        )
        self.assertEqual(
            proposal.thread_changes[0].evidence.excerpt,
            "沈璃决定追查记忆清除装置。",
        )
        payload["story_state_proposal"]["world_changes"] = [
            {
                "state_type": "inventory",
                "subject_entity_id": "char-main",
                "key": "artifact-01",
                "after": "evidence-bag",
                "evidence": {
                    "excerpt": "沈璃把铜铃收进证物袋。",
                    "reason": "正文明确改变物品所在容器。",
                },
            },
            {
                "state_type": "not-a-state-type",
                "subject_entity_id": "char-main",
                "key": "invalid",
                "after": "discard-me",
                "evidence": "这项无效提案应被单独丢弃。",
            },
        ]
        report, errors = (
            ChapterWorkflow._parse_review_salvaging_candidate_facts(
                json.dumps(payload, ensure_ascii=False),
                chapter_number=2,
            )
        )
        self.assertEqual(len(report.story_state_proposal.world_changes), 1)
        self.assertEqual(
            report.story_state_proposal.world_changes[0].key,
            "artifact-01",
        )
        self.assertTrue(
            any("story_state_proposal.world_changes.1" in item for item in errors)
        )
        self.assertTrue(
            any(
                item.startswith("story_state_proposal.character_changes.0")
                for item in errors
            )
        )

    async def test_truncated_final_retry_salvages_prior_optional_payload(
        self,
    ) -> None:
        payload = json.loads(review_json(approved=True))
        payload["story_state_proposal"] = {
            "character_changes": [
                {
                    "character_id": "char-main",
                    "field": "emotion",
                    "value": "警惕",
                }
            ],
        }
        invalid_review = json.dumps(payload, ensure_ascii=False)
        manager = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    make_result(agent="chapter", content="Draft."),
                    make_result(agent="review", content=invalid_review),
                    make_result(
                        agent="review",
                        content='{"approved": true',
                        finish_reason="length",
                    ),
                ]
            )
        )

        result = await ChapterWorkflow(manager).run(
            self._request(
                review_retry_attempts=1,
                review_max_tokens=1200,
            )
        )

        self.assertEqual(result.status, "completed")
        self.assertTrue(result.quality_gate_passed)
        self.assertIsNone(result.review_report.story_state_proposal)
        self.assertEqual(manager.execute.await_count, 3)
        first_review_step = result.workflow_steps[1]
        final_retry_step = result.workflow_steps[2]
        self.assertTrue(
            first_review_step.metadata[
                "review_optional_payload_salvage_used"
            ]
        )
        self.assertTrue(
            first_review_step.metadata[
                "story_state_proposal_salvage_used"
            ]
        )
        self.assertTrue(
            final_retry_step.metadata["review_output_truncated"]
        )

    async def test_first_review_parse_failure_is_safe(
        self,
    ) -> None:

        manager = SimpleNamespace()
        manager.execute = AsyncMock(
            side_effect=[
                make_result(
                    agent="chapter",
                    content="Draft.",
                ),
                make_result(
                    agent="review",
                    content="not-json",
                ),
            ]
        )

        result = await ChapterWorkflow(
            manager
        ).run(
            self._request()
        )

        self.assertEqual(
            result.status,
            "review_parse_failed",
        )
        self.assertEqual(
            result.final_content,
            "Draft.",
        )
        self.assertEqual(
            result.revision_rounds,
            0,
        )

    async def test_second_review_parse_failure_keeps_revision(
        self,
    ) -> None:

        manager = SimpleNamespace()
        manager.execute = AsyncMock(
            side_effect=[
                make_result(
                    agent="chapter",
                    content="Draft.",
                ),
                make_result(
                    agent="review",
                    content=review_json(
                        approved=False,
                        issues=[
                            issue_payload(evidence="Draft.")
                        ],
                    ),
                ),
                make_result(
                    agent="rewrite",
                    content="Revised.",
                ),
                make_result(
                    agent="review",
                    content="not-json",
                ),
            ]
        )

        result = await ChapterWorkflow(
            manager
        ).run(
            self._request()
        )

        self.assertEqual(
            result.status,
            "review_parse_failed",
        )
        self.assertEqual(
            result.final_content,
            "Revised.",
        )
        self.assertEqual(
            result.revision_rounds,
            1,
        )
        self.assertEqual(
            len(result.review_history),
            1,
        )
        self.assertEqual(
            len(result.review_raw_history),
            2,
        )

    def test_rewrite_prompt_requires_real_change(
        self,
    ) -> None:

        review = ChapterWorkflow._parse_review(
            review_json(
                approved=False,
                issues=[
                    issue_payload()
                ],
            )
        )

        from app.workflows.quality import (
            QualityTracker,
        )

        tracker = QualityTracker()
        tracker.apply_review(
            review,
            1,
        )

        prompt = (
            ChapterWorkflow
            ._rewrite_instruction(
                "Draft.",
                review,
                tracker.unresolved(),
                1,
                self._request(),
            )
        )

        self.assertIn(
            "Implement at least one concrete textual change",
            prompt,
        )
        self.assertIn(
            "Do not return the source text unchanged",
            prompt,
        )
        self.assertIn("SPECIALIST_REWRITE_SCOPE", prompt)
        self.assertIn("preserve every unaffected scene", prompt)

    def test_rewrite_prompt_translates_boundary_failures_into_exact_repairs(
        self,
    ) -> None:
        review = ChapterWorkflow._parse_review(
            review_json(
                approved=False,
                issues=[issue_payload()],
            )
        )
        request = self._request(
            metadata={
                "chapter_boundary_contract": {
                    "allowed_terminal_ids": ["A-12", "B-07"],
                    "terminal_id_pattern": r"(?<![A-Za-z0-9])(?:[A-Z]-\d{2,4})(?![A-Za-z0-9])",
                    "closing_markers": ["调查目标转向账户持有人"],
                    "closing_marker_alternatives": ["调查目标——账户持有人"],
                    "closing_must_be_terminal": True,
                    "unique_conclusion_markers": ["正常往返不可能"],
                }
            }
        )
        prompt = ChapterWorkflow._rewrite_instruction(
            "出现B-03。调查目标——账户持有人。正常往返不可能。",
            review,
            [],
            1,
            request,
            deterministic_gate_reasons=[
                "chapter_boundary:unauthorized_terminal_id:B-03",
                "chapter_boundary:post_closing_content:额外调查",
                "chapter_boundary:repeated_conclusion:正常往返不可能:2",
            ],
        )

        self.assertIn("CHAPTER_BOUNDARY_REPAIR_CONTRACT", prompt)
        self.assertIn('"authorized_terminal_ids": [\n    "A-12",\n    "B-07"', prompt)
        self.assertIn("Remove every unapproved terminal/device label", prompt)
        self.assertIn("exact_terminal_closing_phrases", prompt)
        self.assertIn("调查目标——账户持有人", prompt)
        self.assertIn("output only terminal punctuation", prompt)
        self.assertIn("State each listed conclusion once only", prompt)

        active_prompt = ChapterWorkflow._rewrite_instruction(
            "短稿。",
            ChapterWorkflow._parse_review(review_json(approved=True, score=95)),
            [],
            1,
            request,
            deterministic_gate_reasons=[],
        )
        self.assertIn("If the length target is not yet met", active_prompt)
        self.assertIn('"deterministic_violations": []', active_prompt)

    def test_rewrite_length_contract_respects_explicit_hard_window(self) -> None:
        request = self._request(metadata={"chapter_boundary_contract": {
            "minimum_non_whitespace_characters": 900,
            "maximum_non_whitespace_characters": 1500,
            "required_terms": ["目录页生成时统一写入"],
        }})
        review = ChapterWorkflow._parse_review(review_json(approved=True, score=95))
        for target, actual, violation, expected_target, expected_maximum in (
            (4000, 1784, "content_length_above_boundary:1784:1500", 1500, 1500),
            (1200, 1784, "content_length_above_boundary:1784:1500", 1200, 1500),
            (500, 800, "content_length_below_boundary:800:900", 900, 1200),
        ):
            with self.subTest(target=target, violation=violation):
                prompt = ChapterWorkflow._rewrite_instruction(
                    "字" * actual, review, [], 1, request,
                    target_word_count=target,
                    deterministic_gate_reasons=["chapter_boundary:" + violation],
                )
                self.assertIn(f"target_non_whitespace_characters={expected_target}", prompt)
                self.assertIn(f"preferred_maximum_non_whitespace_characters={expected_maximum}", prompt)
                self.assertIn('"minimum_non_whitespace_characters": 900', prompt)
                self.assertIn('"maximum_non_whitespace_characters": 1500', prompt)
                self.assertIn(f'"current_non_whitespace_characters": {actual}', prompt)
                self.assertIn("Count non-whitespace characters", prompt)
                self.assertIn('"required_terms": [\n    "目录页生成时统一写入"', prompt)
                self.assertIn("Do not drop required discoveries", prompt)
                if "above" in violation:
                    self.assertIn("Compress the existing scenes", prompt)
                    self.assertIn("do not append new events", prompt)
                else:
                    self.assertIn("Expand only the grounded scenes", prompt)

    def test_immutable_evidence_rewrite_omits_tainted_draft(
        self,
    ) -> None:
        review = ChapterWorkflow._parse_review(
            review_json(
                approved=False,
                issues=[
                    issue_payload(
                        category="world_rule",
                        issue=(
                            "The chapter performs a current physical operation "
                            "on immutable evidence."
                        ),
                        evidence="她触碰铜铃。",
                    )
                ],
            )
        )

        from app.workflows.quality import QualityTracker

        tracker = QualityTracker()
        tracker.apply_review(review, 1)
        prompt = ChapterWorkflow._rewrite_instruction(
            "她触碰铜铃。",
            review,
            tracker.unresolved(),
            1,
            self._request(
                metadata={"immutable_evidence_contract": "observe_only_v1"}
            ),
        )

        self.assertIn("IMMUTABLE_EVIDENCE_REPAIR_CONTRACT", prompt)
        self.assertIn(
            "[OMITTED: the supplied draft violates the immutable-evidence",
            prompt,
        )
        self.assertNotIn("她触碰铜铃。", prompt)
        self.assertIn("overrides any earlier plan", prompt)

    async def test_repeated_rewrite_is_stopped(
        self,
    ) -> None:

        manager = SimpleNamespace()
        manager.execute = AsyncMock(
            side_effect=[
                make_result(
                    agent="chapter",
                    content="Same content.",
                ),
                make_result(
                    agent="review",
                    content=review_json(
                        approved=False,
                        issues=[
                            issue_payload(evidence="Same content.")
                        ],
                    ),
                ),
                make_result(
                    agent="rewrite",
                    content="Same content.",
                ),
            ]
        )

        result = await ChapterWorkflow(
            manager
        ).run(
            self._request()
        )

        self.assertEqual(
            result.status,
            "stagnation_detected",
        )
        self.assertFalse(
            result.revision_applied
        )
        self.assertEqual(
            result.metadata[
                "termination_reason"
            ],
            "repeated_content",
        )
        self.assertEqual(
            len(result.revision_diffs),
            1,
        )
        self.assertFalse(
            result.revision_diffs[
                0
            ].changed
        )

    async def test_previous_revision_cycle_is_stopped(
        self,
    ) -> None:

        manager = SimpleNamespace()
        manager.execute = AsyncMock(
            side_effect=[
                make_result(
                    agent="chapter",
                    content="Draft.",
                ),
                make_result(
                    agent="review",
                    content=review_json(
                        approved=False,
                        issues=[
                            issue_payload(evidence="Draft.")
                        ],
                    ),
                ),
                make_result(
                    agent="rewrite",
                    content="Revision.",
                ),
                make_result(
                    agent="review",
                    content=review_json(
                        approved=False,
                        issues=[
                            issue_payload(
                                issue_id=(
                                    "ISSUE-001"
                                ),
                                evidence="Revision.",
                            )
                        ],
                    ),
                ),
                make_result(
                    agent="rewrite",
                    content="Draft.",
                ),
            ]
        )

        result = await ChapterWorkflow(
            manager
        ).run(
            self._request(
                max_revision_rounds=3
            )
        )

        self.assertEqual(
            result.status,
            "stagnation_detected",
        )
        self.assertEqual(
            result.final_content,
            "Revision.",
        )
        self.assertEqual(
            result.revision_rounds,
            1,
        )

    def test_review_never_selects_a_nested_or_ambiguous_verdict(self) -> None:
        yes = review_json(approved=True)
        no = review_json(approved=False)
        for raw in (
            '{"approved":false,"nested":' + yes,
            "[" + yes + "]",
            yes + no,
            '{"approved":false,' + yes[1:],
            yes[:-1] + ',"fact":{"confidence":0.4,"confidence":1}}',
        ):
            for parse in (ChapterWorkflow._parse_review,
                          ChapterWorkflow._parse_review_salvaging_candidate_facts):
                with self.subTest(raw=raw, parse=parse.__name__):
                    with self.assertRaises(ReviewOutputParseError):
                        parse(raw)

    async def test_broken_evidence_json_requires_complete_re_review(self) -> None:
        raw = (review_json(approved=True)[:-1]
               + ',"story_state_proposal":{"thread_changes":[{"thread_id":"t",'
                 '"after":"introduced","progress_summary":"private text",'
                 '"evidence":{"excerpt":"text","reason":"why"}]}}')
        manager = SimpleNamespace(execute=AsyncMock(side_effect=[
            make_result(agent="chapter", content="Draft."),
            make_result(agent="review", content=raw),
            make_result(agent="review", content=raw),
        ]))
        result = await ChapterWorkflow(manager).run(self._request(review_retry_attempts=1))
        self.assertEqual(result.status, "review_parse_failed")
        self.assertFalse(result.quality_gate_passed)
        self.assertEqual(manager.execute.await_count, 3)
        retry = manager.execute.await_args_list[2].kwargs["context"].instruction
        self.assertIn("Invalid review JSON at line 1, column", retry)
        self.assertIn("Close each evidence object", retry)
        self.assertNotIn("private text", retry)
        self.assertEqual(result.workflow_steps[-1].content, raw)

    def test_review_examples_close_evidence_before_sibling_status(self) -> None:
        prompt = ChapterWorkflow._review_instruction("Text", 1, [], self._request())
        fragment = prompt.split('"story_state_proposal": {', 1)[1].split(
            "STORY_STATE_PROPOSAL_CONTRACT_END", 1
        )[0]
        examples = json.loads("{" + fragment)
        for group in ("world_changes", "foreshadow_changes", "question_changes", "thread_changes"):
            change, = examples[group]
            self.assertEqual(set(change["evidence"]), {"excerpt", "reason", "confidence"})
            self.assertLess(list(change).index("evidence"), list(change).index("after"))

    async def test_json_inside_code_fence_is_parsed(
        self,
    ) -> None:

        content = (
            "```json\n"
            + review_json(
                approved=True
            )
            + "\n```"
        )

        report = (
            ChapterWorkflow._parse_review(
                content
            )
        )

        self.assertTrue(
            report.approved
        )

    def test_grounded_chapter_overrides_review_fact_coordinate(
        self,
    ) -> None:

        payload = json.loads(
            review_json(approved=True)
        )
        payload["candidate_facts"] = [
            {
                "fact_id": "FACT-001",
                "fact_type": "relationship",
                "subject_name": "岚",
                "predicate": "敌对",
                "object_name": "祁",
                "evidence": "岚和祁是敌人。",
                "chapter_number": "wrong-coordinate",
            }
        ]

        report = ChapterWorkflow._parse_review(
            json.dumps(payload),
            chapter_number=3,
        )

        self.assertEqual(
            report.candidate_facts[0].chapter_number,
            3,
        )

    def test_flat_character_changes_need_explicit_unambiguous_fields(self):
        item = {"character_id": "char-main", "field": "emotion", "after": "警惕",
                "perspective": "CHARACTER_BELIEF", "knowledge_holder_entity_id": "char-main",
                "evidence": {"excerpt": "她握紧了钥匙。", "reason": "动作"}}
        payload = json.loads(review_json(approved=False, score=67))
        fields = [item, {**item, "field": "pressure", "after": "怕被发现"}]
        payload["story_state_proposal"] = {"character_changes": fields}
        report = ChapterWorkflow._parse_review(json.dumps(payload))
        self.assertFalse(report.approved)
        self.assertEqual(report.scores.overall, 67)
        characters = report.story_state_proposal.character_changes
        self.assertEqual(len(characters), 1)
        self.assertEqual([x.field for x in characters[0].changes], ["emotion", "pressure"])
        self.assertEqual(characters[0].changes[0].evidence.excerpt, item["evidence"]["excerpt"])
        for raw in ([item, {**item, "after": "平静"}], [{**item, "unrelated": True}],
                    [{k: v for k, v in item.items() if k != "perspective"}],
                    [{**item, "knowledge_holder_entity_id": None}]):
            with self.subTest(value=raw):
                self.assertIs(ChapterWorkflow._group_review_character_fields(raw), raw)

    async def test_automatic_review_reuses_proven_effort_after_empty_truncation_only(self):
        draft = "".join(chr(0x5300 + i) for i in range(100))
        replacement = "".join(chr(0x5500 + i) for i in range(260))
        for automatic, partial in ((True, ""), (False, ""), (True, "{")):
            with self.subTest(automatic=automatic, partial=partial):
                manager = SimpleNamespace(execute=AsyncMock(side_effect=[
                    make_result(agent="chapter", content=draft),
                    make_result(agent="review", content=partial, finish_reason="length"),
                    make_result(agent="review", content=review_json(approved=True, score=95)),
                    make_result(agent="rewrite", content=replacement),
                    make_result(agent="review", content=review_json(approved=True, score=95)),
                ]))
                metadata = {"book_revision_compact_output_contract": True}
                if automatic:
                    metadata["production_authorization"] = {"production_mode": "authorized_auto"}
                request = self._request(provider="deepseek", model="deepseek-flash",
                                        review_reasoning_effort="low", review_retry_reasoning_effort="none",
                                        chapter_plan_id="plan", chapter_plan_revision=1, max_revision_rounds=1,
                                        review_retry_attempts=1, metadata=metadata)
                result = await self._grounded_workflow(manager, target_word_count=250).run(request)
                self.assertTrue(result.quality_gate_passed, result.quality_gate_reasons)
                reviews = [x.metadata for x in result.workflow_steps if x.stage == "review"]
                reused = automatic and not partial
                self.assertEqual([x["effective_reasoning_effort"] for x in reviews],
                                 ["low", "none", "none" if reused else "low"])
                self.assertEqual(bool(reviews[-1].get("review_effort_after_empty_truncation")), reused)
                self.assertEqual(request.review_reasoning_effort, "low")
                self.assertEqual(manager.execute.await_count, 5)

    def test_review_merges_character_evidence_per_field_and_keeps_primary(self):
        from app.story_state.schemas import ChapterStateDeltaProposal

        def proposal(*fields):
            return ChapterStateDeltaProposal(character_changes=[{
                "character_entity_id": "char-main",
                "changes": [
                    {"field": field, "after": value, "evidence": {"excerpt": quote, "reason": "原句"}}
                    for field, value, quote in fields
                ],
            }])

        primary = proposal(("emotion", "警惕", "她握紧钥匙。"), ("fear", "黑暗", "她……怕黑。"))
        fallback = proposal(("emotion", "迟疑", "她握紧钥匙。"), ("decision", "出发", "她推开门。"))
        merged = ChapterWorkflow._merge_story_state_proposals(primary, fallback, "她握紧钥匙。她推开门。")
        self.assertEqual(len(merged.character_changes), 1)
        self.assertEqual([(item.field, item.after) for item in merged.character_changes[0].changes],
                         [("emotion", "警惕"), ("decision", "出发")])
        self.assertEqual(len(primary.character_changes[0].changes), 2)
        self.assertIsNone(ChapterWorkflow._merge_story_state_proposals(primary, None, "无依据。"))

    def test_review_parses_story_state_proposal_and_prompt_advertises_contract(
        self,
    ) -> None:
        payload = json.loads(review_json(approved=True))
        payload["story_state_proposal"] = {
            "character_changes": [
                {
                    "character_entity_id": "char-main",
                    "changes": [
                        {
                            "field": "emotion",
                            "after": "警惕",
                            "perspective": "CHARACTER_BELIEF",
                            "knowledge_holder_entity_id": "char-main",
                            "evidence": {
                                "excerpt": "主角握紧了钥匙。",
                                "reason": "动作体现情绪变化。",
                                "confidence": 0.9,
                            },
                        }
                    ],
                }
            ],
            "relationship_changes": [],
            "foreshadow_changes": [],
            "question_changes": [],
            "thread_changes": [],
            "world_changes": [
                {
                    "state_type": "inventory",
                    "subject_entity_id": "char-main",
                    "key": "key-01",
                    "after": "locked-drawer",
                    "evidence": {
                        "excerpt": "主角把钥匙放进抽屉。",
                        "reason": "正文明确改变钥匙所在位置。",
                    },
                }
            ],
        }
        report = ChapterWorkflow._parse_review(
            json.dumps(payload, ensure_ascii=False),
            chapter_number=4,
        )
        self.assertIsNotNone(report.story_state_proposal)
        self.assertEqual(
            report.story_state_proposal.character_changes[0]
            .changes[0]
            .after,
            "警惕",
        )
        self.assertEqual(
            report.story_state_proposal.world_changes[0].state_type,
            "inventory",
        )
        instruction = ChapterWorkflow._review_instruction(
            "主角握紧了钥匙。",
            1,
            [],
            self._request(),
            4,
            story_state_obligations=(
                {
                    "issue_type": "thread_introduction_overdue",
                    "registry_id": "THREAD-MAINLINE",
                },
                {
                    "issue_type": "question_open_overdue",
                    "registry_id": "NQ-MAIN-001",
                },
            ),
        )
        self.assertIn("STORY_STATE_PROPOSAL_CONTRACT", instruction)
        self.assertIn('"story_state_proposal": null', instruction)
        self.assertIn('"world_changes": [', instruction)
        self.assertIn("candidate_facts remains preferred", instruction)
        self.assertIn('"foreshadow_id": "existing ID"', instruction)
        self.assertIn('"question_id": "existing ID"', instruction)
        self.assertIn('"thread_id": "existing ID"', instruction)
        self.assertIn('"excerpt": "exact prose"', instruction)
        self.assertIn(
            "no registry_id, fact_id, status, value, or string evidence aliases",
            instruction,
        )
        self.assertIn(
            "Extract evidenced registry transitions while their grounded",
            instruction,
        )
        self.assertIn("CURRENT_REQUIRED_REGISTRY_TARGETS", instruction)
        self.assertIn("do not force early payoffs", instruction)
        self.assertIn("Never backdate a transition", instruction)
        self.assertIn('"thread_changes": [', instruction)
        self.assertIn('"THREAD-MAINLINE"', instruction)
        self.assertIn('"question_changes": [', instruction)
        self.assertIn('"NQ-MAIN-001"', instruction)
        self.assertIn(
            "Do not put a THREAD-* ID in relationship_changes",
            instruction,
        )

    def test_review_normalizes_top_level_registry_confidence(self) -> None:
        payload = json.loads(review_json(approved=True, score=95))
        payload["story_state_proposal"] = {
            "character_changes": [],
            "relationship_changes": [],
            "foreshadow_changes": [
                {
                    "foreshadow_id": "FS-1",
                    "after": "reinforced",
                    "evidence": "铜铃发出新的回声",
                    "confidence": 0.8,
                }
            ],
            "question_changes": [],
            "thread_changes": [],
        }

        report = ChapterWorkflow._parse_review(
            json.dumps(payload, ensure_ascii=False),
            chapter_number=2,
        )

        self.assertIsNotNone(report.story_state_proposal)
        evidence = report.story_state_proposal.foreshadow_changes[0].evidence
        self.assertEqual(evidence.excerpt, "铜铃发出新的回声")
        self.assertEqual(evidence.confidence, 0.8)

    def test_story_state_proposal_drops_out_of_window_registry_change(self) -> None:
        payload = json.loads(review_json(approved=True, score=95))
        payload["story_state_proposal"] = {
            "character_changes": [],
            "relationship_changes": [],
            "foreshadow_changes": [
                {
                    "foreshadow_id": "FS-PLAN-002",
                    "after": "seeded",
                    "evidence": {
                        "excerpt": "沈璃看见旧档案上的缺口。",
                        "reason": "正文提到伏笔。",
                    },
                }
            ],
            "question_changes": [],
            "thread_changes": [],
        }
        report = ChapterWorkflow._parse_review(
            json.dumps(payload, ensure_ascii=False),
            chapter_number=3,
        )

        class ReadOnlyValidator:
            def validate_proposal(self, novel_id, *, content, chapter_number, proposal):
                raise ValueError(
                    "foreshadow transition is outside its authorized chapter window"
                )

        grounding = ChapterWorkflowGrounding(
            message="[PLAN]",
            metadata={
                "chapter_number": 3,
                "active_entity_ids": [],
                "story_state_validation_enabled": True,
            },
        )
        workflow = ChapterWorkflow(
            SimpleNamespace(),
            grounding_service=SimpleNamespace(
                novel_service=SimpleNamespace(),
                story_state_service=ReadOnlyValidator(),
            ),
            consistency_service=SimpleNamespace(
                check=lambda *args, **kwargs: SimpleNamespace(conflicts=[])
            ),
        )

        workflow._apply_consistency_review(
            request=self._request(),
            grounding=grounding,
            content="沈璃看见旧档案上的缺口。",
            report=report,
            conflict_history=[],
        )

        self.assertIsNone(report.story_state_proposal)
        self.assertIn("Story State", report.summary)

    def test_story_state_proposal_keeps_valid_registry_change(self) -> None:
        payload = json.loads(review_json(approved=True, score=95))
        payload["story_state_proposal"] = {
            "character_changes": [],
            "relationship_changes": [],
            "foreshadow_changes": [
                {
                    "foreshadow_id": "FS-PLAN-002",
                    "after": "seeded",
                    "evidence": {
                        "excerpt": "沈璃看见旧档案上的缺口。",
                        "reason": "正文提到伏笔。",
                    },
                }
            ],
            "question_changes": [],
            "thread_changes": [],
        }
        report = ChapterWorkflow._parse_review(
            json.dumps(payload, ensure_ascii=False),
            chapter_number=2,
        )

        class ReadOnlyValidator:
            def validate_proposal(self, novel_id, *, content, chapter_number, proposal):
                return None

        grounding = ChapterWorkflowGrounding(
            message="[PLAN]",
            metadata={
                "chapter_number": 2,
                "active_entity_ids": [],
                "story_state_validation_enabled": True,
            },
        )
        workflow = ChapterWorkflow(
            SimpleNamespace(),
            grounding_service=SimpleNamespace(
                novel_service=SimpleNamespace(),
                story_state_service=ReadOnlyValidator(),
            ),
            consistency_service=SimpleNamespace(
                check=lambda *args, **kwargs: SimpleNamespace(conflicts=[])
            ),
        )

        workflow._apply_consistency_review(
            request=self._request(),
            grounding=grounding,
            content="沈璃看见旧档案上的缺口。",
            report=report,
            conflict_history=[],
        )

        self.assertIsNotNone(report.story_state_proposal)
        self.assertEqual(
            report.story_state_proposal.foreshadow_changes[0].foreshadow_id,
            "FS-PLAN-002",
        )

    def test_world_state_proposal_conflicting_with_candidate_fact_is_audited_and_dropped(
        self,
    ) -> None:
        from app.consistency.schemas import ConsistencyFactCandidate
        from app.story_state.schemas import ChapterStateDeltaProposal

        fact = ConsistencyFactCandidate(
            fact_type="location",
            subject_entity_id="char-main",
            object_entity_id="loc-tower",
            evidence="沈璃走进北塔。",
            chapter_number=2,
        )
        proposal = ChapterStateDeltaProposal(
            world_changes=[
                {
                    "state_type": "location",
                    "subject_entity_id": "char-main",
                    "key": "current_location",
                    "after": "loc-tower",
                    "evidence": {
                        "excerpt": "沈璃走进北塔。",
                        "reason": "正文明确顯示所在位置变化。",
                    },
                }
            ]
        )

        class ReadOnlyValidator:
            def validate_proposal(
                self,
                novel_id,
                *,
                content,
                chapter_number,
                proposal,
                candidate_facts=None,
            ):
                self.candidate_facts = candidate_facts
                raise ValueError(
                    "World State proposal conflicts with a candidate fact coordinate"
                )

        validator = ReadOnlyValidator()
        grounding = ChapterWorkflowGrounding(
            message="[PLAN]",
            metadata={
                "chapter_number": 2,
                "story_state_validation_enabled": True,
            },
        )
        filtered, dropped = ChapterWorkflow(
            SimpleNamespace(),
            grounding_service=SimpleNamespace(
                novel_service=SimpleNamespace(),
                story_state_service=validator,
            ),
            consistency_service=SimpleNamespace(
                check=lambda *args, **kwargs: SimpleNamespace(conflicts=[])
            ),
        )._filter_invalid_story_state_proposal(
            request=self._request(),
            grounding=grounding,
            content="沈璃走进北塔。",
            proposal=proposal,
            candidate_facts=[fact],
        )

        self.assertEqual(validator.candidate_facts, [fact])
        self.assertIsNone(filtered)
        self.assertEqual(len(dropped), 1)
        self.assertIn("candidate fact coordinate", dropped[0])

    def test_story_state_proposal_without_progressable_registry_is_empty(self) -> None:
        payload = json.loads(review_json(approved=True, score=95))
        payload["story_state_proposal"] = {
            "character_changes": [],
            "relationship_changes": [],
            "foreshadow_changes": [
                {
                    "foreshadow_id": "FS-PLAN-002",
                    "after": "seeded",
                    "evidence": {
                        "excerpt": "沈璃看见旧档案上的缺口。",
                        "reason": "正文提到伏笔。",
                    },
                }
            ],
            "question_changes": [],
            "thread_changes": [],
        }
        report = ChapterWorkflow._parse_review(
            json.dumps(payload, ensure_ascii=False),
            chapter_number=3,
        )

        class NoProgressValidator:
            def validate_proposal(self, novel_id, *, content, chapter_number, proposal):
                raise ValueError("no progressable Story State obligation")

        grounding = ChapterWorkflowGrounding(
            message="[PLAN]",
            metadata={
                "chapter_number": 3,
                "active_entity_ids": [],
                "story_state_validation_enabled": True,
            },
        )
        workflow = ChapterWorkflow(
            SimpleNamespace(),
            grounding_service=SimpleNamespace(
                novel_service=SimpleNamespace(),
                story_state_service=NoProgressValidator(),
            ),
            consistency_service=SimpleNamespace(
                check=lambda *args, **kwargs: SimpleNamespace(conflicts=[])
            ),
        )

        workflow._apply_consistency_review(
            request=self._request(),
            grounding=grounding,
            content="沈璃看见旧档案上的缺口。",
            report=report,
            conflict_history=[],
        )

        self.assertIsNone(report.story_state_proposal)

    def test_review_salvage_keeps_proposal_when_candidate_fact_is_invalid(self) -> None:
        payload = json.loads(review_json(approved=True, score=95))
        payload["candidate_facts"] = [
            {
                "fact_id": "FACT-BAD",
                "fact_type": "decision",
                "evidence": "沈璃做出决定",
                "chapter_number": 2,
            }
        ]
        payload["story_state_proposal"] = {
            "character_changes": [],
            "relationship_changes": [],
            "foreshadow_changes": [],
            "question_changes": [],
            "thread_changes": [
                {
                    "thread_id": "THREAD-MAINLINE",
                    "after": "advanced",
                    "progress_summary": "主线取得新证据",
                    "evidence": {
                        "excerpt": "沈璃做出决定",
                        "reason": "推动调查",
                    },
                }
            ],
        }
        report, dropped = ChapterWorkflow._parse_review_salvaging_candidate_facts(
            json.dumps(payload, ensure_ascii=False),
            chapter_number=2,
        )
        self.assertTrue(dropped)
        self.assertIsNotNone(report.story_state_proposal)
        self.assertEqual(
            report.story_state_proposal.thread_changes[0].thread_id,
            "THREAD-MAINLINE",
        )

    def test_review_salvage_recovers_registry_id_from_damaged_key(self) -> None:
        payload = json.loads(review_json(approved=True, score=95))
        payload["story_state_proposal"] = {
            "character_changes": [],
            "relationship_changes": [],
            "foreshadow_changes": [
                {
                    # Qwen has emitted this shape in real review output. The
                    # value is a complete ID, while the key is malformed.
                    "foresh,005": "FS-PLAN-005",
                    "after": "reinforced",
                    "evidence": {
                        "excerpt": "铜铃再次发出回声。",
                        "reason": "正文给出新的伏笔证据。",
                    },
                }
            ],
            "question_changes": [],
            "thread_changes": [],
        }

        report, dropped = ChapterWorkflow._parse_review_salvaging_candidate_facts(
            json.dumps(payload, ensure_ascii=False),
            chapter_number=4,
        )

        self.assertIsNotNone(report.story_state_proposal)
        self.assertEqual(
            report.story_state_proposal.foreshadow_changes[0].foreshadow_id,
            "FS-PLAN-005",
        )
        self.assertTrue(
            any("recovered registry identifier" in item for item in dropped)
        )

    async def test_review_retry_merges_exact_obligation_proposals(self) -> None:
        def payload(thread_id: str, excerpt: str) -> str:
            item = json.loads(review_json(approved=True, score=95))
            item["story_state_proposal"] = {
                "character_changes": [],
                "relationship_changes": [],
                "world_changes": [
                    {
                        "state_type": "inventory",
                        "subject_entity_id": "char-main",
                        "key": f"item-{thread_id}",
                        "after": "secured",
                        "evidence": {
                            "excerpt": excerpt,
                            "reason": "该精确正文说明物品状态变化。",
                        },
                    }
                ],
                "foreshadow_changes": [],
                "question_changes": [],
                "thread_changes": [
                    {
                        "thread_id": thread_id,
                        "after": "advanced",
                        "progress_summary": "线程取得进展",
                        "evidence": {
                            "excerpt": excerpt,
                            "reason": "正文逐字支持",
                        },
                    }
                ],
            }
            return json.dumps(item, ensure_ascii=False)

        manager = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    make_result(
                        agent="review",
                        content=payload("THREAD-MAINLINE", "主线证据"),
                    ),
                    make_result(
                        agent="review",
                        content=payload("THREAD-CHAR-main", "人物证据"),
                    ),
                ]
            )
        )
        grounding = ChapterWorkflowGrounding(
            message="[PLAN]",
            metadata={"chapter_number": 2},
            story_state_obligations=(
                {
                    "issue_type": "thread_introduction_overdue",
                    "registry_id": "THREAD-MAINLINE",
                },
                {
                    "issue_type": "thread_introduction_overdue",
                    "registry_id": "THREAD-CHAR-main",
                },
            ),
        )
        _, _, report, error = await ChapterWorkflow(
            manager
        )._execute_review_with_retry(
            self._request(review_retry_attempts=1),
            grounding,
            "主线证据与人物证据",
            1,
            [],
        )
        self.assertIsNone(error)
        self.assertIsNotNone(report)
        self.assertEqual(manager.execute.await_count, 2)
        self.assertEqual(
            {item.thread_id for item in report.story_state_proposal.thread_changes},
            {"THREAD-MAINLINE", "THREAD-CHAR-main"},
        )
        self.assertEqual(
            len(report.story_state_proposal.world_changes),
            2,
        )

    async def test_correction_cannot_borrow_an_omitted_setup_from_the_first_response(self):
        prose = "门口已换了守卫。封条还没有拆。"
        initial = json.loads(review_json(approved=True, score=95))
        initial["story_state_proposal"] = {"foreshadow_changes": [
            {"foreshadow_id": "FS-1", "after": "paid_off",
             "evidence": {"excerpt": "文中并没有这句话", "reason": "不可核对"}},
            {"foreshadow_id": "FS-2", "after": "seeded",
             "evidence": {"excerpt": "封条还没有拆。", "reason": "看得到封条"}},
        ]}
        corrected = json.loads(review_json(approved=True, score=95))
        corrected["summary"] = "FS-2 的铺垫证据不足，不填报。"
        corrected["story_state_proposal"] = {"foreshadow_changes": [
            {"foreshadow_id": "FS-1", "after": "paid_off",
             "evidence": {"excerpt": "门口已换了守卫。", "reason": "换了守卫"}},
        ]}
        grounding = ChapterWorkflowGrounding(
            message="[PLAN]", metadata={"chapter_number": 4},
            story_state_obligations=(
                dict(issue_type="foreshadow_payoff_due", registry_id="FS-1", proposal_required=True,
                     current_chapter_actionable=True, planned_target="撤换守卫"),
                dict(issue_type="foreshadow_setup_due", registry_id="FS-2", proposal_required=True,
                     current_chapter_actionable=True, planned_target="为日后查验封条留下线索", payoff_window=[6, 7]),
                dict(issue_type="foreshadow_setup_due", registry_id="FS-3", proposal_required=False,
                     current_chapter_actionable=True, planned_target="远期线索", payoff_window=[8, 9]),
            ),
        )
        for summary in (corrected["summary"], "整章已审阅。"):
            corrected["summary"] = summary
            manager = SimpleNamespace(execute=AsyncMock(side_effect=[
                make_result(agent="review", content=json.dumps(item, ensure_ascii=False))
                for item in (initial, corrected)
            ]))
            steps, last, report, error = await ChapterWorkflow(manager)._execute_review_with_retry(
                self._request(review_retry_attempts=1), grounding, prose, 1, [],
            )
            self.assertIsNone(error)
            self.assertEqual(len(steps), 2)
            self.assertEqual(steps[0].metadata["missing_story_state_obligation_ids"], ["FS-1"])
            self.assertEqual(steps[0].metadata["unverified_registry_evidence_ids"], ["FS-1"])
            for call in manager.execute.await_args_list:
                task = call.kwargs["context"].instruction
                self.assertIn('"payoff_window": [6, 7]', task)
                self.assertIn("本章铺垫审查（FS-2）", task)
                self.assertIn("本章兑现审查（FS-1）", task)
                self.assertIn("不能用未来事件尚未发生代替理由", task)
                self.assertNotIn("FS-3", task)
            retry = manager.execute.await_args_list[-1].kwargs["context"].instruction
            self.assertIn("引文无法在本章逐字核实：FS-1", retry)
            self.assertNotIn("omitted required registry IDs: FS-1", retry)
            self.assertIn("独立核对先前已列的到期项 FS-2", retry)
            self.assertEqual(last.metadata["missing_story_state_obligation_ids"], ["FS-2"])
            self.assertEqual(last.metadata["unconfirmed_prior_registry_ids"], ["FS-2"])
            self.assertEqual(ChapterWorkflow._registry_transitions(report.story_state_proposal), {"FS-1": "paid_off"})

    async def test_due_deadline_retries_state_extraction_without_rewriting_prose(self) -> None:
        initial = json.loads(review_json(approved=True, score=95))
        repaired = dict(initial)
        repaired["story_state_proposal"] = {
            "thread_changes": [{
                "thread_id": "THREAD-MAINLINE", "after": "introduced",
                "progress_summary": "主角开始行动。",
                "evidence": {"excerpt": "主角握紧了钥匙。", "reason": "正文动作支持引入"},
            }],
        }
        manager = SimpleNamespace(execute=AsyncMock(side_effect=[
            make_result(agent="review", content=json.dumps(initial, ensure_ascii=False)),
            make_result(agent="review", content=json.dumps(repaired, ensure_ascii=False)),
        ]))
        grounding = ChapterWorkflowGrounding(
            message="[PLAN]", metadata={"chapter_number": 1},
            story_state_obligations=({
                "issue_type": "thread_introduction_due", "registry_id": "THREAD-MAINLINE",
                "current_chapter_actionable": True, "proposal_required": True,
            },),
        )
        steps, review_step, report, error = await ChapterWorkflow(manager)._execute_review_with_retry(
            self._request(review_retry_attempts=1), grounding, "主角握紧了钥匙。", 1, [],
        )
        self.assertIsNone(error)
        self.assertEqual(manager.execute.await_count, 2)
        self.assertEqual(report.story_state_proposal.thread_changes[0].after, "introduced")
        self.assertEqual(review_step.metadata["missing_story_state_obligation_ids"], [])
        self.assertTrue(all(step.stage == "review" for step in steps))

    async def test_missing_introduction_locates_only_current_prose_without_crediting_another_actor(self):
        prose = "执笔的少年藏好了信。\n\n“江先生，走吧。”\n江元站在门外。"
        target = {
            "issue_type": "thread_introduction_due", "registry_id": "THREAD-CHAR-x",
            "owner_name": "江元", "proposal_required": True, "current_chapter_actionable": True,
        }
        grounding = ChapterWorkflowGrounding(
            message="[PLAN]", metadata={"chapter_number": 4},
            story_state_obligations=(target,), book_revision_source_content="旧版中江元藏信。",
        )
        failed = review_json(approved=False, score=65)
        manager = SimpleNamespace(execute=AsyncMock(side_effect=[
            make_result(agent="review", content=failed), make_result(agent="review", content=failed),
        ]))
        steps, step, report, error = await ChapterWorkflow(manager)._execute_review_with_retry(
            self._request(review_retry_attempts=1), grounding, prose, 1, [],
        )
        self.assertIsNone(error)
        self.assertFalse(report.approved)
        self.assertEqual(len(steps), 2)
        self.assertEqual(step.metadata["missing_story_state_obligation_ids"], ["THREAD-CHAR-x"])
        first, second = [call.kwargs["context"].instruction for call in manager.execute.await_args_list]
        self.assertNotIn("CURRENT_NAME_LOCATIONS", first)
        lines = second.split("CURRENT_NAME_LOCATIONS\n")[1].splitlines()
        self.assertIn("缺乏证据仍应拒绝", lines[0])
        self.assertEqual(json.loads(lines[1]), {
            "registry_id": "THREAD-CHAR-x", "name": "江元", "name_at": 3,
            "paragraphs": {"1": "执笔的少年藏好了信。", "2": "“江先生，走吧。”", "3": "江元站在门外。"},
        })
        self.assertNotIn("旧版", second)
        self.assertTrue(second.endswith("CHAPTER_BEGIN\n" + prose + "\nCHAPTER_END"))

    def test_name_windows_never_guess_an_alias_or_clip_long_paragraphs(self):
        locate = ChapterWorkflow._character_review_windows
        target = {
            "issue_type": "thread_introduction_due", "registry_id": "THREAD-CHAR-x",
            "owner_name": "江元", "proposal_required": True, "current_chapter_actionable": True,
        }
        missing = ["THREAD-CHAR-x"]
        self.assertFalse(locate("江先生点头。", [target], missing))
        self.assertFalse(locate("江元" + "甲" * 1300, [target], missing))
        self.assertFalse(locate("江元", [target], []))
        for change in ({"proposal_required": False}, {"current_chapter_actionable": False},
                       {"issue_type": "thread_resolution_due"}, {"registry_id": "THREAD-CHAR-y"}):
            self.assertFalse(locate("江元", [{**target, **change}], missing))
        rendered = locate("甲" * 1300 + "\n江元点头。\n" + "乙" * 1500, [target], missing)
        self.assertIn("江元点头。", rendered)
        self.assertNotIn("甲", rendered)
        self.assertNotIn("乙", rendered)

    async def test_thread_deadline_keeps_summary_and_evidence_separate_on_correction(self):
        prose = "掌柜交回了钥匙。林生伸手去接。"
        obligations = tuple(
            dict(issue_type="thread_resolution_due", registry_id=key, proposal_required=True,
                 current_chapter_actionable=True, planned_target=goal)
            for key, goal in (("THREAD-A", "掌柜交回钥匙"), ("THREAD-B", "林生开门"))
        )
        grounding = ChapterWorkflowGrounding(
            message="[PLAN]", metadata={"chapter_number": 7}, story_state_obligations=obligations,
        )
        first = json.loads(review_json(approved=False, score=65))
        first["issues"] = [issue_payload(issue_id="OPEN-DOOR", evidence="林生伸手去接。")]
        first["story_state_proposal"] = {"thread_changes": [{
            "thread_id": "THREAD-A", "progress_summary": "掌柜已还钥匙。", "after": "resolved",
            "evidence": {"excerpt": "掌柜交回了钥匙。", "reason": "已完成交接。"},
        }]}
        for omit in (False, True):
            corrected = json.loads(json.dumps(first))
            entries = corrected["story_state_proposal"]["thread_changes"]
            entries.append({
                "thread_id": "THREAD-B", "progress_summary": "林生还没开门。", "after": "advanced",
                "evidence": {"excerpt": "林生伸手去接。", "reason": "伸手尚未开门。"},
            })
            if omit:
                for entry in entries:
                    del entry["progress_summary"]
            manager = SimpleNamespace(execute=AsyncMock(side_effect=[
                make_result(agent="review", content=json.dumps(item, ensure_ascii=False))
                for item in (first, corrected)
            ]))
            steps, last, report, error = await ChapterWorkflow(manager)._execute_review_with_retry(
                self._request(review_retry_attempts=1), grounding, prose, 1, [],
            )
            self.assertIsNone(error)
            self.assertEqual(len(steps), 2)
            for call in manager.execute.await_args_list:
                prompt = call.kwargs["context"].instruction
                near_text = prompt.split("PREVIOUS_UNRESOLVED_ISSUES_END", 1)[1].split("CHAPTER_BEGIN", 1)[0]
                self.assertIn("thread_id、progress_summary、evidence、after", near_text)
                self.assertIn("evidence.reason 不能代替 progress_summary", near_text)
                self.assertIn("保留 advanced", near_text)
                self.assertTrue(prompt.endswith("CHAPTER_BEGIN\n" + prose + "\nCHAPTER_END"))
            self.assertFalse(report.approved)
            self.assertEqual(report.scores.overall, 65)
            self.assertEqual(report.issues[0].issue_id, "OPEN-DOOR")
            proposal = report.story_state_proposal
            self.assertEqual(ChapterWorkflow._registry_transitions(proposal),
                             {} if omit else {"THREAD-A": "resolved", "THREAD-B": "advanced"})
            self.assertEqual(ChapterWorkflow._missing_story_state_obligation_ids(proposal, obligations),
                             ["THREAD-A", "THREAD-B"] if omit else ["THREAD-B"])
            if omit:
                failure = last.metadata["story_state_proposal_salvage_error"]
                for i in (0, 1):
                    self.assertIn(f"thread_changes.{i}.progress_summary", failure)
                self.assertNotIn("伸手尚未开门", failure)

    def test_thread_entry_reminder_only_applies_to_actionable_thread_deadlines(self):
        target = dict(issue_type="thread_resolution_due", registry_id="THREAD-A", proposal_required=True)
        for change in (dict(proposal_required=False), dict(current_chapter_actionable=False),
                       dict(issue_type="question_resolution_due", registry_id="NQ-1")):
            prompt = ChapterWorkflow._review_instruction(
                "正文", 1, [], self._request(), 7, correction_error="retry",
                story_state_obligations=({**target, **change},),
            )
            self.assertNotIn("REQUIRED_THREAD_ENTRIES", prompt)

    async def test_payoff_retry_identifies_an_insufficient_transition_without_promoting_it(self):
        prose = "铜铃再次发出回声。"
        payload = json.loads(review_json(approved=True, score=90))
        payload["story_state_proposal"] = {"foreshadow_changes": [{
            "foreshadow_id": "FS-12", "after": "reinforced",
            "evidence": {"excerpt": prose, "reason": "只出现了声音。"},
        }]}
        manager = SimpleNamespace(execute=AsyncMock(return_value=make_result(
            agent="review", content=json.dumps(payload, ensure_ascii=False),
        )))
        grounding = ChapterWorkflowGrounding(
            message="[PLAN]", metadata={"chapter_number": 18},
            story_state_obligations=({"issue_type": "foreshadow_payoff_due", "registry_id": "FS-12",
                                      "planned_target": "对抗改变了交接人。", "proposal_required": True,
                                      "current_chapter_actionable": True},),
        )
        steps, last, report, error = await ChapterWorkflow(manager)._execute_review_with_retry(
            self._request(review_retry_attempts=1), grounding, prose, 1, [],
        )
        self.assertIsNone(error)
        self.assertEqual(len(steps), 2)
        retry = manager.execute.call_args_list[1].kwargs["context"].instruction
        self.assertIn('"FS-12": "reinforced"', retry)
        self.assertNotIn("omitted required registry", retry)
        self.assertIn("不得仅修改状态字段", retry)
        self.assertEqual(last.metadata["missing_story_state_obligation_ids"], ["FS-12"])
        self.assertEqual(report.story_state_proposal.foreshadow_changes[0].after, "reinforced")

    async def test_review_retry_reports_missing_state_and_invalid_quotes_together(self) -> None:
        initial = json.loads(review_json(approved=False, score=65))
        initial["issues"] = [issue_payload(
            issue_id="REAL-001", category="pacing", evidence="主角……钥匙",
        )]
        corrected = json.loads(json.dumps(initial))
        corrected["issues"][0]["evidence"] = "主角握紧了钥匙。"
        corrected["story_state_proposal"] = {"thread_changes": [{
            "thread_id": "THREAD-MAINLINE", "after": "introduced",
            "progress_summary": "主角开始行动。",
            "evidence": {"excerpt": "主角握紧了钥匙。", "reason": "正文动作支持引入"},
        }]}
        manager = SimpleNamespace(execute=AsyncMock(side_effect=[
            make_result(agent="review", content=json.dumps(initial, ensure_ascii=False)),
            make_result(agent="review", content=json.dumps(corrected, ensure_ascii=False)),
        ]))
        grounding = ChapterWorkflowGrounding(
            message="[PLAN]", metadata={"chapter_number": 1},
            story_state_obligations=({
                "issue_type": "thread_introduction_due", "registry_id": "THREAD-MAINLINE",
                "current_chapter_actionable": True, "proposal_required": True,
            },),
        )
        steps, _, report, error = await ChapterWorkflow(manager)._execute_review_with_retry(
            self._request(review_retry_attempts=1), grounding, "主角握紧了钥匙。", 1, [],
        )
        self.assertIsNone(error)
        self.assertEqual(manager.execute.await_count, 2)
        correction = manager.execute.call_args_list[1].kwargs["context"].instruction.split(
            "PREVIOUS_REVIEW_VALIDATION_ERROR\n", 1,
        )[1].split("PREVIOUS_REVIEW_VALIDATION_ERROR_END", 1)[0]
        self.assertIn("THREAD-MAINLINE", correction)
        self.assertIn("review_evidence_not_in_current_content:0", correction)
        self.assertEqual(steps[0].metadata["missing_story_state_obligation_ids"], ["THREAD-MAINLINE"])
        self.assertEqual(steps[0].metadata["review_evidence_audit_retry"]["gate_reasons"],
                         ["review_evidence_not_in_current_content:0"])
        self.assertEqual(steps[-1].metadata["review_evidence_audit_retry"]["gate_reasons"], [])
        # Correcting the review contract must not erase a genuine prose defect,
        # raise its score, or cause an extra Writer/Rewrite call.
        self.assertFalse(report.approved)
        self.assertEqual(report.scores.overall, 65)
        self.assertEqual(report.issues[0].issue_id, "REAL-001")
        self.assertTrue(all(call.kwargs["agent_name"] == "review"
                            for call in manager.execute.call_args_list))

    async def test_retry_separates_similar_sentences_without_fixing_the_review(self) -> None:
        first = "他没再说什么，把账本合上，朱笔横搁了回去。"
        second = "周阿福把账本合上，朱笔搁回去，起身去落门闩。"
        unrelated = "周阿福把账本往里推了半寸。"
        prose = unrelated + "\n\n" + first + "\n\n" + second
        splice = "周阿福把账本合上，朱笔横搁了回去。"
        initial = json.loads(review_json(approved=False, score=65))
        initial["issues"] = [issue_payload(evidence=splice)]
        raw = json.dumps(initial, ensure_ascii=False)
        manager = SimpleNamespace(execute=AsyncMock(side_effect=[
            make_result(agent="review", content=raw), make_result(agent="review", content=raw),
        ]))
        steps, step, report, error = await ChapterWorkflow(manager)._execute_review_with_retry(
            self._request(review_retry_attempts=1), None, prose, 1, [],
        )
        self.assertIsNone(error)
        self.assertEqual(len(steps), 2)
        prompts = [call.kwargs["context"].instruction for call in manager.execute.call_args_list]
        self.assertNotIn("CURRENT_CITATION_CONTEXT", prompts[0])
        context = prompts[1].split("CURRENT_CITATION_CONTEXT\n", 1)[1].split(
            "CURRENT_CITATION_CONTEXT_END", 1)[0]
        self.assertIn(first, context)
        self.assertIn(second, context)
        self.assertNotIn(unrelated, context)
        self.assertNotIn(splice, prompts[1])
        self.assertEqual(report.issues[0].evidence, splice)
        self.assertEqual(step.metadata["review_evidence_audit_retry"]["gate_reasons"],
                         ["review_evidence_not_in_current_content:0"])

    async def test_combined_review_retry_exhaustion_preserves_both_hard_failures(self) -> None:
        initial = json.loads(review_json(approved=False, score=65))
        initial["issues"] = [issue_payload(evidence="主角……钥匙")]
        manager = SimpleNamespace(execute=AsyncMock(side_effect=[
            make_result(agent="review", content=json.dumps(initial, ensure_ascii=False)),
            make_result(agent="review", content=json.dumps(initial, ensure_ascii=False)),
        ]))
        grounding = ChapterWorkflowGrounding(
            message="[PLAN]", metadata={"chapter_number": 1},
            story_state_obligations=({
                "issue_type": "thread_introduction_due", "registry_id": "THREAD-MAINLINE",
                "current_chapter_actionable": True, "proposal_required": True,
            },),
        )
        steps, step, report, error = await ChapterWorkflow(manager)._execute_review_with_retry(
            self._request(review_retry_attempts=1), grounding, "主角握紧了钥匙。", 1, [],
        )
        self.assertIsNone(error)
        self.assertEqual(len(steps), 2)
        self.assertEqual(manager.execute.await_count, 2)
        self.assertEqual(step.metadata["missing_story_state_obligation_ids"], ["THREAD-MAINLINE"])
        self.assertEqual(step.metadata["review_evidence_audit_retry"]["gate_reasons"],
                         ["review_evidence_not_in_current_content:0"])
        self.assertFalse(report.approved)
        self.assertEqual(report.scores.overall, 65)

    def test_live_reviews_must_supply_seven_unambiguous_finite_scores(self) -> None:
        valid = score_payload(91)
        for scores in (
            None, {}, {"overall": 91},
            {**valid, "overall_score": 72}, {**valid, "world": 75},
            *({**valid, "pacing": value} for value in (
                "NaN", float("nan"), "Infinity", "1e999", 101, -1, None, False, "?"
            )),
        ):
            raw = json.dumps({"approved": True, "summary": "ok", "scores": scores})
            for parse in (ChapterWorkflow._parse_review,
                          ChapterWorkflow._parse_review_salvaging_candidate_facts):
                with self.subTest(scores=scores, parse=parse.__name__):
                    with self.assertRaises(ReviewOutputParseError):
                        parse(raw, live=True)

    def test_live_low_scores_remain_low(self) -> None:
        raw = review_json(approved=True, score=9)
        report = ChapterWorkflow._parse_review(raw, live=True)
        self.assertEqual(report.scores.model_dump(), score_payload(9))
        self.assertFalse(report.scores_normalized)

    async def test_missing_scores_cannot_pass_via_final_salvage_after_truncation(self) -> None:
        manager = SimpleNamespace(execute=AsyncMock(side_effect=[
            make_result(agent="chapter", content="Draft."),
            make_result(agent="review", content=review_json(approved=True, include_scores=False)),
            make_result(agent="review", content="{", finish_reason="length"),
        ]))
        result = await ChapterWorkflow(manager).run(self._request(review_retry_attempts=1))
        self.assertFalse(result.quality_gate_passed)
        self.assertIsNone(result.review_report)
        self.assertEqual(manager.execute.await_count, 3)
        self.assertIn("seven explicit scores", manager.execute.await_args_list[-1].kwargs["context"].instruction)

    def test_missing_scores_are_inferred(
        self,
    ) -> None:

        report = ChapterWorkflow._parse_review(
            review_json(
                approved=True,
                include_scores=False,
            )
        )

        self.assertTrue(
            report.scores_inferred
        )
        self.assertEqual(
            report.scores.overall,
            90.0,
        )

    def test_ten_point_scores_are_normalized(
        self,
    ) -> None:

        payload = {
            "approved": True,
            "summary": "Approved.",
            "scores": score_payload(
                8.5
            ),
            "issues": [],
        }

        report = ChapterWorkflow._parse_review(
            json.dumps(
                payload
            )
        )

        self.assertTrue(
            report.scores_normalized
        )
        self.assertEqual(
            report.scores.overall,
            85.0,
        )

    def test_review_normalizes_flat_scorecard_retry(self) -> None:
        payload = json.loads(review_json(approved=True, score=95))
        scores = payload.pop("scores")
        payload.update(scores)
        report = ChapterWorkflow._parse_review(
            json.dumps(payload),
            chapter_number=2,
        )
        self.assertTrue(report.approved)
        self.assertEqual(report.scores.overall, 95.0)
        self.assertEqual(report.scores.prose_quality, 95.0)

    def test_review_normalizes_structured_details_without_losing_issue(
        self,
    ) -> None:
        payload = {
            "approved": True,
            "summary": "The chapter is readable but has one world-rule issue.",
            "story": {"title": "Ignored narrative recap"},
            "details": {
                "moderate_issues": [
                    {
                        "type": "world_rule_violation",
                        "description": "The device bypasses the optical maze.",
                        "location": "scene two",
                    }
                ]
            },
            "recommendations": {
                "moderate_issue_resolution": (
                    "Route the device through the optical maze."
                )
            },
        }

        report = ChapterWorkflow._parse_review(
            json.dumps(payload),
            chapter_number=2,
        )

        self.assertTrue(report.approved)
        self.assertTrue(report.scores_inferred)
        self.assertEqual(len(report.issues), 1)
        issue = report.issues[0]
        self.assertEqual(issue.severity, "moderate")
        self.assertEqual(issue.category, "world_rule_violation")
        self.assertEqual(issue.evidence, "scene two")
        self.assertEqual(
            issue.recommendation,
            "Route the device through the optical maze.",
        )

    def test_review_normalizes_compliance_issue_and_drops_invalid_fact(
        self,
    ) -> None:
        payload = {
            "approved": True,
            "summary": "One world-rule issue remains.",
            "scores": score_payload(85.0),
            "issues": [
                {
                    "type": "world_rule_violation",
                    "description": "The device bypasses the optical maze.",
                    "severity": "moderate",
                }
            ],
            "candidate_facts": [
                {
                    "type": "fact",
                    "description": "An unstructured optional fact.",
                }
            ],
            "compliance": {
                "story_bible": {
                    "violations": [
                        {
                            "description": (
                                "Route the device through the optical maze."
                            ),
                            "location": "chapter_02_scene_02",
                        }
                    ]
                }
            },
        }

        report, dropped = (
            ChapterWorkflow._parse_review_salvaging_candidate_facts(
                json.dumps(payload),
                chapter_number=2,
            )
        )

        self.assertEqual(len(report.issues), 1)
        self.assertEqual(report.issues[0].evidence, "chapter_02_scene_02")
        self.assertEqual(
            report.issues[0].recommendation,
            "Route the device through the optical maze.",
        )
        self.assertEqual(report.candidate_facts, [])
        self.assertTrue(
            any(item.startswith("candidate_facts.0:") for item in dropped)
        )

    async def test_low_score_triggers_rewrite_without_issues(
        self,
    ) -> None:

        manager = SimpleNamespace()
        manager.execute = AsyncMock(
            side_effect=[
                make_result(
                    agent="chapter",
                    content="Draft.",
                ),
                make_result(
                    agent="review",
                    content=review_json(
                        approved=True,
                        score=65.0,
                    ),
                ),
                make_result(
                    agent="rewrite",
                    content="Improved.",
                ),
                make_result(
                    agent="review",
                    content=review_json(
                        approved=True,
                        score=90.0,
                    ),
                ),
            ]
        )

        result = await ChapterWorkflow(
            manager
        ).run(
            self._request()
        )

        self.assertEqual(
            result.status,
            "completed",
        )
        self.assertTrue(
            result.quality_gate_passed
        )
        self.assertEqual(
            result.revision_rounds,
            1,
        )

    async def test_issue_id_is_assigned_and_resolved(
        self,
    ) -> None:

        manager = SimpleNamespace()
        manager.execute = AsyncMock(
            side_effect=[
                make_result(
                    agent="chapter",
                    content="Draft.",
                ),
                make_result(
                    agent="review",
                    content=review_json(
                        approved=False,
                        issues=[
                            issue_payload(evidence="Draft.")
                        ],
                    ),
                ),
                make_result(
                    agent="rewrite",
                    content="Revised.",
                ),
                make_result(
                    agent="review",
                    content=review_json(
                        approved=True
                    ),
                ),
            ]
        )

        result = await ChapterWorkflow(
            manager
        ).run(
            self._request()
        )

        self.assertEqual(
            result.review_history[
                0
            ].issues[0].issue_id,
            "ISSUE-001",
        )
        self.assertEqual(
            result.issue_tracker[
                0
            ].status,
            "resolved",
        )
        self.assertEqual(
            result.unresolved_issue_ids,
            [],
        )
        self.assertEqual(
            [
                item.transition
                for item
                in result.issue_transitions
            ],
            [
                "new",
                "resolved",
            ],
        )

    async def test_persisting_issue_reuses_id(
        self,
    ) -> None:

        manager = SimpleNamespace()
        manager.execute = AsyncMock(
            side_effect=[
                make_result(
                    agent="chapter",
                    content="Draft.",
                ),
                make_result(
                    agent="review",
                    content=review_json(
                        approved=False,
                        issues=[
                            issue_payload(evidence="Draft.")
                        ],
                    ),
                ),
                make_result(
                    agent="rewrite",
                    content="Revised.",
                ),
                make_result(
                    agent="review",
                    content=review_json(
                        approved=False,
                        issues=[
                            issue_payload(
                                issue_id=(
                                    "ISSUE-001"
                                ),
                                evidence="Revised.",
                            )
                        ],
                    ),
                ),
            ]
        )

        result = await ChapterWorkflow(
            manager
        ).run(
            self._request(
                max_revision_rounds=1
            )
        )

        self.assertEqual(
            result.status,
            "max_revisions_reached",
        )
        self.assertEqual(
            result.unresolved_issue_ids,
            [
                "ISSUE-001"
            ],
        )
        self.assertEqual(
            [
                item.transition
                for item
                in result.issue_transitions
            ],
            [
                "new",
                "persisting",
            ],
        )

    async def test_second_rewrite_receives_only_unresolved_issue(
        self,
    ) -> None:

        first_issues = [
            issue_payload(
                category="continuity",
                issue="Conflict A.",
                evidence="Draft.",
                recommendation="Fix A.",
            ),
            issue_payload(
                category="pacing",
                issue="Conflict B.",
                evidence="Draft.",
                recommendation="Fix B.",
            ),
        ]

        manager = SimpleNamespace()
        manager.execute = AsyncMock(
            side_effect=[
                make_result(
                    agent="chapter",
                    content="Draft.",
                ),
                make_result(
                    agent="review",
                    content=review_json(
                        approved=False,
                        issues=first_issues,
                    ),
                ),
                make_result(
                    agent="rewrite",
                    content="Revision one.",
                ),
                make_result(
                    agent="review",
                    content=review_json(
                        approved=False,
                        issues=[
                            issue_payload(
                                issue_id=(
                                    "ISSUE-002"
                                ),
                                category="pacing",
                                issue="Conflict B.",
                                evidence="Revision one.",
                                recommendation=(
                                    "Fix B."
                                ),
                            )
                        ],
                    ),
                ),
                make_result(
                    agent="rewrite",
                    content="Revision two.",
                ),
                make_result(
                    agent="review",
                    content=review_json(
                        approved=True
                    ),
                ),
            ]
        )

        result = await ChapterWorkflow(
            manager
        ).run(
            self._request(
                max_revision_rounds=2
            )
        )

        self.assertEqual(
            result.status,
            "completed",
        )

        second_rewrite_context = (
            manager.execute
            .await_args_list[4]
            .kwargs["context"]
        )

        self.assertIn(
            "ISSUE-002",
            second_rewrite_context.instruction,
        )
        self.assertNotIn(
            "ISSUE-001",
            second_rewrite_context.instruction,
        )

    def test_revision_diff_summary(
        self,
    ) -> None:

        diff = build_revision_diff(
            before="abc",
            after="abXYZ",
            round_index=1,
        )

        self.assertTrue(
            diff.changed
        )
        self.assertEqual(
            diff.before_length,
            3,
        )
        self.assertEqual(
            diff.after_length,
            5,
        )
        self.assertLess(
            diff.similarity_ratio,
            1.0,
        )

    async def test_dimension_score_reason_is_reported(
        self,
    ) -> None:

        payload = {
            "approved": True,
            "summary": "Pacing is weak.",
            "scores": (
                score_payload(
                    90.0
                )
                | {
                    "pacing": 60.0,
                    "overall": 85.0,
                }
            ),
            "issues": [],
        }

        manager = SimpleNamespace()
        manager.execute = AsyncMock(
            side_effect=[
                make_result(
                    agent="chapter",
                    content="Draft.",
                ),
                make_result(
                    agent="review",
                    content=json.dumps(
                        payload
                    ),
                ),
            ]
        )

        result = await ChapterWorkflow(
            manager
        ).run(
            self._request(
                auto_rewrite=False
            )
        )

        self.assertIn(
            "dimension_score_below_threshold:pacing",
            result.quality_gate_reasons,
        )


class WorkflowOpenApiTests(
    unittest.TestCase
):

    def test_quality_tracking_fields_are_registered(
        self,
    ) -> None:

        from app.main import app

        schema = app.openapi()
        paths = set(
            schema.get(
                "paths",
                {}
            ).keys()
        )
        components = (
            schema
            .get("components", {})
            .get("schemas", {})
        )

        request_schema = components[
            "ChapterWorkflowRequest"
        ]

        result_schema = components[
            "ChapterWorkflowResult"
        ]

        step_schema = components[
            "WorkflowStep"
        ]

        self.assertIn(
            "/api/v1/workflows/chapter",
            paths,
        )

        for name in [
            "minimum_overall_score",
            "minimum_dimension_score",
            "require_all_issues_resolved",
        ]:

            self.assertIn(
                name,
                request_schema[
                    "properties"
                ],
            )

        for name in [
            "quality_scores",
            "quality_score_history",
            "issue_tracker",
            "issue_transitions",
            "unresolved_issue_ids",
            "quality_gate_reasons",
            "revision_diffs",
        ]:

            self.assertIn(
                name,
                result_schema[
                    "properties"
                ],
            )

        self.assertIn(
            "round_index",
            step_schema[
                "properties"
            ],
        )
        self.assertIn(
            "attempt_index",
            step_schema[
                "properties"
            ],
        )

        for schema_name in [
            "ReviewScores",
            "TrackedIssue",
            "IssueTransition",
            "RevisionDiffSummary",
        ]:

            self.assertIn(
                schema_name,
                components,
            )
