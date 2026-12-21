from __future__ import annotations

import json
import tempfile
import unittest

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from app.workflows.run_service import (
    WorkflowRunService,
)
from app.workflows.run_schemas import (
    WorkflowRunDetail,
)
from app.workflows.schemas import (
    ChapterWorkflowRequest,
)
from app.workflows.storage import (
    WorkflowRunStorage,
)
from app.workflows.grounding import ChapterWorkflowGrounding


def make_result(
    *,
    agent: str,
    content: str,
    success: bool = True,
):
    return SimpleNamespace(
        agent=agent,
        success=success,
        content=content,
        provider="test",
        model="test-model",
        finish_reason="stop",
        usage=SimpleNamespace(
            prompt_tokens=10,
            completion_tokens=20,
            total_tokens=30,
        ),
        latency_ms=5.0,
        metadata={
            "test": True,
        },
    )


def review_json(
    *,
    approved: bool,
    severity: str | None = None,
) -> str:

    issues = []

    if severity is not None:

        issues.append(
            {
                "severity": severity,
                "category": "prose",
                "issue": (
                    "Repeated wording."
                ),
                "evidence": (
                    "A phrase repeats."
                ),
                "impact": (
                    "Reduces clarity."
                ),
                "recommendation": (
                    "Remove repetition."
                ),
            }
        )

    return json.dumps(
        {
            "approved": approved,
            "summary": (
                "Approved."
                if approved
                else "Revision required."
            ),
            "issues": issues,
            "scores": {
                "continuity": 90,
                "character_consistency": 90,
                "world_consistency": 90,
                "plot_logic": 90,
                "prose_quality": (
                    90
                    if approved
                    else 60
                ),
                "pacing": 90,
                "overall": (
                    90
                    if approved
                    else 70
                ),
            },
        }
    )


