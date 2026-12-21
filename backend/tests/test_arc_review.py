from __future__ import annotations

import json
import sqlite3
from sqlite_test_utils import sqlite_connection
import tempfile
import unittest
import asyncio
import gc

from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from app.api.v1 import arc_review as arc_review_api
from app.arc_review.service import ArcReviewService
from app.workflows.storage import WorkflowRunStorage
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
    def test_partial_arc_obligations_stop_at_accepted_prose(self):
        self._insert_manuscript(0, quality=self._scores())
        service = ArcReviewService(novel_service=self.novel_service)
        state = service.story_state_service
        with patch.object(state, "obligation_report", wraps=state.obligation_report) as check:
            report = service.review(self.novel_id, self.arc.arc_id)
            check.assert_called_once_with(self.novel_id, as_of_chapter=1)
            self.assertEqual(report.status, "not_ready")

    @staticmethod
    def _scores(overall: float = 90) -> dict:
        return {
            "continuity": 90,
            "character_consistency": 91,
            "world_consistency": 90,
            "plot_logic": 90,
            "prose_quality": 90,
            "pacing": 90,
            "overall": overall,
        }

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
        with sqlite_connection(self.db_path) as conn:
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

    def test_arc_length_excludes_whitespace_like_book_review(self) -> None:
        self._insert_manuscript(0, content="甲 \t\n　" * 200, quality={"overall": 90})
        report = ArcReviewService(novel_service=self.novel_service).review(
            self.novel_id, self.arc.arc_id,
        )
        self.assertEqual(report.chapters[0].actual_word_count, 200)
        self.assertFalse(any(f.code == "chapter_word_count_out_of_range" for f in report.findings))

    def test_overrun_is_visible_in_arc_summary_without_a_false_committee_failure(self) -> None:
        self._insert_manuscript(0, content="甲" * 201, quality={
            "continuity": 90, "character_consistency": 91, "overall": 90,
        })
        report = ArcReviewService(novel_service=self.novel_service).review(
            self.novel_id, self.arc.arc_id,
        )
        self.assertEqual(report.summary.review_required_chapters, [1])
        self.assertTrue(report.chapters[0].review_required)
        self.assertFalse(any(f.code == "chapter_review_required" for f in report.findings))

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

    def test_low_chapter_scores_are_not_hidden_by_arc_average(self) -> None:
        for index in range(3):
            self._insert_manuscript(
                index,
                quality={**self._scores(), "overall": 75 if index == 0 else 95},
            )
        report = ArcReviewService(novel_service=self.novel_service).review(
            self.novel_id, self.arc.arc_id
        )
        self.assertGreater(report.summary.quality_vector["overall"], 80)
        self.assertEqual(report.status, "review_required")
        self.assertEqual(report.summary.review_required_chapters, [1])
        self.assertTrue(any(
            item.code == "chapter_quality_dimension_below_threshold"
            and item.path == "chapters[1].quality_vector.overall"
            for item in report.findings
        ))

    def test_broken_committee_cannot_use_archived_arc_scores(self) -> None:
        for index in range(3):
            self._insert_manuscript(index, quality=self._scores())
        workflow = WorkflowRunStorage(str(Path(self.temp.name) / "workflow.db"))
        service = ArcReviewService(novel_service=self.novel_service, workflow_storage=workflow)
        for result in ({"committee_report": {}}, {"committee_report": "invalid"},
                       {"committee_report": None, "committee_history": [{"decision": "pass"}]}):
            run = {"workflow_status": "completed", "result": result}
            with self.subTest(result=result), patch.object(workflow, "get_run", return_value=run):
                report = service.review(self.novel_id, self.arc.arc_id)
                self.assertEqual(report.status, "review_required")
                self.assertEqual(report.summary.quality_missing_chapters, [1, 2, 3])

    def test_partial_committee_scores_are_missing_evidence(self) -> None:
        for index in range(3):
            self._insert_manuscript(index, quality=self._scores())
        workflow = WorkflowRunStorage(str(Path(self.temp.name) / "workflow.db"))
        run = {"workflow_status": "completed", "result": {
            "committee_report": {
                "decision": "pass",
                "quality_vector": {"overall": 90},
            },
        }}
        with patch.object(workflow, "get_run", return_value=run):
            report = ArcReviewService(
                novel_service=self.novel_service, workflow_storage=workflow,
            ).review(self.novel_id, self.arc.arc_id)
        self.assertEqual(report.status, "review_required")
        self.assertEqual(report.summary.quality_missing_chapters, [1, 2, 3])
        self.assertEqual(report.summary.review_required_chapters, [1, 2, 3])
        self.assertEqual(report.summary.quality_evaluated_chapters, 0)

    def test_invalid_committee_scores_do_not_fall_back_to_legacy(self) -> None:
        for index in range(3):
            self._insert_manuscript(index, quality=self._scores())
        workflow = WorkflowRunStorage(str(Path(self.temp.name) / "workflow.db"))
        for value in (None, float("nan"), float("inf"), -1, 101, True, "broken"):
            with self.subTest(value=repr(value)):
                run = {"workflow_status": "completed", "result": {
                    "committee_report": {
                        "decision": "pass",
                        "quality_vector": {
                            **self._scores(), "emotion": 90, "originality": 90,
                            "pacing": value,
                        },
                    },
                }}
                with patch.object(workflow, "get_run", return_value=run):
                    report = ArcReviewService(
                        novel_service=self.novel_service, workflow_storage=workflow,
                    ).review(self.novel_id, self.arc.arc_id)
                self.assertEqual(report.status, "review_required")
                self.assertEqual(report.summary.quality_missing_chapters, [1, 2, 3])
                self.assertNotIn("pacing", report.summary.quality_vector)
                json.dumps(report.model_dump(mode="json"), allow_nan=False)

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
