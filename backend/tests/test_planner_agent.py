from __future__ import annotations

import json
import hashlib
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.agents.planner_agent import PlannerAgent
from app.novels.schemas import (
    ChapterPlanCreate,
    NovelEntityCreate,
    NovelPlanPlotBeat,
    NovelPlanUpdate,
    NovelProjectCreate,
    NovelProjectUpdate,
    StoryArcCreate,
    StoryArcUpdate,
)
from app.novels.service import NovelProjectService
from app.novels.storage import (
    NovelProjectStorage,
    NovelRevisionConflictError,
)
from app.planner.parser import (
    PlannerOutputError,
    parse_candidate,
)
from app.planner.constraints import (
    dialogue_time_issue,
    early_plot_dialogue_issue,
    early_turn_issue,
    chapter_viewpoint_violations,
    relative_deadline_issue,
    repeated_first_knowledge,
    repeated_storage_issue,
    unheard_recollection_issue,
    validate_chapter_plan_constraints,
    validate_brief_grounding,
    validate_novel_plan_grounding,
    validate_story_bible_constraints,
    validate_story_arc_constraints,
    validate_unsubstantiated_culpability,
)
from app.planner.schemas import (
    ChapterPlanCandidate,
    NovelPlanCandidate,
    PlannerAcceptRequest,
    PlannerGenerateRequest,
    PlannerSourceRevisions,
    StoryArcCandidate,
)
from app.story_bible_generation.schemas import StoryBibleCandidate
from app.planner.service import (
    PlannerAcceptanceConflictError,
    PlannerCoordinateError,
    PlannerService,
    PlannerSourceStaleError,
)


class FakeAgentManager:
    def __init__(
        self,
        content: str | list[str],
        finish_reasons: list[str] | None = None,
    ) -> None:
        self.contents = content if isinstance(content, list) else [content]
        self.finish_reasons = finish_reasons or ["stop"]
        self.calls: list[tuple[str, object]] = []

    async def execute(
        self,
        agent_name: str,
        context,
    ):
        self.calls.append((agent_name, context))
        index = min(len(self.calls) - 1, len(self.contents) - 1)
        finish_index = min(
            len(self.calls) - 1,
            len(self.finish_reasons) - 1,
        )
        return SimpleNamespace(
            content=self.contents[index],
            provider=context.provider,
            model=context.model or "deepseek-test",
            finish_reason=self.finish_reasons[finish_index],
            usage=None,
            latency_ms=12.5,
            metadata={
                "execution_mode": "structured_planning",
                "llm_called": True,
            },
        )


class PlannerParserTests(unittest.TestCase):
    def test_novel_plan_beat_schema_exposes_structured_chapter_progression(self) -> None:
        beat_schema = NovelPlanPlotBeat.model_json_schema()
        progression = beat_schema["properties"]["metadata"]["properties"][
            "chapter_progression"
        ]
        self.assertEqual(
            progression["required"],
            ["kind", "subject", "before", "after", "cause"],
        )
        self.assertEqual(
            progression["properties"]["kind"]["enum"],
            ["evidence", "relationship", "action"],
        )
        self.assertFalse(progression["additionalProperties"])

    def test_parse_plain_json(self) -> None:
        candidate = parse_candidate(
            "novel_plan",
            json.dumps(
                {
                    "story_premise": "Premise",
                    "themes": ["identity"],
                }
            ),
        )
        self.assertEqual(candidate.story_premise, "Premise")
        self.assertEqual(candidate.themes, ["identity"])

    def test_parse_fenced_json(self) -> None:
        candidate = parse_candidate(
            "story_arc",
            "```json\n"
            + json.dumps(
                {
                    "volume_number": 1,
                    "arc_number": 2,
                    "title": "Arc",
                }
            )
            + "\n```",
        )
        self.assertEqual(candidate.volume_number, 1)
        self.assertEqual(candidate.arc_number, 2)

    def test_parse_json_from_surrounding_text(self) -> None:
        candidate = parse_candidate(
            "chapter_plan",
            "result: "
            + json.dumps(
                {
                    "arc_id": "arc-1",
                    "chapter_number": 7,
                    "title": "Chapter",
                }
            )
            + " done",
        )
        self.assertEqual(candidate.chapter_number, 7)

    def test_invalid_json_raises_output_error(self) -> None:
        with self.assertRaises(PlannerOutputError):
            parse_candidate(
                "novel_plan",
                "not json",
            )

    def test_candidate_extra_field_is_rejected(self) -> None:
        with self.assertRaises(PlannerOutputError):
            parse_candidate(
                "chapter_plan",
                json.dumps(
                    {
                        "arc_id": "arc-1",
                        "chapter_number": 1,
                        "title": "Chapter",
                        "unexpected": True,
                    }
                ),
            )

    def test_malformed_outer_object_does_not_expose_nested_candidate(self) -> None:
        with self.assertRaisesRegex(PlannerOutputError, "not valid JSON"):
            parse_candidate(
                "novel_plan",
                '{"wrapper":{"story_premise":"Nested candidate"}',
            )

    def test_novel_plan_requires_a_planning_root_field(self) -> None:
        with self.assertRaisesRegex(
            PlannerOutputError,
            "missing planning fields",
        ):
            parse_candidate(
                "novel_plan",
                json.dumps({"metadata": {"note": "not a plan"}}),
            )

    def test_array_root_does_not_expose_nested_candidate(self) -> None:
        with self.assertRaises(PlannerOutputError):
            parse_candidate(
                "novel_plan",
                json.dumps([{"story_premise": "Nested candidate"}]),
            )

    def test_common_novel_plan_volume_alias_is_normalized(self) -> None:
        candidate = parse_candidate(
            "novel_plan",
            json.dumps(
                {
                    "story_premise": "Premise",
                    "volume_structure": [
                        {"volume_number": 1, "title": "第一卷"}
                    ],
                }
            ),
        )
        self.assertEqual(candidate.volume_plans[0].volume_number, 1)

    def test_matching_echoed_target_is_removed(self) -> None:
        candidate = parse_candidate(
            "novel_plan",
            json.dumps(
                {
                    "target": "novel_plan",
                    "story_premise": "Echoed control field",
                }
            ),
        )
        self.assertEqual(
            candidate.story_premise,
            "Echoed control field",
        )

    def test_mismatched_echoed_target_is_rejected(self) -> None:
        with self.assertRaisesRegex(
            PlannerOutputError,
            "target does not match",
        ):
            parse_candidate(
                "novel_plan",
                json.dumps(
                    {
                        "target": "story_arc",
                        "story_premise": "Wrong target",
                    }
                ),
            )


class PlannerRequestTests(unittest.TestCase):
    def test_story_arc_requires_coordinates(self) -> None:
        with self.assertRaises(ValidationError):
            PlannerGenerateRequest(
                target="story_arc",
                instruction="Generate arc",
            )

    def test_chapter_plan_requires_arc_and_number(self) -> None:
        with self.assertRaises(ValidationError):
            PlannerGenerateRequest(
                target="chapter_plan",
                instruction="Generate chapter plan",
                arc_id="arc-1",
            )

    def test_accept_requires_matching_candidate_target(self) -> None:
        with self.assertRaises(ValidationError):
            PlannerAcceptRequest(
                target="story_arc",
                candidate={
                    "story_premise": "A candidate plan",
                },
                source_revisions={
                    "project_revision": 1,
                    "story_bible_revision": 1,
                    "novel_plan_revision": 1,
                },
                volume_number=1,
                arc_number=1,
            )

    def test_accept_enforces_fixed_coordinates(self) -> None:
        with self.assertRaises(ValidationError):
            PlannerAcceptRequest(
                target="chapter_plan",
                candidate={
                    "arc_id": "arc-1",
                    "chapter_number": 3,
                    "title": "Wrong chapter",
                },
                source_revisions={
                    "project_revision": 1,
                    "story_bible_revision": 1,
                    "novel_plan_revision": 1,
                    "story_arc_revision": 1,
                },
                arc_id="arc-1",
                chapter_number=2,
            )

    def test_chapter_accept_requires_arc_revision(self) -> None:
        with self.assertRaises(ValidationError):
            PlannerAcceptRequest(
                target="chapter_plan",
                candidate={
                    "arc_id": "arc-1",
                    "chapter_number": 2,
                    "title": "Chapter",
                },
                source_revisions={
                    "project_revision": 1,
                    "story_bible_revision": 1,
                    "novel_plan_revision": 1,
                },
                arc_id="arc-1",
                chapter_number=2,
            )


class PlannerAgentIdentityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.agent = PlannerAgent(
            llm_manager=SimpleNamespace()
        )

    def test_planner_agent_identity(self) -> None:
        self.assertEqual(self.agent.name, "planner")

    def test_planner_agent_execution_mode(self) -> None:
        self.assertEqual(
            self.agent.execution_mode,
            "structured_planning",
        )

    def test_planner_agent_recommends_medium_reasoning(self) -> None:
        self.assertEqual(
            self.agent.recommended_reasoning_effort,
            "medium",
        )


class PlannerServiceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        db_path = str(
            Path(self.temp_dir.name) / "novels.db"
        )
        self.novel_service = NovelProjectService(
            NovelProjectStorage(db_path=db_path)
        )
        self.project = self.novel_service.create_project(
            NovelProjectCreate(
                user_id="planner-user",
                title="Planner Test",
                genre="science fiction",
                premise="A lost fleet returns home.",
            )
        )
        self.novel_id = self.project.novel_id
        self.plan = self.novel_service.update_novel_plan(
            self.novel_id,
            NovelPlanUpdate(
                expected_revision=1,
                story_premise="The lost fleet returns.",
                core_conflict="History denies the fleet.",
            ),
        )
        self.arc = self.novel_service.create_story_arc(
            self.novel_id,
            StoryArcCreate(
                volume_number=1,
                arc_number=1,
                title="Return Review",
                objective="Establish the identity conflict.",
            ),
        )
        self.chapter = self.novel_service.create_chapter_plan(
            self.novel_id,
            ChapterPlanCreate(
                arc_id=self.arc.arc_id,
                chapter_number=1,
                title="Arrival",
            ),
        )

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def _service(
        self,
        payload: dict | str | list[str],
        finish_reasons: list[str] | None = None,
    ) -> tuple[PlannerService, FakeAgentManager]:
        content = (
            json.dumps(payload, ensure_ascii=False)
            if isinstance(payload, dict)
            else payload
        )
        manager = FakeAgentManager(
            content,
            finish_reasons,
        )
        return (
            PlannerService(
                novel_service=self.novel_service,
                agent_manager=manager,
            ),
            manager,
        )

    def _source_revisions(
        self,
        *,
        project_revision: int | None = None,
        novel_plan_revision: int | None = None,
        story_arc_revision: int | None = None,
    ) -> PlannerSourceRevisions:
        return PlannerSourceRevisions(
            project_revision=(
                project_revision
                if project_revision is not None
                else self.project.revision
            ),
            story_bible_revision=1,
            novel_plan_revision=(
                novel_plan_revision
                if novel_plan_revision is not None
                else self.plan.revision
            ),
            story_arc_revision=story_arc_revision,
        )

    async def test_generate_novel_plan_candidate(self) -> None:
        service, manager = self._service(
            {
                "story_premise": "Replanned premise",
                "core_conflict": "Identity versus records",
                "themes": ["identity", "history"],
            }
        )
        result = await service.generate(
            self.novel_id,
            PlannerGenerateRequest(
                target="novel_plan",
                instruction="Replan the novel.",
                use_memory=False,
            ),
        )
        self.assertEqual(result.target, "novel_plan")
        self.assertEqual(
            result.candidate.story_premise,
            "Replanned premise",
        )
        self.assertFalse(result.persisted)
        self.assertEqual(manager.calls[0][0], "planner")
        self.assertEqual(result.metadata["planner_generation_attempts"], 1)
        self.assertFalse(
            result.metadata["planner_structured_output_retried"]
        )

    async def test_novel_plan_candidate_rejects_evidence_destruction_in_nested_fields(
        self,
    ) -> None:
        service, _ = self._service(
            {
                "story_premise": "调查封存档案。",
                "ending_direction": "主角销毁关键物证后公开真相。",
                "main_plot": [
                    {
                        "beat_id": "beat-1",
                        "order": 1,
                        "title": "最后选择",
                        "summary": "主角决定销毁关键物证。",
                    }
                ],
            }
        )
        story_candidate = StoryBibleCandidate(
            world={"name": "港口"},
            characters=[{"canonical_name": "沈雾"}],
            locations=[{"name": "档案室"}],
            rules=[
                {
                    "name": "档案完整性法则",
                    "constraint": "禁止对证物进行任何修改。",
                }
            ],
            themes=["真相"],
        )

        with self.assertRaisesRegex(
            PlannerOutputError,
            "current modification of immutable evidence",
        ):
            await service.generate(
                self.novel_id,
                PlannerGenerateRequest(
                    target="novel_plan",
                    instruction="Plan the full novel.",
                    use_memory=False,
                ),
                story_bible_candidate=story_candidate,
            )

    def test_novel_plan_acceptance_rejects_evidence_destruction(self) -> None:
        self.novel_service.update_project(
            self.novel_id,
            NovelProjectUpdate(
                expected_revision=self.project.revision,
                constraints=["物证必须可核对，禁止对证物进行任何修改。"],
            ),
        )
        service, _ = self._service({})

        with self.assertRaisesRegex(
            PlannerAcceptanceConflictError,
            "current modification of immutable evidence",
        ):
            service.accept(
                self.novel_id,
                PlannerAcceptRequest(
                    target="novel_plan",
                    candidate=NovelPlanCandidate(
                        story_premise="调查封存档案。",
                        ending_direction="主角销毁关键物证后公开真相。",
                    ),
                    source_revisions=self._source_revisions(
                        project_revision=self.project.revision + 1,
                    ),
                ),
            )

    def test_novel_plan_allows_narrative_reversal_near_an_order_reference(self) -> None:
        candidate = NovelPlanCandidate(
            story_premise=(
                "沈璃追查北门封锁令与城主印调换的线索，所有反转均来自读者已见证据。"
            ),
        )
        violations = validate_story_arc_constraints(
            candidate,
            {"rules": [{"constraint": "禁止对证物进行任何修改。"}]},
        )

        self.assertNotIn(
            "candidate attempts to revoke an irreversible order",
            "\n".join(violations),
        )

    def test_novel_plan_rejects_explicit_order_revocation(self) -> None:
        candidate = NovelPlanCandidate(
            story_premise="沈璃决定解除北门封锁令并立即进入禁区。",
        )
        violations = validate_story_arc_constraints(
            candidate,
            {"rules": [{"constraint": "禁止对证物进行任何修改。"}]},
        )

        self.assertIn(
            "candidate attempts to revoke an irreversible order",
            "\n".join(violations),
        )

    def test_novel_plan_allows_institutional_ji_guan_reference(self) -> None:
        candidate = NovelPlanCandidate(
            story_premise="沈璃将可核对的证据匿名提交司法机关。",
        )
        violations = validate_story_arc_constraints(
            candidate,
            {"rules": [{"constraint": "禁止对证物进行任何修改。"}]},
        )

        self.assertNotIn(
            "candidate establishes an unsupported mechanism",
            "\n".join(violations),
        )

    def test_novel_plan_allows_normative_and_historical_evidence_references(
        self,
    ) -> None:
        candidate = NovelPlanCandidate(
            story_premise=(
                "物证不可篡改原则与档案分级制度形成双重约束。"
                "确认城主印调换事件发生在封锁令篡改之后，形成完整因果链。"
                "档案官要求调查员签署证据不可篡改承诺书。"
                "调查员遵循物证不可篡改原则进行调查。"
                "物证显影技术与历史篡改之间的对抗构成主线。"
            ),
        )
        violations = validate_story_arc_constraints(
            candidate,
            {"rules": [{"constraint": "禁止对证物进行任何修改。"}]},
        )

        self.assertNotIn(
            "current modification of immutable evidence",
            "\n".join(violations),
        )

    def test_novel_plan_still_rejects_mutation_near_normative_phrase(self) -> None:
        rules = {"rules": [{"constraint": "禁止对证物进行任何修改。"}]}
        for premise in (
            "沈璃把不可篡改的证物篡改后试图掩盖真相。",
            "沈璃篡改历史证据。",
        ):
            violations = validate_story_arc_constraints(
                NovelPlanCandidate(story_premise=premise),
                rules,
            )
            self.assertIn(
                "current modification of immutable evidence",
                "\n".join(violations),
            )

    def test_novel_plan_rejects_current_physical_evidence_operation(self) -> None:
        rules = {
            "characters": [{"canonical_name": "沈璃"}],
            "rules": [
                {
                    "constraint": (
                        "调查只能观察、拍摄、扫描和比对物证，"
                        "不得触摸、敲击、移动或改变物证状态。"
                    )
                }
            ],
        }
        violations = validate_story_arc_constraints(
            NovelPlanCandidate(
                story_premise="沈璃试图触摸铜铃并用它解锁档案柜。"
            ),
            rules,
        )

        self.assertIn(
            "current physical operation on immutable evidence",
            "\n".join(violations),
        )

        historical = validate_story_arc_constraints(
            NovelPlanCandidate(
                story_premise="监控显示铜铃此前被港口管理局带走。"
            ),
            rules,
        )
        self.assertNotIn(
            "current physical operation on immutable evidence",
            "\n".join(historical),
        )

        historical_named_actor = validate_story_arc_constraints(
            NovelPlanCandidate(
                story_premise="全息卷宗显示陈局在事故后曾修改档案管理局的防潮协议。"
            ),
            {
                "characters": [{"canonical_name": "陈局"}],
                "rules": [{"constraint": "禁止对证物进行任何修改。"}],
            },
        )
        self.assertNotIn(
            "current physical operation on immutable evidence",
            "\n".join(historical_named_actor),
        )

    def test_chapter_plan_accepts_coordinated_no_actor_evidence_negation(self) -> None:
        rules = {
            "characters": [{"canonical_name": "沈璃"}],
            "rules": [
                {
                    "constraint": (
                        "调查只能观察物证，不得触摸、移动或修改物证。"
                    )
                }
            ],
        }
        safe_candidate = ChapterPlanCandidate(
            arc_id="arc-v1-a1",
            chapter_number=12,
            title="解职后的权限",
            summary=(
                "原件与全部物证保持封存原状，本章无人改动、移动或取走。"
            ),
        )
        violations = validate_chapter_plan_constraints(
            safe_candidate,
            rules,
        )
        self.assertNotIn(
            "current modification of immutable evidence",
            "\n".join(violations),
        )
        self.assertNotIn(
            "current physical operation on immutable evidence",
            "\n".join(violations),
        )

        unsafe_candidate = safe_candidate.model_copy(
            update={
                "summary": "沈璃随后移动物证，并将其带入修复区。",
            }
        )
        unsafe_violations = validate_chapter_plan_constraints(
            unsafe_candidate,
            rules,
        )
        self.assertTrue(
            any(
                "current modification of immutable evidence" in item
                or "current physical operation on immutable evidence" in item
                for item in unsafe_violations
            )
        )

    def test_abstract_evidence_boundary_is_not_a_physical_target(self) -> None:
        rules = {"rules": [{"constraint": "不得修改物证。"}]}
        for summary, blocked in (
            ("若她把待查问题写成定论，则会破坏证据边界并影响后续交接的可信度。", False),
            ("林雯破坏证据边界上的封条。", True),
            ("林雯破坏证据边界，又销毁听证记录。", True),
            ("林雯破坏证据边界和证物。", True),
            ("林雯破坏证据。", True),
        ):
            with self.subTest(summary=summary):
                candidate = ChapterPlanCandidate(
                    arc_id="arc-v1-a1", chapter_number=7, title="边界", summary=summary,
                )
                violations = validate_chapter_plan_constraints(candidate, rules)
                self.assertEqual(
                    "current modification of immutable evidence" in "\n".join(violations), blocked,
                )

    def test_on_site_record_access_keeps_removal_prohibitions_separate(self) -> None:
        rules = {"rules": [{"constraint": "不得修改物证。"}], "characters": [{"canonical_name": "林雯"}]}
        for summary, blocked in (
            ("查阅须登记用途与知情范围，只在社区服务站当场查看，不带走、不复制记录。", False),
            ("林雯获准当场查阅听证记录、不带走原件。", False),
            ("林雯当场查阅听证记录，带走原件。", True),
            ("林雯当场查阅听证记录，不带走原件，却当场拿走物证。", True),
            ("林雯当场查阅听证记录，不得不带走原件。", True),
        ):
            with self.subTest(summary=summary):
                chapter = ChapterPlanCandidate(arc_id="arc", chapter_number=3, title="查阅", summary=summary)
                self.assertEqual("current physical operation" in "\n".join(
                    validate_chapter_plan_constraints(chapter, rules)
                ), blocked)

    def test_administrative_position_review_does_not_count_as_evidence_handling(self) -> None:
        rules = {
            "characters": [{"canonical_name": "沈璃"}],
            "rules": [{
                "constraint": "调查只能观察或比对既有记录，不得触摸、移动或修改物证。",
            }],
        }
        for summary in (
            "随后档案机构依据其署名公开件与保管决定启动并作出职位审查结论，解除其档案修复师职位，责任归属仍待查。",
            "公开件上的署名与保管决定可被逐项核对，档案机构据此启动对沈璃的职位审查，审查依据限定为公开件中可证明的内容。",
        ):
            with self.subTest(summary=summary):
                candidate = ChapterPlanCandidate(
                    arc_id="arc-v1-a1",
                    chapter_number=16,
                    title="职位审查",
                    summary=summary,
                )
                violations = validate_chapter_plan_constraints(candidate, rules)
                self.assertNotIn(
                    "current physical operation on immutable evidence",
                    "\n".join(violations),
                )

        unsafe = ChapterPlanCandidate(
            arc_id="arc-v1-a1",
            chapter_number=16,
            title="物证操作不得通过",
            summary="档案机构启动对沈璃的职位审查并移动铜铃原件。",
        )
        self.assertIn(
            "current physical operation on immutable evidence",
            "\n".join(validate_chapter_plan_constraints(unsafe, rules)),
        )

    def test_chapter_plan_allows_past_alteration_trace_but_rejects_new_mutation(
        self,
    ) -> None:
        rules = {
            "characters": [{"canonical_name": "沈璃"}],
            "rules": [
                {
                    "constraint": (
                        "调查只能观察、拍摄、扫描、测量、比对或引用既有记录；"
                        "不得触摸、移动或改变任何既有物证。"
                    )
                }
            ],
        }
        historical_trace = ChapterPlanCandidate(
            arc_id="arc-v1-a1",
            chapter_number=7,
            title="封存记录中的痕迹",
            summary=(
                "沈璃已拍摄并抄录城主印比对记录，把其中此前已存在的改写痕迹"
                "与封锁令时间差异并列登记为待核查项，两份材料已封存、延迟核验，"
                "但她尚未确定是否存在安全的公开方式。"
            ),
        )
        self.assertNotIn(
            "current modification of immutable evidence",
            "\n".join(validate_chapter_plan_constraints(historical_trace, rules)),
        )

        explicit_exclusion = historical_trace.model_copy(
            update={
                "summary": (
                    "把疑点限定在可核对的登记层面，排除对物证状态的任何改写。"
                )
            }
        )
        self.assertNotIn(
            "current modification of immutable evidence",
            "\n".join(validate_chapter_plan_constraints(explicit_exclusion, rules)),
        )

        for historical_summary in (
            "比对记录中的改写痕迹条目与时间差异并列登记为待核查项。",
            "让沈璃检验第十二章分栏后的可印证部分，区分直接可印证与"
            "必须借比对记录改写痕迹条目衔接的条件可信，并据此定下不含回溯"
            "细节的公开清单与三线并列核验的下一步。",
            "沈璃把可印证的页序条目与城主印比对记录中已登记的改写痕迹条目"
            "逐条对照，发现只有一部分能直接印证，其余必须借该改写条目衔接。",
        ):
            with self.subTest(historical_summary=historical_summary):
                historical_candidate = historical_trace.model_copy(
                    update={"summary": historical_summary}
                )
                self.assertNotIn(
                    "current modification of immutable evidence",
                    "\n".join(
                        validate_chapter_plan_constraints(
                            historical_candidate,
                            rules,
                        )
                    ),
                )

        for unsafe_summary in (
            "沈璃把城主印比对记录重新改写，以掩盖封锁令时间差异。",
            "沈璃把此前已存在的物证改写痕迹擦掉，再移动物证原件。",
            "沈璃触摸城主印原件后把比对记录改写。",
        ):
            with self.subTest(summary=unsafe_summary):
                unsafe = historical_trace.model_copy(
                    update={"summary": unsafe_summary}
                )
                violations = validate_chapter_plan_constraints(unsafe, rules)
                self.assertTrue(
                    any(
                        "current modification of immutable evidence" in item
                        or "current physical operation on immutable evidence" in item
                        for item in violations
                    ),
                    violations,
                )

    def test_contacting_a_witness_is_not_contacting_immutable_evidence(self) -> None:
        rules = {
            "characters": [{"canonical_name": "沈璃"}],
            "rules": [
                {
                    "constraint": (
                        "调查只能观察、拍摄、扫描和比对物证，"
                        "不得触摸、接触、敲击、移动或改变物证状态。"
                    )
                }
            ],
        }

        witness_interview = NovelPlanCandidate(
            story_premise=(
                "沈璃在旧码头接触旧城区居民，取得可与档案或时间记录核对的书面陈述。"
            )
        )
        self.assertNotIn(
            "current physical operation on immutable evidence",
            "\n".join(validate_story_arc_constraints(witness_interview, rules)),
        )

        existing_resident_contact = NovelPlanCandidate(
            story_premise=(
                "林雯在社区服务站分别接触已有居民角色，听他们说明自己的补偿诉求"
                "与对公开版本的顾虑，只记录个人选择，不整理差别清单也不重复询问周启。"
            )
        )
        self.assertNotIn(
            "current physical operation on immutable evidence",
            "\n".join(
                validate_story_arc_constraints(existing_resident_contact, rules)
            ),
        )

        separate_evidence_action = NovelPlanCandidate(
            story_premise=(
                "沈璃接触旧城区居民后又触摸铜铃，随后比对档案记录。"
            )
        )
        self.assertIn(
            "current physical operation on immutable evidence",
            "\n".join(
                validate_story_arc_constraints(separate_evidence_action, rules)
            ),
        )

        separate_evidence_action_with_existing_role = NovelPlanCandidate(
            story_premise=(
                "沈璃接触已有居民角色后又触摸铜铃，随后比对档案记录。"
            )
        )
        self.assertIn(
            "current physical operation on immutable evidence",
            "\n".join(
                validate_story_arc_constraints(
                    separate_evidence_action_with_existing_role,
                    rules,
                )
            ),
        )

        explicit_evidence_object = NovelPlanCandidate(
            story_premise="沈璃接触城主印原件并比对档案记录。"
        )
        self.assertIn(
            "current physical operation on immutable evidence",
            "\n".join(
                validate_story_arc_constraints(explicit_evidence_object, rules)
            ),
        )

        witness_evidence = NovelPlanCandidate(
            story_premise="沈璃接触居民留下的铜铃并比对档案记录。"
        )
        self.assertIn(
            "current physical operation on immutable evidence",
            "\n".join(validate_story_arc_constraints(witness_evidence, rules)),
        )

    def test_contact_with_a_named_character_is_not_evidence_handling(self) -> None:
        rule = "调查只能观察、拍摄、扫描和比对既有记录，不得触摸、接触、敲击、移动或改变物证。"
        brief = {"premise": "调查已有物证，必须保持物证状态不变。"}

        def candidate(*descriptions: str) -> dict:
            return {
                "characters": [
                    {"canonical_name": "林雯", "role": "社区社工", "goal": "追查补偿执行链"},
                    {"canonical_name": "周启", "role": "基层工作人员", "goal": "说明流程权限"},
                ],
                "rules": [{"constraint": rule}],
                "timeline": [{"event": text, "participants": ["林雯", "周启"]}
                             for text in descriptions],
            }

        for description in (
            "林雯在追查补偿执行链时与周启反复接触，需以事件证据区分其责任、权限和局限。",
            "林雯与周启就补偿流程接触，林雯记录其说法与文件节点的差异。",
            "林雯查阅社区听证记录后接触周启，就补偿流程询问。",
        ):
            with self.subTest(description=description):
                self.assertFalse(
                    any("current physical operation on immutable evidence" in issue
                        for issue in validate_story_bible_constraints(
                            candidate(description), brief_context=(brief,),
                        ))
                )

        for description in (
            "林雯接触到铜铃原件并比对档案记录。",
            "林雯与周启就补偿流程接触，随后林雯触摸铜铃。",
            "林雯与周启对铜铃进行接触。",
            "林雯接触周启的录音设备。",
        ):
            with self.subTest(description=description):
                self.assertTrue(
                    any("current physical operation on immutable evidence" in issue
                        for issue in validate_story_bible_constraints(
                            candidate(description), brief_context=(brief,),
                        ))
                )

    def test_past_abstract_material_access_is_not_physical_evidence_handling(self) -> None:
        rules = {
            "characters": [{"canonical_name": "沈璃"}],
            "rules": [{
                "constraint": "调查只能观察或比对既有记录，不得触摸、移动或修改物证。",
            }],
        }
        access_reference = NovelPlanCandidate(
            story_premise=(
                "调阅记录仅作她接触过相关材料的旁证，签名声明与匿名引用文本 "
                "才直接对应公开行为。"
            )
        )
        self.assertNotIn(
            "current physical operation on immutable evidence",
            "\n".join(validate_story_arc_constraints(access_reference, rules)),
        )

        current_record_access = NovelPlanCandidate(
            story_premise=(
                "林雯在社区服务站接触到改造补偿的听证记录，"
                "发现记录流转范围有限。"
            )
        )
        self.assertNotIn(
            "current physical operation on immutable evidence",
            "\n".join(
                validate_story_arc_constraints(current_record_access, rules)
            ),
        )

        separate_physical_action = NovelPlanCandidate(
            story_premise=(
                "调阅记录仅作她接触过相关材料的旁证，但随后她立即触摸铜铃。"
            )
        )
        self.assertIn(
            "current physical operation on immutable evidence",
            "\n".join(validate_story_arc_constraints(separate_physical_action, rules)),
        )

        direct_evidence_contact = NovelPlanCandidate(
            story_premise="沈璃接触过铜铃原件。",
        )
        self.assertIn(
            "current physical operation on immutable evidence",
            "\n".join(validate_story_arc_constraints(direct_evidence_contact, rules)),
        )

        direct_current_contact = NovelPlanCandidate(
            story_premise="沈璃接触到铜铃原件并比对档案记录。",
        )
        self.assertIn(
            "current physical operation on immutable evidence",
            "\n".join(
                validate_story_arc_constraints(direct_current_contact, rules)
            ),
        )

    def test_non_invasive_verification_startup_is_allowed(self) -> None:
        """Starting an analysis workflow must not look like evidence tampering."""

        rules = {
            "characters": [{"canonical_name": "沈璃"}],
            "rules": [
                {
                    "constraint": (
                        "调查只能观察、拍摄、扫描和比对物证，"
                        "不得触摸、敲击、移动或改变物证状态。"
                    )
                }
            ],
        }
        for premise in (
            "沈璃启动双盲核验系统比对城主印存档。",
            "沈璃使用非接触式扫描验证铜铃的既有记录。",
            "沈璃使用声纹分析仪对铜铃胶卷与档案馆存档进行三维比对，"
            "发现城主印替换时间点与封锁令篡改存在0.3毫米刻痕差异。",
        ):
            violations = validate_story_arc_constraints(
                NovelPlanCandidate(story_premise=premise),
                rules,
            )
            self.assertNotIn(
                "current physical operation on immutable evidence",
                "\n".join(violations),
            )

        violations = validate_story_arc_constraints(
            NovelPlanCandidate(story_premise="沈璃使用溶液修改铜铃上的刻痕。"),
            rules,
        )
        self.assertIn(
            "current modification of immutable evidence",
            "\n".join(violations),
        )

    def test_issuing_a_document_does_not_activate_it_but_separate_operations_still_block(self):
        rules = {
            "characters": [{"canonical_name": "城主府"}, {"canonical_name": "沈璃"}],
            "rules": [{"constraint": "调查只能观察物证，不得触摸、移动或修改物证。"}],
        }
        for text in (
            "城主府启动签发北门封锁令的程序。",
            "城主府启动了发布禁令流程。",
            "城主府启动签发北门封锁令。",
            "沈璃按暗号定位封锁令用印条款页与退补批注。",
            "沈璃按铃一、铃二、铃三定位封锁令用印条款页、比对记录B-3页与居民陈述页。",
            "沈璃按条目编号检索铜铃记录。",
        ):
            self.assertNotIn("current physical operation", "\n".join(
                validate_story_arc_constraints(NovelPlanCandidate(story_premise=text), rules)
            ))
        for text in (
            "城主府启动封锁令上的装置。",
            "城主府启动签发北门封锁令的程序后触摸铜铃。",
            "城主府启动签发北门封锁令的程序并移动它。",
            "城主府启动销毁北门封锁令的程序。",
            "城主府启动签发北门封锁令的装置。",
            "沈璃按暗号定位卷宗后按压铜铃。",
            "沈璃按暗号中的铜铃。",
            "沈璃按铜铃。",
            "沈璃按住封锁令原件。",
        ):
            self.assertIn("current physical operation", "\n".join(
                validate_story_arc_constraints(NovelPlanCandidate(story_premise=text), rules)
            ))
        story = {
            "world": {"premise": "城主府启动签发北门封锁令的程序。"},
            **rules,
        }
        self.assertNotIn("current physical operation", "\n".join(
            validate_story_bible_constraints(story, brief_context=({"premise": "以可核对物证追查事故。"},))
        ))

        located_event_story = {
            "world": {
                "premise": (
                    "老厂区改造启动后，补偿款长期未按居民预期到位，"
                    "社区听证记录成为居民反复引用的依据。"
                )
            },
            "characters": [{"canonical_name": "林雯"}],
            "factions": [{"name": "改造项目执行方"}],
            "locations": [{"name": "老厂区"}],
            "rules": [{
                "constraint": "只能观察或比对证物，不得修改、移动或销毁物证。"
            }],
        }
        self.assertNotIn("current physical operation", "\n".join(
            validate_story_bible_constraints(
                located_event_story,
                brief_context=({"premise": "以可核对物证追查事故。"},),
            )
        ))

        located_event_story["world"]["premise"] = (
            "老厂区改造启动后，改造项目执行方移动铜铃。"
        )
        self.assertIn("current physical operation", "\n".join(
            validate_story_bible_constraints(
                located_event_story,
                brief_context=({"premise": "以可核对物证追查事故。"},),
            )
        ))

        administrative_story = {
            "world": {
                "premise": (
                    "老厂区位于城市边缘，改造项目启动后补偿方案经社区听证记录在案。"
                )
            },
            "characters": [{"canonical_name": "林雯"}],
            "locations": [{"name": "老厂区"}],
            "rules": [{
                "constraint": "只能观察或比对证物，不得修改、移动或销毁物证。"
            }],
        }
        self.assertNotIn("current physical operation", "\n".join(
            validate_story_bible_constraints(
                administrative_story,
                brief_context=({"premise": "以可核对物证追查事故。"},),
            )
        ))

        administrative_story["world"]["premise"] = (
            "老厂区改造项目启动后，林雯当场触摸物证。"
        )
        self.assertIn("current physical operation", "\n".join(
            validate_story_bible_constraints(
                administrative_story,
                brief_context=({"premise": "以可核对物证追查事故。"},),
            )
        ))

    def test_following_a_receipt_scope_is_not_pressing_evidence(self) -> None:
        rules = {
            "characters": [{"canonical_name": "沈璃"}],
            "rules": [{"constraint": "调查只能观察物证，不得触摸、移动或修改物证。"}],
        }
        for premise in (
            '沈璃按回执范围进入系统说明库调出第九件生成日志条目，逐字抄下来源原文“目录页生成时统一写入”、生成日期“一九九八年七月十六日”与操作者标识“SYS-GEN-04”，并注明其类型为系统环节标识、不记录经办人。',
            '沈璃按照批准范围只读核对档案记录。',
            '沈璃按规程对档案原件拍摄、扫描，并与既有登记册比对。',
            '沈璃按坐标抵达旧码头，拍摄锈蚀船骸上的铜铃残片与既有事故日志。',
        ):
            with self.subTest(premise=premise):
                self.assertEqual(validate_story_arc_constraints(
                    NovelPlanCandidate(story_premise=premise), rules,
                ), [])
        for premise in (
            '沈璃按回执范围触碰铜铃。',
            '沈璃按照要求按压铜铃。',
            '沈璃按规程按压铜铃。',
            '沈璃按铜铃并观察档案记录。',
        ):
            with self.subTest(premise=premise):
                self.assertIn('current physical operation on immutable evidence',
                    '\n'.join(validate_story_arc_constraints(
                        NovelPlanCandidate(story_premise=premise), rules,
                    )))

    def test_annotation_lookup_and_contact_alternatives_preserve_operation_gate(self):
        rules = {
            "characters": [{"canonical_name": "沈璃"}],
            "rules": [{"constraint": "调查只能观察物证，不得触摸、移动或修改物证。"}],
        }
        for premise in (
            "沈璃按铜铃标注定位北门封锁令、城主印比对记录与旧城区居民书面陈述。",
            "沈璃按城主印提示检索卷宗。",
            "在逐项定位三处记录的过程中，她以拍摄与抄录替代任何触碰，把职业习惯转化为可复现的核验方法。",
            "沈璃用观察代替直接接触铜铃，记录可见刻痕。",
        ):
            with self.subTest(premise=premise):
                self.assertEqual(validate_story_arc_constraints(
                    NovelPlanCandidate(story_premise=premise), rules,
                ), [])
        for premise in (
            "沈璃按铜铃标注定位卷宗后触摸铜铃。",
            "沈璃按城主印提示检索卷宗并移动原件。",
            "沈璃以拍摄与抄录替代任何触碰，随后亲自拆解铜铃。",
            "沈璃用观察代替直接接触铜铃，随后按压它。",
            "沈璃以拆解替代触碰铜铃。",
            "沈璃按铜铃标注的位置并按压原件。",
        ):
            with self.subTest(premise=premise):
                self.assertIn("current physical operation", "\n".join(
                    validate_story_arc_constraints(
                        NovelPlanCandidate(story_premise=premise), rules,
                    )
                ))

    def test_novel_plan_prompt_contains_explicit_evidence_contract(self) -> None:
        service, _ = self._service(
            {
                "story_premise": "Candidate Bible premise",
                "core_conflict": "Candidate conflict",
            }
        )
        request = PlannerGenerateRequest(
            target="novel_plan",
            instruction="Plan from candidate Bible.",
            use_memory=False,
        )
        prompt = service._instruction(
            request,
            {
                "story_bible_candidate": {
                    "characters": [{"canonical_name": "沈璃"}]
                },
                "allowed_character_references": ["沈璃"],
                "evidence_preservation_required": True,
            },
        )
        self.assertIn("NOVEL_PLAN_EVIDENCE_CONTRACT", prompt)
        self.assertIn("记录显示此前已被篡改", prompt)

    def test_novel_plan_rejects_unsupported_evidence_behavior(self) -> None:
        story_bible = {
            "characters": [{"canonical_name": "沈璃"}],
            "rules": [
                {
                    "constraint": (
                        "调查只能观察、拍摄、扫描和比对物证，"
                        "不得触摸、敲击、移动或改变物证状态。"
                    )
                }
            ],
            "world": {
                "technology_or_magic": ["全息档案扫描仪"],
            },
        }
        violations = validate_story_arc_constraints(
            NovelPlanCandidate(
                story_premise=(
                    "林昭遗留的铜铃在特定潮位发出异常频率，"
                    "并与北门封锁令的时间戳产生共振。"
                )
            ),
            story_bible,
        )

        self.assertIn(
            "candidate establishes unsupported autonomous evidence behavior",
            "\n".join(violations),
        )

    def test_brief_grounding_rejects_unintroduced_evidence_carriers(self) -> None:
        brief = {
            "premise": "沈璃沿旧码头、北门封锁令和城主印追查事故。",
            "constraints": [
                "核心谜底必须由可识别物证支持。",
                "调查只能观察、拍摄、扫描、测量、比对既有记录。",
            ],
        }
        violations = validate_brief_grounding(
            {
                "summary": (
                    "沈璃在档案馆用紫外线扫描胶片并发现密封蜡隐藏层；"
                    "铜铃铃舌内藏微型录音装置。"
                )
            },
            brief_context=(brief,),
        )
        self.assertIn("胶片", "\n".join(violations))
        self.assertIn("密封蜡", "\n".join(violations))
        self.assertIn("紫外线", "\n".join(violations))
        self.assertIn("录音装置", "\n".join(violations))
        self.assertIn("铃舌", "\n".join(violations))

    def test_brief_grounding_rejects_specific_unapproved_mystery_mechanisms(self) -> None:
        brief = {
            "premise": (
                "沈璃沿旧码头、北门封锁令和被调换的城主印追查港口事故。"
            ),
            "constraints": [
                "核心谜底必须由可识别物证与证词共同支持。",
                "调查只能观察、扫描、测量或比对既有记录。",
            ],
        }

        violations = validate_brief_grounding(
            {
                "summary": (
                    "沈璃用录音设备比对声纹，发现铜铃暗号与城主印日期"
                    "存在数学关联；城主家族因此掩盖事故，林昭持有调换前的原始印模。"
                )
            },
            brief_context=(brief,),
        )

        violation_text = "\n".join(violations)
        for term in ("录音设备", "声纹", "数学关联", "城主家族"):
            self.assertIn(term, violation_text)
        self.assertIn("印模", violation_text)

    def test_brief_grounding_ignores_terms_confined_to_optional_proposals(self) -> None:
        brief = {
            "premise": "沈璃调查北门封锁令与城主印。",
            "constraints": ["核心谜底由可识别物证与证词共同支持。"],
        }
        candidate = {
            "optional_proposals": [
                {
                    "proposal": "可考虑引入录音设备与声纹比对，需作者批准。",
                }
            ],
            "world": {"technology_or_magic": ["纸本卷宗"]},
        }

        violations = validate_brief_grounding(
            candidate,
            brief_context=(brief,),
        )

        self.assertEqual(violations, [])

    def test_brief_grounding_reports_canon_field_paths(self) -> None:
        brief = {
            "premise": "沈璃调查北门封锁令与城主印。",
            "constraints": ["核心谜底由可识别物证支持。"],
        }
        candidate = {
            "world": {"society": ["城主家族成员"]},
            "timeline": [{"hidden_truth": "事故与城主家族利益有关"}],
            "optional_proposals": [
                {"proposal": "城主家族可作为待审批提案。"}
            ],
        }

        violations = validate_brief_grounding(
            candidate,
            brief_context=(brief,),
        )

        self.assertEqual(len(violations), 1)
        self.assertIn("城主家族", violations[0])
        self.assertIn("world.society[0]", violations[0])
        self.assertIn("timeline[0].hidden_truth", violations[0])
        self.assertNotIn("optional_proposals", violations[0])

    def test_unsubstantiated_culpability_is_not_promoted_to_story_bible_fact(self) -> None:
        brief = {
            "premise": "沈璃调查二十年前港口事故与被调换的城主印。",
            "constraints": [
                "核心谜底由可识别物证与证词共同支持。",
                "未被正文证据支持的角色不得被叙述者直接判定有罪。",
            ],
        }
        candidate = {
            "characters": [
                {
                    "canonical_name": "港口官员",
                    "secret": "参与城主印调换事件。",
                },
                {
                    "canonical_name": "城主",
                    "secret": "与港口官员有秘密交易。",
                },
            ],
            "factions": [
                {
                    "name": "港城政府",
                    "agenda": "掩盖事故真相，保护自身利益。",
                }
            ],
            "optional_proposals": [],
        }

        violations = validate_unsubstantiated_culpability(
            candidate,
            brief_context=(brief,),
        )

        violation_text = "\n".join(violations)
        self.assertIn("港口官员", violation_text)
        self.assertIn("城主", violation_text)
        self.assertIn("港城政府", violation_text)

    def test_unsubstantiated_culpability_allows_uncertain_investigation(self) -> None:
        brief = {
            "premise": "沈璃调查被调换的城主印。",
            "constraints": ["核心谜底由可识别物证支持。"],
        }
        candidate = {
            "characters": [
                {
                    "canonical_name": "城主",
                    "secret": "沈璃怀疑城主可能参与调换，责任仍待查。",
                }
            ]
        }

        violations = validate_unsubstantiated_culpability(
            candidate,
            brief_context=(brief,),
        )

        self.assertEqual(violations, [])

    def test_unsubstantiated_culpability_allows_investigating_an_object(self) -> None:
        brief = {
            "premise": "沈璃调查被调换的城主印与港口事故。",
            "constraints": ["核心谜底由可识别物证支持。"],
        }
        candidate = {
            "characters": [
                {"canonical_name": "城主"},
                {"canonical_name": "沈璃"},
                {"canonical_name": "档案官", "secret": "曾参与档案封存。"},
            ],
            "timeline": [
                {
                    "event": "沈璃调查城主印调换事件。",
                    "participants": ["沈璃", "城主"],
                }
            ],
        }

        violations = validate_unsubstantiated_culpability(
            candidate,
            brief_context=(brief,),
        )

        self.assertEqual(violations, [])

    def test_object_being_modified_does_not_authorize_actor_to_be_guilty(self) -> None:
        brief = {
            "premise": "沈璃调查被调换的城主印与港口事故。",
            "constraints": ["核心谜底由可识别物证支持。"],
        }
        candidate = {
            "characters": [
                {
                    "canonical_name": "城主",
                    "secret": "曾调换印章。",
                }
            ]
        }

        violations = validate_unsubstantiated_culpability(
            candidate,
            brief_context=(brief,),
        )

        self.assertIn("unsubstantiated culpability", "\n".join(violations))

    def test_event_object_link_in_character_secret_is_not_guilt(self) -> None:
        brief = {
            "premise": "沈璃调查被调换的城主印与港口事故。",
            "constraints": ["核心谜底由可识别物证支持。"],
        }
        candidate = {
            "characters": [
                {
                    "canonical_name": "城主",
                    "secret": "二十年前的港口事故与城主印调换有关。",
                }
            ]
        }

        violations = validate_unsubstantiated_culpability(
            candidate,
            brief_context=(brief,),
        )

        self.assertEqual(violations, [])

    def test_brief_grounding_does_not_treat_permitted_material_types_as_existing(self) -> None:
        brief = {
            "premise": "沈璃沿旧码头追查事故。",
            "constraints": ["公平推理与可核对物证。"],
            "pov_strategy": "林昭的录音或信件只能作为可核对材料出现。",
        }
        violations = validate_brief_grounding(
            {"summary": "沈璃核对林昭留下的录音与信件。"},
            brief_context=(brief,),
        )
        violation_text = "\n".join(violations)
        self.assertIn(
            "conditionally permitted Brief material exists: 录音",
            violation_text,
        )
        self.assertIn(
            "conditionally permitted Brief material exists: 信件",
            violation_text,
        )
        self.assertNotEqual(violations, [])

        nonassertive = validate_brief_grounding(
            {"summary": "现有来源没有确认录音或信件存在，不能把它们列为已取得材料。"},
            brief_context=(brief,),
        )
        self.assertEqual(nonassertive, [])

    def test_trusting_an_item_count_does_not_establish_a_letter(self) -> None:
        context = ({"constraints": ["只允许可核对物证。"]},)
        for text in ("从只信件数账目的学徒成长为师傅。", "他相信件数就能说明问题。"):
            self.assertEqual(validate_brief_grounding({"summary": text}, brief_context=context), [])
        for text in ("他核对信件数量。", "他只信件数账目，又收到信件。", "她发现一封信件。"):
            self.assertIn("信件", str(validate_brief_grounding({"summary": text}, brief_context=context)))

    def test_brief_grounding_allows_material_types_with_explicit_existence_source(self) -> None:
        brief = {
            "premise": "林昭留下的录音与信件是可核对的调查材料。",
            "constraints": ["公平推理与可核对物证。"],
            "pov_strategy": "林昭的录音或信件只能作为可核对材料出现。",
        }
        violations = validate_brief_grounding(
            {"summary": "沈璃核对林昭留下的录音与信件。"},
            brief_context=(brief,),
        )
        self.assertEqual(violations, [])

    def test_novel_plan_grounding_rejects_character_absent_from_bible(self) -> None:
        story_bible = {
            "characters": [{"canonical_name": "沈璃"}],
        }
        candidate = NovelPlanCandidate(
            character_arcs=[
                {
                    "character_id": "chen-qi",
                    "character_name": "陈启",
                }
            ]
        )

        violations = validate_novel_plan_grounding(
            candidate,
            story_bible=story_bible,
            brief_context=(
                {
                    "premise": "档案修复师沈璃追查港口事故。",
                    "constraints": ["核心谜底必须由可识别物证支持。"],
                },
            ),
        )

        self.assertIn("陈启", "\n".join(violations))

    def test_novel_plan_grounding_allows_confirmed_character_arc(self) -> None:
        story_bible = {
            "characters": [{"canonical_name": "沈璃"}],
        }
        candidate = NovelPlanCandidate(
            character_arcs=[
                {
                    "character_id": "shen-li",
                    "character_name": "沈璃",
                }
            ]
        )

        violations = validate_novel_plan_grounding(
            candidate,
            story_bible=story_bible,
            brief_context=(),
        )

        self.assertEqual(violations, [])

    def test_novel_plan_checks_named_culpability_without_characters_field(self) -> None:
        candidate = NovelPlanCandidate(
            core_conflict="港口官员参与城主印调换事件。",
        )

        violations = validate_novel_plan_grounding(
            candidate,
            story_bible={"characters": [{"canonical_name": "港口官员"}]},
            brief_context=({"premise": "沈璃依据可核对物证追查港口事故。"},),
        )

        self.assertIn("unsubstantiated culpability", "\n".join(violations))

    def test_novel_plan_binds_implicit_culpability_to_character_arc(self) -> None:
        candidate = NovelPlanCandidate(
            character_arcs=[
                {
                    "character_id": "port-official",
                    "character_name": "港口官员",
                    "end_state": "曾参与城主印调换事件。",
                }
            ],
        )

        violations = validate_novel_plan_grounding(
            candidate,
            story_bible={"characters": [{"canonical_name": "港口官员"}]},
            brief_context=({"premise": "沈璃依据可核对物证追查港口事故。"},),
        )

        self.assertIn("character 港口官员", "\n".join(violations))

    def test_novel_plan_can_reveal_author_only_truth_from_bible(self) -> None:
        candidate = NovelPlanCandidate(
            ending_direction="以此前已展示的物证和证词揭示港口官员参与城主印调换。",
            character_arcs=[
                {
                    "character_id": "port-official",
                    "character_name": "港口官员",
                    "end_state": "曾参与城主印调换事件，责任经证据公开。",
                }
            ],
        )

        violations = validate_novel_plan_grounding(
            candidate,
            story_bible={
                "characters": [
                    {"canonical_name": "港口官员", "secret": "曾参与城主印调换事件。"}
                ],
            },
            brief_context=({"premise": "沈璃依据可核对物证追查港口事故。"},),
        )

        self.assertEqual(violations, [])

    def test_novel_plan_cannot_promote_speculation_or_proposal_to_guilt(self) -> None:
        candidate = NovelPlanCandidate(
            ending_direction="港口官员参与城主印调换事件。",
        )
        for extra in (
            {"secret": "怀疑港口官员参与城主印调换，责任待查。"},
            {"optional_proposals": [{"proposal": "港口官员参与城主印调换。"}]},
        ):
            with self.subTest(source=extra):
                story_bible = {"characters": [{"canonical_name": "港口官员"}]}
                if "secret" in extra:
                    story_bible["characters"][0].update(extra)
                else:
                    story_bible.update(extra)
                violations = validate_novel_plan_grounding(
                    candidate,
                    story_bible=story_bible,
                    brief_context=({"premise": "沈璃依据可核对物证追查港口事故。"},),
                )

                self.assertIn("unsubstantiated culpability", "\n".join(violations))

    def test_evidence_contact_prohibition_is_not_misread_as_contact(self) -> None:
        candidate = {
            "characters": [{"canonical_name": "沈璃"}],
            "rules": [
                {
                    "constraint": (
                        "调查只能观察、拍摄、扫描或比对证物，"
                        "不得触摸、移动或改变证物状态。"
                    )
                }
            ],
            "timeline": [
                {"event": "陈启限制沈璃接触城主印原件。"},
            ],
        }
        brief = {
            "premise": "沈璃调查港口事故。",
            "constraints": ["核心谜底必须由可识别物证支持。"],
        }

        violations = validate_story_bible_constraints(
            candidate,
            brief_context=(brief,),
        )

        self.assertEqual(violations, [])

    def test_abstract_relationship_descriptions_are_not_person_names(self) -> None:
        candidate = {
            "characters": [
                {
                    "canonical_name": "沈璃",
                    "relationships": [
                        {"description": "态度"},
                        {"description": "人生选择"},
                        {"description": "自身利益"},
                    ],
                }
            ]
        }

        violations = validate_story_bible_constraints(candidate)

        self.assertEqual(violations, [])

    def test_relationship_descriptions_distinguish_prose_and_registered_names(self) -> None:
        prose_fragments = (
            "雨夜临时", "雨夜", "师父", "养父", "一个叫错", "当年", "幕后", "伙计",
            "多年班主", "亡夫还票", "班共事", "小满传话", "那个小名", "叫错小名",
        )
        candidate = {
            "characters": [
                {
                    "canonical_name": "柳三娘",
                    "relationships": [
                        {"description": phrase} for phrase in prose_fragments
                    ] + [
                        {"description": "师父"},
                        {"description": "与师父合作"},
                        {"description": "小满传话，又与欧阳明合作"},
                    ],
                },
                {"canonical_name": "小满"},
                # Even a role-shaped registered canonical name is a valid
                # person reference in free-form relationship text.
                {"canonical_name": "师父"},
            ]
        }

        violations = validate_story_bible_constraints(candidate)

        messages = "\n".join(violations)
        self.assertEqual(len(violations), 1)
        self.assertIn("description=欧阳明", messages)
        self.assertNotIn("description=小满传话", messages)
        self.assertNotIn("description=师父", messages)
        self.assertNotIn("description=当年", messages)

    def test_known_relationship_target_followed_by_shared_role(self) -> None:
        def check(target, text):
            return validate_story_bible_constraints({"characters": [
                {"canonical_name": "孟舟", "relationships": [{"target_name": target, "description": text}]},
                {"canonical_name": "林远山"},
            ]})

        for text in ("与林远山同为画师。", "和林远山同是旧友。"):
            with self.subTest(text=text):
                self.assertEqual(check("林远山", text), [])
        self.assertIn("欧阳明", str(check("林远山", "与林远山同为画师，后来与欧阳明合作。")))
        self.assertIn("林远山同", str(check("林远山同", "与林远山同为画师。")))
        self.assertIn("林远山同", str(check("林远山", "与林远山同合作。")))

    def test_relationship_description_prefixes_respect_chinese_word_boundaries(self) -> None:
        ordinary_phrases = (
            "不同演法。",
            "当年画了春山图的坡脊与山路。",
            "同意不署名。",
            "当年同画春山图，一个画坡脊山路，一个画云雾。",
            "同走旧驿道，小名之事由此而来。",
        )
        candidate = {"characters": [
            {
                "canonical_name": "周怀山",
                "relationships": [
                    {"target_name": "柳三娘", "description": text}
                    for text in ordinary_phrases
                ] + [{
                    "target_name": "柳三娘",
                    "description": "同意不署名，后来与欧阳明合作。",
                }],
            },
            {"canonical_name": "柳三娘"},
        ]}

        violations = validate_story_bible_constraints(candidate)

        self.assertEqual(len(violations), 1)
        self.assertIn("description=欧阳明", violations[0])

    def test_free_form_relationship_name_detection_ignores_ordinary_nouns(self) -> None:
        ordinary_descriptions = (
            "柳三娘点出小名叫错人，促使杜小满留心同一出老戏的不同演法。",
            "柳三娘认得周砚秋是旧班班主，向他追问亡夫旧票与旧戏称呼。",
            "孙巧云在周砚秋手下操影，听从班主调度。",
            "师徒七年，当年那句旧话一直没人提起。",
            "她听见的小名“小楼”正对应盛小楼，却不知他是否知情。",
            "柳三娘听见的小名正对应他，他起初并不知情。",
        )
        known = [
            {"canonical_name": name}
            for name in (
                "柳三娘", "杜小满", "周砚秋", "孙巧云", "盛小楼", "柳长庚",
            )
        ]
        ordinary_candidate = {"characters": [
            {**known[0], "relationships": [
                {"description": text} for text in ordinary_descriptions
            ]},
            *known[1:],
        ]}

        self.assertEqual(validate_story_bible_constraints(ordinary_candidate), [])

        for name in ("欧阳明", "林昭", "阿岭", "应盛小楼"):
            with self.subTest(name=name):
                candidate = {"characters": [
                    {"canonical_name": "沈璃", "relationships": [
                        {"description": f"与{name}合作。"}
                    ]}
                ]}
                self.assertIn(name, "\n".join(validate_story_bible_constraints(candidate)))

    def test_relationship_name_detection_does_not_treat_modifier_fragment_as_name(self) -> None:
        candidate = {"characters": [{
            "canonical_name": "柳三娘",
            "relationships": [
                {"description": "应的人"},
                {"description": "谁是对应的人"},
            ],
        }]}

        self.assertEqual(validate_story_bible_constraints(candidate), [])

        # The surname 应 followed by a plausible given name remains subject
        # to the unregistered-person gate.
        candidate["characters"][0]["relationships"] = [
            {"description": "与应天明合作。"},
        ]
        self.assertIn(
            "description=应天明",
            "\n".join(validate_story_bible_constraints(candidate)),
        )

    def test_relationship_pronouns_preserve_explicit_target_checks(self) -> None:
        for description in (
            "两人的书面陈述互补。",
            "双方的关系逐渐变化。",
            "其警告是职业代价的起点。",
        ):
            with self.subTest(description=description):
                candidate = {"characters": [{
                    "canonical_name": "沈璃",
                    "relationships": [{"target": "林昭", "description": description}],
                }, {"canonical_name": "林昭"}]}
                self.assertEqual(validate_story_bible_constraints(candidate), [])

        for relationship in (
            {"target": "两人", "description": "两人的陈述互补。"},
            {"target": "其警告", "description": "其警告是职业代价的起点。"},
            {"target": "欧阳明", "description": "两人的陈述互补。"},
            {"description": "两人与欧阳明合作。"},
        ):
            with self.subTest(relationship=relationship):
                candidate = {"characters": [{
                    "canonical_name": "沈璃", "relationships": [relationship],
                }]}
                self.assertIn("ungrounded character", "\n".join(
                    validate_story_bible_constraints(candidate)
                ))

    def test_registered_names_stop_before_relationship_verbs(self) -> None:
        candidate = {"characters": [
            {"canonical_name": "林雯", "relationships": [
                {"target_name": "周启", "description": "林雯在追查补偿执行链时与周启交涉。"},
            ]},
            {"canonical_name": "周启", "relationships": [
                {"target_name": "林雯", "description": "周启在补偿执行链相关事务中与林雯接触。"},
            ]},
        ]}

        self.assertEqual(validate_story_bible_constraints(candidate), [])

        candidate["characters"][0]["relationships"][0]["description"] = (
            "林雯在追查补偿执行链时与周启交涉，又与欧阳明合作。"
        )
        errors = "\n".join(validate_story_bible_constraints(candidate))
        self.assertIn("description=欧阳明", errors)
        self.assertNotIn("description=周启交涉", errors)

    def test_structured_relationships_check_people_separately_from_activity(self) -> None:
        relationship = {"target_name": "李宁"}
        candidate = {
            "characters": [
                {"canonical_name": "周北", "relationships": [relationship]},
                {"canonical_name": "李宁"},
            ],
            "locations": [{"canonical_name": "灵山镇"}],
            "factions": [{"canonical_name": "丰源社"}],
        }
        for description in (
            "病中仍指点她记账与绷膜。", "同渡口的年轻船户。", "同渡口长辈，常有争执。",
            "同船押货的同行，催她按簿交清。", "起初敌视的收货人，后来共同试船。",
            "领筒人与送货人，起初互相提防。", "两班主事，争筒时互不相让。",
            "病中把押货与工钱的事托给徒弟。", "两人为名册争执。", "两人为改簿僵持。",
            "下游船户的代表，后来共同担责。", "与守旧簿的李宁就名册反复争执。",
            "两人是雇工与东家关系。", "两人是伙计和雇主关系，因货款僵持。",
            "旧日同班，两人早年相识。", "夫妻同班，两人常争执走位与景深。",
            "李宁是春山图远山与云雾的画者。", "李宁是画山路与松石的人。",
            "李宁画了山石与路径。", "李宁负责绘出远山和云雾。",
        ):
            with self.subTest(description=description):
                relationship["description"] = description
                self.assertEqual(validate_story_bible_constraints(candidate), [])
                relationship["description"] += "先与李宁合作，又与欧阳明结盟。"
                self.assertIn("description=欧阳明", "\n".join(validate_story_bible_constraints(candidate)))
        relationship["description"] = "二人早年相识。"
        for phrase, unknown in (("与松石一起合作。", "松石"), ("与云雾结盟。", "云雾"),
                                ("画了远山与欧阳明。", "欧阳明"), ("画了远山与云雾合作。", "云雾")):
            relationship["description"] = phrase
            with self.subTest(phrase=phrase):
                self.assertIn("description=" + unknown, "\n".join(validate_story_bible_constraints(candidate)))
        relationship["description"] = "二人早年相识。"
        for target in ("灵山镇", "丰源社", "同事", "林", "阿列克谢·伊万诺夫", "Unknown", "与李宁合作",
                       "东家关系", "松石", "云雾", "景深", "夫妻同班"):
            with self.subTest(target=target):
                relationship["target_name"] = target
                self.assertIn("target_name=" + target, "\n".join(validate_story_bible_constraints(candidate)))

    def test_relationship_description_phrases_are_not_misread_as_names(self) -> None:
        candidate = {
            "characters": [
                {
                    "canonical_name": "林雯",
                    "relationships": [
                        {
                            "target": "林父",
                            "description": "父女，在治疗安排上各有坚持。",
                        },
                        {
                            "target": "周启",
                            "description": "在经办环节上被反复追问，回应谨慎。",
                        },
                        {
                            "target": "陈阿姨",
                            "description": "既依赖其推动，也质疑其公开方式。",
                        },
                        {
                            "target": "觉醒",
                            "description": "在证据与公开方式上产生交集。",
                        },
                    ],
                },
                {"canonical_name": "林父"},
                {"canonical_name": "周启"},
                {"canonical_name": "陈阿姨"},
                {"canonical_name": "觉醒"},
            ]
        }

        self.assertEqual(validate_story_bible_constraints(candidate), [])

    def test_evidence_prohibition_does_not_mask_another_operation(self) -> None:
        candidate = {
            "characters": [{"canonical_name": "沈璃"}],
            "rules": [
                {
                    "constraint": (
                        "调查只能观察、拍摄、扫描或比对证物，"
                        "不得触摸、移动或改变证物状态。"
                    )
                }
            ],
            "timeline": [
                {"event": "陈启限制沈璃接触城主印原件，随后移动城主印。"},
            ],
        }
        brief = {
            "premise": "沈璃调查港口事故。",
            "constraints": ["核心谜底必须由可识别物证支持。"],
        }

        violations = validate_story_bible_constraints(
            candidate,
            brief_context=(brief,),
        )

        self.assertIn("current physical operation", "\n".join(violations))

    def test_grounded_investigation_and_historical_question_are_not_mutations(
        self,
    ) -> None:
        story_bible = {
            "characters": [{"canonical_name": "沈璃"}],
            "rules": [
                {
                    "constraint": (
                        "调查只能观察、拍摄、扫描或比对证物，"
                        "不得触摸、移动或改变证物状态。"
                    )
                }
            ],
        }
        candidate = NovelPlanCandidate(
            central_question=(
                "铜铃暗号、北门封锁令与城主印调换之间是否存在"
                "二十年前的系统性篡改？"
            ),
            story_premise="沈璃在不触碰物证的前提下启动调查。",
        )

        violations = validate_story_arc_constraints(
            candidate,
            story_bible,
        )

        self.assertEqual(violations, [])

    def test_novel_plan_allows_grounded_or_measured_evidence_behavior(
        self,
    ) -> None:
        story_bible = {
            "characters": [{"canonical_name": "沈璃"}],
            "rules": [
                {
                    "constraint": (
                        "调查只能观察、拍摄、扫描和比对物证，"
                        "不得触摸、敲击、移动或改变物证状态。"
                    )
                }
            ],
            "world": {
                "technology_or_magic": [
                    "封存铜铃会在特定潮位自行发出异常频率。"
                ],
            },
        }
        grounded = validate_story_arc_constraints(
            NovelPlanCandidate(
                story_premise="铜铃在特定潮位发出异常频率。"
            ),
            story_bible,
        )
        measured = validate_story_arc_constraints(
            NovelPlanCandidate(
                story_premise=(
                    "沈璃扫描封存铜铃并把既有声纹频率与封锁令时间戳比对。"
                )
            ),
            story_bible,
        )

        self.assertNotIn(
            "candidate establishes unsupported autonomous evidence behavior",
            "\n".join(grounded),
        )
        self.assertNotIn(
            "candidate establishes unsupported autonomous evidence behavior",
            "\n".join(measured),
        )

    def test_novel_plan_allows_abstract_antagonist_evidence_conflicts(self) -> None:
        story_bible = {
            "characters": [{"canonical_name": "沈璃"}],
            "rules": [{"constraint": "禁止对证物进行任何修改。"}],
        }
        for premise in (
            "沈璃作为档案修复师，与城主家族通过篡改证据、销毁档案形成的遮蔽力量对抗。",
            "城主家族的证据篡改网络是调查必须突破的阻力。",
            "沈璃必须面对城主家族对证据的篡改与掩盖。",
            "档案馆规则与城主家族篡改行为的直接冲突构成主线。",
            "封锁令篡改发现成为第一条线索。",
            "铜铃声纹、沉船编号与封锁令篡改证据形成闭环。",
            "沈璃在地下室当面对质篡改证据。",
            "北门封锁令的时间戳篡改。",
            "北门封锁令三次篡改的物证链。",
            "解析北门封锁令篡改时间线。",
            "档案馆副本篡改发现",
            "沈璃通过声纹编码还原录音，发现封锁令篡改。",
        ):
            violations = validate_story_arc_constraints(
                NovelPlanCandidate(story_premise=premise),
                story_bible,
            )
            self.assertNotIn(
                "current modification of immutable evidence",
                "\n".join(violations),
            )

        current_copy_tampering = validate_story_arc_constraints(
            NovelPlanCandidate(
                story_premise="沈璃当场篡改档案馆副本并隐瞒改动。"
            ),
            story_bible,
        )
        self.assertIn(
            "current modification of immutable evidence",
            "\n".join(current_copy_tampering),
        )

        for premise in (
            "沈璃通过篡改证据达到目的。",
            "沈璃通过篡改证据形成新的遮蔽网络。",
        ):
            violations = validate_story_arc_constraints(
                NovelPlanCandidate(story_premise=premise),
                story_bible,
            )
            self.assertIn(
                "current modification of immutable evidence",
                "\n".join(violations),
            )

    async def test_generate_novel_plan_uses_unaccepted_bible_context(self) -> None:
        service, manager = self._service(
            {
                "story_premise": "Candidate Bible premise",
                "core_conflict": "Candidate conflict",
            }
        )
        result = await service.generate(
            self.novel_id,
            PlannerGenerateRequest(
                target="novel_plan",
                instruction="Plan from candidate Bible.",
                use_memory=False,
            ),
            story_bible_candidate={
                "world": {"name": "Candidate World"},
                "characters": [
                    {"canonical_name": "Candidate Hero"}
                ],
                "optional_proposals": [
                    {
                        "proposal_id": "proposal-1",
                        "title": "Unapproved audio clue",
                        "proposal": "Add a hidden recording device and voiceprint analysis.",
                        "requires_author_approval": True,
                    }
                ],
            },
        )
        prompt = manager.calls[0][1].instruction
        self.assertIn("story_bible_candidate", prompt)
        self.assertIn("Candidate World", prompt)
        self.assertIn("character_reference_policy", prompt)
        self.assertIn("canonical_name exactly", prompt)
        self.assertIn("allowed_character_references", prompt)
        self.assertIn("Candidate Hero", prompt)
        self.assertIn("unapproved_optional_proposal_count", prompt)
        self.assertNotIn("hidden recording device", prompt)
        self.assertNotIn("voiceprint analysis", prompt)
        self.assertEqual(
            manager.calls[0][1].metadata[
                "planner_story_bible_context"
            ],
            "candidate",
        )
        self.assertEqual(
            result.metadata["planner_story_bible_context"],
            "candidate",
        )
        self.assertEqual(
            result.source_revisions.project_revision,
            self.project.revision,
        )

    async def test_dense_bible_keeps_all_canonical_names_and_alias_identity_on_retry(self) -> None:
        names = ["阿岚", "祁夜", "印礼官裴照", "边民记忆守护者苏禾", "守桥署副使陆铎", "灰塔记录者闻烬"]
        rules = [
            {"name": f"规则{i}", "description": f"能力{i}必须付出代价。", "exceptions": ["不能因血脉而免除代价。" * 7]}
            for i in range(6)
        ]
        service, manager = self._service(["invalid json", '{"story_premise":"星纹之旅"}'])
        result = await service.generate(
            self.novel_id,
            PlannerGenerateRequest(target="novel_plan", instruction="规划奇幻故事。", use_memory=False),
            story_bible_candidate={
                "world": {"history": "历史" * 5000},
                "characters": [
                    {"canonical_name": name, "aliases": [f"别名{i}"], "history": "经历" * 5000}
                    for i, name in enumerate(names)
                ],
                "timeline": [{"participants": ["别名0", "未登记人物"], "event": "事件" * 5000}],
                "rules": rules,
            },
        )
        self.assertFalse(result.persisted)
        self.assertEqual(len(manager.calls), 2)
        for _, call in manager.calls:
            # Both prompts have a JSON payload followed by explicit reminders.
            payload, _ = json.JSONDecoder().raw_decode(call.instruction.split("\n\n", 1)[1])
            context = payload["authoritative_context"]
            self.assertEqual(context["allowed_character_references"], names)
            self.assertEqual(context["character_aliases"]["别名0"], "阿岚")
            self.assertEqual(context["disallowed_character_references"], ["未登记人物"])
            self.assertEqual(context["story_rule_contracts"], rules)
            self.assertLessEqual(service._json_chars(context), service.CONTEXT_CHAR_BUDGET)
            self.assertNotIn("NOVEL_PLAN_EVIDENCE_CONTRACT", call.instruction)

    async def test_prompt_evidence_contract_uses_author_sources_on_first_and_retry(self) -> None:
        for author_instruction, required in (("规划星纹代价与人物抉择。", False), ("通过物证公平推理。", True)):
            with self.subTest(required=required):
                service, manager = self._service(["invalid json", '{"story_premise":"故事规划"}'])
                await service.generate(
                    self.novel_id,
                    PlannerGenerateRequest(target="novel_plan", instruction="生成的包装任务提到证物。", use_memory=False),
                    source_author_instruction=author_instruction,
                    story_bible_candidate={"characters": [{"canonical_name": "阿岚"}], "metadata": {"evidence_handling": "保全物证"}},
                )
                for _, call in manager.calls:
                    self.assertEqual("NOVEL_PLAN_EVIDENCE_CONTRACT" in call.instruction, required)
                    self.assertEqual("EVIDENCE PRESERVATION CONTRACT" in call.instruction, required)

    def test_reference_contract_overflow_fails_instead_of_dropping_names(self) -> None:
        with self.assertRaisesRegex(PlannerOutputError, "refusing to truncate"):
            PlannerService._fit_context({
                "project": {"title": "Story"},
                "allowed_character_references": [f"人物{i}" for i in range(1000)],
            })

    def test_world_rule_contract_overflow_fails_instead_of_dropping_rules(self) -> None:
        with self.assertRaisesRegex(PlannerOutputError, "refusing to truncate"):
            PlannerService._fit_context({
                "project": {"title": "Story"},
                "story_rule_contracts": [{"constraint": "不可免除代价。" * 1000}],
            })

    def test_novel_plan_rejects_duplicate_alias_character_arcs(self) -> None:
        bible = {"characters": [{"canonical_name": "阿岚", "aliases": ["测绘学徒"]}, {"canonical_name": "祁夜"}]}
        violations = validate_novel_plan_grounding(
            {"character_arcs": [{"character_id": "阿岚", "character_name": "阿岚"}, {"character_id": "测绘学徒", "character_name": "测绘学徒"}]},
            story_bible=bible,
        )
        self.assertTrue(any("duplicate character arcs" in item for item in violations))
        self.assertEqual(validate_novel_plan_grounding(
            {"character_arcs": [{"character_id": "测绘学徒", "character_name": "阿岚"}, {"character_id": "祁夜", "character_name": "祁夜"}]},
            story_bible=bible,
        ), [])

    async def test_invalid_novel_plan_json_is_regenerated_once(self) -> None:
        service, manager = self._service(
            [
                '{"story_premise":"Broken" "core_conflict":"Missing comma"}',
                json.dumps(
                    {
                        "target": "novel_plan",
                        "story_premise": "Recovered premise",
                        "core_conflict": "Recovered conflict",
                    },
                    ensure_ascii=False,
                ),
            ]
        )

        before = self.novel_service.get_novel_plan(self.novel_id)
        result = await service.generate(
            self.novel_id,
            PlannerGenerateRequest(
                target="novel_plan",
                instruction="Generate a complete Novel Plan.",
                use_memory=False,
            ),
        )
        after = self.novel_service.get_novel_plan(self.novel_id)

        self.assertEqual(result.candidate.story_premise, "Recovered premise")
        self.assertFalse(result.persisted)
        self.assertEqual(after.revision, before.revision)
        self.assertEqual(len(manager.calls), 2)
        for _, context in manager.calls:
            self.assertIn("except volume_plans[].major_events", context.instruction)
            self.assertIn("volume covering its target_chapter", context.instruction)
        for target in ("story_arc", "chapter_plan"):
            self.assertNotIn("major_events", PlannerService._list_limit(target))
        self.assertEqual(manager.calls[0][1].response_format, "json_object")
        retry_context = manager.calls[1][1]
        self.assertEqual(retry_context.response_format, "json_object")
        self.assertEqual(retry_context.reasoning_effort, "none")
        self.assertEqual(retry_context.temperature, 0.0)
        self.assertEqual(
            retry_context.max_tokens,
            PlannerService.RETRY_MAX_TOKENS["novel_plan"],
        )
        self.assertEqual(
            retry_context.metadata["planner_generation_attempt"],
            2,
        )
        self.assertTrue(
            retry_context.metadata["planner_structured_output_retry"]
        )
        self.assertIn(
            "Regenerate this candidate from scratch",
            retry_context.instruction,
        )
        self.assertEqual(result.metadata["planner_generation_attempts"], 2)
        self.assertEqual(result.metadata["planner_response_format"], "json_object")
        self.assertTrue(
            result.metadata["planner_structured_output_retried"]
        )
        self.assertIn(
            "not valid JSON",
            result.metadata["planner_first_output_error"],
        )

    async def test_novel_plan_deterministic_failure_gets_one_audited_retry(self) -> None:
        bad = json.dumps({
            "story_premise": "调查旧港口记录。",
            "ending_direction": "林昭遗留的录音带中，背景噪音与档案馆当前的空调频率产生共振现象。",
        }, ensure_ascii=False)
        good = json.dumps({
            "story_premise": "对原件拍摄并与副本比对。",
            "ending_direction": "公开已核实的档案比对结果。",
        }, ensure_ascii=False)
        service, manager = self._service([bad, good])
        before = self.novel_service.get_novel_plan(self.novel_id)
        result = await service.generate(
            self.novel_id,
            PlannerGenerateRequest(
                target="novel_plan", instruction="Plan the full novel.",
                use_memory=False,
            ),
            story_bible_candidate=StoryBibleCandidate(
                world={"name": "港口", "premise": "港口档案调查。"},
                characters=[{"canonical_name": "沈雾"}],
                locations=[{"name": "档案室"}],
                rules=[{"name": "证物保护", "constraint": "禁止对证物进行任何修改。"}],
                themes=["证据"],
            ),
        )
        self.assertEqual(len(manager.calls), 2)
        self.assertFalse(result.persisted)
        self.assertTrue(result.metadata["planner_deterministic_validation_retried"])
        self.assertEqual(result.metadata["planner_generation_attempts"], 2)
        history = result.metadata["planner_generation_history"]
        self.assertEqual(len(history), 2)
        self.assertEqual(
            history[0]["failure_class"],
            "deterministic_candidate_validation_failed",
        )
        self.assertIn("diagnostic_sha256", history[0])
        self.assertIn("rejected_candidate_sha256", history[0])
        self.assertIn("ending_direction", history[0]["rejected_candidate_fields"])
        self.assertNotIn("rejected_candidate", history[0])
        self.assertEqual(history[0]["output_sha256"],
                         hashlib.sha256(bad.encode("utf-8")).hexdigest())
        self.assertEqual(history[1]["output_sha256"],
                         hashlib.sha256(good.encode("utf-8")).hexdigest())
        self.assertNotIn("error", history[1])
        prompt = manager.calls[1][1].instruction
        self.assertIn("repair_fields", prompt)
        self.assertIn("ending_direction", prompt)
        self.assertIn("Delete unsupported concepts", prompt)
        self.assertNotIn("空调频率", prompt)
        self.assertNotIn("产生共振现象", prompt)
        self.assertNotIn("rejected_candidate", history[0])
        self.assertEqual(self.novel_service.get_novel_plan(self.novel_id).revision,
                         before.revision)

    async def test_novel_plan_deterministic_retry_still_fails_closed(self) -> None:
        service, manager = self._service({
            "story_premise": "主角决定销毁关键物证。",
        })
        with self.assertRaisesRegex(PlannerOutputError, "one automatic retry") as raised:
            await service.generate(
                self.novel_id,
                PlannerGenerateRequest(target="novel_plan", instruction="Plan."),
                story_bible_candidate=StoryBibleCandidate(
                    world={"premise": "调查港口记录。"},
                    characters=[{"canonical_name": "沈雾"}],
                    locations=[{"name": "港口档案室"}],
                    rules=[{"name": "证物保护", "constraint": "禁止对证物进行任何修改。"}],
                    themes=["证据"],
                ),
            )
        self.assertEqual(len(manager.calls), 2)
        self.assertEqual(len(raised.exception.rejected_candidates), 2)
        self.assertTrue(all("销毁" in value["story_premise"]
                            for value in raised.exception.rejected_candidates))

    async def test_parse_and_deterministic_failures_share_retry_budget(self) -> None:
        cases = [
            ["not-json", json.dumps({"story_premise": "主角销毁物证。"})],
            [json.dumps({"story_premise": "主角销毁物证。"}), "not-json"],
        ]
        for outputs in cases:
            with self.subTest(outputs=outputs):
                service, manager = self._service(outputs)
                with self.assertRaisesRegex(PlannerOutputError, "one automatic retry") as raised:
                    await service.generate(
                        self.novel_id,
                        PlannerGenerateRequest(target="novel_plan", instruction="Plan."),
                        story_bible_candidate=StoryBibleCandidate(
                            world={"premise": "调查港口记录。"},
                            characters=[{"canonical_name": "沈雾"}],
                            locations=[{"name": "港口档案室"}],
                            rules=[{"name": "证物保护", "constraint": "禁止对证物进行任何修改。"}],
                            themes=["证据"],
                        ),
                    )
                self.assertEqual(len(manager.calls), 2)
                self.assertEqual(len(raised.exception.rejected_candidates), 1)

    async def test_novel_plan_brief_grounding_participates_in_bounded_retry(self) -> None:
        from app.benchmarks.book_briefs import build_fixed_book_brief
        self.novel_service.update_book_brief(
            self.novel_id,
            build_fixed_book_brief("mystery").brief.model_copy(update={
                "expected_project_revision": self.project.revision,
            }),
        )
        service, manager = self._service([
            json.dumps({
                "story_premise": "通过紫外线发现档案隐藏内容。",
                "volume_plans": [{"volume_number": 1, "target_word_count": 80000}],
            }),
            json.dumps({
                "story_premise": "观察并核对现有档案。",
                "volume_plans": [{"volume_number": 1, "target_word_count": 80000}],
            }),
        ])
        result = await service.generate(
            self.novel_id,
            PlannerGenerateRequest(target="novel_plan", instruction="Plan."),
            story_bible_candidate=StoryBibleCandidate(
                world={"name": "港口", "premise": "港口档案调查。"},
                characters=[{"canonical_name": "沈雾"}],
                locations=[{"name": "档案室"}],
                rules=[{"name": "证物保护", "constraint": "维护证据。"}],
                themes=["证据"],
            ),
        )
        self.assertEqual(len(manager.calls), 2)
        self.assertEqual(
            result.metadata["planner_first_output_error"],
            "deterministic candidate validation failed; see append-only Blueprint stage evidence",
        )
        self.assertNotIn("紫外线", manager.calls[1][1].instruction)
        self.assertFalse(result.persisted)

    async def test_novel_plan_word_budget_mismatch_gets_one_bounded_retry(self) -> None:
        project = self.novel_service.get_project(self.novel_id)
        self.novel_service.update_project(
            self.novel_id,
            NovelProjectUpdate(
                expected_revision=project.revision,
                target_word_count=80000,
            ),
        )
        story_bible = StoryBibleCandidate(
            world={"name": "港口", "premise": "调查港口档案。"},
            characters=[{"canonical_name": "沈雾"}],
            locations=[{"name": "档案室"}],
            rules=[{"name": "证物保护", "constraint": "保存物证。"}],
            themes=["证据"],
        )
        low = json.dumps({
            "story_premise": "调查港口事故。",
            "volume_plans": [{"volume_number": 1, "target_word_count": 24000}],
        }, ensure_ascii=False)
        aligned = json.dumps({
            "story_premise": "调查港口事故。",
            "volume_plans": [
                {"volume_number": 1, "target_word_count": 40000},
                {"volume_number": 2, "target_word_count": 40000},
            ],
        }, ensure_ascii=False)
        service, manager = self._service([low, aligned])
        result = await service.generate(
            self.novel_id,
            PlannerGenerateRequest(target="novel_plan", instruction="Plan."),
            story_bible_candidate=story_bible,
        )
        self.assertEqual(len(manager.calls), 2)
        self.assertEqual(sum(v.target_word_count for v in result.candidate.volume_plans), 80000)
        self.assertEqual(
            result.metadata["planner_first_output_error"],
            "deterministic candidate validation failed; see append-only Blueprint stage evidence",
        )
        self.assertIn(
            '"volume_word_budget_repair"',
            manager.calls[1][1].instruction,
        )
        self.assertIn("\"target_word_count\":80000", manager.calls[1][1].instruction)
        self.assertIn(
            '"sum_of_all_volume_plans_target_word_count_must_equal":80000',
            manager.calls[0][1].instruction,
        )
        self.assertIn(
            '"previous_rejected_allocations_total":24000',
            manager.calls[1][1].instruction,
        )
        self.assertIn(
            "whose total equals 80000 exactly",
            manager.calls[1][1].instruction,
        )
        self.assertTrue(result.metadata["planner_deterministic_validation_retried"])

    async def test_truncated_output_uses_strict_retry_settings(self) -> None:
        service, manager = self._service(
            [
                '{"story_premise":"Unfinished',
                json.dumps({"story_premise": "Complete"}),
            ],
            finish_reasons=["length", "stop"],
        )

        result = await service.generate(
            self.novel_id,
            PlannerGenerateRequest(
                target="novel_plan",
                instruction="Generate a plan.",
                use_memory=False,
                max_tokens=4500,
            ),
        )

        self.assertEqual(result.candidate.story_premise, "Complete")
        self.assertEqual(manager.calls[1][1].max_tokens, 5000)
        self.assertIn(
            "truncated before completion",
            manager.calls[1][1].instruction,
        )

    async def test_retry_failure_remains_fail_closed(self) -> None:
        service, manager = self._service(
            ["not-json", '{"story_premise":"still broken"'],
            finish_reasons=["length", "length"],
        )

        with self.assertRaisesRegex(
            PlannerOutputError,
            "first_finish_reason=length, retry_finish_reason=length",
        ):
            await service.generate(
                self.novel_id,
                PlannerGenerateRequest(
                    target="novel_plan",
                    instruction="Generate a plan.",
                    use_memory=False,
                ),
            )

        self.assertEqual(len(manager.calls), 2)

    async def test_planner_context_includes_canonical_entities_once(self) -> None:
        self.novel_service.create_entity(
            self.novel_id,
            NovelEntityCreate(
                entity_id="char_lin_xue",
                canonical_name="林雪",
                aliases=["小雪"],
            ),
        )
        service, manager = self._service(
            {"story_premise": "Canonical plan"}
        )

        result = await service.generate(
            self.novel_id,
            PlannerGenerateRequest(
                target="novel_plan",
                instruction="Use canonical identities.",
                use_memory=False,
            ),
        )

        agent_context = manager.calls[0][1]
        self.assertIn("canonical_entities", agent_context.instruction)
        self.assertIn("char_lin_xue", agent_context.instruction)
        self.assertFalse(agent_context.use_canon)
        self.assertLessEqual(
            result.metadata["planner_context_chars"],
            PlannerService.CONTEXT_CHAR_BUDGET,
        )

    async def test_invalid_canonical_reference_rejects_candidate(self) -> None:
        self.novel_service.create_entity(
            self.novel_id,
            NovelEntityCreate(
                entity_id="char_lin_xue",
                canonical_name="林雪",
            ),
        )
        service, _ = self._service(
            {
                "story_premise": "Invalid reference",
                "character_arcs": [
                    {
                        "character_id": "char_missing",
                        "character_name": "不存在的人物",
                    }
                ],
            }
        )

        with self.assertRaises(PlannerOutputError):
            await service.generate(
                self.novel_id,
                PlannerGenerateRequest(
                    target="novel_plan",
                    instruction="Generate a plan.",
                    use_memory=False,
                ),
            )

    async def test_generate_story_arc_candidate(self) -> None:
        service, _ = self._service(
            {
                "volume_number": 1,
                "arc_number": 2,
                "title": "Archive Trail",
                "objective": "Find the first original record.",
            }
        )
        result = await service.generate(
            self.novel_id,
            PlannerGenerateRequest(
                target="story_arc",
                instruction="Plan the next arc.",
                volume_number=1,
                arc_number=2,
                use_memory=False,
            ),
        )
        self.assertEqual(result.candidate.arc_number, 2)
        self.assertEqual(
            result.source_revisions.novel_plan_revision,
            2,
        )

    async def test_generate_story_arc_from_blueprint_candidates(self) -> None:
        service, manager = self._service(
            {
                "volume_number": 1,
                "arc_number": 2,
                "title": "Candidate Archive Trail",
                "objective": "Advance the unaccepted Blueprint.",
                "target_chapter_start": 9,
                "target_chapter_end": 16,
                "character_progression": [
                    {
                        "character_id": "Candidate Hero",
                        "character_name": "Candidate Hero",
                        "start_state": "Trusts the archive",
                        "change": "Finds a forged record",
                        "end_state": "Questions the archive",
                    }
                ],
            }
        )
        story_candidate = StoryBibleCandidate(
            world={"name": "Candidate World"},
            characters=[
                {
                    "canonical_name": "Candidate Hero",
                    "role": "investigator",
                }
            ],
            locations=[{"name": "Candidate Archive"}],
            rules=[{"name": "Archive rule"}],
            themes=["truth"],
        )
        plan_candidate = NovelPlanCandidate(
            story_premise="Candidate premise",
            core_conflict="Candidate conflict",
            character_arcs=[
                {
                    "character_id": "Candidate Hero",
                    "character_name": "Candidate Hero",
                    "start_state": "Trusts the archive",
                    "end_state": "Publishes the truth",
                }
            ],
        )
        result = await service.generate(
            self.novel_id,
            PlannerGenerateRequest(
                target="story_arc",
                instruction="Plan from Blueprint candidates. 物证只能只读核查。",
                volume_number=1,
                arc_number=2,
                use_memory=False,
            ),
            story_bible_candidate=story_candidate,
            novel_plan_candidate=plan_candidate,
            existing_story_arc_candidates=[],
        )
        prompt = manager.calls[0][1].instruction
        self.assertIn("story_bible_candidate", prompt)
        self.assertIn("novel_plan_candidate", prompt)
        self.assertIn("existing_story_arc_candidates", prompt)
        self.assertIn("Do not invent entity IDs", prompt)
        self.assertIn(
            "The current plot must never make any character, institution, "
            "machine, or plan destroy",
            prompt,
        )
        self.assertEqual(
            result.metadata["planner_story_bible_context"],
            "candidate",
        )
        self.assertEqual(
            result.metadata["planner_novel_plan_context"],
            "candidate",
        )
        self.assertFalse(result.persisted)

    async def test_story_arc_candidate_rejects_active_evidence_destruction(
        self,
    ) -> None:
        service, _ = self._service(
            {
                "volume_number": 1,
                "arc_number": 2,
                "title": "Archive Reckoning",
                "summary": "主角销毁关键物证后公开真相。",
                "opening_state": "证据尚未核验。",
                "closing_state": "真相被公开。",
                "turning_points": [
                    {
                        "turning_point_id": "tp-1",
                        "order": 1,
                        "title": "选择",
                        "description": "主角决定销毁关键物证。",
                        "consequence": "追责线索消失。",
                        "character_ids": [],
                    }
                ],
            }
        )
        story_candidate = StoryBibleCandidate(
            world={"name": "港口"},
            characters=[{"canonical_name": "沈雾"}],
            locations=[{"name": "档案室"}],
            rules=[
                {
                    "name": "证据完整性",
                    "constraint": "禁止对证物进行任何修改。",
                }
            ],
            themes=["真相"],
        )
        with self.assertRaisesRegex(
            PlannerOutputError,
            "current modification of immutable evidence",
        ):
            await service.generate(
                self.novel_id,
                PlannerGenerateRequest(
                    target="story_arc",
                    instruction="Plan the next arc.",
                    volume_number=1,
                    arc_number=2,
                    use_memory=False,
                ),
                story_bible_candidate=story_candidate,
                novel_plan_candidate=NovelPlanCandidate(
                    story_premise="调查旧档案",
                    character_arcs=[
                        {
                            "character_id": "沈雾",
                            "character_name": "沈雾",
                        }
                    ],
                ),
                existing_story_arc_candidates=[],
            )

    async def test_generate_chapter_plan_candidate(self) -> None:
        service, _ = self._service(
            {
                "arc_id": self.arc.arc_id,
                "chapter_number": 2,
                "title": "Isolation",
                "objective": "Increase pressure.",
                "scene_beats": [
                    {
                        "beat_id": "beat-1",
                        "order": 1,
                        "title": "Transfer",
                    }
                ],
            }
        )
        result = await service.generate(
            self.novel_id,
            PlannerGenerateRequest(
                target="chapter_plan",
                instruction="Plan chapter two.",
                arc_id=self.arc.arc_id,
                chapter_number=2,
                use_memory=False,
            ),
        )
        self.assertEqual(result.candidate.chapter_number, 2)
        self.assertEqual(len(result.candidate.scene_beats), 1)

    async def test_compiled_chapter_budget_shares_one_retry_and_never_persists(self) -> None:
        before = self.novel_service.list_chapter_plans(self.novel_id)
        request = PlannerGenerateRequest(
            target="chapter_plan", arc_id=self.arc.arc_id, chapter_number=1, use_memory=False,
            instruction="Plan the chapter.",
        )
        chapter = dict(arc_id=self.arc.arc_id, chapter_number=1, title="新候选")
        absent = json.dumps(chapter)
        mismatch = json.dumps(dict(chapter, target_word_count=3000))
        correct = json.dumps(dict(chapter, target_word_count=4000))
        service, manager = self._service([absent, correct])
        result = await service.generate(self.novel_id, request, fixed_chapter_words=4000)
        self.assertFalse(result.persisted)
        self.assertEqual(result.candidate.target_word_count, 4000)
        history = result.metadata["planner_generation_history"]
        self.assertEqual(len(history), 2)
        self.assertIn("rejected_candidate_sha256", history[0])
        for _, context in manager.calls:
            data = json.loads(context.instruction.split("\n\n", 1)[1])
            self.assertEqual(data["fixed_coordinates"], {
                "arc_id": self.arc.arc_id, "chapter_number": 1, "target_word_count": 4000,
            })
            self.assertIn('"target_word_count":4000', context.instruction.split("\n\n", 1)[0])
            schema = data["candidate_json_schema"]
            self.assertIn("target_word_count", schema["required"])
            self.assertEqual(schema["properties"]["target_word_count"]["const"], 4000)
            self.assertNotIn("default", schema["properties"]["target_word_count"])
        self.assertIn("target_word_count=4000", data["previous_output_error"])
        for blank in ("", "  "):
            padded = json.dumps(dict(chapter, target_word_count=4000, continuity_dependencies=["真实衔接", blank]))
            service, manager = self._service([padded, correct])
            repaired = await service.generate(self.novel_id, request, fixed_chapter_words=4000)
            self.assertEqual(len(manager.calls), 2)
            self.assertIn("blank items", manager.calls[-1][1].instruction)
            retry = json.loads(manager.calls[-1][1].instruction.split("\n\n", 1)[1])
            self.assertEqual(retry["repair_fields"], ["continuity_dependencies"])
            self.assertFalse(repaired.persisted)
            service, manager = self._service([padded, padded])
            with self.assertRaisesRegex(PlannerOutputError, "continuity_dependencies"):
                await service.generate(self.novel_id, request, fixed_chapter_words=4000)
            self.assertEqual(len(manager.calls), 2)
        self.assertEqual(data["repair_fields"], ["target_word_count"])
        for first in (absent, "not json"):
            service, manager = self._service([first, mismatch, correct])
            with self.assertRaisesRegex(PlannerOutputError, "target_word_count=4000"):
                await service.generate(self.novel_id, request, fixed_chapter_words=4000)
            self.assertEqual(len(manager.calls), 2)
        service, manager = self._service([json.dumps(dict(chapter, chapter_number=2)), correct])
        with self.assertRaises(PlannerCoordinateError):
            await service.generate(self.novel_id, request, fixed_chapter_words=4000)
        self.assertEqual(len(manager.calls), 1)
        self.assertEqual(self.novel_service.list_chapter_plans(self.novel_id), before)

    def test_limited_viewpoint_only_binds_one_unambiguous_named_person(self):
        bible = {"characters": [{"canonical_name": "徐风", "aliases": ["小风"]}, {"canonical_name": "阿平"}]}
        brief = {"pov_strategy": "第三人称限知，始终跟随小风。"}
        chapter = {"pov_character_id": "徐风", "pov_character_name": "小风",
                   "scene_beats": [{"character_ids": ["阿平", "小风"]}]}
        self.assertEqual(chapter_viewpoint_violations(brief, bible, chapter), [])
        wrong = dict(chapter, pov_character_name="阿平", scene_beats=[{"character_ids": ["阿平"]}, {}])
        errors = chapter_viewpoint_violations(brief, bible, wrong)
        self.assertEqual(len(errors), 3)
        for index, field in enumerate(("pov_character_name", "scene_beats[0]", "scene_beats[1]")):
            self.assertIn(field, errors[index])
        for policy in ("", "全知", "第三人称限知，跟随阿平和小风。", "第三人称限知，跟随徐风。偶尔切换到阿平。",
                       "第三人称限知，跟随徐风，尾声允许旁白。", "第三人称限知，跟随未登记人物。"):
            with self.subTest(policy=policy):
                self.assertEqual(chapter_viewpoint_violations({"pov_strategy": policy}, bible, wrong), [])
        bible["characters"][1]["aliases"] = ["小风"]
        self.assertEqual(chapter_viewpoint_violations(brief, bible, wrong), [])

    async def test_opening_audience_conflict_retries_once_without_writing_the_plan(self):
        from app.benchmarks.book_briefs import build_fixed_book_brief
        self.novel_service.update_book_brief(
            self.novel_id,
            build_fixed_book_brief("fantasy").brief.model_copy(update={
                "expected_project_revision": self.project.revision,
                "premise": "徐风在幕后做了七年，台下只记得他师父的名字。",
                "pov_strategy": "第三人称限知，跟随徐风。",
            }),
        )
        good = "徐风在幕后，台下只记得师父张禾的名字。旧作署着陈山的名。"
        service, manager = self._service([
            json.dumps(dict(story_premise=text, volume_plans=[dict(volume_number=1, target_word_count=80000)]))
            for text in ("徐风在幕后，台下却只记得师父张禾与老画师陈山的名字。", good)
        ])
        before = self.novel_service.get_novel_plan(self.novel_id)
        result = await service.generate(
            self.novel_id, PlannerGenerateRequest(target="novel_plan", instruction="Plan."),
            story_bible_candidate=StoryBibleCandidate(
                world={"name": "山城", "premise": "剧场演出。"},
                characters=[{"canonical_name": n} for n in ("徐风", "张禾", "陈山")],
                locations=[{"name": "剧场"}], rules=[{"name": "旧例", "constraint": "每晚开门。"}],
                themes=["成长"],
            ),
        )
        self.assertEqual(len(manager.calls), 2)
        for _, context in manager.calls:
            self.assertIn("开篇观众只记得师父的名字", context.instruction)
        self.assertTrue(result.metadata["planner_deterministic_validation_retried"])
        self.assertFalse(result.persisted)
        self.assertEqual(result.candidate.story_premise, good)
        self.assertEqual(self.novel_service.get_novel_plan(self.novel_id).revision, before.revision)

    def test_opening_audience_keeps_exclusive_mentor_in_the_premise_and_first_beat(self):
        brief = dict(pov_strategy="第三人称限知，跟随徐风。", premise="徐风在幕后，观众只记得他师父的名字。")
        bible = {"characters": [{"canonical_name": name} for name in ("徐风", "张禾", "陈山")]}
        line = "徐风在幕后，观众却只记得师父张禾与老画师陈山的名字。"
        def check(text, chapter=None, source=brief):
            candidate = (dict(story_premise=text) if chapter is None else
                         dict(main_plot=[dict(summary=text, target_chapter=chapter)]))
            return validate_novel_plan_grounding(candidate, story_bible=bible, brief_context=({}, source))

        self.assertIn("story_premise", " ".join(check(line)))
        self.assertIn("main_plot[0]", " ".join(check(line.replace("却", ""), 1)))
        self.assertEqual(check(line, 2), [])
        self.assertEqual(check(line.replace("与老画师陈山", "")), [])
        self.assertEqual(check(line.replace("观众", "主顾")), [])
        self.assertEqual(check(line.replace("观众却", "后来观众")), [])
        self.assertEqual(check("观众只记得师父张禾的名字。旧画署着陈山的名。"), [])
        self.assertEqual(check(line, source=dict(brief, premise="徐风和师父一起演出。")), [])
        self.assertEqual(check(line, source=dict(brief, pov_strategy="多人视角")), [])

    def test_opening_public_credit_requires_a_direct_contradiction(self):
        brief = dict(pov_strategy="第三人称限知，跟随徐风。", premise="徐风在幕后，观众只记得他师父的名字。")
        def check(state="做了多年，尚未署名。", event="旧作在港口展出。",
                  result="画上落款只有“徐风”两字，外界只记得徐风。", source=brief):
            story = dict(characters=[dict(canonical_name="徐风", initial_state=state)],
                         timeline=[dict(event=event, consequence=result)])
            return validate_story_bible_constraints(story, brief_context=(source,))
        self.assertIn("开篇署名冲突", " ".join(check()))
        self.assertEqual(check(state="在新戏上尚未署名。"), [])
        self.assertEqual(check(event="结尾的新作在港口展出。"), [])
        self.assertEqual(check(result="画上落款只有“徐风”两字，外界只记得师父。"), [])
        self.assertEqual(check(result="画上落款只有“徐风”两字，外界也只记得徐风的师父。"), [])
        self.assertEqual(check(source=dict(brief, premise="徐风已经成名。")), [])
        self.assertEqual(check(source=dict(brief, pov_strategy="多视角")), [])

    def test_future_mentor_ending_needs_explicit_relationship_and_death(self):
        brief = {"pov_strategy": "第三人称限知，跟随徐风。",
                 "ending_constraint": "交代徐风的去留，师徒今后如何相处。"}
        def check(source=brief, role="叶宁亡夫，木工，已故", relation="陆山是徐风的师父。", extra=()):
            bible = {"characters": [
                {"canonical_name": "徐风", "relationships": [
                    {"target_name": "陆山", "description": relation}, *extra]},
                {"canonical_name": "陆山", "role": role},
                {"canonical_name": "叶宁", "role": "船长"},
            ]}
            return validate_story_bible_constraints(bible, brief_context=(source,))

        self.assertIn("师徒", " ".join(check()))
        self.assertIn("师徒", " ".join(check(role="叶宁的亡夫", relation="陆山是他的师父。")))
        for role in ("叶宁亡夫的旧友", "已故船长的徒弟", "接替已故师父的船长", "木工"):
            self.assertEqual(check(role=role), [])
        for relation in ("陆山是她的师父的旧友。", "陆山是叶宁的师父。", "陆山不是他的师父。"):
            self.assertEqual(check(relation=relation), [])
        for values in ({"ending_constraint": "回忆师徒二人从前如何相处。"},
                       {"ending_constraint": "不必交代师徒今后如何相处。"},
                       {"premise": "亡灵可以和生者相见。"}, {"pov_strategy": "多视角"}):
            self.assertEqual(check({**brief, **values}), [])
        self.assertEqual(check(extra=[{"target_name": "叶宁", "description": "叶宁是他的师父。"}]), [])

    def test_deadline_repeated_after_overnight_requires_the_same_pending_appointment(self):
        def chapter(when="次日清早", last="船行明早来取回单。", closing="船行明早来取回单。"):
            return {"chapter_number": 3, "closing_state": closing,
                    "continuity_dependencies": ["期限为明早来取回单。"],
                    "scene_beats": [{"summary": "入夜，船行掌柜托人传话，掌柜明早亲自来取回单。"},
                                    {"summary": when + "，她打开铺门。"}, {"summary": last}]}
        for when in ("次日清早", "翌日", "过了一夜", "第二天中午"):
            with self.subTest(when=when):
                issue = relative_deadline_issue(chapter(when))
                self.assertIn("scene_beats[0]", issue)
                self.assertIn("scene_beats[2]", issue)
                self.assertIn(issue, validate_chapter_plan_constraints(chapter(when), {}))
        for good in (
            chapter("同夜"), chapter(last="船行改期，船行明早来取回单。"),
            chapter(last="船行未到，船行明早来取回单。"), chapter(last="复述昨晚船行明早来取回单。"),
            chapter(last="药店明早来取回单。"), chapter(last="船行明早来送账簿。"),
            chapter(closing="船行已取回单。"), {**chapter(), "continuity_dependencies": []},
        ):
            with self.subTest(candidate=good):
                self.assertIsNone(relative_deadline_issue(good))

    def test_early_arc_turn_requires_explicit_assignment_and_full_action_sequence(self):
        clause = "她拿着信件走到码头，船夫当场拒绝让她上船，约好明日这个时辰再来。"
        turn = dict(title="第10章：渡船", description=clause)
        arc = dict(target_chapter_start=8, target_chapter_end=10, turning_points=[turn])
        chapter = dict(chapter_number=9, scene_beats=[dict(summary=clause)])
        issue = early_turn_issue(chapter, arc)
        self.assertIn("第10章指定", issue)
        self.assertIn(issue, validate_chapter_plan_constraints(chapter, {}, supporting_context=iter([arc])))
        for title in ("第9章：渡船", "第11章：渡船", "渡船", "提到第10章：渡船"):
            with self.subTest(title=title):
                self.assertIsNone(early_turn_issue(chapter, dict(arc, turning_points=[dict(turn, title=title)])))
        for text in ("她担心如果" + clause, "她回想起旧事，" + clause, clause.split("，", 1)[1]):
            with self.subTest(text=text):
                self.assertIsNone(early_turn_issue(dict(chapter, scene_beats=[dict(summary=text)]), arc))
        arc["turning_points"].append(dict(turn, title="第9章：渡船"))
        self.assertIsNone(early_turn_issue(chapter, arc))

    def test_completed_turn_before_dialogue_is_still_reserved(self):
        actions = "她翻开渡口的旧船册，查出昨日的客船绕道东港，追问掌柜"
        turn = {"title": "第10章：船册", "description": f"夜里起了风；{actions}，只得一句“明天再说”。"}
        arc = dict(target_chapter_start=8, target_chapter_end=10, turning_points=[turn])

        def chapter(text):
            return dict(chapter_number=9, scene_beats=[dict(summary=text)])

        copied = chapter(f"门前下着雨；{actions}，掌柜却答“等船回来”。")
        issue = early_turn_issue(copied, arc)
        self.assertIn(actions, issue)
        self.assertIn(issue, validate_chapter_plan_constraints(copied, {}, supporting_context=[arc]))
        for text in (
            f"她担心如果{actions}，也只得到一句“明天再说”。",
            f"她回想起{actions}，掌柜答“明天再说”。",
            f"她对同伴说“{actions}，我听到的就是这几句”。",
            "她翻开渡口的旧船册，查出昨日的客船绕道东港，追问掌柜“你记得吗”。",
        ):
            with self.subTest(text=text):
                self.assertIsNone(early_turn_issue(chapter(text), arc))
        arc["turning_points"].append(dict(turn, title="第9章：船册"))
        self.assertIsNone(early_turn_issue(copied, arc))

    def test_carry_arc_knowledge_across_absences_and_volumes(self):
        request = PlannerGenerateRequest(target="story_arc", instruction="规划这一弧。", volume_number=2, arc_number=2)

        def arc(volume, number, state, knowledge=None):
            return StoryArcCandidate(
                volume_number=volume, arc_number=number, title="渡口",
                character_progression=[{
                    "character_id": "徐风", "end_state": state,
                    "metadata": {"knowledge_at_arc_end": knowledge, "other": "不要复制任意元数据"},
                }] if state else [],
            )

        arcs = [arc(1, 1, "站在渡口。", "知道是谁叫错了人。"), arc(1, 2, "已经还了旧票。"),
                arc(2, 1, ""), arc(2, 2, "当前候选"), arc(2, 3, "未来候选")]
        reminder = PlannerService._carry_arc_knowledge(request, list(reversed(arcs)))
        self.assertIn("知道是谁叫错了人。", reminder)
        self.assertIn("已经还了旧票。", reminder)
        self.assertIn("徐风", reminder)
        for s in ("站在渡口", "当前候选", "未来候选", "任意元数据"):
            self.assertNotIn(s, reminder)
        changed = PlannerService._carry_arc_knowledge(request, arcs + [arc(1, 3, "已说破", "已告诉同行人")])
        self.assertNotIn("知道是谁叫错了人。", changed)
        self.assertIn("已告诉同行人", changed)
        self.assertEqual(PlannerService._carry_arc_knowledge(request, [arc(1, 1, "风" * 3000)]), "")
        self.assertEqual(PlannerService._carry_arc_knowledge(request, arcs[2:]), "")

    def test_timeline_handoff_matches_only_adjacent_assigned_dialogue(self):
        request = PlannerGenerateRequest(target="chapter_plan", instruction="规划本章。", arc_id="arc-1", chapter_number=8)
        quote = "最后一班船到了，把绳子解开"
        turn = {"turning_point_id": "t9", "title": "第9章：渡客", "order": 1,
                "description": f"船夫高声喊“{quote}”。"}
        arc = StoryArcCandidate(volume_number=1, arc_number=1, title="归乡",
                                target_chapter_start=7, target_chapter_end=10, turning_points=[turn])
        fact = f"当晚风雨大作，码头上人群散去。船夫对她喊“{quote}”。"
        previous = {"order": 4, "event": "她在渡口等一个人。"}
        entry = {"order": 5, "event": "船夫催她上船。", "hidden_truth": fact}
        def reminder(events, number=8):
            req = request.model_copy(update={"chapter_number": number})
            return PlannerService._timeline_handoff(req, arc, {"timeline": events})

        for n in (8, 9):
            with self.subTest(n=n):
                text = reminder([entry, previous], n)
                self.assertIn(previous["event"], text)
                self.assertIn(fact, text)
                self.assertIn("第9章", text)
                self.assertIn("角色已知", text)
        for n in (7, 10):
            self.assertEqual(reminder([previous, entry], n), "")
        for other in (fact.replace("当晚", "后来"), fact.replace("绳子", "缆绳"), fact * 100):
            self.assertEqual(reminder([previous, dict(entry, hidden_truth=other)]), "")
        self.assertEqual(reminder([entry, dict(entry, order=6)]), "")

    def test_timed_dialogue_reaches_both_arcs_and_the_intervening_chapter(self):
        quote = "“最后一班船到了，把绳子解开”"
        previous = "雨夜阿平在渡口等船，船夫系着绳子。"
        beat = f"船夫喊{quote}，阿平上船。"
        facts = f"当晚阿平尚在渡口，船夫向他喊{quote}。"
        events = [{"order": 2, "event": beat, "hidden_truth": facts},
                  {"order": 1, "event": previous}]
        plan = NovelPlanCandidate(main_plot=[
            dict(beat_id="next", order=2, target_chapter=5, summary=beat, title="上船"),
            dict(beat_id="prior", order=1, target_chapter=3, summary=previous, title="等船"),
        ])

        def chapter(n):
            return PlannerGenerateRequest(target="chapter_plan", instruction="规划本章。", arc_id="a", chapter_number=n)

        def arc(n, start, end):
            window = dict(volume_number=1, arc_number=n, target_chapter_start=start, target_chapter_end=end)
            return PlannerGenerateRequest(target="story_arc", volume_number=1, arc_number=n,
                                          instruction=json.dumps({"fixed_allocation": window}))

        def reminder(req, rows=events, source=plan):
            return PlannerService._timeline_handoff(req, None, {"timeline": rows}, source)

        for req in (arc(1, 1, 4), arc(2, 5, 7), chapter(3), chapter(4), chapter(5)):
            with self.subTest(request=req):
                text = reminder(req)
                for value in (facts, previous, "第3章", "第5章", "过渡章", "不得提前写出台词"):
                    self.assertIn(value, text)
        for req in (chapter(2), chapter(6), arc(3, 8, 11),
                    arc(1, 1, 4).model_copy(update={"arc_number": 2}),
                    arc(1, 1, 4).model_copy(update={"instruction": "普通规划"})):
            self.assertEqual(reminder(req), "")
        self.assertEqual(reminder(chapter(4), events + [dict(events[0], order=3)]), "")
        self.assertEqual(reminder(chapter(4), [dict(events[0], hidden_truth="后来渡船开了。"), events[1]]), "")
        repeated = plan.model_copy(deep=True)
        repeated.main_plot[1].summary += quote
        self.assertEqual(reminder(chapter(4), source=repeated), "")

        # Distinguish the on-scene line from its origin and later retelling.
        cast = ["船夫", "阿平", "小花"]
        other = ["阿平", "老马"]
        flashback = dict(order=0, event=f"老马说{quote}。", participants=other)
        rows = [dict(events[0], participants=cast), events[1], flashback]
        retelling = plan.model_copy(deep=True)
        retelling.main_plot[0].character_ids = list(reversed(cast))
        retelling.main_plot.append(retelling.main_plot[0].model_copy(update={
            "beat_id": "later", "order": 3, "target_chapter": 12,
            "summary": f"阿平转述{quote}。", "character_ids": other,
        }))
        self.assertIn(facts, reminder(chapter(4), rows, retelling))
        self.assertEqual(reminder(chapter(12), rows, retelling), "")
        self.assertEqual(reminder(chapter(4), [*rows, dict(flashback, participants=cast)], retelling), "")
        retelling.main_plot[-1].character_ids = cast
        self.assertEqual(reminder(chapter(4), rows, retelling), "")

    def test_reserved_dialogue_needs_same_named_speaker_full_quote_and_future_assignment(self):
        line = "渡口已经封了，最后一班船也不会再来"
        beat = dict(target_chapter=5, summary=f"散场后徐风告诉阿平，{line}。阿平转身走了。")
        plan = dict(main_plot=[beat])
        def chapter(text, names=("徐风", "阿平")):
            return dict(chapter_number=4, scene_beats=[dict(summary=text, character_ids=names)])
        direct = f"戏散后，徐风在台阶前叫住阿平，说“{line}”。"
        for text in (direct, f"徐风说：“{line}”。", f"徐风低声说道“{line}”。"):
            issue = early_plot_dialogue_issue(chapter(text), plan)
            self.assertIn("第5章主线指定给徐风", issue)
            self.assertIn(issue, validate_chapter_plan_constraints(chapter(text), {}, supporting_context=[plan]))
        for item in (
            chapter(direct, ["阿平"]), chapter(f"阿平说“{line}”。"), chapter(f"徐风想起，徐风说“{line}”。"),
            chapter(f"徐风转述“{line}”。"), chapter(f"徐风说“{line[:6]}”。"),
            chapter(f"如果渡船停航，徐风说“{line}”。"), chapter(f"徐风又说“{line}”。"),
            chapter(f"徐风没有说“{line}”。"), chapter(direct.replace("渡口", "码头")),
            dict(chapter(direct), chapter_number=5),
        ):
            with self.subTest(item=item):
                self.assertIsNone(early_plot_dialogue_issue(item, plan))
        for prior in (None, 3, 4):
            source = dict(main_plot=[beat, dict(beat, target_chapter=prior)])
            self.assertIsNone(early_plot_dialogue_issue(chapter(direct), source))
        for text in (f"徐风再次说“{line}”。", f"徐风对往事不满，阿平说“{line}”。"):
            self.assertIsNone(early_plot_dialogue_issue(chapter(direct), dict(main_plot=[dict(beat, summary=text)])))

    def test_daylight_and_night_conflict_requires_same_live_line_and_unambiguous_cast(self):
        line = "“最后一班船到了，把绳子解开”"
        cast = ["船夫", "阿平"]
        event = dict(event=f"船夫对阿平喊{line}。", participants=cast,
                     hidden_truth=f"船夫当晚靠岸，便对阿平喊{line}。")
        bible = dict(timeline=[event, dict(event, participants=["阿平", "小花"])])
        scene = dict(beat_id="b1", title="上岸", order=1, character_ids=cast[::-1],
                     summary=f"渡船靠岸，船夫突然起身喊{line}。")
        chapter = dict(arc_id="a", chapter_number=2, title="靠岸", target_word_count=4000,
                       summary=f"次日午后渡船靠岸，船夫在码头喊出{line}。", scene_beats=[scene])
        issue = dialogue_time_issue(chapter, bible)
        self.assertIn("次日午后", issue)
        self.assertIn("当晚", issue)
        self.assertIn(issue, validate_chapter_plan_constraints(chapter, bible))
        req = PlannerGenerateRequest(target="chapter_plan", instruction="规划。", arc_id="a", chapter_number=2)
        with self.assertRaisesRegex(PlannerOutputError, "当晚") as caught:
            PlannerService._parse_generated_candidate(
                req, json.dumps(chapter), project=None, story_bible=bible, fixed_chapter_words=4000,
            )
        self.assertIn("opening_state", caught.exception.repair_fields)
        self.assertIn("scene_beats", caught.exception.repair_fields)
        for change in ("当晚", "次日", "次日午后至晚上", "清晨出发。入夜后", "次日午后阿平回忆"):
            with self.subTest(change=change):
                other = dict(chapter, summary=chapter["summary"].replace("次日午后", change))
                self.assertIsNone(dialogue_time_issue(other, bible))
        for text in (f"阿平突然喊{line}。", f"船夫想起，船夫喊{line}。", f"船夫再次喊{line}。",
                     scene["summary"].replace("绳子", "缆绳")):
            self.assertIsNone(dialogue_time_issue(dict(chapter, scene_beats=[dict(scene, summary=text)]), bible))
        for fact in (f"船夫当晚听见阿平喊{line}。", f"船夫当晚进城，次日上午喊{line}。",
                     f"船夫当晚打算对阿平喊{line}。", f"船夫当晚没到。阿平喊{line}。"):
            self.assertIsNone(dialogue_time_issue(chapter, dict(timeline=[dict(event, hidden_truth=fact)])))
        self.assertIsNone(dialogue_time_issue(chapter, dict(timeline=[event, event])))
        self.assertIsNone(dialogue_time_issue(chapter, None))

    def test_verbatim_memory_requires_same_pov_and_no_intervening_source(self):
        line = "别忘了去码头领船票"
        end = f"阿平在院门外念了一句“{line}”。徐风走到门前只听到风声。"
        memory = f"徐风看着院门，想起昨夜她念的那句“{line}”。"
        def chapter(n, *texts, pov="徐风"):
            return dict(pov_character_name=pov, chapter_number=n,
                        scene_beats=[{"summary": text} for text in texts])
        first = chapter(3, end)
        current = chapter(4, memory)
        issue = unheard_recollection_issue(current, [first])
        self.assertIn("第3章末场", issue)
        self.assertIn(issue, validate_chapter_plan_constraints(current, {}, prior_chapters=iter([first])))
        for old, new in (
            (chapter(2, end), current), (chapter(3, end, pov="阿平"), current),
            (chapter(3, end.replace("只听到风声", "听到了这句话")), current),
            (chapter(3, end + "阿平又把原话写下递给她。"), current),
            (first, chapter(4, "阿平告诉徐风昨天的话。", memory)),
            (first, chapter(4, memory.replace("船票", "行李"))),
            (first, chapter(4, memory.replace("想起", "没能想起"))),
            (first, chapter(4, memory.replace("想起", "从口型猜出"))),
        ):
            with self.subTest(old=old, new=new):
                self.assertIsNone(unheard_recollection_issue(new, [old]))

    def test_repeated_storage_requires_two_completed_actions_without_a_retrieval(self):
        def chapter(*texts):
            return dict(chapter_number=3, scene_beats=[dict(summary=t) for t in texts])

        first = "她想起昨日那声招呼，把旧票单独收进抽屉，决定先去问人。"
        middle = "师叔避开了话题，也不看旧票。"
        last = "师父催她收起旧票，阿平把旧票收进画案抽屉。"
        current = chapter(first, middle, last)
        issue = repeated_storage_issue(current)
        self.assertIn("第1场", issue)
        self.assertIn("第3场", issue)
        self.assertIn("旧票", issue)
        self.assertIn(issue, validate_chapter_plan_constraints(current, {}))
        self.assertIn("旧票", repeated_storage_issue(chapter(first, "她始终没有取出旧票。", last)))
        self.assertIn("原稿", repeated_storage_issue(chapter("赵师傅将原稿放入木箱。", "他把原稿收进木箱。")))
        for texts in (
            (first, "她从抽屉拿出旧票问师叔。", last),
            (first + "她又将旧票取出。", middle, last),
            (first, "她取出旧票核对。" + last),
            (first, "她拉开抽屉，把里面的票递给师父。", last),
            (first, "另有一张旧票。", last),
            (first, last.replace("把旧票", "把旧票的存根")),
            (first, last.replace("把旧票", "没把旧票")),
            (first, last.replace("把旧票", "打算把旧票")),
            (first, "他说“她把旧票收进抽屉。”"),
            (first, "她回忆自己把旧票收进抽屉。"),
            (first, "她回想起昨天，自己把旧票收进抽屉。"),
            (first, "她用旧票抵住窗缝。", last),
            (first, "她把旧票从抽屉里抽了出来。", last),
            (first, "阿平把旧票收进抽屉时，看见一枚印记。"),
            ("她把一张纸收进抽屉。", "他把一张纸收进抽屉。"),
            ("她把旧票收进东屋抽屉。", "她把旧票收进西屋抽屉。"),
        ):
            with self.subTest(texts=texts):
                self.assertIsNone(repeated_storage_issue(chapter(*texts)))

    def test_first_disclosure_requires_an_identical_message_listener_and_prior_chapter(self):
        prior = {"chapter_number": 3, "closing_state": "散场后，秦川在路上第一次听说那条路已经改为单行道。"}
        current = {"chapter_number": 5, "scene_beats": [
            {"character_ids": ["秦川", "沈雾"], "summary": "秦川在旁听清，第一次知道那条路已经改为单行道。"}
        ]}
        issue = repeated_first_knowledge(current, [prior])
        self.assertIn("第3章", issue)
        self.assertIn(issue, validate_chapter_plan_constraints(current, {}, prior_chapters=iter([prior])))
        for n in (5, 6):
            self.assertIsNone(repeated_first_knowledge(current, [dict(prior, chapter_number=n)]))
        for text in ("沈雾第一次知道那条路已经改为单行道。", "秦川第一次知道那条路为何改为单行道。",
                     "秦川再次听说那条路已经改为单行道。", "秦川回忆，自己第一次知道那条路已经改为单行道。",
                     "秦川第一次得知那条路已经改为单行道后又改回双行道。"):
            current["scene_beats"][0]["summary"] = text
            with self.subTest(text=text):
                self.assertIsNone(repeated_first_knowledge(current, [prior]))

    async def test_compiled_scene_with_only_offstage_cast_shares_one_retry(self):
        before = self.novel_service.list_chapter_plans(self.novel_id)
        arc_id = "blueprint:run-1:c1:v1:a1"
        brief = self.novel_service.get_book_brief(self.novel_id).model_copy(update={
            "pov_strategy": "第三人称限知，跟随徐风。让读者同她一起从人的反应、口述中辨别真相。",
        })
        request = PlannerGenerateRequest(target="chapter_plan", arc_id=arc_id, chapter_number=8,
                                         use_memory=False, instruction="依据候选生成第八章。")
        kwargs = dict(
            source_book_brief=brief, fixed_chapter_words=4000, planned_total_chapters=20,
            story_bible_candidate=StoryBibleCandidate(
                world={"name": "小城"}, themes=["团聚"], locations=[{"name": "车站"}],
                characters=[{"canonical_name": "徐风", "aliases": ["小风"]}, {"canonical_name": "阿平"}],
                rules=[{"name": "末班车"}],
            ),
            novel_plan_candidate=NovelPlanCandidate(story_premise="团聚"),
            story_arc_candidate=StoryArcCandidate(volume_number=1, arc_number=1, title="归乡",
                                                   target_chapter_start=1, target_chapter_end=20),
        )
        candidate = dict(arc_id=arc_id, chapter_number=8, title="归来", target_word_count=4000,
                         opening_state="徐风在等车。", closing_state="徐风见到了阿平。",
                         pov_character_id="徐风", pov_character_name="徐风")
        def output(cast, summary):
            return json.dumps(dict(candidate, scene_beats=[
                {"beat_id": "b", "title": "相逢", "order": 1, "summary": summary, "character_ids": cast},
            ]), ensure_ascii=False)
        bad = output(["阿平"], "阿平在另一座城市候车。")
        good = output(["小风", "阿平"], "小风在车站听阿平说起在别处候车的经历。")
        repeated = output(["徐风"], "徐风第一次得知城里的末班车已经取消。")
        prior = ChapterPlanCandidate(arc_id=arc_id, chapter_number=6, title="停运",
                                     closing_state="徐风第一次听说城里的末班车已经取消。")
        service, manager = self._service([repeated, good])
        fixed = await service.generate(self.novel_id, request, nearby_chapter_plan_candidates=[prior], **kwargs)
        self.assertFalse(fixed.persisted)
        self.assertEqual(len(manager.calls), 2)
        self.assertIn("分场再次写为首次", manager.calls[1][1].instruction)
        action = "徐风拿着车票走到站台，阿平当场拒绝让她上车，约好明日这个时辰再来。"
        scheduled = kwargs["story_arc_candidate"].model_copy(deep=True)
        scheduled = StoryArcCandidate.model_validate({**scheduled.model_dump(), "turning_points": [
            {"turning_point_id": "t9", "title": "第9章：劝返", "description": action, "order": 1},
        ]})
        service, manager = self._service([output(["徐风", "阿平"], action), good])
        fixed = await service.generate(self.novel_id, request, **dict(kwargs, story_arc_candidate=scheduled))
        self.assertFalse(fixed.persisted)
        self.assertEqual(len(manager.calls), 2)
        for _, context in manager.calls:
            self.assertIn("本次只规划第8章", context.instruction)
            self.assertIn('[9,1,"第9章：劝返"]', context.instruction)
        self.assertIn("第9章指定的连续动作", manager.calls[1][1].instruction)
        line = "站台已经封了，最后一班车也不会再来"
        plan = NovelPlanCandidate(story_premise="团聚", main_plot=[
            dict(beat_id="late", order=1, title="停运", target_chapter=9, summary=f"阿平告诉徐风，{line}。")
        ])
        premature = output(["徐风", "阿平"], f"阿平说“{line}”。")
        service, manager = self._service([premature, good])
        fixed = await service.generate(self.novel_id, request, **dict(kwargs, novel_plan_candidate=plan))
        self.assertFalse(fixed.persisted)
        self.assertEqual(len(manager.calls), 2)
        self.assertIn("第9章主线指定给阿平", manager.calls[1][1].instruction)
        service, manager = self._service([premature, premature, good])
        with self.assertRaisesRegex(PlannerOutputError, "第9章主线指定给阿平"):
            await service.generate(self.novel_id, request, **dict(kwargs, novel_plan_candidate=plan))
        self.assertEqual(len(manager.calls), 2)
        shifted = json.dumps(dict(
            candidate, closing_state="阿平明早来取行李。",
            continuity_dependencies=["取件期限为明早来取行李。"],
            scene_beats=[
                {"beat_id": f"s{i}", "title": "委托", "order": i, "summary": text, "character_ids": ["徐风"]}
                for i, text in enumerate(("当夜，阿平明早来取行李。", "次日清晨，阿平明早来取行李。"), 1)
            ],
        ))
        service, manager = self._service([shifted, good])
        corrected = await service.generate(self.novel_id, request, **kwargs)
        self.assertFalse(corrected.persisted)
        self.assertEqual(len(manager.calls), 2)
        self.assertIn("deterministic candidate validation failed", corrected.metadata["planner_first_output_error"])
        self.assertNotIn("明早来取行李", corrected.metadata["planner_first_output_error"])
        self.assertIn("明早来取行李", manager.calls[1][1].instruction)
        self.assertIn("跨夜", manager.calls[1][1].instruction)
        service, manager = self._service([shifted, shifted, good])
        with self.assertRaisesRegex(PlannerOutputError, "跨夜"):
            await service.generate(self.novel_id, request, **kwargs)
        self.assertEqual(len(manager.calls), 2)
        service, manager = self._service([bad, good])
        result = await service.generate(self.novel_id, request, **kwargs)
        self.assertFalse(result.persisted)
        self.assertEqual(len(manager.calls), 2)
        for _, context in manager.calls:
            self.assertIn("作者限定全程跟随徐风", context.instruction)
            self.assertNotIn("误称情节", context.instruction)
            schema = json.JSONDecoder().raw_decode(context.instruction.split("\n\n", 1)[1])[0]["candidate_json_schema"]
            for key in ("opening_state", "closing_state"):
                self.assertIn(key, schema["required"])
                self.assertEqual(schema["properties"][key]["minLength"], 1)
        retry = json.JSONDecoder().raw_decode(manager.calls[1][1].instruction.split("\n\n", 1)[1])[0]
        self.assertIn("scene_beats[0].character_ids", retry["previous_output_error"])
        self.assertIn("scene_beats", retry["repair_fields"])
        self.assertNotIn("target_word_count", retry["repair_fields"])
        self.assertIn("rejected_candidate_sha256", result.metadata["planner_generation_history"][0])
        service, manager = self._service([bad, good])
        mistaken = brief.model_copy(update={"premise": "站台上有人叫错了一个小名，徐风须查明缘由。"})
        revised = await service.generate(self.novel_id, request, **dict(kwargs, source_book_brief=mistaken))
        self.assertFalse(revised.persisted)
        self.assertEqual(len(manager.calls), 2)
        for _, context in manager.calls:
            self.assertIn("小名就在熟人的公开姓名里", context.instruction)
            self.assertIn("仅在作者层登记的姓名不等于人物已经知道", context.instruction)
        service, manager = self._service([bad, bad, good])
        with self.assertRaisesRegex(PlannerOutputError, "限知视角人物徐风"):
            await service.generate(self.novel_id, request, **kwargs)
        self.assertEqual(len(manager.calls), 2)
        for state, reason in ((" ", "Missing closing_state"), ("徐风在等车。 ", "identical")):
            unchanged = json.dumps(dict(json.loads(good), closing_state=state))
            service, manager = self._service([unchanged, good])
            corrected = await service.generate(self.novel_id, request, **kwargs)
            self.assertFalse(corrected.persisted)
            self.assertEqual(len(manager.calls), 2)
            retry = json.JSONDecoder().raw_decode(manager.calls[1][1].instruction.split("\n\n", 1)[1])[0]
            self.assertIn(reason, retry["previous_output_error"])
            self.assertEqual(retry["repair_fields"], ["opening_state", "closing_state", "scene_beats"])
            service, manager = self._service([bad, unchanged, good])
            with self.assertRaisesRegex(PlannerOutputError, reason):
                await service.generate(self.novel_id, request, **kwargs)
            self.assertEqual(len(manager.calls), 2)
        self.assertEqual(self.novel_service.list_chapter_plans(self.novel_id), before)

    async def test_late_book_planning_contract_survives_structured_retry(self) -> None:
        self.novel_service.update_story_arc(
            self.novel_id,
            self.arc.arc_id,
            StoryArcUpdate(
                expected_revision=self.arc.revision,
                target_chapter_start=1,
                target_chapter_end=40,
            ),
        )
        before = self.novel_service.list_chapter_plans(self.novel_id)
        payload = {"arc_id": self.arc.arc_id, "chapter_number": 37,
                   "title": "收束"}
        service, manager = self._service(["not json", json.dumps(payload)])
        result = await service.generate(
            self.novel_id,
            PlannerGenerateRequest(
                target="chapter_plan", arc_id=self.arc.arc_id,
                chapter_number=37, use_memory=False,
                instruction="Plan chapter 37. Introduce a new mystery.",
            ),
        )
        self.assertEqual(len(manager.calls), 2)
        for _, context in manager.calls:
            contract = json.loads(context.instruction.split("\n\n", 1)[1])[
                "foreshadow_planning_contract"
            ]
            self.assertEqual(contract["policy"]["total_chapters"], 40)
            self.assertEqual(contract["policy"]["cutoff_chapter"], 36)
            self.assertFalse(contract["policy"]["new_foreshadow_allowed"])
            self.assertIn("Ordinary new observations", contract["rule"])
            self.assertIn("overrides", contract["rule"])
        self.assertTrue(result.metadata["late_book_foreshadow_policy"]["is_late_book"])
        self.assertFalse(result.persisted)
        self.assertEqual(self.novel_service.list_chapter_plans(self.novel_id), before)

    async def test_blueprint_total_is_used_instead_of_partial_arc_endpoint(self) -> None:
        candidate_arc_id = "blueprint:run-1:c1:v1:a1"
        for chapter, late in ((36, False), (37, True)):
            with self.subTest(chapter=chapter):
                service, manager = self._service({
                    "arc_id": candidate_arc_id, "chapter_number": chapter,
                    "title": f"第{chapter}章",
                })
                result = await service.generate(
                    self.novel_id,
                    PlannerGenerateRequest(
                        target="chapter_plan", arc_id=candidate_arc_id,
                        chapter_number=chapter, use_memory=False,
                        instruction="Plan from an unaccepted full-book compilation.",
                    ),
                    story_bible_candidate=StoryBibleCandidate(
                        world={"name": "归航世界"},
                        characters=[{"canonical_name": "沈雾"}],
                        locations=[{"name": "港口"}],
                        rules=[{"name": "证据规则"}],
                        themes=["真相"],
                    ),
                    novel_plan_candidate=NovelPlanCandidate(story_premise="归航"),
                    story_arc_candidate=StoryArcCandidate(
                        volume_number=1, arc_number=1, title="当前故事弧",
                        target_chapter_start=33, target_chapter_end=38,
                    ),
                    planned_total_chapters=40,
                )
                raw = manager.calls[0][1].instruction.split("\n\n", 1)[1]
                contract = json.JSONDecoder().raw_decode(raw)[0][
                    "foreshadow_planning_contract"
                ]
                self.assertEqual(contract["policy"]["total_chapters"], 40)
                self.assertEqual(contract["policy"]["is_late_book"], late)
                self.assertFalse(result.persisted)

    async def test_chapter_transition_check_uses_immediate_predecessor_on_retry(self):
        arc_id = "blueprint:run-1:c1:v1:a1"
        output = {"arc_id": arc_id, "chapter_number": 18, "title": "汛后"}
        service, manager = self._service(["not json", json.dumps(output)])
        dependency = "第十八日清晨仍差半日才可传声。"
        first_closing = "秋汛前阿平把收据交给掌柜，此后手里只剩一把伞。"
        ledger = {"global_director": {"future_only": []}, "prior_chapter_progress": [
            {"chapter_number": 1, "closing_state": first_closing[:5] + "…" + first_closing[-4:]},
        ]}
        brief = self.novel_service.get_book_brief(self.novel_id).model_copy(update={
            "premise": "码头换班。" * 300 + "足额工钱本来够赎回小铺。",
            "style_guide": {"continuity": "工坊照约一次付清工钱。", "ending": "典期在秋汛后届满。"},
            "pov_strategy": "始终跟随主角。", "additional_requirements": ["不提前交割。"],
        })
        prior = ChapterPlanCandidate(
            arc_id=arc_id, chapter_number=17, title="秋汛",
            closing_state="架上有两支筒。", continuity_dependencies=[dependency],
            scene_beats=[{"beat_id": "scene-1", "order": 1, "title": "核账", "summary": "余款只付了一半。"}],
        )
        result = await service.generate(
            self.novel_id,
            PlannerGenerateRequest(target="chapter_plan", arc_id=arc_id, chapter_number=18,
                                   use_memory=False, instruction=json.dumps(ledger, ensure_ascii=False)),
            prior_chapter_closings={1: first_closing},
            story_bible_candidate=StoryBibleCandidate(
                world={"name": "城镇"}, themes=["归乡"], characters=[{"canonical_name": "阿平"}],
                locations=[{"name": "小铺"}], rules=[{"name": "按时交接"}],
            ),
            novel_plan_candidate=NovelPlanCandidate(story_premise="归乡", main_plot=[
                {"order": 1, "beat_id": "final", "title": "尾款", "target_chapter": 20,
                 "summary": "阿平取回收据，结清尾款。"},
            ]),
            source_book_brief=brief,
            story_arc_candidate=StoryArcCandidate(volume_number=1, arc_number=1, title="归乡",
                                                   target_chapter_start=1, target_chapter_end=20),
            nearby_chapter_plan_candidates=[
                prior, prior.model_copy(update={"chapter_number": 19, "closing_state": "未来不得带入。"}),
                prior.model_copy(update={"chapter_number": 16, "closing_state": "较早的状态。"}),
            ], planned_total_chapters=20,
        )
        self.assertFalse(result.persisted)
        self.assertEqual(len(manager.calls), 2)
        for _, context in manager.calls:
            self.assertNotIn("未来不得带入", context.instruction)
            self.assertIn(first_closing, context.instruction)
            self.assertIn('[20,"阿平取回收据，结清尾款。"]', context.instruction)
            self.assertIn("前情分场原文补充", context.instruction)
            self.assertIn("谁实际出钱", context.instruction)
            self.assertIn("余款只付了一半。", context.instruction)
            self.assertIn("同一笔钱余额为零", context.instruction)
            self.assertIn("不得临时添同类物件", context.instruction)
            self.assertIn("不要误称前日", context.instruction)
            self.assertIn("分章不等于换日", context.instruction)
            self.assertIn("前章在场内停笔，后章从同一时刻接续", context.instruction)
            for field in [brief.premise, *brief.style_guide.values(), brief.pov_strategy, *brief.additional_requirements]:
                self.assertIn(field, context.instruction)
            tail = context.instruction.split("前一章候选的结束条件：")[-1]
            self.assertIn(dependency, tail)
            self.assertIn("架上有两支筒", tail)
            self.assertNotIn("较早的状态。", tail)
            self.assertIn("同一时刻", tail)
            self.assertIn("第 N+D 日午后到达", tail)
            self.assertEqual(context.metadata["planner_prompt_chars"], len(context.instruction))

    async def test_arc_reminder_marks_unassigned_chapters_on_initial_and_retry_prompts(self):
        coords = dict(volume_number=1, arc_number=2)
        window = dict(**coords, target_chapter_start=5, target_chapter_end=7)
        beats = [dict(target_chapter=n, title=t) for n, t in [(5, "抵达"), (5, "卸货"), (6, "碰壁")]]
        after = [dict(target_chapter=8, title="查账", summary="掌柜向来客打听旧账的下落。")]
        director = dict(plot_milestones=beats, future_only=after)
        job = {"fixed_allocation": window, "global_director": director}
        unsent = PlannerGenerateRequest(target="story_arc", **coords, instruction=json.dumps(job))
        self.assertEqual(PlannerService._arc_schedule_reminder(unsent), "")
        job["retry_feedback"] = "Story Arc candidate violates deterministic planning constraints: 本弧止于第7章，转折《查账》逐字提前执行了第8章的节拍 b。"
        request = PlannerGenerateRequest(target="story_arc", **coords, use_memory=False, instruction=json.dumps(job))
        service, manager = self._service(
            ["{", json.dumps({**window, "title": "卸货"})], finish_reasons=["length", "stop"],
        )
        result = await service.generate(
            self.novel_id, request, source_book_brief=self.novel_service.get_book_brief(self.novel_id),
            story_bible_candidate=StoryBibleCandidate(
                world={"name": "码头"}, themes=["归乡"], characters=[{"canonical_name": "阿平", "role": "学徒"}],
                locations=[{"name": "渡口"}], rules=[{"name": "按时交接"}],
            ),
            novel_plan_candidate=NovelPlanCandidate(story_premise="归航"),
        )
        self.assertFalse(result.persisted)
        self.assertEqual(len(manager.calls), 2)
        for _, context in manager.calls:
            self.assertIn("第8章才允许开始的动作是「掌柜向来客打听旧账的下落。」", context.instruction)
            self.assertIn("第5章《抵达》、《卸货》\n第6章《碰壁》\n第7章 承接。", context.instruction)
        for invalid in ("ordinary prose", "[]", "{}", json.dumps(dict(job, fixed_allocation=dict(window, arc_number=3))),
                        json.dumps(dict(job, fixed_allocation=dict(window, target_chapter_end=1000000)))):
            self.assertEqual(service._arc_schedule_reminder(request.model_copy(update={"instruction": invalid})), "")
        for future in ([], [{}], [dict(after[0], target_chapter=11)], [dict(after[0], summary="长" * 900)]):
            bad = dict(job, global_director=dict(director, future_only=future))
            self.assertEqual(service._arc_schedule_reminder(request.model_copy(update={"instruction": json.dumps(bad)})), "")
        for extra in ([dict(target_chapter=8, title="未来")], [dict(target_chapter=6, title="超长" * 800)],
                      [dict(target_chapter=7, title="已排满")], [None]):
            bad = dict(job, global_director=dict(director, plot_milestones=beats + extra))
            self.assertEqual(service._arc_schedule_reminder(request.model_copy(update={"instruction": json.dumps(bad)})), "")

    def test_future_reminder_only_supplies_whole_missing_later_beats(self):
        service, _ = self._service({})
        beats = [
            {"beat_id": f"m{i}", "order": i, "target_chapter": i, "title": "赴约", "summary": text}
            for i, text in enumerate(("前事", "开场", "次日", "约定" * 1400, "到了约好的地方。"), 1)
        ]
        plan = NovelPlanCandidate(main_plot=beats)
        batch = {"global_director": {"future_only": [beats[2], {"beat_id": "m5", "target_chapter": 5}]},
                 "arc_boundary": {"end_chapter": 2}}
        for coords in (dict(target="story_arc", volume_number=1, arc_number=1),
                       dict(target="chapter_plan", chapter_number=2, arc_id="a")):
            request = PlannerGenerateRequest(**coords, instruction=json.dumps(batch, ensure_ascii=False))
            reminder = service._reserved_plot_reminder(request, plan)
            self.assertEqual(json.loads(reminder.splitlines()[-1]), [[5, "到了约好的地方。"]])
            self.assertLessEqual(len(reminder.splitlines()[-1]), 2400)
            for text in ("ordinary request", "[]", "{}", '{"global_director":{}}'):
                self.assertEqual(service._reserved_plot_reminder(request.model_copy(update={"instruction": text}), plan), "")

    def test_state_reminder_restores_only_matching_prior_closings_as_whole_quotes(self):
        service, _ = self._service({})
        originals = {1: "交还竹篮，他只留下了一张借据。", 2: "两个省略号……也应保留。",
                     3: "不变", 4: "另一份候选的文字", 5: "过长" * 1700,
                     6: "当前章错误引入", 7: "下章尚未发生"}
        entries = [{"chapter_number": n, "closing_state": value[:3] + "…" + value[-2:]}
                   for n, value in originals.items()]
        entries[2]["closing_state"] = originals[3]
        entries[3]["closing_state"] = "不相干…前情"
        request = PlannerGenerateRequest(
            target="chapter_plan", arc_id="arc", chapter_number=6,
            instruction=json.dumps({"prior_chapter_progress": entries}, ensure_ascii=False),
        )
        reminder = service._prior_state_reminder(request, originals)
        text = reminder.splitlines()[-1]
        self.assertLessEqual(len(text), 3200)
        self.assertEqual(json.loads(text), [[1, originals[1]], [2, originals[2]]])
        self.assertEqual(service._prior_state_reminder(request, {4: originals[4]}), "")
        self.assertEqual(service._prior_state_reminder(request, None), "")

    def test_commitments_use_complete_prior_scene_groups_in_order(self):
        service, _ = self._service({})
        recorded = '她说“欠的钱先还一半”。'
        request = PlannerGenerateRequest(
            target="chapter_plan", arc_id="arc", chapter_number=14,
            instruction=json.dumps({"earlier": recorded}, ensure_ascii=False),
        )
        def chapter(n, *scenes):
            return {"chapter_number": n, "scene_beats": [
                {"order": i, "summary": text} for i, text in enumerate(scenes, 1)
            ]}
        self.assertEqual(service._commitment_reminder(request, [chapter(1, recorded)]), "")
        prior = service._commitment_reminder(request, [chapter(7, "她把整笔工钱交出去。", "又数了余钱。")])
        self.assertIn("她把整笔工钱交出去。", prior)
        self.assertIn("又数了余钱。", prior)
        reminder = service._commitment_reminder(request, [
            chapter(14, "本章欠款"), chapter(15, "未来才会还清。"),
            chapter(10, "她隔着门说自己没认。"), chapter(8, "坏货的钱赔不起。", "她后来改口认下了。"),
            chapter(3, "不再承诺。", "欠下的货款" * 400), chapter(1, recorded),
            chapter(6, "船已经靠岸。"),
        ])
        encoded = reminder.splitlines()[-1]
        self.assertLessEqual(len(encoded), 1600)
        self.assertEqual(json.loads(encoded), [
            [8, [[1, "坏货的钱赔不起。"], [2, "她后来改口认下了。"]]], [10, [[1, "她隔着门说自己没认。"]]],
        ])

    def test_withdrawal_preserves_total_across_savings_and_funding_gap(self):
        def check(note):
            return validate_chapter_plan_constraints(
                {"chapter_number": 15, "continuity_dependencies": [note]}, {},
            )

        entry = ("资金账：从自己攒的八千四里抽出六百二，凑成八百装进信封，一分未交出；"
                 "租铺钱剩七千七百八，缺口由三千六变四千二，铺子仍未租。")
        errors = check(entry)
        self.assertEqual(len(errors), 1)
        for value in ("continuity_dependencies[0]", "3600", "620", "4200", "4220"):
            self.assertIn(value, errors[0])
        explicit = "她从8400元中取出620元，存款剩7780元，缺口从3600元变成4200元。"
        self.assertEqual(len(check(explicit)), 1)
        zero = "他从两千零八元里抽出一百零八元，存款剩一千九，缺口从九十二变成一百九。"
        self.assertIn("200", check(zero)[0])
        for note in (
            entry.replace("变四千二", "变四千二百二十"), explicit.replace("4200", "4220"),
            zero.replace("变成一百九", "变成二百"),
            entry.replace("变四千二", "变约四千二"),
            entry.replace("变四千二", "变四千二左右"),
            entry.replace("三千六", "三千多"),
            entry.replace("未交出", "未交出，又取出二十"),
            entry.replace("未交出", "未交出，房东降租二十"),
            entry.replace("七千七百八", "六千"),  # Insufficient evidence for an unchanged target.
            entry.replace("六百二", "六百百"), entry.replace("六百二", "六百二十多"),
            entry.replace("八千四", "几千块"), entry.replace("八千四", "八千四角"),
            "她手里还剩七千七百八，缺口由三千六变四千二。",
        ):
            with self.subTest(note=note):
                self.assertEqual(check(note), [])

    def test_distinct_advance_sources_cannot_be_repaid_as_one_persons_advance(self):
        bible = {"characters": [{"canonical_name": "周小南"}, {"canonical_name": "罗芳"}]}
        def check(scene, *notes, cast=bible):
            return validate_chapter_plan_constraints({
                "chapter_number": 7, "scene_beats": [{"summary": scene}],
                "continuity_dependencies": list(notes),
            }, cast)

        scene = "小南把钱塞给罗芳，说是还她垫的车票和药费。"
        notes = "账目：住院药费出自小南积蓄；车票钱出自罗芳自己的钱。"
        errors = check(scene, notes)
        self.assertEqual(len(errors), 1)
        for fragment in ("scene_beats[0]", "车票", "药费", "罗芳", "小南"):
            self.assertIn(fragment, errors[0])
        self.assertTrue(check("小南把钱递给罗芳，要还她垫付的药费与车票。",
                              "药费出自周小南积蓄。", "车票出自罗芳自己的工资。"))
        for alt, ledger in (
            (scene, "车票钱出自罗芳自己的钱。"),
            (scene, notes.replace("小南", "罗芳")),
            (scene, notes.replace("住院药费", "住院押金")),
            (scene, notes.replace("住院药费出自", "住院药费可能出自")),
            (scene, notes.replace("小南积蓄", "两人共同积蓄")),
            (scene, notes + "交通车票钱出自周小南积蓄。"),
            ("小南说要还她垫的车票，药费由自己另付。", notes),
            ("小南误以为要还她垫的车票和药费，后来才得知真相。", notes),
            ("小南把钱交给罗芳，说不用还她垫的车票和药费。", notes),
            ("小南把信交给罗芳。她问了母亲才打算还她垫的车票和药费。", notes),
            ("小南托人转交，说是还她垫的车票和药费。", notes),
        ):
            with self.subTest(scene=alt, ledger=ledger):
                self.assertEqual(check(alt, ledger), [])
        self.assertEqual(check(scene, notes, cast={
            "characters": bible["characters"] + [{"canonical_name": "孙小南"}],
        }), [])

    def test_advance_and_reimbursement_sources_survive_compacted_chapter_history(self):
        service, _ = self._service({})
        request = PlannerGenerateRequest(target="chapter_plan", arc_id="arc", chapter_number=12, instruction="核对账目")
        def chapter(n, *scenes):
            return {"chapter_number": n, "scene_beats": [
                {"order": i, "summary": text} for i, text in enumerate(scenes, 1)
            ]}

        paid = "她挪去买菜的料，垫完还不够，又添了自己剩下的一点。"
        deduction = "母亲从自己的钱里封了个红包，说从她那份工钱里扣。"
        remaining = "摊主说暂不收这笔垫款。"
        history = [
            chapter(5, paid), chapter(6, deduction), chapter(7, remaining),
            chapter(8, "她给椅子垫上布，喝水垫肚子。"),
            chapter(10, "答应" + "很久以前的事" * 255),
            chapter(12, "父亲已付清全部料钱。"),
        ]
        reminder = service._commitment_reminder(request, history)
        encoded = reminder.splitlines()[-1]
        self.assertLessEqual(len(encoded), 1600)
        self.assertEqual(json.loads(encoded), [
            [5, [[1, paid]]], [6, [[1, deduction]]], [7, [[1, remaining]]],
        ])
        in_full = request.model_copy(update={"instruction": json.dumps([paid, deduction], ensure_ascii=False)})
        self.assertEqual(service._commitment_reminder(in_full, history[:2]), "")

    async def test_arc_author_source_cannot_mix_books_or_revisions(self):
        brief = self.novel_service.get_book_brief(self.novel_id)
        project = self.novel_service.get_project(self.novel_id)
        service, _ = self._service({})
        for fields in ({"novel_id": "another"}, {"project_revision": project.revision + 1}):
            with self.subTest(fields=fields), self.assertRaises(PlannerSourceStaleError):
                service._brief_reminder(brief.model_copy(update=fields), project)
        with self.assertRaisesRegex(ValueError, "complete planning source"):
            service._brief_reminder(brief.model_copy(update={"style_guide": {"world": "规则" * 9000}}), project)

    async def test_compact_blueprint_context_keeps_nearest_predecessors(self) -> None:
        service, _ = self._service({})
        arc_id = "blueprint:run-1:c1:v1:a1"
        nearby = [
            ChapterPlanCandidate(
                arc_id=arc_id, chapter_number=n, title=f"第{n}章",
                opening_state="开场" * 400, closing_state=f"第{n}章末" + "交接" * 400,
                objective="目标" * 400, summary="摘要" * 400,
            )
            for n in range(21, 7, -1)
        ]
        _, _, _, _, ctx = service._build_context(
            self.novel_id,
            PlannerGenerateRequest(target="chapter_plan", instruction="按章推进",
                                   arc_id=arc_id, chapter_number=20),
            story_bible_candidate=StoryBibleCandidate(
                world={"name": "城镇"}, themes=["归乡"],
                characters=[{"canonical_name": "阿平", "role": "学徒"}],
                locations=[{"name": "小铺"}], rules=[{"name": "按时交接"}],
            ),
            novel_plan_candidate=NovelPlanCandidate(story_premise="归乡"),
            story_arc_candidate=StoryArcCandidate(volume_number=1, arc_number=1, title="归乡",
                                                   target_chapter_start=1, target_chapter_end=20),
            nearby_chapter_plan_candidates=nearby,
        )
        self.assertLessEqual(service._json_chars(ctx), service.CONTEXT_CHAR_BUDGET)
        for key in ("prior_chapter_transitions", "nearby_chapter_plan_candidates"):
            numbers = [entry["chapter_number"] for entry in ctx[key]]
            self.assertEqual(numbers, list(range(20 - len(numbers), 20)))
            self.assertGreaterEqual(len(numbers), 2)
        self.assertEqual(nearby[0].chapter_number, 21)

    async def test_generate_chapter_from_blueprint_candidates(self) -> None:
        candidate_arc_id = "blueprint:run-1:c1:v1:a1"
        service, manager = self._service(
            {
                "arc_id": candidate_arc_id,
                "chapter_number": 2,
                "title": "Candidate Chapter",
                "opening_state": "The clue is unverified.",
                "closing_state": "The clue is verified at a cost.",
                "target_word_count": 3000,
                "scene_beats": [
                    {
                        "beat_id": "scene-1",
                        "order": 1,
                        "title": "Enter archive",
                        "character_ids": ["Candidate Hero"],
                        "location_id": "Candidate Archive",
                    },
                    {
                        "beat_id": "scene-2",
                        "order": 2,
                        "title": "Find forgery",
                        "character_ids": ["Candidate Hero"],
                        "location_id": "Candidate Archive",
                    },
                ],
            }
        )
        story_candidate = StoryBibleCandidate(
            world={"name": "Candidate World"},
            characters=[
                {
                    "canonical_name": "Candidate Hero",
                    "role": "investigator",
                }
            ],
            locations=[
                {
                    "name": "Candidate Archive",
                    "description": "A sealed archive.",
                }
            ],
            rules=[{"name": "Archive rule"}],
            themes=["truth"],
        )
        plan_candidate = NovelPlanCandidate(
            story_premise="Candidate premise",
            character_arcs=[
                {
                    "character_id": "Candidate Hero",
                    "character_name": "Candidate Hero",
                }
            ],
        )
        arc_candidate = StoryArcCandidate(
            volume_number=1,
            arc_number=1,
            title="Candidate Arc",
            target_chapter_start=1,
            target_chapter_end=8,
        )
        result = await service.generate(
            self.novel_id,
            PlannerGenerateRequest(
                target="chapter_plan",
                instruction="Plan from Blueprint candidates.",
                arc_id=candidate_arc_id,
                chapter_number=2,
                use_memory=False,
            ),
            story_bible_candidate=story_candidate,
            novel_plan_candidate=plan_candidate,
            story_arc_candidate=arc_candidate,
            nearby_chapter_plan_candidates=[],
        )
        prompt = manager.calls[0][1].instruction
        self.assertIn("selected_story_arc_candidate", prompt)
        self.assertIn("nearby_chapter_plan_candidates", prompt)
        self.assertIn("Preserve fixed arc_id", prompt)
        self.assertIn("ALLOWED CHARACTER VALUES", prompt)
        self.assertIn("Candidate Hero", prompt)
        self.assertIn("ALLOWED LOCATION VALUES", prompt)
        self.assertIn("Candidate Archive", prompt)
        self.assertEqual(
            result.metadata["planner_story_arc_context"],
            "candidate",
        )
        self.assertEqual(result.candidate.arc_id, candidate_arc_id)
        self.assertFalse(result.persisted)

    async def test_chapter_candidate_distinguishes_history_from_active_mutation(
        self,
    ) -> None:
        service, _ = self._service(
            {
                "arc_id": "blueprint:run-1:c1:v1:a1",
                "chapter_number": 1,
                "title": "封存档案",
                "summary": "主角用棉签擦拭封锁令刻字，试图让隐藏字迹显现。",
                "opening_state": "线索未核实。",
                "closing_state": "线索受到破坏。",
                "scene_beats": [
                    {"beat_id": "scene-1", "order": 1, "title": "进入"},
                    {"beat_id": "scene-2", "order": 2, "title": "取证"},
                ],
            }
        )
        story_candidate = StoryBibleCandidate(
            world={"name": "港口"},
            characters=[{"canonical_name": "沈雾"}],
            locations=[{"name": "档案室"}],
            rules=[
                {
                    "name": "档案完整性法则",
                    "constraint": "禁止对证物进行任何修改。",
                },
            ],
            themes=["真相"],
        )
        with self.assertRaisesRegex(
            PlannerOutputError,
            "current modification of immutable evidence",
        ) as raised:
            await service.generate(
                self.novel_id,
                PlannerGenerateRequest(
                    target="chapter_plan",
                    instruction="Plan chapter one.",
                    arc_id="blueprint:run-1:c1:v1:a1",
                    chapter_number=1,
                    use_memory=False,
                ),
                story_bible_candidate=story_candidate,
                novel_plan_candidate=NovelPlanCandidate(
                    story_premise="调查旧档案",
                ),
                story_arc_candidate=StoryArcCandidate(
                    volume_number=1,
                    arc_number=1,
                    title="档案调查",
                ),
                nearby_chapter_plan_candidates=[],
            )
        self.assertEqual(len(raised.exception.rejected_candidates), 1)
        self.assertIn(
            "擦拭封锁令刻字",
            raised.exception.rejected_candidates[0]["summary"],
        )

    async def test_chapter_candidate_allows_observing_preexisting_tampering(
        self,
    ) -> None:
        service, _ = self._service(
            {
                "arc_id": "blueprint:run-1:c1:v1:a1",
                "chapter_number": 1,
                "title": "封存档案",
                "summary": "主角发现封锁令刻字上已经存在被篡改的痕迹。",
                "opening_state": "线索未核实。",
                "closing_state": "确认记录存在历史疑点。",
                "scene_beats": [
                    {"beat_id": "scene-1", "order": 1, "title": "进入"},
                    {"beat_id": "scene-2", "order": 2, "title": "记录"},
                ],
            }
        )
        story_candidate = StoryBibleCandidate(
            world={"name": "港口"},
            characters=[{"canonical_name": "沈雾"}],
            locations=[{"name": "档案室"}],
            rules=[
                {
                    "name": "档案完整性法则",
                    "constraint": "禁止对证物进行任何修改。",
                },
            ],
            themes=["真相"],
        )
        result = await service.generate(
            self.novel_id,
            PlannerGenerateRequest(
                target="chapter_plan",
                instruction="Plan chapter one.",
                arc_id="blueprint:run-1:c1:v1:a1",
                chapter_number=1,
                use_memory=False,
            ),
            story_bible_candidate=story_candidate,
            novel_plan_candidate=NovelPlanCandidate(story_premise="调查旧档案"),
            story_arc_candidate=StoryArcCandidate(
                volume_number=1,
                arc_number=1,
                title="档案调查",
            ),
            nearby_chapter_plan_candidates=[],
        )
        self.assertIsInstance(result.candidate, ChapterPlanCandidate)

    async def test_chapter_candidate_rejects_ungrounded_body_and_mechanism(
        self,
    ) -> None:
        service, _ = self._service(
            {
                "arc_id": "blueprint:run-1:c1:v1:a1",
                "chapter_number": 1,
                "title": "现场",
                "summary": "陈海生的遗体旁出现晶体溶液，机械装置开始运转。",
                "opening_state": "调查刚开始。",
                "closing_state": "现场出现新线索。",
                "scene_beats": [
                    {"beat_id": "scene-1", "order": 1, "title": "勘查"},
                    {"beat_id": "scene-2", "order": 2, "title": "离开"},
                ],
            }
        )
        story_candidate = StoryBibleCandidate(
            world={"name": "港口"},
            characters=[{"canonical_name": "沈雾"}],
            locations=[{"name": "档案室"}],
            rules=[{"name": "档案完整性法则", "constraint": "不得修改证物。"}],
            themes=["真相"],
        )
        with self.assertRaisesRegex(
            PlannerOutputError,
            "ungrounded named body|unsupported mechanism",
        ):
            await service.generate(
                self.novel_id,
                PlannerGenerateRequest(
                    target="chapter_plan",
                    instruction="Plan chapter one.",
                    arc_id="blueprint:run-1:c1:v1:a1",
                    chapter_number=1,
                    use_memory=False,
                ),
                story_bible_candidate=story_candidate,
                novel_plan_candidate=NovelPlanCandidate(story_premise="调查"),
                story_arc_candidate=StoryArcCandidate(
                    volume_number=1,
                    arc_number=1,
                    title="调查",
                ),
                nearby_chapter_plan_candidates=[],
            )

    def test_location_shorthand_is_canonicalized_only_when_unambiguous(self) -> None:
        candidate = ChapterPlanCandidate(
            arc_id="arc-1",
            chapter_number=1,
            title="取证",
            scene_beats=[
                {
                    "beat_id": "scene-1",
                    "order": 1,
                    "title": "进入",
                    "location_id": "档案馆",
                }
            ],
        )
        story_bible = StoryBibleCandidate(
            world={"name": "港城"},
            characters=[{"canonical_name": "沈璃"}],
            locations=[{"name": "档案馆防潮层"}],
            rules=[{"name": "证据规则"}],
            themes=["真相"],
        )
        canonical = PlannerService._canonicalize_candidate_locations(
            candidate,
            story_bible,
        )
        self.assertEqual(
            canonical.scene_beats[0].location_id,
            "档案馆防潮层",
        )

    async def test_source_revisions_are_captured(self) -> None:
        service, _ = self._service(
            {
                "arc_id": self.arc.arc_id,
                "chapter_number": 2,
                "title": "Isolation",
            }
        )
        result = await service.generate(
            self.novel_id,
            PlannerGenerateRequest(
                target="chapter_plan",
                instruction="Plan chapter two.",
                arc_id=self.arc.arc_id,
                chapter_number=2,
                use_memory=False,
            ),
        )
        revisions = result.source_revisions
        self.assertEqual(revisions.project_revision, 1)
        self.assertEqual(revisions.story_bible_revision, 1)
        self.assertEqual(revisions.novel_plan_revision, 2)
        self.assertEqual(revisions.story_arc_revision, 1)

    async def test_generation_does_not_persist_candidate(self) -> None:
        before_plan = self.novel_service.get_novel_plan(
            self.novel_id
        )
        before_arcs = self.novel_service.list_story_arcs(
            self.novel_id
        )
        before_chapters = self.novel_service.list_chapter_plans(
            self.novel_id
        )

        service, _ = self._service(
            {
                "story_premise": "Candidate only",
            }
        )
        await service.generate(
            self.novel_id,
            PlannerGenerateRequest(
                target="novel_plan",
                instruction="Generate a candidate only.",
                use_memory=False,
            ),
        )

        after_plan = self.novel_service.get_novel_plan(
            self.novel_id
        )
        after_arcs = self.novel_service.list_story_arcs(
            self.novel_id
        )
        after_chapters = self.novel_service.list_chapter_plans(
            self.novel_id
        )

        self.assertEqual(after_plan.revision, before_plan.revision)
        self.assertEqual(len(after_arcs), len(before_arcs))
        self.assertEqual(len(after_chapters), len(before_chapters))

    def test_accept_novel_plan_persists_reviewed_candidate(self) -> None:
        service, _ = self._service({})
        result = service.accept(
            self.novel_id,
            PlannerAcceptRequest(
                target="novel_plan",
                candidate={
                    "story_premise": "Reviewed premise",
                    "core_conflict": "Reviewed conflict",
                    "themes": ["identity"],
                },
                source_revisions=self._source_revisions(),
            ),
        )

        self.assertTrue(result.persisted)
        self.assertIsNotNone(result.novel_plan)
        assert result.novel_plan is not None
        self.assertEqual(result.novel_plan.revision, 3)
        self.assertEqual(
            result.novel_plan.story_premise,
            "Reviewed premise",
        )
        self.assertIsNone(result.story_arc)
        self.assertIsNone(result.chapter_plan)

    def test_accept_novel_plan_rechecks_author_word_budget(self) -> None:
        project = self.novel_service.get_project(self.novel_id)
        project = self.novel_service.update_project(
            self.novel_id,
            NovelProjectUpdate(
                expected_revision=project.revision,
                target_word_count=80000,
            ),
        )
        service, _ = self._service({})
        with self.assertRaisesRegex(
            PlannerAcceptanceConflictError,
            "volume target word count totals 24000",
        ):
            service.accept(
                self.novel_id,
                PlannerAcceptRequest(
                    target="novel_plan",
                    candidate={
                        "story_premise": "Reviewed premise",
                        "volume_plans": [{
                            "volume_number": 1,
                            "target_word_count": 24000,
                        }],
                    },
                    source_revisions=PlannerSourceRevisions(
                        project_revision=project.revision,
                        story_bible_revision=1,
                        novel_plan_revision=self.novel_service.get_novel_plan(
                            self.novel_id
                        ).revision,
                    ),
                ),
            )
        self.assertEqual(
            self.novel_service.get_novel_plan(self.novel_id).revision,
            2,
        )

    def test_accept_story_arc_persists_with_fixed_coordinates(self) -> None:
        service, _ = self._service({})
        result = service.accept(
            self.novel_id,
            PlannerAcceptRequest(
                target="story_arc",
                candidate={
                    "volume_number": 1,
                    "arc_number": 2,
                    "title": "Reviewed arc",
                    "objective": "Advance the investigation.",
                },
                source_revisions=self._source_revisions(),
                volume_number=1,
                arc_number=2,
            ),
        )

        self.assertTrue(result.persisted)
        self.assertIsNotNone(result.story_arc)
        assert result.story_arc is not None
        self.assertEqual(result.story_arc.volume_number, 1)
        self.assertEqual(result.story_arc.arc_number, 2)
        self.assertEqual(result.story_arc.source_novel_plan_revision, 2)

    def test_accept_chapter_plan_persists_arc_binding(self) -> None:
        service, _ = self._service({})
        result = service.accept(
            self.novel_id,
            PlannerAcceptRequest(
                target="chapter_plan",
                candidate={
                    "arc_id": self.arc.arc_id,
                    "chapter_number": 2,
                    "title": "Reviewed chapter",
                    "objective": "Escalate the identity conflict.",
                },
                source_revisions=self._source_revisions(
                    story_arc_revision=self.arc.revision,
                ),
                arc_id=self.arc.arc_id,
                chapter_number=2,
            ),
        )

        self.assertTrue(result.persisted)
        self.assertIsNotNone(result.chapter_plan)
        assert result.chapter_plan is not None
        self.assertEqual(result.chapter_plan.arc_id, self.arc.arc_id)
        self.assertEqual(result.chapter_plan.chapter_number, 2)
        self.assertEqual(result.chapter_plan.volume_number, 1)
        self.assertEqual(result.chapter_plan.arc_number, 1)

    def test_accept_rejects_changed_source_revisions(self) -> None:
        request = PlannerAcceptRequest(
            target="novel_plan",
            candidate={
                "story_premise": "Outdated candidate",
            },
            source_revisions=self._source_revisions(),
        )
        self.novel_service.update_project(
            self.novel_id,
            NovelProjectUpdate(
                expected_revision=1,
                genre="hard science fiction",
            ),
        )
        service, _ = self._service({})

        with self.assertRaises(PlannerAcceptanceConflictError):
            service.accept(self.novel_id, request)

        current = self.novel_service.get_novel_plan(self.novel_id)
        self.assertEqual(current.revision, 2)
        self.assertNotEqual(
            current.story_premise,
            "Outdated candidate",
        )

    def test_accept_story_arc_rejects_stale_plan(self) -> None:
        project = self.novel_service.update_project(
            self.novel_id,
            NovelProjectUpdate(
                expected_revision=1,
                genre="hard science fiction",
            ),
        )
        service, _ = self._service({})

        with self.assertRaises(PlannerSourceStaleError):
            service.accept(
                self.novel_id,
                PlannerAcceptRequest(
                    target="story_arc",
                    candidate={
                        "volume_number": 1,
                        "arc_number": 2,
                        "title": "Stale arc",
                    },
                    source_revisions=self._source_revisions(
                        project_revision=project.revision,
                    ),
                    volume_number=1,
                    arc_number=2,
                ),
            )

    def test_accept_chapter_rejects_stale_selected_arc(self) -> None:
        plan = self.novel_service.update_novel_plan(
            self.novel_id,
            NovelPlanUpdate(
                expected_revision=2,
                central_question="Who owns history?",
            ),
        )
        service, _ = self._service({})

        with self.assertRaises(PlannerSourceStaleError):
            service.accept(
                self.novel_id,
                PlannerAcceptRequest(
                    target="chapter_plan",
                    candidate={
                        "arc_id": self.arc.arc_id,
                        "chapter_number": 2,
                        "title": "Stale chapter",
                    },
                    source_revisions=self._source_revisions(
                        novel_plan_revision=plan.revision,
                        story_arc_revision=self.arc.revision,
                    ),
                    arc_id=self.arc.arc_id,
                    chapter_number=2,
                ),
            )

    def test_domain_write_guard_rejects_source_race(self) -> None:
        before = self.novel_service.list_story_arcs(self.novel_id)

        with self.assertRaises(NovelRevisionConflictError):
            self.novel_service.create_story_arc(
                self.novel_id,
                StoryArcCreate(
                    volume_number=1,
                    arc_number=2,
                    title="Racing candidate",
                ),
                expected_project_revision=1,
                expected_story_bible_revision=1,
                expected_novel_plan_revision=999,
            )

        after = self.novel_service.list_story_arcs(self.novel_id)
        self.assertEqual(len(after), len(before))

    async def test_story_arc_generation_rejects_stale_plan(self) -> None:
        self.novel_service.update_project(
            self.novel_id,
            NovelProjectUpdate(
                expected_revision=1,
                genre="hard science fiction",
            ),
        )
        service, _ = self._service(
            {
                "volume_number": 1,
                "arc_number": 2,
                "title": "Arc",
            }
        )
        with self.assertRaises(PlannerSourceStaleError):
            await service.generate(
                self.novel_id,
                PlannerGenerateRequest(
                    target="story_arc",
                    instruction="Plan next arc.",
                    volume_number=1,
                    arc_number=2,
                    use_memory=False,
                ),
            )

    async def test_chapter_generation_rejects_stale_arc(self) -> None:
        self.novel_service.update_novel_plan(
            self.novel_id,
            NovelPlanUpdate(
                expected_revision=2,
                central_question="Who owns history?",
            ),
        )
        service, _ = self._service(
            {
                "arc_id": self.arc.arc_id,
                "chapter_number": 2,
                "title": "Chapter",
            }
        )
        with self.assertRaises(PlannerSourceStaleError):
            await service.generate(
                self.novel_id,
                PlannerGenerateRequest(
                    target="chapter_plan",
                    instruction="Plan next chapter.",
                    arc_id=self.arc.arc_id,
                    chapter_number=2,
                    use_memory=False,
                ),
            )

    async def test_story_arc_fixed_coordinates_are_enforced(self) -> None:
        service, _ = self._service(
            {
                "volume_number": 2,
                "arc_number": 9,
                "title": "Wrong position",
            }
        )
        with self.assertRaises(PlannerCoordinateError):
            await service.generate(
                self.novel_id,
                PlannerGenerateRequest(
                    target="story_arc",
                    instruction="Plan next arc.",
                    volume_number=1,
                    arc_number=2,
                    use_memory=False,
                ),
            )

    async def test_chapter_fixed_coordinates_are_enforced(self) -> None:
        service, _ = self._service(
            {
                "arc_id": self.arc.arc_id,
                "chapter_number": 99,
                "title": "Wrong chapter",
            }
        )
        with self.assertRaises(PlannerCoordinateError):
            await service.generate(
                self.novel_id,
                PlannerGenerateRequest(
                    target="chapter_plan",
                    instruction="Plan chapter two.",
                    arc_id=self.arc.arc_id,
                    chapter_number=2,
                    use_memory=False,
                ),
            )

    async def test_chapter_prompt_uses_target_aware_context(self) -> None:
        service, manager = self._service(
            {
                "arc_id": self.arc.arc_id,
                "chapter_number": 2,
                "title": "Isolation",
            }
        )

        result = await service.generate(
            self.novel_id,
            PlannerGenerateRequest(
                target="chapter_plan",
                instruction="Plan chapter two.",
                arc_id=self.arc.arc_id,
                chapter_number=2,
                use_memory=False,
            ),
        )

        self.assertEqual(
            result.metadata["planner_context_mode"],
            "target_aware_compact",
        )
        self.assertLessEqual(
            result.metadata["planner_context_chars"],
            service.CONTEXT_CHAR_BUDGET,
        )

        instruction = manager.calls[0][1].instruction
        payload = json.loads(
            instruction.split("\n\n", 1)[1]
        )

        context = payload[
            "authoritative_context"
        ]

        self.assertIn(
            "The current plot must never make any character, institution, "
            "machine, or plan destroy",
            service._CHAPTER_PLANNING_CONTRACT,
        )
        self.assertIn(
            "Resolve conflict through preservation, sealing",
            service._CHAPTER_PLANNING_CONTRACT,
        )
        self.assertIn(
            "Do not make evidence ring, vibrate, emit anomalous signals",
            service._CHAPTER_PLANNING_CONTRACT,
        )
        self.assertIn(
            "A catalogue, handoff log, or inventory entry supports only the existence, custody",
            service._CHAPTER_PLANNING_CONTRACT,
        )
        self.assertIn(
            "only after an explicit authorized access event",
            service._CHAPTER_PLANNING_CONTRACT,
        )
        self.assertIn(
            "Preserve the resulting access and knowledge state in every later chapter.",
            service._CHAPTER_PLANNING_CONTRACT,
        )

        self.assertIn(
            "selected_story_arc",
            context,
        )
        self.assertIn(
            "nearby_chapter_plans",
            context,
        )
        self.assertNotIn(
            "story_arcs",
            context,
        )
        self.assertNotIn(
            "chapter_plans",
            context,
        )

        schema = payload[
            "candidate_json_schema"
        ]

        self.assertNotIn(
            "title",
            schema,
        )
        self.assertIn(
            "title",
            schema["properties"],
        )
        self.assertNotIn(
            "maxLength",
            schema["properties"]["title"],
        )

    def test_planner_context_is_bounded(self) -> None:
        service, _ = self._service(
            {
                "arc_id": self.arc.arc_id,
                "chapter_number": 2,
                "title": "Isolation",
            }
        )

        dense_nested_context = {
            f"group_{group_index}": {
                f"entry_{entry_index}": [
                    "设" * 20_000,
                    "定" * 20_000,
                ]
                for entry_index in range(6)
            }
            for group_index in range(6)
        }

        raw_context = {
            "project": {
                "novel_id": self.novel_id,
                "revision": self.project.revision,
                "premise": "设" * 20_000,
                "constraints": [
                    "约束" * 2_000
                    for _ in range(30)
                ],
                "style_guide": dense_nested_context,
            },
            "story_bible": {
                "novel_id": self.novel_id,
                "revision": 1,
                "world": {
                    f"rule_{index}": (
                        "世界规则" * 1_000
                    )
                    for index in range(30)
                },
                "characters": [
                    {
                        "name": f"Character {index}",
                        "history": "经历" * 2_000,
                    }
                    for index in range(30)
                ],
                "rules": dense_nested_context,
            },
            "novel_plan": {
                "novel_id": self.novel_id,
                "revision": self.plan.revision,
                "story_premise": "主线" * 5_000,
                "main_plot": [
                    {
                        "beat_id": f"beat-{index}",
                        "summary": "剧情" * 2_000,
                    }
                    for index in range(30)
                ],
                "volume_plans": dense_nested_context,
            },
            "selected_story_arc": {
                "arc_id": self.arc.arc_id,
                "novel_id": self.novel_id,
                "volume_number": 1,
                "arc_number": 1,
                "revision": self.arc.revision,
                "title": self.arc.title,
                "summary": "故事弧" * 5_000,
                "turning_points": [
                    {
                        "turning_point_id": (
                            f"tp-{index}"
                        ),
                        "description": (
                            "转折" * 2_000
                        ),
                    }
                    for index in range(30)
                ],
                "character_progression": (
                    dense_nested_context
                ),
            },
        }

        compacted = service._fit_context(
            raw_context
        )

        encoded = json.dumps(
            compacted,
            ensure_ascii=False,
            separators=(",", ":"),
        )

        self.assertLessEqual(
            len(encoded),
            service.CONTEXT_CHAR_BUDGET,
        )
        self.assertEqual(
            set(compacted),
            set(raw_context),
        )
        self.assertEqual(
            compacted["selected_story_arc"]["arc_id"],
            self.arc.arc_id,
        )
        self.assertEqual(
            compacted["selected_story_arc"]["revision"],
            self.arc.revision,
        )

        request = PlannerGenerateRequest(
            target="chapter_plan",
            instruction="Plan chapter two.",
            arc_id=self.arc.arc_id,
            chapter_number=2,
            use_memory=False,
        )

        instruction = service._instruction(
            request,
            compacted,
        )

        payload = json.loads(
            instruction.split("\n\n", 1)[1]
        )

        self.assertEqual(
            payload["fixed_coordinates"],
            {
                "arc_id": self.arc.arc_id,
                "chapter_number": 2,
            },
        )
        schema = payload["candidate_json_schema"]
        self.assertIn("properties", schema)
        self.assertIn("required", schema)
        self.assertIn("arc_id", schema["properties"])
        self.assertIn("arc_id", schema["required"])
        self.assertLess(
            len(instruction),
            8_000,
        )


