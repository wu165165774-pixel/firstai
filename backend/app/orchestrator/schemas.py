from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.llm.schemas import ReasoningEffort
from app.workflows.attempts import DEFAULT_CHAPTER_ATTEMPTS
from app.workflows.schemas import ReviewSeverity


NovelOrchestrationStatus = Literal[
    "ready",
    "waiting_for_workflow",
    "waiting_for_acceptance",
    "paused",
    "failed",
    "completed",
]

NovelOrchestrationStepStatus = Literal[
    "pending",
    "workflow_queued",
    "candidate_ready",
    "accepted",
    "failed",
]

NovelOrchestrationRecoveryStatus = Literal[
    "ready_to_retry",
    "blocked_by_review",
    "blocked_by_stale_plan",
    "blocked_by_prior_chapter",
    "arc_review_required",
    "completed",
    "in_progress",
    "paused",
]


class OrchestrationWorkflowPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    instruction_template: str = Field(
        default=(
            "按已接受的章节规划写出第 {chapter_number} 章《{chapter_title}》"
            "完整正文，并承接此前已接受正文。"
        ),
        min_length=1,
        max_length=8000,
    )
    provider: str = Field(default="deepseek", min_length=1, max_length=128)
    model: str | None = Field(default=None, min_length=1, max_length=256)
    use_memory: bool = True
    auto_rewrite: bool = True
    max_revision_rounds: int = Field(default=2, ge=0, le=5)
    review_retry_attempts: int = Field(default=1, ge=0, le=2)
    review_retry_reasoning_effort: ReasoningEffort = "none"
    minimum_overall_score: float = Field(default=80.0, ge=0.0, le=100.0)
    minimum_dimension_score: float = Field(
        default=70.0,
        ge=0.0,
        le=100.0,
    )
    require_all_issues_resolved: bool = True
    chapter_reasoning_effort: ReasoningEffort = "low"
    review_reasoning_effort: ReasoningEffort = "medium"
    rewrite_reasoning_effort: ReasoningEffort = "none"
    chapter_temperature: float = Field(default=0.7, ge=0.0, le=2.0)
    review_temperature: float = Field(default=0.0, ge=0.0, le=2.0)
    rewrite_temperature: float = Field(default=0.5, ge=0.0, le=2.0)
    chapter_max_tokens: int = Field(default=6000, gt=0)
    review_max_tokens: int = Field(default=3600, gt=0)
    rewrite_max_tokens: int = Field(default=6000, gt=0)
    rewrite_on_severities: list[ReviewSeverity] = Field(
        default_factory=lambda: ["critical", "major"]
    )

    # Deterministic checks remain the default for existing orchestrations.
    # The optional hybrid panel is explicitly carried in the persisted policy
    # so a resumed full-book run cannot silently change its review contract.
    critic_mode: Literal["deterministic", "hybrid"] = "deterministic"
    critic_names: list[str] = Field(
        default_factory=lambda: [
            "continuity",
            "character",
            "plot",
            "emotion",
            "pacing",
            "prose",
            "originality",
        ],
        min_length=1,
        max_length=7,
    )
    critic_provider: str | None = Field(default=None, max_length=128)
    critic_model: str | None = Field(default=None, max_length=256)
    critic_reasoning_effort: ReasoningEffort = "medium"
    critic_temperature: float = Field(default=0.0, ge=0.0, le=2.0)
    critic_max_tokens: int = Field(default=1200, gt=0, le=12000)
    critic_timeout_ms: int = Field(default=30000, ge=100, le=120000)
    critic_budget_tokens: int = Field(default=0, ge=0, le=1_000_000)
    critic_routing: Literal["configured", "importance"] = "configured"
    core_critic_names: list[str] = Field(
        default_factory=lambda: ["continuity", "character", "plot", "pacing"],
        min_length=1,
        max_length=7,
    )
    # Optional list pricing used only for auditable estimates. A zero price
    # keeps local Qwen runs cost-neutral while preserving token accounting.
    critic_input_cost_per_1k: float = Field(default=0.0, ge=0.0, le=100_000.0)
    critic_output_cost_per_1k: float = Field(default=0.0, ge=0.0, le=100_000.0)
    critic_cost_currency: str = Field(default="USD", min_length=1, max_length=16)

    # Production is deliberately opt-in.  Existing orchestrations remain
    # supervised and continue to require an explicit Manuscript acceptance.
    production_mode: Literal["supervised", "authorized_auto"] = "supervised"
    authorization_id: str | None = Field(default=None, min_length=1, max_length=256)
    authorization_revision: int | None = Field(default=None, ge=1)
    authorization_expires_at: datetime | None = None
    auto_accept_minimum_overall_score: float = Field(
        default=80.0,
        ge=0.0,
        le=100.0,
    )
    auto_accept_minimum_dimension_score: float = Field(
        default=70.0,
        ge=0.0,
        le=100.0,
    )
    auto_accept_require_no_critic_failures: bool = True
    auto_accept_require_no_story_state_overdue: bool = True
    workflow_metadata: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def default_auto_review_effort(cls, value: Any) -> Any:
        # DeepSeek structured reviews can consume the entire first response
        # on hidden reasoning. Explicit and previously persisted choices win.
        if (isinstance(value, dict) and value.get("production_mode") == "authorized_auto"
                and "review_reasoning_effort" not in value):
            return {**value, "review_reasoning_effort": "none"}
        return value

    @model_validator(mode="after")
    def validate_critic_names(self) -> "OrchestrationWorkflowPolicy":
        allowed = {
            "continuity",
            "character",
            "plot",
            "emotion",
            "pacing",
            "prose",
            "originality",
        }
        normalized: list[str] = []
        for item in self.critic_names:
            name = str(item or "").strip().lower()
            if name not in allowed:
                raise ValueError(f"unsupported critic: {name or '<empty>'}")
            if name not in normalized:
                normalized.append(name)
        if not normalized:
            raise ValueError("critic_names must not be empty")
        self.critic_names = normalized
        core: list[str] = []
        for item in self.core_critic_names:
            name = str(item or "").strip().lower()
            if name not in allowed:
                raise ValueError(f"unsupported core critic: {name or '<empty>'}")
            if name not in core:
                core.append(name)
        self.core_critic_names = [
            name for name in core if name in normalized
        ] or list(normalized)
        authorization_fields = (
            self.authorization_id,
            self.authorization_revision,
            self.authorization_expires_at,
        )
        if self.production_mode == "authorized_auto":
            if any(value is None for value in authorization_fields):
                raise ValueError(
                    "authorized_auto requires authorization_id, "
                    "authorization_revision, and authorization_expires_at."
                )
            if self.authorization_expires_at.tzinfo is None:
                raise ValueError(
                    "authorization_expires_at must include a timezone."
                )
            if self.auto_accept_minimum_overall_score < self.minimum_overall_score:
                raise ValueError(
                    "auto_accept_minimum_overall_score cannot lower "
                    "minimum_overall_score."
                )
            if self.auto_accept_minimum_dimension_score < self.minimum_dimension_score:
                raise ValueError(
                    "auto_accept_minimum_dimension_score cannot lower "
                    "minimum_dimension_score."
                )
        elif any(value is not None for value in authorization_fields):
            raise ValueError(
                "authorization fields require production_mode=authorized_auto."
            )
        return self


class OrchestrationQueuePolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    priority: int = Field(default=0, ge=-100, le=100)
    max_attempts: int = Field(default=3, ge=1, le=10)
    # Cumulative across jobs of one authorized_auto chapter, including resumes.
    max_chapter_attempts: int = Field(default=DEFAULT_CHAPTER_ATTEMPTS, ge=1, le=10)
    retry_base_seconds: float = Field(default=2.0, ge=0.01, le=3600.0)
    timeout_seconds: float = Field(default=900.0, ge=0.1, le=86400.0)


class NovelOrchestrationCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_id: str = Field(min_length=1, max_length=128)
    arc_ids: list[str] = Field(default_factory=list, max_length=1000)
    start_chapter_number: int | None = Field(default=None, ge=1)
    end_chapter_number: int | None = Field(default=None, ge=1)
    workflow: OrchestrationWorkflowPolicy = Field(
        default_factory=OrchestrationWorkflowPolicy
    )
    queue: OrchestrationQueuePolicy = Field(
        default_factory=OrchestrationQueuePolicy
    )
    metadata: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_range(self) -> "NovelOrchestrationCreateRequest":
        if (
            self.start_chapter_number is not None
            and self.end_chapter_number is not None
            and self.end_chapter_number < self.start_chapter_number
        ):
            raise ValueError(
                "end_chapter_number must be greater than or equal to "
                "start_chapter_number."
            )
        if len(set(self.arc_ids)) != len(self.arc_ids):
            raise ValueError("arc_ids must not contain duplicates.")
        return self


class NovelOrchestrationControlRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_revision: int = Field(ge=1)


class NovelOrchestrationStateRebindRequest(NovelOrchestrationControlRequest):
    action: Literal["prepare", "apply"]
    sequence_no: int = Field(ge=1)
    workflow_run_id: str = Field(min_length=1, max_length=128)
    confirm: Literal[True]


class ChapterPlanRebindRequest(NovelOrchestrationControlRequest):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True)

    action: Literal["preview", "apply"]
    user_id: str = Field(min_length=1, max_length=256)
    reason: str = Field(min_length=1, max_length=1000)
    preview_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def require_preview(self) -> "ChapterPlanRebindRequest":
        if (self.action == "apply") != (self.preview_sha256 is not None):
            raise ValueError("Only apply requires the exact reviewed preview SHA-256.")
        return self


class NovelOrchestrationRevokeAuthorizationRequest(
    NovelOrchestrationControlRequest
):
    reason: str = Field(default="author_revoked", min_length=1, max_length=500)


class NovelOrchestrationUpdateAuthorizationRequest(
    NovelOrchestrationControlRequest
):
    authorization_id: str = Field(min_length=1, max_length=256)
    authorization_revision: int = Field(ge=1)
    authorization_expires_at: datetime
    reason: str = Field(default="author_updated", min_length=1, max_length=500)

    @model_validator(mode="after")
    def validate_expiry_timezone(self) -> "NovelOrchestrationUpdateAuthorizationRequest":
        if self.authorization_expires_at.tzinfo is None:
            raise ValueError("authorization_expires_at must include a timezone.")
        return self


class NovelOrchestrationRetryRequest(NovelOrchestrationControlRequest):
    reset_attempts: bool = True


class NovelOrchestrationRecoveryActionRequest(
    NovelOrchestrationControlRequest
):
    action: Literal["retry", "advance", "resume"]
    reset_attempts: bool = True


class NovelOrchestrationStep(BaseModel):
    model_config = ConfigDict(extra="forbid")

    orchestration_id: str
    sequence_no: int = Field(ge=1)
    chapter_plan_id: str
    chapter_plan_revision: int = Field(ge=1)
    chapter_number: int = Field(ge=1)
    chapter_title: str
    arc_id: str
    arc_revision: int = Field(ge=1)
    status: NovelOrchestrationStepStatus
    workflow_run_id: str | None = None
    workflow_attempt: int = Field(default=0, ge=0)
    manuscript_chapter_id: str | None = None
    candidate_revision: int | None = Field(default=None, ge=1)
    accepted_revision: int | None = Field(default=None, ge=1)
    error: str | None = None
    created_at: str
    updated_at: str


class NovelOrchestrationEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_id: str
    orchestration_id: str
    sequence_no: int = Field(ge=0)
    event_type: str
    chapter_sequence_no: int | None = Field(default=None, ge=1)
    payload: dict[str, Any] = Field(default_factory=dict)
    created_at: str


class NovelOrchestrationSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    orchestration_id: str
    novel_id: str
    user_id: str
    status: NovelOrchestrationStatus
    revision: int = Field(ge=1)
    current_sequence_no: int | None = Field(default=None, ge=1)
    total_chapters: int = Field(ge=0)
    accepted_chapters: int = Field(ge=0)
    error: str | None = None
    created_at: str
    updated_at: str
    completed_at: str | None = None
    production_mode: Literal["supervised", "authorized_auto"] = "supervised"
    authorization_id: str | None = None
    authorization_revision: int | None = Field(default=None, ge=1)
    authorization_last_revision: int | None = Field(default=None, ge=1)
    quality_metrics: dict[str, Any] = Field(default_factory=dict)


class NovelOrchestrationDetail(NovelOrchestrationSummary):
    selection: dict[str, Any] = Field(default_factory=dict)
    workflow: OrchestrationWorkflowPolicy
    queue: OrchestrationQueuePolicy
    metadata: dict[str, Any] = Field(default_factory=dict)
    paused_from_status: NovelOrchestrationStatus | None = None
    steps: list[NovelOrchestrationStep] = Field(default_factory=list)
    events: list[NovelOrchestrationEvent] = Field(default_factory=list)


class NovelOrchestrationCreateResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    orchestration: NovelOrchestrationDetail
    deduplicated: bool = False


class NovelOrchestrationResponse(BaseModel):
    code: int = 0
    message: str = "success"
    data: NovelOrchestrationDetail


class NovelOrchestrationCreateResponse(BaseModel):
    code: int = 0
    message: str = "success"
    data: NovelOrchestrationCreateResult


class NovelOrchestrationListResponse(BaseModel):
    code: int = 0
    message: str = "success"
    data: list[NovelOrchestrationSummary] = Field(default_factory=list)


class NovelOrchestrationRecoveryFinding(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str
    severity: Literal["critical", "major", "moderate", "minor", "info"]
    message: str
    sequence_no: int | None = Field(default=None, ge=1)
    observed: Any = None
    expected: Any = None


class NovelOrchestrationRecoveryCheckpoint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sequence_no: int = Field(ge=1)
    chapter_number: int = Field(ge=1)
    chapter_plan_id: str
    chapter_plan_revision: int = Field(ge=1)
    manuscript_chapter_id: str
    accepted_revision: int = Field(ge=1)


class NovelOrchestrationRecovery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    novel_id: str
    orchestration_id: str
    orchestration_revision: int = Field(ge=1)
    status: NovelOrchestrationRecoveryStatus
    retry_allowed: bool = False
    advance_allowed: bool = False
    recommended_action: Literal[
        "retry",
        "advance",
        "accept_candidate",
        "wait_for_workflow",
        "review_arc",
        "refresh_plan",
        "resume",
        "none",
    ] = "none"
    current_sequence_no: int | None = Field(default=None, ge=1)
    current_chapter_number: int | None = Field(default=None, ge=1)
    current_arc_id: str | None = None
    current_arc_revision: int | None = Field(default=None, ge=1)
    affected_sequence_nos: list[int] = Field(default_factory=list)
    blocks_following_chapters: bool = False
    arc_review_required: bool = False
    reusable_checkpoint: NovelOrchestrationRecoveryCheckpoint | None = None
    reasons: list[str] = Field(default_factory=list)
    findings: list[NovelOrchestrationRecoveryFinding] = Field(
        default_factory=list
    )
    evidence: dict[str, Any] = Field(default_factory=dict)
    generated_at: str


class NovelOrchestrationRecoveryResponse(BaseModel):
    code: int = 0
    message: str = "success"
    data: NovelOrchestrationRecovery
