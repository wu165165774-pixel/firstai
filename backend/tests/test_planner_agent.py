from __future__ import annotations

import json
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
    NovelPlanUpdate,
    NovelProjectCreate,
    NovelProjectUpdate,
    StoryArcCreate,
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
from app.planner.schemas import (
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
            model=context.model or "qwen3:8b",
            finish_reason=self.finish_reasons[finish_index],
            usage=None,
            latency_ms=12.5,
            metadata={
                "execution_mode": "structured_planning",
                "llm_called": True,
            },
        )


class PlannerParserTests(unittest.TestCase):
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
            },
        )
        prompt = manager.calls[0][1].instruction
        self.assertIn("story_bible_candidate", prompt)
        self.assertIn("Candidate World", prompt)
        self.assertIn("character_reference_policy", prompt)
        self.assertIn("canonical_name exactly", prompt)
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
        retry_context = manager.calls[1][1]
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
        self.assertTrue(
            result.metadata["planner_structured_output_retried"]
        )
        self.assertIn(
            "not valid JSON",
            result.metadata["planner_first_output_error"],
        )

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
                instruction="Plan from Blueprint candidates.",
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
        self.assertEqual(
            result.metadata["planner_story_bible_context"],
            "candidate",
        )
        self.assertEqual(
            result.metadata["planner_novel_plan_context"],
            "candidate",
        )
        self.assertFalse(result.persisted)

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
        self.assertEqual(
            result.metadata["planner_story_arc_context"],
            "candidate",
        )
        self.assertEqual(result.candidate.arc_id, candidate_arc_id)
        self.assertFalse(result.persisted)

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
