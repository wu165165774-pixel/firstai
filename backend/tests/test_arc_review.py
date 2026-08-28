from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
import asyncio
import gc

from datetime import datetime, timezone
from pathlib import Path

from app.api.v1 import arc_review as arc_review_api
from app.arc_review.service import ArcReviewService
from app.manuscripts.storage import ManuscriptStorage
from app.novels.schemas import (
    ChapterPlanCreate,
    NovelProjectCreate,
    StoryArcCreate,
)
from app.novels.service import NovelProjectService
from app.novels.storage import NovelProjectStorage


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class ArcReviewTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.temp.name) / "novels.db")
        self.novel_service = NovelProjectService(
            NovelProjectStorage(self.db_path)
        )
        project = self.novel_service.create_project(
            NovelProjectCreate(
                user_id="arc-review-user",
                title="弧线审阅测试",
                premise="调查员追踪一份消失的档案。",
            )
        )
        self.novel_id = project.novel_id
        self.arc = self.novel_service.create_story_arc(
            self.novel_id,
            StoryArcCreate(
                volume_number=1,
                arc_number=1,
                title="消失的档案",
                target_chapter_start=1,
                target_chapter_end=3,
            ),
        )
        self.plans = [
            self.novel_service.create_chapter_plan(
                self.novel_id,
                ChapterPlanCreate(
                    arc_id=self.arc.arc_id,
                    chapter_number=number,
                    title=f"第 {number} 章",
                    target_word_count=100,
                ),
            )
            for number in (1, 2, 3)
        ]
        ManuscriptStorage(self.db_path)

    def tearDown(self) -> None:
        self.novel_service = None  # type: ignore[assignment]
        gc.collect()
        self.temp.cleanup()

    def _insert_manuscript(
        self,
        plan_index: int,
        *,
        content: str = "已接受正文。" * 20,
        quality: dict | None = None,
    ) -> None:
        plan = self.plans[plan_index]
        chapter_id = f"manuscript-{plan.chapter_number}"
        now = _now()
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO manuscript_chapters (
                    manuscript_chapter_id, novel_id, chapter_number,
                    chapter_plan_id, revision, latest_revision,
                    accepted_revision, accepted_at, created_at, updated_at
                ) VALUES (?, ?, ?, ?, 1, 1, 1, ?, ?, ?)
                """,
                (
                    chapter_id,
                    self.novel_id,
                    plan.chapter_number,
                    plan.chapter_plan_id,
                    now,
                    now,
                    now,
                ),
            )
            conn.execute(
                """
                INSERT INTO manuscript_revisions (
                    manuscript_chapter_id, novel_id, revision, content,
                    content_hash, source_workflow_run_id,
                    source_workflow_version_id, source_stage,
                    source_round_index, review_status, quality_scores_json,
                    review_summary, source_project_revision,
                    source_story_bible_revision, source_novel_plan_revision,
                    source_story_arc_id, source_story_arc_revision,
                    source_chapter_plan_id, source_chapter_plan_revision,
                    candidate_facts_json, story_state_proposal_json,
                    created_at
                ) VALUES (?, ?, 1, ?, ?, ?, ?, 'draft', 1, 'approved',
                          ?, '', 1, 1, 1, ?, ?, ?, ?, '[]', NULL, ?)
                """,
                (
                    chapter_id,
                    self.novel_id,
                    content,
                    "hash-" + chapter_id,
                    "run-" + chapter_id,
                    "version-" + chapter_id,
                    json.dumps(quality or {}, ensure_ascii=False),
                    self.arc.arc_id,
                    self.arc.revision,
                    plan.chapter_plan_id,
                    plan.revision,
                    now,
                ),
            )
            conn.commit()

    def test_complete_arc_passes_and_is_read_only(self) -> None:
        for index in range(3):
            self._insert_manuscript(
                index,
                quality={
                    "continuity": 90,
                    "character_consistency": 91,
                    "overall": 90,
                },
            )
        before = self.novel_service.get_story_arc(
            self.novel_id, self.arc.arc_id
        ).revision
        report = ArcReviewService(
            novel_service=self.novel_service
        ).review(self.novel_id, self.arc.arc_id)
        self.assertEqual(report.status, "pass")
        self.assertEqual(report.summary.planned_chapters, 3)
        self.assertEqual(report.summary.accepted_chapters, 3)
        self.assertEqual(report.summary.quality_evaluated_chapters, 3)
        self.assertEqual(
            self.novel_service.get_story_arc(
                self.novel_id, self.arc.arc_id
            ).revision,
            before,
        )

    def test_missing_accepted_chapter_is_not_ready(self) -> None:
        self._insert_manuscript(0, quality={"overall": 90})
        report = ArcReviewService(
            novel_service=self.novel_service
        ).review(self.novel_id, self.arc.arc_id)
        self.assertEqual(report.status, "not_ready")
        self.assertEqual(report.summary.missing_acceptance_chapters, [2, 3])
        self.assertTrue(
            any(item.code == "accepted_chapters_incomplete" for item in report.findings)
        )

    def test_route_returns_review_report(self) -> None:
        self._insert_manuscript(0, quality={"overall": 90})
        previous = arc_review_api.service
        arc_review_api.service = ArcReviewService(
            novel_service=self.novel_service
        )
        try:
            response = asyncio.run(
                arc_review_api.review_story_arc(
                    self.novel_id,
                    self.arc.arc_id,
                    expected_arc_revision=None,
                )
            )
        finally:
            arc_review_api.service = previous
        self.assertEqual(response.data.status, "not_ready")
        self.assertEqual(response.data.summary.planned_chapters, 3)

    def test_revision_guard_fails_closed(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "revision changed"):
            ArcReviewService(
                novel_service=self.novel_service
            ).review(
                self.novel_id,
                self.arc.arc_id,
                expected_arc_revision=self.arc.revision + 1,
            )


if __name__ == "__main__":
    unittest.main()
