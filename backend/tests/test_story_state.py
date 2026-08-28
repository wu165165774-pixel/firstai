from __future__ import annotations

import asyncio
import hashlib
import json
import sqlite3
import unittest
import uuid

from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI

from app.api.v1 import story_state as story_state_api
from app.blueprints.schemas import BlueprintGlobalStoryDirectorPlan
from app.manuscripts.storage import ManuscriptStorage
from app.novels.schemas import (
    ChapterPlanCreate,
    NovelEntityCreate,
    NovelPlanUpdate,
    NovelProjectCreate,
    StoryArcCreate,
)
from app.novels.service import NovelProjectService
from app.novels.storage import NovelProjectStorage
from app.schema_migrations.contracts import AUTHORITIES_BY_KEY
from app.schema_migrations.service import SchemaMigrationService
from app.schema_version import CURRENT_SCHEMA_VERSION
from app.story_state.service import StoryStateService
from app.story_state.storage import (
    StoryStateConflictError,
    StoryStateStorage,
)
from app.workflows.grounding import (
    ChapterWorkflowGroundingConflictError,
    ChapterWorkflowGroundingService,
)
from app.workflows.schemas import ChapterWorkflowRequest


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class StoryStateFixture:
    def setUp(self) -> None:
        temp_root = Path(__file__).resolve().parent / ".tmp"
        temp_root.mkdir(exist_ok=True)
        self.db_path = str(
            temp_root / f"story-state-{uuid.uuid4().hex}.db"
        )
        self.novel_service = NovelProjectService(
            NovelProjectStorage(self.db_path)
        )
        self.project = self.novel_service.create_project(
            NovelProjectCreate(
                user_id="story-state-user",
                title="潮汐状态账本",
                genre="悬疑",
                premise="档案员追查被删除的潮位记录。",
            )
        )
        for entity_id, entity_type, name in (
            ("char_lan", "character", "岚"),
            ("char_mo", "character", "墨"),
            ("loc_tower", "location", "北塔"),
            ("loc_cave", "location", "潮洞"),
        ):
            self.novel_service.create_entity(
                self.project.novel_id,
                NovelEntityCreate(
                    entity_id=entity_id,
                    entity_type=entity_type,
                    canonical_name=name,
                ),
            )
        current = self.novel_service.get_novel_plan(self.project.novel_id)
        self.plan = self.novel_service.update_novel_plan(
            self.project.novel_id,
            NovelPlanUpdate(
                expected_revision=current.revision,
                story_premise="档案员追查被删除的潮位记录。",
                core_conflict="亲历事实与港务档案冲突。",
                volume_plans=[
                    {"volume_number": 1, "title": "失落潮位"}
                ],
            ),
        )
        self.arc = self.novel_service.create_story_arc(
            self.project.novel_id,
            StoryArcCreate(
                volume_number=1,
                arc_number=1,
                title="空白潮汐",
                objective="找到第一份删除证据。",
            ),
        )
        self.chapter_plans = {
            number: self.novel_service.create_chapter_plan(
                self.project.novel_id,
                ChapterPlanCreate(
                    arc_id=self.arc.arc_id,
                    chapter_number=number,
                    title=f"第 {number} 章",
                    objective="验证潮位记录。",
                    summary="岚找到一条新的证据。",
                    pov_character_id="char_lan",
                    pov_character_name="岚",
                    opening_state="线索尚未确认。",
                    closing_state="事实发生变化。",
                    conflict="纸本与数据库冲突。",
                    reveal="记录被人为修改。",
                    hook="新证据指向封锁区。",
                    scene_beats=[
                        {
                            "beat_id": f"beat-{number}",
                            "order": 1,
                            "title": "核对记录",
                            "summary": "岚核对纸本记录。",
                            "purpose": "推动调查。",
                        }
                    ],
                    target_word_count=1200,
                ),
            )
            for number in (1, 2, 3)
        }
        self.manuscript_storage = ManuscriptStorage(self.db_path)
        self.story_storage = StoryStateStorage(self.db_path)
        self.service = StoryStateService(
            self.story_storage,
            self.manuscript_storage,
        )
        self.old_api_service = story_state_api.service
        story_state_api.service = self.service

    def tearDown(self) -> None:
        story_state_api.service = self.old_api_service
        for suffix in ("", "-wal", "-shm"):
            Path(f"{self.db_path}{suffix}").unlink(missing_ok=True)

    def _put_revision(
        self,
        chapter_number: int,
        revision: int,
        content: str,
        facts: list[dict],
        *,
        accepted: bool,
        proposal: dict | None = None,
    ) -> str:
        manuscript_chapter_id = f"manuscript-{chapter_number}"
        now = _now()
        plan = self.chapter_plans[chapter_number]
        with closing(sqlite3.connect(self.db_path)) as conn:
            existing = conn.execute(
                """
                SELECT 1 FROM manuscript_chapters
                WHERE manuscript_chapter_id = ?
                """,
                (manuscript_chapter_id,),
            ).fetchone()
            if existing is None:
                conn.execute(
                    """
                    INSERT INTO manuscript_chapters (
                        manuscript_chapter_id, novel_id, chapter_number,
                        chapter_plan_id, revision, latest_revision,
                        accepted_revision, accepted_at, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, 1, ?, ?, ?, ?, ?)
                    """,
                    (
                        manuscript_chapter_id,
                        self.project.novel_id,
                        chapter_number,
                        plan.chapter_plan_id,
                        revision,
                        revision if accepted else None,
                        now if accepted else None,
                        now,
                        now,
                    ),
                )
            else:
                if accepted:
                    conn.execute(
                        """
                        UPDATE manuscript_chapters
                        SET latest_revision = ?, accepted_revision = ?,
                            accepted_at = ?, updated_at = ?
                        WHERE manuscript_chapter_id = ?
                        """,
                        (
                            revision,
                            revision,
                            now,
                            now,
                            manuscript_chapter_id,
                        ),
                    )
                else:
                    conn.execute(
                        """
                        UPDATE manuscript_chapters
                        SET latest_revision = ?, updated_at = ?
                        WHERE manuscript_chapter_id = ?
                        """,
                        (revision, now, manuscript_chapter_id),
                    )
            conn.execute(
                """
                INSERT INTO manuscript_revisions (
                    manuscript_chapter_id, novel_id, revision,
                    content, content_hash, source_workflow_run_id,
                    source_workflow_version_id, source_stage,
                    source_round_index, review_status,
                    quality_scores_json, review_summary,
                    source_project_revision, source_story_bible_revision,
                    source_novel_plan_revision, source_story_arc_id,
                    source_story_arc_revision, source_chapter_plan_id,
                    source_chapter_plan_revision, candidate_facts_json,
                    story_state_proposal_json,
                    created_at
                ) VALUES (
                    ?, ?, ?, ?, ?, ?, ?, 'rewrite', 1, 'approved',
                    '{}', '审核通过', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
                )
                """,
                (
                    manuscript_chapter_id,
                    self.project.novel_id,
                    revision,
                    content,
                    hashlib.sha256(content.encode("utf-8")).hexdigest(),
                    f"workflow-{chapter_number}-{revision}",
                    f"version-{chapter_number}-{revision}",
                    self.project.revision,
                    self.novel_service.get_story_bible(
                        self.project.novel_id
                    ).revision,
                    self.plan.revision,
                    self.arc.arc_id,
                    self.arc.revision,
                    plan.chapter_plan_id,
                    plan.revision,
                    json.dumps(facts, ensure_ascii=False),
                    (
                        json.dumps(proposal, ensure_ascii=False)
                        if proposal is not None
                        else None
                    ),
                    now,
                ),
            )
            conn.commit()
        return manuscript_chapter_id

    @staticmethod
    def _location_fact(location_id: str, evidence: str) -> dict:
        return {
            "fact_id": f"location-{location_id}",
            "fact_type": "location",
            "subject_entity_id": "char_lan",
            "predicate": "位于",
            "object_entity_id": location_id,
            "evidence": evidence,
            "knowledge_scope": "WORLD_TRUTH",
        }

    @staticmethod
    def _event_fact(fact_id: str, evidence: str) -> dict:
        return {
            "fact_id": fact_id,
            "fact_type": "event",
            "subject_entity_id": "char_lan",
            "predicate": "发现",
            "value": "潮位记录被删除",
            "evidence": evidence,
            "knowledge_scope": "WORLD_TRUTH",
        }


