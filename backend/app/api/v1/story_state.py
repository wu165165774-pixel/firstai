from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, status

from app.manuscripts.storage import ManuscriptNotFoundError
from app.novels.storage import NovelProjectNotFoundError
from app.story_state.schemas import (
    ChapterStateDeltaListResponse,
    NovelStateSnapshotResponse,
    StoryStateProjectionJobListResponse,
    StoryStatePlanResponse,
    StoryStateObligationReportResponse,
    StoryStateContinuationRequest,
    StoryStateProjectionResponse,
    StoryStateScheduleRepairPreviewRequest,
    StoryStateScheduleRepairPreviewResponse,
    StoryStateScheduleRepairRequest,
)
from app.story_state.service import StoryStateService
from app.story_state.storage import (
    StoryStateConflictError,
    StoryStateNotFoundError,
)


router = APIRouter(prefix="/novels/{novel_id}/story-state")
service: StoryStateService | None = None


def _service() -> StoryStateService:
    global service
    if service is None:
        service = StoryStateService()
    return service


def _not_found(exc: Exception) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail=str(exc),
    )


def _conflict(exc: Exception) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail=str(exc),
    )


@router.get(
    "/snapshot",
    response_model=NovelStateSnapshotResponse,
)
async def get_current_story_state_snapshot(
    novel_id: str,
) -> NovelStateSnapshotResponse:
    try:
        snapshot = _service().get_current_snapshot(novel_id)
    except StoryStateNotFoundError as exc:
        raise _not_found(exc) from exc
    return NovelStateSnapshotResponse(data=snapshot)


@router.get(
    "/plan",
    response_model=StoryStatePlanResponse,
)
async def get_current_story_state_plan(
    novel_id: str,
) -> StoryStatePlanResponse:
    try:
        plan = _service().get_current_plan(novel_id)
    except StoryStateNotFoundError as exc:
        raise _not_found(exc) from exc
    return StoryStatePlanResponse(data=plan)


@router.get(
    "/obligations",
    response_model=StoryStateObligationReportResponse,
)
async def get_story_state_obligations(
    novel_id: str,
    as_of_chapter: int = Query(ge=1),
) -> StoryStateObligationReportResponse:
    try:
        report = _service().obligation_report(
            novel_id,
            as_of_chapter=as_of_chapter,
        )
    except StoryStateNotFoundError as exc:
        raise _not_found(exc) from exc
    return StoryStateObligationReportResponse(data=report)


@router.post("/plan/character-schedule/preview", response_model=StoryStateScheduleRepairPreviewResponse)
async def preview_character_schedule_repair(
    novel_id: str, payload: StoryStateScheduleRepairPreviewRequest,
) -> StoryStateScheduleRepairPreviewResponse:
    try:
        result = _service().preview_character_schedule_repair(novel_id, payload)
    except (StoryStateConflictError, StoryStateNotFoundError) as exc:
        raise _conflict(exc) from exc
    return StoryStateScheduleRepairPreviewResponse(data=result)


@router.post("/plan/character-schedule/accept", response_model=StoryStatePlanResponse)
async def repair_character_schedule(
    novel_id: str, payload: StoryStateScheduleRepairRequest,
) -> StoryStatePlanResponse:
    try:
        result = _service().repair_character_schedule(novel_id, payload)
    except (StoryStateConflictError, StoryStateNotFoundError) as exc:
        raise _conflict(exc) from exc
    return StoryStatePlanResponse(data=result)


@router.post(
    "/plan/continuation",
    response_model=StoryStatePlanResponse,
)
async def extend_story_state_continuation_plan(
    novel_id: str,
    payload: StoryStateContinuationRequest,
) -> StoryStatePlanResponse:
    try:
        plan = _service().persist_continuation_plan(novel_id, payload)
    except (StoryStateNotFoundError, NovelProjectNotFoundError) as exc:
        raise _not_found(exc) from exc
    except StoryStateConflictError as exc:
        raise _conflict(exc) from exc
    return StoryStatePlanResponse(data=plan)


@router.get(
    "/deltas",
    response_model=ChapterStateDeltaListResponse,
)
async def list_story_state_deltas(
    novel_id: str,
    limit: int = Query(default=500, ge=1, le=5000),
) -> ChapterStateDeltaListResponse:
    items = _service().list_deltas(novel_id, limit=limit)
    return ChapterStateDeltaListResponse(data=items)


@router.get(
    "/projections",
    response_model=StoryStateProjectionJobListResponse,
)
async def list_story_state_projections(
    novel_id: str,
    limit: int = Query(default=500, ge=1, le=5000),
) -> StoryStateProjectionJobListResponse:
    items = _service().list_projection_jobs(novel_id, limit=limit)
    return StoryStateProjectionJobListResponse(data=items)


@router.post(
    "/manuscript-chapters/{manuscript_chapter_id}"
    "/revisions/{revision}/project",
    response_model=StoryStateProjectionResponse,
)
async def project_accepted_manuscript_story_state(
    novel_id: str,
    manuscript_chapter_id: str,
    revision: int,
) -> StoryStateProjectionResponse:
    try:
        result = _service().project_revision(
            novel_id,
            manuscript_chapter_id,
            revision,
        )
    except (ManuscriptNotFoundError, StoryStateNotFoundError) as exc:
        raise _not_found(exc) from exc
    except StoryStateConflictError as exc:
        raise _conflict(exc) from exc
    return StoryStateProjectionResponse(data=result)
