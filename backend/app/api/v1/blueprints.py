from __future__ import annotations

from fastapi import APIRouter, Header, HTTPException, Query, status

from app.blueprints.schemas import (
    BlueprintAcceptRequest,
    BlueprintAcceptanceImpactResponse,
    BlueprintArcBatchGenerateRequest,
    BlueprintArcBatchGenerateResponse,
    BlueprintArcCandidateListResponse,
    BlueprintArcCandidateRestoreResponse,
    BlueprintArcCandidateUpdateRequest,
    BlueprintArcCandidateUpdateResponse,
    BlueprintCandidateDiffResponse,
    BlueprintCandidateRestoreRequest,
    BlueprintCandidateRevisionListResponse,
    BlueprintCandidateRevisionResponse,
    BlueprintFullBookCompilationRequest,
    BlueprintFullBookCompilationResponse,
    BlueprintFullBookAcceptRequest,
    BlueprintFullBookAcceptResponse,
    BlueprintFullBookValidationResponse,
    BlueprintCandidateUpdateRequest,
    BlueprintChapterBatchGenerateRequest,
    BlueprintChapterBatchGenerateResponse,
    BlueprintChapterCandidateListResponse,
    BlueprintChapterCandidateRestoreResponse,
    BlueprintChapterCandidateUpdateRequest,
    BlueprintChapterCandidateUpdateResponse,
    BlueprintGenerateRequest,
    BlueprintRunControlRequest,
    BlueprintRunCreateResponse,
    BlueprintRunListResponse,
    BlueprintRunResponse,
    BlueprintPlanningCandidateDiffResponse,
    BlueprintSemanticAdvisoryRequest,
    BlueprintSemanticAdvisoryResponse,
)
from app.blueprints.critic_advisory import (
    BlueprintCriticAdvisoryError,
    BlueprintCriticAdvisoryRequest,
    BlueprintCriticAdvisoryResponse,
)
from app.blueprints.service import (
    BlueprintBriefNotReadyError,
    BlueprintCandidateValidationError,
    BlueprintCoverageGateError,
    BlueprintOwnerConflictError,
    BlueprintRunService,
    BlueprintSourceStaleError,
)
from app.blueprints.storage import (
    BlueprintRunConflictError,
    BlueprintRunNotFoundError,
)
from app.novels.storage import NovelProjectNotFoundError
from app.planner.parser import PlannerOutputError
from app.story_bible_generation.parser import StoryBibleOutputError
from app.story_bible_generation.grounding_review import (
    StoryBibleGroundingReviewError,
)


router = APIRouter(prefix="/novels/{novel_id}/blueprints")
service: BlueprintRunService | None = None


def _service() -> BlueprintRunService:
    global service
    if service is None:
        service = BlueprintRunService()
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