class WorkflowRunPersistenceTests(
    unittest.IsolatedAsyncioTestCase
):

    def setUp(
        self,
    ) -> None:

        self.temp_dir = (
            tempfile
            .TemporaryDirectory()
        )

        self.db_path = str(
            Path(
                self.temp_dir.name
            )
            / "workflow_runs.db"
        )

    def tearDown(
        self,
    ) -> None:

        self.temp_dir.cleanup()

    def _storage(
        self,
    ) -> WorkflowRunStorage:

        return WorkflowRunStorage(
            self.db_path
        )

    def _request(
        self,
        **updates,
    ) -> ChapterWorkflowRequest:

        payload = {
            "user_id": "user001",
            "novel_id": "novel001",
            "instruction": (
                "Write a chapter."
            ),
            "max_revision_rounds": 0,
        }

        payload.update(
            updates
        )

        return ChapterWorkflowRequest(
            **payload
        )

    @staticmethod
    def _scene_grounding_service():
        grounding = ChapterWorkflowGrounding(
            message="grounded",
            metadata={
                "chapter_number": 1,
                "chapter_plan_id": "chapter-plan-1",
                "chapter_plan_revision": 3,
                "scene_plan_source_digest": "a" * 64,
            },
            target_word_count=2000,
            scene_beats=("第一场", "第二场"),
            segment_messages=("scene-1", "scene-2"),
            segment_contracts=({}, {}),
            opening_state="open",
            closing_state="closed",
        )

        class Grounding:
            novel_service = SimpleNamespace()

            @staticmethod
            def has_binding(request):
                return True

            @staticmethod
            def resolve(request):
                return grounding

        return Grounding()

    @staticmethod
    def _empty_consistency_service():
        class Consistency:
            @staticmethod
            def build_constraints(*args, **kwargs):
                return SimpleNamespace(constraints=[])

            @staticmethod
            def render_constraints(*args, **kwargs):
                return ""

            @staticmethod
            def check(*args, **kwargs):
                return SimpleNamespace(conflicts=[])

        return Consistency()

    @staticmethod
    def _unique_segment(offset: int) -> str:
        return "".join(chr(0x3400 + offset + index) for index in range(1200))

    async def test_run_persists_events_and_versions(
        self,
    ) -> None:

        manager = SimpleNamespace()
        manager.execute = AsyncMock(
            side_effect=[
                make_result(
                    agent="chapter",
                    content="Draft.",
                ),
                make_result(
                    agent="review",
                    content=review_json(
                        approved=True
                    ),
                ),
            ]
        )

        detail = await WorkflowRunService(
            manager,
            self._storage(),
        ).start(
            self._request()
        )

        self.assertEqual(
            detail.execution_status,
            "succeeded",
        )
        self.assertFalse(
            detail.resumable
        )
        self.assertEqual(
            detail.workflow_status,
            "completed",
        )
        self.assertEqual(
            len(detail.versions),
            1,
        )
        self.assertEqual(
            detail.versions[0].content,
            "Draft.",
        )
        self.assertGreaterEqual(
            len(detail.events),
            4,
        )

    async def test_resumable_run_is_marked(
        self,
    ) -> None:

        manager = SimpleNamespace()
        manager.execute = AsyncMock(
            side_effect=[
                make_result(
                    agent="chapter",
                    content="A phrase repeats.",
                ),
                make_result(
                    agent="review",
                    content=review_json(
                        approved=False,
                        severity="major",
                    ),
                ),
            ]
        )

        detail = await WorkflowRunService(
            manager,
            self._storage(),
        ).start(
            self._request(
                max_revision_rounds=0,
                review_retry_attempts=0,
            )
        )

        self.assertEqual(
            detail.execution_status,
            "resumable",
        )
        self.assertTrue(
            detail.resumable
        )
        self.assertEqual(
            detail.workflow_status,
            "max_revisions_reached",
        )
        self.assertEqual(
            detail.latest_content,
            "A phrase repeats.",
        )

    async def test_resume_uses_exact_checkpoint_and_lineage(
        self,
    ) -> None:

        storage = self._storage()

        first_manager = SimpleNamespace()
        first_manager.execute = AsyncMock(
            side_effect=[
                make_result(
                    agent="chapter",
                    content=(
                        "Stored checkpoint."
                    ),
                ),
                make_result(
                    agent="review",
                    content=review_json(
                        approved=False,
                        severity="major",
                    ),
                ),
            ]
        )

        parent = await WorkflowRunService(
            first_manager,
            storage,
        ).start(
            self._request(
                max_revision_rounds=0
            )
        )

        resume_manager = SimpleNamespace()
        resume_manager.execute = AsyncMock(
            side_effect=[
                make_result(
                    agent="review",
                    content=review_json(
                        approved=True
                    ),
                ),
            ]
        )

        child = await WorkflowRunService(
            resume_manager,
            storage,
        ).resume(
            parent.run_id,
            {
                "max_revision_rounds": 1
            },
        )

        self.assertEqual(
            child.parent_run_id,
            parent.run_id,
        )
        self.assertEqual(
            child.root_run_id,
            parent.root_run_id,
        )
        self.assertEqual(
            child.result.draft,
            "Stored checkpoint.",
        )
        self.assertEqual(
            child.versions[0].source_stage,
            "checkpoint",
        )
        self.assertEqual(
            child.versions[0].content,
            "Stored checkpoint.",
        )
        self.assertEqual(
            resume_manager
            .execute.await_count,
            1,
        )
        self.assertEqual(
            child.execution_status,
            "succeeded",
        )

    async def _rejected_auto_chapter(self, storage):
        review = make_result(agent="review", content=review_json(approved=False, severity="moderate"))
        review.provider = "deepseek"
        manager = SimpleNamespace(execute=AsyncMock(side_effect=[
            make_result(agent="chapter", content="A phrase repeats."), review,
        ]))
        return await WorkflowRunService(manager, storage).start(self._request(
            metadata={"production_authorization": {"production_mode": "authorized_auto"}},
        ))

    async def test_automatic_resume_must_repair_rejected_checkpoint_before_approval(self):
        storage = self._storage()
        parent = await self._rejected_auto_chapter(storage)
        manager = SimpleNamespace(execute=AsyncMock(side_effect=[
            make_result(agent="review", content=review_json(approved=True)),
            make_result(agent="rewrite", content="He closed the door."),
            make_result(agent="review", content=review_json(approved=True)),
        ]))
        child = await WorkflowRunService(manager, storage).resume(parent.run_id, {"max_revision_rounds": 1})
        self.assertTrue(child.result.quality_gate_passed, child.result.quality_gate_reasons)
        self.assertEqual(child.result.final_content, "He closed the door.")
        self.assertEqual(child.result.revision_rounds, 1)
        self.assertEqual([call.kwargs["agent_name"] for call in manager.execute.await_args_list],
                         ["review", "rewrite", "review"])
        first, rewrite, last = [c.kwargs["context"].instruction for c in manager.execute.await_args_list]
        self.assertIn("Repeated wording.", first)
        self.assertIn("Remove repetition.", rewrite)
        self.assertIn("unchanged_rejected_checkpoint", rewrite)
        self.assertNotIn("A phrase repeats.", last)
        self.assertNotIn("Remove repetition.", last)
        audits = [s.metadata["checkpoint_rejection"] for s in child.result.workflow_steps if s.stage == "review"]
        self.assertEqual([a["unchanged"] for a in audits], [True, False])
        self.assertTrue(all(a["source_run_id"] == parent.run_id for a in audits))
        self.assertEqual(storage.get_run(parent.run_id)["latest_content"], "A phrase repeats.")

    async def test_retry_budget_and_repeat_reviews_cannot_erase_a_rejection(self):
        storage = self._storage()
        parent = await self._rejected_auto_chapter(storage)
        manager = SimpleNamespace(execute=AsyncMock(side_effect=[
            make_result(agent="review", content=review_json(approved=True)),
            make_result(agent="review", content=review_json(approved=True)),
            make_result(agent="rewrite", content="A  phrase repeats."),
        ]))
        service = WorkflowRunService(manager, storage)
        blocked = await service.resume(parent.run_id, {})
        self.assertFalse(blocked.result.quality_gate_passed)
        self.assertIn("unchanged_rejected_checkpoint", blocked.result.quality_gate_reasons)
        self.assertEqual(manager.execute.await_count, 1)
        again = await service.resume(blocked.run_id, {"max_revision_rounds": 1})
        self.assertFalse(again.result.quality_gate_passed)
        self.assertEqual(again.result.status, "stagnation_detected")
        self.assertIn("Remove repetition.", manager.execute.await_args_list[-1].kwargs["context"].instruction)

    async def test_rejection_requires_real_parent_and_matching_prose(self):
        from app.workflows.rejected_review import checkpoint_rejection

        storage = self._storage()
        parent = await self._rejected_auto_chapter(storage)
        saved = storage.get_run(parent.run_id)
        request = ChapterWorkflowRequest.model_validate(saved["request"])
        with self.assertRaisesRegex(ValueError, "this chapter"):
            checkpoint_rejection(dict(saved, user_id="someone-else"), request, storage.get_run)
        with self.assertRaisesRegex(ValueError, "final review"):
            checkpoint_rejection(dict(saved, latest_content="different"), request, storage.get_run)
        rejection = checkpoint_rejection(saved, request, storage.get_run)
        self.assertTrue(rejection.unchanged("Aphraserepeats."))
        self.assertIsNone(checkpoint_rejection(dict(saved, workflow_type="state_reassessment"),
                                               request, storage.get_run))
        for failure in ("review_parse_failed", "review_failed", "draft_failed"):
            self.assertIsNone(checkpoint_rejection(dict(saved, workflow_status=failure), request, storage.get_run))

    async def test_resume_completed_segmented_draft_reviews_exact_whole_chapter(self) -> None:
        grounding = self._scene_grounding_service()
        content = self._unique_segment(0) + "\n\n" + self._unique_segment(2000)
        for failed_review in (review_json(approved=False), "not a review"):
            with self.subTest(failed_review=failed_review):
                storage = self._storage()
                parent_manager = SimpleNamespace(
                    execute=AsyncMock(side_effect=[
                        make_result(agent="chapter", content=self._unique_segment(0)),
                        make_result(agent="chapter", content=self._unique_segment(2000)),
                        make_result(agent="review", content=failed_review),
                    ])
                )
                parent = await WorkflowRunService(
                    parent_manager,
                    storage,
                    grounding_service=grounding,
                    consistency_service=self._empty_consistency_service(),
                ).start(self._request(
                    chapter_plan_id="chapter-plan-1",
                    chapter_plan_revision=3,
                    auto_rewrite=False,
                    review_retry_attempts=0,
                ))
                self.assertTrue(parent.resumable)
                self.assertTrue(parent.result.metadata["segmented_draft_used"])
                self.assertEqual(parent.latest_content, content)

                reviewer = SimpleNamespace(execute=AsyncMock(return_value=make_result(
                    agent="review", content=review_json(approved=True),
                )))
                child = await WorkflowRunService(
                    reviewer,
                    storage,
                    grounding_service=grounding,
                    consistency_service=self._empty_consistency_service(),
                ).resume(parent.run_id, {})

                self.assertEqual(child.execution_status, "succeeded")
                self.assertEqual(child.parent_run_id, parent.run_id)
                self.assertEqual(child.latest_content, content)
                self.assertFalse(child.result.metadata["segmented_draft_used"])
                reviewer.execute.assert_awaited_once()
                self.assertEqual(reviewer.execute.await_args.kwargs["agent_name"], "review")

    async def test_resume_uses_scene_prefix_and_skips_completed_scenes(self) -> None:
        grounding = self._scene_grounding_service()
        parent_manager = SimpleNamespace()
        parent_manager.execute = AsyncMock(
            side_effect=[
                make_result(
                    agent="chapter",
                    content=self._unique_segment(0),
                ),
                make_result(
                    agent="chapter",
                    content="",
                    success=False,
                ),
            ]
        )
        request = self._request(
            chapter_plan_id="chapter-plan-1",
            chapter_plan_revision=3,
            scene_retry_attempts=0,
        )
        service = WorkflowRunService(
            parent_manager,
            self._storage(),
            grounding_service=grounding,
            consistency_service=self._empty_consistency_service(),
        )
        parent = await service.start(request)
        self.assertEqual(parent.workflow_status, "draft_failed")
        self.assertTrue(parent.resumable)

        child_manager = SimpleNamespace()
        child_manager.execute = AsyncMock(
            side_effect=[
                make_result(
                    agent="chapter",
                    content=self._unique_segment(2000),
                ),
                make_result(
                    agent="review",
                    content=review_json(approved=True),
                ),
            ]
        )
        resumed = await WorkflowRunService(
            child_manager,
            self._storage(),
            grounding_service=grounding,
            consistency_service=self._empty_consistency_service(),
        ).resume(parent.run_id, {})

        self.assertEqual(resumed.execution_status, "succeeded")
        self.assertEqual(resumed.result.metadata["scene_checkpoint"]["scene_order"], 1)
        self.assertEqual(child_manager.execute.await_count, 2)
        first_call_context = child_manager.execute.await_args_list[0].kwargs["context"]
        self.assertIn("scene beat 2 of 2", first_call_context.instruction)
        self.assertNotIn("scene beat 1 of 2", first_call_context.instruction)

    async def test_successful_run_cannot_resume(
        self,
    ) -> None:

        manager = SimpleNamespace()
        manager.execute = AsyncMock(
            side_effect=[
                make_result(
                    agent="chapter",
                    content="Draft.",
                ),
                make_result(
                    agent="review",
                    content=review_json(
                        approved=True
                    ),
                ),
            ]
        )

        service = WorkflowRunService(
            manager,
            self._storage(),
        )

        detail = await service.start(
            self._request()
        )

        with self.assertRaises(
            ValueError
        ):

            await service.resume(
                detail.run_id,
                {},
            )

    async def test_unknown_resume_override_is_rejected(
        self,
    ) -> None:

        manager = SimpleNamespace()
        manager.execute = AsyncMock(
            side_effect=[
                make_result(
                    agent="chapter",
                    content="Draft.",
                ),
                make_result(
                    agent="review",
                    content=review_json(
                        approved=False,
                        severity="major",
                    ),
                ),
            ]
        )

        service = WorkflowRunService(
            manager,
            self._storage(),
        )

        detail = await service.start(
            self._request()
        )

        with self.assertRaisesRegex(
            ValueError,
            "Unsupported resume",
        ):

            await service.resume(
                detail.run_id,
                {
                    "user_id": "other"
                },
            )

    async def test_run_survives_storage_reopen(
        self,
    ) -> None:

        manager = SimpleNamespace()
        manager.execute = AsyncMock(
            side_effect=[
                make_result(
                    agent="chapter",
                    content="Draft.",
                ),
                make_result(
                    agent="review",
                    content=review_json(
                        approved=True
                    ),
                ),
            ]
        )

        detail = await WorkflowRunService(
            manager,
            self._storage(),
        ).start(
            self._request()
        )

        reopened = (
            WorkflowRunService(
                manager,
                self._storage(),
            ).get(
                detail.run_id
            )
        )

        self.assertIsInstance(
            reopened,
            WorkflowRunDetail,
        )
        self.assertEqual(
            reopened.run_id,
            detail.run_id,
        )
        self.assertEqual(
            reopened.result.final_content,
            "Draft.",
        )

    async def test_list_filters_user_and_novel(
        self,
    ) -> None:

        storage = self._storage()

        for user_id, novel_id in [
            (
                "user001",
                "novel001",
            ),
            (
                "user002",
                "novel002",
            ),
        ]:

            manager = SimpleNamespace()
            manager.execute = AsyncMock(
                side_effect=[
                    make_result(
                        agent="chapter",
                        content="Draft.",
                    ),
                    make_result(
                        agent="review",
                        content=review_json(
                            approved=True
                        ),
                    ),
                ]
            )

            await WorkflowRunService(
                manager,
                storage,
            ).start(
                self._request(
                    user_id=user_id,
                    novel_id=novel_id,
                )
            )

        items = WorkflowRunService(
            SimpleNamespace(),
            storage,
        ).list(
            user_id="user001",
            novel_id="novel001",
        )

        self.assertEqual(
            len(items),
            1,
        )
        self.assertEqual(
            items[0].user_id,
            "user001",
        )

    async def test_list_exposes_only_safe_book_revision_bindings(self) -> None:
        storage = self._storage()
        storage.create_run(self._request(metadata={
            "generation_target": "book_revision",
            "book_revision_branch_id": "branch-1",
            "book_revision_task_id": "task-1",
            "source_content_hash": "a" * 64,
        }))

        item = WorkflowRunService(
            SimpleNamespace(),
            storage,
        ).list(novel_id="novel001")[0]

        self.assertEqual(item.generation_target, "book_revision")
        self.assertEqual(item.book_revision_branch_id, "branch-1")
        self.assertEqual(item.book_revision_task_id, "task-1")
        self.assertNotIn("request", item.model_dump())
        self.assertNotIn("source_content_hash", item.model_dump())

    async def test_workflow_failure_is_persisted(
        self,
    ) -> None:

        manager = SimpleNamespace()
        manager.execute = AsyncMock(
            side_effect=RuntimeError(
                "boom"
            )
        )

        storage = self._storage()

        detail = await WorkflowRunService(
            manager,
            storage,
        ).start(
            self._request()
        )

        self.assertEqual(
            detail.execution_status,
            "failed",
        )
        self.assertEqual(
            detail.workflow_status,
            "draft_failed",
        )
        self.assertFalse(
            detail.resumable
        )
        self.assertEqual(
            detail.result.metadata[
                "error"
            ],
            "boom",
        )

        reopened = storage.get_run(
            detail.run_id
        )

        self.assertEqual(
            reopened[
                "execution_status"
            ],
            "failed",
        )
        self.assertEqual(
            reopened[
                "workflow_status"
            ],
            "draft_failed",
        )


