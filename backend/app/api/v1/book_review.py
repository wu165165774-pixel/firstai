from __future__ import annotations

from fastapi import APIRouter, Header, HTTPException, Query, Request, status

from app.book_review.finding_storage import (
    BookReviewFindingConflictError,
    BookReviewFindingNotFoundError,
)
from app.book_review.branch_service import BookRevisionBranchService
from app.book_review.branch_storage import (
    BookRevisionAuthorizationNotFoundError,
    BookRevisionBranchConflictError,
    BookRevisionBranchNotFoundError,
    BookRevisionCoordinatorNotFoundError,
)
from app.book_review.schemas import (
    BookReviewFindingListResponse,
    BookReviewFindingUpdateRequest,
    BookReviewFindingUpdateResponse,
    BookReviewResponse,
    BookRevisionBranchCreateRequest,
    BookEditorialRevisionRequest,
    BookRevisionBranchCreateResponse,
    BookRevisionBranchListResponse,
    BookRevisionBranchResponse,
    BookRevisionExecutionPlanResponse,
    BookRevisionPostAcceptanceAssessmentResponse,
    BookRevisionAssessmentPlanResponse,
    BookRevisionContinuityRecheckReportResponse,
    BookRevisionAssessmentActionRequest,
    BookRevisionAssessmentActionResponse,
    BookRevisionAssessmentActionListResponse,
    BookRevisionAssessmentBatchRequest,
    BookRevisionAssessmentBatchResponse,
    BookRevisionActionAuthorizationCreateRequest,
    BookRevisionActionAuthorizationCreateResponse,
    BookRevisionActionAuthorizationListResponse,
    BookRevisionActionAuthorizationResponse,
    BookRevisionActionAuthorizationRevokeRequest,
    BookRevisionAuthorizedBatchRequest,
    BookRevisionActionCoordinatorStartRequest,
    BookRevisionActionCoordinatorAdvanceRequest,
    BookRevisionActionCoordinatorCreateResponse,
    BookRevisionActionCoordinatorResponse,
    BookRevisionActionCoordinatorListResponse,
    BookRevisionTaskEnqueueResponse,
)
from app.book_review.service import (
    BookReviewRevisionConflictError,
    BookReviewService,
)
from app.novels.storage import NovelProjectNotFoundError
from app.workflows.async_queue import WorkflowAdmissionError
from app.workflows.schemas import ChapterWorkflowRequest


router = APIRouter(prefix="/novels")
service: BookReviewService | None = None
branch_service: BookRevisionBranchService | None = None


def _service() -> BookReviewService:
    global service
    if service is None:
        service = BookReviewService()
    return service


def _branch_service() -> BookRevisionBranchService:
    global branch_service
    if branch_service is None:
        review_service = _service()
        branch_service = BookRevisionBranchService(
            novel_service=review_service.novel_service,
            manuscript_service=review_service.manuscript_service,
            review_service=review_service,
        )
    return branch_service


@router.get(
    "/{novel_id}/book-review",
    response_model=BookReviewResponse,
)
async def review_book(
    novel_id: str,
    expected_project_revision: int | None = Query(default=None, ge=1),
) -> BookReviewResponse:
    try:
        report = _service().review(
            novel_id,
            expected_project_revision=expected_project_revision,
        )
    except NovelProjectNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except BookReviewRevisionConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    return BookReviewResponse(data=report)


@router.get(
    "/{novel_id}/book-review/findings",
    response_model=BookReviewFindingListResponse,
)
async def list_book_review_findings(
    novel_id: str,
    snapshot_token: str | None = Query(default=None, min_length=1, max_length=128),
) -> BookReviewFindingListResponse:
    try:
        findings = _service().list_findings(
            novel_id,
            snapshot_token=snapshot_token,
        )
    except NovelProjectNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return BookReviewFindingListResponse(data=findings)


