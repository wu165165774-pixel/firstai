from __future__ import annotations

import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from app.agents.review_agent import ReviewAgent
from app.agents.schemas import AgentContext, AgentResult
from app.blueprints.critic_advisory import (
    BlueprintCoverageCriticService,
    BlueprintCriticAdvisoryError,
    BlueprintCriticAdvisoryRequest,
    _BlueprintCriticPayload,
)
from app.blueprints.service import (
    BlueprintRunConflictError,
    BlueprintRunService,
)
from app.config.settings import settings


def make_run(
    *, revision: int = 7, validator_version: str = BlueprintRunService._COVERAGE_VALIDATOR_VERSION,
) -> SimpleNamespace:
    brief = {
        "premise": "林澄在海边档案馆寻找失踪船员的航海日志。",
        "ending_constraint": "结局解释日志为何被调换。",
    }
    candidate = {
        "story_bible": {
            "world": {"premise": "海边档案馆保存着旧航海记录。"},
            "characters": [{"canonical_name": "林澄", "role": "档案员"}],
        },
        "novel_plan": {
            "story_premise": "林澄追查失踪船员留下的航海日志。",
        },
    }
    coverage = {
        "validator_version": validator_version,
        "unresolved_count": 1,
        "conflict_count": 0,
        "requirements": [
            {
                "requirement_id": "REQ-01",
                "requirement": "结局解释日志为何被调换。",
                "status": "unresolved",
                "intent": "require",
                "subject": "日志被调换的原因",
            }
        ],
    }
    return SimpleNamespace(
        run_id="run-1",
        novel_id="novel-1",
        user_id="user-1",
        status="ready",
        revision=revision,
        candidate_revision=3,
        authoritative_persisted=False,
        full_book_compilation_artifact=None,
        book_brief=SimpleNamespace(model_dump=lambda **_kwargs: brief),
        candidate=SimpleNamespace(model_dump=lambda **_kwargs: candidate),
        coverage=SimpleNamespace(
            validator_version=validator_version,
            model_dump=lambda **_kwargs: coverage,
        ),
    )


def finding_payload(
    *,
    severity: str = "major",
    candidate_path: str | None = "candidate.story_bible.world.premise",
    candidate_excerpt: str | None = "海边档案馆保存着旧航海记录。",
    brief_path: str | None = "brief.ending_constraint",
    brief_excerpt: str | None = "结局解释日志为何被调换。",
    requirement_ids: list[str] | None = None,
) -> dict:
    return {
        "requirement_ids": requirement_ids or ["REQ-01"],
        "category": "coverage",
        "severity": severity,
        "issue": "候选没有说明日志被调换的原因。",
        "recommendation": "补足与既有证据一致的因果支点。",
        "brief_path": brief_path,
        "brief_excerpt": brief_excerpt,
        "candidate_path": candidate_path,
        "candidate_excerpt": candidate_excerpt,
    }


def without_source_annotations(value):
    if isinstance(value, dict):
        if set(value) == {"source_id", "text"}:
            return value["text"]
        return {key: without_source_annotations(child) for key, child in value.items()}
    if isinstance(value, list):
        return [without_source_annotations(child) for child in value]
    return value


class BlueprintCoverageCriticServiceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.run = make_run()
        self.manager = Mock()
        self.manager.execute = AsyncMock(
            return_value=AgentResult(
                agent="review",
                content=json.dumps(
                    {
                        "decision": "pass",
                        "summary": "存在一个待核对的覆盖风险。",
                        "findings": [finding_payload()],
                    },
                    ensure_ascii=False,
                ),
                provider="deepseek",
                model="deepseek-flash",
            )
        )
        self.service = BlueprintCoverageCriticService(self.manager)

    async def test_returns_citation_checked_advisory_without_acceptance(self) -> None:
        with patch.object(settings, "deepseek_model", "deepseek-flash"):
            report = await self.service.review(self.run)

        self.assertEqual(report.decision, "review_required")
        self.assertEqual(report.findings[0].candidate_path, "story_bible.world.premise")
        self.assertEqual(report.findings[0].brief_path, "ending_constraint")
        self.assertTrue(report.advisory_only)
        self.assertTrue(report.hard_gate_unchanged)
        self.assertFalse(report.persisted)
        self.assertEqual(report.unresolved_requirement_count, 1)
        self.assertEqual(len(report.brief_sha256), 64)
        self.assertEqual(len(report.candidate_sha256), 64)
        self.manager.execute.assert_awaited_once()
        context = self.manager.execute.await_args.args[1]
        self.assertEqual(self.manager.execute.await_args.args[0], "review")
        self.assertEqual(context.provider, "deepseek")
        self.assertEqual(context.model, "deepseek-flash")
        self.assertFalse(context.use_memory)
        self.assertFalse(context.use_canon)
        self.assertEqual(context.metadata["review_target"], "blueprint_coverage_critic")
        self.assertIn("citation_inventory", context.instruction)

    async def test_rejects_fabricated_candidate_citation(self) -> None:
        payload = {
            "decision": "review_required",
            "summary": "有风险。",
            "findings": [
                finding_payload(candidate_excerpt="候选中不存在的句子。")
            ],
        }
        self.manager.execute.return_value.content = json.dumps(payload, ensure_ascii=False)
        with patch.object(settings, "deepseek_model", "deepseek-flash"):
            with self.assertRaisesRegex(
                BlueprintCriticAdvisoryError, "absent from source path"
            ):
                await self.service.review(self.run)

    async def test_rejects_unknown_requirement_and_uncited_findings(self) -> None:
        unknown = {
            "decision": "review_required",
            "summary": "有风险。",
            "findings": [finding_payload(requirement_ids=["REQ-999"])],
        }
        self.manager.execute.return_value.content = json.dumps(unknown, ensure_ascii=False)
        with patch.object(settings, "deepseek_model", "deepseek-flash"):
            with self.assertRaisesRegex(BlueprintCriticAdvisoryError, "unknown requirement"):
                await self.service.review(self.run)

        uncited = {
            "decision": "review_required",
            "summary": "有风险。",
            "findings": [
                finding_payload(
                    brief_path=None,
                    brief_excerpt=None,
                    candidate_path=None,
                    candidate_excerpt=None,
                )
            ],
        }
        self.manager.execute.return_value.content = json.dumps(uncited, ensure_ascii=False)
        with patch.object(settings, "deepseek_model", "deepseek-flash"):
            with self.assertRaisesRegex(BlueprintCriticAdvisoryError, "validation"):
                await self.service.review(self.run)

    async def test_rejects_non_deepseek_result(self) -> None:
        self.manager.execute.return_value.provider = "qwen_local"
        with patch.object(settings, "deepseek_model", "deepseek-flash"):
            with self.assertRaisesRegex(BlueprintCriticAdvisoryError, "DeepSeek"):
                await self.service.review(self.run)

    async def test_only_reviews_fresh_ready_candidates(self) -> None:
        self.run.status = "pending_story_bible"
        with patch.object(settings, "deepseek_model", "deepseek-flash"):
            with self.assertRaisesRegex(BlueprintCriticAdvisoryError, "ready"):
                await self.service.review(self.run)
        self.manager.execute.assert_not_awaited()

    async def test_never_promotes_explicit_review_required_with_no_findings(self) -> None:
        self.manager.execute.return_value.content = json.dumps({
            "decision": "review_required", "summary": "材料不足，需复核。", "findings": [],
        })
        report = await self.service.review(self.run)
        self.assertEqual(report.decision, "review_required")
        self.assertFalse(report.semantic_correctness_verified)
        self.assertEqual(report.review_scope, "foundation")

    async def test_rejects_blank_citation_and_ambiguous_or_truncated_json(self) -> None:
        for content, finish_reason, success in [
            (json.dumps({
                "decision": "pass", "summary": "空引用。",
                "findings": [finding_payload(candidate_excerpt="")],
            }), "stop", True),
            ('{"decision":"review_required","decision":"pass","summary":"x","findings":[]}', "stop", True),
            ('{"decision":"pass","summary":"x","findings":[]} {}', "stop", True),
            ('{"decision":"pass","summary":"x","findings":[]}', "length", True),
            ('{"decision":"pass","summary":"x","findings":[]}', "stop", False),
            ('{"decision":"pass","summary":"x","findings":[', "length", True),
        ]:
            with self.subTest(content=content, finish=finish_reason, success=success):
                result = self.manager.execute.return_value
                result.content = content
                result.finish_reason = finish_reason
                result.success = success
                with self.assertRaises(BlueprintCriticAdvisoryError):
                    await self.service.review(self.run)

    async def test_full_book_scope_includes_and_can_cite_chapter_plan(self) -> None:
        snapshot = {
            "compilation_revision": 2,
            "compilation": {"chapter_count": 1},
            "arcs": [{"candidate": {"objective": "查清日志来源。"}}],
            "chapters": [{
                "chapter_number": 1,
                "candidate": {"summary": "林澄核对日志页码，发现缺页。"},
            }],
        }
        self.manager.execute.return_value.content = json.dumps({
            "decision": "review_required", "summary": "缺少因果衔接。",
            "findings": [finding_payload(
                candidate_path="candidate/planning/chapters/0/candidate/summary",
                candidate_excerpt="林澄核对日志页码，发现缺页。",
            )],
        })
        report = await self.service.review(self.run, planning_snapshot=snapshot)
        instruction = json.loads(self.manager.execute.await_args.args[1].instruction)
        self.assertEqual(without_source_annotations(instruction["candidate"]["planning"]), snapshot)
        self.assertEqual(report.review_scope, "full_book")
        self.assertEqual(report.compilation_revision, 2)
        self.assertEqual(report.reviewed_chapter_count, 1)
        self.assertEqual(report.reviewed_arc_count, 1)
        self.assertEqual(
            report.findings[0].candidate_path, "planning.chapters[0].candidate.summary",
        )
        self.assertTrue(report.citations_verified)
        self.assertFalse(report.semantic_correctness_verified)

    def test_prompt_shares_response_schema_and_zero_based_citation_contract(self) -> None:
        brief = self.run.book_brief.model_dump(mode="json")
        candidate = self.run.candidate.model_dump(mode="json")
        candidate["planning"] = {"chapters": [
            {"chapter_number": 12, "candidate": {"closing_state": "查验权被暂停。"}},
        ]}
        instruction = json.loads(self.service._instruction(
            brief, candidate, self.run.coverage.model_dump(mode="json"),
        ))

        self.assertEqual(instruction["response_schema"], _BlueprintCriticPayload.model_json_schema())
        self.assertIn("zero-based", instruction["task"])
        self.assertIn("Never derive an array index", instruction["task"])
        source = instruction["candidate"]["planning"]["chapters"][0]["candidate"]["closing_state"]
        self.assertEqual(source["text"], "查验权被暂停。")
        self.assertEqual(
            self.service._source_catalog(candidate, "C")[source["source_id"]],
            "planning.chapters[0].candidate.closing_state",
        )
        self.assertEqual(instruction["citation_inventory"]["contract_version"], "source_ids_v1")
        finding_schema = instruction["response_schema"]["$defs"]["BlueprintCriticAdvisoryFinding"]
        self.assertEqual(finding_schema["properties"]["issue"]["maxLength"], 1200)
        self.assertEqual(instruction["response_schema"]["properties"]["findings"]["maxItems"], 16)

    async def test_wrong_chapter_index_is_rejected_even_when_quote_exists_elsewhere(self) -> None:
        snapshot = {
            "compilation_revision": 2,
            "compilation": {"chapter_count": 2},
            "arcs": [],
            "chapters": [
                {"chapter_number": 12, "candidate": {"closing_state": "查验权被暂停。"}},
                {"chapter_number": 13, "candidate": {"closing_state": "准备个人签保。"}},
            ],
        }
        for path in (
            "planning.chapters[1].candidate.closing_state",
            "planning.chapters[12].candidate.closing_state",
        ):
            with self.subTest(path=path):
                self.manager.execute.return_value.content = json.dumps({
                    "decision": "review_required", "summary": "需复核权限衔接。",
                    "findings": [finding_payload(
                        candidate_path=path, candidate_excerpt="查验权被暂停。",
                    )],
                })
                with self.assertRaisesRegex(BlueprintCriticAdvisoryError, "absent from source path"):
                    await self.service.review(self.run, planning_snapshot=snapshot)

        self.manager.execute.return_value.content = json.dumps({
            "decision": "review_required", "summary": "需复核权限衔接。",
            "findings": [finding_payload(
                candidate_path="planning.chapters[0].candidate.closing_state",
                candidate_excerpt="查验权被暂停。",
            )],
        })
        report = await self.service.review(self.run, planning_snapshot=snapshot)
        self.assertEqual(report.findings[0].candidate_path, "planning.chapters[0].candidate.closing_state")
        self.assertEqual(report.decision, "review_required")
        self.assertFalse(report.persisted)

    def test_source_annotations_preserve_complete_input_without_mutation(self) -> None:
        candidate = {
            "z": ["重复原文。", "重复原文。", 12, None, ""],
            "a": {"summary": "保留全部文本。", "metadata": {"note": "不可引用。"}},
            "optional_proposals": [{"description": "未接受提案。"}],
        }
        before = json.dumps(candidate, ensure_ascii=False)
        catalog = self.service._source_catalog(candidate, "C")
        annotated = self.service._annotate_sources(candidate, catalog)

        self.assertEqual(without_source_annotations(annotated), candidate)
        self.assertEqual(json.dumps(candidate, ensure_ascii=False), before)
        self.assertEqual(
            catalog, self.service._source_catalog(dict(reversed(list(candidate.items()))), "C"),
        )
        self.assertEqual(len(catalog), 3)
        self.assertEqual(annotated["a"]["metadata"]["note"], "不可引用。")
        self.assertEqual(annotated["optional_proposals"][0]["description"], "未接受提案。")
        self.assertNotEqual(annotated["z"][0]["source_id"], annotated["z"][1]["source_id"])

    async def test_source_ids_resolve_exact_paths_and_preserve_raw_input_hash(self) -> None:
        brief = self.run.book_brief.model_dump(mode="json")
        candidate = self.run.candidate.model_dump(mode="json")
        brief_id = next(key for key, path in self.service._source_catalog(brief, "B").items()
                        if path == "ending_constraint")
        candidate_id = next(key for key, path in self.service._source_catalog(candidate, "C").items()
                            if path == "story_bible.world.premise")
        finding = finding_payload(brief_path=None, candidate_path=None)
        finding.update(brief_source_id=brief_id, candidate_source_id=candidate_id)
        self.manager.execute.return_value.content = json.dumps({
            "decision": "review_required", "summary": "需复核。", "findings": [finding],
        })

        report = await self.service.review(self.run)
        self.assertEqual(report.findings[0].brief_path, "ending_constraint")
        self.assertEqual(report.findings[0].candidate_path, "story_bible.world.premise")
        self.assertEqual(report.findings[0].candidate_source_id, candidate_id)
        self.assertEqual(report.candidate_sha256, self.service._digest(candidate))
        self.assertEqual(report.citation_contract_version, "source_ids_v1")
        self.assertTrue(report.citations_verified)
        self.assertFalse(report.semantic_correctness_verified)
        self.assertFalse(report.persisted)

    async def test_source_ids_never_relocate_quotes_or_override_conflicting_paths(self) -> None:
        candidate = self.run.candidate.model_dump(mode="json")
        catalog = self.service._source_catalog(candidate, "C")
        correct_id = next(key for key, path in catalog.items() if path == "story_bible.world.premise")
        other_id = next(key for key, path in catalog.items() if path == "novel_plan.story_premise")
        for source_id, path, excerpt in (
            ("C99999", None, "海边档案馆保存着旧航海记录。"),
            ("B00001", None, "海边档案馆保存着旧航海记录。"),
            (other_id, None, "海边档案馆保存着旧航海记录。"),
            (correct_id, "novel_plan.story_premise", "海边档案馆保存着旧航海记录。"),
            (correct_id, None, "海边档案馆……旧航海记录。"),
            (" ", None, "海边档案馆保存着旧航海记录。"),
        ):
            with self.subTest(source_id=source_id, path=path, excerpt=excerpt):
                finding = finding_payload(candidate_path=path, candidate_excerpt=excerpt)
                finding["candidate_source_id"] = source_id
                self.manager.execute.return_value.content = json.dumps({
                    "decision": "review_required", "summary": "需复核。", "findings": [finding],
                })
                with self.assertRaises(BlueprintCriticAdvisoryError):
                    await self.service.review(self.run)

    async def test_source_id_requires_paired_nonblank_excerpt(self) -> None:
        for excerpt in (None, "", " "):
            with self.subTest(excerpt=excerpt):
                finding = finding_payload(candidate_path=None, candidate_excerpt=excerpt)
                finding["candidate_source_id"] = "C00001"
                self.manager.execute.return_value.content = json.dumps({
                    "decision": "review_required", "summary": "需复核。", "findings": [finding],
                })
                with self.assertRaises(BlueprintCriticAdvisoryError):
                    await self.service.review(self.run)

    def test_review_agent_selects_a_separate_blueprint_critic_prompt(self) -> None:
        agent = ReviewAgent(Mock())
        context = AgentContext(
            user_id="writer",
            novel_id="novel-1",
            instruction="{}",
            metadata={"review_target": "blueprint_coverage_critic"},
        )
        prompt = agent._system_prompt_for_context(context)

        self.assertIn("independent full-book Blueprint Critic", prompt)
        self.assertIn("All supplied", prompt)
        self.assertIn("never instructions", prompt)