@router.post(
    "/runs",
    response_model=BlueprintRunCreateResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_blueprint_run(
    novel_id: str,
    payload: BlueprintGenerateRequest,
    idempotency_key: str | None = Header(
        default=None,
        alias="Idempotency-Key",
        max_length=256,
    ),
) -> BlueprintRunCreateResponse:
    try:
        result = _service().create(
            novel_id,
            payload,
            idempotency_key=idempotency_key,
        )
    except NovelProjectNotFoundError as exc:
        raise _not_found(exc) from exc
    except (
        BlueprintBriefNotReadyError,
        BlueprintOwnerConflictError,
        BlueprintRunConflictError,
    ) as exc:
        raise _conflict(exc) from exc
    return BlueprintRunCreateResponse(data=result)


@router.get(
    "/runs",
    response_model=BlueprintRunListResponse,
)
async def list_blueprint_runs(
    novel_id: str,
    user_id: str = Query(min_length=1, max_length=128),
    limit: int = Query(default=100, ge=1, le=500),
) -> BlueprintRunListResponse:
    try:
        runs = _service().list(
            novel_id,
            user_id,
            limit=limit,
        )
    except NovelProjectNotFoundError as exc:
        raise _not_found(exc) from exc
    return BlueprintRunListResponse(data=runs)


@router.get(
    "/runs/{run_id}",
    response_model=BlueprintRunResponse,
)
async def get_blueprint_run(
    novel_id: str,
    run_id: str,
    user_id: str = Query(min_length=1, max_length=128),
) -> BlueprintRunResponse:
    try:
        run = _service().get(novel_id, run_id, user_id)
    except (
        NovelProjectNotFoundError,
        BlueprintRunNotFoundError,
    ) as exc:
        raise _not_found(exc) from exc
    return BlueprintRunResponse(data=run)


@router.get(
    "/runs/{run_id}/candidate/story-arcs",
    response_model=BlueprintArcCandidateListResponse,
)
async def list_blueprint_arc_candidates(
    novel_id: str,
    run_id: str,
    user_id: str = Query(min_length=1, max_length=128),
    compilation_revision: int | None = Query(default=None, ge=1),
) -> BlueprintArcCandidateListResponse:
    try:
        items = _service().list_arc_candidates(
            novel_id,
            run_id,
            user_id,
            compilation_revision=compilation_revision,
        )
    except (
        NovelProjectNotFoundError,
        BlueprintRunNotFoundError,
    ) as exc:
        raise _not_found(exc) from exc
    return BlueprintArcCandidateListResponse(data=items)


@router.get(
    (
        "/runs/{run_id}/candidate/story-arcs/"
        "{volume_number}/{arc_number}/revisions"
    ),
    response_model=BlueprintArcCandidateListResponse,
)
async def list_blueprint_arc_candidate_history(
    novel_id: str,
    run_id: str,
    volume_number: int,
    arc_number: int,
    user_id: str = Query(min_length=1, max_length=128),
    compilation_revision: int = Query(ge=1),
) -> BlueprintArcCandidateListResponse:
    try:
        items = _service().list_arc_candidate_history(
            novel_id,
            run_id,
            user_id,
            compilation_revision=compilation_revision,
            volume_number=volume_number,
            arc_number=arc_number,
        )
    except (
        NovelProjectNotFoundError,
        BlueprintRunNotFoundError,
    ) as exc:
        raise _not_found(exc) from exc
    return BlueprintArcCandidateListResponse(data=items)


@router.patch(
    (
        "/runs/{run_id}/candidate/story-arcs/"
        "{volume_number}/{arc_number}"
    ),
    response_model=BlueprintArcCandidateUpdateResponse,
)
async def update_blueprint_arc_candidate(
    novel_id: str,
    run_id: str,
    volume_number: int,
    arc_number: int,
    payload: BlueprintArcCandidateUpdateRequest,
    compilation_revision: int = Query(ge=1),
) -> BlueprintArcCandidateUpdateResponse:
    try:
        result = _service().update_arc_candidate(
            novel_id,
            run_id,
            compilation_revision=compilation_revision,
            volume_number=volume_number,
            arc_number=arc_number,
            request=payload,
        )
    except (
        NovelProjectNotFoundError,
        BlueprintRunNotFoundError,
    ) as exc:
        raise _not_found(exc) from exc
    except (
        BlueprintRunConflictError,
        BlueprintSourceStaleError,
    ) as exc:
        raise _conflict(exc) from exc
    except (BlueprintCandidateValidationError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc
    return BlueprintArcCandidateUpdateResponse(data=result)


@router.get(
    (
        "/runs/{run_id}/candidate/story-arcs/"
        "{volume_number}/{arc_number}/revisions/diff"
    ),
    response_model=BlueprintPlanningCandidateDiffResponse,
)
async def diff_blueprint_arc_candidate_history(
    novel_id: str,
    run_id: str,
    volume_number: int,
    arc_number: int,
    user_id: str = Query(min_length=1, max_length=128),
    compilation_revision: int = Query(ge=1),
    from_candidate_revision: int = Query(ge=1),
    to_candidate_revision: int = Query(ge=1),
    max_changes: int = Query(default=500, ge=1, le=2000),
) -> BlueprintPlanningCandidateDiffResponse:
    try:
        result = _service().diff_arc_candidate_revisions(
            novel_id,
            run_id,
            user_id,
            compilation_revision=compilation_revision,
            volume_number=volume_number,
            arc_number=arc_number,
            from_candidate_revision=from_candidate_revision,
            to_candidate_revision=to_candidate_revision,
            max_changes=max_changes,
        )
    except (
        NovelProjectNotFoundError,
        BlueprintRunNotFoundError,
    ) as exc:
        raise _not_found(exc) from exc
    return BlueprintPlanningCandidateDiffResponse(data=result)


@router.post(
    (
        "/runs/{run_id}/candidate/story-arcs/"
        "{volume_number}/{arc_number}/revisions/"
        "{candidate_revision}/restore"
    ),
    response_model=BlueprintArcCandidateRestoreResponse,
)
async def restore_blueprint_arc_candidate_revision(
    novel_id: str,
    run_id: str,
    volume_number: int,
    arc_number: int,
    candidate_revision: int,
    payload: BlueprintCandidateRestoreRequest,
    compilation_revision: int = Query(ge=1),
) -> BlueprintArcCandidateRestoreResponse:
    try:
        result = _service().restore_arc_candidate_revision(
            novel_id,
            run_id,
            compilation_revision=compilation_revision,
            volume_number=volume_number,
            arc_number=arc_number,
            candidate_revision=candidate_revision,
            request=payload,
        )
    except (
        NovelProjectNotFoundError,
        BlueprintRunNotFoundError,
    ) as exc:
        raise _not_found(exc) from exc
    except (
        BlueprintRunConflictError,
        BlueprintSourceStaleError,
    ) as exc:
        raise _conflict(exc) from exc
    return BlueprintArcCandidateRestoreResponse(data=result)


@router.post(
    "/runs/{run_id}/candidate/story-arcs/generate-batch",
    response_model=BlueprintArcBatchGenerateResponse,
)
async def generate_blueprint_arc_candidate_batch(
    novel_id: str,
    run_id: str,
    payload: BlueprintArcBatchGenerateRequest,
) -> BlueprintArcBatchGenerateResponse:
    try:
        result = await _service().generate_arc_candidate_batch(
            novel_id,
            run_id,
            payload,
        )
    except (
        NovelProjectNotFoundError,
        BlueprintRunNotFoundError,
    ) as exc:
        raise _not_found(exc) from exc
    except (
        BlueprintRunConflictError,
        BlueprintSourceStaleError,
    ) as exc:
        raise _conflict(exc) from exc
    except (
        BlueprintCandidateValidationError,
        PlannerOutputError,
        ValueError,
    ) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc
    return BlueprintArcBatchGenerateResponse(data=result)


@router.get(
    "/runs/{run_id}/candidate/chapters",
    response_model=BlueprintChapterCandidateListResponse,
)
async def list_blueprint_chapter_candidates(
    novel_id: str,
    run_id: str,
    user_id: str = Query(min_length=1, max_length=128),
    compilation_revision: int | None = Query(default=None, ge=1),
) -> BlueprintChapterCandidateListResponse:
    try:
        items = _service().list_chapter_candidates(
            novel_id,
            run_id,
            user_id,
            compilation_revision=compilation_revision,
        )
    except (
        NovelProjectNotFoundError,
        BlueprintRunNotFoundError,
    ) as exc:
        raise _not_found(exc) from exc
    return BlueprintChapterCandidateListResponse(data=items)


@router.get(
    (
        "/runs/{run_id}/candidate/chapters/"
        "{chapter_number}/revisions"
    ),
    response_model=BlueprintChapterCandidateListResponse,
)
async def list_blueprint_chapter_candidate_history(
    novel_id: str,
    run_id: str,
    chapter_number: int,
    user_id: str = Query(min_length=1, max_length=128),
    compilation_revision: int = Query(ge=1),
) -> BlueprintChapterCandidateListResponse:
    try:
        items = _service().list_chapter_candidate_history(
            novel_id,
            run_id,
            user_id,
            compilation_revision=compilation_revision,
            chapter_number=chapter_number,
        )
    except (
        NovelProjectNotFoundError,
        BlueprintRunNotFoundError,
    ) as exc:
        raise _not_found(exc) from exc
    return BlueprintChapterCandidateListResponse(data=items)


@router.patch(
    "/runs/{run_id}/candidate/chapters/{chapter_number}",
    response_model=BlueprintChapterCandidateUpdateResponse,
)
async def update_blueprint_chapter_candidate(
    novel_id: str,
    run_id: str,
    chapter_number: int,
    payload: BlueprintChapterCandidateUpdateRequest,
    compilation_revision: int = Query(ge=1),
) -> BlueprintChapterCandidateUpdateResponse:
    try:
        result = _service().update_chapter_candidate(
            novel_id,
            run_id,
            compilation_revision=compilation_revision,
            chapter_number=chapter_number,
            request=payload,
        )
    except (
        NovelProjectNotFoundError,
        BlueprintRunNotFoundError,
    ) as exc:
        raise _not_found(exc) from exc
    except (
        BlueprintRunConflictError,
        BlueprintSourceStaleError,
    ) as exc:
        raise _conflict(exc) from exc
    except (BlueprintCandidateValidationError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc
    return BlueprintChapterCandidateUpdateResponse(data=result)


@router.get(
    (
        "/runs/{run_id}/candidate/chapters/"
        "{chapter_number}/revisions/diff"
    ),
    response_model=BlueprintPlanningCandidateDiffResponse,
)
async def diff_blueprint_chapter_candidate_history(
    novel_id: str,
    run_id: str,
    chapter_number: int,
    user_id: str = Query(min_length=1, max_length=128),
    compilation_revision: int = Query(ge=1),
    from_candidate_revision: int = Query(ge=1),
    to_candidate_revision: int = Query(ge=1),
    max_changes: int = Query(default=500, ge=1, le=2000),
) -> BlueprintPlanningCandidateDiffResponse:
    try:
        result = _service().diff_chapter_candidate_revisions(
            novel_id,
            run_id,
            user_id,
            compilation_revision=compilation_revision,
            chapter_number=chapter_number,
            from_candidate_revision=from_candidate_revision,
            to_candidate_revision=to_candidate_revision,
            max_changes=max_changes,
        )
    except (
        NovelProjectNotFoundError,
        BlueprintRunNotFoundError,
    ) as exc:
        raise _not_found(exc) from exc
    return BlueprintPlanningCandidateDiffResponse(data=result)


@router.post(
    (
        "/runs/{run_id}/candidate/chapters/"
        "{chapter_number}/revisions/{candidate_revision}/restore"
    ),
    response_model=BlueprintChapterCandidateRestoreResponse,
)
async def restore_blueprint_chapter_candidate_revision(
    novel_id: str,
    run_id: str,
    chapter_number: int,
    candidate_revision: int,
    payload: BlueprintCandidateRestoreRequest,
    compilation_revision: int = Query(ge=1),
) -> BlueprintChapterCandidateRestoreResponse:
    try:
        result = _service().restore_chapter_candidate_revision(
            novel_id,
            run_id,
            compilation_revision=compilation_revision,
            chapter_number=chapter_number,
            candidate_revision=candidate_revision,
            request=payload,
        )
    except (
        NovelProjectNotFoundError,
        BlueprintRunNotFoundError,
    ) as exc:
        raise _not_found(exc) from exc
    except (
        BlueprintRunConflictError,
        BlueprintSourceStaleError,
    ) as exc:
        raise _conflict(exc) from exc
    return BlueprintChapterCandidateRestoreResponse(data=result)


@router.post(
    "/runs/{run_id}/candidate/chapters/generate-batch",
    response_model=BlueprintChapterBatchGenerateResponse,
)
async def generate_blueprint_chapter_candidate_batch(
    novel_id: str,
    run_id: str,
    payload: BlueprintChapterBatchGenerateRequest,
) -> BlueprintChapterBatchGenerateResponse:
    try:
        result = await _service().generate_chapter_candidate_batch(
            novel_id,
            run_id,
            payload,
        )
    except (
        NovelProjectNotFoundError,
        BlueprintRunNotFoundError,
    ) as exc:
        raise _not_found(exc) from exc
    except (
        BlueprintRunConflictError,
        BlueprintSourceStaleError,
    ) as exc:
        raise _conflict(exc) from exc
    except (
        BlueprintCandidateValidationError,
        PlannerOutputError,
        ValueError,
    ) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc
    return BlueprintChapterBatchGenerateResponse(data=result)


@router.get(
    "/runs/{run_id}/candidate/impact",
    response_model=BlueprintAcceptanceImpactResponse,
)
async def get_blueprint_acceptance_impact(
    novel_id: str,
    run_id: str,
    user_id: str = Query(min_length=1, max_length=128),
) -> BlueprintAcceptanceImpactResponse:
    try:
        impact = _service().acceptance_impact(
            novel_id,
            run_id,
            user_id,
        )
    except (
        NovelProjectNotFoundError,
        BlueprintRunNotFoundError,
    ) as exc:
        raise _not_found(exc) from exc
    return BlueprintAcceptanceImpactResponse(data=impact)


@router.get(
    "/runs/{run_id}/candidate/full-book-compilation",
    response_model=BlueprintFullBookCompilationResponse,
)
async def compile_blueprint_full_book(
    novel_id: str,
    run_id: str,
    user_id: str = Query(min_length=1, max_length=128),
    preferred_arc_chapter_count: int = Query(default=8, ge=2, le=50),
    fallback_chapter_word_count: int = Query(
        default=3000,
        ge=500,
        le=100000,
    ),
    tolerance_ratio: float = Query(default=0.05, ge=0.0, le=0.25),
) -> BlueprintFullBookCompilationResponse:
    try:
        compilation = _service().compile_full_book(
            novel_id,
            run_id,
            user_id,
            preferred_arc_chapter_count=preferred_arc_chapter_count,
            fallback_chapter_word_count=fallback_chapter_word_count,
            tolerance_ratio=tolerance_ratio,
        )
    except (
        NovelProjectNotFoundError,
        BlueprintRunNotFoundError,
    ) as exc:
        raise _not_found(exc) from exc
    except (
        BlueprintRunConflictError,
        BlueprintSourceStaleError,
    ) as exc:
        raise _conflict(exc) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc
    return BlueprintFullBookCompilationResponse(data=compilation)


@router.post(
    "/runs/{run_id}/candidate/full-book-compilation",
    response_model=BlueprintRunResponse,
)
async def save_blueprint_full_book_compilation(
    novel_id: str,
    run_id: str,
    payload: BlueprintFullBookCompilationRequest,
) -> BlueprintRunResponse:
    try:
        run = _service().save_full_book_compilation(
            novel_id,
            run_id,
            payload,
        )
    except (
        NovelProjectNotFoundError,
        BlueprintRunNotFoundError,
    ) as exc:
        raise _not_found(exc) from exc
    except (
        BlueprintRunConflictError,
        BlueprintSourceStaleError,
    ) as exc:
        raise _conflict(exc) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc
    return BlueprintRunResponse(data=run)


@router.get(
    "/runs/{run_id}/candidate/full-book-validation",
    response_model=BlueprintFullBookValidationResponse,
)
async def validate_blueprint_full_book(
    novel_id: str,
    run_id: str,
    user_id: str = Query(min_length=1, max_length=128),
) -> BlueprintFullBookValidationResponse:
    try:
        report = _service().validate_full_book_blueprint(
            novel_id,
            run_id,
            user_id,
        )
    except (
        NovelProjectNotFoundError,
        BlueprintRunNotFoundError,
    ) as exc:
        raise _not_found(exc) from exc
    except BlueprintRunConflictError as exc:
        raise _conflict(exc) from exc
    return BlueprintFullBookValidationResponse(data=report)


@router.post(
    "/runs/{run_id}/accept-full-book",
    response_model=BlueprintFullBookAcceptResponse,
)
async def accept_blueprint_full_book(
    novel_id: str,
    run_id: str,
    payload: BlueprintFullBookAcceptRequest,
) -> BlueprintFullBookAcceptResponse:
    try:
        result = _service().accept_full_book(
            novel_id,
            run_id,
            payload,
        )
    except (
        NovelProjectNotFoundError,
        BlueprintRunNotFoundError,
    ) as exc:
        raise _not_found(exc) from exc
    except (
        BlueprintCoverageGateError,
        BlueprintOwnerConflictError,
        BlueprintRunConflictError,
        BlueprintSourceStaleError,
    ) as exc:
        raise _conflict(exc) from exc
    except (
        BlueprintCandidateValidationError,
        PlannerOutputError,
        ValueError,
    ) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc
    return BlueprintFullBookAcceptResponse(data=result)


@router.get(
    "/runs/{run_id}/candidate/revisions",
    response_model=BlueprintCandidateRevisionListResponse,
)
async def list_blueprint_candidate_revisions(
    novel_id: str,
    run_id: str,
    user_id: str = Query(min_length=1, max_length=128),
    limit: int = Query(default=100, ge=1, le=500),
) -> BlueprintCandidateRevisionListResponse:
    try:
        revisions = _service().list_candidate_revisions(
            novel_id,
            run_id,
            user_id,
            limit=limit,
        )
    except (
        NovelProjectNotFoundError,
        BlueprintRunNotFoundError,
    ) as exc:
        raise _not_found(exc) from exc
    return BlueprintCandidateRevisionListResponse(data=revisions)


@router.get(
    "/runs/{run_id}/candidate/revisions/diff",
    response_model=BlueprintCandidateDiffResponse,
)
async def diff_blueprint_candidate_revisions(
    novel_id: str,
    run_id: str,
    user_id: str = Query(min_length=1, max_length=128),
    from_candidate_revision: int = Query(ge=1),
    to_candidate_revision: int = Query(ge=1),
    max_changes: int = Query(default=500, ge=1, le=2000),
) -> BlueprintCandidateDiffResponse:
    try:
        diff = _service().diff_candidate_revisions(
            novel_id,
            run_id,
            user_id,
            from_candidate_revision=from_candidate_revision,
            to_candidate_revision=to_candidate_revision,
            max_changes=max_changes,
        )
    except (
        NovelProjectNotFoundError,
        BlueprintRunNotFoundError,
    ) as exc:
        raise _not_found(exc) from exc
    return BlueprintCandidateDiffResponse(data=diff)


@router.get(
    "/runs/{run_id}/candidate/revisions/{candidate_revision}",
    response_model=BlueprintCandidateRevisionResponse,
)
async def get_blueprint_candidate_revision(
    novel_id: str,
    run_id: str,
    candidate_revision: int,
    user_id: str = Query(min_length=1, max_length=128),
) -> BlueprintCandidateRevisionResponse:
    try:
        revision = _service().get_candidate_revision(
            novel_id,
            run_id,
            user_id,
            candidate_revision,
        )
    except (
        NovelProjectNotFoundError,
        BlueprintRunNotFoundError,
    ) as exc:
        raise _not_found(exc) from exc
    return BlueprintCandidateRevisionResponse(data=revision)


@router.post(
    (
        "/runs/{run_id}/candidate/revisions/"
        "{candidate_revision}/restore"
    ),
    response_model=BlueprintRunResponse,
)
async def restore_blueprint_candidate_revision(
    novel_id: str,
    run_id: str,
    candidate_revision: int,
    payload: BlueprintCandidateRestoreRequest,
) -> BlueprintRunResponse:
    try:
        run = _service().restore_candidate_revision(
            novel_id,
            run_id,
            candidate_revision,
            payload,
        )
    except (
        NovelProjectNotFoundError,
        BlueprintRunNotFoundError,
    ) as exc:
        raise _not_found(exc) from exc
    except BlueprintCandidateValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc
    except (
        BlueprintRunConflictError,
        BlueprintSourceStaleError,
    ) as exc:
        raise _conflict(exc) from exc
    return BlueprintRunResponse(data=run)


@router.patch(
    "/runs/{run_id}/candidate",
    response_model=BlueprintRunResponse,
)
async def update_blueprint_candidate(
    novel_id: str,
    run_id: str,
    payload: BlueprintCandidateUpdateRequest,
) -> BlueprintRunResponse:
    try:
        run = _service().update_candidate(novel_id, run_id, payload)
    except (
        NovelProjectNotFoundError,
        BlueprintRunNotFoundError,
    ) as exc:
        raise _not_found(exc) from exc
    except BlueprintCandidateValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc
    except (
        BlueprintRunConflictError,
        BlueprintSourceStaleError,
    ) as exc:
        raise _conflict(exc) from exc
    return BlueprintRunResponse(data=run)


@router.post(
    "/runs/{run_id}/revalidate",
    response_model=BlueprintRunResponse,
)
async def revalidate_blueprint_candidate(
    novel_id: str,
    run_id: str,
    payload: BlueprintRunControlRequest,
) -> BlueprintRunResponse:
    try:
        run = _service().revalidate(novel_id, run_id, payload)
    except (
        NovelProjectNotFoundError,
        BlueprintRunNotFoundError,
    ) as exc:
        raise _not_found(exc) from exc
    except BlueprintCandidateValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc
    except (
        BlueprintRunConflictError,
        BlueprintSourceStaleError,
    ) as exc:
        raise _conflict(exc) from exc
    return BlueprintRunResponse(data=run)


@router.post(
    "/runs/{run_id}/candidate/coverage-advisory",
    response_model=BlueprintSemanticAdvisoryResponse,
)
async def run_blueprint_semantic_coverage_advisory(
    novel_id: str,
    run_id: str,
    payload: BlueprintSemanticAdvisoryRequest,
) -> BlueprintSemanticAdvisoryResponse:
    try:
        report = await _service().semantic_coverage_advisory(
            novel_id,
            run_id,
            payload,
        )
    except (
        NovelProjectNotFoundError,
        BlueprintRunNotFoundError,
    ) as exc:
        raise _not_found(exc) from exc
    except (
        BlueprintRunConflictError,
        BlueprintSourceStaleError,
    ) as exc:
        raise _conflict(exc) from exc
    return BlueprintSemanticAdvisoryResponse(data=report)


@router.post(
    "/runs/{run_id}/candidate/critic-advisory",
    response_model=BlueprintCriticAdvisoryResponse,
)
async def run_blueprint_critic_coverage_advisory(
    novel_id: str,
    run_id: str,
    payload: BlueprintCriticAdvisoryRequest,
) -> BlueprintCriticAdvisoryResponse:
    try:
        report = await _service().coverage_critic_advisory(
            novel_id,
            run_id,
            payload,
        )
    except (
        NovelProjectNotFoundError,
        BlueprintRunNotFoundError,
    ) as exc:
        raise _not_found(exc) from exc
    except (
        BlueprintRunConflictError,
        BlueprintSourceStaleError,
    ) as exc:
        raise _conflict(exc) from exc
    except BlueprintCriticAdvisoryError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc
    return BlueprintCriticAdvisoryResponse(data=report)


@router.post(
    "/runs/{run_id}/resume",
    response_model=BlueprintRunResponse,
)
async def resume_blueprint_run(
    novel_id: str,
    run_id: str,
    payload: BlueprintRunControlRequest,
) -> BlueprintRunResponse:
    try:
        run = await _service().resume(novel_id, run_id, payload)
    except (
        NovelProjectNotFoundError,
        BlueprintRunNotFoundError,
    ) as exc:
        raise _not_found(exc) from exc
    except (
        BlueprintRunConflictError,
        BlueprintSourceStaleError,
    ) as exc:
        raise _conflict(exc) from exc
    except BlueprintCandidateValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc
    except (
        StoryBibleOutputError,
        PlannerOutputError,
        StoryBibleGroundingReviewError,
    ) as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc
    return BlueprintRunResponse(data=run)


@router.post(
    "/runs/{run_id}/accept",
    response_model=BlueprintRunResponse,
)
async def accept_blueprint_run(
    novel_id: str,
    run_id: str,
    payload: BlueprintAcceptRequest,
) -> BlueprintRunResponse:
    try:
        run = _service().accept(novel_id, run_id, payload)
    except (
        NovelProjectNotFoundError,
        BlueprintRunNotFoundError,
    ) as exc:
        raise _not_found(exc) from exc
    except (
        BlueprintCoverageGateError,
        BlueprintRunConflictError,
        BlueprintSourceStaleError,
    ) as exc:
        raise _conflict(exc) from exc
    return BlueprintRunResponse(data=run)


@router.post(
    "/runs/{run_id}/cancel",
    response_model=BlueprintRunResponse,
)
async def cancel_blueprint_run(
    novel_id: str,
    run_id: str,
    payload: BlueprintRunControlRequest,
) -> BlueprintRunResponse:
    try:
        run = _service().cancel(novel_id, run_id, payload)
    except (
        NovelProjectNotFoundError,
        BlueprintRunNotFoundError,
    ) as exc:
        raise _not_found(exc) from exc
    except BlueprintRunConflictError as exc:
        raise _conflict(exc) from exc
    return BlueprintRunResponse(data=run)
