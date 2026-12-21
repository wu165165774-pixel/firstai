from __future__ import annotations

import hashlib
import json
import unittest
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

from app.agents.bootstrap import create_agent_manager
from app.agents.review_agent import ReviewAgent
from app.agents.schemas import AgentContext, AgentResult
from app.benchmarks.book_briefs import build_fixed_book_brief
from app.llm.schemas import ChatResponse, TokenUsage
from app.novels.schemas import BookBrief
from app.story_bible_generation.grounding_review import (
    StoryBibleGroundingReviewError,
    StoryBibleGroundingReviewService,
    named_nickname_violations,
)
from app.story_bible_generation.schemas import (
    StoryBibleCandidate,
    StoryBibleGenerateRequest,
)


def brief() -> BookBrief:
    value = build_fixed_book_brief("mystery").brief.model_dump(mode="json")
    value.update(
        {
            "novel_id": "grounding-review-novel",
            "project_revision": 2,
            "is_ready_for_outline": True,
            "blocking_fields": [],
            "advisory_fields": [],
            "updated_at": "2026-11-27T00:00:00Z",
        }
    )
    return BookBrief.model_validate(value)


def candidate() -> StoryBibleCandidate:
    return StoryBibleCandidate(
        world={"premise": "父亲在事故前夜的异常行为改变了调查方向。"},
        characters=[{"canonical_name": "沈璃"}],
        locations=[{"name": "档案馆"}],
        rules=[
            {
                "name": "证据保全",
                "constraint": "调查只能观察、拍摄、扫描或比对证据，不得修改物证。",
            }
        ],
        themes=["真相与责任"],
    )


class FakeAgentManager:
    def __init__(self, payload: Any) -> None:
        self.payload = payload
        self.calls: list[tuple[str, Any]] = []

    async def execute(self, name: str, context: Any) -> AgentResult:
        self.calls.append((name, context))
        content = (
            self.payload
            if isinstance(self.payload, str)
            else json.dumps(self.payload, ensure_ascii=False)
        )
        return AgentResult(
            agent="review",
            content=content,
            provider="deepseek",
            model="deepseek-flash",
            latency_ms=12.5,
            usage=TokenUsage(
                prompt_tokens=200,
                completion_tokens=80,
                total_tokens=280,
            ),
        )


class SequencedFakeAgentManager(FakeAgentManager):
    def __init__(self, payloads: list[Any]) -> None:
        super().__init__(payloads[0])
        self.payloads = payloads
        self.response_index = 0

    async def execute(self, name: str, context: Any) -> AgentResult:
        self.payload = self.payloads[self.response_index]
        self.response_index += 1
        return await super().execute(name, context)


def request() -> StoryBibleGenerateRequest:
    return StoryBibleGenerateRequest(
        instruction="生成悬疑故事设定",
        provider="deepseek",
        model="deepseek-flash",
    )


