from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, model_validator

from app.story_state.schemas import StoryStateObligationIssue


BookReviewStatus = Literal["pass", "review_required", "not_ready"]
BookReviewSeverity = Literal["critical", "major", "moderate", "minor"]
BookReviewFindingHandlingStatus = Literal[
    "open",
    "acknowledged",
    "resolved",
    "wont_fix",
]
BookRevisionBranchStatus = Literal["planned"]
BookRevisionTaskStatus = Literal["ready", "blocked"]
BookRevisionAssessmentStatus = Literal[
    "awaiting_acceptance",
    "recheck_required",
    "blocked",
    "complete",
]
BookRevisionAssessmentAction = Literal[
    "refresh_book_review",
    "retry_fact_projection",
    "retry_story_state_projection",
    "run_continuity_recheck",
    "replay_story_state",
]
BookRevisionAssessmentBatchLedgerAction = Literal["run_post_acceptance_batch"]
BookRevisionAssessmentLedgerAction = (
    BookRevisionAssessmentAction | BookRevisionAssessmentBatchLedgerAction
)
BookRevisionAssessmentChapterRole = Literal["direct", "downstream"]
BookRevisionAssessmentAcceptanceStatus = Literal[
    "missing",
    "unchanged",
    "candidate_pending_acceptance",
    "branch_candidate_accepted",
    "external_change",
]


class BookReviewFinding(BaseModel):
    model_config = ConfigDict(extra="forbid")

    finding_id: str = ""
    code: str = Field(min_length=1, max_length=128)
    path: str = Field(min_length=1, max_length=256)
    severity: BookReviewSeverity
    message: str = Field(min_length=1, max_length=4000)
    observed: Any = None
    expected: Any = None
    blocking: bool = False
    handling_status: BookReviewFindingHandlingStatus = "open"
    handling_revision: int = Field(default=0, ge=0)
    handling_note: str = Field(default="", max_length=2000)
    stale: bool = False


class BookReviewChapter(BaseModel):
    model_config = ConfigDict(extra="forbid")

    chapter_number: int = Field(ge=1)
    title: str
    chapter_plan_id: str = Field(min_length=1, max_length=128)
    chapter_plan_revision: int = Field(ge=1)
    arc_id: str = Field(min_length=1, max_length=128)
    volume_number: int = Field(ge=1)
    arc_number: int = Field(ge=1)
    plan_is_stale: bool = False
    target_word_count: int = Field(default=0, ge=0)
    manuscript_chapter_id: str | None = None
    accepted_revision: int | None = Field(default=None, ge=1)
    accepted: bool = False
    actual_word_count: int = Field(default=0, ge=0)
    word_count_delta: int = 0
    quality_vector: dict[str, float] = Field(default_factory=dict)
    workflow_status: str | None = None
    committee_decision: str | None = None
    critic_failures: list[str] = Field(default_factory=list)
    committee_findings_count: int = Field(default=0, ge=0)
    review_required: bool = False


class BookReviewArc(BaseModel):
    model_config = ConfigDict(extra="forbid")

    arc_id: str = Field(min_length=1, max_length=128)
    volume_number: int = Field(ge=1)
    arc_number: int = Field(ge=1)
    title: str
    arc_revision: int = Field(ge=1)
    arc_is_stale: bool = False
    planned_chapters: int = Field(default=0, ge=0)
    accepted_chapters: int = Field(default=0, ge=0)
    target_word_count: int = Field(default=0, ge=0)
    actual_word_count: int = Field(default=0, ge=0)
    status: BookReviewStatus