@router.patch(
    "/{novel_id}/book-review/findings/{finding_id}",
    response_model=BookReviewFindingUpdateResponse,
)
async def update_book_review_finding(
    novel_id: str,
    finding_id: str,
    payload: BookReviewFindingUpdateRequest,
) -> BookReviewFindingUpdateResponse:
    try:
        finding = _service().update_finding(
            novel_id,
            finding_id,
            snapshot_token=payload.snapshot_token,
            expected_revision=payload.expected_revision,
            status=payload.status,
            note=payload.note,
        )
    except (NovelProjectNotFoundError, BookReviewFindingNotFoundError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except BookReviewFindingConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return BookReviewFindingUpdateResponse(data=finding)


@router.post(
    "/{novel_id}/book-review/revision-branches",
    response_model=BookRevisionBranchCreateResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_book_revision_branch(
    novel_id: str,
    payload: BookRevisionBranchCreateRequest | BookEditorialRevisionRequest,
) -> BookRevisionBranchCreateResponse:
    try:
        branch, deduplicated = _branch_service().create(novel_id, payload)
    except NovelProjectNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (BookRevisionBranchConflictError, BookReviewRevisionConflictError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return BookRevisionBranchCreateResponse(
        data=branch,
        deduplicated=deduplicated,
    )


@router.get(
    "/{novel_id}/book-review/revision-branches",
    response_model=BookRevisionBranchListResponse,
)
async def list_book_revision_branches(
    novel_id: str,
) -> BookRevisionBranchListResponse:
    try:
        branches = _branch_service().list(novel_id)
    except NovelProjectNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return BookRevisionBranchListResponse(data=branches)


@router.get(
    "/{novel_id}/book-review/revision-branches/{branch_id}",
    response_model=BookRevisionBranchResponse,
)
async def get_book_revision_branch(
    novel_id: str,
    branch_id: str,
) -> BookRevisionBranchResponse:
    try:
        branch = _branch_service().get(novel_id, branch_id)
    except (NovelProjectNotFoundError, BookRevisionBranchNotFoundError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return BookRevisionBranchResponse(data=branch)


@router.get(
    "/{novel_id}/book-review/revision-branches/{branch_id}/post-acceptance-assessment",
    response_model=BookRevisionPostAcceptanceAssessmentResponse,
)
async def get_book_revision_post_acceptance_assessment(
    novel_id: str,
    branch_id: str,
) -> BookRevisionPostAcceptanceAssessmentResponse:
    try:
        assessment = _branch_service().post_acceptance_assessment(
            novel_id,
            branch_id,
        )
    except (NovelProjectNotFoundError, BookRevisionBranchNotFoundError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except BookReviewRevisionConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return BookRevisionPostAcceptanceAssessmentResponse(data=assessment)


@router.get(
    "/{novel_id}/book-review/revision-branches/{branch_id}/post-acceptance-assessment/continuity-recheck",
    response_model=BookRevisionContinuityRecheckReportResponse,
)
async def get_book_revision_continuity_recheck_report(
    novel_id: str,
    branch_id: str,
) -> BookRevisionContinuityRecheckReportResponse:
    try:
        report = _branch_service().continuity_recheck_report(
            novel_id,
            branch_id,
        )
    except (NovelProjectNotFoundError, BookRevisionBranchNotFoundError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except BookReviewRevisionConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return BookRevisionContinuityRecheckReportResponse(data=report)


@router.get(
    "/{novel_id}/book-review/revision-branches/{branch_id}/post-acceptance-assessment/action-plan",
    response_model=BookRevisionAssessmentPlanResponse,
)
async def get_book_revision_assessment_action_plan(
    novel_id: str,
    branch_id: str,
) -> BookRevisionAssessmentPlanResponse:
    try:
        plan = _branch_service().assessment_action_plan(
            novel_id,
            branch_id,
        )
    except (NovelProjectNotFoundError, BookRevisionBranchNotFoundError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except BookReviewRevisionConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return BookRevisionAssessmentPlanResponse(data=plan)


@router.get(
    "/{novel_id}/book-review/revision-branches/{branch_id}/post-acceptance-assessment/actions",
    response_model=BookRevisionAssessmentActionListResponse,
)
async def list_book_revision_assessment_actions(
    novel_id: str,
    branch_id: str,
    limit: int = Query(default=100, ge=1, le=500),
)-> BookRevisionAssessmentActionListResponse:
    try:
        limit_value = int(getattr(limit, "default", limit))
        actions = _branch_service().list_assessment_actions(
            novel_id, branch_id, limit=limit_value
        )
    except (NovelProjectNotFoundError, BookRevisionBranchNotFoundError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return BookRevisionAssessmentActionListResponse(data=actions)


@router.post(
    "/{novel_id}/book-review/revision-branches/{branch_id}/post-acceptance-assessment/actions",
    response_model=BookRevisionAssessmentActionResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def execute_book_revision_assessment_action(
    novel_id: str,
    branch_id: str,
    payload: BookRevisionAssessmentActionRequest,
) -> BookRevisionAssessmentActionResponse:
    try:
        action = await _branch_service().execute_assessment_action(
            novel_id, branch_id, payload
        )
    except (NovelProjectNotFoundError, BookRevisionBranchNotFoundError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except BookRevisionBranchConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return BookRevisionAssessmentActionResponse(data=action)


@router.post(
    "/{novel_id}/book-review/revision-branches/{branch_id}/post-acceptance-assessment/action-plan/execute",
    response_model=BookRevisionAssessmentBatchResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def execute_book_revision_assessment_action_batch(
    novel_id: str,
    branch_id: str,
    payload: BookRevisionAssessmentBatchRequest,
) -> BookRevisionAssessmentBatchResponse:
    try:
        result = await _branch_service().execute_assessment_action_batch(
            novel_id, branch_id, payload
        )
    except (NovelProjectNotFoundError, BookRevisionBranchNotFoundError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except BookRevisionBranchConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return BookRevisionAssessmentBatchResponse(data=result)


@router.post(
    "/{novel_id}/book-review/revision-branches/{branch_id}/post-acceptance-assessment/action-plan/authorizations",
    response_model=BookRevisionActionAuthorizationCreateResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_book_revision_action_authorization(
    novel_id: str,
    branch_id: str,
    payload: BookRevisionActionAuthorizationCreateRequest,
) -> BookRevisionActionAuthorizationCreateResponse:
    try:
        authorization, deduplicated = _branch_service().create_action_authorization(
            novel_id, branch_id, payload
        )
    except (NovelProjectNotFoundError, BookRevisionBranchNotFoundError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except BookRevisionBranchConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return BookRevisionActionAuthorizationCreateResponse(
        data=authorization,
        deduplicated=deduplicated,
    )


@router.get(
    "/{novel_id}/book-review/revision-branches/{branch_id}/post-acceptance-assessment/action-plan/authorizations",
    response_model=BookRevisionActionAuthorizationListResponse,
)
async def list_book_revision_action_authorizations(
    novel_id: str,
    branch_id: str,
    limit: int = Query(default=100, ge=1, le=500),
) -> BookRevisionActionAuthorizationListResponse:
    try:
        limit_value = int(getattr(limit, "default", limit))
        authorizations = _branch_service().list_action_authorizations(
            novel_id, branch_id, limit=limit_value
        )
    except (NovelProjectNotFoundError, BookRevisionBranchNotFoundError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return BookRevisionActionAuthorizationListResponse(data=authorizations)


@router.post(
    "/{novel_id}/book-review/revision-branches/{branch_id}/post-acceptance-assessment/action-plan/authorizations/{authorization_id}/revoke",
    response_model=BookRevisionActionAuthorizationResponse,
)
async def revoke_book_revision_action_authorization(
    novel_id: str,
    branch_id: str,
    authorization_id: str,
    payload: BookRevisionActionAuthorizationRevokeRequest,
) -> BookRevisionActionAuthorizationResponse:
    try:
        authorization, deduplicated = _branch_service().revoke_action_authorization(
            novel_id, branch_id, authorization_id, payload
        )
    except (
        NovelProjectNotFoundError,
        BookRevisionBranchNotFoundError,
        BookRevisionAuthorizationNotFoundError,
    ) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except BookRevisionBranchConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return BookRevisionActionAuthorizationResponse(
        data=authorization,
        deduplicated=deduplicated,
    )


@router.post(
    "/{novel_id}/book-review/revision-branches/{branch_id}/post-acceptance-assessment/coordinators",
    response_model=BookRevisionActionCoordinatorCreateResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_book_revision_action_coordinator(
    novel_id: str,
    branch_id: str,
    payload: BookRevisionActionCoordinatorStartRequest,
) -> BookRevisionActionCoordinatorCreateResponse:
    try:
        coordinator, deduplicated = _branch_service().create_action_coordinator(
            novel_id, branch_id, payload
        )
    except (
        NovelProjectNotFoundError,
        BookRevisionBranchNotFoundError,
        BookRevisionAuthorizationNotFoundError,
        BookRevisionCoordinatorNotFoundError,
    ) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except BookRevisionBranchConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return BookRevisionActionCoordinatorCreateResponse(
        data=coordinator,
        deduplicated=deduplicated,
    )


@router.get(
    "/{novel_id}/book-review/revision-branches/{branch_id}/post-acceptance-assessment/coordinators",
    response_model=BookRevisionActionCoordinatorListResponse,
)
async def list_book_revision_action_coordinators(
    novel_id: str,
    branch_id: str,
    limit: int = Query(default=100, ge=1, le=500),
) -> BookRevisionActionCoordinatorListResponse:
    try:
        coordinators = _branch_service().list_action_coordinators(
            novel_id, branch_id, limit=int(getattr(limit, "default", limit))
        )
    except (NovelProjectNotFoundError, BookRevisionBranchNotFoundError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return BookRevisionActionCoordinatorListResponse(data=coordinators)


@router.get(
    "/{novel_id}/book-review/revision-branches/{branch_id}/post-acceptance-assessment/coordinators/{coordinator_id}",
    response_model=BookRevisionActionCoordinatorResponse,
)
async def get_book_revision_action_coordinator(
    novel_id: str,
    branch_id: str,
    coordinator_id: str,
) -> BookRevisionActionCoordinatorResponse:
    try:
        coordinator = _branch_service().get_action_coordinator(
            novel_id, branch_id, coordinator_id
        )
    except (
        NovelProjectNotFoundError,
        BookRevisionBranchNotFoundError,
        BookRevisionCoordinatorNotFoundError,
    ) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return BookRevisionActionCoordinatorResponse(data=coordinator)


@router.post(
    "/{novel_id}/book-review/revision-branches/{branch_id}/post-acceptance-assessment/coordinators/{coordinator_id}/advance",
    response_model=BookRevisionActionCoordinatorResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def advance_book_revision_action_coordinator(
    novel_id: str,
    branch_id: str,
    coordinator_id: str,
    payload: BookRevisionActionCoordinatorAdvanceRequest,
) -> BookRevisionActionCoordinatorResponse:
    try:
        coordinator = await _branch_service().advance_action_coordinator(
            novel_id, branch_id, coordinator_id, payload
        )
    except (
        NovelProjectNotFoundError,
        BookRevisionBranchNotFoundError,
        BookRevisionCoordinatorNotFoundError,
        BookRevisionAuthorizationNotFoundError,
    ) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except BookRevisionBranchConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return BookRevisionActionCoordinatorResponse(data=coordinator)


@router.post(
    "/{novel_id}/book-review/revision-branches/{branch_id}/post-acceptance-assessment/action-plan/authorized-execute",
    response_model=BookRevisionAssessmentBatchResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def execute_authorized_book_revision_assessment_action_batch(
    novel_id: str,
    branch_id: str,
    payload: BookRevisionAuthorizedBatchRequest,
) -> BookRevisionAssessmentBatchResponse:
    try:
        result = await _branch_service().execute_authorized_assessment_action_batch(
            novel_id, branch_id, payload
        )
    except (
        NovelProjectNotFoundError,
        BookRevisionBranchNotFoundError,
        BookRevisionAuthorizationNotFoundError,
    ) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except BookRevisionBranchConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return BookRevisionAssessmentBatchResponse(data=result)


@router.get(
    "/{novel_id}/book-review/revision-branches/{branch_id}/execution-plan",
    response_model=BookRevisionExecutionPlanResponse,
)
async def get_book_revision_execution_plan(
    novel_id: str,
    branch_id: str,
) -> BookRevisionExecutionPlanResponse:
    try:
        plan = _branch_service().execution_plan(novel_id, branch_id)
    except (NovelProjectNotFoundError, BookRevisionBranchNotFoundError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return BookRevisionExecutionPlanResponse(data=plan)


@router.post(
    "/{novel_id}/book-review/revision-branches/{branch_id}/tasks/{task_id}/enqueue",
    response_model=BookRevisionTaskEnqueueResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def enqueue_book_revision_task(
    novel_id: str,
    branch_id: str,
    task_id: str,
    payload: ChapterWorkflowRequest,
    request: Request,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    priority: int = Header(
        default=0,
        alias="X-Workflow-Priority",
        ge=-100,
        le=100,
    ),
    max_attempts: int = Header(
        default=3,
        alias="X-Workflow-Max-Attempts",
        ge=1,
        le=10,
    ),
    retry_base_seconds: float = Header(
        default=2.0,
        alias="X-Workflow-Retry-Base-Seconds",
        ge=0.01,
        le=3600.0,
    ),
    timeout_seconds: float | None = Header(
        default=None,
        alias="X-Workflow-Timeout-Seconds",
        ge=0.1,
        le=86400.0,
    ),
) -> BookRevisionTaskEnqueueResponse:
    try:
        result = _branch_service().enqueue_task(
            novel_id,
            branch_id,
            task_id,
            payload,
            idempotency_key=idempotency_key,
            priority=priority,
            max_attempts=max_attempts,
            retry_base_seconds=retry_base_seconds,
            timeout_seconds=timeout_seconds,
        )
        from app.api.v1.workflows import _async_executor

        _async_executor(request)
    except (NovelProjectNotFoundError, BookRevisionBranchNotFoundError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except BookRevisionBranchConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except WorkflowAdmissionError as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={"code": exc.code, "message": str(exc)},
            headers={"Retry-After": str(exc.retry_after_seconds)},
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return BookRevisionTaskEnqueueResponse(data=result)
