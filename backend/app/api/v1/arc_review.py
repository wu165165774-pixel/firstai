from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, status

from app.arc_review.schemas import ArcReviewResponse
from app.arc_review.service import (
    ArcReviewRevisionConflictError,
    ArcReviewService,
)
from app.novels.storage import NovelProjectNotFoundError


router = APIRouter(prefix="/novels/{novel_id}/arcs")
service: ArcReviewService | None = None


def _service() -> ArcReviewService:
    global service
    if service is None:
        service = ArcReviewService()
    return service


@router.get(
    "/{arc_id}/review",
    response_model=ArcReviewResponse,
)
async def review_story_arc(
    novel_id: str,
    arc_id: str,
    expected_arc_revision: int | None = Query(default=None, ge=1),
) -> ArcReviewResponse:
    try:
        report = _service().review(
            novel_id,
            arc_id,
            expected_arc_revision=expected_arc_revision,
        )
    except NovelProjectNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except ArcReviewRevisionConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    return ArcReviewResponse(data=report)