class BookReviewStoryState(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["available", "no_plan"]
    plan_revision: int | None = Field(default=None, ge=1)
    snapshot_revision: int | None = Field(default=None, ge=1)
    as_of_chapter: int | None = Field(default=None, ge=1)
    through_chapter: int = Field(default=0, ge=0)
    due_count: int = Field(default=0, ge=0)
    overdue_count: int = Field(default=0, ge=0)
    issues: list[StoryStateObligationIssue] = Field(default_factory=list)


class BookReviewSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    planned_chapters: int = Field(default=0, ge=0)
    accepted_chapters: int = Field(default=0, ge=0)
    completion_ratio: float = Field(default=0.0, ge=0.0, le=1.0)
    missing_acceptance_chapters: list[int] = Field(default_factory=list)
    accepted_sequence_contiguous: bool = True
    planned_word_count: int = Field(default=0, ge=0)
    accepted_word_count: int = Field(default=0, ge=0)
    word_count_delta: int = 0
    quality_vector: dict[str, float] = Field(default_factory=dict)
    quality_evaluated_chapters: int = Field(default=0, ge=0)
    quality_missing_chapters: list[int] = Field(default_factory=list)
    review_required_chapters: list[int] = Field(default_factory=list)
    duplicate_chapter_pairs: list[str] = Field(default_factory=list)
    stale_plan_count: int = Field(default=0, ge=0)
    story_state_due_count: int = Field(default=0, ge=0)
    story_state_overdue_count: int = Field(default=0, ge=0)


class BookReview(BaseModel):
    model_config = ConfigDict(extra="forbid")

    novel_id: str
    project_revision: int = Field(ge=1)
    story_bible_revision: int = Field(ge=1)
    novel_plan_revision: int = Field(ge=1)
    novel_plan_is_stale: bool = False
    status: BookReviewStatus
    generated_at: str
    snapshot_token: str = Field(min_length=1, max_length=128)
    summary: BookReviewSummary
    story_state: BookReviewStoryState
    arcs: list[BookReviewArc] = Field(default_factory=list)
    chapters: list[BookReviewChapter] = Field(default_factory=list)
    findings: list[BookReviewFinding] = Field(default_factory=list)
    stale_findings: list[BookReviewFinding] = Field(default_factory=list)


class BookReviewResponse(BaseModel):
    code: int = 0
    message: str = "success"
    data: BookReview


class BookReviewFindingListResponse(BaseModel):
    code: int = 0
    message: str = "success"
    data: list[BookReviewFinding] = Field(default_factory=list)


class BookReviewFindingUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    snapshot_token: str = Field(min_length=1, max_length=128)
    expected_revision: int = Field(ge=0)
    status: BookReviewFindingHandlingStatus
    note: str = Field(default="", max_length=2000)


class BookReviewFindingUpdateResponse(BaseModel):
    code: int = 0
    message: str = "success"
    data: BookReviewFinding


class BookRevisionBranchChapterSource(BaseModel):
    model_config = ConfigDict(extra="forbid")

    chapter_number: int = Field(ge=1)
    manuscript_chapter_id: str = Field(min_length=1, max_length=128)
    accepted_revision: int = Field(ge=1)
    content_hash: str = Field(min_length=64, max_length=64)
    chapter_plan_id: str = Field(min_length=1, max_length=128)
    chapter_plan_revision: int = Field(ge=1)
    arc_id: str = Field(min_length=1, max_length=128)
    arc_revision: int = Field(ge=1)


class BookRevisionBranchImpact(BaseModel):
    model_config = ConfigDict(extra="forbid")

    direct_chapter_numbers: list[int] = Field(default_factory=list)
    downstream_chapter_numbers: list[int] = Field(default_factory=list)
    affected_arc_ids: list[str] = Field(default_factory=list)
    continuity_recheck_chapters: list[int] = Field(default_factory=list)
    fact_projection_recheck_chapters: list[int] = Field(default_factory=list)
    story_state_replay_from_chapter: int | None = Field(default=None, ge=1)
    planning_refresh_required: bool = False
    whole_book_review_required: bool = True
    scope_reason: str = Field(min_length=1, max_length=2000)


class BookRevisionAssessmentBlocker(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str = Field(min_length=1, max_length=128)
    message: str = Field(min_length=1, max_length=2000)
    chapter_number: int | None = Field(default=None, ge=1)


class BookRevisionChapterAssessment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    chapter_number: int = Field(ge=1)
    role: BookRevisionAssessmentChapterRole
    manuscript_chapter_id: str | None = Field(default=None, max_length=128)
    source_accepted_revision: int | None = Field(default=None, ge=1)
    source_content_hash: str | None = Field(default=None, max_length=64)
    current_accepted_revision: int | None = Field(default=None, ge=1)
    current_content_hash: str | None = Field(default=None, max_length=64)
    acceptance_status: BookRevisionAssessmentAcceptanceStatus
    branch_candidate_accepted: bool = False
    candidate_revision: int | None = Field(default=None, ge=1)
    candidate_workflow_run_id: str | None = Field(default=None, max_length=128)
    fact_projection_status: str = Field(min_length=1, max_length=64)
    story_state_projection_status: str = Field(min_length=1, max_length=64)
    continuity_recheck_status: Literal["not_required", "pending", "blocked"] = (
        "not_required"
    )
    blockers: list[BookRevisionAssessmentBlocker] = Field(default_factory=list)


class BookRevisionPostAcceptanceAssessment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    branch_id: str = Field(min_length=1, max_length=128)
    novel_id: str = Field(min_length=1, max_length=128)
    branch_status: BookRevisionBranchStatus = "planned"
    status: BookRevisionAssessmentStatus
    current_review_snapshot_token: str = Field(min_length=1, max_length=128)
    current_review_status: BookReviewStatus
    current_review_matches_branch_snapshot: bool = False
    current_review_stale: bool = False
    direct_chapter_numbers: list[int] = Field(default_factory=list)
    downstream_chapter_numbers: list[int] = Field(default_factory=list)
    branch_candidate_accepted_chapter_numbers: list[int] = Field(
        default_factory=list
    )
    candidate_pending_acceptance_chapter_numbers: list[int] = Field(
        default_factory=list
    )
    external_change_chapter_numbers: list[int] = Field(default_factory=list)
    continuity_recheck_chapter_numbers: list[int] = Field(default_factory=list)
    fact_projection_recheck_chapter_numbers: list[int] = Field(
        default_factory=list
    )
    fact_projection_pending_chapter_numbers: list[int] = Field(
        default_factory=list
    )
    story_state_replay_from_chapter: int | None = Field(default=None, ge=1)
    story_state_replay_required: bool = False
    story_state_replay_status: Literal["not_required", "pending", "blocked"] = (
        "not_required"
    )
    fact_projection_status_counts: dict[str, int] = Field(default_factory=dict)
    story_state_projection_status_counts: dict[str, int] = Field(default_factory=dict)
    chapters: list[BookRevisionChapterAssessment] = Field(default_factory=list)
    blockers: list[BookRevisionAssessmentBlocker] = Field(default_factory=list)
    recommended_actions: list[str] = Field(default_factory=list)
    candidate_only: bool = True
    writes_performed: bool = False
    assessment_digest: str = Field(min_length=64, max_length=64)
    generated_at: str


class BookRevisionPostAcceptanceAssessmentResponse(BaseModel):
    code: int = 0
    message: str = "success"
    data: BookRevisionPostAcceptanceAssessment


class BookRevisionContinuityRecheckReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    branch_id: str = Field(min_length=1, max_length=128)
    novel_id: str = Field(min_length=1, max_length=128)
    status: Literal["not_ready", "pass", "review_required", "blocked"]
    current_review_snapshot_token: str = Field(min_length=1, max_length=128)
    checked_chapter_numbers: list[int] = Field(default_factory=list)
    findings: list[BookReviewFinding] = Field(default_factory=list)
    blockers: list[BookRevisionAssessmentBlocker] = Field(default_factory=list)
    finding_count: int = Field(default=0, ge=0)
    candidate_only: bool = True
    writes_performed: bool = False
    report_digest: str = Field(min_length=64, max_length=64)
    generated_at: str


class BookRevisionContinuityRecheckReportResponse(BaseModel):
    code: int = 0
    message: str = "success"
    data: BookRevisionContinuityRecheckReport


class BookRevisionAssessmentActionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    assessment_digest: str = Field(min_length=64, max_length=64)
    action: BookRevisionAssessmentAction
    idempotency_key: str = Field(min_length=1, max_length=256)


class BookRevisionAssessmentActionResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action_id: str = Field(min_length=1, max_length=128)
    branch_id: str = Field(min_length=1, max_length=128)
    novel_id: str = Field(min_length=1, max_length=128)
    action: BookRevisionAssessmentLedgerAction
    status: Literal["processing", "completed", "failed"]
    assessment_digest: str = Field(min_length=64, max_length=64)
    idempotency_key: str = Field(min_length=1, max_length=256)
    writes_performed: bool = False
    result: dict[str, Any] = Field(default_factory=dict)
    blockers: list[BookRevisionAssessmentBlocker] = Field(default_factory=list)
    created_at: str
    completed_at: str | None = None
    idempotent: bool = False
    _checkpoint_source_digest: str | None = PrivateAttr(default=None)
    _lease_refreshed_at: str | None = PrivateAttr(default=None)


class BookRevisionAssessmentActionResponse(BaseModel):
    code: int = 0
    message: str = "success"
    data: BookRevisionAssessmentActionResult


class BookRevisionAssessmentActionListResponse(BaseModel):
    code: int = 0
    message: str = "success"
    data: list[BookRevisionAssessmentActionResult] = Field(default_factory=list)


class BookRevisionAssessmentBatchRequest(BaseModel):
    """Explicit, plan-bound confirmation for a bounded action batch.

    The confirmation is intentionally required in the request body.  It is
    not a substitute for the production authorization contract owned by the
    orchestrator; it only proves that an operator confirmed this exact,
    read-only action plan and allowlist.
    """

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    assessment_digest: str = Field(min_length=64, max_length=64)
    plan_digest: str = Field(min_length=64, max_length=64)
    actions: list[BookRevisionAssessmentAction] = Field(
        min_length=1, max_length=5
    )
    idempotency_key: str = Field(min_length=1, max_length=256)
    confirm_plan: Literal[True]

    @model_validator(mode="after")
    def validate_actions(self) -> "BookRevisionAssessmentBatchRequest":
        if len(set(self.actions)) != len(self.actions):
            raise ValueError("actions must not contain duplicates")
        return self


class BookRevisionActionAuthorizationCreateRequest(BaseModel):
    """Create a bounded authorization for one exact post-acceptance plan."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    assessment_digest: str = Field(min_length=64, max_length=64)
    plan_digest: str = Field(min_length=64, max_length=64)
    actions: list[BookRevisionAssessmentAction] = Field(
        min_length=1, max_length=5
    )
    expires_at: str = Field(min_length=1, max_length=64)
    idempotency_key: str = Field(min_length=1, max_length=256)

    @model_validator(mode="after")
    def validate_actions(self) -> "BookRevisionActionAuthorizationCreateRequest":
        if len(set(self.actions)) != len(self.actions):
            raise ValueError("actions must not contain duplicates")
        return self


class BookRevisionActionAuthorizationRevokeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    expected_revision: int = Field(ge=1)
    idempotency_key: str = Field(min_length=1, max_length=256)
    reason: str = Field(default="", max_length=2000)


class BookRevisionAuthorizedBatchRequest(BaseModel):
    """Execute the exact batch named by a dedicated branch authorization."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    authorization_id: str = Field(min_length=1, max_length=128)
    authorization_revision: int = Field(ge=1)
    assessment_digest: str = Field(min_length=64, max_length=64)
    plan_digest: str = Field(min_length=64, max_length=64)
    actions: list[BookRevisionAssessmentAction] = Field(
        min_length=1, max_length=5
    )
    idempotency_key: str = Field(min_length=1, max_length=256)

    @model_validator(mode="after")
    def validate_actions(self) -> "BookRevisionAuthorizedBatchRequest":
        if len(set(self.actions)) != len(self.actions):
            raise ValueError("actions must not contain duplicates")
        return self


class BookRevisionActionAuthorization(BaseModel):
    model_config = ConfigDict(extra="forbid")

    authorization_id: str = Field(min_length=1, max_length=128)
    branch_id: str = Field(min_length=1, max_length=128)
    novel_id: str = Field(min_length=1, max_length=128)
    revision: int = Field(ge=1)
    status: Literal["active", "revoked", "expired"]
    assessment_digest: str = Field(min_length=64, max_length=64)
    plan_digest: str = Field(min_length=64, max_length=64)
    actions: list[BookRevisionAssessmentAction] = Field(
        min_length=1, max_length=5
    )
    expires_at: str
    idempotency_key: str = Field(min_length=1, max_length=256)
    created_at: str
    updated_at: str
    revoked_at: str | None = None
    revocation_reason: str = Field(default="", max_length=2000)
    authorizes_manuscript_acceptance: Literal[False] = False


class BookRevisionActionAuthorizationCreateResponse(BaseModel):
    code: int = 0
    message: str = "success"
    data: BookRevisionActionAuthorization
    deduplicated: bool = False


class BookRevisionActionAuthorizationResponse(BaseModel):
    code: int = 0
    message: str = "success"
    data: BookRevisionActionAuthorization
    deduplicated: bool = False


class BookRevisionActionAuthorizationListResponse(BaseModel):
    code: int = 0
    message: str = "success"
    data: list[BookRevisionActionAuthorization] = Field(default_factory=list)


BookRevisionAssessmentBatchStepStatus = Literal[
    "completed", "failed", "processing", "blocked", "skipped"
]


class BookRevisionAssessmentBatchStep(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sequence: int = Field(ge=1)
    action: BookRevisionAssessmentAction
    status: BookRevisionAssessmentBatchStepStatus
    action_id: str | None = Field(default=None, max_length=128)
    assessment_digest: str = Field(min_length=64, max_length=64)
    result: dict[str, Any] = Field(default_factory=dict)
    blockers: list[BookRevisionAssessmentBlocker] = Field(default_factory=list)


class BookRevisionAssessmentBatchResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    batch_id: str = Field(min_length=1, max_length=128)
    branch_id: str = Field(min_length=1, max_length=128)
    novel_id: str = Field(min_length=1, max_length=128)
    status: Literal["processing", "completed", "failed"]
    assessment_digest: str = Field(min_length=64, max_length=64)
    latest_assessment_digest: str = Field(min_length=64, max_length=64)
    plan_digest: str = Field(min_length=64, max_length=64)
    idempotency_key: str = Field(min_length=1, max_length=256)
    actions: list[BookRevisionAssessmentAction] = Field(default_factory=list)
    steps: list[BookRevisionAssessmentBatchStep] = Field(default_factory=list)
    next_action: BookRevisionAssessmentAction | None = None
    execution_mode: Literal["manual_confirmed", "authorized"] = "manual_confirmed"
    authorization_id: str | None = Field(default=None, max_length=128)
    authorization_revision: int | None = Field(default=None, ge=1)
    candidate_only: bool = True
    manuscript_acceptance_performed: bool = False
    writes_performed: bool = False
    blockers: list[BookRevisionAssessmentBlocker] = Field(default_factory=list)
    created_at: str
    completed_at: str | None = None
    idempotent: bool = False


class BookRevisionAssessmentBatchResponse(BaseModel):
    code: int = 0
    message: str = "success"
    data: BookRevisionAssessmentBatchResult


class BookRevisionActionCoordinatorStartRequest(BaseModel):
    """Start a durable, authorization-bound, one-step-at-a-time coordinator."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    authorization_id: str = Field(min_length=1, max_length=128)
    authorization_revision: int = Field(ge=1)
    assessment_digest: str = Field(min_length=64, max_length=64)
    plan_digest: str = Field(min_length=64, max_length=64)
    actions: list[BookRevisionAssessmentAction] = Field(
        min_length=1, max_length=5
    )
    max_attempts_per_action: int = Field(default=3, ge=1, le=5)
    idempotency_key: str = Field(min_length=1, max_length=256)

    @model_validator(mode="after")
    def validate_actions(self) -> "BookRevisionActionCoordinatorStartRequest":
        if len(set(self.actions)) != len(self.actions):
            raise ValueError("actions must not contain duplicates")
        return self


class BookRevisionActionCoordinatorAdvanceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    expected_revision: int = Field(ge=1)
    idempotency_key: str = Field(min_length=1, max_length=256)


class BookRevisionActionCoordinator(BaseModel):
    model_config = ConfigDict(extra="forbid")

    coordinator_id: str = Field(min_length=1, max_length=128)
    branch_id: str = Field(min_length=1, max_length=128)
    novel_id: str = Field(min_length=1, max_length=128)
    revision: int = Field(ge=1)
    status: Literal[
        "ready", "running", "waiting", "completed", "failed", "cancelled"
    ]
    authorization_id: str = Field(min_length=1, max_length=128)
    authorization_revision: int = Field(ge=1)
    authorization_status: Literal["active", "revoked", "expired"]
    assessment_digest: str = Field(min_length=64, max_length=64)
    latest_assessment_digest: str = Field(min_length=64, max_length=64)
    plan_digest: str = Field(min_length=64, max_length=64)
    actions: list[BookRevisionAssessmentAction] = Field(
        min_length=1, max_length=5
    )
    current_action_index: int = Field(ge=0)
    current_action_attempt: int = Field(ge=0)
    max_attempts_per_action: int = Field(ge=1, le=5)
    steps: list[BookRevisionAssessmentBatchStep] = Field(default_factory=list)
    next_action: BookRevisionAssessmentAction | None = None
    writes_performed: bool = False
    candidate_only: bool = True
    manuscript_acceptance_performed: Literal[False] = False
    authorizes_manuscript_acceptance: Literal[False] = False
    blockers: list[BookRevisionAssessmentBlocker] = Field(default_factory=list)
    lease_expires_at: str | None = None
    idempotency_key: str = Field(min_length=1, max_length=256)
    created_at: str
    updated_at: str
    completed_at: str | None = None
    idempotent: bool = False
    _source_digest: str | None = PrivateAttr(default=None)
    _active_action_key: str | None = PrivateAttr(default=None)
    _lease_token: str | None = PrivateAttr(default=None)
    _last_advance_idempotency_key: str | None = PrivateAttr(default=None)


class BookRevisionActionCoordinatorCreateResponse(BaseModel):
    code: int = 0
    message: str = "success"
    data: BookRevisionActionCoordinator
    deduplicated: bool = False


class BookRevisionActionCoordinatorResponse(BaseModel):
    code: int = 0
    message: str = "success"
    data: BookRevisionActionCoordinator


class BookRevisionActionCoordinatorListResponse(BaseModel):
    code: int = 0
    message: str = "success"
    data: list[BookRevisionActionCoordinator] = Field(default_factory=list)


BookRevisionAssessmentPlanStepStatus = Literal[
    "ready",
    "processing",
    "completed",
    "blocked",
    "not_required",
]


class BookRevisionAssessmentPlanStep(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sequence: int = Field(ge=1)
    action: BookRevisionAssessmentAction
    status: BookRevisionAssessmentPlanStepStatus
    chapter_numbers: list[int] = Field(default_factory=list)
    depends_on: list[BookRevisionAssessmentAction] = Field(default_factory=list)
    latest_action_id: str | None = Field(default=None, max_length=128)
    attempt_count: int = Field(default=0, ge=0)
    blockers: list[BookRevisionAssessmentBlocker] = Field(default_factory=list)


class BookRevisionAssessmentPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    branch_id: str = Field(min_length=1, max_length=128)
    novel_id: str = Field(min_length=1, max_length=128)
    status: Literal["awaiting_acceptance", "ready", "blocked", "complete"]
    assessment_digest: str = Field(min_length=64, max_length=64)
    steps: list[BookRevisionAssessmentPlanStep] = Field(default_factory=list)
    blockers: list[BookRevisionAssessmentBlocker] = Field(default_factory=list)
    candidate_only: bool = True
    writes_performed: bool = False
    plan_digest: str = Field(min_length=64, max_length=64)
    generated_at: str


class BookRevisionAssessmentPlanResponse(BaseModel):
    code: int = 0
    message: str = "success"
    data: BookRevisionAssessmentPlan


class BookEditorialCitation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    chapter_number: int = Field(strict=True, ge=1)
    paragraph: int = Field(strict=True, ge=1)
    quote: str = Field(min_length=8, max_length=240, pattern=r"^[^\r\n]+$")


class BookEditorialRevisionRequest(BaseModel):
    """A source-bound editorial observation, separate from automated Book Review findings."""
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    snapshot_token: str = Field(min_length=1, max_length=128)
    expected_project_revision: int = Field(strict=True, ge=1)
    chapter_number: int = Field(strict=True, ge=1)
    observation: str = Field(min_length=8, max_length=800)
    citations: list[BookEditorialCitation] = Field(min_length=2, max_length=8)
    title: str = Field(default="", max_length=256)
    instruction: str = Field(min_length=4, max_length=2000)
    idempotency_key: str = Field(min_length=1, max_length=256)

    @model_validator(mode="after")
    def check_scope(self):
        positions = [(c.chapter_number, c.paragraph) for c in self.citations]
        chapters = {n for n, _ in positions}
        if (self.chapter_number not in chapters or len(chapters) < 2 or positions != sorted(set(positions))
                or any(c.quote != c.quote.strip() for c in self.citations)):
            raise ValueError("Cite distinct ordered passages from the target and at least one other chapter.")
        return self


class BookRevisionBranchCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    snapshot_token: str = Field(min_length=1, max_length=128)
    expected_project_revision: int = Field(ge=1)
    finding_ids: list[str] = Field(min_length=1, max_length=100)
    title: str = Field(default="", max_length=256)
    instruction: str = Field(default="", max_length=4000)
    idempotency_key: str = Field(min_length=1, max_length=256)


class BookRevisionBranch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    branch_id: str
    novel_id: str
    branch_number: int = Field(ge=1)
    status: BookRevisionBranchStatus = "planned"
    title: str
    instruction: str = ""
    snapshot_token: str = Field(min_length=1, max_length=128)
    project_revision: int = Field(ge=1)
    story_bible_revision: int = Field(ge=1)
    novel_plan_revision: int = Field(ge=1)
    finding_ids: list[str] = Field(default_factory=list)
    findings: list[BookReviewFinding] = Field(default_factory=list)
    source_chapters: list[BookRevisionBranchChapterSource] = Field(
        default_factory=list
    )
    impact: BookRevisionBranchImpact
    candidate_only: bool = True
    writes_performed: bool = False
    idempotency_key: str
    created_at: str
    updated_at: str


class BookRevisionBranchResponse(BaseModel):
    code: int = 0
    message: str = "success"
    data: BookRevisionBranch


class BookRevisionBranchCreateResponse(BookRevisionBranchResponse):
    deduplicated: bool = False


class BookRevisionBranchListResponse(BaseModel):
    code: int = 0
    message: str = "success"
    data: list[BookRevisionBranch] = Field(default_factory=list)


class BookRevisionTaskBlocker(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str = Field(min_length=1, max_length=128)
    message: str = Field(min_length=1, max_length=2000)


class BookRevisionTask(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: str = Field(min_length=1, max_length=128)
    branch_id: str = Field(min_length=1, max_length=128)
    chapter_number: int = Field(ge=1)
    title: str = Field(max_length=256)
    chapter_plan_id: str = Field(min_length=1, max_length=128)
    chapter_plan_revision: int = Field(ge=1)
    arc_id: str = Field(min_length=1, max_length=128)
    arc_revision: int = Field(ge=1)
    manuscript_chapter_id: str = Field(min_length=1, max_length=128)
    source_accepted_revision: int = Field(ge=1)
    source_content_hash: str = Field(min_length=64, max_length=64)
    finding_ids: list[str] = Field(default_factory=list)
    finding_codes: list[str] = Field(default_factory=list)
    editorial_paragraphs: list[int] = Field(default_factory=list)
    instruction: str = Field(min_length=1, max_length=8000)
    status: BookRevisionTaskStatus
    blockers: list[BookRevisionTaskBlocker] = Field(default_factory=list)
    workflow_metadata: dict[str, Any] = Field(default_factory=dict)

    def matches_editorial_scope(self, metadata: dict[str, Any]) -> bool:
        if "editorial_cross_chapter" not in self.finding_codes:
            return True
        from app.workflows.book_passages import PASSAGES, BookPassages

        try:
            spec = BookPassages.model_validate(metadata[PASSAGES])
        except (KeyError, ValueError):
            return False
        return (spec.task_id == self.task_id and spec.sha256 == self.source_content_hash
                and [(s.start, s.end) for s in spec.spans] == [(n, n) for n in self.editorial_paragraphs])


class BookRevisionExecutionPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    branch_id: str = Field(min_length=1, max_length=128)
    novel_id: str = Field(min_length=1, max_length=128)
    snapshot_token: str = Field(min_length=1, max_length=128)
    candidate_only: bool = True
    writes_performed: bool = False
    ready_count: int = Field(ge=0)
    blocked_count: int = Field(ge=0)
    blockers: list[BookRevisionTaskBlocker] = Field(default_factory=list)
    tasks: list[BookRevisionTask] = Field(default_factory=list)
    workflow_import_required: bool = True
    manuscript_accept_required: bool = True


class BookRevisionExecutionPlanResponse(BaseModel):
    code: int = 0
    message: str = "success"
    data: BookRevisionExecutionPlan


class BookRevisionTaskEnqueueResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    branch_id: str = Field(min_length=1, max_length=128)
    task_id: str = Field(min_length=1, max_length=128)
    workflow_run_id: str = Field(min_length=1, max_length=128)
    queue_status: str = Field(min_length=1, max_length=64)
    deduplicated: bool = False
    candidate_only: bool = True
    authority_writes_performed: bool = False
    manuscript_import_required: bool = True
    manuscript_accept_required: bool = True


class BookRevisionTaskEnqueueResponse(BaseModel):
    code: int = 0
    message: str = "success"
    data: BookRevisionTaskEnqueueResult
