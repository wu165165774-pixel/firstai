from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from app.workflows.chapter_workflow import (
    ChapterWorkflow,
)
from app.workflows.grounding import (
    ChapterWorkflowGroundingService,
    chapter_workflow_grounding_service,
)
from app.workflows.length_edit import reject_unbound_length_resume
from app.workflows.rejected_review import checkpoint_rejection
from app.workflows.run_schemas import (
    WorkflowRunDetail,
    WorkflowRunSummary,
)
from app.workflows.schemas import (
    ChapterWorkflowRequest,
)
from app.workflows.storage import (
    WorkflowRunStorage,
)


RESUME_OVERRIDE_FIELDS = {
    "provider",
    "model",
    "use_memory",
    "auto_rewrite",
    "max_revision_rounds",
    "review_retry_attempts",
    "review_retry_reasoning_effort",
    "critic_mode",
    "critic_names",
    "critic_provider",
    "critic_model",
    "critic_reasoning_effort",
    "critic_temperature",
    "critic_max_tokens",
    "critic_timeout_ms",
    "critic_budget_tokens",
    "chapter_reasoning_effort",
    "review_reasoning_effort",
    "rewrite_reasoning_effort",
    "chapter_temperature",
    "review_temperature",
    "rewrite_temperature",
    "chapter_max_tokens",
    "scene_retry_attempts",
    "review_max_tokens",
    "rewrite_max_tokens",
    "rewrite_on_severities",
    "minimum_overall_score",
    "minimum_dimension_score",
    "require_all_issues_resolved",
    "metadata",
}


class CheckpointAgentManager:
    """
    Inject a stored checkpoint as the
    chapter stage, then delegate all later
    stages to the real AgentManager.
    """

    def __init__(
        self,
        delegate: Any,
        checkpoint_content: str,
        source_run_id: str,
        enabled: bool = True,
        rejected_review: str | None = None,
    ) -> None:

        self._delegate = delegate

        self._checkpoint_content = (
            checkpoint_content
        )

        self._source_run_id = (
            source_run_id
        )

        self._enabled = bool(enabled)

        self._checkpoint_used = False
        self._rejected_review = rejected_review

    @property
    def has_full_chapter_checkpoint(self) -> bool:
        return self._enabled

    async def execute(
        self,
        *,
        agent_name: str,
        context: Any,
    ) -> Any:

        chapter = self._enabled and agent_name == "chapter" and not self._checkpoint_used
        rejection = agent_name == "review" and self._checkpoint_used and self._rejected_review
        if chapter or rejection:
            if chapter:
                self._checkpoint_used = True
            else:
                self._rejected_review = None

            return SimpleNamespace(
                agent="checkpoint" if chapter else "review",
                success=True,
                content=self._checkpoint_content if chapter else rejection,
                provider=(
                    "workflow_checkpoint"
                ),
                model="stored-content",
                finish_reason=(
                    "checkpoint"
                ),
                usage=SimpleNamespace(
                    prompt_tokens=0,
                    completion_tokens=0,
                    total_tokens=0,
                ),
                latency_ms=0.0,
                metadata={
                    "checkpoint": True,
                    **({"replayed_rejection": True} if rejection else {}),
                    "source_run_id": (
                        self
                        ._source_run_id
                    ),
                    "reasoning_effort": (
                        "none"
                    ),
                },
            )

        return await self._delegate.execute(
            agent_name=agent_name,
            context=context,
        )


