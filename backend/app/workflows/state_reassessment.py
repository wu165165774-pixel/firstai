from __future__ import annotations

import hashlib
import asyncio
from typing import Any

from app.config.settings import settings
from app.manuscripts.schemas import ManuscriptRevision
from app.manuscripts.storage import ManuscriptConflictError, ManuscriptStorage
from app.story_state.schemas import ChapterStateDeltaProposal
from app.story_state.storage import StoryStateConflictError
from app.workflows.chapter_workflow import ChapterWorkflow
from app.workflows.committee import SPECIALIZED_CRITICS
from app.workflows.grounding import ChapterWorkflowGroundingService
from app.workflows.run_schemas import WorkflowStateReassessmentRequest
from app.workflows.run_service import CheckpointAgentManager
from app.workflows.schemas import ChapterWorkflowRequest


REGISTRY_FIELDS = {
    "foreshadow_changes": "foreshadow_id",
    "question_changes": "question_id",
    "thread_changes": "thread_id",
}


class ReviewOnlyCheckpointManager(CheckpointAgentManager):
    async def execute(self, *, agent_name: str, context: Any) -> Any:
        if agent_name not in {"review", *(f"critic_{name}" for name in SPECIALIZED_CRITICS)} and not (
            agent_name == "chapter" and not self._checkpoint_used
        ):
            raise ValueError("State reassessment cannot generate or rewrite prose.")
        return await super().execute(agent_name=agent_name, context=context)