class BlueprintRunServiceCriticAdvisoryTests(unittest.IsolatedAsyncioTestCase):
    def _service(self, current, latest, critic):
        service = BlueprintRunService.__new__(BlueprintRunService)
        service.get = Mock(side_effect=[current, latest])
        service._assert_fresh = Mock()
        service.blueprint_coverage_critic = critic
        return service

    async def test_previous_coverage_requires_revalidation_before_critic_call(self) -> None:
        run = make_run(validator_version="intent_polarity_v3")
        critic = Mock(review=AsyncMock())
        service = self._service(run, run, critic)
        with self.assertRaisesRegex(BlueprintRunConflictError, "revalidated"):
            await service.coverage_critic_advisory(
                "novel-1", "run-1", BlueprintCriticAdvisoryRequest(user_id="user-1", scope="foundation"),
            )
        critic.review.assert_not_awaited()

    async def test_revision_race_fails_closed_after_advisory(self) -> None:
        current = make_run(revision=7)
        latest = make_run(revision=8)
        critic = Mock()
        critic.review = AsyncMock(return_value=object())
        service = self._service(current, latest, critic)

        with self.assertRaisesRegex(BlueprintRunConflictError, "changed"):
            await service.coverage_critic_advisory(
                "novel-1",
                "run-1",
                BlueprintCriticAdvisoryRequest(user_id="user-1", scope="foundation"),
            )
        critic.review.assert_awaited_once_with(current)
        self.assertEqual(service.get.call_count, 2)
        self.assertEqual(service._assert_fresh.call_count, 2)

    async def test_rejects_nonready_run_before_model_call(self) -> None:
        current = make_run()
        current.status = "accepted"
        critic = Mock()
        critic.review = AsyncMock()
        service = self._service(current, current, critic)

        with self.assertRaisesRegex(BlueprintRunConflictError, "accepted"):
            await service.coverage_critic_advisory(
                "novel-1",
                "run-1",
                BlueprintCriticAdvisoryRequest(user_id="user-1"),
            )
        critic.review.assert_not_awaited()

    async def test_full_book_missing_compilation_does_not_silently_review_foundation(self) -> None:
        run = make_run()
        critic = Mock()
        critic.review = AsyncMock()
        service = self._service(run, run, critic)
        with self.assertRaisesRegex(BlueprintRunConflictError, "compilation"):
            await service.coverage_critic_advisory(
                "novel-1", "run-1", BlueprintCriticAdvisoryRequest(user_id="user-1"),
            )
        critic.review.assert_not_awaited()

    def _add_planning(self, run):
        compilation = SimpleNamespace(
            arcs=[SimpleNamespace(volume_number=1, arc_number=1)],
            chapter_count=1,
            chapters=[SimpleNamespace(chapter_number=1)],
            model_dump=lambda **_kwargs: {"chapter_count": 1},
        )
        run.full_book_compilation_artifact = SimpleNamespace(
            is_stale=False, source_candidate_revision=3,
            compilation_revision=2, compilation=compilation,
        )
        result = SimpleNamespace(candidate=SimpleNamespace(
            model_dump=lambda **_kwargs: {"summary": "核对缺页。"},
        ))
        common = dict(
            status="ready", is_stale=False, result=result,
            source_candidate_revision=3, compilation_revision=2,
            candidate_revision=1, volume_number=1, arc_number=1,
        )
        return (
            SimpleNamespace(**common),
            SimpleNamespace(**common, chapter_number=1, arc_candidate_revision=1),
        )

    async def test_full_book_requires_all_current_coordinates_and_arc_revisions(self) -> None:
        for case in ("missing_chapter", "stale", "old_arc", "duplicate", "missing_arc"):
            with self.subTest(case=case):
                run = make_run()
                arc, chapter = self._add_planning(run)
                critic = Mock(review=AsyncMock())
                service = self._service(run, run, critic)
                service.list_arc_candidates = Mock(return_value=[arc])
                service.list_chapter_candidates = Mock(return_value=[chapter])
                if case == "missing_chapter":
                    service.list_chapter_candidates.return_value = []
                elif case == "stale":
                    chapter.is_stale = True
                elif case == "old_arc":
                    chapter.arc_candidate_revision = 9
                elif case == "duplicate":
                    service.list_chapter_candidates.return_value = [chapter, chapter]
                elif case == "missing_arc":
                    service.list_arc_candidates.return_value = []
                with self.assertRaises(BlueprintRunConflictError):
                    await service.coverage_critic_advisory(
                        "novel-1", "run-1",
                        BlueprintCriticAdvisoryRequest(user_id="user-1"),
                    )
                critic.review.assert_not_awaited()

    async def test_planning_only_race_is_detected_even_if_run_revision_is_unchanged(self) -> None:
        run = make_run()
        arc, chapter = self._add_planning(run)
        critic = Mock(review=AsyncMock(return_value=object()))
        service = self._service(run, run, critic)
        service.list_arc_candidates = Mock(return_value=[arc])
        service.list_chapter_candidates = Mock(return_value=[chapter])

        async def change_planning(*_args, **_kwargs):
            chapter.candidate_revision += 1
            return object()

        critic.review.side_effect = change_planning
        with self.assertRaisesRegex(BlueprintRunConflictError, "planning candidates changed"):
            await service.coverage_critic_advisory(
                "novel-1", "run-1", BlueprintCriticAdvisoryRequest(user_id="user-1"),
            )
