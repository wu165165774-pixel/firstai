from __future__ import annotations

import asyncio
import hashlib
import json
import sqlite3
from sqlite_test_utils import sqlite_connection
import unittest
from pathlib import Path

from pydantic import ValidationError

from app.api.v1 import story_state as api
from app.novels.schemas import ChapterPlanUpdate
from app.story_state.schemas import (
    StoryStatePlan, StoryStateSource, StoryStateScheduleRepairPreviewRequest,
    StoryStateScheduleRepairRequest,
)
from app.story_state.storage import StoryStateConflictError
from test_story_state import StoryStateFixture


class StoryStateScheduleRepairTests(StoryStateFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        third = self.chapter_plans[3]
        beat = third.scene_beats[0].model_dump()
        beat["character_ids"] = ["char_lan", "char_mo"]
        self.chapter_plans[3] = self.novel_service.update_chapter_plan(
            self.project.novel_id, third.chapter_plan_id,
            ChapterPlanUpdate(expected_revision=third.revision, scene_beats=[beat]),
        )
        self.original = self.story_storage.save_plan(StoryStatePlan(
            novel_id=self.project.novel_id, plan_revision=1,
            source=StoryStateSource(source_type="full_book_blueprint", source_id="legacy-run", source_revision=4),
            threads=[{
                "thread_id": "THREAD-CHAR-" + identifier, "thread_type": "character_goal",
                "title": identifier, "objective": "完成原件核验", "entity_ids": [identifier],
                "open_chapter": 1, "resolution_chapter_start": 3, "resolution_chapter_end": 3,
            } for identifier in ("char_lan", "char_mo")],
            questions=[{"question_id": "Q-1", "question": "原件在哪里？", "open_chapter": 1,
                        "resolution_chapter_start": 3, "resolution_chapter_end": 3}],
        ))

    def _request(self):
        return StoryStateScheduleRepairPreviewRequest(
            expected_plan_id=self.original.plan_id, expected_plan_revision=1,
            expected_plan_digest=self.original.plan_digest,
        )

    def _preview(self):
        return self.service.preview_character_schedule_repair(self.project.novel_id, self._request())

    def _apply(self, preview=None):
        preview = preview or self._preview()
        return self.service.repair_character_schedule(
            self.project.novel_id,
            StoryStateScheduleRepairRequest(
                **self._request().model_dump(), expected_source_digest=preview.source_digest, confirm=True,
            ),
        )

    def test_preview_is_candidate_only_and_preserves_other_obligations(self):
        before = hashlib.sha256(Path(self.db_path).read_bytes()).hexdigest()
        preview = self._preview()
        self.assertFalse(preview.persisted)
        self.assertEqual(preview.candidate.plan_revision, 2)
        self.assertEqual([item.open_chapter for item in preview.candidate.threads], [1, 3])
        self.assertEqual(preview.candidate.questions, self.original.plan.questions)
        self.assertEqual(self.service.get_current_plan(self.project.novel_id).plan.plan_revision, 1)
        self.assertEqual(hashlib.sha256(Path(self.db_path).read_bytes()).hexdigest(), before)

    def test_append_preserves_original_json_and_binds_all_chapter_revisions(self):
        with sqlite_connection(self.db_path) as conn:
            old_json = conn.execute("SELECT plan_json FROM story_state_plans WHERE plan_id=?", (self.original.plan_id,)).fetchone()[0]
        preview = self._preview()
        result = self._apply(preview)
        self.assertEqual(result.plan.plan_revision, 2)
        source = result.plan.source
        self.assertEqual(source.source_type, "story_state_plan")
        self.assertEqual(source.source_id, self.original.plan_id)
        self.assertEqual(source.base_plan_digest, self.original.plan_digest)
        self.assertEqual(source.chapter_source_digest, preview.source_digest)
        self.assertEqual([item.chapter_number for item in source.chapter_sources], [1, 2, 3])
        self.assertEqual([item.revision for item in source.chapter_sources], [1, 1, 2])
        self.assertEqual(StoryStatePlan.model_validate_json(result.plan.model_dump_json()), result.plan)
        with sqlite_connection(self.db_path) as conn:
            original_json, current = conn.execute("SELECT plan_json,is_current FROM story_state_plans WHERE plan_id=?", (self.original.plan_id,)).fetchone()
            self.assertEqual(original_json, old_json)
            self.assertEqual(current, 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM chapter_state_deltas").fetchone()[0], 0)
        self.assertEqual(self._apply(preview).plan_id, result.plan_id)

    def test_stale_base_revision_or_digest_is_rejected(self):
        for field, value in (("expected_plan_revision", 2), ("expected_plan_digest", "0" * 64), ("expected_plan_id", "not-the-plan")):
            with self.subTest(field=field):
                payload = self._request().model_copy(update={field: value})
                with self.assertRaises(StoryStateConflictError):
                    self.service.preview_character_schedule_repair(self.project.novel_id, payload)

    def test_chapter_edit_after_preview_is_rejected(self):
        preview = self._preview()
        chapter = self.chapter_plans[2]
        self.novel_service.update_chapter_plan(
            self.project.novel_id, chapter.chapter_plan_id,
            ChapterPlanUpdate(expected_revision=chapter.revision, summary="新版核验计划"),
        )
        with self.assertRaisesRegex(StoryStateConflictError, "source"):
            self._apply(preview)
        self.assertEqual(self.service.get_current_plan(self.project.novel_id).plan.plan_revision, 1)

    def test_atomic_save_rechecks_sources_and_rejects_arbitrary_candidate_changes(self):
        preview = self._preview()
        tampered = preview.candidate.model_copy(deep=True)
        tampered.questions[0].open_chapter = 2
        with self.assertRaises(StoryStateConflictError):
            self.story_storage.save_plan(tampered)
        chapter = self.chapter_plans[2]
        self.novel_service.update_chapter_plan(
            self.project.novel_id, chapter.chapter_plan_id,
            ChapterPlanUpdate(expected_revision=chapter.revision, summary="模拟预检后的并发更新"),
        )
        with self.assertRaises(StoryStateConflictError):
            self.story_storage.save_plan(preview.candidate)
        self.assertEqual(self.service.get_current_plan(self.project.novel_id).plan.plan_revision, 1)

    def test_cannot_move_an_already_occurred_character_thread(self):
        preview = self._preview()
        content = "墨向岚出示了原件。"
        chapter = self._put_revision(1, 1, content, [], accepted=True, proposal={
            "thread_changes": [{"thread_id": "THREAD-CHAR-char_mo", "after": "introduced",
                                "progress_summary": "墨已出示原件", "evidence": {"excerpt": content, "reason": "正文逐字支持"}}],
        })
        self.service.project_accepted_facts(self.project.novel_id, chapter, 1)
        with self.assertRaisesRegex(StoryStateConflictError, "occurred"):
            self._preview()
        with self.assertRaisesRegex(StoryStateConflictError, "occurred"):
            self.story_storage.save_plan(preview.candidate)

    def test_accept_requires_explicit_confirmation_and_matching_source_digest(self):
        preview = self._preview()
        with self.assertRaises(ValidationError):
            StoryStateScheduleRepairRequest(
                **self._request().model_dump(), expected_source_digest=preview.source_digest,
                confirm=False,
            )
        payload = StoryStateScheduleRepairRequest(
            **self._request().model_dump(), expected_source_digest="0" * 64, confirm=True,
        )
        with self.assertRaisesRegex(StoryStateConflictError, "source digest"):
            self.service.repair_character_schedule(self.project.novel_id, payload)

    def test_api_conflict_is_409_and_does_not_write(self):
        from fastapi import HTTPException
        with self.assertRaises(HTTPException) as caught:
            asyncio.run(api.preview_character_schedule_repair(
                self.project.novel_id, self._request().model_copy(update={"expected_plan_digest": "0" * 64}),
            ))
        self.assertEqual(caught.exception.status_code, 409)
        self.assertEqual(self.service.get_current_plan(self.project.novel_id).plan.plan_revision, 1)

    def test_legacy_source_serialization_and_digest_remain_unchanged(self):
        old_source = self.original.plan.source.model_dump(mode="json")
        self.assertEqual(set(old_source), {"source_type", "source_id", "source_revision", "chapter_number"})
        encoded = json.dumps(self.original.plan.model_dump(mode="json"), ensure_ascii=False, separators=(",", ":"), sort_keys=True)
        self.assertEqual(hashlib.sha256(encoded.encode()).hexdigest(), self.original.plan_digest)

    def test_api_preview_and_apply_do_not_claim_occurred_state(self):
        preview = asyncio.run(api.preview_character_schedule_repair(self.project.novel_id, self._request())).data
        self.assertFalse(preview.persisted)
        request = StoryStateScheduleRepairRequest(**self._request().model_dump(), expected_source_digest=preview.source_digest, confirm=True)
        applied = asyncio.run(api.repair_character_schedule(self.project.novel_id, request)).data
        self.assertEqual(applied.plan.plan_revision, 2)
        self.assertEqual(self.service.list_deltas(self.project.novel_id), [])