class StoryBibleGroundingReviewTests(unittest.IsolatedAsyncioTestCase):
    def test_author_layer_prompt_does_not_infer_specific_work_contradictions(self):
        selected_brief = brief().model_copy(update={
            "style_guide": {
                "structure": "请自行创作画作来历和署名缘由，在作者层先想清答案再安排线索。"
            },
        })
        prompt = StoryBibleGroundingReviewService._instruction(
            selected_brief.model_dump(mode="json"), candidate().model_dump(mode="json")
        )

        self.assertIn(
            "Do not infer a contradiction from a character's general skill",
            prompt,
        )
        self.assertIn(
            "unless the Brief explicitly requires that exact allocation",
            prompt,
        )
        self.assertIn(
            "do not require the same motive or full answer to be duplicated",
            prompt,
        )
        self.assertIn("Do not infer the date of a painting solely from", prompt)
        self.assertIn("future two-way interaction", prompt)
        self.assertNotIn("nickname", prompt)

    async def test_source_review_uses_dedicated_system_prompt_and_preserves_blocker(self):
        payload = {
            "decision": "review_required",
            "findings": [{
                "candidate_path": "world.premise",
                "candidate_excerpt": "父亲在事故前夜的异常行为",
                "brief_path": None, "brief_excerpt": None,
                "severity": "major", "issue": "unsupported history",
                "recommendation": "remove the unsupported history",
            }],
            "summary": "Material unsupported history.",
        }
        llm = SimpleNamespace(chat=AsyncMock(return_value=ChatResponse(
            content=json.dumps(payload, ensure_ascii=False),
            provider="deepseek", model="deepseek-test",
        )))
        manager = create_agent_manager(llm)

        report = await StoryBibleGroundingReviewService(manager).review(
            user_id="review-user", brief=brief(), candidate=candidate(),
            request=StoryBibleGenerateRequest(instruction="复核来源", provider="deepseek"),
        )

        llm.chat.assert_awaited_once()
        actual_request = llm.chat.await_args.args[1]
        system_prompt = actual_request.messages[0].content
        self.assertIn("source-grounding reviewer", system_prompt)
        self.assertIn("absence from memory is not a defect", " ".join(system_prompt.split()))
        self.assertIn("explicitly delegated question", " ".join(system_prompt.split()))
        self.assertIn("question alone never delegates its answer", " ".join(system_prompt.split()))
        self.assertIn("unexplained access to private facts", " ".join(system_prompt.split()))
        self.assertNotIn("When a statement is absent from confirmed", system_prompt)
        self.assertEqual(len(actual_request.messages), 2)
        self.assertTrue(report.blocking)
        self.assertEqual(report.findings[0].candidate_excerpt, payload["findings"][0]["candidate_excerpt"])

        # Reusing the same registered agent must not leak this task's prompt
        # into a later ordinary chapter review.
        await manager.execute("review", AgentContext(
            user_id="review-user", novel_id="review-novel",
            instruction="审阅本章文笔和节奏", use_memory=False, use_canon=False,
        ))
        ordinary_request = llm.chat.await_args.args[1]
        self.assertEqual(ordinary_request.messages[0].content, ReviewAgent._system_prompt())
        self.assertNotIn("source-grounding reviewer", ordinary_request.messages[0].content)
        self.assertNotIn("explicitly delegated question", ordinary_request.messages[0].content)

    async def test_citation_context_preserves_arbitrary_style_guide_keys(self):
        original_brief = brief().model_copy(update={
            "style_guide": {"叙述距离": "贴近人物", "voice.tone": "克制"},
        })
        manager = FakeAgentManager({
            "decision": "pass", "findings": [], "summary": "No material issue.",
        })

        report = await StoryBibleGroundingReviewService(manager).review(
            user_id="review-user", brief=original_brief,
            candidate=candidate(), request=request(),
        )

        self.assertFalse(report.blocking)
        self.assertEqual(len(manager.calls), 1)
        self.assertIn('"style_guide.叙述距离":"贴近人物"', manager.calls[0][1].instruction)
        self.assertIn('"style_guide.voice.tone":"克制"', manager.calls[0][1].instruction)
        self.assertEqual(original_brief.style_guide, {"叙述距离": "贴近人物", "voice.tone": "克制"})

    async def test_source_index_pairs_do_not_repair_a_wrong_citation(self):
        original_brief = brief().model_copy(update={
            "additional_requirements": [
                "主管已批准具体创作设计：既有卷宗可比对。",
                "主管已批准具体创作设计：观察范围仅限东侧。",
            ],
        })
        source_text = original_brief.additional_requirements[1]
        manager = FakeAgentManager({
            "decision": "review_required",
            "findings": [{
                "candidate_path": "world.premise",
                "candidate_excerpt": "父亲在事故前夜的异常行为",
                "brief_path": "additional_requirements[0]",
                "brief_excerpt": source_text,
                "severity": "major", "issue": "unsupported history",
                "recommendation": "remove it",
            }],
            "summary": "wrong source index must remain invalid",
        })

        with self.assertRaises(StoryBibleGroundingReviewError) as caught:
            await StoryBibleGroundingReviewService(manager).review(
                user_id="review-user", brief=original_brief,
                candidate=candidate(), request=request(),
            )

        self.assertEqual(len(manager.calls), 2)
        for _, context in manager.calls:
            self.assertIn(json.dumps({
                "additional_requirements[1]": source_text,
            }, ensure_ascii=False, separators=(",", ":"))[1:-1], context.instruction)
        self.assertTrue(all(not item["valid"] for item in caught.exception.review_attempts))
        self.assertIn("additional_requirements[0]", str(caught.exception))
        self.assertEqual(original_brief.additional_requirements[1], source_text)

    def test_truncated_outer_report_does_not_salvage_an_inner_finding_or_pass(self):
        truncated = '{"decision":"review_required","findings":[{"decision":"pass","findings":[],"summary":"inner only"}'
        with self.assertRaisesRegex(StoryBibleGroundingReviewError, "incomplete or invalid JSON"):
            StoryBibleGroundingReviewService._extract_json(truncated)

    async def test_invalid_citation_is_corrected_once_without_accepting_a_valid_blocker(self):
        invalid = {
            "decision": "review_required",
            "findings": [{
                "candidate_path": "world.premise",
                "candidate_excerpt": "父亲在事故前夜的异常行为",
                "brief_path": "premise",
                "brief_excerpt": "DO_NOT_ECHO_IN_CORRECTION",
                "severity": "major", "issue": "unsupported private history",
                "recommendation": "remove the unsupported addition",
            }],
            "summary": "material unsupported history",
        }
        corrected = json.loads(json.dumps(invalid))
        corrected["findings"][0].update(brief_path=None, brief_excerpt=None)

        class SequenceManager(FakeAgentManager):
            async def execute(self, name, context):
                self.payload = invalid if not self.calls else corrected
                return await super().execute(name, context)

        manager = SequenceManager(None)
        original_brief = brief()
        original_candidate = candidate()
        report = await StoryBibleGroundingReviewService(manager).review(
            user_id="review-user", brief=original_brief,
            candidate=original_candidate, request=request(),
        )

        self.assertTrue(report.blocking)
        self.assertEqual(len(manager.calls), 2)
        self.assertEqual([item["valid"] for item in report.attempts], [False, True])
        self.assertEqual(report.attempts[0]["brief_sha256"], report.attempts[1]["brief_sha256"])
        self.assertEqual(report.attempts[0]["candidate_sha256"], report.attempts[1]["candidate_sha256"])
        for attempt, (_, context) in zip(report.attempts, manager.calls, strict=True):
            self.assertEqual(
                attempt["instruction_sha256"], hashlib.sha256(context.instruction.encode("utf-8")).hexdigest(),
            )
        self.assertNotEqual(report.attempts[0]["instruction_sha256"], report.attempts[1]["instruction_sha256"])
        self.assertEqual(json.loads(report.attempts[0]["content"]), invalid)
        self.assertEqual(json.loads(report.attempts[1]["content"]), corrected)
        self.assertIn(manager.calls[0][1].instruction, manager.calls[1][1].instruction)
        self.assertNotIn("DO_NOT_ECHO_IN_CORRECTION", manager.calls[1][1].instruction)
        self.assertEqual(report.prompt_tokens, 400)
        self.assertEqual(report.completion_tokens, 160)
        self.assertEqual(original_candidate, candidate())
        self.assertEqual(original_brief, brief())

    async def test_coverage_uses_frozen_ids_even_with_gaps_and_multiple_facts_per_task(self):
        source = brief().model_copy(update={
            "constraints": ["必须提及调查。", "不得改动现场。"],
            "style_guide": {"structure": "请自行创作事故原因，在作者层先确定答案。"},
            "additional_requirements": ["在作者层说明事故起因与来历。", "开头简短。", "在作者层解释调查方向。"],
        })
        row = {"requirement_id": "REQ-003", "brief_path": "additional_requirements[0]",
               "brief_excerpt": "事故起因与来历", "candidate_path": "world.premise", "candidate_excerpt": "事故前夜"}
        other = dict(row, requirement_id="REQ-005", brief_path="additional_requirements[2]",
                     brief_excerpt="调查方向", candidate_excerpt="改变了调查方向")
        report = {"decision": "pass", "summary": "仅用于引文结构测试。", "findings": [],
                  "author_layer_coverage": [row, dict(row, candidate_excerpt="父亲"), other]}
        manager = FakeAgentManager(report)
        with self.assertRaisesRegex(StoryBibleGroundingReviewError, "duplicate"):
            await StoryBibleGroundingReviewService(manager).review(
                user_id="review-user", brief=source, candidate=candidate(), request=request())
        self.assertEqual(len(manager.calls), 2)
        first, retry = [ctx.instruction for _, ctx in manager.calls]
        self.assertIn("恰好 2 行", first)
        self.assertIn("REQ-003 → additional_requirements[0]", first)
        self.assertIn("REQ-005 → additional_requirements[2]", first)
        self.assertNotIn("REQ-004 →", first)
        self.assertIn("duplicate author-layer requirement REQ-003", retry)
        self.assertNotIn("仅用于引文结构测试", retry)
        self.assertNotIn("恰好 2 行", StoryBibleGroundingReviewService._instruction(
            dict(source.model_dump(mode="json"), additional_requirements=[]), {}))

    async def test_saved_grounding_replays_frozen_inputs_and_only_the_final_valid_attempt(self):
        import copy
        import hashlib

        source = brief().model_copy(update={
            "constraints": [],
            "style_guide": {"structure": "请自行创作事故原因，在作者层先确定答案。"},
            "additional_requirements": ["在作者层说明事故起因与来历。"],
        })
        row = {"requirement_id": "REQ-001", "brief_path": "additional_requirements[0]",
               "brief_excerpt": "事故起因", "candidate_path": "world.premise", "candidate_excerpt": "事故前夜"}
        answer = {"decision": "pass", "summary": "复核通过。", "findings": [], "author_layer_coverage": [row]}
        manager = FakeAgentManager(answer)
        service = StoryBibleGroundingReviewService(manager)
        report = await service.review(user_id="owner", brief=source, candidate=candidate(), request=request())
        frozen = source.model_dump(mode="json")
        record = {"candidate": candidate().model_dump(mode="json"), "provider": "deepseek",
                  "model": report.model, "metadata": {"brief_grounding_review": report.model_dump(mode="json")}}
        service.check_saved_grounding(frozen, record)
        citation = dict(requirement_id="REQ-001", validation_method="deepseek_grounded",
                        evidence_paths=["world.premise"], evidence_excerpts=["事故前夜"])
        service.check_saved_grounding(frozen, record, coverage={"requirements": [citation]})
        for replacement in (dict(evidence_paths=["world.title"]), dict(evidence_excerpts=["前夜"]),
                            dict(requirement_id="REQ-002"), dict(evidence_paths=["world.premise", "world.title"])):
            with self.subTest(replacement=replacement), self.assertRaisesRegex(ValueError, "coverage"):
                service.check_saved_grounding(frozen, record, coverage={
                    "requirements": [dict(citation, **replacement)],
                })
        saved = record["metadata"]["brief_grounding_review"]
        attempt = saved["attempts"][0]

        def modified(raw, **fields):
            text = json.dumps(raw, ensure_ascii=False)
            return dict(attempt, content=text, output_sha256=hashlib.sha256(text.encode()).hexdigest(), **fields)

        invalid = modified(dict(answer, author_layer_coverage=[row, row]), valid=False)
        second = dict(attempt, attempt=2)
        corrected = dict(saved, attempts=[invalid, second])
        service.check_saved_grounding(frozen, dict(record, metadata={"brief_grounding_review": corrected}))
        for attempts in (
            [], [second], [dict(attempt, valid=False)], [dict(attempt, valid=1)],
            [dict(attempt, model="substituted")], [dict(attempt, brief_sha256="a" * 64)],
            [dict(attempt, candidate_sha256="b" * 64)], [dict(attempt, content="{}")],
            [modified(dict(answer, author_layer_coverage=[]))],
            [modified(dict(answer, author_layer_coverage=[dict(row, candidate_excerpt="编造")]))],
            [modified(dict(answer, decision="review_required"))],
            [dict(attempt, valid=False), second], [invalid, dict(second, attempt=3)],
            [dict(invalid, output_sha256="c" * 64), second],
        ):
            with self.subTest(attempts=len(attempts)), self.assertRaises(ValueError):
                service.check_saved_grounding(frozen, dict(record, metadata={
                    "brief_grounding_review": dict(saved, attempts=attempts),
                }))
        for metadata in ({}, {"brief_grounding_review": {}},
                         {"brief_grounding_review": dict(saved, author_layer_coverage=[])},
                         {"brief_grounding_review": dict(saved, summary="替换审读")},
                         {"brief_grounding_review": dict(saved, model="substituted")}):
            with self.subTest(keys=list(metadata)), self.assertRaises(ValueError):
                service.check_saved_grounding(frozen, dict(record, metadata=metadata))
        changed = copy.deepcopy(record)
        changed["candidate"]["world"]["premise"] += "后来改过。"
        with self.assertRaises(ValueError):
            service.check_saved_grounding(frozen, changed)
        self.assertEqual(len(manager.calls), 1)

    async def test_invalid_coverage_cannot_erase_an_individually_verified_blocker(self):
        source = brief().model_copy(update={
            "style_guide": {"structure": "请自行创作事故原因，在作者层先确定答案。"},
            "additional_requirements": ["在作者层写清事故原因及人物关系。"],
        })
        finding = {
            "candidate_path": "world.premise", "candidate_excerpt": "父亲在事故前夜",
            "brief_path": "additional_requirements[0]", "brief_excerpt": "事故原因及人物关系",
            "severity": "major", "issue": "DO_NOT_ECHO_ISSUE", "recommendation": "DO_NOT_ECHO_ADVICE",
        }
        row = {"requirement_id": f"REQ-{len(source.constraints) + 1:03d}",
               **{k: v for k, v in finding.items() if k.endswith(("_path", "_excerpt"))}}
        payload = {
            "decision": "review_required", "summary": "Missing relationship.",
            "findings": [finding], "author_layer_coverage": [row, row],
        }
        manager = FakeAgentManager(payload)
        service = StoryBibleGroundingReviewService(manager)
        with self.assertRaisesRegex(StoryBibleGroundingReviewError, "failed semantic grounding") as caught:
            await service.review(user_id="review-user", brief=source, candidate=candidate(), request=request())
        self.assertEqual(len(manager.calls), 1)
        self.assertIn("事故原因及人物关系", str(caught.exception))
        self.assertNotIn("DO_NOT_ECHO", str(caught.exception))
        attempts = caught.exception.review_attempts
        self.assertFalse(attempts[0]["valid"])
        self.assertIn("duplicate", attempts[0]["error"])
        self.assertEqual(json.loads(attempts[0]["content"]), payload)

        history = attempts + [{"valid": True, "content": '{"decision":"pass","findings":[]}'}]
        saved = {"candidate": candidate().model_dump(mode="json"),
                 "metadata": {"brief_grounding_review": {"attempts": history}}}
        with self.assertRaisesRegex(ValueError, "unresolved cited findings"):
            service.check_saved_grounding(source.model_dump(mode="json"), saved)

    def test_invalid_report_only_retains_material_findings_with_matching_quotes(self):
        finding = {
            "candidate_path": "world.premise", "candidate_excerpt": "父亲在事故前夜",
            "severity": "critical", "issue": "Unsupported addition", "recommendation": "Remove.",
        }
        payload = {"story_bible_grounding_review": {"findings": [
            {**finding, "candidate_excerpt": "缺失引文"}, {**finding, "severity": "minor"},
            {**finding, "brief_path": "premise", "brief_excerpt": "错误来源"},
            {**finding, "unexpected": "invalid"}, finding,
        ]}}
        blockers = StoryBibleGroundingReviewService.cited_findings(
            [{"content": json.dumps(payload)}],
            candidate=candidate().model_dump(mode="json"), brief=brief().model_dump(mode="json"),
        )
        self.assertEqual([item.severity for item in blockers], ["critical"])
        for valid, expected in ((True, ["minor", "critical"]), (False, ["critical"])):
            feedback = StoryBibleGroundingReviewService.cited_findings(
                [{"content": json.dumps(payload), "valid": valid}], include_advisory=True,
                candidate=candidate().model_dump(mode="json"), brief=brief().model_dump(mode="json"),
            )
            self.assertEqual([item.severity for item in feedback], expected)

    async def test_twice_invalid_review_preserves_both_outputs_and_stops(self):
        manager = FakeAgentManager("invalid review DO_NOT_ECHO")
        with self.assertRaises(StoryBibleGroundingReviewError) as caught:
            await StoryBibleGroundingReviewService(manager).review(
                user_id="review-user", brief=brief(), candidate=candidate(), request=request(),
            )
        self.assertEqual(len(manager.calls), 2)
        self.assertEqual(len(caught.exception.review_attempts), 2)
        self.assertTrue(all(not item["valid"] for item in caught.exception.review_attempts))
        self.assertNotIn("DO_NOT_ECHO", str(caught.exception))

    async def test_correction_provider_failure_preserves_first_attempt_without_retry(self):
        class FailingCorrectionManager(FakeAgentManager):
            async def execute(self, name, context):
                if self.calls:
                    self.calls.append((name, context))
                    raise RuntimeError("provider secret")
                return await super().execute(name, context)

        manager = FailingCorrectionManager("invalid JSON")
        with self.assertRaises(StoryBibleGroundingReviewError) as caught:
            await StoryBibleGroundingReviewService(manager).review(
                user_id="review-user", brief=brief(), candidate=candidate(), request=request(),
            )
        self.assertEqual(len(manager.calls), 2)
        self.assertEqual(caught.exception.review_attempts[0]["content"], "invalid JSON")
        self.assertNotIn("provider secret", str(caught.exception))

    async def test_invalid_schema_diagnostic_omits_model_values(self):
        manager = FakeAgentManager(
            {
                "decision": "review_required",
                "findings": [
                    {
                        "candidate_path": "world.premise",
                        "candidate_excerpt": "父亲在事故前夜的异常行为",
                        "brief_path": None,
                        "brief_excerpt": None,
                        "severity": "fatal-secret-value",
                        "issue": "unsupported addition",
                        "recommendation": "remove it",
                    }
                ],
                "summary": "invalid reviewer output",
                "sensitive_marker": "DO_NOT_ECHO_THIS",
            }
        )
        service = StoryBibleGroundingReviewService(manager)

        with self.assertRaises(StoryBibleGroundingReviewError) as caught:
            await service.review(
                user_id="review-user",
                brief=brief(),
                candidate=candidate(),
                request=StoryBibleGenerateRequest(
                    instruction="生成悬疑故事设定",
                    provider="deepseek",
                ),
            )

        message = str(caught.exception)
        self.assertIn("schema_invalid[", message)
        self.assertIn("findings.0.severity:literal_error", message)
        self.assertIn("sensitive_marker:extra_forbidden", message)
        self.assertNotIn("fatal-secret-value", message)
        self.assertNotIn("DO_NOT_ECHO_THIS", message)

    async def test_deepseek_structured_review_disables_hidden_reasoning(self):
        manager = FakeAgentManager(
            {
                "decision": "pass",
                "findings": [],
                "summary": "No material unsupported additions.",
            }
        )
        service = StoryBibleGroundingReviewService(manager)
        deepseek_request = StoryBibleGenerateRequest(
            instruction="生成悬疑故事设定",
            provider="deepseek",
            reasoning_effort="medium",
        )

        await service.review(
            user_id="review-user",
            brief=brief(),
            candidate=candidate(),
            request=deepseek_request,
        )

        self.assertEqual(manager.calls[0][1].provider, "deepseek")
        self.assertEqual(manager.calls[0][1].reasoning_effort, "none")
        self.assertEqual(manager.calls[0][1].response_format, "json_object")

    def test_review_instruction_allows_required_link_but_not_invented_answer(self):
        instruction = StoryBibleGroundingReviewService._instruction(
            brief().model_dump(mode="json"),
            candidate().model_dump(mode="json"),
        )
        self.assertIn("same level of generality is not an unsupported addition", instruction)
        self.assertIn("cite the exact ending path", instruction)
        self.assertIn("specific culprit, motive, action, mechanism, timing", instruction)
        self.assertIn("implied by an artifact", instruction)
        self.assertIn("Distinguish the required mystery question/relationship", instruction)
        self.assertIn("Only report actionable material defects", instruction)
        self.assertIn("explicit approval prefix", instruction)
        self.assertIn("Do not demand approval", instruction)
        self.assertIn("Exact citeable candidate string paths", instruction)
        self.assertIn(
            "author_layer_coverage row has exactly these fields: requirement_id, brief_path, brief_excerpt, candidate_path, candidate_excerpt",
            instruction,
        )
        self.assertIn("Do not add status or any other fields to a coverage row", instruction)
        self.assertIn('"world.premise"', instruction)
        self.assertNotIn("timeline[2].hidden_truth", instruction)

    def test_grounding_documents_are_individually_parseable_with_and_without_commissions(self):
        source = brief().model_dump(mode="json")
        story = candidate().model_dump(mode="json")
        task = "请自行创作图画来历，在作者层先想清答案再安排线索。"
        for tasks in ([], [task]):
            value = dict(source, constraints=["必须出现书铺"], additional_requirements=tasks)
            instruction = StoryBibleGroundingReviewService._instruction(value, story)
            with self.subTest(delegated=bool(tasks)):
                def read_document(label):
                    raw = instruction.split(label, 1)[1].split("\n", 1)[0]
                    return json.loads(raw)

                self.assertEqual(read_document("Frozen Brief JSON: "), value)
                self.assertEqual(read_document("Story Bible candidate JSON: "), story)
                if tasks:
                    self.assertEqual(read_document("Delegated requirements: "), [{
                        "requirement_id": "REQ-002", "brief_path": "additional_requirements[0]",
                        "requirement": task,
                    }])
                else:
                    self.assertNotIn("Delegated requirements: ", instruction)
                    self.assertIn("Return author_layer_coverage as exactly []", instruction)

    async def test_invalid_coverage_without_delegation_is_repaired_to_empty(self):
        bad = {
            "decision": "pass",
            "findings": [],
            "summary": "未委托作者层要求。",
            "author_layer_coverage": [{
                "requirement_id": "ending_constraint",
                "brief_path": "ending_constraint",
                "brief_excerpt": "结局要求",
                "candidate_path": "world.premise",
                "candidate_excerpt": "调查开始",
            }],
        }
        good = {
            "decision": "pass",
            "findings": [],
            "summary": "未委托作者层要求，覆盖数组为空。",
            "author_layer_coverage": [],
        }
        manager = SequencedFakeAgentManager([bad, good])
        realism_value = build_fixed_book_brief("realism").brief.model_dump(mode="json")
        realism_value.update({
            "novel_id": "grounding-review-realism",
            "project_revision": 2,
            "is_ready_for_outline": True,
            "blocking_fields": [],
            "advisory_fields": [],
            "updated_at": "2026-11-27T00:00:00Z",
        })
        selected_brief = BookBrief.model_validate(realism_value)

        report = await StoryBibleGroundingReviewService(manager).review(
            user_id="review-user", brief=selected_brief, candidate=candidate(), request=request(),
        )

        self.assertFalse(report.blocking)
        self.assertEqual(len(manager.calls), 2)
        self.assertIn(
            "Return author_layer_coverage as exactly []",
            manager.calls[0][1].instruction,
        )
        self.assertIn(
            "correct author_layer_coverage value is exactly []",
            manager.calls[1][1].instruction,
        )
        self.assertEqual(report.author_layer_coverage, [])

    def test_explicit_author_design_delegation_requires_a_concrete_bible_answer(self):
        value = brief().model_dump(mode="json")
        value["style_guide"] = {
            "structure": (
                "请自行创作叫错小名的缘故和画作春山图来历，"
                "在作者层先想清答案再安排线索。"
            )
        }
        instruction = StoryBibleGroundingReviewService._instruction(value, {})
        self.assertIn("explicitly delegates author-level mystery answers", instruction)
        self.assertIn("identify the canonical person, specific action or utterance", instruction)
        self.assertIn("each named painter's contribution", instruction)
        self.assertIn("firsthand work on this specific piece", instruction)
        self.assertIn("ignorance of another artist's subsequent changes", instruction)
        self.assertIn("Do not flag these required answer facts solely because the model created them", instruction)
        self.assertIn("Flag additional material backstory or side incidents", instruction)
        self.assertIn("a promise to reveal it later", instruction)

    def test_personal_work_summary_is_limited_to_delegated_painting_credits(self):
        service = StoryBibleGroundingReviewService
        value = brief().model_dump(mode="json")
        value["style_guide"] = {"structure": "请自行创作画作来历，在作者层先想清答案。"}
        for task, expected in [
            ("在作者层交代每位画者所画部分和署名。", True),
            ("在作者层交代画者分工和只署一个人的缘故。", True),
            ("在作者层设计画作题材。", False),
            ("在作者层决定信件最后署名。", False),
            ("请交代画者和署名。", False),
        ]:
            with self.subTest(task=task):
                instruction = service._instruction(dict(value, additional_requirements=[task]), {})
                self.assertEqual("本人相信做了什么、公开署了谁的名" in instruction, expected)
                self.assertNotIn("核对简报指定的开篇公众印象", instruction)
                audience = dict(value, premise="观众只记得班主。", additional_requirements=[task])
                self.assertEqual("核对简报指定的开篇公众印象" in service._instruction(audience, {}), expected)
        value["style_guide"] = {}
        task = "在作者层记下画者的署名。"
        instruction = service._instruction(dict(value, additional_requirements=[task]), {})
        self.assertNotIn("本人相信做了什么、公开署了谁的名", instruction)

    def test_nickname_review_distinguishes_memory_addressee_from_stage_recipient(self):
        value = brief().model_dump(mode="json")
        value["style_guide"] = {
            "structure": (
                "请自行创作叫错小名的缘故，在作者层先想清答案再安排线索。"
            )
        }
        instruction = StoryBibleGroundingReviewService._instruction(value, {})
        self.assertIn("remembered addressee/name-bearer", instruction)
        self.assertIn("stage recipient as distinct roles", instruction)
        self.assertIn("Do not infer the bearer from a speaker using their own nickname", instruction)
        self.assertIn("The original speaker can later be misidentified", instruction)
        self.assertIn("Do not deny their earlier use of the nickname", instruction)
        self.assertIn("A correct remembered call alone cannot establish", instruction)
        self.assertIn("concrete cue linking the nickname to the wrong person", instruction)
        for token in ("陈守义", "阿牛", "painter"):
            self.assertNotIn(token, instruction)

    def test_commissioned_relationships_belong_to_the_bearer_not_the_husband(self):
        source = {
            "premise": "请自行创作叫错小名的缘故，在作者层先确定答案。",
            "additional_requirements": [
                "在作者层固定叫错小名的原因。小名持有人与亡夫是两个不同的具名人物。"
                "列出该人的规范全名，以及他与安宁亡夫、船长的关系。"
            ],
        }
        people = [
            {"canonical_name": "陆山", "role": "安宁的亡夫", "secret": "陆山与船长周青无直接关系。"},
            {"canonical_name": "林禾", "role": "旧识"},
            {"canonical_name": "周青", "role": "船长，安宁的老师"},
        ]
        def check(detail, *, brief=source, wording="实际对应"):
            return named_nickname_violations(brief, {
                "characters": people,
                "timeline": [{"hidden_truth": f"小名“阿禾”{wording}林禾。林禾与陆山同村。" + detail}],
                "optional_proposals": [{"proposal": "林禾与船长周青是师徒。"}],
            })

        self.assertIn("船长", check("")[0])
        self.assertIn("船长", check("", wording="只属于")[0])
        self.assertTrue(check("林禾与陆山是旧识，陆山与周青无涉。"))
        self.assertEqual(check("林禾与船长周青素不相识。"), [])
        self.assertEqual(check("林禾与陆山是旧识，与船长周青是师兄弟。"), [])
        self.assertEqual(check("林禾，他是陆山的老友、船长周青的堂弟。"), [])
        self.assertEqual(check("林禾，老船工，陆山的师弟，与船长周青有旧。"), [])
        self.assertEqual(check("周青是林禾的师父。"), [])
        self.assertEqual(check("", brief={**source, "additional_requirements": [
            source["additional_requirements"][0].split("列出")[0]
        ]}), [])
        people[1]["secret"] = "他与周青是师徒。"
        self.assertEqual(check(""), [])
        people[1]["secret"] = ""
        people[1]["relationships"] = [{"target_name": "周青", "description": "两人是师徒。"}]
        self.assertEqual(check(""), [])
        people[1]["relationships"][0]["target_name"] = "陆山"
        self.assertTrue(check(""))

    def test_two_named_people_and_remembered_speaker_are_checked_independently(self):
        request = {
            "style_guide": {"structure": "请自行创作叫错小名的缘故，在作者层先想清答案。"},
            "additional_requirements": ["请在作者层固定叫错小名的缘故。小名持有人与她的亡夫必须是两个不同的具名人物。"],
        }
        def verify(quote, extra=None, *, source=request):
            bible = {
                "characters": [{"canonical_name": "林禾", "role": "亡夫的旧友"},
                               {"canonical_name": "安宁", "role": "替亡夫还票的观众"}],
                "timeline": [{"hidden_truth": quote}],
                "optional_proposals": [{"proposal": "她的亡夫林禾。"}],
            }
            if extra:
                bible["characters"].append(extra)
            return named_nickname_violations(source, bible)

        bad = "记忆中的原话是林禾对安宁的亡夫说的“阿禾，慢些走”，小名“阿禾”实际对应林禾。"
        errors = verify(bad)
        self.assertEqual(len(errors), 2)
        self.assertIn("规范全名", errors[0])
        self.assertIn("说话人", errors[1])
        husband = {"canonical_name": "陆山", "role": "安宁的亡夫，船工"}
        self.assertEqual(verify(bad, husband), errors[1:])
        for wording in ("听见当年林禾对陆山喊的那声", "记忆原话：林禾对陆山说", "当年听见林禾朝陆山叫"):
            self.assertEqual(verify(wording + "“阿禾，慢些走”。小名“阿禾”对应的是林禾。", husband), errors[1:])
        self.assertEqual(verify("台上林禾对陆山喊的那声“阿禾，慢些走”。小名“阿禾”对应林禾。", husband), [])
        correct = "记忆中的原话是陆山对林禾说的“阿禾，慢些走”，小名“阿禾”实际对应林禾。"
        self.assertEqual(verify(correct, husband), [])
        self.assertEqual(verify(correct + "后来台上有人错叫陆山“阿禾”。", husband), [])
        self.assertEqual(verify("她的亡夫陆山是船工。" + correct, dict(husband, role="船工")), [])
        self.assertIn("不能同时是亡夫", verify(correct.replace("实际对应林禾", "实际对应陆山"), husband)[0])
        self.assertEqual(verify(bad, source={"premise": "叫错了亡夫的小名。"}), [])
        self.assertEqual(verify(bad, source=dict(request, additional_requirements=[])), [])

    def test_explicit_onsite_memory_is_distinct_from_looking_at_a_picture(self):
        source = {
            "premise": ("请自行创作台上叫错小名的缘故，在作者层确定答案。她画了一段故乡的山路，雨落如注。"
                        "认出画中地方时，会听见自己在那里听过的一句话。"),
            "additional_requirements": ["在作者层解释台上叫错小名。亡夫和持有者是两个不同的具名人物。听者只听见自己的记忆。"],
        }
        def verify(truth, brief=source):
            bible = {"characters": [{"canonical_name": "陆山", "role": "安宁的亡夫"}],
                     "timeline": [{"event": "演出", "hidden_truth": truth}]}
            return named_nickname_violations(brief, bible)

        bad = "安宁是听者，当年在旧图前亲耳听见陆山叫苏鹤小鹤。"
        for site in ("旧图前", "《旧图》前", "戏楼后台", "后台帘后"):
            with self.subTest(site=site):
                self.assertIn("实地记忆", verify(bad.replace("旧图前", site))[0])
        for truth in ("她当年在山路上看见画，亲耳听见一声小鹤。", "当年在山路上的旧图前亲耳听见小鹤。",
                      "当年她并非在后台听见小鹤。", "她在画前回忆起当年在山路上听见小鹤。",
                      "她当年在后台听见锣响。", "她当年在后台看见画像，后来在山路听见那句话。"):
            self.assertEqual(verify(truth), [])
        for other in ("她在台上画了一段故乡的山路。", source["premise"].replace("山路", "后台"),
                      "她画了一段山路，另画了一座戏楼。认出画中地方就听见自己在那里听过的话。"):
            self.assertEqual(verify(bad, {**source, "premise": other}), [])

    def test_witness_cannot_deny_the_same_private_memory_in_another_answer(self):
        brief = {
            "premise": "请自行创作台上叫错小名的缘故，先在作者层确定答案。",
            "additional_requirements": ["在作者层解释台上叫错小名。亡夫和持有者是两个不同的具名人物。听者只听见自己的记忆。"],
        }
        origin = "当年在石阶上，安宁亲耳听见陆山对苏鹤说“小鹤，慢些。”"
        def check(text, past=origin):
            return named_nickname_violations(brief, {
                "characters": [{"canonical_name": "陆山", "role": "安宁的亡夫"},
                               {"canonical_name": "安宁"}, {"canonical_name": "苏鹤"}],
                "timeline": [{"event": "旧画", "hidden_truth": text}, {"event": "演出", "hidden_truth": past}],
            })
        denial = "安宁知道旧画是合画，但不知苏鹤的小名与山路原话。"
        self.assertIn("亲耳听过", check(denial)[0])
        self.assertEqual(check(denial, origin.replace("安宁亲耳听见", "安宁听别人转述")), [])
        for text in ("安宁知道旧画是合画，但不知苏鹤的小名与山路原话有何关系。",
                     "安宁没告诉别人山路原话。", "安宁不知道苏鹤的小名。", "苏鹤不知当年原话。"):
            self.assertEqual(check(text), [])

    def test_stage_mistake_direction_matches_relationships_and_hidden_answer(self):
        source = {
            "premise": "请自行创作台上叫错小名的缘故，先在作者层确定答案。",
            "additional_requirements": ["在作者层解释台上叫错小名。亡夫和持有者是两个不同的具名人物。听者只听见自己的记忆。"],
        }
        call = "安宁在台下对台上的乔叶喊“阿禾，慢点”，把台上的乔叶误叫成林禾。"

        def check(relation, live=call):
            bible = {
                "characters": [
                    {"canonical_name": "陆山", "role": "安宁的亡夫"},
                    {"canonical_name": "乔叶"}, {"canonical_name": "安宁"},
                    {"canonical_name": "林禾", "relationships": [
                        {"target_name": "安宁", "description": relation},
                    ]},
                ],
                "timeline": [{"hidden_truth": "小名“阿禾”对应林禾。亡夫是陆山。"},
                             {"hidden_truth": live}],
            }
            return named_nickname_violations(source, bible)

        wrong = "安宁认识林禾，雨夜在台下把他错认成乔叶。"
        for text in (wrong, "安宁在台下把林禾误认成乔叶。"):
            with self.subTest(text=text):
                self.assertRegex(" ".join(check(text)), "乔叶.*林禾.*反")
        for text in ("安宁认识林禾，雨夜在台下把乔叶错认成林禾。",
                     "安宁在台下没有把林禾错认成乔叶。", "安宁在台下把他错认成乔叶。",
                     "当年安宁在台下把林禾错认成乔叶。", "安宁当年把林禾认成乔叶。",
                     "如果安宁在台下把林禾错认成乔叶。", "安宁在台下把林禾错认成乔叶的师父。"):
            with self.subTest(text=text):
                self.assertEqual(check(text), [])
        self.assertEqual(check(wrong, call.replace("阿禾", "阿叶")), [])
        self.assertEqual(check(wrong, call.replace("乔叶", "陆山")), [])
        self.assertEqual(check(wrong, call + call.replace("乔叶", "陆山")), [])

    def test_end_of_role_cannot_name_the_following_relationship_target_as_the_husband(self):
        source = {
            "premise": "请自行创作台上叫错小名的缘故，先在作者层确定答案。",
            "additional_requirements": ["在作者层解释台上叫错小名。亡夫和持有者是两个不同的具名人物。听者只听见自己的记忆。"],
        }
        bible = {"characters": [
            {"canonical_name": "陆山", "role": "安宁的亡夫"},
            {"canonical_name": "安宁", "relationships": [{"target_name": "林禾"}]},
            {"canonical_name": "林禾"},
        ], "timeline": [{"event": "安宁来替亡夫 陆山还票。"},
                        {"event": "台下传来呼声。", "cause": "灯影触发陆山的记忆。"}]}
        self.assertIn("去世后的现场", " ".join(named_nickname_violations(source, bible)))

    def test_live_memory_after_death_does_not_reject_a_remembered_speaker(self):
        source = {
            "premise": "请自行创作台上叫错小名的缘故，先在作者层确定答案。",
            "additional_requirements": ["在作者层解释台上叫错小名。亡夫和持有者是两个不同的具名人物。听者只听见自己的记忆。"],
        }
        bible = {"characters": [{"canonical_name": "陆山", "role": "安宁的亡夫"}],
                 "timeline": [{"event": "安宁来替亡夫陆山还票。"},
                              {"event": "山路演出，台下传来呼声。", "cause": "灯影触发陆山的记忆。"}]}
        self.assertIn("去世后的现场", named_nickname_violations(source, bible)[0])
        self.assertIn("live listener", StoryBibleGroundingReviewService._instruction(source, bible))
        self.assertEqual(named_nickname_violations({**source, "rules": ["亡灵可以看戏。"]}, bible), [])
        for cause in ("当年灯影触发陆山的记忆。", "灯影触发安宁的记忆，她听见陆山说话。",
                      "没有触发陆山的记忆。", "灯影触发安宁对陆山的记忆。"):
            bible["timeline"][1]["cause"] = cause
            self.assertEqual(named_nickname_violations(source, bible), [])

    def test_review_topics_are_not_selected_by_unapproved_candidate_content(self):
        value = {"premise": "请自行创作失踪旅客的身份，在作者层先确定答案。"}
        review = StoryBibleGroundingReviewService._instruction(
            value, {"world": {"premise": "叫错小名和旧画来历。"}},
        )
        self.assertIn("explicitly delegates author-level mystery answers", review)
        self.assertIn("Flag additional material backstory", review)
        for token in ("nickname", "stage recipient", "painter", "陈守义", "阿牛"):
            self.assertNotIn(token, review)

    async def test_delegated_requirement_coverage_requires_exact_brief_and_bible_quotes(self):
        from app.story_bible_generation.grounding_review import (
            delegated_author_layer_requirements,
        )

        selected_brief = brief().model_copy(update={
            "style_guide": {
                "structure": "请自行创作画作来历，在作者层先想清答案再安排线索。"
            },
            "additional_requirements": [
                "请在 Story Bible 的作者层写明春山图画者和各自所画部分。"
            ],
        })
        selected_candidate = StoryBibleCandidate.model_validate({
            **candidate().model_dump(mode="json"),
            "timeline": [{
                "order": 1,
                "event": "作者层决定画作来历。",
                "hidden_truth": "春山图由程砚秋画灯楼，柳三娘画近坡。",
            }],
        })
        delegated = delegated_author_layer_requirements(selected_brief)
        self.assertEqual(len(delegated), 1)
        payload = {
            "decision": "pass",
            "findings": [],
            "summary": "委托的作者层答案已具体落实。",
            "author_layer_coverage": [{
                "requirement_id": delegated[0]["requirement_id"],
                "brief_path": delegated[0]["brief_path"],
                "brief_excerpt": delegated[0]["requirement"],
                "candidate_path": "timeline[0].hidden_truth",
                "candidate_excerpt": "春山图由程砚秋画灯楼，柳三娘画近坡。",
            }],
        }
        manager = FakeAgentManager(payload)

        report = await StoryBibleGroundingReviewService(manager).review(
            user_id="review-user", brief=selected_brief,
            candidate=selected_candidate, request=request(),
        )

        self.assertFalse(report.blocking)
        self.assertEqual(len(report.author_layer_coverage), 1)
        self.assertIn("delegated requirements", manager.calls[0][1].instruction)
        self.assertIn("initial knowledge and remaining unknowns", manager.calls[0][1].instruction)
        self.assertEqual(
            report.author_layer_coverage[0].candidate_path,
            "timeline[0].hidden_truth",
        )
        self.assertIn(
            "exactly the fields requirement_id, brief_path, brief_excerpt, candidate_path, candidate_excerpt",
            manager.calls[0][1].instruction,
        )
        self.assertIn("Do not add a status field", manager.calls[0][1].instruction)

        invalid_payload = json.loads(json.dumps(payload, ensure_ascii=False))
        invalid_payload["author_layer_coverage"][0]["candidate_excerpt"] = "画者已决定"
        invalid_manager = FakeAgentManager(invalid_payload)
        with self.assertRaisesRegex(
            StoryBibleGroundingReviewError,
            "output was invalid",
        ):
            await StoryBibleGroundingReviewService(invalid_manager).review(
                user_id="review-user", brief=selected_brief,
                candidate=selected_candidate, request=request(),
            )
        self.assertEqual(len(invalid_manager.calls), 2)

        extra_field_payload = json.loads(json.dumps(payload, ensure_ascii=False))
        extra_field_payload["author_layer_coverage"][0]["status"] = "covered"
        extra_field_manager = FakeAgentManager(extra_field_payload)
        with self.assertRaisesRegex(
            StoryBibleGroundingReviewError,
            "output was invalid",
        ):
            await StoryBibleGroundingReviewService(extra_field_manager).review(
                user_id="review-user", brief=selected_brief,
                candidate=selected_candidate, request=request(),
            )
        self.assertEqual(len(extra_field_manager.calls), 2)

    async def test_wrong_candidate_index_hint_uses_exact_quote_location(self):
        excerpt = "她终于知道母亲曾画过春山图的云雾。"
        bible = StoryBibleCandidate.model_validate({
            **candidate().model_dump(mode="json"),
            "timeline": [{"order": 1, "event": "春山图旧事浮现", "consequence": excerpt}],
        })
        manager = FakeAgentManager({
            "decision": "review_required",
            "findings": [{
                "candidate_path": "timeline[9].consequence",
                "candidate_excerpt": excerpt,
                "brief_path": None,
                "brief_excerpt": None,
                "severity": "major",
                "issue": "Unsupported background.",
                "recommendation": "Remove or ground it.",
            }],
            "summary": "A material addition is unsupported.",
        })

        with self.assertRaises(StoryBibleGroundingReviewError):
            await StoryBibleGroundingReviewService(manager).review(
                user_id="review-user", brief=brief(), candidate=bible, request=request(),
            )

        self.assertEqual(len(manager.calls), 2)
        self.assertIn("Exact quote path(s): timeline[0].consequence", str(
            manager.calls[1][1].instruction
        ))

    def test_author_answer_delegation_detector_requires_explicit_authority_and_question(self):
        from app.story_bible_generation.grounding_review import requires_author_layer_resolution

        self.assertTrue(requires_author_layer_resolution(
            "请自行创作叫错小名的缘故，在作者层先想清答案再安排线索。"
        ))
        self.assertFalse(requires_author_layer_resolution("叫错小名的缘故以后再决定。"))
        self.assertFalse(requires_author_layer_resolution("请自行创作人物姓名和关系。"))

    async def test_material_unsupported_finding_blocks_and_keeps_provenance(self):
        manager = FakeAgentManager(
            {
                "decision": "review_required",
                "findings": [
                    {
                        "candidate_path": "world.premise",
                        "candidate_excerpt": "父亲在事故前夜的异常行为",
                        "brief_path": None,
                        "brief_excerpt": None,
                        "severity": "major",
                        "issue": "Brief 未建立父亲相关往事。",
                        "recommendation": "删除或放入待批准提案。",
                    }
                ],
                "summary": "发现重大未支持背景。",
            }
        )
        service = StoryBibleGroundingReviewService(manager)

        report = await service.review(
            user_id="review-user",
            brief=brief(),
            candidate=candidate(),
            request=request(),
        )

        self.assertTrue(report.blocking)
        self.assertEqual(report.findings[0].candidate_path, "world.premise")
        self.assertEqual(report.findings[0].brief_path, None)
        self.assertEqual(report.provider, "deepseek")
        self.assertEqual(report.model, "deepseek-flash")
        self.assertEqual(report.prompt_tokens, 200)
        self.assertEqual(len(manager.calls), 1)
        self.assertFalse(manager.calls[0][1].use_memory)
        self.assertFalse(manager.calls[0][1].use_canon)

    async def test_finding_must_quote_candidate_at_exact_path(self):
        manager = FakeAgentManager(
            {
                "decision": "review_required",
                "findings": [
                    {
                        "candidate_path": "world.premise",
                        "candidate_excerpt": "不存在的原文",
                        "brief_path": None,
                        "brief_excerpt": None,
                        "severity": "major",
                        "issue": "不可信的引用。",
                        "recommendation": "重新核对。",
                    }
                ],
                "summary": "引用不成立。",
            }
        )
        service = StoryBibleGroundingReviewService(manager)

        with self.assertRaisesRegex(
            StoryBibleGroundingReviewError,
            "cited candidate text",
        ):
            await service.review(
                user_id="review-user",
                brief=brief(),
                candidate=candidate(),
                request=request(),
            )

    async def test_json_pointer_candidate_and_brief_paths_are_normalized(self):
        brief_value = brief()
        candidate_value = candidate()
        brief_text = brief_value.premise[:16]
        manager = FakeAgentManager(
            {
                "decision": "review_required",
                "findings": [
                    {
                        "candidate_path": "candidate/world/premise",
                        "candidate_excerpt": "父亲在事故前夜",
                        "brief_path": "brief/premise",
                        "brief_excerpt": brief_text,
                        "severity": "major",
                        "issue": "inference does not follow from source",
                        "recommendation": "remove the unsupported addition",
                    }
                ],
                "summary": "A material addition is unsupported.",
            }
        )
        service = StoryBibleGroundingReviewService(manager)

        report = await service.review(
            user_id="review-user",
            brief=brief_value,
            candidate=candidate_value,
            request=request(),
        )

        self.assertTrue(report.blocking)
        self.assertEqual(report.findings[0].candidate_path, "world.premise")
        self.assertEqual(report.findings[0].brief_path, "premise")

    def test_candidate_root_alias_paths_are_normalized(self):
        self.assertEqual(
            StoryBibleGroundingReviewService._normalize_path(
                "story_bible.characters[0].secret",
                "candidate",
            ),
            "characters[0].secret",
        )
        self.assertEqual(
            StoryBibleGroundingReviewService._normalize_path(
                "candidate.story_bible.timeline/2/hidden_truth",
                "candidate",
            ),
            "timeline[2].hidden_truth",
        )

    async def test_brief_citation_must_match_exact_source_path(self):
        manager = FakeAgentManager(
            {
                "decision": "review_required",
                "findings": [
                    {
                        "candidate_path": "world.premise",
                        "candidate_excerpt": "父亲在事故前夜的异常行为",
                        "brief_path": "premise",
                        "brief_excerpt": "另一段不存在的来源",
                        "severity": "major",
                        "issue": "Brief 来源被错误引用。",
                        "recommendation": "重新核对来源。",
                    }
                ],
                "summary": "Brief 引用不成立。",
            }
        )
        service = StoryBibleGroundingReviewService(manager)

        with self.assertRaisesRegex(
            StoryBibleGroundingReviewError,
            "cited Brief text",
        ):
            await service.review(
                user_id="review-user",
                brief=brief(),
                candidate=candidate(),
                request=request(),
            )

    async def test_invalid_review_output_fails_closed(self):
        content = "not JSON"
        service = StoryBibleGroundingReviewService(FakeAgentManager(content))

        with self.assertRaises(StoryBibleGroundingReviewError) as raised:
            await service.review(
                user_id="review-user",
                brief=brief(),
                candidate=candidate(),
                request=request(),
            )
        self.assertIn("no JSON object", str(raised.exception))
        self.assertIn(
            __import__("hashlib").sha256(content.encode()).hexdigest(),
            str(raised.exception),
        )


if __name__ == "__main__":
    unittest.main()
