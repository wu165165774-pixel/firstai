from __future__ import annotations

import hashlib
import sqlite3
import tempfile
import unittest
from pathlib import Path

from app.workflows.schemas import (
    ChapterWorkflowRequest,
    ChapterWorkflowResult,
    WorkflowStep,
)
from app.workflows.run_schemas import WorkflowRunDetail
from app.workflows.storage import WorkflowRunStorage
from app.schema_migrations.contracts import AUTHORITIES_BY_KEY
from app.schema_migrations.service import SchemaMigrationService


class SceneRevisionStorageTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory(prefix="scene-revision-")
        self.addCleanup(directory.cleanup)
        self.temp_dir = Path(directory.name)
        self.storage = WorkflowRunStorage(
            str(self.temp_dir / "workflow.db")
        )

    @staticmethod
    def _request() -> ChapterWorkflowRequest:
        return ChapterWorkflowRequest(
            user_id="user-1",
            novel_id="novel-1",
            instruction="write",
            chapter_plan_id="chapter-plan-1",
            chapter_plan_revision=3,
        )

    @staticmethod
    def _step(
        *,
        scene_revision_id: str,
        retry_index: int,
        content: str,
        valid: bool,
        committed: bool,
        attempt_index: int,
        violations: list[str] | None = None,
        scene_order: int = 1,
        scene_id: str | None = None,
        source_digest: str = "a" * 64,
    ) -> WorkflowStep:
        return WorkflowStep(
            stage="draft",
            round_index=0,
            attempt_index=attempt_index,
            agent="chapter",
            success=True,
            content=content,
            metadata={
                "scene_revision_id": scene_revision_id,
                "scene_id": scene_id
                or (
                    "scene-chapter-plan-1-3-1"
                    if scene_order == 1
                    else f"scene-{scene_order}"
                ),
                "scene_order": scene_order,
                "chapter_plan_id": "chapter-plan-1",
                "chapter_plan_revision": 3,
                "chapter_number": 8,
                "source_digest": source_digest,
                "scene_retry_index": retry_index,
                "scene_validation": {
                    "valid": valid,
                    "violation_codes": violations or [],
                },
                "scene_candidate_committed": committed,
            },
        )

    def test_scene_candidates_are_append_only_and_idempotent(self) -> None:
        run = self.storage.create_run(self._request())
        result = ChapterWorkflowResult(
            status="completed",
            final_content="通过候选。",
            quality_gate_passed=True,
            workflow_steps=[
                self._step(
                    scene_revision_id="scene-rev-0",
                    retry_index=0,
                    content="失败候选。",
                    valid=False,
                    committed=False,
                    attempt_index=1,
                    violations=["missing_required_term"],
                ),
                self._step(
                    scene_revision_id="scene-rev-1",
                    retry_index=1,
                    content="通过候选。",
                    valid=True,
                    committed=True,
                    attempt_index=2,
                ),
            ],
        )

        first = self.storage.finalize_run(run["run_id"], result)
        detail_model = WorkflowRunDetail.model_validate(first)
        self.assertEqual(len(detail_model.scene_revisions), 2)
        self.assertEqual(len(first["scene_revisions"]), 2)
        self.assertFalse(first["scene_revisions"][0]["validation_valid"])
        self.assertTrue(first["scene_revisions"][1]["candidate_committed"])
        self.assertEqual(
            first["scene_revisions"][0]["violation_codes"],
            ["missing_required_term"],
        )

        second = self.storage.finalize_run(run["run_id"], result)
        self.assertEqual(len(second["scene_revisions"]), 2)
        other_run = self.storage.create_run(self._request())
        other = self.storage.finalize_run(other_run["run_id"], result)
        self.assertEqual(len(other["scene_revisions"]), 2)
        listed = self.storage.list_scene_revisions(
            run["run_id"],
            scene_id="scene-chapter-plan-1-3-1",
        )
        self.assertEqual(
            [item["scene_revision_id"] for item in listed],
            ["scene-rev-0", "scene-rev-1"],
        )

    def test_scene_revision_rows_are_not_chapter_versions(self) -> None:
        run = self.storage.create_run(self._request())
        result = ChapterWorkflowResult(
            status="completed",
            final_content="正文。",
            quality_gate_passed=True,
            workflow_steps=[
                self._step(
                    scene_revision_id="scene-rev-only",
                    retry_index=0,
                    content="场景候选。",
                    valid=True,
                    committed=True,
                    attempt_index=1,
                )
            ],
        )
        detail = self.storage.finalize_run(run["run_id"], result)
        self.assertEqual(len(detail["scene_revisions"]), 1)
        self.assertEqual(len(detail["versions"]), 2)
        self.assertEqual(detail["versions"][-1]["content"], "正文。")
        self.assertNotEqual(
            detail["scene_revisions"][0]["scene_revision_id"],
            detail["versions"][-1]["version_id"],
        )

    def test_segmented_draft_persists_exact_compiled_chapter_version(self) -> None:
        run = self.storage.create_run(self._request())
        final_content = "第一场正文。\n\n第二场正文。"
        result = ChapterWorkflowResult(
            status="completed",
            final_content=final_content,
            quality_gate_passed=True,
            workflow_steps=[
                self._step(
                    scene_revision_id="scene-rev-1",
                    retry_index=0,
                    content="第一场正文。",
                    valid=True,
                    committed=True,
                    attempt_index=1,
                    scene_order=1,
                ),
                self._step(
                    scene_revision_id="scene-rev-2",
                    retry_index=0,
                    content="第二场正文。",
                    valid=True,
                    committed=True,
                    attempt_index=2,
                    scene_order=2,
                ),
            ],
        )

        detail = self.storage.finalize_run(run["run_id"], result)

        self.assertEqual(len(detail["scene_revisions"]), 2)
        self.assertEqual(detail["versions"][-1]["content"], final_content)
        self.assertEqual(
            detail["versions"][-1]["content_hash"],
            hashlib.sha256(final_content.encode("utf-8")).hexdigest(),
        )

    def test_schema_v3_migration_creates_scene_revision_table(self) -> None:
        migration_db = self.temp_dir / "migration.db"
        connection = sqlite3.connect(migration_db)
        connection.execute(
            "CREATE TABLE workflow_runs (run_id TEXT PRIMARY KEY)"
        )
        SchemaMigrationService()._apply_version_3(
            connection,
            AUTHORITIES_BY_KEY["workflow"],
        )
        connection.commit()
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        indexes = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='index'"
            )
        }
        connection.close()
        self.assertIn("workflow_scene_revisions", tables)
        self.assertIn("idx_workflow_scene_revisions_run", indexes)

    def test_select_scene_checkpoint_uses_contiguous_lineage_prefix(self) -> None:
        parent = self.storage.create_run(self._request())
        parent_result = ChapterWorkflowResult(
            status="draft_failed",
            final_content="第一场正文。\n\n第二场正文。",
            quality_gate_passed=False,
            workflow_steps=[
                self._step(
                    scene_revision_id="parent-scene-1",
                    retry_index=0,
                    content="第一场正文。",
                    valid=True,
                    committed=True,
                    attempt_index=1,
                    scene_order=1,
                ),
                self._step(
                    scene_revision_id="parent-scene-2-failed",
                    retry_index=0,
                    content="",
                    valid=False,
                    committed=False,
                    attempt_index=2,
                    scene_order=2,
                ),
            ],
            metadata={
                "segmented_draft_used": True,
                "failed_stage": "draft",
                "failed_segment": 2,
            },
        )
        self.storage.finalize_run(parent["run_id"], parent_result)

        child = self.storage.create_run(
            self._request(),
            parent_run_id=parent["run_id"],
            root_run_id=parent["root_run_id"],
        )
        child_result = ChapterWorkflowResult(
            status="draft_failed",
            final_content="第一场正文。\n\n第二场修订。",
            quality_gate_passed=False,
            workflow_steps=[
                self._step(
                    scene_revision_id="child-scene-2",
                    retry_index=1,
                    content="第二场修订。",
                    valid=True,
                    committed=True,
                    attempt_index=1,
                    scene_order=2,
                ),
            ],
            metadata={
                "segmented_draft_used": True,
                "failed_stage": "draft",
                "failed_segment": 3,
            },
        )
        self.storage.finalize_run(child["run_id"], child_result)

        checkpoint = self.storage.select_scene_checkpoint(child["run_id"])
        self.assertIsNotNone(checkpoint)
        assert checkpoint is not None
        self.assertEqual(checkpoint["scene_order"], 2)
        self.assertEqual(
            checkpoint["scene_revision_ids"],
            ["parent-scene-1", "child-scene-2"],
        )
        self.assertEqual(
            checkpoint["prefix_content"],
            "第一场正文。\n\n第二场修订。",
        )
        self.assertEqual(
            self.storage.select_scene_checkpoint(
                child["run_id"], scene_order=1
            )["scene_order"],
            1,
        )

    def test_select_scene_checkpoint_stops_at_gap_and_rejects_mismatched_digest(self) -> None:
        run = self.storage.create_run(self._request())
        result = ChapterWorkflowResult(
            status="draft_failed",
            final_content="第一场。\n\n第三场。",
            quality_gate_passed=False,
            workflow_steps=[
                self._step(
                    scene_revision_id="scene-1",
                    retry_index=0,
                    content="第一场。",
                    valid=True,
                    committed=True,
                    attempt_index=1,
                    scene_order=1,
                ),
                self._step(
                    scene_revision_id="scene-3",
                    retry_index=0,
                    content="第三场。",
                    valid=True,
                    committed=True,
                    attempt_index=2,
                    scene_order=3,
                ),
            ],
        )
        self.storage.finalize_run(run["run_id"], result)
        checkpoint = self.storage.select_scene_checkpoint(run["run_id"])
        self.assertIsNotNone(checkpoint)
        assert checkpoint is not None
        self.assertEqual(checkpoint["scene_order"], 1)

        mismatch = ChapterWorkflowResult(
            status="draft_failed",
            final_content="第一场新来源。",
            quality_gate_passed=False,
            workflow_steps=[
                self._step(
                    scene_revision_id="scene-1-new",
                    retry_index=1,
                    content="第一场新来源。",
                    valid=True,
                    committed=True,
                    attempt_index=3,
                    scene_order=1,
                    source_digest="b" * 64,
                ),
            ],
        )
        second = self.storage.create_run(
            self._request(),
            parent_run_id=run["run_id"],
            root_run_id=run["root_run_id"],
        )
        self.storage.finalize_run(second["run_id"], mismatch)
        selected = self.storage.select_scene_checkpoint(second["run_id"])
        self.assertIsNotNone(selected)
        assert selected is not None
        self.assertEqual(selected["source_digest"], "b" * 64)


if __name__ == "__main__":
    unittest.main()