class StateReassessmentWorkflow(ChapterWorkflow):
    """Trusted service-only policy, never enabled by client metadata."""

    # Preserve the accepted text's original explicit boundaries. New generation
    # budgets cannot be repaired here. Arc and book reviews still check length.
    _generates_prose = False

    def __init__(self, *args: Any, source: ManuscriptRevision, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self._source = source.model_copy(deep=True)

    async def _execute_review_with_retry(self, *args: Any, **kwargs: Any):
        steps, step, report, error = await super()._execute_review_with_retry(*args, **kwargs)
        if report is None or step is None:
            return steps, step, report, error
        # Keep the model's complete output in step.content / review_raw_history.
        # New facts and non-registry changes are not authorized by this action.
        original = self._source.story_state_proposal
        selected = {field: list(getattr(original, field, []))
                    for field in ChapterStateDeltaProposal.model_fields}
        proposed = report.story_state_proposal
        audit: dict[str, Any] = {
            "candidate_facts_policy": "preserve_source",
            "discarded_candidate_facts": [item.model_dump(mode="json") for item in report.candidate_facts],
            "discarded_non_registry_changes": {},
            "conflicting_source_registry_ids": [],
        }
        if proposed is not None:
            for field in ("character_changes", "relationship_changes", "world_changes"):
                audit["discarded_non_registry_changes"][field] = [
                    item.model_dump(mode="json") for item in getattr(proposed, field)
                ]
            for field, key in REGISTRY_FIELDS.items():
                combined = {getattr(item, key): item for item in selected[field]}
                for item in getattr(proposed, field):
                    identifier = getattr(item, key)
                    if identifier in combined and combined[identifier].after != item.after:
                        audit["conflicting_source_registry_ids"].append(identifier)
                    if identifier not in combined:
                        combined[identifier] = item
                selected[field] = list(combined.values())
        step.metadata["state_reassessment_policy"] = audit
        report = report.model_copy(update={
            "approved": report.approved and not audit["conflicting_source_registry_ids"],
            "candidate_facts": self._source.candidate_facts,
            "story_state_proposal": ChapterStateDeltaProposal(**selected) if any(selected.values()) else None,
        })
        return steps, step, report, error


def validate_reassessment_sources(
    run: dict[str, Any],
    *,
    manuscript_storage: ManuscriptStorage,
    grounding_service: ChapterWorkflowGroundingService,
    require_latest_source: bool = False,
    accepted_reassessment: ManuscriptRevision | None = None,
) -> ManuscriptRevision:
    """Recheck live sources at generation, import, and acceptance boundaries."""
    binding = run["request"].get("metadata", {}).get("state_reassessment")
    if run.get("workflow_type") != "state_reassessment" or not isinstance(binding, dict):
        raise ManuscriptConflictError("Missing trusted state reassessment binding.")
    payload = WorkflowStateReassessmentRequest.model_validate(binding["request"])
    novel_id = run["novel_id"]
    detail = manuscript_storage.get_chapter(novel_id, payload.manuscript_chapter_id)
    source = manuscript_storage.get_revision(
        novel_id, payload.manuscript_chapter_id, payload.manuscript_revision,
    )
    accepted_matches = detail.chapter.accepted_revision == binding["source_accepted_revision"]
    if accepted_reassessment is not None:
        # Only the durable orchestration rebind recovery calls this path. It
        # must identify the exact immutable candidate already accepted before
        # an interrupted cross-database operation, not just a matching body.
        report = (run.get("result") or {}).get("review_report") or {}
        accepted_matches = (
            detail.accepted == accepted_reassessment
            and detail.latest == accepted_reassessment
            and accepted_reassessment.source_workflow_run_id == run["run_id"]
            and accepted_reassessment.content == source.content
            and accepted_reassessment.candidate_facts == source.candidate_facts
            and (accepted_reassessment.story_state_proposal.model_dump(mode="json")
                 if accepted_reassessment.story_state_proposal is not None else None)
            == report.get("story_state_proposal")
        )
    if (source.source_workflow_run_id != run["parent_run_id"]
        or source.content_hash != payload.content_sha256
        or hashlib.sha256(source.content.encode("utf-8")).hexdigest() != payload.content_sha256
        or not accepted_matches):
        raise ManuscriptConflictError("State reassessment source Manuscript changed.")
    if require_latest_source and (
        detail.chapter.revision != payload.expected_manuscript_revision
        or detail.chapter.latest_revision != payload.manuscript_revision
    ):
        raise ManuscriptConflictError("State reassessment latest Manuscript revision changed.")
    request = ChapterWorkflowRequest.model_validate(run["request"])
    grounding = grounding_service.resolve(request)
    coordinates = {
        "source_project_revision": source.source_project_revision,
        "source_story_bible_revision": source.source_story_bible_revision,
        "novel_plan_revision": source.source_novel_plan_revision,
        "story_arc_id": source.source_story_arc_id,
        "story_arc_revision": source.source_story_arc_revision,
        "chapter_plan_id": source.source_chapter_plan_id,
        "chapter_plan_revision": source.source_chapter_plan_revision,
    }
    if any(grounding.metadata.get(key) != value for key, value in coordinates.items()):
        raise ManuscriptConflictError("State reassessment planning source changed.")
    plan = grounding_service.story_state_service.get_current_plan(novel_id)
    if (plan.plan_id, plan.plan.plan_revision, plan.plan_digest) != (
        payload.state_plan_id, payload.state_plan_revision, payload.state_plan_digest,
    ):
        raise ManuscriptConflictError("State reassessment Story State plan changed.")
    result = run.get("result") or {}
    if result:
        report = result.get("review_report")
        if (result.get("final_content") != source.content
            or (report is None and result.get("quality_gate_passed"))
            or (report is not None and report.get("candidate_facts", []) != [
                item.model_dump(mode="json") for item in source.candidate_facts
            ])):
            raise ManuscriptConflictError("State reassessment changed prose or source facts.")
        proposal = (report or {}).get("story_state_proposal") or {}
        original = source.story_state_proposal
        for field in ("character_changes", "relationship_changes", "world_changes"):
            if report is not None and proposal.get(field, []) != [
                item.model_dump(mode="json") for item in getattr(original, field, [])
            ]:
                raise ManuscriptConflictError("State reassessment changed non-registry source state.")
        for field in REGISTRY_FIELDS:
            if report is not None and any(item.model_dump(mode="json") not in proposal.get(field, [])
                   for item in getattr(original, field, [])):
                raise ManuscriptConflictError("State reassessment removed an original registry transition.")
        for field in ("story_state_source_digest", "accepted_manuscript_chapter_ids", "accepted_manuscript_revisions"):
            if result.get("metadata", {}).get(field) != grounding.metadata.get(field):
                raise ManuscriptConflictError("State reassessment prior accepted state changed.")
    return source


async def reassess_state(
    service: Any, run_id: str, payload: WorkflowStateReassessmentRequest,
):
    """Create a fresh reviewed candidate, without import/accept/projection."""
    parent = service._storage.get_run(run_id)
    if (parent["execution_status"] != "succeeded" or not parent["quality_gate_passed"]
        or parent["workflow_type"] != "chapter_production"):
        raise ValueError("State reassessment requires a successful original production run.")
    source = service._grounding_service.manuscript_storage.get_revision(
        parent["novel_id"], payload.manuscript_chapter_id, payload.manuscript_revision,
    )
    original = ChapterWorkflowRequest.model_validate(parent["request"])
    if original.metadata.get("generation_target") == "book_revision":
        raise ValueError("Book revision candidates must retain their dedicated branch workflow.")
    binding = {"request": payload.model_dump(mode="json"),
               "source_accepted_revision": service._grounding_service.manuscript_storage.get_chapter(
                   parent["novel_id"], payload.manuscript_chapter_id,
               ).chapter.accepted_revision}
    request = original.model_copy(update={
        "provider": "deepseek", "model": settings.deepseek_model,
        "auto_rewrite": False, "max_revision_rounds": 0, "review_retry_attempts": 0,
        # Structured extraction must emit the actual JSON rather than spend
        # its completion budget on hidden thinking (verified live failure).
        "review_reasoning_effort": "none", "review_max_tokens": 8000,
        "metadata": {**original.metadata, "state_reassessment": binding},
    })
    proposed_run = {"workflow_type": "state_reassessment", "parent_run_id": run_id,
                    "novel_id": parent["novel_id"], "request": request.model_dump(mode="json")}
    validate_reassessment_sources(
        proposed_run, manuscript_storage=service._grounding_service.manuscript_storage,
        grounding_service=service._grounding_service, require_latest_source=True,
    )
    if source.content != parent.get("latest_content"):
        raise ValueError("Source Manuscript is not the exact successful workflow checkpoint.")
    created, owned = service._storage.claim_state_reassessment(
        request, parent_run_id=run_id, root_run_id=parent["root_run_id"], attempt=payload.attempt,
    )
    if not owned:
        return service._detail(created)
    result = None
    try:
        result = await asyncio.wait_for(StateReassessmentWorkflow(
            ReviewOnlyCheckpointManager(service._agent_manager, source.content, run_id),
            grounding_service=service._grounding_service,
            consistency_service=service._consistency_service, source=source,
        ).run(request), timeout=180)
        if result.final_content != source.content:
            raise ValueError("State reassessment must preserve exact source prose.")
        result.metadata["state_reassessment"] = binding
        completed = {**proposed_run, "result": result.model_dump(mode="json")}
        validate_reassessment_sources(
            completed, manuscript_storage=service._grounding_service.manuscript_storage,
            grounding_service=service._grounding_service, require_latest_source=True,
        )
        if result.quality_gate_passed:
            try:
                service._grounding_service.story_state_service.validate_proposal(
                    parent["novel_id"], content=source.content,
                    chapter_number=service._grounding_service.manuscript_storage.get_chapter(
                        parent["novel_id"], payload.manuscript_chapter_id,
                    ).chapter.chapter_number,
                    proposal=result.review_report.story_state_proposal,
                    candidate_facts=source.candidate_facts,
                )
            except (ValueError, StoryStateConflictError) as exc:
                result.quality_gate_passed = False
                result.status = "review_required"
                result.metadata["state_reassessment_validation_error"] = str(exc)
        return service._detail(service._storage.finalize_run(created["run_id"], result))
    except Exception as exc:
        if result is not None:
            # Preserve paid-for raw review and usage even when live sources
            # drift after inference. It must never become an importable run.
            result.quality_gate_passed = False
            result.status = "review_required"
            result.metadata["state_reassessment_validation_error"] = str(exc)
            service._storage.finalize_run(created["run_id"], result)
        service._storage.fail_run(created["run_id"], str(exc))
        raise
