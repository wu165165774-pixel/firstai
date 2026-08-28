from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import unittest

from contextlib import contextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException

from app.api.v1 import blueprints as blueprint_api
from app.blueprints.schemas import (
    BlueprintAcceptRequest,
    BlueprintArcBatchGenerateRequest,
    BlueprintArcCandidateUpdateRequest,
    BlueprintCandidateRestoreRequest,
    BlueprintCandidateUpdateRequest,
    BlueprintChapterBatchGenerateRequest,
    BlueprintChapterCandidateUpdateRequest,
    BlueprintFullBookCompilationRequest,
    BlueprintFullBookAcceptRequest,
    BlueprintGenerateRequest,
    BlueprintRunControlRequest,
    BlueprintSemanticAdvisoryRequest,
)
from app.blueprints.service import (
    BlueprintCandidateValidationError,
    BlueprintCoverageGateError,
    BlueprintOwnerConflictError,
    BlueprintRunService,
    BlueprintSourceStaleError,
)
from app.blueprints.storage import (
    BlueprintRunConflictError,
    BlueprintRunNotFoundError,
    BlueprintRunStorage,
)
from app.novels.schemas import (
    BookBriefUpdate,
    ChapterPlanCreate,
    NovelPlanUpdate,
    NovelProjectCreate,
    StoryBibleUpdate,
    StoryArcCreate,
)
from app.novels.service import NovelProjectService
from app.novels.storage import NovelProjectStorage
from app.planner.schemas import (
    ChapterPlanCandidate,
    NovelPlanCandidate,
    PlannerAcceptResult,
    PlannerGenerateResult,
    PlannerSourceRevisions,
    StoryArcCandidate,
)
from app.story_bible_generation.schemas import (
    StoryBibleAcceptResult,
    StoryBibleCandidate,
    StoryBibleGenerateResult,
    StoryBibleSourceRevisions,
)
from app.story_state.service import StoryStateService
from app.story_state.storage import StoryStateStorage


def story_bible_candidate() -> StoryBibleCandidate:
    return StoryBibleCandidate(
        world={
            "name": "雾城",
            "premise": "禁止系统流，所有谜底来自可验证证据。",
        },
        characters=[
            {
                "canonical_name": "沈雾",
                "role": "记者",
                "goal": "找出不存在车站的真相",
            }
        ],
        locations=[
            {
                "name": "零号站",
                "description": "只在末班车后出现。",
            }
        ],
        rules=[
            {
                "name": "证据规则",
                "constraint": "结论必须有前文证据。",
            }
        ],
        themes=["真相", "责任"],
    )


class FakeStoryBibleService:
    def __init__(self, novels: NovelProjectService) -> None:
        self.novels = novels
        self.calls = []
        self.accept_calls = []

    async def generate(self, novel_id, request):
        self.calls.append(request)
        project = self.novels.get_project(novel_id)
        bible = self.novels.get_story_bible(novel_id)
        return StoryBibleGenerateResult(
            candidate=story_bible_candidate(),
            source_revisions=StoryBibleSourceRevisions(
                project_revision=project.revision,
                story_bible_revision=bible.revision,
            ),
            provider=request.provider,
            model=request.model or "qwen3:8b",
            metadata={"fake": True},
            persisted=False,
        )

    def accept(self, novel_id, request):
        self.accept_calls.append(request)
        accepted = self.novels.update_story_bible(
            novel_id,
            StoryBibleUpdate(
                expected_revision=(
                    request.source_revisions.story_bible_revision
                ),
                **request.candidate.model_dump(),
            ),
            expected_project_revision=(
                request.source_revisions.project_revision
            ),
        )
        return StoryBibleAcceptResult(
            story_bible=accepted,
            source_revisions=request.source_revisions,
            persisted=True,
        )


class FakePlannerService:
    def __init__(
        self,
        novels: NovelProjectService,
        *,
        unresolved_character: bool = False,
    ) -> None:
        self.novels = novels
        self.unresolved_character = unresolved_character
        self.calls = []
        self.accept_calls = []

    async def generate(
        self,
        novel_id,
        request,
        *,
        story_bible_candidate=None,
        novel_plan_candidate=None,
        existing_story_arc_candidates=None,
        story_arc_candidate=None,
        nearby_chapter_plan_candidates=None,
    ):
        self.calls.append(
            (
                request,
                story_bible_candidate,
                novel_plan_candidate,
                existing_story_arc_candidates,
                story_arc_candidate,
                nearby_chapter_plan_candidates,
            )
        )
        project = self.novels.get_project(novel_id)
        bible = self.novels.get_story_bible(novel_id)
        plan = self.novels.get_novel_plan(novel_id)
        if request.target == "story_arc":
            instruction = json.loads(request.instruction)
            allocation = instruction["fixed_allocation"]
            character_arc = novel_plan_candidate.character_arcs[0]
            return PlannerGenerateResult(
                target="story_arc",
                candidate=StoryArcCandidate(
                    volume_number=request.volume_number,
                    arc_number=request.arc_number,
                    title=(
                        f"第{request.volume_number}卷"
                        f"第{request.arc_number}弧"
                    ),
                    objective=allocation["objective_hint"],
                    summary="证据推进并改变调查局势。",
                    opening_state="线索尚未连成因果链。",
                    closing_state="新证据迫使主角改变策略。",
                    core_conflict=novel_plan_candidate.core_conflict,
                    stakes="失败将导致关键证据永久消失。",
                    turning_points=[
                        {
                            "turning_point_id": (
                                f"tp-{request.volume_number}-"
                                f"{request.arc_number}-1"
                            ),
                            "order": 1,
                            "title": "证据转向",
                            "description": "主角发现旧判断有误。",
                            "consequence": "调查方向被迫改变。",
                            "character_ids": [
                                character_arc.character_id
                            ],
                        }
                    ],
                    character_progression=[
                        {
                            "character_id": character_arc.character_id,
                            "character_name": (
                                character_arc.character_name
                            ),
                            "start_state": character_arc.start_state,
                            "change": "对公开记录产生怀疑。",
                            "end_state": "开始依靠可验证证据。",
                        }
                    ],
                    target_chapter_start=(
                        allocation["target_chapter_start"]
                    ),
                    target_chapter_end=(
                        allocation["target_chapter_end"]
                    ),
                ),
                source_revisions=PlannerSourceRevisions(
                    project_revision=project.revision,
                    story_bible_revision=bible.revision,
                    novel_plan_revision=plan.revision,
                ),
                provider=request.provider,
                model=request.model or "qwen3:8b",
                metadata={"fake": True},
                persisted=False,
            )
        if request.target == "chapter_plan":
            instruction = json.loads(request.instruction)
            allocation = instruction["fixed_allocation"]
            character_arc = novel_plan_candidate.character_arcs[0]
            return PlannerGenerateResult(
                target="chapter_plan",
                candidate=ChapterPlanCandidate(
                    arc_id=request.arc_id,
                    chapter_number=request.chapter_number,
                    title=f"第{request.chapter_number}章",
                    objective="推进当前 Arc 的证据链。",
                    summary="调查行动遭遇阻力，并产生新的状态。",
                    pov_character_id=character_arc.character_id,
                    pov_character_name=character_arc.character_name,
                    opening_state="主角只有一条未经验证的线索。",
                    closing_state="主角取得证据，但暴露了调查行动。",
                    conflict="证据获取与身份暴露不可兼得。",
                    reveal="旧记录存在人为改写痕迹。",
                    hook="改写记录的人已经察觉调查。",
                    scene_beats=[
                        {
                            "beat_id": f"ch-{request.chapter_number}-s1",
                            "order": 1,
                            "title": "进入现场",
                            "summary": "主角寻找原始记录。",
                            "purpose": "建立行动目标与阻力。",
                            "character_ids": [
                                character_arc.character_id
                            ],
                            "location_id": "零号站",
                        },
                        {
                            "beat_id": f"ch-{request.chapter_number}-s2",
                            "order": 2,
                            "title": "证据反转",
                            "summary": "证据改变主角判断。",
                            "purpose": "形成章节状态变化。",
                            "character_ids": [
                                character_arc.character_id
                            ],
                            "location_id": "零号站",
                        },
                    ],
                    target_word_count=allocation["target_word_count"],
                ),
                source_revisions=PlannerSourceRevisions(
                    project_revision=project.revision,
                    story_bible_revision=bible.revision,
                    novel_plan_revision=plan.revision,
                ),
                provider=request.provider,
                model=request.model or "qwen3:8b",
                metadata={"fake": True},
                persisted=False,
            )
        return PlannerGenerateResult(
            target="novel_plan",
            candidate=NovelPlanCandidate(
                story_premise="记者调查零号站。",
                core_conflict="证据被掌权者抹除。",
                themes=["合理反转", "责任"],
                main_plot=[
                    {
                        "beat_id": "beat-1",
                        "order": 1,
                        "title": "进入零号站",
                        "summary": "沈雾找到第一条证据。",
                        "character_ids": ["沈雾"],
                    }
                ],
                character_arcs=[
                    {
                        "character_id": (
                            "candidate-missing"
                            if self.unresolved_character
                            else "candidate-shen-wu"
                        ),
                        "character_name": (
                            "不存在的角色"
                            if self.unresolved_character
                            else "沈雾"
                        ),
                        "start_state": "只相信公开记录",
                        "end_state": "愿意承担公开真相的代价",
                    }
                ],
            ),
            source_revisions=PlannerSourceRevisions(
                project_revision=project.revision,
                story_bible_revision=bible.revision,
                novel_plan_revision=plan.revision,
            ),
            provider=request.provider,
            model=request.model or "qwen3:8b",
            metadata={"fake": True},
            persisted=False,
        )

    def accept(self, novel_id, request):
        self.accept_calls.append(request)
        if request.target == "story_arc":
            accepted = self.novels.create_story_arc(
                novel_id,
                StoryArcCreate.model_validate(
                    request.candidate.model_dump()
                ),
                expected_project_revision=(
                    request.source_revisions.project_revision
                ),
                expected_story_bible_revision=(
                    request.source_revisions.story_bible_revision
                ),
                expected_novel_plan_revision=(
                    request.source_revisions.novel_plan_revision
                ),
            )
            return PlannerAcceptResult(
                target="story_arc",
                source_revisions=request.source_revisions,
                story_arc=accepted,
                persisted=True,
            )
        if request.target == "chapter_plan":
            accepted = self.novels.create_chapter_plan(
                novel_id,
                ChapterPlanCreate.model_validate(
                    request.candidate.model_dump()
                ),
                expected_project_revision=(
                    request.source_revisions.project_revision
                ),
                expected_story_bible_revision=(
                    request.source_revisions.story_bible_revision
                ),
                expected_novel_plan_revision=(
                    request.source_revisions.novel_plan_revision
                ),
                expected_story_arc_revision=(
                    request.source_revisions.story_arc_revision
                ),
            )
            return PlannerAcceptResult(
                target="chapter_plan",
                source_revisions=request.source_revisions,
                chapter_plan=accepted,
                persisted=True,
            )
        plan = self.novels.get_novel_plan(novel_id)
        accepted = self.novels.update_novel_plan(
            novel_id,
            NovelPlanUpdate(
                expected_revision=plan.revision,
                **request.candidate.model_dump(),
            ),
            expected_project_revision=(
                request.source_revisions.project_revision
            ),
            expected_story_bible_revision=(
                request.source_revisions.story_bible_revision
            ),
        )
        return PlannerAcceptResult(
            target="novel_plan",
            source_revisions=request.source_revisions,
            novel_plan=accepted,
            persisted=True,
        )


class FakeEmbeddingClient:
    model = "fake-semantic-embedding"

    async def embed_texts(self, texts):
        return [
            (
                (1.0, 0.0)
                if "双线" in text or "记者调查" in text
                else (0.0, 1.0)
            )
            for text in texts
        ]


