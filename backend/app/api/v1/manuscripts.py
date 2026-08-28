from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, status

from app.fact_projection.schemas import FactProjectionResponse
from app.fact_projection.service import fact_projection_service
from app.manuscripts.schemas import (
    ManuscriptAcceptRequest,
    ManuscriptAcceptResponse,
    ManuscriptChapterListResponse,
    ManuscriptChapterResponse,
    ManuscriptImportRequest,
    ManuscriptImportResponse,
    ManuscriptRevisionListResponse,
    ManuscriptRevisionResponse,
)
from app.manuscripts.service import ManuscriptService
from app.manuscripts.storage import (
    ManuscriptConflictError,
    ManuscriptNotFoundError,
)
from app.story_state.service import StoryStateService


router = APIRouter(prefix="/novels")
service = ManuscriptService()
projection_service = fact_projection_service
story_state_service: StoryStateService | None = None


def _story_state_service() -> StoryStateService:
    global story_state_service
    if story_state_service is None:
        story_state_service = StoryStateService()
    return story_state_service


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


@router.post(
    "/{novel_id}/manuscript/chapters/import-workflow",
    response_model=ManuscriptImportResponse,
    status_code=status.HTTP_201_CREATED,
)
async def import_workflow_manuscript_candidate(
    novel_id: str,
    payload: ManuscriptImportRequest,
) -> ManuscriptImportResponse:
    try:
        result = service.import_workflow_candidate(novel_id, payload)
    except ManuscriptNotFoundError as exc:
        raise _not_found(exc) from exc
    except ManuscriptConflictError as exc:
        raise _conflict(exc) from exc
    return ManuscriptImportResponse(data=result)


@router.get(
    "/{novel_id}/manuscript/chapters",
    response_model=ManuscriptChapterListResponse,
)
async def list_manuscript_chapters(
    novel_id: str,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> ManuscriptChapterListResponse:
    try:
        chapters = service.list_chapters(
            novel_id,
            limit=limit,
            offset=offset,
        )
    except ManuscriptNotFoundError as exc:
        raise _not_found(exc) from exc
    return ManuscriptChapterListResponse(data=chapters)


@router.get(
    "/{novel_id}/manuscript/chapters/{manuscript_chapter_id}",
    response_model=ManuscriptChapterResponse,
)
async def get_manuscript_chapter(
    novel_id: str,
    manuscript_chapter_id: str,
) -> ManuscriptChapterResponse:
    try:
        chapter = service.get_chapter(novel_id, manuscript_chapter_id)
    except ManuscriptNotFoundError as exc:
        raise _not_found(exc) from exc
    return ManuscriptChapterResponse(data=chapter)


@router.get(
    "/{novel_id}/manuscript/chapters/{manuscript_chapter_id}/revisions",
    response_model=ManuscriptRevisionListResponse,
)
async def list_manuscript_revisions(
    novel_id: str,
    manuscript_chapter_id: str,
    limit: int = Query(default=100, ge=1, le=500),
) -> ManuscriptRevisionListResponse:
    try:
        revisions = service.list_revisions(
            novel_id,
            manuscript_chapter_id,
            limit=limit,
        )
    except ManuscriptNotFoundError as exc:
        raise _not_found(exc) from exc
    return ManuscriptRevisionListResponse(data=revisions)


@router.get(
    "/{novel_id}/manuscript/chapters/{manuscript_chapter_id}/revisions/{revision}",
    response_model=ManuscriptRevisionResponse,
)
async def get_manuscript_revision(
    novel_id: str,
    manuscript_chapter_id: str,
    revision: int,
) -> ManuscriptRevisionResponse:
    try:
        item = service.get_revision(
            novel_id,
            manuscript_chapter_id,
            revision,
        )
    except ManuscriptNotFoundError as exc:
        raise _not_found(exc) from exc
    return ManuscriptRevisionResponse(data=item)


@router.post(
    "/{novel_id}/manuscript/chapters/{manuscript_chapter_id}"
    "/revisions/{revision}/accept",
    response_model=ManuscriptAcceptResponse,
)
async def accept_manuscript_revision(
    novel_id: str,
    manuscript_chapter_id: str,
    revision: int,
    payload: ManuscriptAcceptRequest,
) -> ManuscriptAcceptResponse:
    try:
        result = service.accept_revision(
            novel_id,
            manuscript_chapter_id,
            revision,
            payload,
        )
    except ManuscriptNotFoundError as exc:
        raise _not_found(exc) from exc
    except ManuscriptConflictError as exc:
        raise _conflict(exc) from exc
    if service.has_incomplete_fact_projections(manuscript_chapter_id):
        await projection_service.project_chapter(manuscript_chapter_id)
        result.fact_projection = service.get_fact_projection(
            novel_id,
            manuscript_chapter_id,
            revision,
        )
    if result.accepted_revision.candidate_facts:
        try:
            result.story_state_projection = (
                _story_state_service().process_revision_job(
                    novel_id,
                    manuscript_chapter_id,
                    revision,
                )
            )
        except Exception as exc:
            result.story_state_projection_error = str(exc)[:8000]
    return ManuscriptAcceptResponse(data=result)


@router.get(
    "/{novel_id}/manuscript/chapters/{manuscript_chapter_id}"
    "/revisions/{revision}/fact-projection",
    response_model=FactProjectionResponse,
)
async def get_manuscript_fact_projection(
    novel_id: str,
    manuscript_chapter_id: str,
    revision: int,
) -> FactProjectionResponse:
    try:
        result = service.get_fact_projection(
            novel_id,
            manuscript_chapter_id,
            revision,
        )
    except ManuscriptNotFoundError as exc:
        raise _not_found(exc) from exc
    return FactProjectionResponse(data=result)


@router.post(
    "/{novel_id}/manuscript/chapters/{manuscript_chapter_id}"
    "/revisions/{revision}/fact-projection/retry",
    response_model=FactProjectionResponse,
)
async def retry_manuscript_fact_projection(
    novel_id: str,
    manuscript_chapter_id: str,
    revision: int,
) -> FactProjectionResponse:
    try:
        result = await projection_service.project_revision(
            novel_id,
            manuscript_chapter_id,
            revision,
        )
    except ManuscriptNotFoundError as exc:
        raise _not_found(exc) from exc
    return FactProjectionResponse(data=result)
