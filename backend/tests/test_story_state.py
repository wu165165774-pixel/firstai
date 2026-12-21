from __future__ import annotations

import asyncio
import hashlib
import json
import sqlite3
from sqlite_test_utils import sqlite_connection
import unittest
import tempfile

from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi import HTTPException
from pydantic import ValidationError

from app.api.v1 import story_state as story_state_api
from app.blueprints.schemas import BlueprintGlobalStoryDirectorPlan
from app.consistency.schemas import ConsistencyFactCandidate
from app.manuscripts.storage import ManuscriptStorage
from app.novels.schemas import (
    ChapterPlanCreate,
    NovelEntityCreate,
    NovelPlanUpdate,
    NovelProjectCreate,
    StoryArcCreate,
    StoryArcUpdate,
)
from app.novels.service import NovelProjectService
from app.novels.storage import NovelProjectStorage
from app.schema_migrations.contracts import AUTHORITIES_BY_KEY
from app.schema_migrations.service import SchemaMigrationService
from app.schema_version import CURRENT_SCHEMA_VERSION
from app.story_state.service import StoryStateService
from app.story_state.service import late_book_foreshadow_policy
from app.story_state.schemas import (
    ChapterStateDeltaProposal,
    NovelStateSnapshot,
    StoryStateContinuationRequest,
    StoryStatePlan,
    StoryStateSource,
)
from app.story_state.storage import (
    StoryStateConflictError,
    StoryStateStorage,
)
from app.workflows.grounding import (
    ChapterWorkflowGroundingConflictError,
    ChapterWorkflowGroundingService,
)
from app.workflows.chapter_workflow import ChapterWorkflow
from app.workflows.continuity_sources import resolution_excerpts
from app.workflows.schemas import ChapterWorkflowRequest


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class StoryStateFixture:
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory(prefix="story-state-")
        self.addCleanup(directory.cleanup)
        self.db_path = str(Path(directory.name) / "story-state.db")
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
    def test_named_relationship_projects_the_original_registered_object_without_rewriting_source(self):
        text = "岚和墨是同事。"
        fact = dict(fact_id="f", fact_type="relationship", subject_entity_id="char_lan",
                    object_name="墨", predicate="同事", evidence=text)
        cid = self._put_revision(1, 1, text, [fact], accepted=True)
        first = self.service.project_accepted_facts(self.project.novel_id, cid, 1)
        second = self.service.project_accepted_facts(self.project.novel_id, cid, 1)
        self.assertTrue(second.idempotent)
        self.assertEqual(first.delta.delta_digest, second.delta.delta_digest)
        change, = first.delta.delta.world_changes
        self.assertEqual(change.after, "char_mo")
        self.assertEqual(change.key, "relationship:同事:char_mo")
        self.assertEqual(change.evidence.excerpt, text)
        saved, = self.manuscript_storage.get_revision(self.project.novel_id, cid, 1).candidate_facts
        self.assertIsNone(saved.object_entity_id)
        self.assertEqual(saved.object_name, "墨")

    def test_named_relationship_never_guesses_a_historical_object_or_repairs_a_supplied_id(self):
        text = "岚和墨是同事。"
        fact = dict(fact_id="f", fact_type="relationship", subject_entity_id="char_lan",
                    object_name="墨", predicate="同事", evidence=text)
        for number, updates in enumerate((
            {"object_name": "后来者"}, {"object_entity_id": "unknown"}, {"object_name": "北塔"},
            {"evidence": "没有这句。"}, {"object_name": "小墨"}, {"object_name": "墨"},
        ), 1):
            with self.subTest(updates=updates):
                cid = self._put_revision(1, number, text, [{**fact, **updates}], accepted=True)
                if number == 1:
                    self.novel_service.create_entity(self.project.novel_id, NovelEntityCreate(
                        entity_id="char_late", entity_type="character", canonical_name="后来者", aliases=["小墨"],
                    ))
                if number == 6:
                    with sqlite_connection(self.db_path) as conn:
                        conn.execute("UPDATE novel_entities SET updated_at=? WHERE entity_id='char_mo'",
                                     ("2099-01-01T00:00:00+00:00",))
                with self.assertRaises(StoryStateConflictError):
                    self.service.project_accepted_facts(self.project.novel_id, cid, number)

    def test_late_book_policy_closes_only_after_90_percent_cutoff(self):
        self.assertEqual(
            late_book_foreshadow_policy(chapter_number=9, total_chapters=10)[
                "is_late_book"
            ],
            False,
        )
        policy = late_book_foreshadow_policy(
            chapter_number=10,
            total_chapters=10,
        )
        self.assertEqual(policy["cutoff_chapter"], 9)
        self.assertTrue(policy["is_late_book"])

    def test_late_book_rejects_first_foreshadow_seed(self):
        self.arc = self.novel_service.update_story_arc(
            self.project.novel_id, self.arc.arc_id,
            StoryArcUpdate(expected_revision=self.arc.revision,
                           target_chapter_start=1, target_chapter_end=10),
        )
        self.assertEqual(self.service._planned_total_chapters(self.project.novel_id), 10)
        self.story_storage.save_plan(
            StoryStatePlan(
                novel_id=self.project.novel_id,
                plan_revision=1,
                source=StoryStateSource(
                    source_type="full_book_blueprint",
                    source_id="late-book-test",
                    source_revision=1,
                ),
                foreshadows=[
                    {
                        "foreshadow_id": "FS-LATE",
                        "setup": "未登记线索",
                        "intended_payoff": "后续兑现",
                        "setup_chapter_start": 1,
                        "setup_chapter_end": 10,
                        "earliest_payoff_chapter": 11,
                        "latest_payoff_chapter": 12,
                    }
                ],
            )
        )
        proposal = ChapterStateDeltaProposal(
            foreshadow_changes=[
                {
                    "foreshadow_id": "FS-LATE",
                    "after": "seeded",
                    "evidence": {
                        "excerpt": "她看见未登记线索。",
                        "reason": "正文首次落地线索。",
                    },
                }
            ]
        )
        for after in ("seeded", "reinforced", "misdirected", "partially_revealed"):
            with self.subTest(after=after):
                proposal.foreshadow_changes[0].after = after
                with self.assertRaisesRegex(
                    StoryStateConflictError,
                    "late_book_new_foreshadow_forbidden.*cutoff_chapter=9",
                ):
                    self.service.validate_proposal(
                        self.project.novel_id,
                        content="她看见未登记线索。",
                        chapter_number=10,
                        proposal=proposal,
                    )

        # Acceptance must fail before recording the accepted pointer or a job.
        from app.manuscripts.schemas import ManuscriptAcceptRequest
        from app.manuscripts.service import ManuscriptService
        from app.manuscripts.storage import ManuscriptConflictError
        self.chapter_plans[10] = self.novel_service.create_chapter_plan(
            self.project.novel_id,
            ChapterPlanCreate(arc_id=self.arc.arc_id, chapter_number=10,
                              title="终章", objective="收束旧伏笔"),
        )
        chapter_id = self._put_revision(
            10, 1, "她看见未登记线索。", [], accepted=False,
            proposal=proposal.model_dump(mode="json"),
        )
        manuscripts = ManuscriptService(
            storage=self.manuscript_storage, novel_service=self.novel_service,
        )
        with self.assertRaisesRegex(ManuscriptConflictError, "late_book_new_foreshadow_forbidden"):
            manuscripts.accept_revision(
                self.project.novel_id, chapter_id, 1,
                ManuscriptAcceptRequest(expected_manuscript_revision=1),
            )
        self.assertIsNone(manuscripts.get_chapter(
            self.project.novel_id, chapter_id,
        ).chapter.accepted_revision)
        self.assertEqual(self.story_storage.list_projection_jobs(self.project.novel_id), [])

    def test_ninth_chapter_can_seed_when_tenth_is_closed(self):
        self.story_storage.save_plan(
            StoryStatePlan(
                novel_id=self.project.novel_id,
                plan_revision=1,
                source=StoryStateSource(
                    source_type="full_book_blueprint",
                    source_id="late-book-test-allowed",
                    source_revision=1,
                ),
                foreshadows=[
                    {
                        "foreshadow_id": "FS-EARLY",
                        "setup": "前置线索",
                        "intended_payoff": "后续兑现",
                        "setup_chapter_start": 1,
                        "setup_chapter_end": 9,
                        "earliest_payoff_chapter": 10,
                        "latest_payoff_chapter": 10,
                    }
                ],
            )
        )
        proposal = ChapterStateDeltaProposal(
            foreshadow_changes=[
                {
                    "foreshadow_id": "FS-EARLY",
                    "after": "seeded",
                    "evidence": {
                        "excerpt": "她看见前置线索。",
                        "reason": "正文落地计划线索。",
                    },
                }
            ]
        )
        with patch.object(self.service, "_planned_total_chapters", return_value=10):
            self.service.validate_proposal(
                self.project.novel_id,
                content="她看见前置线索。",
                chapter_number=9,
                proposal=proposal,
            )
            snapshot = self.story_storage.build_snapshot_before(self.project.novel_id, 10)
            snapshot.foreshadow_states["FS-EARLY"] = "seeded"
            with patch.object(self.story_storage, "build_snapshot_before", return_value=snapshot):
                for after in ("reinforced", "misdirected", "partially_revealed", "paid_off", "abandoned"):
                    with self.subTest(after=after):
                        proposal.foreshadow_changes[0].after = after
                        self.service.validate_proposal(
                            self.project.novel_id, content="她看见前置线索。",
                            chapter_number=10, proposal=proposal,
                        )

    def test_earlier_revision_cannot_borrow_a_later_payoff(self):
        self._continuation_fixture()
        prior = self.story_storage.build_snapshot_before(self.project.novel_id, 2)
        prior.foreshadow_states["FS-DONE"] = "seeded"
        latest = prior.model_copy(update={"through_chapter": 3, "foreshadow_states": {"FS-DONE": "paid_off"}})
        with patch.object(self.story_storage, "get_current_snapshot", return_value=latest):
            report = self.service.obligation_report(self.project.novel_id, as_of_chapter=2, prior_snapshot=prior)
            self.assertIn("FS-DONE", {issue.registry_id for issue in report.issues})
            self.assertIsNone(report.snapshot_revision)
            with self.assertRaises(StoryStateConflictError):
                self.service.obligation_report(self.project.novel_id, as_of_chapter=2, prior_snapshot=latest)
            historical = self.service.obligation_report(self.project.novel_id, as_of_chapter=2)
            self.assertLessEqual(historical.through_chapter, 2)
            self.assertIn("FS-DONE", {issue.registry_id for issue in historical.issues})
            current = self.service.obligation_report(self.project.novel_id, as_of_chapter=3)
            self.assertNotIn("FS-DONE", {issue.registry_id for issue in current.issues})

    def _continuation_fixture(self):
        plan = StoryStatePlan(
            novel_id=self.project.novel_id,
            plan_revision=1,
            source=StoryStateSource(
                source_type="full_book_blueprint", source_id="source", source_revision=1,
            ),
            foreshadows=[
                {"foreshadow_id": name, "setup": "前置线索", "intended_payoff": "核验线索",
                 "setup_chapter_start": 1, "setup_chapter_end": 1,
                 "earliest_payoff_chapter": 2, "latest_payoff_chapter": 3}
                for name in ("FS-OPEN", "FS-DONE", "FS-ABANDONED")
            ],
            questions=[
                {"question_id": name, "question": "谁改写了记录？", "open_chapter": 1,
                 "resolution_chapter_start": 2, "resolution_chapter_end": 3}
                for name in ("Q-OPEN", "Q-DONE", "Q-ABANDONED")
            ],
            threads=[
                {"thread_id": name, "thread_type": "mainline", "title": "调查",
                 "objective": "核验记录", "open_chapter": 1,
                 "resolution_chapter_start": 2, "resolution_chapter_end": 3}
                for name in ("T-OPEN", "T-DONE", "T-ABANDONED")
            ],
        )
        self.story_storage.save_plan(plan)
        arc = self.novel_service.create_story_arc(
            self.project.novel_id,
            StoryArcCreate(volume_number=1, arc_number=2, title="续查",
                           target_chapter_start=4, target_chapter_end=6),
        )
        request = StoryStateContinuationRequest(
            arc_id=arc.arc_id, expected_plan_revision=1,
            payoff_chapter_start=4, payoff_chapter_end=6,
        )
        return arc, request

    def test_continuation_keeps_terminal_states_and_occurred_ledger(self):
        _, request = self._continuation_fixture()
        snapshot = NovelStateSnapshot(
            novel_id=self.project.novel_id, snapshot_revision=1, through_chapter=3,
            source_digest="a" * 64,
            foreshadow_states={"FS-OPEN": "reinforced", "FS-DONE": "paid_off", "FS-ABANDONED": "abandoned"},
            question_states={"Q-OPEN": "progressed", "Q-DONE": "resolved", "Q-ABANDONED": "abandoned"},
            thread_states={"T-OPEN": "introduced", "T-DONE": "resolved", "T-ABANDONED": "abandoned"},
        )
        before = snapshot.model_dump()
        with patch.object(self.story_storage, "get_current_snapshot", return_value=snapshot):
            continued = self.service.persist_continuation_plan(self.project.novel_id, request)
        self.assertEqual(snapshot.model_dump(), before)
        self.assertEqual(self.service.list_deltas(self.project.novel_id), [])
        for items, field in (
            (continued.plan.foreshadows, "latest_payoff_chapter"),
            (continued.plan.questions, "resolution_chapter_end"),
            (continued.plan.threads, "resolution_chapter_end"),
        ):
            self.assertEqual([getattr(item, field) for item in items], [6, 3, 3])
        self.assertEqual(self.story_storage.get_current_plan(self.project.novel_id).plan.plan_revision, 2)

    def test_continuation_rejects_stale_outside_and_past_windows(self):
        arc, request = self._continuation_fixture()
        outside = request.model_copy(update={"payoff_chapter_end": 7})
        with self.assertRaisesRegex(StoryStateConflictError, "fit within"):
            self.service.persist_continuation_plan(self.project.novel_id, outside)
        snapshot = NovelStateSnapshot(
            novel_id=self.project.novel_id, snapshot_revision=1,
            through_chapter=4, source_digest="a" * 64,
        )
        with patch.object(self.story_storage, "get_current_snapshot", return_value=snapshot):
            with self.assertRaisesRegex(StoryStateConflictError, "follow accepted"):
                self.service.persist_continuation_plan(self.project.novel_id, request)
        with patch.object(self.service.novel_service, "get_story_arc", return_value=arc.model_copy(update={"is_stale": True})):
            with self.assertRaisesRegex(StoryStateConflictError, "fresh Story Arc"):
                self.service.persist_continuation_plan(self.project.novel_id, request)
        self.assertEqual(self.story_storage.get_current_plan(self.project.novel_id).plan.plan_revision, 1)
        with self.assertRaises(ValidationError):
            StoryStateContinuationRequest(arc_id=arc.arc_id, expected_plan_revision=1,
                                          payoff_chapter_start=6, payoff_chapter_end=4)

    def test_continuation_api_maps_missing_arc_and_conflict(self):
        _, request = self._continuation_fixture()
        for payload, expected in (
            (request.model_copy(update={"arc_id": "missing"}), 404),
            (request.model_copy(update={"expected_plan_revision": 99}), 409),
        ):
            with self.assertRaises(HTTPException) as caught:
                asyncio.run(story_state_api.extend_story_state_continuation_plan(self.project.novel_id, payload))
            self.assertEqual(caught.exception.status_code, expected)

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

    def test_resolution_context_uses_bound_accepted_paragraphs_only_in_window(self) -> None:
        content = "风停了。\r\n\r\n在北塔，岚发现潮位记录被删除。\r\n“谁动的手？”"
        chapter_id = self._put_revision(
            1, 1, content, [self._event_fact("f1", "岚发现潮位记录被删除")], accepted=True,
        )
        snapshot = self.service.project_accepted_facts(self.project.novel_id, chapter_id, 1).snapshot
        self._put_revision(1, 2, "新稿尚未接受。", [], accepted=False)
        service = ChapterWorkflowGroundingService(
            self.novel_service, self.manuscript_storage, self.story_storage,
        )
        request = ChapterWorkflowRequest(
            user_id=self.project.user_id, novel_id=self.project.novel_id, instruction="写第二章。",
            chapter_plan_id=self.chapter_plans[2].chapter_plan_id,
            chapter_plan_revision=self.chapter_plans[2].revision,
            use_memory=False, auto_rewrite=False, metadata={"resolution_evidence": "外来证据"},
        )
        self.assertFalse(service.resolve(request).resolution_evidence)
        report = service._story_state_obligation_context(self.project.novel_id, 2, snapshot)
        target = "谁删除了潮位记录？此处只是计划。"
        report["actionable_issues"] = report["issues"] = [{
            "issue_type": "question_resolution_due", "registry_id": "Q1",
            "current_chapter_actionable": True, "proposal_required": False,
            "due_chapter_start": 2, "due_chapter_end": 3, "planned_target": target,
        }]
        with patch.object(service, "_story_state_obligation_context", return_value=report):
            grounded = service.resolve(request)
        row, = grounded.resolution_evidence
        self.assertEqual((row["chapter"], row["paragraph"], row["revision"]), (1, 2, 1))
        self.assertEqual(row["paragraphs"], ["在北塔，岚发现潮位记录被删除。", "“谁动的手？”"])
        self.assertEqual(row["sha256"], hashlib.sha256(content.encode()).hexdigest())
        for stage in ("draft", "rewrite", "review", "critic"):
            ctx = ChapterWorkflow._context(
                request, grounding=grounded, instruction="继续", stage=stage, round_index=0,
                reasoning_effort="none", temperature=0, max_tokens=500,
            )
            msg, = [m for m in ctx.messages if m.metadata.get("source") == "accepted_resolution_evidence"]
            self.assertEqual(msg.role, "user")
            self.assertEqual(json.loads(msg.content), [row])
            self.assertNotIn("外来证据", msg.content)
            self.assertNotIn("只是计划", msg.content)
        sources = self.story_storage.recent_grounding_sources(snapshot)
        self.assertFalse(resolution_excerpts(sources, 1, [target]))
        self.assertFalse(resolution_excerpts(sources, 2, ["师父是否回来？"]))
        self._put_revision(1, 3, "替换了旧版。", [], accepted=True)
        with self.assertRaises(StoryStateConflictError):
            self.story_storage.recent_grounding_sources(snapshot)

    def test_resolution_context_rechecks_digest_quote_and_bounded_history(self) -> None:
        content = "岚发现潮位记录被删除。" + "风停了。" * 42
        chapter_id = self._put_revision(
            1, 1, content, [self._event_fact("f1", "岚发现潮位记录被删除")], accepted=True,
        )
        snapshot = self.service.project_accepted_facts(self.project.novel_id, chapter_id, 1).snapshot
        (delta, row), = self.story_storage.recent_grounding_sources(snapshot)
        targets = ["潮位记录的去向"]
        sources = [(delta.model_copy(update={"chapter_number": n}), dict(row, chapter_number=n))
                   for n in range(1, 24)]
        records = resolution_excerpts(sources, 24, targets)
        self.assertGreater(len(records), 1)
        self.assertLess(len(records), 23)
        self.assertLessEqual(len(json.dumps(records, ensure_ascii=False)), 3600)
        with self.assertRaisesRegex(ValueError, "hash"):
            resolution_excerpts([(delta, dict(row, content_hash="0" * 64))], 2, targets)
        with self.assertRaisesRegex(ValueError, "revision"):
            resolution_excerpts([(delta, dict(row, accepted_revision=2))], 2, targets)
        changed = content.replace("删除", "更改")
        forged = dict(row, content=changed, content_hash=hashlib.sha256(changed.encode()).hexdigest())
        with self.assertRaisesRegex(ValueError, "quote"):
            resolution_excerpts([(delta, forged)], 2, targets)
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute("UPDATE chapter_state_deltas SET delta_digest = ?", ("0" * 64,))
            conn.commit()
        with self.assertRaises(StoryStateConflictError):
            self.story_storage.recent_grounding_sources(snapshot)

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
                },
                {
                    "character_id": "char_lan",
                    "character_name": "岚",
                    "desire": "保护证人",
                    "need": "接受公开真相的代价",
                    "midpoint_chapter": 6,
                    "end_state": "承担公开后的后果",
                    "resolution_chapter_start": 9,
                    "resolution_chapter_end": 10,
                },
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
        self.assertEqual(
            [item.thread_id for item in first.plan.threads],
            ["THREAD-MAINLINE", "THREAD-CHAR-char_lan"],
        )
        self.assertIn("保护证人", first.plan.threads[1].objective)
        self.assertEqual(first.plan.threads[1].resolution_chapter_end, 10)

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

        continuation_arc = self.novel_service.create_story_arc(
            self.project.novel_id,
            StoryArcCreate(
                volume_number=1,
                arc_number=2,
                title="待核线索的续查",
                target_chapter_start=9,
                target_chapter_end=10,
            ),
        )
        continued = self.service.persist_continuation_plan(
            self.project.novel_id,
            StoryStateContinuationRequest(
                arc_id=continuation_arc.arc_id,
                expected_plan_revision=first.plan.plan_revision,
                payoff_chapter_start=9,
                payoff_chapter_end=10,
            ),
        )
        self.assertEqual(continued.plan.plan_revision, 2)
        self.assertEqual(continued.plan.source.source_type, "story_arc")
        self.assertEqual(
            continued.plan.foreshadows[0].earliest_payoff_chapter,
            9,
        )
        self.assertEqual(
            continued.plan.foreshadows[0].latest_payoff_chapter,
            10,
        )
        self.assertEqual(
            continued.plan.questions[0].resolution_chapter_start,
            9,
        )
        self.assertEqual(
            continued.plan.questions[0].resolution_chapter_end,
            10,
        )
        self.assertEqual(
            continued.plan.threads[0].resolution_chapter_end,
            10,
        )
        with self.assertRaisesRegex(StoryStateConflictError, "revision conflict"):
            self.service.persist_continuation_plan(
                self.project.novel_id,
                StoryStateContinuationRequest(
                    arc_id=continuation_arc.arc_id,
                    expected_plan_revision=1,
                    payoff_chapter_start=9,
                    payoff_chapter_end=10,
                ),
            )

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
        world_excerpt = "岚将铜铃收入证物袋。"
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
            "world_changes": [
                {
                    "state_type": "inventory",
                    "subject_entity_id": "char_lan",
                    "key": "bell_01",
                    "after": "evidence_bag",
                    "evidence": {
                        "excerpt": world_excerpt,
                        "reason": "正文明确写出物品被收入证物袋。",
                        "confidence": 0.95,
                    },
                }
            ],
        }
        chapter_id = self._put_revision(
            1,
            1,
            f"{excerpt}{world_excerpt}",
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
        self.assertEqual(
            snapshot.world_states["inventory:char_lan:bell_01"]["value"],
            "evidence_bag",
        )
        self.assertEqual(
            snapshot.world_states["inventory:char_lan:bell_01"]["evidence"][
                "excerpt"
            ],
            world_excerpt,
        )
        projected = self.story_storage.list_deltas(self.project.novel_id)[0]
        self.assertEqual(projected.delta.world_changes[0].before, "")

    def test_world_state_proposal_requires_exact_evidence_entities_and_unique_coordinates(
        self,
    ) -> None:
        proposal = ChapterStateDeltaProposal(
            world_changes=[
                {
                    "state_type": "location",
                    "subject_entity_id": "char_lan",
                    "key": "current_location",
                    "after": "loc_tower",
                    "evidence": {
                        "excerpt": "岚走进北塔。",
                        "reason": "正文明确呈现位置变化。",
                    },
                }
            ]
        )
        self.service.validate_proposal(
            self.project.novel_id,
            content="岚走进北塔。",
            chapter_number=1,
            proposal=proposal,
        )
        with self.assertRaisesRegex(StoryStateConflictError, "exact excerpt"):
            self.service.validate_proposal(
                self.project.novel_id,
                content="岚停在门外。",
                chapter_number=1,
                proposal=proposal,
            )

        unresolved_subject = proposal.model_copy(
            update={
                "world_changes": [
                    proposal.world_changes[0].model_copy(
                        update={"subject_entity_id": "missing-character"}
                    )
                ]
            }
        )
        with self.assertRaisesRegex(
            StoryStateConflictError,
            "subject entity is unresolved",
        ):
            self.service.validate_proposal(
                self.project.novel_id,
                content="岚走进北塔。",
                chapter_number=1,
                proposal=unresolved_subject,
            )

        invalid_location = proposal.model_copy(
            update={
                "world_changes": [
                    proposal.world_changes[0].model_copy(
                        update={"after": "char_mo"}
                    )
                ]
            }
        )
        with self.assertRaisesRegex(
            StoryStateConflictError,
            "must resolve to a location entity",
        ):
            self.service.validate_proposal(
                self.project.novel_id,
                content="岚走进北塔。",
                chapter_number=1,
                proposal=invalid_location,
            )

        duplicate = proposal.world_changes[0].model_dump(mode="json")
        with self.assertRaisesRegex(ValidationError, "coordinates must be unique"):
            ChapterStateDeltaProposal(
                world_changes=[duplicate, duplicate],
            )

    def test_world_state_proposal_cannot_duplicate_candidate_fact_coordinate(
        self,
    ) -> None:
        fact = ConsistencyFactCandidate(
            fact_type="location",
            subject_entity_id="char_lan",
            object_entity_id="loc_tower",
            evidence="岚走进北塔。",
            chapter_number=1,
        )
        proposal = ChapterStateDeltaProposal(
            world_changes=[
                {
                    "state_type": "location",
                    "subject_entity_id": "char_lan",
                    "key": "current_location",
                    "after": "loc_tower",
                    "evidence": {
                        "excerpt": "岚走进北塔。",
                        "reason": "位置变化由本章正文支持。",
                    },
                }
            ]
        )
        with self.assertRaisesRegex(
            StoryStateConflictError,
            "candidate fact coordinate",
        ):
            self.service.validate_proposal(
                self.project.novel_id,
                content="岚走进北塔。",
                chapter_number=1,
                proposal=proposal,
                candidate_facts=[fact],
            )

        from app.manuscripts.schemas import ManuscriptAcceptRequest
        from app.manuscripts.service import ManuscriptService
        from app.manuscripts.storage import ManuscriptConflictError

        chapter_id = self._put_revision(
            1,
            1,
            "岚走进北塔。",
            [fact.model_dump(mode="json")],
            accepted=False,
            proposal=proposal.model_dump(mode="json"),
        )
        manuscripts = ManuscriptService(
            storage=self.manuscript_storage,
            novel_service=self.novel_service,
        )
        with self.assertRaisesRegex(
            ManuscriptConflictError,
            "candidate fact coordinate",
        ):
            manuscripts.accept_revision(
                self.project.novel_id,
                chapter_id,
                1,
                ManuscriptAcceptRequest(expected_manuscript_revision=1),
            )
        self.assertIsNone(
            manuscripts.get_chapter(
                self.project.novel_id,
                chapter_id,
            ).chapter.accepted_revision
        )

    def test_expands_planned_foreshadow_reinforcement(self) -> None:
        director = BlueprintGlobalStoryDirectorPlan(
            source_candidate_revision=1,
            mainline_goal="查明潮位记录为何被删除。",
            core_conflict="亲历事实与官方档案冲突。",
            central_question="谁在改写港口历史？",
            climax_chapter_start=9,
            climax_chapter_end=10,
            character_arc_milestones=[],
            narrative_questions=[
                {
                    "question_id": "Q-DELETION",
                    "question": "谁改写了潮位记录？",
                    "open_chapter": 1,
                    "progress_chapters": [3],
                    "expected_resolution_chapter_start": 9,
                    "expected_resolution_chapter_end": 10,
                    "importance": 0.8,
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
            run_id="blueprint-foreshadow-compat",
            compilation_revision=1,
            director=director,
        )
        excerpt = "岚握紧铜铃，听见新的回声。"
        chapter_id = self._put_revision(
            2,
            1,
            excerpt,
            [],
            accepted=False,
            proposal={
                "character_changes": [],
                "relationship_changes": [],
                "foreshadow_changes": [
                    {
                        "foreshadow_id": "FS-BELL",
                        "after": "reinforced",
                        "evidence": {
                            "excerpt": excerpt,
                            "reason": "正文明确强化铜铃线索。",
                        },
                    }
                ],
                "question_changes": [
                    {
                        "question_id": "Q-DELETION",
                        "after": "progressed",
                        "evidence": {
                            "excerpt": excerpt,
                            "reason": "正文推进核心问题。",
                        },
                    }
                ],
                "thread_changes": [
                    {
                        "thread_id": "THREAD-MAINLINE",
                        "after": "advanced",
                        "progress_summary": "调查取得新线索。",
                        "evidence": {
                            "excerpt": excerpt,
                            "reason": "正文推进主线。",
                        },
                    }
                ],
            },
        )
        self.manuscript_storage.accept_revision(
            self.project.novel_id,
            chapter_id,
            1,
            expected_manuscript_revision=1,
        )
        completed = self.service.process_revision_job(
            self.project.novel_id,
            chapter_id,
            1,
        )
        self.assertEqual(completed.status, "completed")
        delta = self.story_storage.list_deltas(self.project.novel_id)[0].delta
        self.assertEqual(
            [(item.before, item.after) for item in delta.foreshadow_changes],
            [("planned", "seeded"), ("seeded", "reinforced")],
        )
        self.assertEqual(
            [(item.before, item.after) for item in delta.question_changes],
            [("planned", "open"), ("open", "progressed")],
        )
        self.assertEqual(
            [(item.before, item.after) for item in delta.thread_changes],
            [("planned", "introduced"), ("introduced", "advanced")],
        )
        snapshot = self.service.get_current_snapshot(self.project.novel_id)
        self.assertEqual(snapshot.foreshadow_states["FS-BELL"], "reinforced")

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

        invalid_location = self._location_fact(
            "char_mo",
            "岚走进北塔",
        )
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute(
                """
                UPDATE manuscript_revisions
                SET candidate_facts_json = ?
                WHERE manuscript_chapter_id = ? AND revision = 1
                """,
                (json.dumps([invalid_location], ensure_ascii=False), chapter_id),
            )
            conn.commit()
        with self.assertRaisesRegex(
            StoryStateConflictError,
            "fact location must resolve to a location entity",
        ):
            self.service.project_accepted_facts(
                self.project.novel_id,
                chapter_id,
                1,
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

    def test_revalidation_updates_digest_when_prior_state_changes(self) -> None:
        """A stable source ID may legitimately produce a new before-value."""
        self.novel_service.create_entity(
            self.project.novel_id,
            NovelEntityCreate(
                entity_id="loc_harbor",
                entity_type="location",
                canonical_name="港口",
            ),
        )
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
            "岚进入潮洞。",
            [self._location_fact("loc_cave", "岚进入潮洞")],
            accepted=True,
        )
        self.service.project_accepted_facts(self.project.novel_id, chapter_one, 1)
        original = self.service.project_accepted_facts(
            self.project.novel_id, chapter_two, 1
        )
        original_digest = original.delta.delta_digest

        self._put_revision(
            1,
            2,
            "岚走到港口。",
            [self._location_fact("loc_harbor", "岚走到港口")],
            accepted=True,
        )
        self.service.project_accepted_facts(self.project.novel_id, chapter_one, 2)
        revalidated = self.service.project_accepted_facts(
            self.project.novel_id, chapter_two, 1
        )

        self.assertFalse(revalidated.idempotent)
        self.assertNotEqual(revalidated.delta.delta_digest, original_digest)
        self.assertEqual(revalidated.delta.status, "validated")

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
