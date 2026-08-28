from __future__ import annotations

from fastapi import APIRouter, HTTPException, status

from app.novels.storage import (
    NovelEntityReferenceError,
    NovelProjectNotFoundError,
    NovelRevisionConflictError,
)
from app.story_bible_generation.parser import StoryBibleOutputError
from app.story_bible_generation.schemas import (
    StoryBibleAcceptRequest,
    StoryBibleAcceptResponse,
    StoryBibleGenerateRequest,
    StoryBibleGenerateResponse,
)
from app.story_bible_generation.service import (
    StoryBibleAcceptanceConflictError,
    StoryBibleGenerationService,
)


router = APIRouter(prefix="/novels/{novel_id}/story-bible")
service = StoryBibleGenerationService()


@router.post("/generate", response_model=StoryBibleGenerateResponse)
async def generate_story_bible_candidate(
    novel_id: str,
    payload: StoryBibleGenerateRequest,
) -> StoryBibleGenerateResponse:
    try:
        result = await service.generate(novel_id, payload)
    except NovelProjectNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except StoryBibleOutputError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc
    return StoryBibleGenerateResponse(data=result)


@router.post("/accept", response_model=StoryBibleAcceptResponse)
async def accept_story_bible_candidate(
    novel_id: str,
    payload: StoryBibleAcceptRequest,
) -> StoryBibleAcceptResponse:
    try:
        result = service.accept(novel_id, payload)
    except NovelProjectNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except (
        StoryBibleAcceptanceConflictError,
        NovelRevisionConflictError,
        NovelEntityReferenceError,
    ) as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    return StoryBibleAcceptResponse(data=result)