class WorkflowRunService:

    def __init__(
        self,
        agent_manager: Any,
        storage: WorkflowRunStorage,
        grounding_service: ChapterWorkflowGroundingService | None = None,
        consistency_service: Any | None = None,
    ) -> None:

        self._agent_manager = (
            agent_manager
        )

        self._storage = storage
        self._grounding_service = (
            grounding_service
            or chapter_workflow_grounding_service
        )
        self._consistency_service = consistency_service

    @staticmethod
    def _detail(
        value: dict[str, Any],
    ) -> WorkflowRunDetail:

        return (
            WorkflowRunDetail
            .model_validate(
                value
            )
        )

    @staticmethod
    def _summary(
        value: dict[str, Any],
    ) -> WorkflowRunSummary:

        return (
            WorkflowRunSummary
            .model_validate(
                value
            )
        )

    async def start(
        self,
        request: ChapterWorkflowRequest,
    ) -> WorkflowRunDetail:

        created = (
            self._storage.create_run(
                request
            )
        )

        run_id = created["run_id"]

        try:

            result = await ChapterWorkflow(
                self._agent_manager,
                grounding_service=self._grounding_service,
                consistency_service=self._consistency_service,
            ).run(
                request
            )

            stored = (
                self
                ._storage
                .finalize_run(
                    run_id,
                    result,
                )
            )

            return self._detail(
                stored
            )

        except Exception as exc:

            self._storage.fail_run(
                run_id,
                str(exc),
            )

            raise

    async def resume(
        self,
        run_id: str,
        request_overrides: dict[
            str,
            Any,
        ],
    ) -> WorkflowRunDetail:

        parent = (
            self._storage.get_run(
                run_id
            )
        )

        if parent.get("workflow_type") == "state_reassessment":
            raise ValueError("State reassessment must use its bounded review-only attempts, not resume.")

        if not parent["resumable"]:

            raise ValueError(
                "Workflow run is not "
                "resumable."
            )

        reject_unbound_length_resume(parent)
        resume_overrides = dict(request_overrides)
        requested_scene_id = resume_overrides.pop(
            "scene_checkpoint_scene_id",
            None,
        )
        requested_scene_order = resume_overrides.pop(
            "scene_checkpoint_scene_order",
            None,
        )
        if requested_scene_id is not None and not str(requested_scene_id).strip():
            raise ValueError("scene_checkpoint_scene_id must not be empty.")
        if requested_scene_order is not None:
            try:
                requested_scene_order = int(requested_scene_order)
            except (TypeError, ValueError) as exc:
                raise ValueError(
                    "scene_checkpoint_scene_order must be an integer."
                ) from exc
            if requested_scene_order < 0:
                raise ValueError(
                    "scene_checkpoint_scene_order must be >= 0."
                )

        parent_result = parent.get("result") or {}
        parent_metadata = parent_result.get("metadata") or {}
        scene_checkpoint: dict[str, Any] | None = None
        # Reusing scene candidates is safe only when the parent stopped during
        # segmented drafting. Review/rewrite resumptions must retain the latest
        # full chapter content, which may include non-scene rewrite edits.
        scene_resume_allowed = bool(
            parent_metadata.get("segmented_draft_used")
            and parent_metadata.get("failed_stage") == "draft"
            and parent_metadata.get("failed_segment")
        )
        if scene_resume_allowed or requested_scene_id is not None or requested_scene_order is not None:
            scene_checkpoint = self._storage.select_scene_checkpoint(
                run_id,
                scene_id=(
                    str(requested_scene_id)
                    if requested_scene_id is not None
                    else None
                ),
                scene_order=requested_scene_order,
                source_digest=(
                    str(parent_metadata.get("scene_plan_source_digest") or "")
                    or None
                ),
            )
            if (
                (requested_scene_id is not None or requested_scene_order is not None)
                and scene_checkpoint is None
            ):
                raise ValueError(
                    "Requested scene checkpoint is unavailable or not contiguous."
                )

        checkpoint_content = str(
            (
                scene_checkpoint.get("prefix_content")
                if scene_checkpoint is not None
                else parent.get("latest_content")
            )
            or ""
        )

        if not checkpoint_content.strip():

            raise ValueError(
                "Workflow run has no valid "
                "checkpoint content."
            )

        unknown_fields = (
            set(
                resume_overrides
            )
            - RESUME_OVERRIDE_FIELDS
        )

        if unknown_fields:

            joined = ", ".join(
                sorted(
                    unknown_fields
                )
            )

            raise ValueError(
                "Unsupported resume "
                "override fields: "
                + joined
            )

        request_payload = dict(
            parent["request"]
        )

        original_metadata = dict(
            request_payload.get(
                "metadata"
            )
            or {}
        )

        override_metadata = dict(
            request_overrides.get(
                "metadata"
            )
            or {}
        )

        request_payload.update(
            {
                key: value
                for key, value
                in resume_overrides.items()
                if key != "metadata"
            }
        )

        original_metadata.update(
            override_metadata
        )

        original_metadata.update(
            {
                "resumed_from_run_id": (
                    run_id
                ),
                "root_run_id": (
                    parent[
                        "root_run_id"
                    ]
                ),
                "checkpoint_content_length": (
                    len(
                        checkpoint_content
                    )
                ),
                "scene_checkpoint": (
                    {
                        key: value
                        for key, value in scene_checkpoint.items()
                        if key != "prefix_content"
                    }
                    if scene_checkpoint is not None
                    else None
                ),
            }
        )

        request_payload["metadata"] = (
            original_metadata
        )

        resume_request = (
            ChapterWorkflowRequest
            .model_validate(
                request_payload
            )
        )

        prior_rejection = (checkpoint_rejection(parent, resume_request, self._storage.get_run)
                           if scene_checkpoint is None else None)
        created = (
            self._storage.create_run(
                resume_request,
                parent_run_id=run_id,
                root_run_id=(
                    parent[
                        "root_run_id"
                    ]
                ),
            )
        )

        child_run_id = (
            created["run_id"]
        )

        checkpoint_manager = (
            CheckpointAgentManager(
                self._agent_manager,
                checkpoint_content,
                run_id,
                enabled=scene_checkpoint is None,
            )
        )

        try:

            result = await ChapterWorkflow(
                checkpoint_manager,
                grounding_service=self._grounding_service,
                consistency_service=self._consistency_service,
                scene_checkpoint=scene_checkpoint,
                prior_rejection=prior_rejection,
            ).run(
                resume_request
            )

            stored = (
                self
                ._storage
                .finalize_run(
                    child_run_id,
                    result,
                )
            )

            return self._detail(
                stored
            )

        except Exception as exc:

            self._storage.fail_run(
                child_run_id,
                str(exc),
            )

            raise

    async def reassess_state(self, run_id: str, payload: Any) -> WorkflowRunDetail:
        from app.workflows.state_reassessment import reassess_state

        return await reassess_state(self, run_id, payload)

    def get(
        self,
        run_id: str,
    ) -> WorkflowRunDetail:

        return self._detail(
            self._storage.get_run(
                run_id
            )
        )

    def list(
        self,
        *,
        user_id: str | None = None,
        novel_id: str | None = None,
        root_run_id: str | None = None,
        limit: int = 50,
    ) -> list[
        WorkflowRunSummary
    ]:

        return [
            self._summary(
                item
            )
            for item
            in self._storage.list_runs(
                user_id=user_id,
                novel_id=novel_id,
                root_run_id=(
                    root_run_id
                ),
                limit=limit,
            )
        ]

    def list_scene_revisions(
        self,
        run_id: str,
        *,
        scene_id: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        # Resolve first so a missing run is a 404 rather than an empty audit
        # response. The storage layer remains the owner of revision rows.
        self._storage.get_run(run_id)
        return self._storage.list_scene_revisions(
            run_id,
            scene_id=scene_id,
            limit=limit,
        )
