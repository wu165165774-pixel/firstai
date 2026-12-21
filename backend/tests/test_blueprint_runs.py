from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tempfile
import unittest

from contextlib import contextmanager
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from fastapi import FastAPI, HTTPException

from app.api.v1 import blueprints as blueprint_api
from app.agents.schemas import AgentResult
from app.blueprints.critic_advisory import (
    BlueprintCoverageCriticService,
    BlueprintCriticAdvisoryRequest,
)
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
    BlueprintRunEvent,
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
    StoryBibleCharacterCandidate,
    StoryBibleGenerateResult,
    StoryBibleSourceRevisions,
)
from app.story_bible_generation.parser import StoryBibleOutputError
from app.story_bible_generation.grounding_review import (
    StoryBibleGroundingReviewError,
    StoryBibleGroundingReviewFinding,
    StoryBibleGroundingReviewReport,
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
                "constraint": (
                    "调查只能观察、拍摄、扫描或比对证据，"
                    "不得修改、移动或制造证据。"
                ),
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
            model=request.model or "deepseek-test",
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
        planned_total_chapters=None,
        prior_chapter_closings=None,
        source_author_instruction=None,
        source_book_brief=None,
        fixed_chapter_words=None,
    ):
        if request.target in {"story_arc", "chapter_plan"} and (
                source_book_brief is None or source_book_brief.novel_id != novel_id):
            raise AssertionError("Missing frozen author requirements for downstream planner.")
        self.calls.append(
            (
                request,
                story_bible_candidate,
                novel_plan_candidate,
                existing_story_arc_candidates,
                story_arc_candidate,
                nearby_chapter_plan_candidates,
                planned_total_chapters,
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
                    closing_state=f"第{allocation['target_chapter_end']}章的新证据迫使主角改变策略。",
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
                model=request.model or "deepseek-test",
                metadata={"fake": True},
                persisted=False,
            )
        if request.target == "chapter_plan":
            instruction = json.loads(request.instruction)
            if set(prior_chapter_closings or {}) != set(range(1, request.chapter_number)):
                raise AssertionError("Missing closing state from earlier fresh chapter candidates.")
            allocation = instruction["fixed_allocation"]
            if fixed_chapter_words != allocation["target_word_count"]:
                raise AssertionError("Chapter planner did not receive the compiled budget")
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
                    opening_state=(
                        f"第{request.chapter_number}章开始时，"
                        "主角面对一条尚未验证的线索。"
                    ),
                    closing_state=(
                        f"第{request.chapter_number}章结束时，"
                        "主角取得新证据并承担对应后果。"
                    ),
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
                model=request.model or "deepseek-test",
                metadata={"fake": True},
                persisted=False,
            )
        return PlannerGenerateResult(
            target="novel_plan",
            candidate=NovelPlanCandidate(
                story_premise="记者调查零号站。",
                core_conflict="证据被掌权者抹除。",
                themes=["合理反转", "责任"],
                volume_plans=[
                    {
                        "volume_number": 1,
                        "title": "完整调查",
                        "target_word_count": project.target_word_count,
                    }
                ],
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
                model=request.model or "deepseek-test",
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


class InvalidStoryBibleCandidateService(FakeStoryBibleService):
    async def generate(self, novel_id, request):
        result = await super().generate(novel_id, request)
        candidate = result.candidate.model_copy(
            update={
                "world": result.candidate.world.model_copy(
                    update={"technology_or_magic": ["录音设备"]}
                )
            }
        )
        return result.model_copy(update={"candidate": candidate})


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

    def test_story_bible_prompt_adds_evidence_rule_only_for_matching_brief(self):
        run = self.service.create(
            self.novel_id,
            self.request(),
        ).run
        ordinary_prompt = self.service._compiled_instruction(
            run,
            target="story_bible",
        )
        self.assertNotIn("物证公平推理", ordinary_prompt)

        project = self.novels.get_project(self.novel_id)
        self.novels.update_book_brief(
            self.novel_id,
            BookBriefUpdate(
                expected_project_revision=project.revision,
                constraints=["核心谜底必须通过物证与证词交叉核验。"],
            ),
        )
        evidence_run = self.service.create(
            self.novel_id,
            self.request(),
        ).run
        evidence_prompt = self.service._compiled_instruction(
            evidence_run,
            target="story_bible",
        )
        self.assertIn("物证公平推理", evidence_prompt)
        self.assertIn("非侵入式规则写入 rules", evidence_prompt)
        self.assertIn("可选提案不得", evidence_prompt)
        self.assertIn("证物 grounding 门禁会拒绝", evidence_prompt)
        self.assertNotIn("录音设备", evidence_prompt)
        self.assertNotIn("城主家族", evidence_prompt)
        self.assertIn("可以在人物 secret 和时间线 hidden_truth", evidence_prompt)
        self.assertIn("这不等于主角、公众或叙述者已掌握证据", evidence_prompt)
        self.assertIn("不能只把‘发现线索、开始调查’重复成完整时间线", evidence_prompt)
        self.assertIn("明确点名且承担叙事作用的人物", evidence_prompt)
        self.assertIn("ending_constraint 所要求的结果", evidence_prompt)
        self.assertIn("明确列出的核心对象及因果联系", evidence_prompt)
        self.assertIn("作者要求落实核对", evidence_prompt)
        self.assertIn('"requirement_id":"REQ-001"', evidence_prompt)
        self.assertIn("核心谜底必须通过物证与证词交叉核验。", evidence_prompt)
        self.assertNotIn("不得把任何人物或组织写成已确定的掩盖者", evidence_prompt)

        novel_plan_prompt = self.service._compiled_instruction(
            evidence_run,
            target="novel_plan",
        )
        self.assertIn("optional_proposals", novel_plan_prompt)
        self.assertIn("不得另造角色", novel_plan_prompt)
        self.assertIn("证物 grounding 门禁会拒绝", novel_plan_prompt)
        self.assertIn("物证被调换不自动证明", novel_plan_prompt)
        self.assertNotIn("城主家族", novel_plan_prompt)

    def test_negative_author_instruction_does_not_enable_evidence_prompt(self):
        run = self.service.create(
            self.novel_id,
            self.request(instruction="东方奇幻题材，不要添加调查或物证保全规则。"),
        ).run

        prompt = self.service._compiled_instruction(
            run,
            target="story_bible",
        )

        self.assertNotIn("物证公平推理", prompt)
        self.assertNotIn("非侵入式规则写入 rules", prompt)

    def test_novel_plan_prompt_does_not_leak_mystery_fixture_entities(self):
        run = self.service.create(
            self.novel_id,
            self.request(),
        ).run

        prompt = self.service._compiled_instruction(
            run,
            target="novel_plan",
        )

        self.assertNotIn("铜铃", prompt)
        self.assertNotIn("北门封锁令", prompt)
        self.assertNotIn("城主印", prompt)

    def test_fantasy_plan_task_does_not_introduce_mystery_events(self):
        run = self.service.create(
            self.novel_id,
            self.request(instruction="东方奇幻，星纹能力必须付出代价。"),
        ).run

        prompt = self.service._compiled_instruction(run, target="novel_plan")
        task = prompt.split("\n冻结 Book Brief：", 1)[0]

        for marker in ("物证", "调换", "调查机制", "指控", "待查问题"):
            self.assertNotIn(marker, task)
        self.assertIn("optional_proposals", task)
        self.assertIn("不得另造角色", task)
        self.assertIn("人物认知的变化须有剧情来源", task)
        self.assertIn("能力使用次数", task)
        self.assertIn("终局方案须承接已建立的规则", task)

    def test_story_bible_retry_prompt_carries_all_prior_stage_failures(self):
        run = self.service.create(
            self.novel_id,
            self.request(),
        ).run
        run = run.model_copy(
            update={
                "events": [
                    BlueprintRunEvent(
                        event_id="event-1",
                        run_id=run.run_id,
                        sequence_no=1,
                        event_type="blueprint_stage_failed",
                        payload={
                            "stage": "story_bible",
                            "error": (
                                "Story Bible candidate violates Brief grounding: "
                                "candidate introduces Brief-ungrounded evidence "
                                "term: 胶片 at world.technology_or_magic[0]"
                            ),
                            "rejected_candidate": {
                                "world": {
                                    "technology_or_magic": ["胶片"],
                                    "name": "保留候选世界",
                                }
                            },
                        },
                        created_at="2026-11-26T00:00:00Z",
                    ),
                    BlueprintRunEvent(
                        event_id="event-2",
                        run_id=run.run_id,
                        sequence_no=2,
                        event_type="blueprint_stage_failed",
                        payload={
                            "stage": "story_bible",
                            "error": "candidate introduces term: 共振",
                        },
                        created_at="2026-11-26T00:01:00Z",
                    ),
                    BlueprintRunEvent(
                        event_id="event-3",
                        run_id=run.run_id,
                        sequence_no=3,
                        event_type="blueprint_stage_failed",
                        payload={
                            "stage": "novel_plan",
                            "error": "candidate introduces term: 录音设备",
                        },
                        created_at="2026-11-26T00:02:00Z",
                    ),
                ]
            }
        )

        prompt = self.service._compiled_instruction(
            run,
            target="story_bible",
        )

        self.assertNotIn("胶片", prompt)
        self.assertIn("共振", prompt)
        self.assertNotIn("录音设备", prompt)
        self.assertIn("累计列出的全部问题", prompt)
        self.assertIn("Brief grounding 修复要求", prompt)
        self.assertIn("world.technology_or_magic[0]", prompt)
        self.assertIn("而非只改名称", prompt)
        self.assertIn("定向字段修复", prompt)
        self.assertIn("保留候选世界", prompt)
        self.assertNotIn("胶片", prompt)

    def test_story_bible_retry_prompt_limits_participants_to_canon_names(self):
        run = self.service.create(
            self.novel_id,
            self.request(),
        ).run
        run = run.model_copy(
            update={
                "events": [
                    BlueprintRunEvent(
                        event_id="event-participant-failure",
                        run_id=run.run_id,
                        sequence_no=1,
                        event_type="blueprint_stage_failed",
                        payload={
                            "stage": "story_bible",
                            "error": (
                                "Story Bible timeline participant is not listed "
                                "in characters: timeline[1].participants=市政官员"
                            ),
                            "rejected_candidate": {
                                "characters": [
                                    {"canonical_name": "沈璃"}
                                ],
                                "timeline": [
                                    {"participants": ["沈璃"]},
                                    {"participants": ["沈璃", "市政官员"]},
                                ],
                            },
                        },
                        created_at="2026-11-27T00:00:00Z",
                    )
                ]
            }
        )

        prompt = self.service._compiled_instruction(
            run,
            target="story_bible",
        )

        self.assertIn("Story Bible 参与者修复要求", prompt)
        self.assertIn("职业、群体、机构、地点和泛称", prompt)
        self.assertIn("event/cause/consequence", prompt)
        self.assertIn("timeline[1].participants", prompt)
        self.assertNotIn("市政官员\"]", prompt)

    def test_story_bible_retry_prompt_repairs_missing_brief_coverage(self):
        run = self.service.create(
            self.novel_id,
            self.request(),
        ).run
        run = run.model_copy(
            update={
                "events": [
                    BlueprintRunEvent(
                        event_id="event-story-bible-coverage-failure",
                        run_id=run.run_id,
                        sequence_no=1,
                        event_type="blueprint_stage_failed",
                        payload={
                            "stage": "story_bible",
                            "error": (
                                "Story Bible candidate omits explicit Brief "
                                "character from characters: 林昭 | Story Bible "
                                "candidate causal timeline must include at least "
                                "3 distinct events for ending anchors; found 1"
                            ),
                            "rejected_candidate": {
                                "characters": [
                                    {"canonical_name": "沈璃"},
                                ],
                                "timeline": [
                                    {"event": "开篇发现铜铃暗号。"},
                                ],
                            },
                        },
                        created_at="2026-11-27T00:00:00Z",
                    )
                ]
            }
        )

        prompt = self.service._compiled_instruction(
            run,
            target="story_bible",
        )

        self.assertIn("Story Bible 完整度修复要求", prompt)
        self.assertIn("canonical_name", prompt)
        self.assertIn("结局约束中列出的证物与记录", prompt)
        self.assertIn("world.history", prompt)

    async def test_story_bible_semantic_grounding_review_blocks_and_redacts_retry(
        self,
    ):
        project = self.novels.get_project(self.novel_id)
        self.novels.update_book_brief(
            self.novel_id,
            BookBriefUpdate(
                expected_project_revision=project.revision,
                premise="档案修复师沈雾在档案中发现一枚暗号。",
                constraints=["核心谜底必须通过物证与证词交叉核验。"],
            ),
        )
        rejected_excerpt = "所有谜底来自可验证证据"

        class BlockingGroundingReviewer:
            async def review(self, **kwargs):
                return StoryBibleGroundingReviewReport(
                    decision="review_required",
                    findings=[
                        StoryBibleGroundingReviewFinding(
                            candidate_path="world.premise",
                            candidate_excerpt=rejected_excerpt,
                            brief_path=None,
                            brief_excerpt=None,
                            severity="major",
                            issue="material canon expansion lacks a Brief source",
                            recommendation="remove or move to optional proposal",
                        )
                    ],
                    summary="A material canon expansion lacks a source.",
                    provider="qwen_local",
                    model="qwen3:8b",
                    attempts=[{"attempt": 1, "valid": True, "content": "blocking review audit"}],
                )

        service = BlueprintRunService(
            storage=self.workspace,
            novel_service=self.novels,
            story_bible_service=self.story_service,
            planner_service=self.planner_service,
            story_bible_grounding_reviewer=BlockingGroundingReviewer(),
        )
        created = service.create(
            self.novel_id,
            self.request(),
        ).run

        with self.assertRaisesRegex(
            BlueprintCandidateValidationError,
            "failed semantic grounding review",
        ):
            await service.resume(
                self.novel_id,
                created.run_id,
                BlueprintRunControlRequest(
                    user_id="blueprint-user",
                    expected_revision=created.revision,
                ),
            )

        failed = service.get(
            self.novel_id,
            created.run_id,
            "blueprint-user",
        )
        self.assertEqual(failed.status, "pending_story_bible")
        self.assertEqual(failed.candidate_revision, 0)
        self.assertIsNone(failed.story_bible_result)
        event = failed.events[-1]
        self.assertEqual(event.event_type, "blueprint_stage_failed")
        self.assertIn("findings", event.payload["error"])
        self.assertEqual(event.payload["grounding_review_attempts"][0]["content"], "blocking review audit")
        self.assertEqual(
            event.payload["rejected_candidate"]["world"]["premise"],
            "禁止系统流，所有谜底来自可验证证据。",
        )
        self.assertFalse(failed.authoritative_persisted)

        original_api_service = blueprint_api.service
        blueprint_api.service = service
        try:
            with self.assertRaises(HTTPException) as api_error:
                await blueprint_api.resume_blueprint_run(
                    self.novel_id,
                    created.run_id,
                    BlueprintRunControlRequest(
                        user_id="blueprint-user",
                        expected_revision=failed.revision,
                    ),
                )
            self.assertEqual(api_error.exception.status_code, 422)
        finally:
            blueprint_api.service = original_api_service

        retry_prompt = service._compiled_instruction(
            failed,
            target="story_bible",
        )
        self.assertIn("语义来源复核修复要求", retry_prompt)
        self.assertNotIn(rejected_excerpt, retry_prompt)
        self.assertIn('"premise":""', retry_prompt)

    async def test_invalid_grounding_attempts_survive_reopening_candidate_storage(self):
        project = self.novels.get_project(self.novel_id)
        self.novels.update_book_brief(self.novel_id, BookBriefUpdate(
            expected_project_revision=project.revision,
            premise="档案修复师沈雾在档案中发现一枚暗号。",
            constraints=["核心谜底必须通过物证与证词交叉核验。"],
        ))
        attempts = [{"attempt": 1, "valid": False, "content": "original invalid review"},
                    {"attempt": 2, "valid": False, "content": "invalid correction"}]

        class InvalidReviewer:
            async def review(self, **kwargs):
                raise StoryBibleGroundingReviewError("citations invalid", review_attempts=attempts)

        service = BlueprintRunService(
            storage=self.workspace, novel_service=self.novels,
            story_bible_service=self.story_service, planner_service=self.planner_service,
            story_bible_grounding_reviewer=InvalidReviewer(),
        )
        run = service.create(self.novel_id, self.request()).run
        with self.assertRaises(StoryBibleGroundingReviewError):
            await service.resume(self.novel_id, run.run_id, BlueprintRunControlRequest(
                user_id="blueprint-user", expected_revision=run.revision,
            ))
        # Reload from storage rather than relying on the exception or service's
        # local objects; the failed candidate must remain unaccepted.
        reloaded_store = (
            BlueprintRunStorage(self.workspace_path) if self.workspace_path else self.workspace
        )
        failed = reloaded_store.get(self.novel_id, run.run_id, "blueprint-user")
        self.assertEqual(failed.events[-1].payload["grounding_review_attempts"], attempts)
        self.assertEqual(failed.candidate_revision, 0)
        self.assertFalse(failed.authoritative_persisted)

    async def test_story_bible_semantic_grounding_pass_is_auditable(self):
        project = self.novels.get_project(self.novel_id)
        self.novels.update_book_brief(
            self.novel_id,
            BookBriefUpdate(
                expected_project_revision=project.revision,
                premise="档案修复师沈雾在档案中发现一枚暗号。",
                constraints=["核心谜底必须通过物证与证词交叉核验。"],
            ),
        )

        class PassingGroundingReviewer:
            async def review(self, **kwargs):
                return StoryBibleGroundingReviewReport(
                    decision="pass",
                    findings=[],
                    summary="No material unsupported additions found.",
                    provider="qwen_local",
                    model="qwen3:8b",
                    latency_ms=17.0,
                    prompt_tokens=220,
                    completion_tokens=40,
                )

        service = BlueprintRunService(
            storage=self.workspace,
            novel_service=self.novels,
            story_bible_service=self.story_service,
            planner_service=self.planner_service,
            story_bible_grounding_reviewer=PassingGroundingReviewer(),
        )
        created = service.create(
            self.novel_id,
            self.request(),
        ).run

        completed = await service.resume(
            self.novel_id,
            created.run_id,
            BlueprintRunControlRequest(
                user_id="blueprint-user",
                expected_revision=created.revision,
            ),
        )

        self.assertEqual(completed.status, "pending_novel_plan")
        audit = completed.story_bible_result.metadata["brief_grounding_review"]
        self.assertEqual(audit["decision"], "pass")
        self.assertEqual(audit["model"], "qwen3:8b")
        self.assertEqual(audit["latency_ms"], 17.0)
        self.assertEqual(audit["prompt_tokens"], 220)
        self.assertEqual(audit["completion_tokens"], 40)

    async def test_story_bible_reviews_explicit_author_answer_delegation(self):
        project = self.novels.get_project(self.novel_id)
        self.novels.update_book_brief(
            self.novel_id,
            BookBriefUpdate(
                expected_project_revision=project.revision,
                premise="绘景师追查一声被听错的小名和一幅旧画的来历。",
                style_guide={
                    "structure": (
                        "请自行创作叫错小名的缘故和春山图来历，"
                        "在作者层先想清答案再安排线索。"
                    )
                },
            ),
        )

        class RecordingGroundingReviewer:
            def __init__(self):
                self.calls = []

            async def review(self, **kwargs):
                self.calls.append(kwargs)
                return StoryBibleGroundingReviewReport(
                    decision="pass", findings=[], summary="答案已具体设计。",
                    provider="deepseek", model="deepseek-flash",
                )

        reviewer = RecordingGroundingReviewer()
        service = BlueprintRunService(
            storage=self.workspace,
            novel_service=self.novels,
            story_bible_service=self.story_service,
            planner_service=self.planner_service,
            story_bible_grounding_reviewer=reviewer,
        )
        created = service.create(self.novel_id, self.request()).run
        completed = await service.resume(
            self.novel_id,
            created.run_id,
            BlueprintRunControlRequest(
                user_id="blueprint-user", expected_revision=created.revision,
            ),
        )

        self.assertEqual(completed.status, "pending_novel_plan")
        self.assertEqual(len(reviewer.calls), 1)
        self.assertIn(
            "请自行创作叫错小名的缘故",
            reviewer.calls[0]["brief"].style_guide["structure"],
        )
        from app.story_bible_generation.grounding_review import StoryBibleGroundingReviewService
        review_prompt = StoryBibleGroundingReviewService._instruction(
            reviewer.calls[0]["brief"].model_dump(mode="json"),
            reviewer.calls[0]["candidate"].model_dump(mode="json"),
        )
        self.assertIn("explicitly delegates author-level mystery answers", review_prompt)
        self.assertEqual(
            completed.story_bible_result.metadata["brief_grounding_review"]["decision"],
            "pass",
        )

    async def test_direct_author_design_is_limited_to_generation_and_preserves_review(self):
        self.novels.update_book_brief(
            self.novel_id,
            BookBriefUpdate(
                expected_project_revision=self.novels.get_project(self.novel_id).revision,
                premise="请自行创作失踪旅客的身份，在作者层先确定答案。",
                additional_requirements=["请在作者层写出失踪者的身份。"],
            ),
        )
        reviews = []

        class RecordingService(FakeStoryBibleService):
            async def generate(self, novel_id, request, *, author_design):
                self.proposal = author_design
                return await super().generate(novel_id, request)

        class Reviewer:
            async def review(self, **kwargs):
                reviews.append(kwargs)
                return StoryBibleGroundingReviewReport(
                    decision="pass", findings=[], summary="已复核。",
                    provider="deepseek", model="deepseek-flash",
                )

        story = RecordingService(self.novels)
        service = BlueprintRunService(
            storage=self.workspace, novel_service=self.novels, story_bible_service=story,
            planner_service=self.planner_service, story_bible_grounding_reviewer=Reviewer(),
        )
        created = service.create(self.novel_id, self.request(provider="deepseek", reasoning_effort="medium")).run
        def control(run):
            return BlueprintRunControlRequest(user_id="blueprint-user", expected_revision=run.revision)
        raw = '{"answers":["不进入审读来源"]}'
        with self.assertRaisesRegex(BlueprintCandidateValidationError, "requires a design"):
            await service.resume(self.novel_id, created.run_id, control(created), direct_story_bible=True)
        with self.assertRaisesRegex(BlueprintCandidateValidationError, "reviewed Story Bible"):
            await self.service.resume(self.novel_id, created.run_id, control(created),
                                      author_design=raw, direct_story_bible=True)
        completed = await service.resume(self.novel_id, created.run_id, control(created),
                                         author_design=raw, direct_story_bible=True)
        self.assertEqual(story.proposal, raw)
        self.assertEqual(story.calls[0].reasoning_effort, "none")
        self.assertEqual(completed.request.reasoning_effort, "medium")
        self.assertEqual(len(reviews), 1)
        self.assertEqual(reviews[0]["request"].reasoning_effort, "medium")
        self.assertNotIn("不进入审读来源", str(reviews[0]))
        self.assertEqual(completed.status, "pending_novel_plan")
        with self.assertRaisesRegex(BlueprintCandidateValidationError, "reviewed Story Bible"):
            await service.resume(self.novel_id, created.run_id, control(completed),
                                 author_design=raw, direct_story_bible=True)
        await service.resume(self.novel_id, created.run_id, control(completed))
        self.assertEqual(self.planner_service.calls[-1][0].reasoning_effort, "medium")

    async def test_named_husband_must_be_identifiable_before_story_bible_review(self):
        run = await self.ready_run()
        run.book_brief.style_guide = {"structure": "请自行创作叫错小名的缘故，在作者层先确定答案。"}
        run.book_brief.additional_requirements = [
            "请在作者层固定叫错小名的缘故，小名持有人和亡夫必须是两个不同的具名人物。"
        ]
        self.assertTrue(any("亡夫的规范全名" in item for item in self.service._story_bible_constraint_violations(run)))
        run.story_bible_result.candidate.characters.append(
            StoryBibleCharacterCandidate(canonical_name="徐航", role="亡夫")
        )
        self.assertFalse(any("亡夫的规范全名" in item for item in self.service._story_bible_constraint_violations(run)))

    async def test_delegated_author_layer_coverage_requires_hash_bound_exact_quotes(self):
        from app.story_bible_generation.grounding_review import (
            delegated_author_layer_requirements,
        )

        ready = await self.ready_run()
        brief = ready.book_brief.model_copy(update={
            "style_guide": {
                "structure": (
                    "请自行创作叫错小名的缘故和春山图来历，"
                    "在作者层先想清答案再安排线索。"
                )
            },
            "additional_requirements": [
                "请在 Story Bible 的作者层写明小名实际指向者及记忆原话。",
                "请在 Story Bible 作者层写明春山图具名画者、各自画面和署名缘由。",
                "必须出现照影楼。",
            ],
        })
        bible = StoryBibleCandidate.model_validate({
            **ready.story_bible_result.candidate.model_dump(mode="json"),
            "timeline": [{
                "order": 1,
                "event": "作者层谜底已固定。",
                "hidden_truth": (
                    "小名阿崖指向周阿岭，顾长庚对周阿岭说‘阿岭，这路你画得准’。"
                    "春山图由程砚秋画灯楼、柳三娘画近坡、周阿岭画远山。"
                    "程砚秋决定只署班主之名，以保住戏班演出契约，牺牲两位画者的署名。"
                ),
            }],
        })
        delegated = delegated_author_layer_requirements(brief)
        self.assertEqual(
            [item["requirement_id"] for item in delegated],
            ["REQ-003", "REQ-004"],
        )
        coverage_rows = [
            {
                "requirement_id": item["requirement_id"],
                "brief_path": item["brief_path"],
                "brief_excerpt": item["requirement"],
                "candidate_path": "timeline[0].hidden_truth",
                "candidate_excerpt": (
                    "小名阿崖指向周阿岭，顾长庚对周阿岭说‘阿岭，这路你画得准’。"
                    if item["requirement_id"] == "REQ-003"
                    else "春山图由程砚秋画灯楼、柳三娘画近坡、周阿岭画远山。"
                ),
            }
            for item in delegated
        ]
        raw_review = json.dumps({
            "decision": "pass",
            "findings": [],
            "summary": "委托的作者层答案均有明确证据。",
            "author_layer_coverage": coverage_rows,
        }, ensure_ascii=False, separators=(",", ":"))
        brief_value = brief.model_dump(mode="json")
        bible_value = bible.model_dump(mode="json")
        audit_attempt = {
            "attempt": 1,
            "valid": True,
            "provider": "deepseek",
            "model": "deepseek-flash",
            "brief_sha256": self.service._stable_json_digest(brief_value),
            "candidate_sha256": self.service._stable_json_digest(bible_value),
            "output_sha256": hashlib.sha256(raw_review.encode("utf-8")).hexdigest(),
            "content": raw_review,
        }
        report = {
            "decision": "pass",
            "findings": [],
            "summary": "委托的作者层答案均有明确证据。",
            "author_layer_coverage": coverage_rows,
            "provider": "deepseek",
            "model": "deepseek-flash",
            "attempts": [audit_attempt],
        }
        result = ready.story_bible_result.model_copy(update={
            "candidate": bible,
            "provider": "deepseek",
            "model": "deepseek-flash",
            "metadata": {"brief_grounding_review": report},
        })
        reviewed_run = ready.model_copy(update={
            "book_brief": brief,
            "story_bible_result": result,
        })

        coverage = self.service._coverage(reviewed_run)
        by_id = {item.requirement_id: item for item in coverage.requirements}
        for requirement_id in ("REQ-003", "REQ-004"):
            self.assertEqual(by_id[requirement_id].status, "covered")
            self.assertEqual(by_id[requirement_id].validation_method, "deepseek_grounded")
            self.assertEqual(by_id[requirement_id].evidence_paths, ["timeline[0].hidden_truth"])
        self.assertEqual(by_id["REQ-005"].status, "unresolved")

        earlier = json.dumps({"decision": "review_required", "findings": [{
            "candidate_path": "timeline[0].hidden_truth", "candidate_excerpt": "小名阿崖",
            "severity": "major", "issue": "称呼不一致", "recommendation": "核对原话",
        }], "summary": "需修订", "author_layer_coverage": [coverage_rows[0]] * 2})
        conflict = {**report, "attempts": [
            {**audit_attempt, "content": earlier, "valid": False,
             "output_sha256": hashlib.sha256(earlier.encode()).hexdigest()},
            {**audit_attempt, "attempt": 2},
        ]}
        conflicted_result = result.model_copy(update={"metadata": {"brief_grounding_review": conflict}})
        conflicted = reviewed_run.model_copy(update={"story_bible_result": conflicted_result})
        self.assertEqual(self.service._validated_author_layer_coverage(conflicted), {})

        changed_bible = StoryBibleCandidate.model_validate({
            **bible.model_dump(mode="json"),
            "timeline": [{
                "order": 1,
                "event": "作者层谜底已改。",
                "hidden_truth": "小名和画作答案已修改。",
            }],
        })
        stale_result = result.model_copy(update={"candidate": changed_bible})
        stale_run = reviewed_run.model_copy(update={"story_bible_result": stale_result})
        stale_coverage = self.service._coverage(stale_run)
        stale_by_id = {item.requirement_id: item for item in stale_coverage.requirements}
        self.assertEqual(stale_by_id["REQ-003"].status, "unresolved")
        self.assertEqual(stale_by_id["REQ-004"].status, "unresolved")

    def test_delegated_author_answer_retry_keeps_answer_authorized_and_complete(self):
        project = self.novels.get_project(self.novel_id)
        self.novels.update_book_brief(
            self.novel_id,
            BookBriefUpdate(
                expected_project_revision=project.revision,
                premise="绘景师追查叫错的小名和春山图来历。",
                style_guide={
                    "structure": "请自行创作叫错缘故和画作来历，在作者层先想清答案再安排线索。"
                },
                additional_requirements=[
                    "请写明每位具名画者的部分、单署名缘由、记忆原话及人物关系。"
                ],
            ),
        )
        run = self.service.create(self.novel_id, self.request()).run
        rejected = story_bible_candidate().model_dump(mode="json")
        rejected["timeline"] = [{
            "order": 1,
            "event": "旧画完成。",
            "hidden_truth": "画作分工与来历待定。",
        }]
        review_error = json.dumps({
            "decision": "review_required",
            "findings": [{
                "candidate_path": "timeline[0].hidden_truth",
                "candidate_excerpt": "画作分工与来历待定。",
                "brief_path": "additional_requirements[0]",
                "brief_excerpt": "请写明每位具名画者的部分、单署名缘由、记忆原话及人物关系。",
                "severity": "major",
                "issue": "受委托答案尚未具体完成。",
                "recommendation": "补全指定作者层答案。",
            }],
            "summary": "受委托答案仍需具体落实。",
        }, ensure_ascii=False, separators=(",", ":"))
        failed = run.model_copy(update={
            "events": [BlueprintRunEvent(
                event_id="delegated-answer-grounding-failure",
                run_id=run.run_id,
                sequence_no=1,
                event_type="blueprint_stage_failed",
                payload={
                    "stage": "story_bible",
                    "error": "Story Bible candidate failed semantic grounding review: " + review_error,
                    "rejected_candidate": rejected,
                },
                created_at="2026-12-14T00:00:00Z",
            )]
        })

        prompt = self.service._compiled_instruction(failed, target="story_bible")

        self.assertIn("Brief 明确委托作者先决定谜底", prompt)
        self.assertIn("记忆听者、原话及说话人/受话人", prompt)
        self.assertIn("每位具名画者和所画部分", prompt)
        self.assertIn("被保护/牺牲的利益", prompt)
        self.assertIn("作者层答案不等于角色已知", prompt)
        self.assertIn("不得仅凭从业年数推断完成日期", prompt)
        self.assertIn("无需在人物 secret 重复动机", prompt)
        self.assertIn("明确说明台上把该小名叫给了哪个错误人物", prompt)
        self.assertNotIn("只留在需要作者批准的 optional_proposals", prompt)
        self.assertIn('"hidden_truth":""', prompt)
        self.assertIn("必须完整回答委托的问题", prompt)
        self.assertIn("逐项核对原要求「请写明每位具名画者的部分、单署名缘由、记忆原话及人物关系。」", prompt)
        self.assertNotIn("受委托答案尚未具体完成", prompt)
        self.assertNotIn("补全指定作者层答案", prompt)
        self.assertNotIn("继续留空/省略", prompt)
        self.assertIn("谁会因何改变哪一项决定", prompt)
        self.assertIn("听者当年在何处亲耳听见谁对谁说了什么", prompt)

        # A 4,000-character diagnostic may end inside a finding. Only the
        # original audit bound to this exact candidate and Brief may supply it.
        payload = failed.events[0].payload
        marker = "Story Bible candidate failed semantic grounding review: "
        oversized = review_error.replace("补全指定作者层答案。", "占" * 5000)
        payload["error"] = (marker + oversized)[:4000]
        audit = {
            "content": review_error, "valid": True,
            "candidate_sha256": self.service._stable_json_digest(rejected),
            "brief_sha256": self.service._stable_json_digest(run.book_brief.model_dump(mode="json")),
            "output_sha256": hashlib.sha256(review_error.encode()).hexdigest(),
        }
        payload["grounding_review_attempts"] = [audit]
        snapshot = json.dumps(payload, ensure_ascii=False)
        recovered = self.service._compiled_instruction(failed, target="story_bible")
        self.assertIn("逐项核对原要求「请写明每位具名画者", recovered)
        self.assertIn('"hidden_truth":""', recovered)
        self.assertNotIn("受委托答案尚未具体完成", recovered)
        self.assertNotIn("占" * 30, recovered)
        self.assertEqual(json.dumps(payload, ensure_ascii=False), snapshot)
        for key in ("candidate_sha256", "brief_sha256", "output_sha256"):
            payload["grounding_review_attempts"] = [{**audit, key: "0" * 64}]
            with self.subTest(changed=key):
                unbound = self.service._compiled_instruction(failed, target="story_bible")
                self.assertNotIn("逐项核对原要求", unbound)
                self.assertNotIn("上次未通过的候选种子", unbound)
        failed.events[0].payload["error"] = "Story Bible author-layer identity conflict: 纠正说话人与受话人。"
        retry = self.service._compiled_instruction(failed, target="story_bible")
        self.assertIn("纠正说话人与受话人", retry)
        self.assertIn("不得仅凭从业年数推断完成日期", retry)
        self.assertNotIn("只留在需要作者批准的 optional_proposals", retry)

    def test_unrelated_delegated_answer_retry_omits_other_books_mystery_checks(self):
        project = self.novels.get_project(self.novel_id)
        self.novels.update_book_brief(
            self.novel_id,
            BookBriefUpdate(
                expected_project_revision=project.revision,
                premise="请自行创作失踪旅客的身份，在作者层先确定答案。",
            ),
        )
        run = self.service.create(self.novel_id, self.request()).run
        failed = run.model_copy(update={
            "error": "Story Bible candidate failed semantic grounding review: missing identity",
        })
        prompt = self.service._compiled_instruction(failed, target="story_bible")
        self.assertIn("作者层答案不等于角色已知", prompt)
        self.assertNotIn("小名", prompt)
        self.assertNotIn("画者", prompt)
        self.assertNotIn("画作", prompt)

    def test_story_bible_retry_sanitizes_nested_ability_without_mutating_event(self):
        run = self.service.create(self.novel_id, self.request()).run
        rejected = {
            "world": {"name": "保留候选世界"},
            "characters": [
                {"canonical_name": "沈璃", "strengths": ["细节观察力"]},
                {"canonical_name": "林昭", "strengths": ["操作录音设备"]},
            ],
        }
        run = run.model_copy(
            update={
                "events": [
                    BlueprintRunEvent(
                        event_id="event-character-strength-grounding-failure",
                        run_id=run.run_id,
                        sequence_no=1,
                        event_type="blueprint_stage_failed",
                        payload={
                            "stage": "story_bible",
                            "error": (
                                "Story Bible candidate violates Brief grounding: "
                                "candidate introduces Brief-ungrounded evidence term: "
                                "录音设备 at characters[1].strengths[0]"
                            ),
                            "rejected_candidate": rejected,
                        },
                        created_at="2026-11-27T00:00:00Z",
                    )
                ]
            }
        )

        prompt = self.service._compiled_instruction(run, target="story_bible")

        self.assertNotIn("录音设备", prompt)
        self.assertIn("人物能力字段修复要求", prompt)
        self.assertIn("characters[1].strengths[0]", prompt)
        self.assertIn('"strengths":[""]', prompt)
        self.assertIn("细节观察力", prompt)
        self.assertEqual(
            run.events[0].payload["rejected_candidate"]["characters"][1]["strengths"],
            ["操作录音设备"],
        )

    def test_novel_plan_retry_prompt_removes_ungrounded_mechanisms(self):
        project = self.novels.get_project(self.novel_id)
        self.novels.update_book_brief(
            self.novel_id,
            BookBriefUpdate(
                expected_project_revision=project.revision,
                constraints=["核心谜底必须由可核对物证与证词共同支持。"],
            ),
        )
        run = self.service.create(
            self.novel_id,
            self.request(),
        ).run
        run = run.model_copy(
            update={
                "events": [
                    BlueprintRunEvent(
                        event_id="event-novel-plan-grounding-failure",
                        run_id=run.run_id,
                        sequence_no=1,
                        event_type="blueprint_stage_failed",
                        payload={
                            "stage": "novel_plan",
                            "error": (
                                "Novel Plan candidate violates Brief grounding: "
                                "candidate introduces Brief-ungrounded evidence term: "
                                "声纹 at main_plot[6].summary"
                            ),
                            "rejected_candidate": {
                                "main_plot": [
                                    {"title": f"节拍{i}", "summary": "已确认的中性行动"}
                                    for i in range(6)
                                ]
                                + [
                                    {
                                        "title": "关键比对",
                                        "summary": "沈璃使用声纹设备完成比对。",
                                    }
                                ]
                            },
                        },
                        created_at="2026-11-27T00:00:00Z",
                    )
                ]
            }
        )

        prompt = self.service._compiled_instruction(
            run,
            target="novel_plan",
        )

        self.assertIn("Novel Plan grounding 修复要求", prompt)
        self.assertIn("main_plot[6].summary", prompt)
        self.assertIn("不得仅改名、换同义词", prompt)
        self.assertIn("重新设计该节拍", prompt)
        self.assertNotIn("声纹", prompt)
        self.assertIn('"title":"关键比对","summary":""', prompt)
        self.assertIn('"summary":"已确认的中性行动"', prompt)

    def test_semantic_retry_only_repeats_exact_frozen_brief_citations(self):
        item = {"candidate_path": "characters[0].secret", "candidate_excerpt": "禁用候选",
                "brief_path": "additional_requirements[0]", "brief_excerpt": "两人的关系",
                "recommendation": "禁用建议"}
        error = "Story Bible candidate failed semantic grounding review: " + json.dumps({
            "findings": [item, item, {**item, "brief_excerpt": "禁用引文"},
                         {**item, "brief_path": "additional_requirements[1]", "brief_excerpt": "错位引文"},
                         {**item, "candidate_path": "非法路径！"}],
        })
        safe = self.service._instruction_safe_stage_error(
            error, brief={"additional_requirements": ["两人的关系和错位引文"]},
        )
        self.assertEqual(safe.count("两人的关系"), 1)
        self.assertIn("characters[0].secret", safe)
        for token in ("错位引文", "非法路径", "禁用"):
            self.assertNotIn(token, safe)

    def test_grounding_failure_prompt_redacts_unapproved_term(self):
        error = (
            "Novel Plan candidate violates Brief grounding: "
            "candidate introduces Brief-ungrounded evidence term: "
            "数学关联 at main_plot[4].summary | "
            "candidate introduces Brief-ungrounded evidence term: "
            "声纹 at character_arcs[0].key_turning_points[4]"
        )

        safe_error = self.service._instruction_safe_stage_error(error)

        self.assertIn("main_plot[4].summary", safe_error)
        self.assertIn("character_arcs[0].key_turning_points[4]", safe_error)
        self.assertNotIn("数学关联", safe_error)
        self.assertNotIn("声纹", safe_error)

    def test_evidence_specific_novel_plan_rules_are_brief_scoped(self):
        project = self.novels.get_project(self.novel_id)
        self.novels.update_book_brief(
            self.novel_id,
            BookBriefUpdate(
                expected_project_revision=project.revision,
                constraints=["核心谜底必须由可核对物证支持。"],
            ),
        )
        run = self.service.create(
            self.novel_id,
            self.request(),
        ).run

        prompt = self.service._compiled_instruction(
            run,
            target="novel_plan",
        )

        self.assertIn("非侵入式调查", prompt)
        self.assertIn("不得安排当前人物触摸", prompt)
        self.assertNotIn("城主印", prompt)

    async def ready_run(self, *, idempotency_key=None, **request_options):
        created = self.service.create(
            self.novel_id,
            self.request(**request_options),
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

    async def test_reader_during_candidate_commit_does_not_require_regeneration(self):
        # SQLite's rollback journal needs an exclusive lock only at COMMIT.
        # Use two real connections even when the suite uses in-memory fixtures.
        with tempfile.TemporaryDirectory() as directory:
            storage = BlueprintRunStorage(str(Path(directory) / "writer.db"))
            self.service.storage = storage
            ready = await self.ready_run()
            saved = self.service.save_full_book_compilation(
                self.novel_id, ready.run_id,
                BlueprintFullBookCompilationRequest(user_id="blueprint-user", expected_revision=ready.revision),
            )
            original = storage._connect
            attempts = []

            @contextmanager
            def contended():
                with original() as writer, original() as reader:
                    writer.execute("PRAGMA busy_timeout=2")
                    def on_write(sql):
                        if sql.strip().startswith(("UPDATE blueprint_arc_candidates",
                                                   "UPDATE blueprint_chapter_candidates")) and "SET status = 'ready'" in sql:
                            reader.execute("BEGIN")
                            reader.execute("SELECT revision FROM blueprint_runs").fetchall()
                        if sql == "COMMIT" and reader.in_transaction:
                            attempts.append(sql)
                            if len(attempts) % 2 == 0:
                                reader.rollback()
                    writer.set_trace_callback(on_write)
                    yield writer

            before = len(self.planner_service.calls)
            with patch.object(storage, "_connect", contended):
                arcs = await self.service.generate_arc_candidate_batch(
                    self.novel_id, ready.run_id,
                    BlueprintArcBatchGenerateRequest(user_id="blueprint-user", expected_revision=saved.revision, max_items=1),
                )
                self.assertEqual(arcs.ready_count, 1)
                chapters = await self.service.generate_chapter_candidate_batch(
                    self.novel_id, ready.run_id,
                    BlueprintChapterBatchGenerateRequest(user_id="blueprint-user", expected_revision=arcs.run.revision, max_items=1),
                )
            self.assertEqual(chapters.ready_count, 1)
            self.assertEqual(len(attempts), 4)
            self.assertEqual(len(self.planner_service.calls) - before, 2)
            self.assertFalse(chapters.run.authoritative_persisted)
            events = [event.event_type for event in chapters.run.events]
            for kind in ("arc", "chapter"):
                self.assertEqual(events.count(f"blueprint_{kind}_candidate_completed"), 1)
                self.assertNotIn(f"blueprint_{kind}_candidate_failed", events)

    def test_candidate_commit_is_bounded_and_never_replays_a_lost_transaction(self):
        for code, active, count in (
            (sqlite3.SQLITE_BUSY, True, 2), (sqlite3.SQLITE_BUSY, False, 1),
            (sqlite3.SQLITE_LOCKED, True, 1), (sqlite3.SQLITE_IOERR, True, 1),
        ):
            with self.subTest(code=code, active=active):
                error = sqlite3.OperationalError("commit failed")
                error.sqlite_errorcode = code
                connection = Mock(in_transaction=active)
                connection.commit.side_effect = error
                with self.assertRaises(sqlite3.OperationalError) as failed:
                    BlueprintRunStorage._commit_candidate(connection)
                self.assertIs(failed.exception, error)
                self.assertEqual(connection.commit.call_count, count)

    def test_legacy_run_preserves_request_bytes_and_chapter_budget(self):
        request = self.request(novel_plan_max_tokens=16000)
        created = self.service.create(self.novel_id, request, idempotency_key="legacy")
        with self.workspace._connect() as connection:
            raw = connection.execute(
                "SELECT request_json FROM blueprint_runs WHERE run_id=?", (created.run.run_id,),
            ).fetchone()[0]
        self.assertNotIn("chapter_plan_max_tokens", json.loads(raw))
        self.assertEqual(BlueprintGenerateRequest.model_validate_json(raw).chapter_token_budget, 16000)
        self.assertEqual(self.request().chapter_token_budget, 7500)
        self.assertEqual(self.request(novel_plan_max_tokens=32000).chapter_token_budget, 32000)
        self.assertTrue(self.service.create(
            self.novel_id, self.request(chapter_plan_max_tokens=None, novel_plan_max_tokens=16000),
            idempotency_key="legacy",
        ).deduplicated)
        with self.assertRaises(BlueprintRunConflictError):
            self.service.create(
                self.novel_id, self.request(chapter_plan_max_tokens=24000, novel_plan_max_tokens=16000),
                idempotency_key="legacy",
            )
        for invalid in (0, 7499, 32001):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.request(chapter_plan_max_tokens=invalid)

    async def test_separate_chapter_budget_survives_resume_and_leaves_outline_and_arc_unchanged(self):
        ready = await self.ready_run(novel_plan_max_tokens=16000, chapter_plan_max_tokens=24000)
        self.assertEqual(self.planner_service.calls[-1][0].max_tokens, 16000)
        saved = self.service.save_full_book_compilation(
            self.novel_id, ready.run_id,
            BlueprintFullBookCompilationRequest(user_id="blueprint-user", expected_revision=ready.revision),
        )
        arcs = await self.service.generate_arc_candidate_batch(
            self.novel_id, ready.run_id,
            BlueprintArcBatchGenerateRequest(user_id="blueprint-user", expected_revision=saved.revision, max_items=1),
        )
        self.assertEqual(self.planner_service.calls[-1][0].max_tokens, 16000)
        chapters = await self.service.generate_chapter_candidate_batch(
            self.novel_id, ready.run_id,
            BlueprintChapterBatchGenerateRequest(user_id="blueprint-user", expected_revision=arcs.run.revision, max_items=1),
        )
        self.assertEqual(chapters.ready_count, 1)
        planner_request = self.planner_service.calls[-1][0]
        self.assertEqual((planner_request.target, planner_request.max_tokens, planner_request.reasoning_effort),
                         ("chapter_plan", 24000, "medium"))
        self.assertEqual(chapters.run.request.chapter_plan_max_tokens, 24000)

    async def test_batch_prompts_scope_evidence_rules_to_author_brief(self):
        from app.story_bible_generation.schemas import StoryBibleTimelineEventCandidate

        ready = await self.ready_run()
        saved = self.service.save_full_book_compilation(
            self.novel_id, ready.run_id,
            BlueprintFullBookCompilationRequest(user_id="blueprint-user", expected_revision=ready.revision),
        )
        arcs = await self.service.generate_arc_candidate_batch(
            self.novel_id, ready.run_id,
            BlueprintArcBatchGenerateRequest(user_id="blueprint-user", expected_revision=saved.revision, max_items=1),
        )
        self.assertEqual(arcs.ready_count, 1)
        chapters = await self.service.generate_chapter_candidate_batch(
            self.novel_id, ready.run_id,
            BlueprintChapterBatchGenerateRequest(user_id="blueprint-user", expected_revision=arcs.run.revision, max_items=1),
        )
        self.assertEqual(chapters.ready_count, 1)
        self.assertGreaterEqual(self.planner_service.calls[-1][0].max_tokens, 7500)
        schedule = ["第五章仅准私听一次，不得复制。", "第 13 章仍不知情。", "第１９章可在场。"]
        for required in (False, True):
            # Generated Bible/Plan text is identical; only the author source
            # changes. A record in the story is not a preservation contract.
            run = chapters.run.model_copy(update={"book_brief": chapters.run.book_brief.model_copy(update={
                "constraints": ["物证必须保全，核心谜底遵循公平推理。"] if required else ["星纹能力必须付出代价。"],
            })}, deep=True)
            run.story_bible_result.candidate.timeline = [
                StoryBibleTimelineEventCandidate(order=index, event=value)
                for index, value in enumerate(["旧事仅作背景。", schedule[0],
                                               "陈篙子一班领到唯一的好筒。", *schedule[1:]], 1)
            ]
            arc_prompt = json.loads(self.service._arc_batch_instruction(run, arcs.items[0]))
            chapter_prompt = json.loads(self.service._chapter_batch_instruction(run, chapters.items[0], arcs.items[0].result.candidate))
            plan_prompt = self.service._compiled_instruction(run, target="novel_plan")
            self.assertIn("陈篙子一班领到唯一的好筒。", plan_prompt)
            self.assertIn("第五章仅准私听一次，不得复制。", plan_prompt)
            self.assertTrue(plan_prompt.endswith(run.request.instruction))
            for payload in (arc_prompt, chapter_prompt):
                self.assertEqual("证物安全硬规则" in payload["task"], required)
                self.assertIn("fixed_allocation", payload)
                self.assertEqual(payload["global_director"]["dated_timeline"], schedule)
                self.assertIn("未获准不得复制", payload["global_director"]["timeline_rule"])
                director = payload["global_director"]
                self.assertEqual(director["ordered_timeline"], [
                    {"order": 1, "event": "旧事仅作背景。"}, {"order": 2, "dated_index": 0},
                    {"order": 3, "event": "陈篙子一班领到唯一的好筒。"},
                    {"order": 4, "dated_index": 1}, {"order": 5, "dated_index": 2},
                ])
                self.assertIn("不得恢复使用或重复计数", director["state_boundary"])
            self.assertEqual(chapter_prompt["fixed_allocation"]["chapter_number"], 1)
            self.assertNotIn("陈主任", arc_prompt["task"])
            self.assertNotIn("取得证词", chapter_prompt["task"])
            self.assertIn("不可逆后果的状态不得倒退", chapter_prompt["task"])

    async def test_delegated_answers_survive_compaction_in_plan_arc_and_chapter_instructions(self):
        from app.story_bible_generation.schemas import StoryBibleTimelineEventCandidate

        run = await self.ready_run()
        saved = self.service.save_full_book_compilation(
            self.novel_id, run.run_id,
            BlueprintFullBookCompilationRequest(user_id="blueprint-user", expected_revision=run.revision),
        )
        arcs = await self.service.generate_arc_candidate_batch(
            self.novel_id, run.run_id,
            BlueprintArcBatchGenerateRequest(user_id="blueprint-user", expected_revision=saved.revision, max_items=1),
        )
        chapters = await self.service.generate_chapter_candidate_batch(
            self.novel_id, run.run_id,
            BlueprintChapterBatchGenerateRequest(user_id="blueprint-user", expected_revision=arcs.run.revision, max_items=1),
        )
        run = chapters.run.model_copy(deep=True)
        bible = run.story_bible_result.candidate
        clue = "她记得母亲对兄长说的原话是‘别把桥上的灯吹灭’，并非对她说。"
        bible.characters[0].secret = "只听到了最后三个字。"
        bible.timeline = [
            StoryBibleTimelineEventCandidate(order=13, event="灯灭。", hidden_truth=clue),
            StoryBibleTimelineEventCandidate(order=1, event="渡河。", hidden_truth="渡河人不知道真相。"),
        ]
        self.assertNotIn("author_answers", self.service._timeline_contract(run))
        run.book_brief = run.book_brief.model_copy(update={
            "additional_requirements": ["请自行决定当年灯灭的原因，先在作者层写明真相。"],
        })
        self.assertIn(clue, self.service._compiled_instruction(run, target="novel_plan"))
        for raw in (
            self.service._arc_batch_instruction(run, arcs.items[0]),
            self.service._chapter_batch_instruction(
                run, chapters.items[0], arcs.items[0].result.candidate, previous_failure="重试",
            ),
        ):
            self.assertLessEqual(len(raw), 16000)
            director = json.loads(raw)["global_director"]
            answers = director["author_answers"]
            self.assertEqual(answers["timeline"], [
                {"order": 1, "hidden_truth": "渡河人不知道真相。"}, {"order": 13, "hidden_truth": clue},
            ])
            self.assertEqual(answers["characters"][0]["secret"], bible.characters[0].secret)
            self.assertIn("不授予角色新知识", director["answer_boundary"])
        bible.timeline[0].hidden_truth = "甲" * 8000
        bible.timeline[1].hidden_truth = "乙" * 8000
        with self.assertRaisesRegex(BlueprintCandidateValidationError, "bounded request limit"):
            self.service._chapter_batch_instruction(run, chapters.items[0], arcs.items[0].result.candidate)

    async def test_registered_locations_stay_attached_to_dated_and_undated_actions(self):
        from app.story_bible_generation.schemas import StoryBibleLocationCandidate, StoryBibleTimelineEventCandidate

        run = await self.ready_run()
        bible = run.story_bible_result.candidate
        bible.locations = [StoryBibleLocationCandidate(name="河湾"), StoryBibleLocationCandidate(name="码头")]
        bible.timeline = [
            StoryBibleTimelineEventCandidate(order=2, event="第九章送回船上。", location="码头"),
            StoryBibleTimelineEventCandidate(order=1, event="第八章大雨打湿货物。", location="河湾"),
        ]
        contract = self.service._timeline_contract(run)
        self.assertEqual(contract["ordered_timeline"], [
            {"order": 1, "dated_index": 0, "location": "河湾"},
            {"order": 2, "dated_index": 1, "location": "码头"},
        ])
        self.assertIn("location_id", contract["event_boundary"])
        bible.timeline[0].event = "送回船上。"
        bible.timeline.append(StoryBibleTimelineEventCandidate(order=3, event="清点。", location="未登记地点"))
        contract = self.service._timeline_contract(run)
        self.assertEqual(contract["ordered_timeline"][1], {"order": 2, "event": "送回船上。", "location": "码头"})
        self.assertNotIn("location", contract["ordered_timeline"][2])
        self.assertEqual(bible.timeline[0].order, 2)

    def test_excessive_author_contract_is_not_cut_at_an_arbitrary_character(self):
        run = self.service.create(self.novel_id, self.request(instruction="甲" * 15995 + "最终约束")).run
        for target in ("story_bible", "novel_plan"):
            with self.assertRaisesRegex(BlueprintCandidateValidationError, "complete Brief"):
                self.service._compiled_instruction(run, target=target)

    async def test_planning_preserves_late_cast_and_causal_context_without_optional_proposals(self):
        from app.story_bible_generation.schemas import StoryBibleTimelineEventCandidate

        run = await self.ready_run()
        saved = self.service.save_full_book_compilation(
            self.novel_id, run.run_id,
            BlueprintFullBookCompilationRequest(user_id="blueprint-user", expected_revision=run.revision),
        )
        arcs = await self.service.generate_arc_candidate_batch(
            self.novel_id, run.run_id,
            BlueprintArcBatchGenerateRequest(user_id="blueprint-user", expected_revision=saved.revision, max_items=1),
        )
        chapters = await self.service.generate_chapter_candidate_batch(
            self.novel_id, run.run_id,
            BlueprintChapterBatchGenerateRequest(user_id="blueprint-user", expected_revision=arcs.run.revision,
                                                  max_items=1),
        )
        source = chapters.run.model_copy(deep=True)
        bible = source.story_bible_result.candidate
        bible.characters += [
            bible.characters[0].model_copy(update={
                "canonical_name": f"船户{i}", "role": f"摆渡人{i}", "initial_state": f"原属第{i}班",
                "goal": f"想赎回第{i}条船", "secret": f"隐瞒的欠账{i}", "metadata": {"private": "内部信息"},
            }) for i in range(1, 6)
        ]
        bible.timeline = [StoryBibleTimelineEventCandidate(
            order=1, event="旧渡停船。", cause="渡钱不足。", consequence="后班改道。",
            participants=["船户5"], hidden_truth="无人知道的病情。", location="零号站",
        )]
        bible.locations[0].narrative_function = "只在此处交接。"
        bible.optional_proposals = [dict(title="尚未同意的发明")]
        plan = self.service._compiled_instruction(source, target="novel_plan")
        self.assertIn("隐瞒的欠账5", plan)
        self.assertIn("无人知道的病情。", plan)
        self.assertIn("想赎回第5条船", plan)
        self.assertTrue(plan.endswith(source.request.instruction))
        arc = self.service._arc_batch_instruction(source, arcs.items[0])
        chapter = self.service._chapter_batch_instruction(source, chapters.items[0], arcs.items[0].result.candidate)
        for prompt in (plan, arc, chapter):
            self.assertLessEqual(len(prompt), 16000)
            for fragment in ("摆渡人5", "原属第5班", "渡钱不足。", "后班改道。", "只在此处交接。"):
                self.assertIn(fragment, prompt)
            self.assertNotIn("内部信息", prompt)
            self.assertNotIn("尚未同意的发明", prompt)
        for prompt in (arc, chapter):
            self.assertNotIn("隐瞒的欠账5", prompt)
            self.assertNotIn("无人知道的病情。", prompt)
            self.assertEqual(json.loads(prompt)["story_sources"]["cast"][-1]["canonical_name"], "船户5")
        payload = json.loads(chapter)
        del payload["story_sources"]
        payload["prior_chapter_progress"] = [
            {"chapter_number": i, "closing_state": f"第{i}章交接完毕", "scene_progress": ["沿江行船" * 250],
             "continuity_dependencies": ["接受委托不等于完成交付。"]}
            for i in range(1, 5)
        ]
        payload["fixed_allocation"]["chapter_number"] = 5
        def serialize():
            return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))

        payload["batch_instruction"] = "甲" * (15999 - len(serialize()))
        original = serialize()
        packed = self.service._with_batch_sources(source, payload, original)
        self.assertEqual(original, serialize())
        self.assertLessEqual(len(packed), 16000)
        values = json.loads(packed)
        self.assertEqual(values["story_sources"]["cast"][-1]["role"], "摆渡人5")
        self.assertEqual(values["batch_instruction"], payload["batch_instruction"])
        self.assertEqual(values["prior_chapter_progress"][1:], payload["prior_chapter_progress"][1:])
        self.assertNotIn("scene_progress", values["prior_chapter_progress"][0])
        self.assertEqual(values["prior_chapter_progress"][0]["closing_state"], "第1章交接完毕")
        # Never take a prefix of a negative condition or let the first
        # characters consume all available space at another's expense.
        bible.characters[0].description = "超长履历" * 2000
        bible.characters[1].description = "超长履历" * 2000
        bounded = self.service._compiled_instruction(source, target="novel_plan")
        self.assertNotIn("超长履历", bounded)
        self.assertIn("原属第5班", bounded)
        self.assertIn("后班改道。", bounded)
        self.assertLessEqual(len(bounded), 16000)

    async def test_novel_plan_model_revision_records_non_author_provenance(self):
        ready = await self.ready_run()
        candidate = ready.novel_plan_result.candidate.model_copy(
            update={
                "metadata": {
                    **ready.novel_plan_result.candidate.metadata,
                    "revision_note": "model candidate only",
                }
            }
        )
        updated = self.service.update_candidate(
            self.novel_id,
            ready.run_id,
            BlueprintCandidateUpdateRequest(
                user_id="blueprint-user",
                expected_revision=ready.revision,
                novel_plan=candidate,
                edit_summary="Record model-generated plan revision provenance",
                revision_origin="model_revision",
            ),
        )
        metadata = updated.novel_plan_result.metadata
        self.assertEqual(metadata["blueprint_revision_origin"], "model_revision")
        self.assertFalse(metadata["blueprint_author_edited"])
        self.assertTrue(metadata["blueprint_model_revised"])
        self.assertFalse(updated.authoritative_persisted)
        self.assertFalse(updated.acceptance_complete)
        self.assertEqual(updated.accepted_chapter_plan_count, 0)

    async def test_arc_milestones_belong_to_one_window_and_next_arc_gets_prior_result(self):
        ready = await self.ready_run()
        plan = NovelPlanCandidate.model_validate({
            **ready.novel_plan_result.candidate.model_dump(mode="json"),
            "main_plot": [
                {"beat_id": f"beat-{i}", "order": i, "title": f"转折{i}",
                 "summary": f"事件{i}导致不可逆变化。", "purpose": f"推进变化{i}",
                 "character_ids": ["沈雾"]}
                for i in range(1, 13)
            ],
        })
        edited = self.service.update_candidate(
            self.novel_id, ready.run_id,
            BlueprintCandidateUpdateRequest(user_id="blueprint-user", expected_revision=ready.revision, novel_plan=plan),
        )
        saved = self.service.save_full_book_compilation(
            self.novel_id, ready.run_id,
            BlueprintFullBookCompilationRequest(user_id="blueprint-user", expected_revision=edited.revision),
        )
        result = await self.service.generate_arc_candidate_batch(
            self.novel_id, ready.run_id,
            BlueprintArcBatchGenerateRequest(
                user_id="blueprint-user", expected_revision=saved.revision,
                max_items=2, instruction='保留“决定”与“行动”之间的距离。\n不要提前。',
            ),
        )
        self.assertEqual(result.ready_count, 2)
        calls = [call[0] for call in self.planner_service.calls if call[0].target == "story_arc"]
        self.assertEqual(len(calls), 2)
        owned_sets = []
        for request in calls:
            payload = json.loads(request.instruction)
            allocation = payload["fixed_allocation"]
            director = payload["global_director"]
            self.assertEqual(payload["batch_instruction"], '保留“决定”与“行动”之间的距离。\n不要提前。')
            self.assertIn("不能提前执行", director["timing_rule"])
            self.assertEqual(len(director["future_only"]), 3)
            for later in director["future_only"]:
                self.assertGreater(later["target_chapter"], allocation["target_chapter_end"])
                self.assertTrue(later["summary"].endswith("导致不可逆变化。"))
            expected = {
                milestone.beat_id for milestone in saved.full_book_compilation_artifact.compilation.global_director.plot_milestones
                if allocation["target_chapter_start"] <= milestone.target_chapter <= allocation["target_chapter_end"]
            }
            owned_sets.append(expected)
            self.assertEqual(payload["arc_boundary"]["end_chapter"], allocation["target_chapter_end"])
            self.assertEqual(payload["arc_boundary"]["reserved"], [
                [m.target_chapter, m.title]
                for m in saved.full_book_compilation_artifact.compilation.global_director.plot_milestones
                if m.target_chapter > allocation["target_chapter_end"]
            ])
            self.assertEqual(allocation["objective_hint"], "本弧按章完成：" + "、".join(
                f"第{m['target_chapter']}章《{m['title']}》" for m in director["plot_milestones"]
            ))
            self.assertEqual({m["beat_id"] for m in director["plot_milestones"]}, expected)
            self.assertTrue(all(m["summary"].endswith("导致不可逆变化。") for m in director["plot_milestones"]))
            self.assertEqual({beat_id for d in director["stage_directives"] for beat_id in d["required_plot_beat_ids"]}, expected)
            item = next(item for item in result.items if (item.volume_number, item.arc_number) == (allocation["volume_number"], allocation["arc_number"]))
            self.assertEqual(set(item.result.candidate.metadata["blueprint_required_plot_beat_ids"]), expected)
        self.assertFalse(owned_sets[0] & owned_sets[1])
        self.assertEqual(json.loads(calls[0].instruction)["previous_arc_closing_state"], "")
        self.assertNotIn("prior_arc_changes", json.loads(calls[0].instruction))
        self.assertEqual(json.loads(calls[1].instruction)["prior_arc_changes"], [
            [1, 1, 1, "证据转向", "调查方向被迫改变。"],
        ])
        self.assertEqual(json.loads(calls[1].instruction)["previous_arc_closing_state"], result.items[0].result.candidate.closing_state)
        self.assertFalse(result.run.authoritative_persisted)
        oversized = result.run.model_copy(update={
            "request": result.run.request.model_copy(update={"instruction": "严格遵守。" * 3100}),
        })
        with self.assertRaisesRegex(BlueprintCandidateValidationError, "cannot preserve"):
            self.service._arc_batch_instruction(
                oversized, result.items[1], prior_candidates=[result.items[0].result.candidate],
                batch_instruction="不可丢失" * 500,
            )
        chapters = await self.service.generate_chapter_candidate_batch(
            self.novel_id, ready.run_id,
            BlueprintChapterBatchGenerateRequest(user_id="blueprint-user", expected_revision=result.run.revision, max_items=1),
        )
        self.assertEqual(chapters.ready_count, 1)
        sample = chapters.items[0]
        compilation = saved.full_book_compilation_artifact.compilation
        for number in range(1, result.items[1].target_chapter_end + 1):
            arc = next(item.result.candidate for item in result.items if item.result and item.target_chapter_start <= number <= item.target_chapter_end)
            payload = json.loads(self.service._chapter_batch_instruction(chapters.run, sample.model_copy(update={"chapter_number": number}), arc))
            expected = {milestone.beat_id for milestone in compilation.global_director.plot_milestones if milestone.target_chapter == number}
            self.assertEqual(set(payload["global_director"]["stage_directive"]["required_plot_beat_ids"]), expected)
            self.assertEqual({milestone["beat_id"] for milestone in payload["global_director"]["plot_milestones"]}, expected)
            future = payload["global_director"]["future_only"]
            self.assertTrue(all(m["target_chapter"] > number for m in future))
            self.assertEqual(
                [m["beat_id"] for m in future],
                [m.beat_id for m in compilation.global_director.plot_milestones if m.target_chapter > number][:3],
            )
        final = self.service._future_plot_boundary(
            compilation.global_director.plot_milestones, plan, compilation.chapter_count,
        )
        self.assertEqual(final, {})

    async def test_prior_arc_handoffs_preserve_qualifiers_without_displacing_the_director(self):
        ready = await self.ready_run()
        saved = self.service.save_full_book_compilation(
            self.novel_id, ready.run_id,
            BlueprintFullBookCompilationRequest(user_id="blueprint-user", expected_revision=ready.revision),
        )
        result = await self.service.generate_arc_candidate_batch(
            self.novel_id, ready.run_id,
            BlueprintArcBatchGenerateRequest(user_id="blueprint-user", expected_revision=saved.revision, max_items=2),
        )
        first, second = [item.result.candidate for item in result.items[:2]]
        turn = first.turning_points[0]
        transfer = "交回当铺代收，仍未销账，旧物不在原主手中。"
        amended = "柜上同意明日返还，但尚未交回。"
        action = "掌柜把旧物和凭条分开收好。"
        next_action = "掌柜拒绝当场开匣，约好明早再来。"
        later = second.model_copy(update={"turning_points": [
            turn.model_copy(update={"consequence": "以后才会归还。"}),
        ]})
        earlier = first.model_copy(update={"turning_points": [
            turn.model_copy(update={"order": 3, "description": next_action, "consequence": amended}),
            turn.model_copy(update={"order": 2, "description": "缺少后果的动作", "consequence": "不可只取半句" * 600}),
            turn.model_copy(update={"order": 1, "description": action, "consequence": transfer}),
        ]})
        prompt = self.service._arc_batch_instruction(
            result.run, result.items[1], prior_candidates=iter([later, earlier]),
        )
        data = json.loads(prompt)
        self.assertLessEqual(len(prompt), 16000)
        self.assertEqual(data["previous_arc_closing_state"], first.closing_state)
        self.assertEqual([row[2:] for row in data["prior_arc_changes"]],
                         [[1, turn.title, transfer], [3, turn.title, amended]])
        self.assertEqual(data["prior_arc_actions"], [
            [first.volume_number, first.arc_number, 1, action],
            [first.volume_number, first.arc_number, 3, next_action],
        ])
        self.assertNotIn("缺少后果的动作", prompt)
        limited = json.dumps({"author_instruction": "原文" * 7780}, ensure_ascii=False)
        oversized = earlier.model_copy(update={"turning_points": [
            t.model_copy(update={"description": "超长动作" * 1200}) for t in earlier.turning_points
        ]})
        compact = self.service._with_prior_arc_changes(limited, [oversized])
        self.assertLessEqual(len(compact), 16000)
        self.assertEqual(json.loads(compact)["prior_arc_changes"], data["prior_arc_changes"])
        self.assertNotIn("prior_arc_actions", compact)
        self.assertNotIn("超长动作", compact)
        self.assertNotIn("不可只取半句", prompt)
        self.assertNotIn("以后才会归还", prompt)
        self.assertIn("不是已接受正文", data["prior_arc_guidance"])
        self.assertIn("plot_milestones", data["global_director"])
        tight = json.dumps({"author_instruction": "原文" * 7985}, ensure_ascii=False)
        self.assertEqual(self.service._with_prior_arc_changes(tight, [earlier]), tight)
        self.assertEqual(earlier.turning_points[0].order, 3)

    async def test_arc_closing_cannot_report_dialogue_reserved_for_the_next_arc(self):
        ready = await self.ready_run()
        line = "船是撑回来了，掌舵的人却换了"
        plan = NovelPlanCandidate.model_validate({
            **ready.novel_plan_result.candidate.model_dump(mode="json"),
            "main_plot": [
                {"beat_id": "depart", "order": 1, "title": "启程", "summary": "出发去对岸。",
                 "purpose": "送货。", "character_ids": ["沈雾"], "target_chapter": 1},
                {"beat_id": "speak", "order": 2, "title": line, "summary": "散场后沈雾对秦川说船是撑回来了、掌舵的人却换了。",
                 "purpose": "让秦川起疑。", "character_ids": ["沈雾"], "target_chapter": 9},
            ],
        })
        edited = self.service.update_candidate(
            self.novel_id, ready.run_id,
            BlueprintCandidateUpdateRequest(user_id="blueprint-user", expected_revision=ready.revision, novel_plan=plan),
        )
        saved = self.service.save_full_book_compilation(
            self.novel_id, ready.run_id,
            BlueprintFullBookCompilationRequest(user_id="blueprint-user", expected_revision=edited.revision),
        )
        original = self.planner_service.generate
        calls = []

        async def generate(*args, **kwargs):
            result = await original(*args, **kwargs)
            calls.append(json.loads(args[1].instruction))
            if len(calls) == 1:
                result.candidate.closing_state = f"沈雾认出掌舵人，秦川在船头听沈雾点出“{line}”。"
            return result

        async def batch(revision):
            return await self.service.generate_arc_candidate_batch(
                self.novel_id, ready.run_id, BlueprintArcBatchGenerateRequest(
                    user_id="blueprint-user", expected_revision=revision, max_items=2, retry_failed=True,
                ),
            )
        self.planner_service.generate = generate
        failed = await batch(saved.revision)
        self.assertEqual(failed.ready_count, 0)
        self.assertEqual(len(calls), 1)
        self.assertIn("第9章", failed.items[0].error)
        self.assertIn("沈雾", failed.items[0].error)
        self.assertIn("人物已经判断", calls[0]["arc_boundary"]["check"])
        retried = await batch(failed.run.revision)
        self.assertEqual(retried.ready_count, 2)
        self.assertIn("第9章", calls[1]["retry_feedback"])
        self.assertFalse(retried.run.authoritative_persisted)
        first, second = (item.result.candidate for item in retried.items[:2])
        for text in (f"沈雾说“{line}”。", f"秦川已经听见沈雾说“{line}”。"):
            with self.subTest(text=text):
                for arc, blocked in ((first, True), (second, False)):
                    proposal = arc.model_copy(update={"closing_state": text})
                    self.assertEqual(bool(self.service._arc_timing_violations(saved, proposal, ())), blocked)
        for text in (f"沈雾没有说“{line}”。", f"秦川担心听沈雾点出“{line}”。",
                     f"秦川听王平点出“{line}”。", f"沈雾心想“{line}”。",
                     f"秦川回忆昨日听沈雾点出“{line}”。", f"沈雾说“{line}吗”。",
                     f"沈雾想起有人说“{line}”。", f"秦川还没听沈雾点出“{line}”。"):
            with self.subTest(text=text):
                proposal = first.model_copy(update={"closing_state": text})
                self.assertFalse(self.service._arc_timing_violations(saved, proposal, ()))

    async def test_arc_personal_memory_cannot_be_heard_before_the_public_call(self):
        run = await self.ready_run()
        saved = self.service.save_full_book_compilation(
            self.novel_id, run.run_id,
            BlueprintFullBookCompilationRequest(user_id="blueprint-user", expected_revision=run.revision),
        )
        batch = await self.service.generate_arc_candidate_batch(
            self.novel_id, run.run_id, BlueprintArcBatchGenerateRequest(
                user_id="blueprint-user", expected_revision=saved.revision, max_items=1,
            ),
        )
        item = batch.items[0]
        self.assertNotIn("私人记忆", self.service._arc_batch_instruction(saved, item))
        source = saved.model_copy(deep=True)
        source.book_brief = source.book_brief.model_copy(update={
            "premise": "请自行创作台上叫错小名的缘故，在作者层确定答案。",
            "additional_requirements": ["在作者层解释台上叫错小名。亡夫和持有者是两个不同的具名人物。听者只听见自己的记忆。"],
        })
        self.assertIn("私人记忆", self.service._arc_batch_instruction(source, item))
        arc = item.result.candidate.model_copy(deep=True)
        template = arc.turning_points[0]
        cast = ["沈雾", "安宁"]
        memory = "安宁认出画中渡口，灯影里听见亡夫当年叫了一声“阿鹤”。"
        report = "安宁被牵入旧忆，沈雾第一次听见“阿鹤”这个称呼。"
        call = "安宁听见的只是自己的旧话，她见到台上的人，脱口喊出“阿鹤，等我过河”。"
        first, second = [
            template.model_copy(update=dict(title=f"第{n}章：转折", character_ids=cast, order=n,
                                            description=text, consequence=outcome))
            for n, text, outcome in ((2, memory, report), (3, call, "沈雾听见喊声。"))
        ]

        def issues(a=first, b=second, current=source):
            proposal = arc.model_copy(update={"turning_points": [a, b]})
            return self.service._arc_timing_violations(current, proposal, ())

        problem = issues()
        self.assertEqual(len(problem), 1)
        for key in ("第2章", "第3章", "安宁", "沈雾", "阿鹤", "consequence"):
            self.assertIn(key, problem[0])
        self.assertFalse(issues(current=saved))
        for change in (
            dict(description=memory + "安宁当场喊出“阿鹤”。"), dict(description=memory + "安宁开口转述。"),
            dict(description=memory.replace("听见", "并未听见")), dict(character_ids=["安宁"]),
            dict(title="雨夜"), dict(title="第3章：同一章"), dict(title="第1章：更早"),
            dict(consequence=report.replace("沈雾", "安宁")), dict(consequence=report.replace("阿鹤", "小雨")),
            dict(consequence=report.replace("第一次", "还没有")), dict(consequence="假如" + report),
            dict(consequence="沈雾在自己的记忆里第一次听见“阿鹤”。"),
            dict(consequence=report + "原来船家刚在台下喊过一次。"),
            dict(consequence="沈雾看见安宁动了动嘴。"),
        ):
            with self.subTest(change=change):
                self.assertFalse(issues(a=first.model_copy(update=change)))
        for text in (call.replace("阿鹤", "小雨"), call.replace("安宁", "沈雾"),
                     call.replace("脱口", "并未"), call.replace("脱口", "准备")):
            with self.subTest(text=text):
                self.assertFalse(issues(b=second.model_copy(update={"description": text})))
        self.assertFalse(batch.run.authoritative_persisted)

    async def test_arc_retry_blocks_early_turn_and_defers_later_arcs(self):
        ready = await self.ready_run()
        plan = NovelPlanCandidate.model_validate({
            **ready.novel_plan_result.candidate.model_dump(mode="json"),
            "main_plot": [
                {"beat_id": "depart", "order": 1, "title": "启程", "summary": "出发去对岸。",
                 "purpose": "承担运送责任。", "character_ids": ["沈雾"], "target_chapter": 1},
                {"beat_id": "pay", "order": 2, "title": "赔钱失铺",
                 "summary": "沈雾回到渡口，拿工钱补偿船班损失，余钱不够赎铺，小铺归了典主。",
                 "purpose": "承担选择的后果。", "character_ids": ["沈雾"], "target_chapter": 9},
            ],
        })
        edited = self.service.update_candidate(
            self.novel_id, ready.run_id,
            BlueprintCandidateUpdateRequest(user_id="blueprint-user", expected_revision=ready.revision, novel_plan=plan),
        )
        saved = self.service.save_full_book_compilation(
            self.novel_id, ready.run_id,
            BlueprintFullBookCompilationRequest(user_id="blueprint-user", expected_revision=edited.revision),
        )
        allocation = saved.full_book_compilation_artifact.compilation.arcs
        self.assertEqual(allocation[0].objective_hint, "本弧按章完成：第1章《启程》")
        self.assertIn("第9章《赔钱失铺》", allocation[1].objective_hint)
        self.assertIn("不提前执行", allocation[2].objective_hint)
        original = self.planner_service.generate
        submitted = []

        async def early_turn(*args, **kwargs):
            result = await original(*args, **kwargs)
            submitted.append(json.loads(args[1].instruction))
            if len(submitted) == 1:
                turn = result.candidate.turning_points[0]
                turn.title = "赔钱失铺"
                turn.description = "沈雾拿工钱补偿船班损失，余钱不够赎铺，小铺归了典主。"
            return result

        self.planner_service.generate = early_turn
        async def batch(revision):
            return await self.service.generate_arc_candidate_batch(
                self.novel_id, ready.run_id, BlueprintArcBatchGenerateRequest(
                    user_id="blueprint-user", expected_revision=revision, max_items=2, retry_failed=True,
                ),
            )
        failed = await batch(saved.revision)
        self.assertEqual(len(submitted), 1)
        self.assertEqual(failed.ready_count, 0)
        self.assertIn("第9章", failed.items[0].error)
        self.assertIn("missing preceding fresh Arc", failed.items[1].error)
        retried = await batch(failed.run.revision)
        self.assertEqual(retried.ready_count, 2)
        self.assertEqual(len(submitted), 3)
        self.assertIn("第9章", submitted[1]["retry_feedback"])
        self.assertIn("留在本弧末章", submitted[1]["retry_feedback"])
        self.assertNotIn("retry_feedback", submitted[2])
        first, second = (item.result.candidate for item in retried.items[:2])
        self.assertEqual(submitted[2]["previous_arc_closing_state"], first.closing_state)
        self.assertFalse(retried.run.authoritative_persisted)
        for description, blocked in [
            (plan.main_plot[1].summary, True),
            (plan.main_plot[1].summary.rstrip("。") + "；沈雾将船票收进袖子。", True),
            (plan.main_plot[1].summary + "他转身离开。", True),
            ("她打算" + plan.main_plot[1].summary + "事情尚未办成。", False),
            (plan.main_plot[1].summary.rstrip("。") + "；这只是她的设想。", False),
            (plan.main_plot[1].summary.rstrip("。") + "的说法并非事实。", False),
            ("沈雾担心若拿工钱补偿船班损失，余钱不够赎铺，小铺归了典主。", False),
            ("她听说损失数额，尚未决定是否赔钱。", False),
        ]:
            with self.subTest(description=description):
                proposal = first.model_copy(deep=True)
                proposal.turning_points[0].title = "赔钱失铺"
                proposal.turning_points[0].description = description
                self.assertEqual(bool(self.service._arc_timing_violations(saved, proposal, ())), blocked)
                proposal.turning_points[0].title = "第1章：赔钱失铺"
                self.assertEqual(bool(self.service._arc_timing_violations(saved, proposal, ())), blocked)
        with self.assertRaisesRegex(BlueprintCandidateValidationError, "相邻两弧"):
            self.service.update_arc_candidate(
                self.novel_id, ready.run_id, compilation_revision=1,
                volume_number=second.volume_number, arc_number=second.arc_number,
                request=BlueprintArcCandidateUpdateRequest(
                    user_id="blueprint-user", expected_revision=retried.run.revision,
                    candidate=second.model_copy(update={"closing_state": first.closing_state}),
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

    async def test_candidate_update_rejects_brief_ungrounded_evidence(self) -> None:
        project = self.novels.get_project(self.novel_id)
        self.novels.update_book_brief(
            self.novel_id,
            BookBriefUpdate(
                expected_project_revision=project.revision,
                constraints=[
                    "核心谜底必须通过可核对物证与证词交叉核验。"
                ],
            ),
        )
        ready = await self.ready_run()
        story = ready.story_bible_result.candidate
        safe_rule = story.rules[0].model_copy(
            update={
                "constraint": (
                    "调查只能观察、拍摄、扫描、测量、比对或引用既有物证；"
                    "不得移动或改变物证。"
                )
            }
        )
        grounded_story = story.model_copy(
            update={"rules": [safe_rule, *story.rules[1:]]}
        )
        ungrounded_plan = ready.novel_plan_result.candidate.model_copy(
            update={
                "core_conflict": "沈璃发现防篡改密封蜡层下的隐藏记录。"
            }
        )

        with self.assertRaisesRegex(
            BlueprintCandidateValidationError,
            "Novel Plan candidate violates Brief grounding.*密封蜡",
        ):
            self.service.update_candidate(
                self.novel_id,
                ready.run_id,
                BlueprintCandidateUpdateRequest(
                    user_id="blueprint-user",
                    expected_revision=ready.revision,
                    story_bible=grounded_story,
                    novel_plan=ungrounded_plan,
                    edit_summary="拒绝Brief未建立的物证载体",
                ),
            )

    async def test_recurring_location_retry_preserves_original_timeline_and_failure(self):
        from app.story_bible_generation.schemas import StoryBibleLocationCandidate, StoryBibleTimelineEventCandidate

        class VenueService(FakeStoryBibleService):
            async def generate(self, novel_id, request):
                result = await super().generate(novel_id, request)
                result.candidate.timeline = [
                    StoryBibleTimelineEventCandidate(order=i, event=f"行动{i}", location=location)
                    for i, location in enumerate((
                        " 大棚 ", "渡口", "大棚", "渡口", "路边", "未知", "未知", "", " ", "N/A", "n/a",
                    ), 1)
                ]
                if len(self.calls) > 1:
                    result.candidate.locations.extend(
                        StoryBibleLocationCandidate(name=name) for name in ("大棚", "渡口")
                    )
                return result

        story = VenueService(self.novels)
        service = BlueprintRunService(
            storage=self.workspace, novel_service=self.novels, story_bible_service=story,
            planner_service=self.planner_service, require_recurring_locations=True,
        )
        created = service.create(self.novel_id, self.request()).run

        async def advance(run):
            return await service.resume(
                self.novel_id, run.run_id,
                BlueprintRunControlRequest(user_id="blueprint-user", expected_revision=run.revision),
            )

        with self.assertRaisesRegex(BlueprintCandidateValidationError, "未登记地点：大棚、渡口。"):
            await advance(created)
        failed = service.get(self.novel_id, created.run_id, "blueprint-user")
        self.assertEqual(failed.status, "pending_story_bible")
        self.assertIsNone(failed.story_bible_result)
        self.assertFalse(story.accept_calls)
        recovered = await advance(failed)
        self.assertEqual(recovered.status, "pending_novel_plan")
        self.assertIn("未登记地点：大棚、渡口", story.calls[-1].instruction)
        failures = [e for e in recovered.events if e.event_type == "blueprint_stage_failed"]
        self.assertEqual(len(failures), 1)
        rejected = failures[0].payload["rejected_candidate"]
        self.assertEqual([p["name"] for p in rejected["locations"]], ["零号站"])
        self.assertEqual(rejected["timeline"][0]["location"], " 大棚 ")
        actions = service._timeline_contract(recovered)["ordered_timeline"]
        self.assertEqual([a.get("location") for a in actions[:5]], ["大棚", "渡口", "大棚", "渡口", None])

    async def test_default_story_bible_allows_descriptive_timeline_locations(self):
        from app.story_bible_generation.schemas import StoryBibleTimelineEventCandidate

        class DescriptiveService(FakeStoryBibleService):
            async def generate(self, novel_id, request):
                result = await super().generate(novel_id, request)
                result.candidate.timeline = [
                    StoryBibleTimelineEventCandidate(order=i, event=f"行动{i}", location="回家的路上")
                    for i in (1, 2)
                ]
                return result

        self.service.story_bible_service = DescriptiveService(self.novels)
        run = self.service.create(self.novel_id, self.request()).run
        result = await self.service.resume(
            self.novel_id, run.run_id,
            BlueprintRunControlRequest(user_id="blueprint-user", expected_revision=run.revision),
        )
        self.assertEqual(result.status, "pending_novel_plan")

    async def test_generated_story_bible_is_grounded_before_stage_completion(
        self,
    ) -> None:
        project = self.novels.get_project(self.novel_id)
        self.novels.update_book_brief(
            self.novel_id,
            BookBriefUpdate(
                expected_project_revision=project.revision,
                constraints=[
                    "核心谜底必须通过可核对物证与证词交叉核验。"
                ],
            ),
        )

        class UngroundedStoryBibleService(FakeStoryBibleService):
            async def generate(inner_self, novel_id, request):
                result = await super(
                    UngroundedStoryBibleService,
                    inner_self,
                ).generate(novel_id, request)
                safe_rule = result.candidate.rules[0].model_copy(
                    update={
                        "name": "物证完整",
                        "constraint": (
                            "调查只能观察物证，"
                            "不得修改或移动物证。"
                        ),
                    }
                )
                candidate = result.candidate.model_copy(
                    update={
                        "world": result.candidate.world.model_copy(
                            update={
                                "technology_or_magic": [
                                    "铜铃的声纹共振原理"
                                ]
                            }
                        ),
                        "rules": [safe_rule],
                    }
                )
                return result.model_copy(update={"candidate": candidate})

        self.service.story_bible_service = UngroundedStoryBibleService(
            self.novels
        )
        run = self.service.create(
            self.novel_id,
            self.request(),
        ).run

        with self.assertRaisesRegex(
            BlueprintCandidateValidationError,
            "Story Bible candidate violates Brief grounding.*共振",
        ):
            await self.service.resume(
                self.novel_id,
                run.run_id,
                BlueprintRunControlRequest(
                    user_id="blueprint-user",
                    expected_revision=run.revision,
                ),
            )

        reloaded = self.service.get(
            self.novel_id,
            run.run_id,
            "blueprint-user",
        )
        self.assertEqual(reloaded.status, "pending_story_bible")
        self.assertIsNone(reloaded.story_bible_result)

    async def test_full_book_validation_rejects_non_contiguous_scene_orders(
        self,
    ) -> None:
        candidate = ChapterPlanCandidate(
            arc_id="blueprint:arc",
            chapter_number=1,
            title="第一章",
            opening_state="未知",
            closing_state="已发现线索",
            scene_beats=[
                {
                    "beat_id": "scene-1",
                    "order": 10,
                    "title": "进入现场",
                },
                {
                    "beat_id": "scene-2",
                    "order": 11,
                    "title": "发现证据",
                },
            ],
        )
        self.assertFalse(
            self.service._chapter_scene_orders_valid(candidate)
        )
        valid = candidate.model_copy(
            update={
                "scene_beats": [
                    candidate.scene_beats[0].model_copy(update={"order": 1}),
                    candidate.scene_beats[1].model_copy(update={"order": 2}),
                ]
            }
        )
        self.assertTrue(self.service._chapter_scene_orders_valid(valid))

    def test_duplicate_chapter_narrative_shape_is_detected(self) -> None:
        candidate = ChapterPlanCandidate(
            arc_id="blueprint:run:v1:a1",
            chapter_number=1,
            title="进入现场",
            objective="寻找原始记录。",
            summary="调查行动遭遇阻力，并产生新的状态。",
            pov_character_id="character-1",
            pov_character_name="沈雾",
            opening_state="主角只有一条未经验证的线索。",
            closing_state="主角取得证据，但暴露了调查行动。",
            conflict="证据获取与身份暴露不可兼得。",
            reveal="旧记录存在人为改写痕迹。",
            hook="改写记录的人已经察觉调查。",
            scene_beats=[
                {
                    "beat_id": "chapter-1-scene-1",
                    "order": 1,
                    "title": "进入现场",
                    "summary": "主角寻找原始记录。",
                    "purpose": "建立行动目标与阻力。",
                    "character_ids": ["character-1"],
                    "location_id": "location-1",
                },
                {
                    "beat_id": "chapter-1-scene-2",
                    "order": 2,
                    "title": "证据反转",
                    "summary": "证据改变主角判断。",
                    "purpose": "形成章节状态变化。",
                    "character_ids": ["character-1"],
                    "location_id": "location-1",
                },
            ],
            target_word_count=3000,
        )
        duplicate = candidate.model_copy(
            update={
                "arc_id": "blueprint:run:v1:a2",
                "chapter_number": 2,
                "scene_beats": [
                    candidate.scene_beats[0].model_copy(
                        update={"beat_id": "chapter-2-scene-1"}
                    ),
                    candidate.scene_beats[1].model_copy(
                        update={"beat_id": "chapter-2-scene-2"}
                    ),
                ],
            }
        )
        self.assertEqual(
            self.service._find_duplicate_chapter_candidate(
                duplicate,
                iter([candidate]),
            ),
            1,
        )
        changed = duplicate.model_copy(
            update={"reveal": "主角确认记录来自另一条时间线。"}
        )
        self.assertIsNone(
            self.service._find_duplicate_chapter_candidate(
                changed,
                iter([candidate]),
            )
        )

    def test_duplicate_chapter_transition_state_is_detected(self) -> None:
        candidate = ChapterPlanCandidate(
            arc_id="blueprint:run:v1:a1",
            chapter_number=1,
            title="进入现场",
            objective="寻找原始记录。",
            summary="建立调查起点。",
            opening_state="主角只有一条未经验证的线索。",
            closing_state="主角取得证据，但暴露了调查行动。",
            scene_beats=[
                {"beat_id": "scene-1", "order": 1, "title": "进入"},
                {"beat_id": "scene-2", "order": 2, "title": "发现"},
            ],
            target_word_count=3000,
        )
        duplicate_transition = candidate.model_copy(
            update={
                "chapter_number": 2,
                "arc_id": "blueprint:run:v1:a2",
            }
        )
        self.assertEqual(
            self.service._find_duplicate_chapter_transition(
                duplicate_transition,
                iter([candidate]),
            ),
            1,
        )
        different_closing = duplicate_transition.model_copy(
            update={"closing_state": "主角取得第二份证据，并决定暂缓公开。"}
        )
        self.assertIsNone(
            self.service._find_duplicate_chapter_transition(
                different_closing,
                iter([candidate]),
            )
        )
        legal_handoff = duplicate_transition.model_copy(
            update={
                "title": "继续追查",
                "opening_state": candidate.closing_state,
                "closing_state": "主角锁定新的调查对象。",
            }
        )
        self.assertEqual(
            self.service._chapter_reused_fields(
                legal_handoff,
                iter([candidate]),
            ),
            {},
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

    async def test_coverage_separates_undisclosed_information_from_an_absent_subject(self):
        ready = await self.ready_run()
        original = ready.story_bible_result

        def evaluate(requirement, text, other=""):
            brief = ready.book_brief.model_copy(update={"constraints": [requirement], "additional_requirements": []})
            world = original.candidate.world.model_copy(update={"premise": text})
            story = original.candidate.model_copy(update={"world": world})
            plan = ready.novel_plan_result.candidate.model_copy(update={"central_question": other})
            run = ready.model_copy(update={
                "book_brief": brief, "story_bible_result": original.model_copy(update={"candidate": story}),
                "novel_plan_result": ready.novel_plan_result.model_copy(update={"candidate": plan}),
            })
            return self.service._coverage(run).requirements[0]

        report = "她与杜小满同楼作画多年，起初没有告诉杜小满自己画了春山图哪一部分。"
        positive = "三人合作绘制了春山图。"
        required = "必须出现春山图"
        forbidden = "禁止出现春山图"
        item = evaluate(required, report, positive)
        self.assertEqual(item.status, "covered")
        self.assertEqual(item.evidence_excerpts, [positive])
        for rule in (required, forbidden):
            self.assertEqual(evaluate(rule, report).status, "unresolved")
        self.assertEqual(evaluate(forbidden, report, positive).status, "conflict")
        for negative in ("画室里没有春山图。", "她没有告诉他这里没有春山图。",
                         "她没有告诉杜小满自己画了春山图哪一部分，春山图不存在。",
                         "她没有告诉杜小满自己画了春山图哪一部分，后来禁止出现春山图。"):
            with self.subTest(negative=negative):
                self.assertEqual(evaluate(required, negative, positive).status, "conflict")
        # The citation cap must not prevent checking a later contradiction.
        self.assertEqual(evaluate(required, positive * 22, "没有春山图。").status, "conflict")
        self.assertEqual(evaluate(forbidden, "没有春山图。" * 22, positive).status, "conflict")
        late = evaluate(required, positive * 30 + "后来展厅里没有春山图。")
        self.assertEqual(late.status, "conflict")
        self.assertIn("后来展厅里没有春山图", late.evidence_excerpts[0])
        self.assertLessEqual(len(late.evidence_excerpts[0]), 240)
        self.assertEqual(evaluate("必须出现旧船图", "他没有说明自己绘制了旧船图的哪一角。",
                                  "旧船图陈列在柜中。").status, "covered")
        for text in ("因笔迹不同排除左手写字的沈雾，春山图的来历也已查明。",
                     "没有其他人。春山图已经找回。", "春山图挂在墙上；传说中的人不存在。"):
            self.assertEqual(evaluate(required, text).status, "covered")
            self.assertEqual(evaluate(forbidden, text).status, "conflict")
        for text in ("排除春山图。", "排除旧画、春山图。", "禁止出现灯笼，春山图。"):
            self.assertEqual(evaluate(required, text).status, "conflict")
        self.assertEqual(evaluate(required, "春山。图册归还。").status, "unresolved")
        # A longer quoted credit cannot establish that its namesake appeared.
        venue = "必须出现照影楼"
        scene = "柳三娘雨夜到照影楼还戏票。"
        signed = "主顾因“照影楼绘景组”多人署名压价。她没有撤回“照影楼绘景组”的落款。"
        for credit in (signed, "她署“照影楼绘景组”。", "灯片上落款写「照影楼绘景组」。",
                       '她没有撤回"照影楼绘景组"的署名。'):
            with self.subTest(credit=credit):
                self.assertEqual(evaluate(venue, credit).status, "unresolved")
                supported = evaluate(venue, credit, scene)
                self.assertEqual(supported.status, "covered")
                self.assertEqual(supported.evidence_excerpts, [scene])
                self.assertEqual(evaluate("禁止出现照影楼", credit, scene).status, "conflict")
        self.assertNotEqual(evaluate("禁止出现照影楼", "她没有撤回“照影楼绘景组”的落款。").status,
                            "covered")
        for denial in ("这座城没有照影楼。", "她没有撤回“照影楼不存在”的声明。",
                       "她没有撤回“照影楼绘景组”的落款，但照影楼不存在。",
                       "没有照影楼，只有署名为“照影楼绘景组”的画工。"):
            with self.subTest(denial=denial):
                self.assertEqual(evaluate(venue, denial, scene).status, "conflict")
        self.assertEqual(evaluate(venue, "她到了“照影楼”看戏。").status, "covered")
        self.assertEqual(evaluate("必须出现南街", "她没有撤回『南街画社』的落款。",
                                  "他在南街买纸。").status, "covered")

    async def test_coverage_parses_inline_requirement_polarity(self):
        ready = await self.ready_run()
        original = ready.story_bible_result

        def evaluate(requirement, candidate_text, plan_text=""):
            brief = ready.book_brief.model_copy(update={
                "constraints": [requirement], "additional_requirements": [],
            })
            world = original.candidate.world.model_copy(update={"premise": candidate_text})
            story = original.candidate.model_copy(update={"world": world})
            plan = ready.novel_plan_result.candidate.model_copy(update={
                "central_question": plan_text,
            })
            run = ready.model_copy(update={
                "book_brief": brief,
                "story_bible_result": original.model_copy(update={"candidate": story}),
                "novel_plan_result": ready.novel_plan_result.model_copy(update={
                    "candidate": plan,
                }),
            })
            return self.service._coverage(run).requirements[0]

        cases = (
            (
                "医疗与改造程序只描述本故事内可核对事实，不冒充现实法律意见。",
                "forbid",
                "现实法律意见",
                "医疗与改造程序只描述本故事内可核对事实，不冒充现实法律意见。",
                "医疗与改造程序冒充现实法律意见。",
            ),
            (
                "困难角色不得只作为推动主角觉醒的工具。",
                "forbid",
                "只作为推动主角觉醒的工具",
                "困难角色不得只作为推动主角觉醒的工具。",
                "困难角色只作为推动主角觉醒的工具。",
            ),
            (
                "父亲必须保有独立意愿和一条生活线。",
                "require",
                "保有独立意愿和一条生活线",
                "父亲必须保有独立意愿和一条生活线。",
                "父亲不保有独立意愿和一条生活线。",
            ),
            (
                "相似会议和争执场景必须具有不同目标、参与者与不可逆结果。",
                "require",
                "不同目标参与者与不可逆结果",
                "相似会议和争执场景必须具有不同目标、参与者与不可逆结果。",
                "相似会议和争执场景不具有不同目标、参与者与不可逆结果。",
            ),
        )
        for requirement, intent, subject, supported, contradicted in cases:
            with self.subTest(requirement=requirement):
                actual_intent, actual_subject = self.service._requirement_semantics(requirement)
                self.assertEqual((actual_intent, actual_subject), (intent, subject))
                self.assertEqual(evaluate(requirement, supported).status, "covered")
                self.assertEqual(evaluate(requirement, contradicted).status, "conflict")

        softened = evaluate(
            "困难角色不得只作为推动主角觉醒的工具。",
            "陈秀兰不会只作为推动主角觉醒的工具，她坚持自己的补偿诉求并自行决定是否公开录音。",
        )
        self.assertEqual(softened.status, "unresolved")
        negated_phrase = evaluate(
            "困难角色不得只作为推动主角觉醒的工具。",
            "邻里诉求与林雯的追查相互交织，但陈秀兰并非只作为推动主角觉醒的工具。",
        )
        self.assertEqual(negated_phrase.status, "unresolved")
        supported_across_fields = evaluate(
            "困难角色不得只作为推动主角觉醒的工具。",
            "邻里诉求与林雯的追查相互交织，但陈秀兰并非只作为推动主角觉醒的工具。",
            "困难角色不得只作为推动主角觉醒的工具。陈秀兰提出自身补偿诉求并承担邻里分歧。",
        )
        self.assertEqual(supported_across_fields.status, "covered")
        self.assertEqual(supported_across_fields.validation_method, "exact_text")
        for clause, expected in (
            ("陈秀兰只作为推动主角觉醒的工具。", "conflict"),
            ("陈秀兰并非主角，只作为推动主角觉醒的工具。", "conflict"),
            ("陈秀兰并非只作为推动主角觉醒的工具。她只作为推动主角觉醒的工具。", "conflict"),
        ):
            with self.subTest(clause=clause):
                self.assertEqual(evaluate(
                    "困难角色不得只作为推动主角觉醒的工具。", clause,
                    "困难角色不得只作为推动主角觉醒的工具。",
                ).status, expected)
        document_rule = "所有关键文件和录音必须记录取得方式与知情范围。"
        self.assertEqual(evaluate(
            document_rule, "她确认补偿拖欠并非孤立事件，开始记录取得方式与知情范围。", document_rule,
        ).status, "covered")
        self.assertEqual(evaluate(
            document_rule, "她所做的并非记录取得方式与知情范围。", document_rule,
        ).status, "conflict")
        exact_and_applied = evaluate(
            "困难角色不得只作为推动主角觉醒的工具。",
            "困难角色不得只作为推动主角觉醒的工具。陈秀兰坚持自己的补偿诉求并自行决定是否公开录音。",
        )
        self.assertEqual(exact_and_applied.status, "covered")

        self.assertEqual(
            evaluate(
                "医疗与改造程序只描述本故事内可核对事实，不冒充现实法律意见。",
                "医疗程序只描述本故事内可核对的事实，不冒充现实法律意见。",
            ).status,
            "unresolved",
        )
        self.assertEqual(
            evaluate(
                "父亲必须保有独立意愿和一条生活线。",
                "父亲保有独立意愿和一条生活线。",
            ).status,
            "unresolved",
        )

        duplicated = evaluate(
            "医疗与改造程序只描述本故事内可核对事实，不冒充现实法律意见。",
            "医疗与改造程序只描述本故事内可核对事实，不冒充现实法律意见。",
            "医疗与改造程序只描述本故事内可核对事实，不冒充现实法律意见。",
        )
        self.assertEqual(duplicated.status, "covered")
        self.assertEqual(duplicated.validation_method, "exact_text")
        self.assertEqual(
            len(duplicated.evidence_paths), len(set(duplicated.evidence_paths))
        )

        requirement = "全书预计二十章，每章推进一项证据、关系或行动状态。"
        self.assertEqual(
            evaluate(requirement, "全书共二十章。每章推进一项证据、关系或行动状态。").status,
            "unresolved",
        )
        self.assertEqual(evaluate(requirement, requirement).status, "unresolved")

    async def test_chapter_progression_requires_complete_text_bound_plan_contract(self):
        ready = await self.ready_run()
        requirement = "全书预计三章，每章推进一项证据、关系或行动状态。"
        brief = ready.book_brief.model_copy(update={
            "constraints": [],
            "additional_requirements": [requirement],
            "estimated_chapter_count": 3,
        })

        def beat(number, *, kind=None, include_cause=True, same_state=False):
            subject = f"线索{number}的核查状态"
            before = f"线索{number}尚未核实"
            after = before if same_state else f"线索{number}已完成核实"
            cause = f"第{number}轮来源比对发现记录差异"
            progression = {
                "kind": kind or ("evidence", "relationship", "action")[number - 1],
                "subject": subject,
                "before": before,
                "after": after,
                "cause": cause,
            }
            summary = f"第{number}章，调查者核对{subject}，由{before}变为{after}。"
            if include_cause:
                summary += cause + "。"
            return {
                "beat_id": f"beat-{number}-{kind or 'main'}",
                "order": number,
                "target_chapter": number,
                "title": f"核对线索{number}",
                "summary": summary,
                "metadata": {"chapter_progression": progression},
            }

        def build_run(beats):
            plan = NovelPlanCandidate.model_validate({
                **ready.novel_plan_result.candidate.model_dump(mode="json"),
                "main_plot": beats,
            })
            story = ready.story_bible_result.candidate.model_copy(update={
                "world": ready.story_bible_result.candidate.world.model_copy(
                    update={"premise": requirement}
                )
            })
            run = ready.model_copy(update={
                "book_brief": brief,
                "story_bible_result": ready.story_bible_result.model_copy(
                    update={"candidate": story}
                ),
                "novel_plan_result": ready.novel_plan_result.model_copy(
                    update={"candidate": plan}
                ),
            })
            return run

        def evaluate(beats):
            return self.service._coverage(build_run(beats)).requirements[0]

        complete_beats = [beat(1), beat(2), beat(3)]
        complete_run = build_run(complete_beats)
        self.service._assert_candidate_relationships(complete_run)
        complete = self.service._coverage(complete_run).requirements[0]
        self.assertEqual(complete.status, "covered")
        self.assertEqual(complete.validation_method, "chapter_progression_contract")
        self.assertEqual(len(complete.evidence_paths), 3)
        self.assertEqual(
            complete.evidence_paths,
            [
                "novel_plan.main_plot[0].metadata.chapter_progression",
                "novel_plan.main_plot[1].metadata.chapter_progression",
                "novel_plan.main_plot[2].metadata.chapter_progression",
            ],
        )
        self.assertIn("已完成核实", complete.evidence_excerpts[0])

        with self.subTest(reason="missing chapter"):
            self.assertEqual(evaluate([beat(1), beat(3)]).status, "unresolved")
            with self.assertRaisesRegex(
                BlueprintCandidateValidationError,
                "chapter progression contract is incomplete",
            ):
                self.service._assert_candidate_relationships(
                    build_run([beat(1), beat(3)])
                )
        with self.subTest(reason="duplicate chapter does not fill another coordinate"):
            duplicate = beat(2, kind="action")
            duplicate["order"] = 4
            self.assertEqual(
                evaluate([beat(1), beat(2), duplicate]).status,
                "unresolved",
            )
        with self.subTest(reason="repeated transition does not count twice"):
            repeated = beat(2)
            repeated["metadata"] = beat(1)["metadata"]
            repeated["summary"] = beat(1)["summary"]
            self.assertEqual(
                evaluate([beat(1), repeated, beat(3)]).status,
                "unresolved",
            )
        with self.subTest(reason="plot chapter coordinates must stay ordered"):
            second = beat(2)
            third = beat(3)
            second["target_chapter"], third["target_chapter"] = 3, 2
            self.assertEqual(evaluate([beat(1), second, third]).status, "unresolved")
        with self.subTest(reason="state does not change"):
            self.assertEqual(
                evaluate([beat(1, same_state=True), beat(2), beat(3)]).status,
                "unresolved",
            )
        with self.subTest(reason="metadata is not bound to summary"):
            self.assertEqual(
                evaluate([beat(1, include_cause=False), beat(2), beat(3)]).status,
                "unresolved",
            )

    async def test_per_chapter_progression_prompt_overrides_sparse_plot_guidance(self):
        from app.blueprints.compiler import FullBookBlueprintCompiler

        ready = await self.ready_run()
        brief = ready.book_brief.model_copy(update={
            "target_word_count": 80000,
            "chapter_target_word_count": 4000,
            "estimated_chapter_count": 20,
            "additional_requirements": [
                "全书预计二十章，每章推进一项证据、关系或行动状态。"
            ],
        })
        run = ready.model_copy(update={"book_brief": brief})
        prompt = self.service._compiled_instruction(run, target="novel_plan")

        self.assertIn("第1章至第20章", prompt)
        self.assertIn("metadata.chapter_progression", prompt)
        self.assertIn("before 与 after 必须不同", prompt)
        self.assertIn("summary 或 purpose 必须逐字包含", prompt)
        self.assertIn("为保证文本绑定，把每个节拍的 purpose 按以下短句填写", prompt)
        self.assertIn(
            '"状态变化：<<subject>>；之前：<<before>>；之后：<<after>>；原因：<<cause>>。"',
            prompt,
        )
        self.assertIn("summary 保持自然、具体的剧情描述", prompt)
        self.assertIn('"metadata":{"chapter_progression":{"kind":"action"', prompt)
        self.assertIn("尖括号里的文字是占位符，必须全部替换，不能照抄", prompt)
        self.assertNotIn("节拍少于20个时", prompt)
        self.assertTrue(
            FullBookBlueprintCompiler.is_per_chapter_progression_requirement(
                brief.additional_requirements[0]
            )
        )
        self.assertTrue(
            FullBookBlueprintCompiler.is_per_chapter_progression_requirement(
                "每章至少完成一个可验证的调查状态变化。"
            )
        )
        self.assertFalse(
            FullBookBlueprintCompiler.is_per_chapter_progression_requirement(
                "不需要每章推进一个证据状态。"
            )
        )
        ordinary = brief.model_copy(update={"additional_requirements": []})
        self.assertFalse(
            FullBookBlueprintCompiler.has_per_chapter_progression_requirement(
                ordinary
            )
        )

    async def test_intent_validator_blocks_forbidden_candidate_content(
        self,
    ) -> None:
        ready = await self.ready_run()
        initial = ready.coverage.requirements
        self.assertEqual(
            ready.coverage.validator_version,
            "intent_polarity_v8",
        )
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
            "intent_polarity_v8",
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

    def critic_manager(self):
        manager = Mock()
        manager.execute = AsyncMock(return_value=AgentResult(
            agent="review", provider="deepseek", model="deepseek-test",
            finish_reason="stop",
            content=json.dumps({
                "decision": "pass", "summary": "没有额外建议。", "findings": [],
            }),
        ))
        self.service.blueprint_coverage_critic = BlueprintCoverageCriticService(manager)
        return manager

    def critic_storage_snapshots(self):
        snapshots = []
        for storage in (self.workspace, self.novel_storage):
            with storage._connect() as conn:
                snapshots.append("\n".join(conn.iterdump()))
        return snapshots

    async def test_critic_api_preserves_workspace_and_domain_on_success_and_failure(self):
        ready = await self.ready_run()
        manager = self.critic_manager()
        before = self.critic_storage_snapshots()
        request = BlueprintCriticAdvisoryRequest(
            user_id="blueprint-user", scope="foundation",
        )
        with patch.object(blueprint_api, "service", self.service):
            response = await blueprint_api.run_blueprint_critic_coverage_advisory(
                self.novel_id, ready.run_id, request,
            )
            self.assertEqual(response.data.decision, "no_additional_finding")
            self.assertEqual(response.data.review_scope, "foundation")
            self.assertEqual(response.data.unresolved_requirement_count, 1)
            self.assertFalse(response.data.persisted)
            self.assertEqual(self.critic_storage_snapshots(), before)
            manager.execute.return_value.content = '{"findings":['
            with self.assertRaises(HTTPException) as caught:
                await blueprint_api.run_blueprint_critic_coverage_advisory(
                    self.novel_id, ready.run_id, request,
                )
            self.assertEqual(caught.exception.status_code, 502)
            self.assertEqual(self.critic_storage_snapshots(), before)
            self.assertEqual(manager.execute.await_count, 2)
            with self.assertRaises(HTTPException) as caught:
                await blueprint_api.run_blueprint_critic_coverage_advisory(
                    self.novel_id, ready.run_id,
                    BlueprintCriticAdvisoryRequest(user_id="blueprint-user"),
                )
            self.assertEqual(caught.exception.status_code, 409)
            self.assertEqual(manager.execute.await_count, 2)

    async def test_complete_critic_reviews_all_persisted_plans_without_writing(self):
        ready = await self.ready_run()
        saved = self.service.save_full_book_compilation(
            self.novel_id, ready.run_id,
            BlueprintFullBookCompilationRequest(
                user_id="blueprint-user", expected_revision=ready.revision,
            ),
        )
        arcs = await self.service.generate_arc_candidate_batch(
            self.novel_id, ready.run_id,
            BlueprintArcBatchGenerateRequest(
                user_id="blueprint-user", expected_revision=saved.revision, max_items=10,
            ),
        )
        current = arcs.run
        for _ in range(2):
            chapters = await self.service.generate_chapter_candidate_batch(
                self.novel_id, ready.run_id,
                BlueprintChapterBatchGenerateRequest(
                    user_id="blueprint-user",
                    expected_revision=current.revision, max_items=20,
                ),
            )
            current = chapters.run
        manager = self.critic_manager()
        before = self.critic_storage_snapshots()
        report = await self.service.coverage_critic_advisory(
            self.novel_id, ready.run_id,
            BlueprintCriticAdvisoryRequest(user_id="blueprint-user"),
        )
        self.assertEqual(report.review_scope, "full_book")
        self.assertEqual(report.reviewed_chapter_count, 40)
        self.assertEqual(report.reviewed_arc_count, 5)
        self.assertEqual(report.compilation_revision, 1)
        context = manager.execute.await_args.args[1]
        full_input = json.loads(context.instruction)["candidate"]["planning"]
        self.assertEqual(len(full_input["chapters"]), 40)
        self.assertEqual(len(full_input["arcs"]), 5)
        self.assertEqual(self.critic_storage_snapshots(), before)

    async def test_automatic_midpoint_requires_one_coordinate_per_character_before_compiling(self):
        from app.blueprints.chronology import midpoint_violations
        from app.blueprints.compiler import FullBookBlueprintCompiler

        run = self.service.create(self.novel_id, self.request()).run
        prompts = []
        generate = self.planner_service.generate

        async def propose(novel_id, request, **kwargs):
            prompts.append(request.instruction)
            result = await generate(novel_id, request, **kwargs)
            arc = result.candidate.character_arcs[0]
            arc.midpoint_shift = "第2章认画，第7章拒绝回班。" if len(prompts) == 1 else "第2章认画。"
            return result

        async def advance(current):
            return await self.service.resume(
                current.novel_id, current.run_id,
                BlueprintRunControlRequest(user_id=current.user_id, expected_revision=current.revision),
                require_explicit_midpoints=True,
            )

        self.planner_service.generate = propose
        pending = await advance(run)
        with self.assertRaisesRegex(BlueprintCandidateValidationError, "character_arcs.*midpoint_shift"):
            await advance(pending)
        failed = self.service.get(self.novel_id, run.run_id, run.user_id)
        self.assertEqual(failed.status, "pending_novel_plan")
        self.assertIsNone(failed.novel_plan_result)
        rejected = failed.events[-1].payload["rejected_candidate"]
        self.assertIn("第7章", rejected["character_arcs"][0]["midpoint_shift"])
        ready = await advance(failed)
        self.assertEqual(ready.status, "ready")
        self.assertEqual(len(prompts), 2)
        for prompt in prompts:
            self.assertIn("midpoint_shift", prompt)
            self.assertIn("只写一次转折", prompt)
        compiled = FullBookBlueprintCompiler.compile(ready)
        self.assertEqual(compiled.global_director.character_arc_milestones[0].midpoint_chapter, 2)
        brief = {"target_word_count": 80000}
        for shift in ("起疑。", "第3章至第5章起疑。", "第3章后离开。", "第21章认画。", "", "第0章"):
            with self.subTest(shift=shift):
                plan = {"character_arcs": [{"midpoint_shift": shift}]}
                self.assertTrue(midpoint_violations(brief, plan, fallback_chapter_word_count=4000))
        self.assertFalse(midpoint_violations(brief, {"character_arcs": [{"midpoint_shift": "第 20 章：认画。"}]},
                                             fallback_chapter_word_count=4000))

    async def test_character_midpoint_uses_an_explicit_chapter_without_moving_other_events(self):
        from app.blueprints.compiler import FullBookBlueprintCompiler

        run = await self.ready_run()
        plan = run.novel_plan_result.candidate
        default = FullBookBlueprintCompiler.compile(run)
        original = default.global_director.character_arc_milestones[0].midpoint_chapter
        arc = plan.character_arcs[0]

        def compile_with(*shifts):
            arcs = [arc.model_copy(update={"character_id": f"person-{i}", "midpoint_shift": shift})
                    for i, shift in enumerate(shifts)]
            result = run.novel_plan_result.model_copy(update={
                "candidate": plan.model_copy(update={"character_arcs": arcs}),
            })
            return FullBookBlueprintCompiler.compile(run.model_copy(update={"novel_plan_result": result}))

        shifts = ["第10章得知旧事，回访当事人。", "第 12 章：当面承认。", "查明旧事。"]
        compiled = compile_with(*shifts)
        milestones = compiled.global_director.character_arc_milestones
        self.assertEqual([m.midpoint_chapter for m in milestones], [10, 12, original])
        self.assertEqual([m.midpoint_shift for m in milestones], shifts)
        for field in ("plot_milestones", "foreshadow_windows", "stage_directives", "narrative_questions"):
            self.assertEqual(getattr(compiled.global_director, field), getattr(default.global_director, field))
        self.assertEqual(compiled.chapters, default.chapters)
        for ambiguous in ("第10章至第12章核实旧事。", "第10章后才得知。", "第10章左右",
                          "第10章前后回访。", "第10章起持续追查。", "第10章或第11章说明。",
                          "第10章先回访，第12章才得知。", "他回忆起第10章的事。"):
            with self.subTest(ambiguous=ambiguous):
                result = compile_with(ambiguous)
                self.assertEqual(result.global_director.character_arc_milestones[0].midpoint_chapter, original)
        for number in (0, default.chapter_count + 1):
            with self.subTest(number=number), self.assertRaisesRegex(ValueError, "midpoint_shift"):
                compile_with(f"第{number}章才承认。")
        self.assertEqual(self.service.get(self.novel_id, run.run_id, "blueprint-user").revision, run.revision)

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

        self.assertEqual(compilation.compiler_version, "full_book_budget_v4")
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

    async def test_final_plot_milestone_is_scheduled_in_final_chapter(self):
        ready = await self.ready_run()
        source = ready.novel_plan_result.candidate
        beats = [
            beat.model_copy(update={"beat_id": f"finale-{index}", "order": index})
            for index, beat in enumerate(source.main_plot, start=1)
        ]
        if len(beats) < 2:
            beats.append(beats[0].model_copy(
                update={"beat_id": "finale-2", "order": 2,
                 "title": "终局选择", "summary": "主角完成最后抉择并承担后果。"}
            ))
        edited = self.service.update_candidate(
            self.novel_id,
            ready.run_id,
            BlueprintCandidateUpdateRequest(
                user_id="blueprint-user",
                expected_revision=ready.revision,
                novel_plan=source.model_copy(update={"main_plot": beats}),
                edit_summary="Regression fixture for final milestone placement.",
            ),
        )
        compilation = self.service.compile_full_book(
            self.novel_id,
            ready.run_id,
            "blueprint-user",
            preferred_arc_chapter_count=8,
        )
        self.assertEqual(compilation.chapter_count, 40)
        self.assertEqual(
            compilation.global_director.plot_milestones[-1].target_chapter,
            compilation.chapter_count,
        )

    async def test_generated_plan_retries_volume_event_outside_its_allocated_chapters(self):
        create = self.service.create(self.novel_id, self.request()).run

        async def advance(run):
            return await self.service.resume(
                self.novel_id, run.run_id,
                BlueprintRunControlRequest(user_id=run.user_id, expected_revision=run.revision),
            )

        bible = await advance(create)
        original = self.planner_service.generate
        prompts = []

        async def generate(novel_id, request, **kwargs):
            prompts.append(request.instruction)
            result = await original(novel_id, request, **kwargs)
            plan = result.candidate
            plan.main_plot[0].target_chapter = 18
            event = "沈雾进入零号站"
            volume = plan.volume_plans[0]
            plan.volume_plans = [
                volume.model_copy(update={
                    "volume_number": n, "target_word_count": words,
                    "major_events": [event] if n == (2 if len(prompts) == 1 else 1) else [],
                })
                for n, words in enumerate([60000, 30000, 30000], 1)
            ]
            return result

        self.planner_service.generate = generate
        with self.assertRaisesRegex(BlueprintCandidateValidationError, "第18章.*第2卷.*第21至30章"):
            await advance(bible)
        current = self.service.get(self.novel_id, create.run_id, create.user_id)
        self.assertEqual(current.status, "pending_novel_plan")
        self.assertIsNone(current.novel_plan_result)
        self.assertFalse(current.authoritative_persisted)
        self._check_volume_retry(current)
        ready = await advance(current)
        self.assertEqual(ready.status, "ready")
        self.assertEqual(len(prompts), 2)
        self.assertIn("第18章", prompts[1])
        self.assertIn("第21至30章", prompts[1])
        self.assertIn("第1卷60000字，第1至20章", prompts[0])
        self.assertIn("第1卷60000字，第1至20章，对应节拍章号[18", prompts[1])
        self.assertIn("第2卷30000字，第21至30章", prompts[1])
        self.assertLessEqual(max(map(len, prompts)), 16000)
        compiled = self.service.compile_full_book(self.novel_id, ready.run_id, ready.user_id)
        self.assertEqual([v.target_chapter_start for v in compiled.volumes], [1, 21, 31])
        self.assertFalse(ready.authoritative_persisted)

    def _check_volume_retry(self, run):
        from scripts import r8_autobook as auto, r8_author_design as design

        scope = {"volume_retry_policy": "first_outline_alignment_v1", "profile": "custom",
                 "author_design_version": design.VERSION}
        state = {
            "stage_attempts": 4, "run_id": run.run_id,
            "events": [
                {"stage": "story_bible", "attempt": i, "status": "error"} for i in (1, 2)
            ] + [
                {"stage": "story_bible", "attempt": 3, "status": "pending_novel_plan",
                 "revision": run.revision - 2, "candidate_revision": run.candidate_revision},
                {"stage": "novel_plan", "attempt": 4, "status": "error", "error": run.error,
                 "reloaded_revision": run.revision, "reloaded_status": run.status},
            ],
        }

        def slots(saved=scope, history=state, current=run):
            return list(design.stage_numbers(
                history, enabled=True,
                volume_retry=lambda: auto.can_retry_volume(saved, history, current),
            ))

        self.assertEqual(slots(), [5])
        self.assertEqual(list(design.stage_numbers(state, enabled=True)), [])
        for change in ({"volume_retry_policy": None}, {"volume_retry_policy": True},
                       {"profile": "mystery"}, {"author_design_version": None}):
            self.assertEqual(slots(saved={**scope, **change}), [])
        for change in ({"stage_attempts": 5}, {"run_id": "other"}, {"events": state["events"][1:]}):
            self.assertEqual(slots(history={**state, **change}), [])
        for change in ({"attempt": 3}, {"reloaded_revision": 0}, {"error": "other"},
                       {"provider_insufficient_balance": True}, {"stopped_after_requested_stage": True}):
            history = {**state, "events": state["events"][:-1] + [{**state["events"][-1], **change}]}
            self.assertEqual(slots(history=history), [])
        for change in ({"revision": run.revision + 1}, {"candidate_revision": run.candidate_revision + 1},
                       {"status": "ready"}, {"is_stale": True}, {"events": run.events[:-1]}):
            self.assertEqual(slots(current=run.model_copy(update=change)), [])
        for key in ("rejected_candidate_sha256", "rejected_candidate", "stage", "error"):
            changed = run.model_copy(deep=True)
            changed.events[-1].payload.pop(key)
            self.assertEqual(slots(current=changed), [])
        changed = run.model_copy(deep=True)
        payload = changed.events[-1].payload
        payload["rejected_candidate"]["main_plot"][0]["target_chapter"] = 22
        self.assertEqual(slots(current=changed), [])
        payload["rejected_candidate_sha256"] = auto.digest(payload["rejected_candidate"])
        self.assertEqual(slots(current=changed), [])

    async def test_automatic_outline_uses_the_compilation_fallback_without_changing_minimal_brief(self):
        from scripts.r8_fixed_brief_policy import FALLBACK_CHAPTER_WORD_COUNT, project_identity

        premise = "记者寻找地图上不存在的车站。"
        title, genre = project_identity("custom", title=None, genre=None, premise=premise)
        project = self.novels.create_project(NovelProjectCreate(
            user_id="blueprint-user", title=title, genre=genre, premise=premise, target_word_count=80000,
        ))
        service = BlueprintRunService(
            storage=self.workspace, novel_service=self.novels,
            story_bible_service=self.story_service, planner_service=self.planner_service,
            outline_fallback_chapter_word_count=FALLBACK_CHAPTER_WORD_COUNT,
        )
        run = service.create(project.novel_id, self.request()).run
        original = run.book_brief.model_dump(mode="json")
        self.assertEqual((original["title"], original["genre"]), (premise, ""))
        self.assertFalse(original["chapter_target_word_count"])
        prompts = []
        generate = self.planner_service.generate

        async def propose(novel_id, request, **kwargs):
            prompts.append(request.instruction)
            result = await generate(novel_id, request, **kwargs)
            plan = result.candidate
            plan.main_plot[0].target_chapter = 11
            plan.volume_plans = [
                plan.volume_plans[0].model_copy(update={
                    "volume_number": n, "target_word_count": 40000,
                    "major_events": [plan.main_plot[0].title] if n == len(prompts) else [],
                })
                for n in (1, 2)
            ]
            return result

        async def advance(current):
            return await service.resume(
                project.novel_id, current.run_id,
                BlueprintRunControlRequest(user_id=current.user_id, expected_revision=current.revision),
            )

        self.planner_service.generate = propose
        bible = await advance(run)
        with self.assertRaisesRegex(BlueprintCandidateValidationError, "第11章.*第1卷.*第1至10章"):
            await advance(bible)
        rejected = service.get(project.novel_id, run.run_id, run.user_id)
        self._check_volume_retry(rejected)
        ready = await advance(rejected)
        self.assertIn("按全书字数与章长计算共20章", prompts[0])
        self.assertIn("第2卷40000字，第11至20章，对应节拍章号[11", prompts[1])
        self.assertEqual(ready.book_brief.model_dump(mode="json"), original)
        self.assertFalse(ready.authoritative_persisted)
        self.assertEqual(ready.coverage.requirements, [])
        self.assertTrue(ready.coverage.all_resolved)
        compiled = service.compile_full_book(
            project.novel_id, ready.run_id, ready.user_id, fallback_chapter_word_count=FALLBACK_CHAPTER_WORD_COUNT,
        )
        self.assertEqual(compiled.chapter_count, 20)
        self.assertEqual(compiled.compiled_word_count, 80000)
        self.assertEqual([v.target_chapter_start for v in compiled.volumes], [1, 11])

    async def test_volume_guidance_includes_last_chapter_without_changing_author_choices(self):
        from app.blueprints.compiler import FullBookBlueprintCompiler as compiler

        ready = await self.ready_run()
        ready.book_brief.target_word_count = 80000
        ready.book_brief.chapter_target_word_count = 4000
        before = ready.model_dump(mode="json")
        guidance = compiler.volume_guidance(ready)
        self.assertIn("可选", guidance)
        self.assertIn("order 是节拍序号", guidance)
        self.assertIn("target_chapter 是全书章号", guidance)
        self.assertIn("第1卷40000字，第1至10章", guidance)
        self.assertIn("第2卷40000字，第11至20章", guidance)
        self.assertEqual(guidance, compiler.volume_guidance(ready, fallback_chapter_word_count=3000))
        self.assertEqual(compiler._volume_ranges(20, [32000, 24000, 24000]), [(1, 8), (9, 14), (15, 20)])
        self.assertEqual(ready.model_dump(mode="json"), before)
        ready.book_brief.chapter_target_word_count = 0
        self.assertEqual(compiler.volume_guidance(ready), "")

    async def test_volume_guidance_precedes_optional_context_under_prompt_pressure(self):
        from app.blueprints.compiler import FullBookBlueprintCompiler as compiler

        ready = await self.ready_run()
        allocation = compiler.volume_guidance(ready)
        with patch.object(self.service.__class__, "_story_sources", return_value=[]):
            short = self.service._compiled_instruction(ready, target="novel_plan")
        filler = "甲" * (16000 - len(short) + len(allocation) - 70)
        with patch.object(self.service.__class__, "_story_sources", return_value=[{"cast": filler}, {"cast": "乙"}]):
            prompt = self.service._compiled_instruction(ready, target="novel_plan")
        self.assertIn(allocation, prompt)
        self.assertIn('"cast":"乙"', prompt)
        self.assertTrue(prompt.endswith(ready.request.instruction))
        self.assertLessEqual(len(prompt), 16000)

    async def test_future_arc_handoffs_preserve_actions_and_qualifiers_in_chapter_context(self):
        run = await self.ready_run()
        saved = self.service.save_full_book_compilation(
            self.novel_id, run.run_id,
            BlueprintFullBookCompilationRequest(user_id="blueprint-user", expected_revision=run.revision),
        )
        arcs = await self.service.generate_arc_candidate_batch(
            self.novel_id, run.run_id, BlueprintArcBatchGenerateRequest(
                user_id="blueprint-user", expected_revision=saved.revision, max_items=2,
            ),
        )
        chapters = await self.service.generate_chapter_candidate_batch(
            self.novel_id, run.run_id, BlueprintChapterBatchGenerateRequest(
                user_id="blueprint-user", expected_revision=arcs.run.revision, max_items=1,
            ),
        )
        first, later = [item.result.candidate for item in arcs.items[:2]]
        n = later.target_chapter_start
        turn = later.turning_points[0]
        action = "沈雾约定开市再交还租契。"
        result = "租契仍在手里，尚未交出。"
        future = later.model_copy(update={"turning_points": [
            turn.model_copy(update=dict(title=f"第{n}章：定约", description=action, consequence=result)),
            turn.model_copy(update=dict(title="交付", description="把租契交给店家。")),
            turn.model_copy(update=dict(title="第1章：错误章号", description="交还押金。")),
            turn.model_copy(update=dict(title=f"第{n}章：散场", description="各自散去。")),
        ]})
        args = (chapters.run, chapters.items[0], first)
        original = self.service._chapter_batch_instruction(*args)
        raw = self.service._chapter_batch_instruction(*args, future_arcs=[future, first])
        enriched = json.loads(raw)
        self.assertLessEqual(len(raw), 16000)
        self.assertEqual(enriched.pop("future_arc_handoffs"), [[n, action, result]])
        self.assertIn("不能提前", enriched.pop("handoff_check"))
        self.assertEqual(enriched, json.loads(original))
        huge = future.model_copy(deep=True)
        huge.turning_points[0].consequence = "余款未清。" * 350
        self.assertEqual(self.service._chapter_batch_instruction(*args, future_arcs=[huge]), original)
        full = json.dumps({"task": "保" * 15970}, ensure_ascii=False)
        self.assertEqual(self.service._with_future_arc_handoffs(first.target_chapter_end, [future], full), full)
        self.assertEqual(self.service._with_future_arc_handoffs(n, [future], original), original)

    async def test_prospective_plot_time_is_context_not_an_early_occurrence(self):
        run = await self.ready_run()
        plan = run.novel_plan_result.candidate
        sample = plan.main_plot[0]
        plan.main_plot = [
            sample.model_copy(update={"target_chapter": n, "summary": text})
            for n, text in ((1, "开市前夕，她出门。"), (4, "雨落下。"),
                            (6, "已经决定，不再兜售。"), (8, "她路过站前。"),
                            (11, "展会将至，行商聚集。"), (12, "展会开始前，他还在路上。"),
                            (13, "展会将至并非他的原话。"))
        ]
        base = '{"task":"保留作者原文"}'
        add = self.service._with_future_time_cues
        expanded = json.loads(add(run, 1, base))
        self.assertEqual(expanded["task"], "保留作者原文")
        self.assertEqual(expanded["future_time_cues"], [[11, "展会将至"], [12, "展会开始前"]])
        self.assertEqual(add(run, 12, base), base)
        full = json.dumps({"task": "文" * 15980}, ensure_ascii=False)
        self.assertEqual(add(run, 1, full), full)

    async def test_explicit_author_deadline_uses_unique_plot_event_and_allows_a_decision_before_expiry(self):
        from app.blueprints.chronology import deferred_deadlines

        run = await self.ready_run()
        plan = run.novel_plan_result.candidate
        run.book_brief.style_guide = {"ending": "铺子归原主，租期在展会结束后到期。"}
        beat = plan.main_plot[0]
        beat.target_chapter = 7
        beat.summary = "她凑不齐钱，租期届满时她把钥匙交给房东。"
        event = beat.model_copy(update={
            "beat_id": "exhibition", "order": 2, "title": "会场",
            "summary": "展会开始，货物全部摆好。", "target_chapter": 17,
        })
        plan.main_plot = [beat, event]
        with self.assertRaisesRegex(BlueprintCandidateValidationError, r"main_plot\[0\].*第17章.*第7章"):
            self.service._assert_candidate_relationships(run)
        info = self.service._timeline_contract(run)
        self.assertEqual(info["author_deadlines"], [
            {"requirement": "租期在展会结束后到期", "preceding_event": "展会", "event_chapter": 17},
        ])
        rule, = deferred_deadlines(run.book_brief, plan)
        for fact in ("租期届满，她走了。", "她点钱。租期已经到期。", "租期已届满。"):
            self.assertTrue(rule.violation(7, [fact]))
            self.assertIsNone(rule.violation(18, [fact]))
        for future in ("她决定不再续租，租期届满后再归还钥匙。", "租期未到。",
                       "等租期届满才交钥匙。", "她担心租期届满。", "租期届满时将交钥匙。"):
            beat.summary = future
            self.service._assert_candidate_relationships(run)
        for sentence in ("展会开始前，众人还在准备。", "预演真实展会开始。", "等真正的展会开始。"):
            event.summary = sentence
            self.assertIsNone(deferred_deadlines(run.book_brief, plan)[0].chapter)
        for sentence in ("真实展会开始。", "真正的展会如期举行。"):
            event.summary = sentence
            self.assertEqual(deferred_deadlines(run.book_brief, plan)[0].chapter, 17)
        event.summary = "展会如期举行。"
        plan.main_plot.append(event.model_copy(update={"target_chapter": 25, "order": 3}))
        self.assertIsNone(deferred_deadlines(run.book_brief, plan)[0].chapter)
        run.book_brief.style_guide = {"ending": "租期并非在展会后到期。"}
        self.assertEqual(deferred_deadlines(run.book_brief, plan), [])

    async def test_unique_timeline_action_cannot_be_moved_off_its_named_day(self):
        from app.story_bible_generation.schemas import StoryBibleTimelineEventCandidate

        run = await self.ready_run()
        bible = run.story_bible_result.candidate
        action = "老木匠没有答话，却把全部木料都让给了徒弟。"
        item = StoryBibleTimelineEventCandidate(order=1, event="入冬后第一个开市日，" + action)
        bible.timeline = [item]
        plan = run.novel_plan_result.candidate
        beat = plan.main_plot[0]
        plan.main_plot = [beat]
        for before in ("开市日前", "开市日之后", "开市日前一天", "开市日的次日"):
            beat.summary = before + "，" + action
            with self.assertRaisesRegex(BlueprintCandidateValidationError, "main_plot.*开市日"):
                self.service._assert_candidate_relationships(run)
        for text in ("开市日，" + action, "开市日当天，" + action, "送货日后，" + action,
                     "开市日前，老木匠只是答应会送。", "开市日天亮前，" + action):
            beat.summary = text
            self.service._assert_candidate_relationships(run)
        beat.summary = "开市日前，" + action
        bible.timeline.append(item.model_copy(update={"order": 2, "event": beat.summary}))
        self.service._assert_candidate_relationships(run)

    async def test_author_deferred_transfer_is_checked_in_plot_and_both_volume_states(self):
        from app.blueprints.chronology import deferred_deadlines, plot_deadline_violations

        run = await self.ready_run()
        brief, plan = run.book_brief, run.novel_plan_result.candidate
        brief.target_word_count, brief.chapter_target_word_count = 80000, 4000
        brief.style_guide = {"ending": "旧宅原为她家所有，典期在展会结束后届满。她放弃赎回，宅子归典主。"}
        beat = plan.main_plot[0]
        beat.target_chapter, beat.summary = 7, "她做了决定，旧宅归典主。"
        plan.main_plot = [beat, beat.model_copy(update={
            "beat_id": "exhibition", "order": 2, "title": "会场",
            "summary": "展会开始，客人入场。", "target_chapter": 15,
        })]
        plan.volume_plans = [
            plan.volume_plans[0].model_copy(update={
                "volume_number": i, "target_word_count": 40000,
                "start_state": "宅子已归典主。" if i == 2 else "筹款。",
                "end_state": "她无钱赎回，旧宅归了典主。",
            }) for i in (1, 2)
        ]
        contract = self.service._timeline_contract(run)
        self.assertEqual(contract["deferred_transfer_subjects"], [["旧宅", "宅子"]])
        self.assertIn("卷初", contract["transfer_rule"])
        problems = plot_deadline_violations(brief, plan)
        self.assertEqual([p.split()[0] for p in problems], [
            "main_plot[0]", "volume_plans[0].end_state", "volume_plans[1].start_state",
        ])
        self.assertEqual(problems, plot_deadline_violations(
            brief.model_dump(mode="json"), plan.model_dump(mode="json")))
        rule, = deferred_deadlines(brief, plan)
        for sentence in ("她决定不再赎回，旧宅将归典主。", "等典期结束，旧宅归典主。",
                         "等展会结束，宅子归典主。", "旧宅归典主？", "她怕宅子归典主。",
                         "旧宅未归典主。", "别院已归典主。", "旧宅归典主保管。"):
            self.assertIsNone(rule.violation(7, [sentence]), sentence)
        self.assertIsNone(rule.violation(16, ["旧宅归典主。"]))
        brief.chapter_target_word_count = None
        self.assertEqual(len(plot_deadline_violations(brief, plan)), 1)
        self.assertEqual(plot_deadline_violations(brief, plan, fallback_chapter_word_count=4000), problems)
        for source in ("典期在展会后届满。",
                       "东院原为她家所有，典期在展会后届满。她放弃赎回，西院归典主。",
                       "旧宅原为她家所有，典期在展会后届满。她提前放弃赎回，宅子归典主。"):
            brief.style_guide = {"ending": source}
            self.assertEqual(plot_deadline_violations(brief, plan), [])
            self.assertNotIn("deferred_transfer_subjects", self.service._timeline_contract(run))

    async def test_deadline_applies_before_arc_and_chapter_acceptance_even_after_edits(self):
        from app.planner.schemas import ChapterPlanCandidate, StoryArcCandidate

        run = await self.ready_run()
        run.book_brief.ending_constraint = "典期在秋汛后届满。"
        beat = run.novel_plan_result.candidate.main_plot[0]
        beat.target_chapter = 17
        beat.summary = "秋汛来临，大家合力护堤。"
        chapter = ChapterPlanCandidate(
            chapter_number=7, arc_id="a", title="还钥匙", closing_state="典期届满，钥匙交给典主。",
        )
        arc = StoryArcCandidate(
            volume_number=1, arc_number=2, target_chapter_start=5, target_chapter_end=7,
            title="抉择", closing_state=chapter.closing_state,
        )
        original = run.model_dump(mode="json")
        arc_errors = self.service._arc_constraint_violations(run, arc)
        chapter_errors = self.service._chapter_constraint_violations(
            run, chapter, compilation_revision=1, chapter_number=7,
        )
        for errors in [arc_errors, chapter_errors]:
            self.assertTrue(any("典期在秋汛后届满" in s and "第17章" in s for s in errors), errors)
        self.assertEqual(run.model_dump(mode="json"), original)

    async def test_fixed_viewpoint_rechecked_on_edited_scenes_but_not_author_timeline(self):
        run = await self.ready_run()
        run.book_brief.pov_strategy = "第三人称限知，跟随沈雾。"
        run.story_bible_result.candidate.characters.append(StoryBibleCharacterCandidate(canonical_name="余川"))
        chapter = ChapterPlanCandidate(
            chapter_number=4, arc_id="a", title="转述", pov_character_id="沈雾",
            scene_beats=[{"beat_id": "b", "order": 1, "title": "夜行", "character_ids": ["余川"],
                          "summary": "余川独自在车站等车。"}],
        )
        original = run.model_dump(mode="json")
        self.assertIn("全书限知视角跟随沈雾", self.service._compiled_instruction(run, target="novel_plan"))
        def check():
            return self.service._chapter_constraint_violations(
                run, chapter, compilation_revision=1, chapter_number=4,
            )
        self.assertTrue(any("scene_beats[0].character_ids" in issue for issue in check()))
        chapter.scene_beats[0].character_ids.append("沈雾")
        chapter.scene_beats[0].summary = "余川向沈雾说起自己独自等车的事。"
        self.assertEqual(check(), [])
        self.assertEqual(run.model_dump(mode="json"), original)

    async def test_volume_event_alignment_is_exact_and_ignores_ambiguous_mentions(self):
        from app.blueprints.compiler import FullBookBlueprintCompiler
        ready = await self.ready_run()
        plan = ready.novel_plan_result.candidate
        volume = plan.volume_plans[0]
        plan.volume_plans = [
            volume.model_copy(update={"volume_number": n, "target_word_count": 60000})
            for n in (1, 2)
        ]
        person = ready.story_bible_result.candidate.characters[0]
        person.aliases = ["小雾"]
        beat = plan.main_plot[0]
        beat.target_chapter = 8
        check = FullBookBlueprintCompiler.volume_alignment_errors
        for event, wrong in [
            ("进入零号站", True), ("小雾进入零号站", True), ("沈雾进入零号站", True),
            ("准备进入零号站", False), ("小雾回想进入零号站的后果", False),
        ]:
            with self.subTest(event=event):
                plan.volume_plans[1].major_events = [event]
                self.assertEqual(bool(check(ready)), wrong)
        plan.volume_plans[1].major_events = ["进入零号站"]
        plan.volume_plans[0].major_events = ["进入零号站"]
        self.assertEqual(check(ready), [])
        plan.volume_plans[0].major_events = []
        plan.main_plot.append(beat.model_copy(update={"beat_id": "return", "order": 2, "target_chapter": 21}))
        self.assertEqual(check(ready), [])
        plan.main_plot.pop()
        beat.target_chapter = None
        self.assertEqual(check(ready), [])
        beat.target_chapter = 8
        ready.book_brief.chapter_target_word_count = 0
        self.assertEqual(check(ready), [])

    async def test_global_director_preserves_explicit_plot_chapter_targets(self):
        ready = await self.ready_run()
        source = ready.novel_plan_result.candidate
        beats = [
            beat.model_copy(
                update={
                    "beat_id": f"coordinate-{index}",
                    "order": index,
                    "target_chapter": target,
                }
            )
            for index, (beat, target) in enumerate(
                zip(
                    source.main_plot * 3,
                    [1, 8, 20],
                    strict=False,
                ),
                start=1,
            )
        ]
        edited = self.service.update_candidate(
            self.novel_id,
            ready.run_id,
            BlueprintCandidateUpdateRequest(
                user_id="blueprint-user",
                expected_revision=ready.revision,
                novel_plan=source.model_copy(update={"main_plot": beats}),
                edit_summary="Regression fixture for explicit beat chapter coordinates.",
            ),
        )
        compilation = self.service.compile_full_book(
            self.novel_id,
            ready.run_id,
            "blueprint-user",
            preferred_arc_chapter_count=8,
        )
        self.assertEqual(
            [item.target_chapter for item in compilation.global_director.plot_milestones],
            [1, 8, 20],
        )

    async def test_global_director_rejects_partial_or_out_of_range_plot_targets(self):
        ready = await self.ready_run()
        source = ready.novel_plan_result.candidate
        beats = [
            beat.model_copy(update={"beat_id": f"bad-coordinate-{index}", "order": index})
            for index, beat in enumerate(source.main_plot * 3, start=1)
        ]
        beats = [
            beats[0].model_copy(update={"target_chapter": 1}),
            beats[1],
            beats[2].model_copy(update={"target_chapter": 41}),
        ]
        edited = self.service.update_candidate(
            self.novel_id,
            ready.run_id,
            BlueprintCandidateUpdateRequest(
                user_id="blueprint-user",
                expected_revision=ready.revision,
                novel_plan=source.model_copy(update={"main_plot": beats}),
                edit_summary="Regression fixture for invalid beat chapter coordinates.",
            ),
        )
        with self.assertRaisesRegex(ValueError, "provided for every beat"):
            self.service.compile_full_book(
                self.novel_id,
                ready.run_id,
                "blueprint-user",
                preferred_arc_chapter_count=8,
            )
        complete = [
            beat.model_copy(update={"target_chapter": target})
            for beat, target in zip(beats, [1, 2, 41], strict=True)
        ]
        self.service.update_candidate(
            self.novel_id,
            ready.run_id,
            BlueprintCandidateUpdateRequest(
                user_id="blueprint-user",
                expected_revision=edited.revision,
                novel_plan=source.model_copy(update={"main_plot": complete}),
                edit_summary="Complete invalid-coordinate regression fixture.",
            ),
        )
        with self.assertRaisesRegex(ValueError, "exceeds the compiled chapter count"):
            self.service.compile_full_book(
                self.novel_id,
                ready.run_id,
                "blueprint-user",
                preferred_arc_chapter_count=8,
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

    async def test_batch_reasoning_override_is_scoped_and_defaults_still_inherit(self):
        ready = await self.ready_run()
        self.assertEqual(ready.request.reasoning_effort, "medium")
        current = self.service.save_full_book_compilation(
            self.novel_id, ready.run_id,
            BlueprintFullBookCompilationRequest(
                user_id="blueprint-user", expected_revision=ready.revision,
            ),
        )
        for target in ("story_arc", "chapter_plan"):
            request_type = (BlueprintArcBatchGenerateRequest if target == "story_arc"
                            else BlueprintChapterBatchGenerateRequest)
            generate = (self.service.generate_arc_candidate_batch if target == "story_arc"
                        else self.service.generate_chapter_candidate_batch)
            for override, expected in ((None, "medium"), ("none", "none")):
                batch = await generate(
                    self.novel_id, ready.run_id,
                    request_type(user_id="blueprint-user", expected_revision=current.revision,
                                 max_items=1, reasoning_effort=override),
                )
                self.assertEqual(batch.failed_count, 0)
                self.assertEqual(batch.claimed_count, 1)
                planner_request = self.planner_service.calls[-1][0]
                self.assertEqual(planner_request.target, target)
                self.assertEqual(planner_request.reasoning_effort, expected)
                self.assertEqual(batch.run.request.reasoning_effort, "medium")
                self.assertFalse(batch.authoritative_persisted)
                self.assertFalse(batch.run.full_book_acceptance_complete)
                current = batch.run
        self.assertEqual(self.planner_service.accept_calls, [])

    async def test_batch_reasoning_override_does_not_bypass_revision_cas(self):
        ready = await self.ready_run()
        saved = self.service.save_full_book_compilation(
            self.novel_id, ready.run_id,
            BlueprintFullBookCompilationRequest(
                user_id="blueprint-user", expected_revision=ready.revision,
            ),
        )
        before_calls = len(self.planner_service.calls)
        with self.assertRaises(BlueprintRunConflictError):
            await self.service.generate_arc_candidate_batch(
                self.novel_id, ready.run_id,
                BlueprintArcBatchGenerateRequest(
                    user_id="blueprint-user", expected_revision=saved.revision - 1,
                    max_items=1, reasoning_effort="none",
                ),
            )
        self.assertEqual(len(self.planner_service.calls), before_calls)

    async def test_batch_reasoning_override_rejects_unknown_effort(self):
        for request_type in (BlueprintArcBatchGenerateRequest, BlueprintChapterBatchGenerateRequest):
            with self.subTest(request_type=request_type.__name__):
                with self.assertRaises(ValueError):
                    request_type(user_id="blueprint-user", expected_revision=1,
                                 reasoning_effort="unbounded")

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
        self.assertNotIn(
            "证物安全硬规则",
            planner_call[0].instruction,
        )
        self.assertNotIn(
            "不得启动证据销毁预案",
            planner_call[0].instruction,
        )
        self.assertNotIn("temporary Chapter model failure", planner_call[0].instruction)
        self.assertEqual(json.loads(planner_call[0].instruction)["retry_feedback"], "")
        with self.workspace._connect() as conn:
            rows = conn.execute(
                """
                SELECT candidate_revision, status, result_json, error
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
        self.assertEqual(rows[0]["error"], "temporary Chapter model failure")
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

    async def test_chapter_batch_rejects_brief_ungrounded_evidence(self) -> None:
        project = self.novels.get_project(self.novel_id)
        self.novels.update_book_brief(
            self.novel_id,
            BookBriefUpdate(
                expected_project_revision=project.revision,
                constraints=[
                    "核心谜底必须通过可核对物证与证词交叉核验。"
                ],
            ),
        )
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
        original_generate = self.planner_service.generate

        async def introduce_ungrounded_evidence(*args, **kwargs):
            result = await original_generate(*args, **kwargs)
            request = args[1]
            if request.target == "chapter_plan":
                candidate = result.candidate
                first_beat = candidate.scene_beats[0].model_copy(
                    update={
                        "summary": "沈雾使用紫外线灯检查既有记录。"
                    }
                )
                result = result.model_copy(
                    update={
                        "candidate": candidate.model_copy(
                            update={
                                "scene_beats": [
                                    first_beat,
                                    *candidate.scene_beats[1:],
                                ]
                            }
                        )
                    }
                )
            return result

        self.planner_service.generate = introduce_ungrounded_evidence
        batch = await self.service.generate_chapter_candidate_batch(
            self.novel_id,
            ready.run_id,
            BlueprintChapterBatchGenerateRequest(
                user_id="blueprint-user",
                expected_revision=arcs.run.revision,
                max_items=1,
            ),
        )

        self.assertEqual(batch.claimed_count, 1)
        self.assertEqual(batch.ready_count, 0)
        self.assertEqual(batch.failed_count, 1)
        chapter = batch.items[0]
        self.assertEqual(chapter.status, "failed")
        self.assertIn("Brief-ungrounded evidence term", chapter.error)
        self.assertIn("紫外线", chapter.error)
        self.assertIsNone(chapter.result)
        with self.workspace._connect() as conn:
            rows = conn.execute(
                """
                SELECT status, result_json
                FROM blueprint_chapter_candidates
                WHERE run_id = ? AND compilation_revision = 1
                  AND chapter_number = 1
                """,
                (ready.run_id,),
            ).fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "failed")
        self.assertIsNone(rows[0]["result_json"])

    async def test_chapter_batch_rejects_duplicate_title(self) -> None:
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
        original_generate = self.planner_service.generate

        async def duplicate_second_title(*args, **kwargs):
            result = await original_generate(*args, **kwargs)
            request = args[1]
            prior = kwargs.get("nearby_chapter_plan_candidates") or []
            if request.target == "chapter_plan" and prior:
                result = result.model_copy(
                    update={
                        "candidate": result.candidate.model_copy(
                            update={"title": prior[-1].title}
                        )
                    }
                )
            return result

        self.planner_service.generate = duplicate_second_title
        chapters = await self.service.generate_chapter_candidate_batch(
            self.novel_id,
            ready.run_id,
            BlueprintChapterBatchGenerateRequest(
                user_id="blueprint-user",
                expected_revision=arcs.run.revision,
                max_items=2,
            ),
        )

        self.assertEqual(chapters.ready_count, 1)
        self.assertEqual(chapters.failed_count, 1)
        second = next(item for item in chapters.items if item.chapter_number == 2)
        self.assertIn("identical title", second.error)
        second_call = self.planner_service.calls[-1]
        self.assertIn('"title":"第1章"', second_call[0].instruction)
        self.assertIn(
            '"opening_state":"第1章开始时，主角面对一条尚未验证的线索。"',
            second_call[0].instruction,
        )
        first = next(
            item.result.candidate
            for item in chapters.items
            if item.chapter_number == 1 and item.result is not None
        )
        arc_candidate = arcs.items[0].result.candidate
        bounded_instruction = self.service._chapter_batch_instruction(
            chapters.run,
            second,
            arc_candidate,
            prior_candidates=[
                first.model_copy(
                    update={
                        "title": "标题" * 10000,
                        "opening_state": "开场" * 10000,
                        "closing_state": "收束" * 10000,
                    }
                )
            ],
            previous_failure="失败原因" * 10000,
        )
        self.assertLessEqual(len(bounded_instruction), 16000)
        bounded_payload = json.loads(bounded_instruction)
        self.assertEqual(
            bounded_payload["fixed_allocation"]["chapter_number"],
            2,
        )

    async def test_balance_failure_settles_the_batch_and_stops_provider_calls(self):
        ready = await self.ready_run()
        saved = self.service.save_full_book_compilation(
            self.novel_id, ready.run_id,
            BlueprintFullBookCompilationRequest(user_id="blueprint-user", expected_revision=ready.revision),
        )
        original_generate = self.planner_service.generate
        requested = []

        async def insufficient(*args, **kwargs):
            requested.append(args[1].target)
            raise RuntimeError("provider failed") from RuntimeError("HTTP 402")

        async def arcs(revision):
            return await self.service.generate_arc_candidate_batch(
                self.novel_id, ready.run_id,
                BlueprintArcBatchGenerateRequest(user_id="blueprint-user", expected_revision=revision,
                                                 max_items=3, retry_failed=True),
            )

        async def chapters(revision):
            return await self.service.generate_chapter_candidate_batch(
                self.novel_id, ready.run_id,
                BlueprintChapterBatchGenerateRequest(user_id="blueprint-user", expected_revision=revision,
                                                     max_items=2, retry_failed=True),
            )

        self.planner_service.generate = insufficient
        stopped = await arcs(saved.revision)
        self.assertEqual(requested, ["story_arc"])
        self.assertTrue(stopped.provider_insufficient_balance)
        self.assertEqual(stopped.failed_count, 3)
        self.assertEqual(stopped.items[0].error, "provider failed")
        self.assertIn("Not sent", stopped.items[1].error)
        self.planner_service.generate = original_generate
        restored = await arcs(stopped.run.revision)
        self.assertFalse(restored.provider_insufficient_balance)
        self.assertEqual(restored.ready_count, 3)
        self.planner_service.generate = insufficient
        blocked = await chapters(restored.run.revision)
        self.assertEqual(requested, ["story_arc", "chapter_plan"])
        self.assertTrue(blocked.provider_insufficient_balance)
        self.assertEqual(blocked.failed_count, 2)
        self.assertIn("Not sent", blocked.items[1].error)
        self.planner_service.generate = original_generate
        resumed = await chapters(blocked.run.revision)
        self.assertFalse(resumed.provider_insufficient_balance)
        self.assertEqual(resumed.ready_count, 2)
        self.assertFalse(resumed.authoritative_persisted)
        self.assertEqual(
            [json.loads(call[0].instruction)["retry_feedback"] for call in self.planner_service.calls[-2:]],
            ["", ""],
        )

    async def test_chapter_batch_does_not_generate_past_a_failed_predecessor(self):
        ready = await self.ready_run()
        saved = self.service.save_full_book_compilation(
            self.novel_id, ready.run_id,
            BlueprintFullBookCompilationRequest(
                user_id="blueprint-user", expected_revision=ready.revision,
            ),
        )
        arcs = await self.service.generate_arc_candidate_batch(
            self.novel_id, ready.run_id,
            BlueprintArcBatchGenerateRequest(
                user_id="blueprint-user", expected_revision=saved.revision,
                max_items=1,
            ),
        )
        original_generate = self.planner_service.generate
        requested = []

        async def fail_first(*args, **kwargs):
            requested.append(args[1].chapter_number)
            raise RuntimeError("first chapter failed")

        self.planner_service.generate = fail_first
        failed = await self.service.generate_chapter_candidate_batch(
            self.novel_id, ready.run_id,
            BlueprintChapterBatchGenerateRequest(
                user_id="blueprint-user", expected_revision=arcs.run.revision,
                max_items=3,
            ),
        )
        self.assertEqual(requested, [1])
        self.assertEqual(failed.ready_count, 0)
        self.assertEqual(failed.failed_count, 3)
        self.assertTrue(all(item.status == "failed" for item in failed.items))
        self.assertIn("missing chapter 1", failed.items[1].error)
        self.assertIn("missing chapter 1", failed.items[2].error)

        self.planner_service.generate = original_generate
        retried = await self.service.generate_chapter_candidate_batch(
            self.novel_id, ready.run_id,
            BlueprintChapterBatchGenerateRequest(
                user_id="blueprint-user", expected_revision=failed.run.revision,
                max_items=3,
            ),
        )
        self.assertEqual(retried.ready_count, 3)
        self.assertEqual(retried.failed_count, 0)
        self.assertEqual([item.candidate_revision for item in retried.items], [2, 2, 2])
        self.assertTrue(all(
            not json.loads(call[0].instruction)["retry_feedback"] for call in self.planner_service.calls[-3:]
        ))
        self.assertEqual(
            [entry["chapter_number"] for entry in json.loads(
                self.planner_service.calls[-1][0].instruction
            )["prior_chapter_progress"]],
            [1, 2],
        )
        self.assertFalse(retried.run.authoritative_persisted)

        revised = self.service.update_arc_candidate(
            self.novel_id, ready.run_id, compilation_revision=1, volume_number=1, arc_number=1,
            request=BlueprintArcCandidateUpdateRequest(
                user_id="blueprint-user", expected_revision=retried.run.revision,
                candidate=arcs.items[0].result.candidate.model_copy(update={"title": "调整行动时序"}),
            ),
        )
        partial = await self.service.generate_chapter_candidate_batch(
            self.novel_id, ready.run_id,
            BlueprintChapterBatchGenerateRequest(
                user_id="blueprint-user", expected_revision=revised.run.revision, max_items=1,
            ),
        )
        self.assertEqual(partial.claimed_chapter_numbers, [1])
        self.assertEqual(partial.ready_count, 1)
        self.assertEqual(partial.remaining_count, saved.full_book_compilation_artifact.compilation.chapter_count - 1)
        self.assertEqual([item.is_stale for item in partial.items], [False, True, True])

    async def test_director_blocks_explicit_early_payoff_and_returns_retry_feedback(self):
        ready = await self.ready_run()
        saved = self.service.save_full_book_compilation(
            self.novel_id, ready.run_id,
            BlueprintFullBookCompilationRequest(user_id="blueprint-user", expected_revision=ready.revision),
        )
        arcs = await self.service.generate_arc_candidate_batch(
            self.novel_id, ready.run_id,
            BlueprintArcBatchGenerateRequest(user_id="blueprint-user", expected_revision=saved.revision, max_items=1),
        )
        window = arcs.run.full_book_compilation_artifact.compilation.global_director.foreshadow_windows[0]
        fid = window.foreshadow_id
        target = window.payoff_chapter_start
        self.assertGreater(target, 1)
        original = self.planner_service.generate
        async def premature(*args, **kwargs):
            result = await original(*args, **kwargs)
            result.candidate.continuity_dependencies = [
                f"伏笔：{fid} 本章兑现，落在当面反驳。"
            ]
            return result
        self.planner_service.generate = premature
        try:
            rejected = await self.service.generate_chapter_candidate_batch(
                self.novel_id, ready.run_id,
                BlueprintChapterBatchGenerateRequest(user_id="blueprint-user", expected_revision=arcs.run.revision,
                                                      max_items=1),
            )
        finally:
            self.planner_service.generate = original
        self.assertEqual(rejected.failed_count, 1)
        self.assertIn(fid, rejected.items[0].error)
        self.assertIn(f"第{target}章", rejected.items[0].error)
        retried = await self.service.generate_chapter_candidate_batch(
            self.novel_id, ready.run_id,
            BlueprintChapterBatchGenerateRequest(user_id="blueprint-user", expected_revision=rejected.run.revision,
                                                  max_items=1, retry_failed=True),
        )
        self.assertEqual(retried.ready_count, 1)
        feedback = json.loads(self.planner_service.calls[-1][0].instruction)["retry_feedback"]
        self.assertIn(fid, feedback)
        candidate = retried.items[0].result.candidate
        for number, dep, expected in (
            (target - 1, f"{fid} 在本章兑现：人物反驳。", True),
            (target - 1, f"其他安排。{fid} 本章兑现。", True),
            (target - 1, f"{fid} 本章加强，留到第{target}章兑现。", False),
            (target - 1, f"{fid} 本章不得兑现。", False),
            (target - 1, f"不得把{fid} 本章兑现。", False),
            (target - 1, f"{fid} 本章兑现条件仍不足。", False),
            (target, f"{fid} 本章兑现：人物反驳。", False),
        ):
            with self.subTest(chapter=number, dep=dep):
                changed = candidate.model_copy(update={"chapter_number": number, "continuity_dependencies": [dep]})
                issues = self.service._chapter_constraint_violations(
                    retried.run, changed, compilation_revision=1, chapter_number=number,
                )
                self.assertEqual(any(fid in issue for issue in issues), expected)
        # A candidate can label this chapter as reinforcement while lifting
        # the exact first occurrence from a later milestone into a scene.
        run = retried.run.model_copy(deep=True)
        beat = run.novel_plan_result.candidate.main_plot[0]
        first = "沈雾第一次当面反驳，指出信誉建立在被挤掉的人身上。"
        beat.summary = "双方说清立场。" + first
        for number, line, expected in (
            (target - 1, "师父坚持不能乱；" + first + "两人僵持。", True),
            (target - 1, "下章才安排" + first, False),
            (target - 1, "沈雾第一次当面说起自己的顾虑。", False),
            (target - 1, "双方说清立场。", False),
            (target, first, False),
        ):
            changed = candidate.model_copy(update={
                "chapter_number": number, "continuity_dependencies": [f"{fid} 本章加强。"],
                "scene_beats": [candidate.scene_beats[0].model_copy(update={"summary": line})],
            })
            with self.subTest(number=number, line=line):
                issues = self.service._premature_payoffs(run, changed)
                self.assertEqual(any(beat.beat_id in issue for issue in issues), expected)
        self.assertFalse(retried.run.authoritative_persisted)

    async def test_chapter_batch_history_read_failure_is_non_blocking(self):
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
        original_history = self.workspace.list_chapter_candidate_history

        def fail_history_read(*args, **kwargs):
            raise RuntimeError("diagnostic history unavailable")

        self.workspace.list_chapter_candidate_history = fail_history_read
        try:
            result = await self.service.generate_chapter_candidate_batch(
                self.novel_id,
                ready.run_id,
                BlueprintChapterBatchGenerateRequest(
                    user_id="blueprint-user",
                    expected_revision=arcs.run.revision,
                    max_items=1,
                ),
            )
        finally:
            self.workspace.list_chapter_candidate_history = original_history
        self.assertEqual(result.ready_count, 1)
        self.assertEqual(result.failed_count, 0)

    async def test_chapter_prompt_keeps_early_progress_under_budget_pressure(self):
        ready = await self.ready_run()
        saved = self.service.save_full_book_compilation(
            self.novel_id,
            ready.run_id,
            BlueprintFullBookCompilationRequest(
                user_id="blueprint-user", expected_revision=ready.revision,
            ),
        )
        arcs = await self.service.generate_arc_candidate_batch(
            self.novel_id,
            ready.run_id,
            BlueprintArcBatchGenerateRequest(
                user_id="blueprint-user", expected_revision=saved.revision,
                max_items=1,
            ),
        )
        chapters = await self.service.generate_chapter_candidate_batch(
            self.novel_id,
            ready.run_id,
            BlueprintChapterBatchGenerateRequest(
                user_id="blueprint-user", expected_revision=arcs.run.revision,
                max_items=1, instruction="保留本批作者指令，不可裁断。",
            ),
        )
        actual = json.loads(self.planner_service.calls[-1][0].instruction)
        self.assertEqual(actual["batch_instruction"], "保留本批作者指令，不可裁断。")
        self.assertEqual(actual["prior_chapter_progress"], [])
        first = chapters.items[0].result.candidate
        item = chapters.items[0].model_copy(update={"chapter_number": 20})
        director = chapters.run.full_book_compilation_artifact.compilation.global_director
        owner = director.character_arc_milestones[0]
        start, end = owner.resolution_chapter_start, owner.resolution_chapter_end
        self.assertLess(start, end)
        self.assertNotIn("character_resolution_guidance", actual["global_director"])

        copy_run = chapters.run.model_copy(deep=True)
        compilation = copy_run.full_book_compilation_artifact.compilation
        closing = compilation.arcs[-1]
        closing_item = arcs.items[0].model_copy(update={
            "volume_number": closing.volume_number, "arc_number": closing.arc_number,
        })
        last_owner = compilation.global_director.character_arc_milestones[0]
        last_owner.end_state = "她修好要归还的旧船，保留退出值守的权利。"
        def arc_prompt(item):
            raw = self.service._arc_batch_instruction(copy_run, item, batch_instruction="作者指定的末场")
            self.assertLessEqual(len(raw), 16000)
            result = json.loads(raw)
            self.assertEqual(result["batch_instruction"], "作者指定的末场")
            return result

        self.assertNotIn("character_outcomes", arc_prompt(arcs.items[0]))
        self.assertEqual(arc_prompt(closing_item)["character_outcomes"], [
            {"character_name": owner.character_name, "end_state": last_owner.end_state, "window": [start, end]},
        ])
        last_owner.end_state = "不能裁断结尾" * 4000
        self.assertNotIn("character_outcomes", arc_prompt(closing_item))

        def staged(number):
            beat = first.scene_beats[0].model_copy(update={"character_ids": [owner.character_id]})
            return first.model_copy(update={"chapter_number": number, "scene_beats": [beat]})

        for current, expected in ((start, None), (end, start)):
            at = item.model_copy(update={"chapter_number": current})
            payload = json.loads(self.service._chapter_batch_instruction(
                chapters.run, at, arcs.items[0].result.candidate,
                prior_candidates=iter([staged(end), staged(start - 1), staged(start)]),
            ))["global_director"]
            self.assertEqual(payload["character_arc_milestones"][0]["last_planned_scene_in_resolution_window"],
                             expected)
            self.assertIn("不是收束证明", payload["character_resolution_guidance"])
        self.assertNotIn("last_planned_scene_in_resolution_window", owner.model_dump())
        history = [
            first.model_copy(update={
                "chapter_number": number,
                "title": f"前序第{number}章",
                "summary": f"第{number}章已取得B-3并核验印样。" + "摘要" * 500,
                "reveal": f"第{number}章已纠正甲证词的盲区误读。" + "揭示" * 500,
                "closing_state": f"第{number}章已公开并解职，调阅权已终止。" + "状态" * 500,
                "scene_beats": [
                    beat.model_copy(update={"summary": "事件已完成。" * 500})
                    for beat in first.scene_beats
                ],
            })
            for number in range(1, 20)
        ]
        # Even an out-of-order input must not leak later chapters into the
        # past, or drop early discoveries to fit the request limit.
        later = first.model_copy(update={
            "chapter_number": 21, "summary": "未来章节不得当作历史。",
        })
        supplement = "必须保留本批指令。" * 400
        instruction = self.service._chapter_batch_instruction(
            chapters.run, item, arcs.items[0].result.candidate,
            prior_candidates=iter([later, *reversed(history)]),
            previous_failure="前轮错误" * 10000,
            batch_instruction=supplement,
        )
        self.assertLessEqual(len(instruction), 16000)
        payload = json.loads(instruction)
        ledger = payload["prior_chapter_progress"]
        self.assertEqual([entry["chapter_number"] for entry in ledger], list(range(1, 20)))
        self.assertIn("已取得B-3", ledger[0]["summary"])
        self.assertIn("已纠正甲证词", ledger[0]["reveal"])
        self.assertIn("已公开并解职", ledger[0]["closing_state"])
        self.assertNotIn("未来章节", instruction)
        self.assertEqual(payload["batch_instruction"], supplement)
        self.assertEqual(payload["author_instruction"], chapters.run.request.instruction)
        self.assertEqual(payload["fixed_allocation"]["chapter_number"], 20)
        self.assertEqual(payload["candidate_arc_id"], item.candidate_arc_id)
        self.assertIn("stage_directive", payload["global_director"])

        # A long book must not lose its last turning point when the full
        # arc and the duplicate chapter shapes no longer fit.
        arc = arcs.items[0].result.candidate.model_copy(deep=True)
        template = arc.turning_points[0]
        arc.turning_points = [
            template.model_copy(update={
                "order": i, "title": f"转折{i}", "description": f"第{i}件手艺的交接，师父送出绷膜夹。",
                "consequence": "当天过江。" * 650, "turning_point_id": f"turn-{i}",
            }) for i in range(6, 0, -1)
        ]
        bounded = self.service._chapter_batch_instruction(
            chapters.run, item, arc, prior_candidates=history, batch_instruction="仍在同一天。",
        )
        self.assertLessEqual(len(bounded), 16000)
        compact = json.loads(bounded)
        actions = compact["story_arc_candidate"]["turning_points"]
        self.assertEqual([t["description"] for t in actions],
                         [t.description for t in reversed(arc.turning_points)])
        self.assertTrue(all("consequence" not in t for t in actions))
        self.assertEqual(len(compact["prior_chapter_progress"]), len(history))
        self.assertIn("同一天", compact["task"])
        self.assertIn("先交代谁因何未履约或改约", compact["task"])
        self.assertIn("在相邻分场写出行程", compact["task"])
        self.assertEqual(arc.turning_points[0].consequence, "当天过江。" * 650)

        # Late changes used to vanish twice: the ledger clipped the end
        # of each state and the secondary context kept the oldest plans.
        recent = [
            prior.model_copy(update={
                "closing_state": f"第{prior.chapter_number}章" + "临时看守。" * 36 + "原持有人已退出。",
                "continuity_dependencies": ["保留上一条约定。" * 16, "只代应一次，不接任。"],
            })
            for prior in history
        ]
        prompt = self.service._chapter_batch_instruction(
            chapters.run, item, arcs.items[0].result.candidate, prior_candidates=iter(recent),
            batch_instruction="守住先后次序。", previous_failure="请核实交接。" * 240,
        )
        self.assertLessEqual(len(prompt), 16000)
        entries = json.loads(prompt)["prior_chapter_progress"]
        self.assertEqual([p["chapter_number"] for p in entries], list(range(1, 20)))
        for prior, entry in zip(recent[-3:], entries[-3:]):
            self.assertEqual(entry["closing_state"], prior.closing_state)
            self.assertEqual(entry["continuity_dependencies"], prior.continuity_dependencies)
        self.assertNotIn("continuity_dependencies", entries[-4])
        self.assertTrue(ledger[-1]["closing_state"].endswith("状态"))

        # Long ledgers used to displace *all* current Director tasks.
        # Include both ends of a resolution window without leaking future scenes.
        window = director.foreshadow_windows[0]
        windows = [
            window.model_copy(update={
                "foreshadow_id": f"FS-{i}", "setup_chapter_start": a, "setup_chapter_end": a,
                "payoff_chapter_start": b, "payoff_chapter_end": b, "reinforce_chapters": reinforce,
            })
            for i, (a, b, reinforce) in enumerate(((start, end, []), (1, start, []), (1, end, [start])))
        ]
        updated = chapters.run.model_copy(deep=True)
        changed = updated.full_book_compilation_artifact.compilation.global_director
        changed.foreshadow_windows = windows
        for current, expected in ((start, ["铺垫", "兑现", "加强"]), (end, ["兑现", "兑现"])):
            prompt = self.service._chapter_batch_instruction(
                updated, item.model_copy(update={"chapter_number": current}), arcs.items[0].result.candidate,
                prior_candidates=[p.model_copy(update={"chapter_number": n})
                                  for n, p in enumerate([history[0]] * current, 1)],
                batch_instruction="保留原定行动。" * 120,
            )
            self.assertLessEqual(len(prompt), 16000)
            data = json.loads(prompt)
            self.assertEqual([p["chapter_number"] for p in data["prior_chapter_progress"]], list(range(1, current)))
            director_data = data["global_director"]
            self.assertEqual([w["current_task"] for w in director_data["foreshadow_windows"]], expected)
            self.assertIn("不能提前写结果", director_data["foreshadow_guidance"])
            self.assertEqual(director_data["character_arc_milestones"][0]["last_planned_scene_in_resolution_window"],
                             None if current == start else end - 1)
        self.assertNotIn("current_task", windows[0].model_dump())

        oversized = chapters.run.model_copy(update={
            "request": chapters.run.request.model_copy(update={
                "instruction": "不得丢失的作者要求。" * 800,
            }),
        })
        with self.assertRaisesRegex(BlueprintCandidateValidationError, "cannot preserve"):
            self.service._chapter_batch_instruction(
                oversized, item, arcs.items[0].result.candidate,
                prior_candidates=history, batch_instruction=supplement,
            )

    async def test_chapter_edit_rejects_duplicate_title(self) -> None:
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
                max_items=2,
            ),
        )
        by_number = {item.chapter_number: item for item in chapters.items}
        first = by_number[1].result
        second = by_number[2].result
        assert first is not None
        assert second is not None

        with self.assertRaisesRegex(
            BlueprintCandidateValidationError,
            "identical title",
        ):
            self.service.update_chapter_candidate(
                self.novel_id,
                ready.run_id,
                compilation_revision=1,
                chapter_number=2,
                request=BlueprintChapterCandidateUpdateRequest(
                    user_id="blueprint-user",
                    expected_revision=chapters.run.revision,
                    candidate=second.candidate.model_copy(
                        update={"title": first.candidate.title}
                    ),
                    edit_summary="duplicate title should fail",
                ),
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
        chapter_calls = [
            call for call in self.planner_service.calls
            if call[0].target == "chapter_plan"
        ]
        self.assertEqual(len(chapter_calls), 40)
        self.assertTrue(all(call[6] == 40 for call in chapter_calls))
        self.assertEqual(
            json.loads(chapter_calls[-1][0].instruction)["planned_total_chapters"],
            40,
        )
        report = self.service.validate_full_book_blueprint(
            self.novel_id,
            ready.run_id,
            "blueprint-user",
        )
        self.assertEqual(report.validator_version, "full_book_blueprint_v2")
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

        # Historical artifacts remain readable; new acceptance rejects a late
        # setup, while late reinforcement/payoff of an early seed is valid.
        run = self.service.get(self.novel_id, ready.run_id, "blueprint-user")
        artifact = run.full_book_compilation_artifact
        compilation = artifact.compilation
        director = compilation.global_director
        owner = director.character_arc_milestones[0]
        start, end = owner.resolution_chapter_start, owner.resolution_chapter_end
        for coverage in (None, run.coverage.model_copy(update={"validator_version": "intent_polarity_v3"}),
                         run.coverage.model_copy(update={"validator_version": "intent_polarity_v4"})):
            with self.subTest(coverage_missing=coverage is None), patch.object(
                self.service, "get", return_value=run.model_copy(update={"coverage": coverage})
            ):
                outdated = self.service.validate_full_book_blueprint(
                    self.novel_id, ready.run_id, "blueprint-user",
                )
                self.assertFalse(outdated.acceptance_allowed)
                self.assertIn("author_requirement_coverage_outdated", {i.code for i in outdated.issues})
        originals = self.service.list_chapter_candidates(
            self.novel_id, ready.run_id, "blueprint-user", compilation_revision=artifact.compilation_revision,
        )
        def preview(changes, revision=artifact.compilation_revision):
            return self.service.preview_chapter_replacements(
                self.novel_id, ready.run_id, "blueprint-user",
                compilation_revision=revision, candidates=changes,
            )

        proposed = originals[-1].result.candidate.model_copy(
            update={"title": "临时审议用的终章", "metadata": {}},
        )
        checked = preview([proposed])
        self.assertTrue(checked.all_coordinates_ready)
        self.assertFalse(checked.acceptance_allowed)
        self.assertFalse(checked.authoritative_persisted)
        self.assertEqual(proposed.metadata, {})
        with self.assertRaises(BlueprintRunConflictError):
            preview([proposed], revision=artifact.compilation_revision + 1)
        for changes in ([], [proposed, proposed], [proposed.model_copy(update={"chapter_number": 41})]):
            with self.assertRaises(BlueprintCandidateValidationError):
                preview(changes)
        for changed, code in (
            ({"title": originals[0].result.candidate.title}, "chapter_candidate_duplicate_title"),
            ({"metadata": {"blueprint_story_stage": "wrong"}}, "chapter_director_contract_mismatch"),
            ({"target_word_count": 0}, "chapter_word_budget_mismatch"),
            ({"arc_id": "wrong"}, "chapter_arc_binding_mismatch"),
        ):
            rejected = preview([proposed.model_copy(update=changed)])
            self.assertIn(code, {entry.code for entry in rejected.issues})
            self.assertFalse(rejected.acceptance_allowed)
        self.assertEqual(self.service.list_chapter_candidates(
            self.novel_id, ready.run_id, "blueprint-user", compilation_revision=artifact.compilation_revision,
        ), originals)
        self.assertEqual(self.service.validate_full_book_blueprint(self.novel_id, ready.run_id, "blueprint-user"), report)
        for last in (start - 1, start, end):
            items = [item.model_copy(deep=True) for item in originals]
            for item in items:
                if not start <= item.chapter_number <= end:
                    continue
                # A POV or a mention alone is not a structured scene assignment.
                for beat in item.result.candidate.scene_beats:
                    beat.summary = owner.character_name + "的旧事。"
                    beat.character_ids = [owner.character_name] if item.chapter_number == last else []
            with patch.object(self.service, "list_chapter_candidates", return_value=items):
                checked = self.service.validate_full_book_blueprint(self.novel_id, ready.run_id, "blueprint-user")
            gaps = [entry for entry in checked.issues if entry.code == "character_resolution_scene_missing"]
            self.assertEqual(len(gaps), int(last < start))
            if gaps:
                self.assertEqual(gaps[0].severity, "warning")
                self.assertIn(f"第{start - 1}章", gaps[0].detail)
                self.assertIn(owner.character_name, gaps[0].detail)
            self.assertTrue(checked.acceptance_allowed)
            self.assertFalse(checked.authoritative_persisted)
        window = director.foreshadow_windows[0]
        for setup_end, forbidden in ((35, False), (38, True)):
            changed_window = window.model_copy(update={
                "setup_chapter_start": setup_end,
                "setup_chapter_end": setup_end,
                "reinforce_chapters": [39],
                "payoff_chapter_start": 40, "payoff_chapter_end": 40,
            })
            changed_director = director.__class__.model_validate({
                **director.model_dump(mode="json"),
                "foreshadow_windows": [changed_window.model_dump(mode="json")],
            })
            changed_run = run.model_copy(update={
                "full_book_compilation_artifact": artifact.model_copy(update={
                    "compilation": compilation.model_copy(update={"global_director": changed_director}),
                }),
            })
            with self.subTest(setup_end=setup_end), patch.object(self.service, "get", return_value=changed_run):
                checked = self.service.validate_full_book_blueprint(
                    self.novel_id, ready.run_id, "blueprint-user",
                )
                self.assertEqual(any(item.code == "late_book_new_foreshadow_forbidden"
                                     for item in checked.issues), forbidden)
                self.assertEqual(checked.acceptance_allowed, not forbidden)

    async def test_full_book_validation_rejects_duplicate_chapter_fields(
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
        first_chapters = await self.service.generate_chapter_candidate_batch(
            self.novel_id,
            ready.run_id,
            BlueprintChapterBatchGenerateRequest(
                user_id="blueprint-user",
                expected_revision=arcs.run.revision,
                max_items=20,
            ),
        )
        chapters = await self.service.generate_chapter_candidate_batch(
            self.novel_id,
            ready.run_id,
            BlueprintChapterBatchGenerateRequest(
                user_id="blueprint-user",
                expected_revision=first_chapters.run.revision,
                max_items=20,
            ),
        )
        by_number = {item.chapter_number: item for item in chapters.items}
        first = by_number[1].result
        second = by_number[2].result
        assert first is not None
        assert second is not None

        duplicate_title_result = second.model_copy(
            update={
                "candidate": second.candidate.model_copy(
                    update={"title": first.candidate.title}
                )
            }
        )
        edited_run, _ = self.workspace.update_chapter_candidate(
            self.novel_id,
            ready.run_id,
            "blueprint-user",
            expected_revision=chapters.run.revision,
            compilation_revision=1,
            chapter_number=2,
            result=duplicate_title_result,
            edit_summary="inject legacy duplicate title",
        )
        report = self.service.validate_full_book_blueprint(
            self.novel_id,
            ready.run_id,
            "blueprint-user",
        )
        self.assertIn(
            "chapter_candidate_duplicate_title",
            {issue.code for issue in report.issues},
        )

        duplicate_opening_result = second.model_copy(
            update={
                "candidate": second.candidate.model_copy(
                    update={"opening_state": first.candidate.opening_state}
                )
            }
        )
        edited_run, _ = self.workspace.update_chapter_candidate(
            self.novel_id,
            ready.run_id,
            "blueprint-user",
            expected_revision=edited_run.revision,
            compilation_revision=1,
            chapter_number=2,
            result=duplicate_opening_result,
            edit_summary="inject legacy duplicate opening state",
        )
        report = self.service.validate_full_book_blueprint(
            self.novel_id,
            ready.run_id,
            "blueprint-user",
        )
        self.assertIn(
            "chapter_candidate_duplicate_opening_state",
            {issue.code for issue in report.issues},
        )

        duplicate_closing_result = second.model_copy(
            update={
                "candidate": second.candidate.model_copy(
                    update={"closing_state": first.candidate.closing_state}
                )
            }
        )
        self.workspace.update_chapter_candidate(
            self.novel_id,
            ready.run_id,
            "blueprint-user",
            expected_revision=edited_run.revision,
            compilation_revision=1,
            chapter_number=2,
            result=duplicate_closing_result,
            edit_summary="inject legacy duplicate closing state",
        )
        report = self.service.validate_full_book_blueprint(
            self.novel_id,
            ready.run_id,
            "blueprint-user",
        )
        self.assertIn(
            "chapter_candidate_duplicate_closing_state",
            {issue.code for issue in report.issues},
        )

    async def test_full_book_validation_rejects_irreversible_state_reversal(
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
        first_chapters = await self.service.generate_chapter_candidate_batch(
            self.novel_id,
            ready.run_id,
            BlueprintChapterBatchGenerateRequest(
                user_id="blueprint-user",
                expected_revision=arcs.run.revision,
                max_items=20,
            ),
        )
        chapters = await self.service.generate_chapter_candidate_batch(
            self.novel_id,
            ready.run_id,
            BlueprintChapterBatchGenerateRequest(
                user_id="blueprint-user",
                expected_revision=first_chapters.run.revision,
                max_items=20,
            ),
        )
        by_number = {item.chapter_number: item for item in chapters.items}
        current_revision = chapters.run.revision

        for chapter_number, changes in (
            (
                12,
                {"closing_state": "沈璃已把本人署名的复制件张贴公开。"},
            ),
            (
                13,
                {"opening_state": "沈璃仍准备公开四项内容。"},
            ),
        ):
            item = by_number[chapter_number]
            assert item.result is not None
            changed_result = item.result.model_copy(
                update={
                    "candidate": item.result.candidate.model_copy(
                        update=changes
                    )
                }
            )
            changed_run, _ = self.workspace.update_chapter_candidate(
                self.novel_id,
                ready.run_id,
                "blueprint-user",
                expected_revision=current_revision,
                compilation_revision=1,
                chapter_number=chapter_number,
                result=changed_result,
                edit_summary="inject irreversible event state regression",
            )
            current_revision = changed_run.revision

        report = self.service.validate_full_book_blueprint(
            self.novel_id,
            ready.run_id,
            "blueprint-user",
        )
        self.assertIn(
            ("irreversible_publication_state_reversal", "chapters.13"),
            {(issue.code, issue.path) for issue in report.issues},
        )
        self.assertFalse(report.acceptance_allowed)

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
        self.assertEqual(
            updated_arc.item.result.metadata["blueprint_revision_origin"],
            "author_edit",
        )
        self.assertTrue(updated_arc.item.result.metadata["blueprint_author_edited"])
        self.assertFalse(updated_arc.item.result.metadata["blueprint_model_revised"])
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

        model_revised_arc = self.service.update_arc_candidate(
            self.novel_id,
            ready.run_id,
            compilation_revision=1,
            volume_number=1,
            arc_number=1,
            request=BlueprintArcCandidateUpdateRequest(
                user_id="blueprint-user",
                expected_revision=updated_arc.run.revision,
                candidate=updated_arc.item.result.candidate.model_copy(
                    update={"title": "模型修订后的第一故事弧"}
                ),
                edit_summary="验证 Arc 模型候选修订来源记录",
                revision_origin="model_revision",
            ),
        )
        self.assertEqual(model_revised_arc.item.candidate_revision, 3)
        self.assertEqual(
            model_revised_arc.item.result.metadata["blueprint_revision_origin"],
            "model_revision",
        )
        self.assertFalse(
            model_revised_arc.item.result.metadata["blueprint_author_edited"]
        )
        self.assertTrue(
            model_revised_arc.item.result.metadata["blueprint_model_revised"]
        )

        restored_arc = self.service.restore_arc_candidate_revision(
            self.novel_id,
            ready.run_id,
            compilation_revision=1,
            volume_number=1,
            arc_number=1,
            candidate_revision=1,
            request=BlueprintCandidateRestoreRequest(
                user_id="blueprint-user",
                expected_revision=model_revised_arc.run.revision,
                edit_summary="恢复模型首版",
            ),
        )
        self.assertEqual(restored_arc.item.candidate_revision, 4)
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
            [4, 3, 2, 1],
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
        self.assertEqual(chapter_r2.arc_candidate_revision, 4)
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
        self.assertEqual(
            updated_chapter.item.result.metadata["blueprint_revision_origin"],
            "author_edit",
        )
        self.assertTrue(
            updated_chapter.item.result.metadata["blueprint_author_edited"]
        )
        model_revised_chapter = self.service.update_chapter_candidate(
            self.novel_id,
            ready.run_id,
            compilation_revision=1,
            chapter_number=1,
            request=BlueprintChapterCandidateUpdateRequest(
                user_id="blueprint-user",
                expected_revision=updated_chapter.run.revision,
                candidate=updated_chapter.item.result.candidate.model_copy(
                    update={"title": "模型修订后的第一章"}
                ),
                edit_summary="验证模型候选修订来源记录",
                revision_origin="model_revision",
            ),
        )
        self.assertEqual(model_revised_chapter.item.candidate_revision, 4)
        self.assertEqual(
            model_revised_chapter.item.result.metadata["blueprint_revision_origin"],
            "model_revision",
        )
        self.assertFalse(
            model_revised_chapter.item.result.metadata["blueprint_author_edited"]
        )
        self.assertTrue(
            model_revised_chapter.item.result.metadata["blueprint_model_revised"]
        )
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
                expected_revision=model_revised_chapter.run.revision,
                edit_summary="恢复章节首版",
            ),
        )
        self.assertEqual(restored_chapter.item.candidate_revision, 5)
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
            [5, 4, 3, 2, 1],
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

    async def test_candidate_update_rejects_ungrounded_story_bible_relationship(
        self,
    ) -> None:
        ready = await self.ready_run()
        story_bible = ready.story_bible_result.candidate
        character = story_bible.characters[0].model_copy(
            update={"relationships": [{"description": "林昭"}]}
        )
        broken = story_bible.model_copy(update={"characters": [character]})

        with self.assertRaisesRegex(
            BlueprintCandidateValidationError,
            "character relationship references an ungrounded character",
        ):
            self.service.update_candidate(
                self.novel_id,
                ready.run_id,
                BlueprintCandidateUpdateRequest(
                    user_id="blueprint-user",
                    expected_revision=ready.revision,
                    story_bible=broken,
                ),
            )
        unchanged = self.service.get(
            self.novel_id,
            ready.run_id,
            "blueprint-user",
        )
        self.assertEqual(unchanged.revision, ready.revision)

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

    async def test_accept_preflight_blocks_ungrounded_legacy_novel_plan(self):
        project = self.novels.get_project(self.novel_id)
        self.novels.update_book_brief(
            self.novel_id,
            BookBriefUpdate(
                expected_project_revision=project.revision,
                constraints=["核心谜底必须由可核对物证与证词共同支持。"],
            ),
        )
        ready = await self.ready_run()
        unsafe_plan = ready.novel_plan_result.model_copy(
            update={
                "candidate": ready.novel_plan_result.candidate.model_copy(
                    update={
                        "core_conflict": "录音设备和声纹比对确认铜铃暗号的日期关联。"
                    }
                )
            }
        )
        legacy = self.workspace.update_candidate(
            self.novel_id,
            ready.run_id,
            "blueprint-user",
            expected_revision=ready.revision,
            story_bible_result=ready.story_bible_result,
            novel_plan_result=unsafe_plan,
            coverage=ready.coverage,
            updated_targets=["novel_plan"],
            changed_paths=["novel_plan.core_conflict"],
            edit_summary="simulate a previously stored candidate",
        )

        with self.assertRaisesRegex(
            BlueprintCandidateValidationError,
            "Novel Plan candidate violates Brief grounding.*录音设备",
        ):
            self.service.accept(
                self.novel_id,
                ready.run_id,
                BlueprintAcceptRequest(
                    user_id="blueprint-user",
                    expected_revision=legacy.revision,
                    confirm_unresolved_requirements=True,
                ),
            )

        self.assertEqual(self.story_service.accept_calls, [])
        self.assertEqual(self.planner_service.accept_calls, [])
        self.assertEqual(
            self.novels.get_story_bible(self.novel_id).revision,
            ready.source_revisions.story_bible_revision,
        )

    async def test_story_bible_can_define_a_hidden_culprit_for_the_novel_plan(self):
        project = self.novels.get_project(self.novel_id)
        self.novels.update_book_brief(
            self.novel_id,
            BookBriefUpdate(
                expected_project_revision=project.revision,
                constraints=[
                    "核心谜底必须由可核对物证与证词共同支持。",
                    "未被正文证据支持的角色不得被叙述者直接判定有罪。",
                ],
            ),
        )
        ready = await self.ready_run()
        story = ready.story_bible_result.candidate
        guilty_character = StoryBibleCharacterCandidate(
            canonical_name="港口官员",
            role="次要角色",
            secret="曾参与城主印调换事件。",
        )
        legacy = self.workspace.update_candidate(
            self.novel_id,
            ready.run_id,
            "blueprint-user",
            expected_revision=ready.revision,
            story_bible_result=ready.story_bible_result.model_copy(
                update={
                    "candidate": story.model_copy(
                        update={
                            "characters": [*story.characters, guilty_character]
                        }
                    )
                }
            ),
            novel_plan_result=ready.novel_plan_result,
            coverage=ready.coverage,
            updated_targets=["story_bible"],
            changed_paths=["story_bible.characters[1].secret"],
            edit_summary="define a hidden culprit as candidate story truth",
        )
        accepted = self.service.accept(
            self.novel_id,
            ready.run_id,
            BlueprintAcceptRequest(
                user_id="blueprint-user",
                expected_revision=legacy.revision,
                confirm_unresolved_requirements=True,
            ),
        )

        self.assertEqual(accepted.status, "accepted")
        self.assertEqual(len(self.story_service.accept_calls), 1)
        self.assertEqual(len(self.planner_service.accept_calls), 1)
        self.assertIn(
            "参与城主印调换事件",
            self.novels.get_story_bible(self.novel_id).characters[1]["secret"],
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
        with self.assertRaisesRegex(
            BlueprintCandidateValidationError,
            "cannot be matched",
        ):
            await service.resume(
                self.novel_id,
                created.run_id,
                BlueprintRunControlRequest(
                    user_id="blueprint-user",
                    expected_revision=with_bible.revision,
                ),
            )
        partial = service.get(
            self.novel_id,
            created.run_id,
            "blueprint-user",
        )
        self.assertEqual(
            partial.status,
            "pending_novel_plan",
        )
        self.assertFalse(partial.authoritative_persisted)
        self.assertEqual(
            self.novels.get_novel_plan(self.novel_id).revision,
            with_bible.source_revisions.novel_plan_revision,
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

    async def test_rejected_stage_candidate_is_kept_in_append_only_event(self):
        project = self.novels.get_project(self.novel_id)
        self.novels.update_book_brief(
            self.novel_id,
            BookBriefUpdate(
                expected_project_revision=project.revision,
                constraints=["核心谜底必须由可核对物证与证词共同支持。"],
            ),
        )
        service = BlueprintRunService(
            storage=self.workspace,
            novel_service=self.novels,
            story_bible_service=InvalidStoryBibleCandidateService(self.novels),
            planner_service=self.planner_service,
        )
        created = service.create(self.novel_id, self.request()).run

        with self.assertRaisesRegex(
            BlueprintCandidateValidationError,
            "Brief-ungrounded evidence term: 录音设备",
        ):
            await service.resume(
                self.novel_id,
                created.run_id,
                BlueprintRunControlRequest(
                    user_id="blueprint-user",
                    expected_revision=created.revision,
                ),
            )

        failed = service.get(
            self.novel_id,
            created.run_id,
            "blueprint-user",
        )
        event = failed.events[-1]
        self.assertEqual(event.event_type, "blueprint_stage_failed")
        self.assertEqual(event.payload["error_type"], "BlueprintCandidateValidationError")
        self.assertIn("rejected_candidate_sha256", event.payload)
        self.assertEqual(
            event.payload["rejected_candidate"]["world"]["technology_or_magic"],
            ["录音设备"],
        )
        self.assertFalse(failed.authoritative_persisted)

    async def test_multiple_rejected_generation_candidates_are_hashed_and_kept(self):
        rejected_candidates = [
            {"world": {"name": "潮汐城"}, "characters": []},
            {"world": {"name": "旧港"}, "characters": []},
        ]

        class FailedGenerationService:
            async def generate(self, novel_id, request):
                raise StoryBibleOutputError(
                    "all structured candidates failed",
                    rejected_candidates=rejected_candidates,
                )

        service = BlueprintRunService(
            storage=self.workspace,
            novel_service=self.novels,
            story_bible_service=FailedGenerationService(),
            planner_service=self.planner_service,
        )
        created = service.create(self.novel_id, self.request()).run

        with self.assertRaisesRegex(
            StoryBibleOutputError,
            "all structured candidates failed",
        ):
            await service.resume(
                self.novel_id,
                created.run_id,
                BlueprintRunControlRequest(
                    user_id="blueprint-user",
                    expected_revision=created.revision,
                ),
            )

        failed = service.get(
            self.novel_id,
            created.run_id,
            "blueprint-user",
        )
        event = failed.events[-1]
        stored = event.payload["rejected_candidates"]
        self.assertEqual(len(stored), 2)
        for index, candidate_record in enumerate(stored):
            canonical = json.dumps(
                rejected_candidates[index],
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
            expected_digest = hashlib.sha256(
                canonical.encode("utf-8")
            ).hexdigest()
            self.assertEqual(candidate_record["ordinal"], index + 1)
            self.assertEqual(candidate_record["candidate"], rejected_candidates[index])
            self.assertEqual(candidate_record["sha256"], expected_digest)
        self.assertEqual(
            event.payload["rejected_candidate"],
            rejected_candidates[-1],
        )
        self.assertEqual(
            event.payload["rejected_candidate_sha256"],
            stored[-1]["sha256"],
        )
        self.assertFalse(failed.authoritative_persisted)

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
            diff_response = (
                await blueprint_api.diff_blueprint_candidate_revisions(
                    self.novel_id,
                    created.run_id,
                    user_id="blueprint-user",
                    from_candidate_revision=2,
                    to_candidate_revision=3,
                    max_changes=500,
                )
            )
            self.assertTrue(diff_response.data.impact.novel_plan_changed)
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
