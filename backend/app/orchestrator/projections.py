"""Readiness of the two accepted-manuscript projections, without worker imports."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any


def accepted_projection_blockers(
    story_state_status: str | None, fact_projection_status: str | None,
    *, require_state: bool = True, unsettled_facts: bool = False,
) -> list[str]:
    blockers: list[str] = []
    if ((require_state or story_state_status is not None)
            and story_state_status not in {"completed", "no_change"}):
        blockers.append(f"story_state_projection_{story_state_status or 'missing'}")
    if fact_projection_status != "completed":
        blockers.append(f"fact_projection_{fact_projection_status or 'missing'}")
    elif unsettled_facts:
        blockers.append("fact_projection_unsettled")
    return blockers


@dataclass(frozen=True)
class ProjectionReadiness:
    state_status: str | None
    fact_status: str
    blockers: tuple[str, ...]


def inspect_projections(
    manuscripts: Any, story_storage: Any, novel_id: str, chapter_id: str, revision: int,
    *, require_state: bool = True,
) -> ProjectionReadiness:
    """Include retractions from older revisions even when the latest facts are complete."""
    state = story_storage.find_projection_job(novel_id, chapter_id, revision)
    facts = manuscripts.storage.get_fact_projection(novel_id, chapter_id, revision)
    state_status = state.status if state is not None else None
    blockers = accepted_projection_blockers(
        state_status, facts.status, require_state=require_state,
        unsettled_facts=manuscripts.has_incomplete_fact_projections(chapter_id),
    )
    return ProjectionReadiness(state_status, facts.status, tuple(blockers))


def accepted_step_issue(
    manuscripts: Any, state: Any, novel_id: str, step: Any, *, require_state: bool,
) -> str | None:
    """Use the same source and projection checks before enqueue and recovery."""
    from app.manuscripts.storage import ManuscriptConflictError, ManuscriptNotFoundError

    chapter_id = step.manuscript_chapter_id
    revision = step.accepted_revision
    if step.status != "accepted" or not chapter_id or not revision:
        return "prior_chapter_not_accepted"
    try:
        manuscript = manuscripts.get_chapter(novel_id, chapter_id)
    except (ManuscriptConflictError, ManuscriptNotFoundError):
        return "prior_chapter_not_accepted"
    source = manuscript.accepted
    if (source is None or not source.is_accepted or manuscript.chapter.accepted_revision != revision
            or source.revision != revision
            or (step.workflow_run_id and source.source_workflow_run_id != step.workflow_run_id)
            or source.source_chapter_plan_id != step.chapter_plan_id
            or source.source_chapter_plan_revision != step.chapter_plan_revision
            or source.source_story_arc_id != step.arc_id
            or source.source_story_arc_revision != step.arc_revision):
        return "prior_chapter_not_accepted"
    readiness = inspect_projections(
        manuscripts, state, novel_id, chapter_id, revision,
        require_state=require_state or bool(source.candidate_facts or source.story_state_proposal),
    )
    return ", ".join(readiness.blockers) or None