class FailingOnceStoryBibleService(FakeStoryBibleService):
    def __init__(self, novels: NovelProjectService) -> None:
        super().__init__(novels)
        self.failed = False

    async def generate(self, novel_id, request):
        if not self.failed:
            self.failed = True
            raise RuntimeError("temporary model failure")
        return await super().generate(novel_id, request)


class InMemoryNovelProjectStorage(NovelProjectStorage):
    def __init__(self) -> None:
        self.db_path = ":memory:"
        self.connection = sqlite3.connect(":memory:")
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA foreign_keys = ON")
        self._init_db()

    @contextmanager
    def _connect(self):
        try:
            yield self.connection
        except Exception:
            self.connection.rollback()
            raise

    def close(self) -> None:
        self.connection.close()


class InMemoryBlueprintRunStorage(BlueprintRunStorage):
    def __init__(self) -> None:
        self.db_path = ":memory:"
        self.connection = sqlite3.connect(":memory:")
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA foreign_keys = ON")
        self._init_db()

    @contextmanager
    def _connect(self):
        try:
            yield self.connection
        except Exception:
            self.connection.rollback()
            raise

    def close(self) -> None:
        self.connection.close()


class InMemoryStoryStateStorage(StoryStateStorage):
    def __init__(self, connection: sqlite3.Connection) -> None:
        self.db_path = ":memory:"
        self.connection = connection
        self._init_db()

    @contextmanager
    def _connect(self):
        try:
            yield self.connection
        except Exception:
            self.connection.rollback()
            raise


class BlueprintRunServiceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.memory_mode = (
            os.getenv("NOVELFORGE_TEST_IN_MEMORY") == "1"
        )
        self.temp = None
        if self.memory_mode:
            self.novel_storage = InMemoryNovelProjectStorage()
            self.workspace = InMemoryBlueprintRunStorage()
            self.workspace_path = None
        else:
            self.temp = tempfile.TemporaryDirectory()
            root = Path(self.temp.name)
            self.novel_storage = NovelProjectStorage(
                str(root / "novels.db")
            )
            self.workspace_path = str(root / "blueprints.db")
            self.workspace = BlueprintRunStorage(self.workspace_path)
        self.novels = NovelProjectService(self.novel_storage)
        project = self.novels.create_project(
            NovelProjectCreate(
                user_id="blueprint-user",
                title="零号站",
                genre="悬疑",
                premise="记者寻找地图上不存在的车站。",
                target_word_count=120000,
                constraints=["禁止系统流", "必须包含双线叙事"],
            )
        )
        self.novels.update_book_brief(
            project.novel_id,
            BookBriefUpdate(
                expected_project_revision=1,
                tones=["冷峻", "克制"],
                additional_requirements=["合理反转"],
                chapter_target_word_count=3000,
            ),
        )
        self.novel_id = project.novel_id
        self.story_service = FakeStoryBibleService(self.novels)
        self.planner_service = FakePlannerService(self.novels)
        story_state_service = None
        if self.memory_mode:
            story_state_service = StoryStateService(
                storage=InMemoryStoryStateStorage(
                    self.novel_storage.connection
                ),
                manuscript_storage=type(
                    "InMemoryManuscriptStorageReference",
                    (),
                    {"db_path": ":memory:"},
                )(),
                novel_service=self.novels,
            )
        self.service = BlueprintRunService(
            storage=self.workspace,
            novel_service=self.novels,
            story_bible_service=self.story_service,
            planner_service=self.planner_service,
            story_state_service=story_state_service,
        )

    def tearDown(self) -> None:
        if self.memory_mode:
            self.workspace.close()
            self.novel_storage.close()
        elif self.temp is not None:
            self.temp.cleanup()

    def request(self, **changes) -> BlueprintGenerateRequest:
        values = {
            "user_id": "blueprint-user",
            "instruction": "保持悬疑公平性。",
        }
        values.update(changes)
        return BlueprintGenerateRequest(**values)

    async def ready_run(self, *, idempotency_key=None):
        created = self.service.create(
            self.novel_id,
            self.request(),
            idempotency_key=idempotency_key,
        ).run
        with_bible = await self.service.resume(
            self.novel_id,
            created.run_id,
            BlueprintRunControlRequest(
                user_id="blueprint-user",
                expected_revision=created.revision,
            ),
        )
        return await self.service.resume(
            self.novel_id,
            created.run_id,
            BlueprintRunControlRequest(
                user_id="blueprint-user",
                expected_revision=with_bible.revision,
            ),
        )

    async def test_candidate_update_revalidates_coverage_without_writes(
        self,
    ) -> None:
        ready = await self.ready_run()
        before_bible = self.novels.get_story_bible(self.novel_id)
        before_plan = self.novels.get_novel_plan(self.novel_id)
        story_candidate = ready.story_bible_result.candidate
        plan_candidate = ready.novel_plan_result.candidate
        edited_story = story_candidate.model_copy(
            update={
                "world": story_candidate.world.model_copy(
                    update={
                        "premise": (
                            story_candidate.world.premise
                            + " 必须包含双线叙事。"
                        )
                    }
                )
            }
        )
        edited_plan = plan_candidate.model_copy(
            update={
                "core_conflict": "证据与权力正面冲突，代价持续升级。"
            }
        )

        updated = self.service.update_candidate(
            self.novel_id,
            ready.run_id,
            BlueprintCandidateUpdateRequest(
                user_id="blueprint-user",
                expected_revision=ready.revision,
                story_bible=edited_story,
                novel_plan=edited_plan,
                edit_summary="补足双线要求并强化冲突",
            ),
        )

        self.assertEqual(updated.status, "ready")
        self.assertEqual(updated.revision, ready.revision + 1)
        self.assertEqual(updated.coverage.covered_count, 3)
        self.assertEqual(updated.coverage.unresolved_count, 0)
        self.assertTrue(updated.coverage.all_resolved)
        self.assertIn(
            "必须包含双线叙事",
            updated.candidate.story_bible.world.premise,
        )
        self.assertEqual(
            updated.story_bible_result.metadata["candidate_edit_count"],
            1,
        )
        self.assertEqual(
            updated.novel_plan_result.metadata["candidate_edit_count"],
            1,
        )
        self.assertEqual(
            updated.events[-1].event_type,
            "blueprint_candidate_updated",
        )
        self.assertEqual(
            updated.events[-1].payload["targets"],
            ["story_bible", "novel_plan"],
        )
        self.assertEqual(
            self.novels.get_story_bible(self.novel_id).revision,
            before_bible.revision,
        )
        self.assertEqual(
            self.novels.get_novel_plan(self.novel_id).revision,
            before_plan.revision,
        )

        with self.assertRaises(BlueprintRunConflictError):
            self.service.update_candidate(
                self.novel_id,
                ready.run_id,
                BlueprintCandidateUpdateRequest(
                    user_id="blueprint-user",
                    expected_revision=ready.revision,
                    novel_plan=plan_candidate.model_copy(
                        update={"central_question": "旧 revision 会失败吗？"}
                    ),
                ),
            )

    async def test_candidate_history_diff_and_restore_are_append_only(
        self,
    ) -> None:
        ready = await self.ready_run()
        self.assertEqual(ready.candidate_revision, 2)
        history = self.service.list_candidate_revisions(
            self.novel_id,
            ready.run_id,
            "blueprint-user",
        )
        self.assertEqual(
            [item.candidate_revision for item in history],
            [2, 1],
        )
        self.assertEqual(history[0].kind, "generated_novel_plan")
        self.assertTrue(history[0].is_complete)
        self.assertFalse(history[1].is_complete)
        baseline_digest = history[0].snapshot_digest
        impact = self.service.acceptance_impact(
            self.novel_id,
            ready.run_id,
            "blueprint-user",
        )
        self.assertTrue(impact.acceptance_allowed)
        self.assertTrue(impact.requires_unresolved_confirmation)
        self.assertGreater(impact.story_bible_change_count, 0)
        self.assertGreater(impact.novel_plan_change_count, 0)
        self.assertEqual(impact.existing_story_arc_count, 0)
        self.assertEqual(impact.existing_chapter_plan_count, 0)
        self.assertFalse(impact.downstream_will_be_stale)

        plan = ready.novel_plan_result.candidate
        edited_plan = plan.model_copy(
            update={
                "central_question": "谁在维护零号站的虚假记录？",
            }
        )
        edited = self.service.update_candidate(
            self.novel_id,
            ready.run_id,
            BlueprintCandidateUpdateRequest(
                user_id="blueprint-user",
                expected_revision=ready.revision,
                novel_plan=edited_plan,
                edit_summary="强化核心悬念",
            ),
        )
        self.assertEqual(edited.candidate_revision, 3)
        diff = self.service.diff_candidate_revisions(
            self.novel_id,
            ready.run_id,
            "blueprint-user",
            from_candidate_revision=2,
            to_candidate_revision=3,
        )
        paths = {change.path for change in diff.changes}
        self.assertIn("novel_plan.central_question", paths)
        self.assertTrue(diff.impact.novel_plan_changed)
        self.assertFalse(diff.impact.story_bible_changed)
        self.assertIn("story_arc", diff.impact.affected_targets)
        self.assertIn("chapter_plan", diff.impact.affected_targets)

        before_bible = self.novels.get_story_bible(self.novel_id)
        before_plan = self.novels.get_novel_plan(self.novel_id)
        restored = self.service.restore_candidate_revision(
            self.novel_id,
            ready.run_id,
            2,
            BlueprintCandidateRestoreRequest(
                user_id="blueprint-user",
                expected_revision=edited.revision,
                edit_summary="恢复初始完整候选",
            ),
        )
        self.assertEqual(restored.status, "ready")
        self.assertEqual(restored.candidate_revision, 4)
        self.assertEqual(
            restored.novel_plan_result.candidate,
            ready.novel_plan_result.candidate,
        )
        self.assertEqual(
            restored.events[-1].event_type,
            "blueprint_candidate_restored",
        )
        self.assertEqual(
            restored.events[-1].payload[
                "restored_from_candidate_revision"
            ],
            2,
        )
        after_history = self.service.list_candidate_revisions(
            self.novel_id,
            ready.run_id,
            "blueprint-user",
        )
        self.assertEqual(
            [item.candidate_revision for item in after_history],
            [4, 3, 2, 1],
        )
        self.assertEqual(after_history[0].kind, "restored")
        self.assertEqual(after_history[2].snapshot_digest, baseline_digest)
        self.assertEqual(
            self.novels.get_story_bible(self.novel_id).revision,
            before_bible.revision,
        )
        self.assertEqual(
            self.novels.get_novel_plan(self.novel_id).revision,
            before_plan.revision,
        )

    async def test_restore_partial_revision_returns_to_plan_generation(
        self,
    ) -> None:
        ready = await self.ready_run()
        restored = self.service.restore_candidate_revision(
            self.novel_id,
            ready.run_id,
            1,
            BlueprintCandidateRestoreRequest(
                user_id="blueprint-user",
                expected_revision=ready.revision,
            ),
        )
        self.assertEqual(restored.status, "pending_novel_plan")
        self.assertEqual(restored.candidate_revision, 3)
        self.assertIsNone(restored.novel_plan_result)
        self.assertIsNone(restored.coverage)

        regenerated = await self.service.resume(
            self.novel_id,
            ready.run_id,
            BlueprintRunControlRequest(
                user_id="blueprint-user",
                expected_revision=restored.revision,
            ),
        )
        self.assertEqual(regenerated.status, "ready")
        self.assertEqual(regenerated.candidate_revision, 4)
        self.assertIsNotNone(regenerated.novel_plan_result)

    async def test_legacy_candidate_workspace_bootstraps_baseline(self) -> None:
        ready = await self.ready_run()
        with self.workspace._connect() as conn:
            conn.execute(
                """
                DELETE FROM blueprint_candidate_revisions
                WHERE run_id = ?
                """,
                (ready.run_id,),
            )
            conn.execute(
                """
                UPDATE blueprint_runs
                SET candidate_revision = 0
                WHERE run_id = ?
                """,
                (ready.run_id,),
            )
            self.workspace._bootstrap_candidate_revisions(conn)
            conn.commit()

        migrated = self.service.get(
            self.novel_id,
            ready.run_id,
            "blueprint-user",
        )
        history = self.service.list_candidate_revisions(
            self.novel_id,
            ready.run_id,
            "blueprint-user",
        )
        self.assertEqual(migrated.candidate_revision, 1)
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0].kind, "legacy_baseline")
        self.assertTrue(history[0].is_complete)

    async def test_intent_validator_blocks_forbidden_candidate_content(
        self,
    ) -> None:
        ready = await self.ready_run()
        initial = ready.coverage.requirements
        self.assertEqual(ready.coverage.validator_version, "intent_polarity_v2")
        self.assertEqual(initial[0].intent, "forbid")
        self.assertEqual(initial[0].subject, "系统流")
        self.assertEqual(initial[0].status, "covered")
        self.assertEqual(initial[0].validation_method, "exact_text")
        self.assertTrue(initial[0].evidence_excerpts)
        self.assertEqual(initial[1].intent, "require")
        self.assertEqual(initial[1].subject, "双线叙事")
        self.assertEqual(initial[1].status, "unresolved")

        candidate = ready.story_bible_result.candidate
        passive_story = candidate.model_copy(
            update={
                "world": candidate.world.model_copy(
                    update={
                        "premise": "系统流在雾城被禁止，线索只能来自证据。"
                    }
                )
            }
        )
        passive = self.service.update_candidate(
            self.novel_id,
            ready.run_id,
            BlueprintCandidateUpdateRequest(
                user_id="blueprint-user",
                expected_revision=ready.revision,
                story_bible=passive_story,
            ),
        )
        self.assertEqual(
            passive.coverage.requirements[0].status,
            "covered",
        )

        conflicting_story = passive_story.model_copy(
            update={
                "world": passive_story.world.model_copy(
                    update={"premise": "雾城不禁止系统流，主角依靠任务升级。"}
                )
            }
        )
        updated = self.service.update_candidate(
            self.novel_id,
            ready.run_id,
            BlueprintCandidateUpdateRequest(
                user_id="blueprint-user",
                expected_revision=passive.revision,
                story_bible=conflicting_story,
            ),
        )
        conflict = updated.coverage.requirements[0]
        self.assertEqual(conflict.status, "conflict")
        self.assertEqual(conflict.validation_method, "exact_text")
        self.assertEqual(
            conflict.evidence_paths,
            ["story_bible.world.premise"],
        )
        before_bible = self.novels.get_story_bible(self.novel_id)
        with self.assertRaisesRegex(RuntimeError, "conflicting"):
            self.service.accept(
                self.novel_id,
                updated.run_id,
                BlueprintAcceptRequest(
                    user_id="blueprint-user",
                    expected_revision=updated.revision,
                    confirm_unresolved_requirements=True,
                ),
            )
        self.assertEqual(
            self.novels.get_story_bible(self.novel_id).revision,
            before_bible.revision,
        )

    async def test_cross_requirement_conflict_is_explicit(self) -> None:
        self.novels.update_book_brief(
            self.novel_id,
            BookBriefUpdate(
                expected_project_revision=2,
                additional_requirements=["合理反转", "必须包含系统流"],
            ),
        )
        ready = await self.ready_run()
        by_id = {
            item.requirement_id: item
            for item in ready.coverage.requirements
        }
        self.assertEqual(ready.coverage.conflict_count, 2)
        self.assertEqual(by_id["REQ-001"].status, "conflict")
        self.assertEqual(
            by_id["REQ-001"].validation_method,
            "cross_requirement",
        )
        self.assertEqual(
            by_id["REQ-001"].related_requirement_ids,
            ["REQ-004"],
        )
        self.assertEqual(
            by_id["REQ-004"].related_requirement_ids,
            ["REQ-001"],
        )

    async def test_legacy_coverage_requires_explicit_revalidation(
        self,
    ) -> None:
        ready = await self.ready_run()
        legacy = ready.coverage.model_copy(
            update={"validator_version": "exact_text_v1"}
        )
        with self.workspace._connect() as conn:
            conn.execute(
                """
                UPDATE blueprint_runs
                SET coverage_json = ?
                WHERE run_id = ?
                """,
                (
                    json.dumps(
                        legacy.model_dump(mode="json"),
                        ensure_ascii=False,
                    ),
                    ready.run_id,
                ),
            )
            conn.commit()
        outdated = self.service.get(
            self.novel_id,
            ready.run_id,
            "blueprint-user",
        )
        with self.assertRaisesRegex(RuntimeError, "outdated"):
            self.service.accept(
                self.novel_id,
                outdated.run_id,
                BlueprintAcceptRequest(
                    user_id="blueprint-user",
                    expected_revision=outdated.revision,
                    confirm_unresolved_requirements=True,
                ),
            )

        revalidated = self.service.revalidate(
            self.novel_id,
            outdated.run_id,
            BlueprintRunControlRequest(
                user_id="blueprint-user",
                expected_revision=outdated.revision,
            ),
        )
        self.assertEqual(revalidated.revision, outdated.revision + 1)
        self.assertEqual(
            revalidated.coverage.validator_version,
            "intent_polarity_v2",
        )
        self.assertEqual(
            revalidated.events[-1].event_type,
            "blueprint_candidate_revalidated",
        )

    async def test_semantic_advisory_never_changes_hard_gate(self) -> None:
        ready = await self.ready_run()
        advisory_service = BlueprintRunService(
            storage=self.workspace,
            novel_service=self.novels,
            story_bible_service=self.story_service,
            planner_service=self.planner_service,
            embedding_client=FakeEmbeddingClient(),
        )
        before_bible = self.novels.get_story_bible(self.novel_id)
        before_plan = self.novels.get_novel_plan(self.novel_id)
        report = await advisory_service.semantic_coverage_advisory(
            self.novel_id,
            ready.run_id,
            BlueprintSemanticAdvisoryRequest(
                user_id="blueprint-user",
                similarity_threshold=0.8,
            ),
        )

        self.assertTrue(report.available)
        self.assertTrue(report.advisory_only)
        self.assertTrue(report.hard_gate_unchanged)
        self.assertEqual(report.candidate_revision, ready.candidate_revision)
        self.assertEqual(len(report.items), 1)
        self.assertEqual(report.items[0].requirement_id, "REQ-002")
        self.assertEqual(report.items[0].hard_gate_status, "unresolved")
        self.assertEqual(report.items[0].status, "possible_match")
        self.assertGreaterEqual(
            report.items[0].evidence[0].similarity,
            0.8,
        )
        unchanged = self.service.get(
            self.novel_id,
            ready.run_id,
            "blueprint-user",
        )
        self.assertEqual(unchanged.revision, ready.revision)
        self.assertEqual(unchanged.coverage.unresolved_count, 1)
        self.assertEqual(
            self.novels.get_story_bible(self.novel_id).revision,
            before_bible.revision,
        )
        self.assertEqual(
            self.novels.get_novel_plan(self.novel_id).revision,
            before_plan.revision,
        )

    async def test_full_book_compiler_allocates_exact_candidate_budget(
        self,
    ) -> None:
        ready = await self.ready_run()
        before_bible = self.novels.get_story_bible(self.novel_id)
        before_plan = self.novels.get_novel_plan(self.novel_id)
        compilation = self.service.compile_full_book(
            self.novel_id,
            ready.run_id,
            "blueprint-user",
            preferred_arc_chapter_count=8,
            tolerance_ratio=0.05,
        )

        self.assertEqual(compilation.compiler_version, "full_book_budget_v1")
        self.assertEqual(compilation.candidate_revision, ready.candidate_revision)
        self.assertEqual(compilation.target_word_count, 120000)
        self.assertEqual(compilation.compiled_word_count, 120000)
        self.assertEqual(compilation.word_count_delta, 0)
        self.assertTrue(compilation.within_tolerance)
        self.assertEqual(compilation.chapter_count, 40)
        self.assertEqual(compilation.volume_count, 1)
        self.assertEqual(compilation.arc_count, 5)
        self.assertEqual(
            [item.chapter_number for item in compilation.chapters],
            list(range(1, 41)),
        )
        self.assertEqual(
            [item.rhythm for item in compilation.chapters[-5:]],
            ["build", "tension", "climax", "aftermath", "release"],
        )
        self.assertEqual(compilation.story_stages[0].stage, "setup")
        self.assertEqual(
            compilation.story_stages[-1].stage,
            "climax_resolution",
        )
        director = compilation.global_director
        self.assertIsNotNone(director)
        self.assertEqual(
            director.director_version,
            "global_story_director_v1",
        )
        self.assertTrue(director.candidate_only)
        self.assertFalse(director.runtime_progress_initialized)
        self.assertEqual(director.source_candidate_revision, 2)
        self.assertEqual(director.core_conflict, "证据被掌权者抹除。")
        self.assertEqual(director.climax_chapter_start, 38)
        self.assertEqual(director.climax_chapter_end, 40)
        self.assertEqual(len(director.stage_directives), 8)
        self.assertEqual(len(director.plot_milestones), 1)
        self.assertEqual(director.plot_milestones[0].target_chapter, 8)
        self.assertEqual(len(director.character_arc_milestones), 1)
        self.assertEqual(len(director.narrative_questions), 1)
        self.assertEqual(
            director.narrative_questions[0].expected_resolution_chapter_start,
            38,
        )
        self.assertEqual(len(director.foreshadow_windows), 1)
        self.assertLess(
            director.foreshadow_windows[0].setup_chapter_end,
            director.foreshadow_windows[0].payoff_chapter_start,
        )
        self.assertIn(
            "global_director_contract_compiled",
            compilation.validation_messages,
        )
        self.assertEqual(
            sum(item.target_word_count for item in compilation.volumes),
            120000,
        )
        unchanged = self.service.get(
            self.novel_id,
            ready.run_id,
            "blueprint-user",
        )
        self.assertEqual(unchanged.revision, ready.revision)
        self.assertEqual(
            self.novels.get_story_bible(self.novel_id).revision,
            before_bible.revision,
        )
        self.assertEqual(
            self.novels.get_novel_plan(self.novel_id).revision,
            before_plan.revision,
        )

    async def test_full_book_compilation_artifacts_are_append_only(
        self,
    ) -> None:
        ready = await self.ready_run()
        candidate_revision = ready.candidate_revision
        before_bible = self.novels.get_story_bible(self.novel_id)
        before_plan = self.novels.get_novel_plan(self.novel_id)

        saved = self.service.save_full_book_compilation(
            self.novel_id,
            ready.run_id,
            BlueprintFullBookCompilationRequest(
                user_id="blueprint-user",
                expected_revision=ready.revision,
            ),
        )
        artifact = saved.full_book_compilation_artifact
        self.assertIsNotNone(artifact)
        self.assertEqual(saved.revision, ready.revision + 1)
        self.assertEqual(saved.candidate_revision, candidate_revision)
        self.assertEqual(saved.full_book_compilation_revision, 1)
        self.assertEqual(artifact.compilation_revision, 1)
        self.assertEqual(
            artifact.source_candidate_revision,
            candidate_revision,
        )
        self.assertFalse(artifact.is_stale)
        self.assertEqual(artifact.compilation.chapter_count, 40)
        first_digest = artifact.snapshot_digest

        reloaded = self.service.get(
            self.novel_id,
            ready.run_id,
            "blueprint-user",
        )
        self.assertEqual(
            reloaded.full_book_compilation_artifact.snapshot_digest,
            first_digest,
        )
        with self.assertRaises(BlueprintRunConflictError):
            self.service.save_full_book_compilation(
                self.novel_id,
                ready.run_id,
                BlueprintFullBookCompilationRequest(
                    user_id="blueprint-user",
                    expected_revision=ready.revision,
                ),
            )

        plan_candidate = saved.novel_plan_result.candidate
        edited = self.service.update_candidate(
            self.novel_id,
            ready.run_id,
            BlueprintCandidateUpdateRequest(
                user_id="blueprint-user",
                expected_revision=saved.revision,
                novel_plan=plan_candidate.model_copy(
                    update={"central_question": "零号站由谁从地图抹除？"}
                ),
                edit_summary="明确全书核心问题",
            ),
        )
        self.assertEqual(edited.candidate_revision, candidate_revision + 1)
        self.assertEqual(edited.full_book_compilation_revision, 1)
        self.assertTrue(edited.full_book_compilation_artifact.is_stale)
        self.assertEqual(
            edited.full_book_compilation_artifact.snapshot_digest,
            first_digest,
        )

        recompiled = self.service.save_full_book_compilation(
            self.novel_id,
            ready.run_id,
            BlueprintFullBookCompilationRequest(
                user_id="blueprint-user",
                expected_revision=edited.revision,
            ),
        )
        self.assertEqual(recompiled.full_book_compilation_revision, 2)
        self.assertFalse(
            recompiled.full_book_compilation_artifact.is_stale
        )
        self.assertEqual(
            recompiled.full_book_compilation_artifact.source_candidate_revision,
            edited.candidate_revision,
        )
        with self.workspace._connect() as conn:
            rows = conn.execute(
                """
                SELECT compilation_revision, source_candidate_revision,
                       snapshot_digest
                FROM blueprint_full_book_compilations
                WHERE run_id = ?
                ORDER BY compilation_revision
                """,
                (ready.run_id,),
            ).fetchall()
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["snapshot_digest"], first_digest)
        self.assertEqual(
            [row["source_candidate_revision"] for row in rows],
            [candidate_revision, candidate_revision + 1],
        )
        self.assertEqual(
            self.novels.get_story_bible(self.novel_id).revision,
            before_bible.revision,
        )
        self.assertEqual(
            self.novels.get_novel_plan(self.novel_id).revision,
            before_plan.revision,
        )

    async def test_arc_batch_generation_is_recoverable_and_candidate_only(
        self,
    ) -> None:
        ready = await self.ready_run()
        saved = self.service.save_full_book_compilation(
            self.novel_id,
            ready.run_id,
            BlueprintFullBookCompilationRequest(
                user_id="blueprint-user",
                expected_revision=ready.revision,
            ),
        )
        before_bible = self.novels.get_story_bible(self.novel_id)
        before_plan = self.novels.get_novel_plan(self.novel_id)
        original_generate = self.planner_service.generate
        failed_once = False

        async def fail_first_arc_once(*args, **kwargs):
            nonlocal failed_once
            request = args[1]
            if request.target == "story_arc" and not failed_once:
                failed_once = True
                raise RuntimeError("temporary Arc model failure")
            return await original_generate(*args, **kwargs)

        self.planner_service.generate = fail_first_arc_once
        failed_batch = await self.service.generate_arc_candidate_batch(
            self.novel_id,
            ready.run_id,
            BlueprintArcBatchGenerateRequest(
                user_id="blueprint-user",
                expected_revision=saved.revision,
                max_items=1,
            ),
        )
        self.assertEqual(failed_batch.claimed_count, 1)
        self.assertEqual(failed_batch.ready_count, 0)
        self.assertEqual(failed_batch.failed_count, 1)
        self.assertEqual(failed_batch.remaining_count, 5)
        self.assertEqual(failed_batch.run.status, "ready")
        self.assertFalse(failed_batch.run.authoritative_persisted)
        self.assertEqual(failed_batch.items[0].candidate_revision, 1)
        self.assertIn("temporary Arc", failed_batch.items[0].error)

        retried = await self.service.generate_arc_candidate_batch(
            self.novel_id,
            ready.run_id,
            BlueprintArcBatchGenerateRequest(
                user_id="blueprint-user",
                expected_revision=failed_batch.run.revision,
                max_items=1,
                retry_failed=True,
            ),
        )
        self.assertEqual(retried.claimed_count, 1)
        self.assertEqual(retried.ready_count, 1)
        self.assertEqual(retried.failed_count, 0)
        self.assertEqual(retried.remaining_count, 4)
        item = retried.items[0]
        self.assertEqual(item.status, "ready")
        self.assertEqual(item.candidate_revision, 2)
        self.assertEqual((item.volume_number, item.arc_number), (1, 1))
        self.assertEqual(item.target_chapter_start, 1)
        self.assertEqual(item.target_chapter_end, 8)
        self.assertFalse(item.is_stale)
        self.assertFalse(item.result.persisted)
        self.assertEqual(
            item.result.metadata["blueprint_compilation_revision"],
            1,
        )
        planner_call = self.planner_service.calls[-1]
        self.assertIsNotNone(planner_call[1])
        self.assertIsNotNone(planner_call[2])
        self.assertEqual(planner_call[3], [])
        with self.workspace._connect() as conn:
            rows = conn.execute(
                """
                SELECT candidate_revision, status, result_json
                FROM blueprint_arc_candidates
                WHERE run_id = ? AND compilation_revision = 1
                  AND volume_number = 1 AND arc_number = 1
                ORDER BY candidate_revision
                """,
                (ready.run_id,),
            ).fetchall()
        self.assertEqual(
            [(row["candidate_revision"], row["status"]) for row in rows],
            [(1, "failed"), (2, "ready")],
        )
        self.assertIsNone(rows[0]["result_json"])
        self.assertIsNotNone(rows[1]["result_json"])
        plan_candidate = retried.run.novel_plan_result.candidate
        edited = self.service.update_candidate(
            self.novel_id,
            ready.run_id,
            BlueprintCandidateUpdateRequest(
                user_id="blueprint-user",
                expected_revision=retried.run.revision,
                novel_plan=plan_candidate.model_copy(
                    update={"central_question": "零号站究竟为何被抹除？"}
                ),
            ),
        )
        self.assertTrue(
            edited.full_book_compilation_artifact.is_stale
        )
        stale_items = self.service.list_arc_candidates(
            self.novel_id,
            ready.run_id,
            "blueprint-user",
            compilation_revision=1,
        )
        self.assertEqual(len(stale_items), 1)
        self.assertTrue(stale_items[0].is_stale)
        self.assertEqual(
            self.novels.get_story_bible(self.novel_id).revision,
            before_bible.revision,
        )
        self.assertEqual(
            self.novels.get_novel_plan(self.novel_id).revision,
            before_plan.revision,
        )

    async def test_chapter_batch_requires_arc_and_retries_fixed_chapter(
        self,
    ) -> None:
        ready = await self.ready_run()
        saved = self.service.save_full_book_compilation(
            self.novel_id,
            ready.run_id,
            BlueprintFullBookCompilationRequest(
                user_id="blueprint-user",
                expected_revision=ready.revision,
            ),
        )
        before_bible = self.novels.get_story_bible(self.novel_id)
        before_plan = self.novels.get_novel_plan(self.novel_id)
        blocked = await self.service.generate_chapter_candidate_batch(
            self.novel_id,
            ready.run_id,
            BlueprintChapterBatchGenerateRequest(
                user_id="blueprint-user",
                expected_revision=saved.revision,
                max_items=1,
            ),
        )
        self.assertEqual(blocked.claimed_count, 0)
        self.assertEqual(blocked.ready_count, 0)
        self.assertEqual(blocked.remaining_count, 40)
        self.assertEqual(blocked.blocked_by_arc_count, 5)
        self.assertEqual(blocked.run.revision, saved.revision)

        arc_batch = await self.service.generate_arc_candidate_batch(
            self.novel_id,
            ready.run_id,
            BlueprintArcBatchGenerateRequest(
                user_id="blueprint-user",
                expected_revision=saved.revision,
                max_items=1,
            ),
        )
        self.assertEqual(arc_batch.ready_count, 1)
        original_generate = self.planner_service.generate
        failed_once = False

        async def fail_first_chapter_once(*args, **kwargs):
            nonlocal failed_once
            request = args[1]
            if request.target == "chapter_plan" and not failed_once:
                failed_once = True
                raise RuntimeError("temporary Chapter model failure")
            return await original_generate(*args, **kwargs)

        self.planner_service.generate = fail_first_chapter_once
        failed_batch = await self.service.generate_chapter_candidate_batch(
            self.novel_id,
            ready.run_id,
            BlueprintChapterBatchGenerateRequest(
                user_id="blueprint-user",
                expected_revision=arc_batch.run.revision,
                max_items=1,
            ),
        )
        self.assertEqual(failed_batch.claimed_count, 1)
        self.assertEqual(failed_batch.failed_count, 1)
        self.assertEqual(failed_batch.ready_count, 0)
        self.assertIn("temporary Chapter", failed_batch.items[0].error)

        retried = await self.service.generate_chapter_candidate_batch(
            self.novel_id,
            ready.run_id,
            BlueprintChapterBatchGenerateRequest(
                user_id="blueprint-user",
                expected_revision=failed_batch.run.revision,
                max_items=1,
            ),
        )
        self.assertEqual(retried.ready_count, 1)
        self.assertEqual(retried.failed_count, 0)
        self.assertEqual(retried.remaining_count, 39)
        self.assertEqual(retried.blocked_by_arc_count, 4)
        item = retried.items[0]
        self.assertEqual(item.chapter_number, 1)
        self.assertEqual(item.candidate_revision, 2)
        self.assertEqual(item.arc_candidate_revision, 1)
        self.assertEqual(item.target_word_count, 3000)
        self.assertEqual(item.story_stage, "setup")
        self.assertEqual(item.rhythm, "quiet")
        self.assertTrue(item.candidate_arc_id.startswith("blueprint:"))
        self.assertEqual(item.result.candidate.arc_id, item.candidate_arc_id)
        self.assertEqual(item.result.candidate.target_word_count, 3000)
        self.assertEqual(len(item.result.candidate.scene_beats), 2)
        self.assertEqual(
            item.result.candidate.metadata[
                "blueprint_narrative_rhythm"
            ],
            "quiet",
        )
        self.assertFalse(item.result.persisted)
        planner_call = self.planner_service.calls[-1]
        self.assertIsNotNone(planner_call[1])
        self.assertIsNotNone(planner_call[2])
        self.assertIsNotNone(planner_call[4])
        self.assertEqual(planner_call[5], [])
        with self.workspace._connect() as conn:
            rows = conn.execute(
                """
                SELECT candidate_revision, status, result_json
                FROM blueprint_chapter_candidates
                WHERE run_id = ? AND compilation_revision = 1
                  AND chapter_number = 1
                ORDER BY candidate_revision
                """,
                (ready.run_id,),
            ).fetchall()
        self.assertEqual(
            [(row["candidate_revision"], row["status"]) for row in rows],
            [(1, "failed"), (2, "ready")],
        )
        self.assertIsNone(rows[0]["result_json"])
        self.assertIsNotNone(rows[1]["result_json"])
        report = self.service.validate_full_book_blueprint(
            self.novel_id,
            ready.run_id,
            "blueprint-user",
        )
        self.assertFalse(report.acceptance_allowed)
        self.assertEqual(report.ready_arc_count, 1)
        self.assertEqual(report.ready_chapter_count, 1)
        self.assertGreater(report.error_count, 0)
        self.assertIn(
            "chapter_coordinate_coverage_incomplete",
            {issue.code for issue in report.issues},
        )
        self.assertEqual(
            self.novels.get_story_bible(self.novel_id).revision,
            before_bible.revision,
        )
        self.assertEqual(
            self.novels.get_novel_plan(self.novel_id).revision,
            before_plan.revision,
        )

    async def test_full_book_validation_passes_complete_candidate_package(
        self,
    ) -> None:
        ready = await self.ready_run()
        saved = self.service.save_full_book_compilation(
            self.novel_id,
            ready.run_id,
            BlueprintFullBookCompilationRequest(
                user_id="blueprint-user",
                expected_revision=ready.revision,
            ),
        )
        arc_batch = await self.service.generate_arc_candidate_batch(
            self.novel_id,
            ready.run_id,
            BlueprintArcBatchGenerateRequest(
                user_id="blueprint-user",
                expected_revision=saved.revision,
                max_items=10,
            ),
        )
        self.assertEqual(arc_batch.ready_count, 5)
        first_chapters = await self.service.generate_chapter_candidate_batch(
            self.novel_id,
            ready.run_id,
            BlueprintChapterBatchGenerateRequest(
                user_id="blueprint-user",
                expected_revision=arc_batch.run.revision,
                max_items=20,
            ),
        )
        self.assertEqual(first_chapters.ready_count, 20)
        second_chapters = await self.service.generate_chapter_candidate_batch(
            self.novel_id,
            ready.run_id,
            BlueprintChapterBatchGenerateRequest(
                user_id="blueprint-user",
                expected_revision=first_chapters.run.revision,
                max_items=20,
            ),
        )
        self.assertEqual(second_chapters.ready_count, 40)
        report = self.service.validate_full_book_blueprint(
            self.novel_id,
            ready.run_id,
            "blueprint-user",
        )
        self.assertEqual(report.validator_version, "full_book_blueprint_v1")
        self.assertEqual(report.ready_arc_count, 5)
        self.assertEqual(report.ready_chapter_count, 40)
        self.assertEqual(report.ready_chapter_word_count, 120000)
        self.assertEqual(report.error_count, 0)
        self.assertEqual(report.warning_count, 1)
        self.assertTrue(report.all_coordinates_ready)
        self.assertTrue(report.acceptance_allowed)
        self.assertTrue(report.requires_unresolved_confirmation)
        self.assertFalse(report.authoritative_persisted)
        self.assertEqual(
            self.novels.list_story_arcs(self.novel_id),
            [],
        )
        self.assertEqual(
            self.novels.list_chapter_plans(self.novel_id),
            [],
        )

    async def test_arc_and_chapter_history_edit_diff_restore(self) -> None:
        ready = await self.ready_run()
        saved = self.service.save_full_book_compilation(
            self.novel_id,
            ready.run_id,
            BlueprintFullBookCompilationRequest(
                user_id="blueprint-user",
                expected_revision=ready.revision,
            ),
        )
        arcs = await self.service.generate_arc_candidate_batch(
            self.novel_id,
            ready.run_id,
            BlueprintArcBatchGenerateRequest(
                user_id="blueprint-user",
                expected_revision=saved.revision,
                max_items=1,
            ),
        )
        chapters = await self.service.generate_chapter_candidate_batch(
            self.novel_id,
            ready.run_id,
            BlueprintChapterBatchGenerateRequest(
                user_id="blueprint-user",
                expected_revision=arcs.run.revision,
                max_items=1,
            ),
        )
        arc_r1 = arcs.items[0]
        chapter_r1 = chapters.items[0]
        updated_arc = self.service.update_arc_candidate(
            self.novel_id,
            ready.run_id,
            compilation_revision=1,
            volume_number=1,
            arc_number=1,
            request=BlueprintArcCandidateUpdateRequest(
                user_id="blueprint-user",
                expected_revision=chapters.run.revision,
                candidate=arc_r1.result.candidate.model_copy(
                    update={"title": "作者修订后的第一故事弧"}
                ),
                edit_summary="强化第一弧目标",
            ),
        )
        self.assertEqual(updated_arc.item.candidate_revision, 2)
        self.assertEqual(updated_arc.invalidated_chapter_count, 1)
        self.assertEqual(updated_arc.item.edit_summary, "强化第一弧目标")
        stale_chapters = self.service.list_chapter_candidates(
            self.novel_id,
            ready.run_id,
            "blueprint-user",
            compilation_revision=1,
        )
        self.assertTrue(stale_chapters[0].is_stale)
        arc_diff = self.service.diff_arc_candidate_revisions(
            self.novel_id,
            ready.run_id,
            "blueprint-user",
            compilation_revision=1,
            volume_number=1,
            arc_number=1,
            from_candidate_revision=1,
            to_candidate_revision=2,
        )
        self.assertGreater(arc_diff.total_change_count, 0)
        self.assertTrue(arc_diff.requires_chapter_regeneration)
        self.assertEqual(arc_diff.affected_coordinates, ["chapter:1"])

        restored_arc = self.service.restore_arc_candidate_revision(
            self.novel_id,
            ready.run_id,
            compilation_revision=1,
            volume_number=1,
            arc_number=1,
            candidate_revision=1,
            request=BlueprintCandidateRestoreRequest(
                user_id="blueprint-user",
                expected_revision=updated_arc.run.revision,
                edit_summary="恢复模型首版",
            ),
        )
        self.assertEqual(restored_arc.item.candidate_revision, 3)
        self.assertEqual(
            restored_arc.item.restored_from_candidate_revision,
            1,
        )
        arc_history = self.service.list_arc_candidate_history(
            self.novel_id,
            ready.run_id,
            "blueprint-user",
            compilation_revision=1,
            volume_number=1,
            arc_number=1,
        )
        self.assertEqual(
            [item.candidate_revision for item in arc_history],
            [3, 2, 1],
        )

        regenerated_chapter = (
            await self.service.generate_chapter_candidate_batch(
                self.novel_id,
                ready.run_id,
                BlueprintChapterBatchGenerateRequest(
                    user_id="blueprint-user",
                    expected_revision=restored_arc.run.revision,
                    max_items=1,
                ),
            )
        )
        chapter_r2 = regenerated_chapter.items[0]
        self.assertEqual(chapter_r2.candidate_revision, 2)
        self.assertEqual(chapter_r2.arc_candidate_revision, 3)
        updated_chapter = self.service.update_chapter_candidate(
            self.novel_id,
            ready.run_id,
            compilation_revision=1,
            chapter_number=1,
            request=BlueprintChapterCandidateUpdateRequest(
                user_id="blueprint-user",
                expected_revision=regenerated_chapter.run.revision,
                candidate=chapter_r2.result.candidate.model_copy(
                    update={"title": "作者修订后的第一章"}
                ),
                edit_summary="明确章节标题",
            ),
        )
        self.assertEqual(updated_chapter.item.candidate_revision, 3)
        chapter_diff = self.service.diff_chapter_candidate_revisions(
            self.novel_id,
            ready.run_id,
            "blueprint-user",
            compilation_revision=1,
            chapter_number=1,
            from_candidate_revision=2,
            to_candidate_revision=3,
        )
        self.assertGreater(chapter_diff.total_change_count, 0)
        self.assertFalse(chapter_diff.requires_chapter_regeneration)
        restored_chapter = self.service.restore_chapter_candidate_revision(
            self.novel_id,
            ready.run_id,
            compilation_revision=1,
            chapter_number=1,
            candidate_revision=2,
            request=BlueprintCandidateRestoreRequest(
                user_id="blueprint-user",
                expected_revision=updated_chapter.run.revision,
                edit_summary="恢复章节首版",
            ),
        )
        self.assertEqual(restored_chapter.item.candidate_revision, 4)
        self.assertEqual(
            restored_chapter.item.restored_from_candidate_revision,
            2,
        )
        chapter_history = self.service.list_chapter_candidate_history(
            self.novel_id,
            ready.run_id,
            "blueprint-user",
            compilation_revision=1,
            chapter_number=1,
        )
        self.assertEqual(
            [item.candidate_revision for item in chapter_history],
            [4, 3, 2, 1],
        )
        self.assertTrue(chapter_r1.result.persisted is False)
        self.assertEqual(self.novels.list_story_arcs(self.novel_id), [])
        self.assertEqual(self.novels.list_chapter_plans(self.novel_id), [])

    async def test_full_book_acceptance_recovers_without_duplicates(
        self,
    ) -> None:
        ready = await self.ready_run()
        saved = self.service.save_full_book_compilation(
            self.novel_id,
            ready.run_id,
            BlueprintFullBookCompilationRequest(
                user_id="blueprint-user",
                expected_revision=ready.revision,
            ),
        )
        arcs = await self.service.generate_arc_candidate_batch(
            self.novel_id,
            ready.run_id,
            BlueprintArcBatchGenerateRequest(
                user_id="blueprint-user",
                expected_revision=saved.revision,
                max_items=10,
            ),
        )
        chapters_1 = await self.service.generate_chapter_candidate_batch(
            self.novel_id,
            ready.run_id,
            BlueprintChapterBatchGenerateRequest(
                user_id="blueprint-user",
                expected_revision=arcs.run.revision,
                max_items=20,
            ),
        )
        chapters_2 = await self.service.generate_chapter_candidate_batch(
            self.novel_id,
            ready.run_id,
            BlueprintChapterBatchGenerateRequest(
                user_id="blueprint-user",
                expected_revision=chapters_1.run.revision,
                max_items=20,
            ),
        )
        with self.assertRaises(BlueprintCoverageGateError):
            self.service.accept_full_book(
                self.novel_id,
                ready.run_id,
                BlueprintFullBookAcceptRequest(
                    user_id="blueprint-user",
                    expected_revision=chapters_2.run.revision,
                ),
            )
        self.assertEqual(
            self.novels.list_story_arcs(self.novel_id),
            [],
        )

        record_item = self.workspace.record_full_book_acceptance_item
        checkpoint_failed = False

        def fail_first_arc_checkpoint(*args, **kwargs):
            nonlocal checkpoint_failed
            if kwargs["target_type"] == "story_arc" and not checkpoint_failed:
                checkpoint_failed = True
                raise RuntimeError("full-book checkpoint failure")
            return record_item(*args, **kwargs)

        self.workspace.record_full_book_acceptance_item = (
            fail_first_arc_checkpoint
        )
        with self.assertRaisesRegex(
            RuntimeError,
            "full-book checkpoint failure",
        ):
            self.service.accept_full_book(
                self.novel_id,
                ready.run_id,
                BlueprintFullBookAcceptRequest(
                    user_id="blueprint-user",
                    expected_revision=chapters_2.run.revision,
                    confirm_unresolved_requirements=True,
                ),
            )
        partial = self.service.get(
            self.novel_id,
            ready.run_id,
            "blueprint-user",
        )
        self.assertEqual(partial.status, "accepted")
        self.assertTrue(partial.acceptance_complete)
        self.assertFalse(partial.full_book_acceptance_complete)
        self.assertEqual(len(self.novels.list_story_arcs(self.novel_id)), 1)
        self.assertEqual(
            len(self.novels.list_chapter_plans(self.novel_id)),
            0,
        )

        self.workspace.record_full_book_acceptance_item = record_item
        accepted = self.service.accept_full_book(
            self.novel_id,
            ready.run_id,
            BlueprintFullBookAcceptRequest(
                user_id="blueprint-user",
                expected_revision=partial.revision,
                confirm_unresolved_requirements=True,
            ),
        )
        self.assertTrue(accepted.persisted)
        self.assertTrue(accepted.run.full_book_acceptance_complete)
        self.assertEqual(accepted.accepted_story_arc_count, 5)
        self.assertEqual(accepted.accepted_chapter_plan_count, 40)
        formal_arcs = self.novels.list_story_arcs(
            self.novel_id,
            limit=100,
        )
        formal_chapters = self.novels.list_chapter_plans(
            self.novel_id,
            limit=100,
        )
        self.assertEqual(len(formal_arcs), 5)
        self.assertEqual(len(formal_chapters), 40)
        formal_arc_ids = {arc.arc_id for arc in formal_arcs}
        self.assertTrue(
            all(chapter.arc_id in formal_arc_ids for chapter in formal_chapters)
        )
        self.assertTrue(
            all(
                chapter.metadata.get(
                    "novelforge_blueprint_full_book_acceptance"
                )
                for chapter in formal_chapters
            )
        )
        entities = self.novels.list_entities(self.novel_id, limit=100)
        entity_ids = {entity.entity_id for entity in entities}
        self.assertIn(
            formal_chapters[0].pov_character_id,
            entity_ids,
        )
        self.assertIn(
            formal_chapters[0].scene_beats[0].location_id,
            entity_ids,
        )
        story_state_plan = self.service.story_state_service.get_current_plan(
            self.novel_id
        )
        self.assertEqual(story_state_plan.plan.plan_revision, 1)
        self.assertEqual(
            story_state_plan.plan.source.source_type,
            "full_book_blueprint",
        )
        self.assertEqual(story_state_plan.plan.source.source_id, ready.run_id)
        self.assertEqual(story_state_plan.plan.source.source_revision, 1)
        planned_character_ids = {
            entity_id
            for thread in story_state_plan.plan.threads
            for entity_id in thread.entity_ids
        }
        self.assertTrue(planned_character_ids)
        self.assertTrue(planned_character_ids.issubset(entity_ids))
        with self.workspace._connect() as conn:
            checkpoint_count = conn.execute(
                """
                SELECT COUNT(*) FROM blueprint_full_book_acceptance
                WHERE run_id = ? AND compilation_revision = 1
                """,
                (ready.run_id,),
            ).fetchone()[0]
        self.assertEqual(checkpoint_count, 45)
        idempotent = self.service.accept_full_book(
            self.novel_id,
            ready.run_id,
            BlueprintFullBookAcceptRequest(
                user_id="blueprint-user",
                expected_revision=accepted.run.revision,
                confirm_unresolved_requirements=True,
            ),
        )
        self.assertEqual(idempotent.run.revision, accepted.run.revision)
        self.assertEqual(
            len(self.novels.list_story_arcs(self.novel_id, limit=100)),
            5,
        )
        self.assertEqual(
            len(self.novels.list_chapter_plans(self.novel_id, limit=100)),
            40,
        )
        idempotent_story_state_plan = (
            self.service.story_state_service.get_current_plan(self.novel_id)
        )
        self.assertEqual(
            idempotent_story_state_plan.plan_id,
            story_state_plan.plan_id,
        )
        self.assertEqual(idempotent_story_state_plan.plan.plan_revision, 1)

    async def test_candidate_update_rejects_broken_character_reference(
        self,
    ) -> None:
        ready = await self.ready_run()
        candidate = ready.novel_plan_result.candidate
        broken_arc = candidate.character_arcs[0].model_copy(
            update={
                "character_id": "missing-character",
                "character_name": "不存在的人",
            }
        )
        broken = candidate.model_copy(
            update={"character_arcs": [broken_arc]}
        )

        with self.assertRaisesRegex(
            BlueprintCandidateValidationError,
            "cannot be matched",
        ):
            self.service.update_candidate(
                self.novel_id,
                ready.run_id,
                BlueprintCandidateUpdateRequest(
                    user_id="blueprint-user",
                    expected_revision=ready.revision,
                    novel_plan=broken,
                ),
            )
        unchanged = self.service.get(
            self.novel_id,
            ready.run_id,
            "blueprint-user",
        )
        self.assertEqual(unchanged.revision, ready.revision)
        self.assertEqual(
            unchanged.novel_plan_result.candidate,
            candidate,
        )

    async def test_story_candidate_edit_feeds_novel_plan_generation(
        self,
    ) -> None:
        created = self.service.create(self.novel_id, self.request()).run
        with_bible = await self.service.resume(
            self.novel_id,
            created.run_id,
            BlueprintRunControlRequest(
                user_id="blueprint-user",
                expected_revision=created.revision,
            ),
        )
        candidate = with_bible.story_bible_result.candidate
        edited = candidate.model_copy(
            update={
                "world": candidate.world.model_copy(
                    update={"atmosphere": "雨夜、空站与冷色灯光"}
                )
            }
        )
        saved = self.service.update_candidate(
            self.novel_id,
            with_bible.run_id,
            BlueprintCandidateUpdateRequest(
                user_id="blueprint-user",
                expected_revision=with_bible.revision,
                story_bible=edited,
            ),
        )
        self.assertEqual(saved.status, "pending_novel_plan")
        self.assertIsNone(saved.coverage)

        await self.service.resume(
            self.novel_id,
            saved.run_id,
            BlueprintRunControlRequest(
                user_id="blueprint-user",
                expected_revision=saved.revision,
            ),
        )
        self.assertEqual(
            self.planner_service.calls[-1][1].world.atmosphere,
            "雨夜、空站与冷色灯光",
        )

    async def test_aggregate_accept_rebinds_and_is_idempotent(self) -> None:
        ready = await self.ready_run(idempotency_key="accept-main")
        accepted = self.service.accept(
            self.novel_id,
            ready.run_id,
            BlueprintAcceptRequest(
                user_id="blueprint-user",
                expected_revision=ready.revision,
                confirm_unresolved_requirements=True,
            ),
        )
        self.assertEqual(accepted.status, "accepted")
        self.assertTrue(accepted.authoritative_persisted)
        self.assertTrue(accepted.acceptance_complete)
        self.assertFalse(accepted.is_stale)
        self.assertEqual(
            accepted.accepted_story_bible_revision,
            ready.source_revisions.story_bible_revision + 2,
        )
        self.assertEqual(
            accepted.accepted_novel_plan_revision,
            ready.source_revisions.novel_plan_revision + 1,
        )

        bible = self.novels.get_story_bible(self.novel_id)
        plan = self.novels.get_novel_plan(self.novel_id)
        self.assertEqual(
            plan.source_story_bible_revision,
            bible.revision,
        )
        self.assertEqual(
            self.story_service.accept_calls[0]
            .candidate.metadata["novelforge_blueprint_acceptance"]
            ["run_id"],
            ready.run_id,
        )
        self.assertEqual(
            self.planner_service.accept_calls[0]
            .source_revisions.story_bible_revision,
            bible.revision,
        )
        entity_id = bible.characters[0]["entity_id"]
        self.assertEqual(plan.character_arcs[0].character_id, entity_id)
        self.assertEqual(plan.main_plot[0].character_ids, [entity_id])

        repeated = self.service.accept(
            self.novel_id,
            ready.run_id,
            BlueprintAcceptRequest(
                user_id="blueprint-user",
                expected_revision=accepted.revision,
            ),
        )
        self.assertEqual(repeated.revision, accepted.revision)
        self.assertEqual(len(self.story_service.accept_calls), 1)
        self.assertEqual(len(self.planner_service.accept_calls), 1)
        self.assertEqual(
            self.novels.get_story_bible(self.novel_id).revision,
            bible.revision,
        )
        self.assertEqual(
            self.novels.get_novel_plan(self.novel_id).revision,
            plan.revision,
        )
        with self.assertRaises(BlueprintRunConflictError):
            self.service.cancel(
                self.novel_id,
                ready.run_id,
                BlueprintRunControlRequest(
                    user_id="blueprint-user",
                    expected_revision=accepted.revision,
                ),
            )

    async def test_accept_requires_unresolved_confirmation(self) -> None:
        ready = await self.ready_run()
        with self.assertRaisesRegex(
            RuntimeError,
            "explicit confirmation",
        ):
            self.service.accept(
                self.novel_id,
                ready.run_id,
                BlueprintAcceptRequest(
                    user_id="blueprint-user",
                    expected_revision=ready.revision,
                ),
            )
        unchanged = self.service.get(
            self.novel_id,
            ready.run_id,
            "blueprint-user",
        )
        self.assertEqual(unchanged.status, "ready")
        self.assertEqual(unchanged.revision, ready.revision)
        self.assertFalse(unchanged.authoritative_persisted)

    async def test_accept_rejects_unaligned_plan_character(self) -> None:
        planner = FakePlannerService(
            self.novels,
            unresolved_character=True,
        )
        service = BlueprintRunService(
            storage=self.workspace,
            novel_service=self.novels,
            story_bible_service=self.story_service,
            planner_service=planner,
        )
        created = service.create(self.novel_id, self.request()).run
        with_bible = await service.resume(
            self.novel_id,
            created.run_id,
            BlueprintRunControlRequest(
                user_id="blueprint-user",
                expected_revision=created.revision,
            ),
        )
        ready = await service.resume(
            self.novel_id,
            created.run_id,
            BlueprintRunControlRequest(
                user_id="blueprint-user",
                expected_revision=with_bible.revision,
            ),
        )
        with self.assertRaisesRegex(
            BlueprintRunConflictError,
            "cannot be aligned",
        ):
            service.accept(
                self.novel_id,
                ready.run_id,
                BlueprintAcceptRequest(
                    user_id="blueprint-user",
                    expected_revision=ready.revision,
                    confirm_unresolved_requirements=True,
                ),
            )
        partial = service.get(
            self.novel_id,
            ready.run_id,
            "blueprint-user",
        )
        self.assertEqual(
            partial.status,
            "pending_novel_plan_acceptance",
        )
        self.assertTrue(partial.authoritative_persisted)
        self.assertEqual(
            self.novels.get_novel_plan(self.novel_id).revision,
            ready.source_revisions.novel_plan_revision,
        )

    async def test_active_acceptance_lease_blocks_duplicate(self) -> None:
        ready = await self.ready_run()
        claimed, _operation_id, stage = self.workspace.claim_acceptance(
            self.novel_id,
            ready.run_id,
            "blueprint-user",
            expected_revision=ready.revision,
        )
        self.assertEqual(stage, "story_bible")
        self.assertEqual(claimed.status, "accepting_story_bible")
        with self.assertRaises(BlueprintRunConflictError):
            self.service.accept(
                self.novel_id,
                ready.run_id,
                BlueprintAcceptRequest(
                    user_id="blueprint-user",
                    expected_revision=claimed.revision,
                    confirm_unresolved_requirements=True,
                ),
            )
        self.assertEqual(len(self.story_service.accept_calls), 0)

    async def test_ready_accept_rejects_changed_sources(self) -> None:
        ready = await self.ready_run()
        self.novels.update_book_brief(
            self.novel_id,
            BookBriefUpdate(
                expected_project_revision=(
                    ready.source_revisions.project_revision
                ),
                audience="成年读者",
            ),
        )
        with self.assertRaises(BlueprintSourceStaleError):
            self.service.accept(
                self.novel_id,
                ready.run_id,
                BlueprintAcceptRequest(
                    user_id="blueprint-user",
                    expected_revision=ready.revision,
                    confirm_unresolved_requirements=True,
                ),
            )
        failed = self.service.get(
            self.novel_id,
            ready.run_id,
            "blueprint-user",
        )
        self.assertEqual(failed.status, "ready")
        self.assertTrue(failed.is_stale)
        self.assertEqual(len(self.story_service.accept_calls), 0)

    def test_workspace_schema_upgrade_adds_acceptance_columns(self) -> None:
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        try:
            conn.execute(
                """
                CREATE TABLE blueprint_runs (
                    run_id TEXT PRIMARY KEY
                )
                """
            )
            conn.execute(
                "CREATE TABLE blueprint_arc_candidates (dummy TEXT)"
            )
            conn.execute(
                "CREATE TABLE blueprint_chapter_candidates (dummy TEXT)"
            )
            BlueprintRunStorage._ensure_columns(conn)
            columns = {
                row["name"]
                for row in conn.execute(
                    "PRAGMA table_info(blueprint_runs)"
                ).fetchall()
            }
            arc_columns = {
                row["name"]
                for row in conn.execute(
                    "PRAGMA table_info(blueprint_arc_candidates)"
                ).fetchall()
            }
            chapter_columns = {
                row["name"]
                for row in conn.execute(
                    "PRAGMA table_info(blueprint_chapter_candidates)"
                ).fetchall()
            }
        finally:
            conn.close()
        self.assertIn("accepted_story_bible_revision", columns)
        self.assertIn("accepted_novel_plan_revision", columns)
        self.assertIn("accepted_at", columns)
        self.assertIn("candidate_revision", columns)
        self.assertIn("full_book_compilation_revision", columns)
        self.assertIn("full_book_acceptance_complete", columns)
        self.assertIn("accepted_story_arc_count", columns)
        self.assertIn("accepted_chapter_plan_count", columns)
        self.assertIn("restored_from_candidate_revision", arc_columns)
        self.assertIn("edit_summary", arc_columns)
        self.assertIn("restored_from_candidate_revision", chapter_columns)
        self.assertIn("edit_summary", chapter_columns)

    async def test_accept_recovers_after_authority_write(self) -> None:
        ready = await self.ready_run()
        complete_acceptance = self.workspace.complete_acceptance
        failed = False

        def fail_story_checkpoint(*args, **kwargs):
            nonlocal failed
            if kwargs["stage"] == "story_bible" and not failed:
                failed = True
                raise RuntimeError("workspace checkpoint failed")
            return complete_acceptance(*args, **kwargs)

        self.workspace.complete_acceptance = fail_story_checkpoint
        with self.assertRaisesRegex(
            RuntimeError,
            "workspace checkpoint failed",
        ):
            self.service.accept(
                self.novel_id,
                ready.run_id,
                BlueprintAcceptRequest(
                    user_id="blueprint-user",
                    expected_revision=ready.revision,
                    confirm_unresolved_requirements=True,
                ),
            )

        partial = self.service.get(
            self.novel_id,
            ready.run_id,
            "blueprint-user",
        )
        self.assertEqual(partial.status, "ready")
        self.assertTrue(partial.is_stale)
        self.assertEqual(len(self.story_service.accept_calls), 1)

        recovered = self.service.accept(
            self.novel_id,
            ready.run_id,
            BlueprintAcceptRequest(
                user_id="blueprint-user",
                expected_revision=partial.revision,
                confirm_unresolved_requirements=True,
            ),
        )
        self.assertEqual(recovered.status, "accepted")
        self.assertEqual(len(self.story_service.accept_calls), 1)
        self.assertEqual(len(self.planner_service.accept_calls), 1)

    async def test_accept_recovers_after_plan_checkpoint_failure(self) -> None:
        ready = await self.ready_run()
        complete_acceptance = self.workspace.complete_acceptance
        failed = False

        def fail_plan_checkpoint(*args, **kwargs):
            nonlocal failed
            if kwargs["stage"] == "novel_plan" and not failed:
                failed = True
                raise RuntimeError("plan checkpoint failed")
            return complete_acceptance(*args, **kwargs)

        self.workspace.complete_acceptance = fail_plan_checkpoint
        with self.assertRaisesRegex(
            RuntimeError,
            "plan checkpoint failed",
        ):
            self.service.accept(
                self.novel_id,
                ready.run_id,
                BlueprintAcceptRequest(
                    user_id="blueprint-user",
                    expected_revision=ready.revision,
                    confirm_unresolved_requirements=True,
                ),
            )

        partial = self.service.get(
            self.novel_id,
            ready.run_id,
            "blueprint-user",
        )
        self.assertEqual(
            partial.status,
            "pending_novel_plan_acceptance",
        )
        self.assertTrue(partial.authoritative_persisted)
        self.assertTrue(partial.is_stale)
        self.assertEqual(len(self.story_service.accept_calls), 1)
        self.assertEqual(len(self.planner_service.accept_calls), 1)

        recovered = self.service.accept(
            self.novel_id,
            ready.run_id,
            BlueprintAcceptRequest(
                user_id="blueprint-user",
                expected_revision=partial.revision,
            ),
        )
        self.assertEqual(recovered.status, "accepted")
        self.assertEqual(len(self.story_service.accept_calls), 1)
        self.assertEqual(len(self.planner_service.accept_calls), 1)

    async def test_two_resumes_build_candidate_without_authority_writes(self) -> None:
        before_project = self.novels.get_project(self.novel_id)
        before_bible = self.novels.get_story_bible(self.novel_id)
        before_plan = self.novels.get_novel_plan(self.novel_id)

        created = self.service.create(
            self.novel_id,
            self.request(),
            idempotency_key="blueprint-main",
        )
        self.assertFalse(created.deduplicated)
        self.assertEqual(created.run.status, "pending_story_bible")
        self.assertFalse(created.run.authoritative_persisted)

        with_bible = await self.service.resume(
            self.novel_id,
            created.run.run_id,
            BlueprintRunControlRequest(
                user_id="blueprint-user",
                expected_revision=created.run.revision,
            ),
        )
        self.assertEqual(with_bible.status, "pending_novel_plan")
        self.assertEqual(with_bible.revision, 3)
        self.assertIsNotNone(with_bible.story_bible_result)

        reopened_storage = (
            self.workspace
            if self.memory_mode
            else BlueprintRunStorage(self.workspace_path)
        )
        reopened = BlueprintRunService(
            storage=reopened_storage,
            novel_service=self.novels,
            story_bible_service=self.story_service,
            planner_service=self.planner_service,
        )
        recovered = reopened.get(
            self.novel_id,
            created.run.run_id,
            "blueprint-user",
        )
        self.assertEqual(recovered.status, "pending_novel_plan")

        ready = await reopened.resume(
            self.novel_id,
            created.run.run_id,
            BlueprintRunControlRequest(
                user_id="blueprint-user",
                expected_revision=recovered.revision,
            ),
        )
        self.assertEqual(ready.status, "ready")
        self.assertEqual(ready.revision, 5)
        self.assertIsNotNone(ready.candidate)
        self.assertEqual(ready.coverage.covered_count, 2)
        self.assertEqual(ready.coverage.unresolved_count, 1)
        self.assertFalse(ready.coverage.all_resolved)
        self.assertEqual(
            self.planner_service.calls[0][1],
            story_bible_candidate(),
        )
        self.assertEqual(
            [event.event_type for event in ready.events],
            [
                "blueprint_run_created",
                "blueprint_stage_started",
                "blueprint_stage_completed",
                "blueprint_stage_started",
                "blueprint_stage_completed",
            ],
        )

        after_project = self.novels.get_project(self.novel_id)
        after_bible = self.novels.get_story_bible(self.novel_id)
        after_plan = self.novels.get_novel_plan(self.novel_id)
        self.assertEqual(after_project.revision, before_project.revision)
        self.assertEqual(after_bible.revision, before_bible.revision)
        self.assertEqual(after_plan.revision, before_plan.revision)
        self.assertEqual(
            self.novels.list_story_arcs(self.novel_id),
            [],
        )
        self.assertEqual(
            self.novels.list_chapter_plans(self.novel_id),
            [],
        )

    async def test_changed_book_brief_marks_run_stale(self) -> None:
        created = self.service.create(
            self.novel_id,
            self.request(),
        ).run
        self.novels.update_book_brief(
            self.novel_id,
            BookBriefUpdate(
                expected_project_revision=2,
                audience="成年读者",
            ),
        )
        stale = self.service.get(
            self.novel_id,
            created.run_id,
            "blueprint-user",
        )
        self.assertTrue(stale.is_stale)
        self.assertEqual(stale.stale_reasons, ["project_revision"])
        with self.assertRaises(BlueprintSourceStaleError):
            await self.service.resume(
                self.novel_id,
                created.run_id,
                BlueprintRunControlRequest(
                    user_id="blueprint-user",
                    expected_revision=created.revision,
                ),
            )

    async def test_failed_stage_is_retryable(self) -> None:
        service = BlueprintRunService(
            storage=self.workspace,
            novel_service=self.novels,
            story_bible_service=FailingOnceStoryBibleService(self.novels),
            planner_service=self.planner_service,
        )
        created = service.create(
            self.novel_id,
            self.request(),
        ).run
        with self.assertRaisesRegex(RuntimeError, "temporary model failure"):
            await service.resume(
                self.novel_id,
                created.run_id,
                BlueprintRunControlRequest(
                    user_id="blueprint-user",
                    expected_revision=1,
                ),
            )
        failed = service.get(
            self.novel_id,
            created.run_id,
            "blueprint-user",
        )
        self.assertEqual(failed.status, "pending_story_bible")
        self.assertEqual(failed.revision, 3)
        self.assertIn("temporary model failure", failed.error)
        recovered = await service.resume(
            self.novel_id,
            created.run_id,
            BlueprintRunControlRequest(
                user_id="blueprint-user",
                expected_revision=failed.revision,
            ),
        )
        self.assertEqual(recovered.status, "pending_novel_plan")

    def test_active_stage_lease_blocks_duplicate_generation(self) -> None:
        created = self.service.create(
            self.novel_id,
            self.request(),
        ).run
        claimed, _operation_id, stage = self.workspace.claim_stage(
            self.novel_id,
            created.run_id,
            "blueprint-user",
            expected_revision=created.revision,
        )
        self.assertEqual(stage, "story_bible")
        self.assertEqual(claimed.status, "generating_story_bible")
        with self.assertRaises(BlueprintRunConflictError):
            self.workspace.claim_stage(
                self.novel_id,
                created.run_id,
                "blueprint-user",
                expected_revision=claimed.revision,
            )

    def test_idempotency_owner_isolation_and_cancel(self) -> None:
        first = self.service.create(
            self.novel_id,
            self.request(),
            idempotency_key="same-request",
        )
        duplicate = self.service.create(
            self.novel_id,
            self.request(),
            idempotency_key="same-request",
        )
        self.assertTrue(duplicate.deduplicated)
        self.assertEqual(duplicate.run.run_id, first.run.run_id)
        with self.assertRaises(BlueprintRunConflictError):
            self.service.create(
                self.novel_id,
                self.request(instruction="different"),
                idempotency_key="same-request",
            )
        with self.assertRaises(BlueprintOwnerConflictError):
            self.service.create(
                self.novel_id,
                self.request(user_id="other-user"),
            )
        with self.assertRaises(BlueprintRunNotFoundError):
            self.service.get(
                self.novel_id,
                first.run.run_id,
                "other-user",
            )

        cancelled = self.service.cancel(
            self.novel_id,
            first.run.run_id,
            BlueprintRunControlRequest(
                user_id="blueprint-user",
                expected_revision=first.run.revision,
            ),
        )
        self.assertEqual(cancelled.status, "cancelled")
        self.assertEqual(cancelled.revision, 2)

    async def test_api_handlers_and_openapi_contract(self) -> None:
        app = FastAPI()
        app.include_router(blueprint_api.router, prefix="/api/v1")
        paths = app.openapi()["paths"]
        self.assertIn(
            "/api/v1/novels/{novel_id}/blueprints/runs",
            paths,
        )
        self.assertIn(
            (
                "/api/v1/novels/{novel_id}/blueprints/"
                "runs/{run_id}/resume"
            ),
            paths,
        )
        self.assertIn(
            (
                "/api/v1/novels/{novel_id}/blueprints/"
                "runs/{run_id}/accept"
            ),
            paths,
        )
        candidate_path = (
            "/api/v1/novels/{novel_id}/blueprints/"
            "runs/{run_id}/candidate"
        )
        self.assertIn(candidate_path, paths)
        self.assertIn("patch", paths[candidate_path])
        revalidate_path = (
            "/api/v1/novels/{novel_id}/blueprints/"
            "runs/{run_id}/revalidate"
        )
        self.assertIn(revalidate_path, paths)
        self.assertIn("post", paths[revalidate_path])
        history_path = (
            "/api/v1/novels/{novel_id}/blueprints/"
            "runs/{run_id}/candidate/revisions"
        )
        diff_path = history_path + "/diff"
        revision_path = history_path + "/{candidate_revision}"
        restore_path = revision_path + "/restore"
        impact_path = (
            "/api/v1/novels/{novel_id}/blueprints/"
            "runs/{run_id}/candidate/impact"
        )
        self.assertIn(impact_path, paths)
        self.assertIn("get", paths[impact_path])
        advisory_path = (
            "/api/v1/novels/{novel_id}/blueprints/"
            "runs/{run_id}/candidate/coverage-advisory"
        )
        self.assertIn(advisory_path, paths)
        self.assertIn("post", paths[advisory_path])
        compilation_path = (
            "/api/v1/novels/{novel_id}/blueprints/"
            "runs/{run_id}/candidate/full-book-compilation"
        )
        self.assertIn(compilation_path, paths)
        self.assertIn("get", paths[compilation_path])
        self.assertIn("post", paths[compilation_path])
        arc_candidates_path = (
            "/api/v1/novels/{novel_id}/blueprints/"
            "runs/{run_id}/candidate/story-arcs"
        )
        arc_batch_path = arc_candidates_path + "/generate-batch"
        self.assertIn(arc_candidates_path, paths)
        self.assertIn("get", paths[arc_candidates_path])
        self.assertIn(arc_batch_path, paths)
        self.assertIn("post", paths[arc_batch_path])
        arc_item_path = arc_candidates_path + "/{volume_number}/{arc_number}"
        arc_history_path = arc_item_path + "/revisions"
        self.assertIn(arc_item_path, paths)
        self.assertIn("patch", paths[arc_item_path])
        self.assertIn(arc_history_path, paths)
        self.assertIn("get", paths[arc_history_path])
        self.assertIn(arc_history_path + "/diff", paths)
        self.assertIn("get", paths[arc_history_path + "/diff"])
        self.assertIn(
            arc_history_path + "/{candidate_revision}/restore",
            paths,
        )
        chapter_candidates_path = (
            "/api/v1/novels/{novel_id}/blueprints/"
            "runs/{run_id}/candidate/chapters"
        )
        chapter_batch_path = chapter_candidates_path + "/generate-batch"
        self.assertIn(chapter_candidates_path, paths)
        self.assertIn("get", paths[chapter_candidates_path])
        self.assertIn(chapter_batch_path, paths)
        self.assertIn("post", paths[chapter_batch_path])
        chapter_item_path = chapter_candidates_path + "/{chapter_number}"
        chapter_history_path = chapter_item_path + "/revisions"
        self.assertIn(chapter_item_path, paths)
        self.assertIn("patch", paths[chapter_item_path])
        self.assertIn(chapter_history_path, paths)
        self.assertIn("get", paths[chapter_history_path])
        self.assertIn(chapter_history_path + "/diff", paths)
        self.assertIn("get", paths[chapter_history_path + "/diff"])
        self.assertIn(
            chapter_history_path + "/{candidate_revision}/restore",
            paths,
        )
        full_validation_path = (
            "/api/v1/novels/{novel_id}/blueprints/"
            "runs/{run_id}/candidate/full-book-validation"
        )
        self.assertIn(full_validation_path, paths)
        self.assertIn("get", paths[full_validation_path])
        full_acceptance_path = (
            "/api/v1/novels/{novel_id}/blueprints/"
            "runs/{run_id}/accept-full-book"
        )
        self.assertIn(full_acceptance_path, paths)
        self.assertIn("post", paths[full_acceptance_path])
        self.assertIn(history_path, paths)
        self.assertIn("get", paths[history_path])
        self.assertIn(diff_path, paths)
        self.assertIn("get", paths[diff_path])
        self.assertIn(revision_path, paths)
        self.assertIn("get", paths[revision_path])
        self.assertIn(restore_path, paths)
        self.assertIn("post", paths[restore_path])

        original = blueprint_api.service
        blueprint_api.service = self.service
        try:
            created_response = await blueprint_api.create_blueprint_run(
                self.novel_id,
                self.request(),
                idempotency_key="api-blueprint",
            )
            created = created_response.data.run
            listed = await blueprint_api.list_blueprint_runs(
                self.novel_id,
                user_id="blueprint-user",
                limit=100,
            )
            self.assertEqual(len(listed.data), 1)
            resumed = await blueprint_api.resume_blueprint_run(
                self.novel_id,
                created.run_id,
                BlueprintRunControlRequest(
                    user_id="blueprint-user",
                    expected_revision=created.revision,
                ),
            )
            self.assertEqual(
                resumed.data.status,
                "pending_novel_plan",
            )
            with self.assertRaises(HTTPException) as caught:
                await blueprint_api.resume_blueprint_run(
                    self.novel_id,
                    created.run_id,
                    BlueprintRunControlRequest(
                        user_id="blueprint-user",
                        expected_revision=created.revision,
                    ),
                )
            self.assertEqual(caught.exception.status_code, 409)

            ready_response = await blueprint_api.resume_blueprint_run(
                self.novel_id,
                created.run_id,
                BlueprintRunControlRequest(
                    user_id="blueprint-user",
                    expected_revision=resumed.data.revision,
                ),
            )
            ready = ready_response.data
            self.service.embedding_client = FakeEmbeddingClient()
            advisory_response = (
                await blueprint_api.run_blueprint_semantic_coverage_advisory(
                    self.novel_id,
                    created.run_id,
                    BlueprintSemanticAdvisoryRequest(
                        user_id="blueprint-user",
                        similarity_threshold=0.8,
                    ),
                )
            )
            self.assertTrue(advisory_response.data.advisory_only)
            compilation_response = await blueprint_api.compile_blueprint_full_book(
                self.novel_id,
                created.run_id,
                user_id="blueprint-user",
                preferred_arc_chapter_count=8,
                fallback_chapter_word_count=3000,
                tolerance_ratio=0.05,
            )
            self.assertEqual(compilation_response.data.chapter_count, 40)
            saved_compilation_response = (
                await blueprint_api.save_blueprint_full_book_compilation(
                    self.novel_id,
                    created.run_id,
                    BlueprintFullBookCompilationRequest(
                        user_id="blueprint-user",
                        expected_revision=ready.revision,
                    ),
                )
            )
            ready = saved_compilation_response.data
            self.assertEqual(ready.full_book_compilation_revision, 1)
            self.assertFalse(
                ready.full_book_compilation_artifact.is_stale
            )
            arc_batch_response = (
                await blueprint_api.generate_blueprint_arc_candidate_batch(
                    self.novel_id,
                    created.run_id,
                    BlueprintArcBatchGenerateRequest(
                        user_id="blueprint-user",
                        expected_revision=ready.revision,
                        max_items=1,
                    ),
                )
            )
            ready = arc_batch_response.data.run
            self.assertEqual(arc_batch_response.data.ready_count, 1)
            arc_list_response = (
                await blueprint_api.list_blueprint_arc_candidates(
                    self.novel_id,
                    created.run_id,
                    user_id="blueprint-user",
                    compilation_revision=None,
                )
            )
            self.assertEqual(len(arc_list_response.data), 1)
            chapter_batch_response = (
                await blueprint_api.generate_blueprint_chapter_candidate_batch(
                    self.novel_id,
                    created.run_id,
                    BlueprintChapterBatchGenerateRequest(
                        user_id="blueprint-user",
                        expected_revision=ready.revision,
                        max_items=1,
                    ),
                )
            )
            ready = chapter_batch_response.data.run
            self.assertEqual(chapter_batch_response.data.ready_count, 1)
            chapter_list_response = (
                await blueprint_api.list_blueprint_chapter_candidates(
                    self.novel_id,
                    created.run_id,
                    user_id="blueprint-user",
                    compilation_revision=None,
                )
            )
            self.assertEqual(len(chapter_list_response.data), 1)
            validation_response = (
                await blueprint_api.validate_blueprint_full_book(
                    self.novel_id,
                    created.run_id,
                    user_id="blueprint-user",
                )
            )
            self.assertFalse(validation_response.data.acceptance_allowed)
            with self.assertRaises(HTTPException) as full_accept_conflict:
                await blueprint_api.accept_blueprint_full_book(
                    self.novel_id,
                    created.run_id,
                    BlueprintFullBookAcceptRequest(
                        user_id="blueprint-user",
                        expected_revision=ready.revision,
                        confirm_unresolved_requirements=True,
                    ),
                )
            self.assertEqual(full_accept_conflict.exception.status_code, 409)
            impact_response = (
                await blueprint_api.get_blueprint_acceptance_impact(
                    self.novel_id,
                    created.run_id,
                    user_id="blueprint-user",
                )
            )
            self.assertTrue(impact_response.data.acceptance_allowed)
            history_response = (
                await blueprint_api.list_blueprint_candidate_revisions(
                    self.novel_id,
                    created.run_id,
                    user_id="blueprint-user",
                    limit=100,
                )
            )
            self.assertEqual(
                [item.candidate_revision for item in history_response.data],
                [2, 1],
            )
            detail_response = (
                await blueprint_api.get_blueprint_candidate_revision(
                    self.novel_id,
                    created.run_id,
                    2,
                    user_id="blueprint-user",
                )
            )
            self.assertTrue(detail_response.data.is_complete)
            diff_response = (
                await blueprint_api.diff_blueprint_candidate_revisions(
                    self.novel_id,
                    created.run_id,
                    user_id="blueprint-user",
                    from_candidate_revision=1,
                    to_candidate_revision=2,
                    max_changes=500,
                )
            )
            self.assertTrue(diff_response.data.impact.novel_plan_changed)
            plan_candidate = ready.novel_plan_result.candidate
            updated_response = await blueprint_api.update_blueprint_candidate(
                self.novel_id,
                created.run_id,
                BlueprintCandidateUpdateRequest(
                    user_id="blueprint-user",
                    expected_revision=ready.revision,
                    novel_plan=plan_candidate.model_copy(
                        update={"central_question": "谁抹除了零号站？"}
                    ),
                    edit_summary="明确核心问题",
                ),
            )
            self.assertEqual(
                updated_response.data.revision,
                ready.revision + 1,
            )
            restored_response = (
                await blueprint_api.restore_blueprint_candidate_revision(
                    self.novel_id,
                    created.run_id,
                    2,
                    BlueprintCandidateRestoreRequest(
                        user_id="blueprint-user",
                        expected_revision=updated_response.data.revision,
                    ),
                )
            )
            self.assertEqual(
                restored_response.data.candidate_revision,
                4,
            )
            revalidated_response = (
                await blueprint_api.revalidate_blueprint_candidate(
                    self.novel_id,
                    created.run_id,
                    BlueprintRunControlRequest(
                        user_id="blueprint-user",
                        expected_revision=restored_response.data.revision,
                    ),
                )
            )
            with self.assertRaises(HTTPException) as accept_conflict:
                await blueprint_api.accept_blueprint_run(
                    self.novel_id,
                    created.run_id,
                    BlueprintAcceptRequest(
                        user_id="blueprint-user",
                        expected_revision=revalidated_response.data.revision,
                    ),
                )
            self.assertEqual(accept_conflict.exception.status_code, 409)
            accepted_response = await blueprint_api.accept_blueprint_run(
                self.novel_id,
                created.run_id,
                BlueprintAcceptRequest(
                    user_id="blueprint-user",
                    expected_revision=revalidated_response.data.revision,
                    confirm_unresolved_requirements=True,
                ),
            )
            self.assertEqual(accepted_response.data.status, "accepted")
        finally:
            blueprint_api.service = original


if __name__ == "__main__":
    unittest.main()