class StoryStateStorageTests(StoryStateFixture, unittest.TestCase):
    def test_grounding_reads_only_valid_prior_snapshot_and_blocks_pending(
        self,
    ) -> None:
        chapter_id = self._put_revision(
            1,
            1,
            "岚走进北塔。",
            [self._location_fact("loc_tower", "岚走进北塔")],
            accepted=True,
        )
        self.service.project_accepted_facts(
            self.project.novel_id,
            chapter_id,
            1,
        )
        grounding = ChapterWorkflowGroundingService(
            self.novel_service,
            self.manuscript_storage,
            self.story_storage,
        )
        request = ChapterWorkflowRequest(
            user_id=self.project.user_id,
            novel_id=self.project.novel_id,
            instruction="写第二章。",
            chapter_plan_id=self.chapter_plans[2].chapter_plan_id,
            chapter_plan_revision=self.chapter_plans[2].revision,
            use_memory=False,
            auto_rewrite=False,
        )
        grounded = grounding.resolve(request)
        payload = json.loads(
            grounded.message[grounded.message.index("{") :]
        )
        self.assertEqual(payload["novel_state"]["through_chapter"], 1)
        self.assertEqual(
            payload["novel_state"]["world_states"][
                "location:char_lan:current_location"
            ]["value"],
            "loc_tower",
        )
        self.assertEqual(
            grounded.metadata["story_state_mode"],
            "validated_accepted_only",
        )

        self._put_revision(
            1,
            2,
            "岚进入潮洞。",
            [self._location_fact("loc_cave", "岚进入潮洞")],
            accepted=False,
        )
        self.manuscript_storage.accept_revision(
            self.project.novel_id,
            chapter_id,
            2,
            expected_manuscript_revision=1,
        )
        with self.assertRaisesRegex(
            ChapterWorkflowGroundingConflictError,
            "not ready",
        ):
            grounding.resolve(request)

    def test_version_one_novel_database_migrates_to_story_state_v2(self) -> None:
        migration = SchemaMigrationService()
        authority = AUTHORITIES_BY_KEY["novels"]
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute(
                f"""
                CREATE TABLE {migration.LEDGER_TABLE} (
                    authority TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    name TEXT NOT NULL,
                    checksum TEXT NOT NULL,
                    applied_at TEXT NOT NULL,
                    application_version TEXT NOT NULL,
                    PRIMARY KEY(authority, version)
                )
                """
            )
            conn.execute(
                f"INSERT INTO {migration.LEDGER_TABLE} "
                "(authority, version, name, checksum, applied_at, "
                "application_version) VALUES (?, 1, ?, ?, ?, ?)",
                (
                    authority.key,
                    migration.MIGRATION_NAMES[1],
                    migration._checksum(authority.key, 1),
                    "2026-08-24T00:00:00+00:00",
                    "1.0.0",
                ),
            )
            conn.execute("DROP TABLE manuscript_story_state_projections")
            conn.execute("DROP TABLE story_state_plans")
            conn.execute("DROP TABLE novel_state_snapshots")
            conn.execute("DROP TABLE chapter_state_deltas")
            conn.execute("PRAGMA user_version = 1")
            conn.commit()

        before = migration._authority_status(
            authority,
            Path(self.db_path),
        )
        self.assertEqual(before.state, "upgrade_required")
        self.assertTrue(
            migration._upgrade_authority(authority, Path(self.db_path))
        )
        after = migration._authority_status(
            authority,
            Path(self.db_path),
        )
        self.assertEqual(after.state, "current")
        self.assertEqual(after.current_version, CURRENT_SCHEMA_VERSION)
        with closing(sqlite3.connect(self.db_path)) as conn:
            columns = {
                row[1]
                for row in conn.execute(
                    "PRAGMA table_info(manuscript_revisions)"
                )
            }
        self.assertIn("story_state_proposal_json", columns)

    def test_api_contract_exposes_projection_ledger_and_snapshot(self) -> None:
        app = FastAPI()
        app.include_router(story_state_api.router, prefix="/api/v1")
        paths = app.openapi()["paths"]
        base = f"/api/v1/novels/{{novel_id}}/story-state"
        self.assertIn(f"{base}/snapshot", paths)
        self.assertIn(f"{base}/plan", paths)
        self.assertIn(f"{base}/obligations", paths)
        self.assertIn(f"{base}/deltas", paths)
        self.assertIn(f"{base}/projections", paths)
        projection_path = (
            f"{base}/manuscript-chapters/"
            "{manuscript_chapter_id}/revisions/{revision}/project"
        )
        self.assertIn(projection_path, paths)
        self.assertIn("post", paths[projection_path])

        chapter_id = self._put_revision(
            1,
            1,
            "岚走进北塔。",
            [self._location_fact("loc_tower", "岚走进北塔")],
            accepted=True,
        )
        projected = asyncio.run(
            story_state_api.project_accepted_manuscript_story_state(
                self.project.novel_id,
                chapter_id,
                1,
            )
        )
        snapshot = asyncio.run(
            story_state_api.get_current_story_state_snapshot(
                self.project.novel_id
            )
        )
        deltas = asyncio.run(
            story_state_api.list_story_state_deltas(
                self.project.novel_id,
                limit=500,
            )
        )
        self.assertEqual(projected.data.snapshot.through_chapter, 1)
        self.assertEqual(snapshot.data.applied_delta_ids, [
            projected.data.delta.delta.delta_id
        ])
        self.assertEqual(len(deltas.data), 1)

    def test_persists_accepted_director_registries_and_reports_deadlines(
        self,
    ) -> None:
        director = BlueprintGlobalStoryDirectorPlan(
            source_candidate_revision=3,
            mainline_goal="查明潮位记录为何被删除。",
            core_conflict="亲历事实与官方档案冲突。",
            central_question="谁在改写港口历史？",
            climax_chapter_start=9,
            climax_chapter_end=10,
            character_arc_milestones=[
                {
                    "character_id": "char_lan",
                    "character_name": "岚",
                    "desire": "证明自己的记忆真实",
                    "need": "接受记忆也可能被操控",
                    "midpoint_chapter": 5,
                    "end_state": "用证据承担真相",
                    "resolution_chapter_start": 8,
                    "resolution_chapter_end": 9,
                }
            ],
            narrative_questions=[
                {
                    "question_id": "Q-DELETION",
                    "question": "谁删除了潮位记录？",
                    "open_chapter": 1,
                    "progress_chapters": [4],
                    "expected_resolution_chapter_start": 7,
                    "expected_resolution_chapter_end": 8,
                    "importance": 0.95,
                }
            ],
            foreshadow_windows=[
                {
                    "foreshadow_id": "FS-BELL",
                    "intended_payoff": "铜铃属于历史篡改装置。",
                    "setup_chapter_start": 1,
                    "setup_chapter_end": 2,
                    "reinforce_chapters": [4],
                    "payoff_chapter_start": 5,
                    "payoff_chapter_end": 6,
                }
            ],
            stage_directives=[
                {
                    "story_stage": "setup",
                    "target_chapter_start": 1,
                    "target_chapter_end": 10,
                    "mainline_objective": "完成主线调查。",
                    "core_conflict_pressure": "档案系统持续阻挠。",
                    "emotional_target": "从怀疑走向承担。",
                    "rhythm_sequence": ["build", "tension"],
                }
            ],
        )
        first = self.service.persist_blueprint_plan(
            self.project.novel_id,
            run_id="blueprint-run-1",
            compilation_revision=1,
            director=director,
        )
        repeated = self.service.persist_blueprint_plan(
            self.project.novel_id,
            run_id="blueprint-run-1",
            compilation_revision=1,
            director=director,
        )
        self.assertEqual(first.plan_id, repeated.plan_id)
        self.assertEqual(first.plan.plan_revision, 1)
        self.assertEqual(
            first.plan.threads[1].entity_ids,
            ["char_lan"],
        )

        report = self.service.obligation_report(
            self.project.novel_id,
            as_of_chapter=5,
        )
        by_type = {issue.issue_type for issue in report.issues}
        self.assertIn("foreshadow_payoff_due", by_type)
        self.assertIn("question_open_overdue", by_type)
        self.assertIn("thread_introduction_overdue", by_type)
        self.assertEqual(report.due_count, 1)
        self.assertGreaterEqual(report.overdue_count, 2)

    def test_validates_and_projects_rich_review_state_proposal(self) -> None:
        director = BlueprintGlobalStoryDirectorPlan(
            source_candidate_revision=1,
            mainline_goal="查明潮位记录为何被删除。",
            core_conflict="岚与墨对证据的判断冲突。",
            central_question="谁在改写港口历史？",
            climax_chapter_start=9,
            climax_chapter_end=10,
            character_arc_milestones=[],
            narrative_questions=[
                {
                    "question_id": "Q-DELETION",
                    "question": "谁删除了潮位记录？",
                    "open_chapter": 1,
                    "progress_chapters": [4],
                    "expected_resolution_chapter_start": 7,
                    "expected_resolution_chapter_end": 8,
                    "importance": 0.95,
                }
            ],
            foreshadow_windows=[
                {
                    "foreshadow_id": "FS-BELL",
                    "intended_payoff": "铜铃属于历史篡改装置。",
                    "setup_chapter_start": 1,
                    "setup_chapter_end": 2,
                    "reinforce_chapters": [4],
                    "payoff_chapter_start": 5,
                    "payoff_chapter_end": 6,
                }
            ],
            stage_directives=[
                {
                    "story_stage": "setup",
                    "target_chapter_start": 1,
                    "target_chapter_end": 10,
                    "mainline_objective": "完成主线调查。",
                    "core_conflict_pressure": "档案系统持续阻挠。",
                    "emotional_target": "从怀疑走向承担。",
                    "rhythm_sequence": ["build", "tension"],
                }
            ],
        )
        self.service.persist_blueprint_plan(
            self.project.novel_id,
            run_id="blueprint-rich-state",
            compilation_revision=1,
            director=director,
        )
        excerpt = "岚握紧铜铃，不再相信墨的解释。"
        evidence = {
            "excerpt": excerpt,
            "reason": "人物的动作和判断在正文中明确改变。",
            "confidence": 0.95,
        }
        proposal = {
            "character_changes": [
                {
                    "character_entity_id": "char_lan",
                    "changes": [
                        {
                            "field": "emotion",
                            "after": "警惕且愤怒",
                            "perspective": "CHARACTER_BELIEF",
                            "knowledge_holder_entity_id": "char_lan",
                            "evidence": evidence,
                        }
                    ],
                }
            ],
            "relationship_changes": [
                {
                    "from_character_entity_id": "char_lan",
                    "to_character_entity_id": "char_mo",
                    "metric_changes": [
                        {
                            "metric": "trust",
                            "after": 0.3,
                            "evidence": evidence,
                        }
                    ],
                    "hidden_intention_after": "继续试探墨",
                    "evidence": evidence,
                }
            ],
            "foreshadow_changes": [
                {
                    "foreshadow_id": "FS-BELL",
                    "after": "seeded",
                    "evidence": evidence,
                }
            ],
            "question_changes": [
                {
                    "question_id": "Q-DELETION",
                    "after": "open",
                    "evidence": evidence,
                }
            ],
            "thread_changes": [
                {
                    "thread_id": "THREAD-MAINLINE",
                    "after": "introduced",
                    "progress_summary": "岚开始调查被删除的潮位记录。",
                    "evidence": evidence,
                }
            ],
        }
        chapter_id = self._put_revision(
            1,
            1,
            excerpt,
            [],
            accepted=False,
            proposal=proposal,
        )
        accepted = self.manuscript_storage.accept_revision(
            self.project.novel_id,
            chapter_id,
            1,
            expected_manuscript_revision=1,
        )
        self.assertTrue(accepted.changed)
        jobs = self.story_storage.list_projection_jobs(
            self.project.novel_id
        )
        self.assertEqual(len(jobs), 1)

        completed = self.service.process_revision_job(
            self.project.novel_id,
            chapter_id,
            1,
        )
        self.assertEqual(completed.status, "completed")
        snapshot = self.service.get_current_snapshot(self.project.novel_id)
        self.assertEqual(
            snapshot.character_states["char_lan"]["emotion"]["value"],
            "警惕且愤怒",
        )
        self.assertAlmostEqual(
            snapshot.relationship_states["char_lan->char_mo"]["metrics"][
                "trust"
            ]["value"],
            0.3,
        )
        self.assertEqual(snapshot.foreshadow_states["FS-BELL"], "seeded")
        self.assertEqual(snapshot.question_states["Q-DELETION"], "open")
        self.assertEqual(
            snapshot.thread_states["THREAD-MAINLINE"],
            "introduced",
        )
        self.assertEqual(
            snapshot.character_states["char_lan"]["emotion"]["evidence"][
                "excerpt"
            ],
            excerpt,
        )

    def test_schema_contains_ledger_and_immutable_snapshots(self) -> None:
        with closing(sqlite3.connect(self.db_path)) as conn:
            tables = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            indexes = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='index'"
                )
            }
        self.assertIn("chapter_state_deltas", tables)
        self.assertIn("novel_state_snapshots", tables)
        self.assertIn("manuscript_story_state_projections", tables)
        self.assertIn("story_state_plans", tables)
        self.assertIn("idx_story_state_delta_replay", indexes)
        self.assertIn("idx_story_snapshot_current", indexes)
        self.assertIn("idx_story_state_projection_status", indexes)
        self.assertIn("idx_story_state_plan_current", indexes)

    def test_acceptance_enqueues_recoverable_story_state_projection(self) -> None:
        chapter_id = self._put_revision(
            1,
            1,
            "岚走进北塔。",
            [self._location_fact("loc_tower", "岚走进北塔")],
            accepted=False,
        )
        accepted = self.manuscript_storage.accept_revision(
            self.project.novel_id,
            chapter_id,
            1,
            expected_manuscript_revision=1,
        )
        self.assertTrue(accepted.changed)
        pending = self.story_storage.list_projection_jobs(
            self.project.novel_id
        )
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0].status, "pending")
        self.assertEqual(pending[0].attempts, 0)

        completed = self.service.process_revision_job(
            self.project.novel_id,
            chapter_id,
            1,
        )
        self.assertIsNotNone(completed)
        self.assertEqual(completed.status, "completed")
        self.assertEqual(completed.attempts, 1)
        self.assertIsNotNone(completed.delta_id)
        self.assertEqual(completed.snapshot_revision, 1)
        self.assertEqual(self.service.recover_incomplete(), 0)

    def test_failed_replacement_cannot_leave_old_snapshot_authoritative(
        self,
    ) -> None:
        chapter_id = self._put_revision(
            1,
            1,
            "岚走进北塔。",
            [self._location_fact("loc_tower", "岚走进北塔")],
            accepted=True,
        )
        self.service.project_accepted_facts(
            self.project.novel_id,
            chapter_id,
            1,
        )
        self._put_revision(
            1,
            2,
            "岚进入潮洞。",
            [self._location_fact("loc_cave", "正文没有这段证据")],
            accepted=False,
        )
        accepted = self.manuscript_storage.accept_revision(
            self.project.novel_id,
            chapter_id,
            2,
            expected_manuscript_revision=1,
        )
        self.assertTrue(accepted.changed)
        failed = self.service.process_revision_job(
            self.project.novel_id,
            chapter_id,
            2,
        )
        self.assertIsNotNone(failed)
        self.assertEqual(failed.status, "failed")

        snapshot = self.story_storage.get_current_snapshot(
            self.project.novel_id
        )
        self.assertEqual(snapshot.through_chapter, 0)
        self.assertEqual(snapshot.applied_delta_ids, [])
        deltas = self.story_storage.list_deltas(self.project.novel_id)
        self.assertEqual(deltas[0].status, "retracted")

    def test_projects_only_accepted_exact_evidence_and_is_idempotent(self) -> None:
        content = "岚走进北塔。岚确信潮位记录被删除。"
        facts = [
            self._location_fact("loc_tower", "岚走进北塔"),
            {
                "fact_id": "knowledge-deletion",
                "fact_type": "event",
                "subject_entity_id": "char_lan",
                "predicate": "确认",
                "value": "潮位记录被删除",
                "evidence": "岚确信潮位记录被删除",
                "knowledge_scope": "CHARACTER_KNOWLEDGE",
                "knowledge_holder_entity_id": "char_lan",
            },
        ]
        chapter_id = self._put_revision(
            1, 1, content, facts, accepted=True
        )

        first = self.service.project_accepted_facts(
            self.project.novel_id, chapter_id, 1
        )
        second = self.service.project_accepted_facts(
            self.project.novel_id, chapter_id, 1
        )

        self.assertFalse(first.idempotent)
        self.assertTrue(second.idempotent)
        self.assertEqual(first.snapshot.snapshot_revision, 1)
        self.assertEqual(second.snapshot.snapshot_revision, 1)
        self.assertEqual(first.snapshot.through_chapter, 1)
        location = first.snapshot.world_states[
            "location:char_lan:current_location"
        ]
        self.assertEqual(location["value"], "loc_tower")
        self.assertEqual(location["evidence"]["start_offset"], 0)
        knowledge = list(first.snapshot.knowledge_states.values())
        self.assertEqual(len(knowledge), 1)
        self.assertEqual(knowledge[0]["status"], "known")
        self.assertEqual(
            knowledge[0]["knowledge_holder_entity_id"], "char_lan"
        )
        self.assertEqual(len(self.story_storage.list_deltas(
            self.project.novel_id
        )), 1)

    def test_rejects_unaccepted_revision_and_unsupported_evidence(self) -> None:
        chapter_id = self._put_revision(
            1,
            1,
            "岚走进北塔。",
            [self._location_fact("loc_tower", "岚走进北塔")],
            accepted=False,
        )
        with self.assertRaisesRegex(
            StoryStateConflictError, "current accepted"
        ):
            self.service.project_accepted_facts(
                self.project.novel_id, chapter_id, 1
            )

        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute(
                """
                UPDATE manuscript_chapters
                SET accepted_revision = 1, accepted_at = ?
                WHERE manuscript_chapter_id = ?
                """,
                (_now(), chapter_id),
            )
            conn.execute(
                """
                UPDATE manuscript_revisions
                SET candidate_facts_json = ?
                WHERE manuscript_chapter_id = ? AND revision = 1
                """,
                (
                    json.dumps(
                        [self._location_fact(
                            "loc_tower", "正文中不存在的证据"
                        )],
                        ensure_ascii=False,
                    ),
                    chapter_id,
                ),
            )
            conn.commit()
        with self.assertRaisesRegex(
            StoryStateConflictError, "exact excerpt"
        ):
            self.service.project_accepted_facts(
                self.project.novel_id, chapter_id, 1
            )

        unresolved = self._location_fact("loc_tower", "岚走进北塔")
        unresolved["subject_entity_id"] = "missing-character"
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute(
                """
                UPDATE manuscript_revisions
                SET candidate_facts_json = ?
                WHERE manuscript_chapter_id = ? AND revision = 1
                """,
                (json.dumps([unresolved], ensure_ascii=False), chapter_id),
            )
            conn.commit()
        with self.assertRaisesRegex(
            StoryStateConflictError, "subject entity is unresolved"
        ):
            self.service.project_accepted_facts(
                self.project.novel_id, chapter_id, 1
            )

    def test_replacement_retracts_old_delta_and_revalidates_later_delta(self) -> None:
        chapter_one = self._put_revision(
            1,
            1,
            "岚走进北塔。",
            [self._location_fact("loc_tower", "岚走进北塔")],
            accepted=True,
        )
        chapter_two = self._put_revision(
            2,
            1,
            "岚发现潮位记录被删除。",
            [self._event_fact("event-deletion", "潮位记录被删除")],
            accepted=True,
        )
        self.service.project_accepted_facts(
            self.project.novel_id, chapter_one, 1
        )
        original_second = self.service.project_accepted_facts(
            self.project.novel_id, chapter_two, 1
        )
        self.assertEqual(original_second.snapshot.through_chapter, 2)

        self._put_revision(
            1,
            2,
            "岚没有去北塔，而是进入潮洞。",
            [self._location_fact("loc_cave", "岚没有去北塔，而是进入潮洞")],
            accepted=True,
        )
        replacement = self.service.project_accepted_facts(
            self.project.novel_id, chapter_one, 2
        )
        self.assertEqual(replacement.invalidated_delta_count, 2)
        self.assertEqual(replacement.snapshot.through_chapter, 1)
        self.assertEqual(
            replacement.snapshot.world_states[
                "location:char_lan:current_location"
            ]["value"],
            "loc_cave",
        )
        statuses = {
            (item.delta.chapter_number, item.delta.manuscript_revision): (
                item.status
            )
            for item in self.story_storage.list_deltas(
                self.project.novel_id
            )
        }
        self.assertEqual(statuses[(1, 1)], "retracted")
        self.assertEqual(statuses[(1, 2)], "validated")
        self.assertEqual(statuses[(2, 1)], "needs_revalidation")

        revalidated = self.service.project_accepted_facts(
            self.project.novel_id, chapter_two, 1
        )
        self.assertFalse(revalidated.idempotent)
        self.assertEqual(revalidated.snapshot.through_chapter, 2)
        self.assertEqual(
            revalidated.delta.status,
            "validated",
        )

    def test_pending_earlier_delta_blocks_out_of_order_revalidation(self) -> None:
        chapter_one = self._put_revision(
            1,
            1,
            "岚走进北塔。",
            [self._location_fact("loc_tower", "岚走进北塔")],
            accepted=True,
        )
        chapter_two = self._put_revision(
            2,
            1,
            "岚发现潮位记录被删除。",
            [self._event_fact("event-two", "潮位记录被删除")],
            accepted=True,
        )
        chapter_three = self._put_revision(
            3,
            1,
            "岚确认档案遭人销毁。",
            [self._event_fact("event-three", "档案遭人销毁")],
            accepted=True,
        )
        for number, chapter_id in (
            (1, chapter_one),
            (2, chapter_two),
            (3, chapter_three),
        ):
            self.service.project_accepted_facts(
                self.project.novel_id, chapter_id, 1
            )

        self._put_revision(
            1,
            2,
            "岚进入潮洞。",
            [self._location_fact("loc_cave", "岚进入潮洞")],
            accepted=True,
        )
        self.service.project_accepted_facts(
            self.project.novel_id, chapter_one, 2
        )
        with self.assertRaisesRegex(
            StoryStateConflictError, "earlier ChapterStateDelta"
        ):
            self.service.project_accepted_facts(
                self.project.novel_id, chapter_three, 1
            )


if __name__ == "__main__":
    unittest.main()
