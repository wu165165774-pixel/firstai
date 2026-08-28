from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, status

from app.book_edition.schemas import (
    BookEditionCreateRequest,
    BookEditionCreateResponse,
    BookEditionListResponse,
    BookEditionResponse,
)
from app.book_edition.service import BookEditionReviewRequiredError, BookEditionService
from app.book_edition.storage import BookEditionConflictError, BookEditionNotFoundError
from app.novels.storage import NovelProjectNotFoundError


router = APIRouter(prefix="/novels")
service: BookEditionService | None = None


def _service() -> BookEditionService:
    global service
    if service is None:
        service = BookEditionService()
    return service


@router.post(
    "/{novel_id}/editions",
    response_model=BookEditionCreateResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_book_edition(
    novel_id: str,
    payload: BookEditionCreateRequest,
) -> BookEditionCreateResponse:
    try:
        edition, deduplicated = _service().create(novel_id, payload)
    except NovelProjectNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except BookEditionReviewRequiredError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "book_review_not_pass",
                "message": str(exc),
                "status": exc.review.status,
                "findings": [item.model_dump(mode="json") for item in exc.review.findings],
            },
        ) from exc
    except BookEditionConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return BookEditionCreateResponse(data=edition, deduplicated=deduplicated)


@router.get(
    "/{novel_id}/editions",
    response_model=BookEditionListResponse,
)
async def list_book_editions(
    novel_id: str,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> BookEditionListResponse:
    try:
        editions = _service().list(novel_id, limit=limit, offset=offset)
    except NovelProjectNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return BookEditionListResponse(data=editions)


@router.get(
    "/{novel_id}/editions/{edition_id}",
    response_model=BookEditionResponse,
)
async def get_book_edition(
    novel_id: str,
    edition_id: str,
) -> BookEditionResponse:
    try:
        edition = _service().get(novel_id, edition_id)
    except (NovelProjectNotFoundError, BookEditionNotFoundError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return BookEditionResponse(data=edition)