class WorkflowRunOpenApiTests(
    unittest.TestCase
):

    def test_run_routes_are_registered(
        self,
    ) -> None:

        from app.agents.bootstrap import (
            agent_manager,
        )
        from app.api.v1.workflows import (
            _agent_manager,
        )
        from app.main import app

        request = SimpleNamespace(
            app=SimpleNamespace(
                state=SimpleNamespace()
            )
        )

        self.assertIs(
            _agent_manager(request),
            agent_manager,
        )

        schema = app.openapi()
        paths = schema.get(
            "paths",
            {},
        )
        components = (
            schema
            .get("components", {})
            .get("schemas", {})
        )

        self.assertIn(
            "/api/v1/workflows/chapter/runs",
            paths,
        )
        self.assertIn(
            "/api/v1/workflows/runs",
            paths,
        )
        self.assertIn(
            "/api/v1/workflows/runs/{run_id}",
            paths,
        )
        self.assertIn(
            (
                "/api/v1/workflows/"
                "runs/{run_id}/resume"
            ),
            paths,
        )

        for name in [
            "WorkflowRunSummary",
            "WorkflowRunDetail",
            "WorkflowRunEvent",
            "WorkflowChapterVersion",
            "WorkflowResumeRequest",
        ]:

            self.assertIn(
                name,
                components,
            )