class PlannerSurfaceTests(unittest.TestCase):
    def test_accept_api_maps_source_conflict_to_409(self) -> None:
        from app.api.v1 import planner

        class ConflictService:
            def accept(self, novel_id, payload):
                raise PlannerAcceptanceConflictError(
                    "candidate source changed"
                )

        original_service = planner.service
        planner.service = ConflictService()
        try:
            app = FastAPI()
            app.include_router(
                planner.router,
                prefix="/api/v1",
            )
            client = TestClient(app)
            response = client.post(
                "/api/v1/novels/novel-1/planner/accept",
                json={
                    "target": "novel_plan",
                    "candidate": {
                        "story_premise": "Reviewed candidate",
                    },
                    "source_revisions": {
                        "project_revision": 1,
                        "story_bible_revision": 1,
                        "novel_plan_revision": 1,
                    },
                },
            )
        finally:
            planner.service = original_service

        self.assertEqual(response.status_code, 409)
        self.assertEqual(
            response.json()["detail"],
            "candidate source changed",
        )

    def test_planner_creates_no_database_tables(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            storage = NovelProjectStorage(
                db_path=str(
                    Path(temp_dir) / "novels.db"
                )
            )
            with storage._connect() as conn:
                tables = {
                    row[0]
                    for row in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    ).fetchall()
                }

        self.assertNotIn("planner_candidates", tables)
        self.assertNotIn("planner_runs", tables)


if __name__ == "__main__":
    unittest.main()
