from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.novels.schemas import BookBrief
from app.planner.schemas import (
    ChapterPlanCandidate,
    NovelPlanCandidate,
    PlannerGenerateResult,
    PlannerReasoningEffort,
    StoryArcCandidate,
)
from app.story_bible_generation.schemas import (
    StoryBibleCandidate,
    StoryBibleGenerateResult,
)


BlueprintRunStatus = Literal[
    "pending_story_bible",
    "generating_story_bible",
    "pending_novel_plan",
    "generating_novel_plan",
    "ready",
    "building_arc_candidates",
    "building_chapter_candidates",
    "accepting_story_bible",
    "pending_novel_plan_acceptance",
    "accepting_novel_plan",
    "accepting_full_book",
    "accepted",
    "cancelled",
]

BlueprintCandidateRevisionKind = Literal[
    "generated_story_bible",
    "generated_novel_plan",
    "edited",
    "revalidated",
    "restored",
    "legacy_baseline",
]

BlueprintCandidateChangeType = Literal[
    "added",
    "removed",
    "replaced",
]

BlueprintStoryStageName = Literal[
    "setup",
    "rise",
    "first_failure",
    "revelation",
    "reversal",
    "low_point",
    "final_push",
    "climax_resolution",
]

BlueprintNarrativeRhythm = Literal[
    "quiet",
    "build",
    "tension",
    "release",
    "revelation",
    "aftermath",
    "climax",
]

BlueprintArcCandidateStatus = Literal[
    "generating",
    "ready",
    "failed",
]

BlueprintPlanningCandidateTarget = Literal[
    "story_arc",
    "chapter_plan",
]

RequirementSource = Literal[
    "constraint",
    "additional_requirement",
]

RequirementCoverageStatus = Literal[
    "covered",
    "conflict",
    "unresolved",
]

RequirementIntent = Literal[
    "forbid",
    "require",
    "preference",
]

RequirementValidationMethod = Literal[
    "exact_text",
    "intent_phrase",
    "deepseek_grounded",
    "chapter_progression_contract",
    "cross_requirement",
    "none",
]


class BlueprintSourceRevisions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_revision: int = Field(ge=1)
    story_bible_revision: int = Field(ge=1)
    novel_plan_revision: int = Field(ge=1)


class BlueprintGenerateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_id: str = Field(min_length=1, max_length=128)
    instruction: str = Field(default="", max_length=16000)
    provider: str = Field(default="deepseek", min_length=1, max_length=128)
    model: str | None = Field(default=None, max_length=256)
    use_memory: bool = False
    reasoning_effort: PlannerReasoningEffort = "medium"
    story_bible_temperature: float = Field(default=0.25, ge=0.0, le=2.0)
    novel_plan_temperature: float = Field(default=0.2, ge=0.0, le=2.0)
    story_bible_max_tokens: int = Field(default=6000, gt=0, le=32000)
    novel_plan_max_tokens: int = Field(default=5000, gt=0, le=32000)
    chapter_plan_max_tokens: int | None = Field(default=None, ge=7500, le=32000)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @property
    def chapter_token_budget(self) -> int:
        # Runs created before chapter budgets inherited the outline limit.
        return self.chapter_plan_max_tokens or max(self.novel_plan_max_tokens, 7500)


class BlueprintRunControlRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_id: str = Field(min_length=1, max_length=128)
    expected_revision: int = Field(ge=1)


class BlueprintAcceptRequest(BlueprintRunControlRequest):
    confirm_unresolved_requirements: bool = False


class BlueprintCandidateUpdateRequest(BlueprintRunControlRequest):
    story_bible: StoryBibleCandidate | None = None
    novel_plan: NovelPlanCandidate | None = None
    edit_summary: str = Field(default="", max_length=1000)
    revision_origin: Literal["author_edit", "model_revision"] = "author_edit"

    @model_validator(mode="after")
    def require_candidate(self) -> "BlueprintCandidateUpdateRequest":
        if self.story_bible is None and self.novel_plan is None:
            raise ValueError(
                "Candidate update requires story_bible or novel_plan."
            )
        return self


class BlueprintCandidateRestoreRequest(BlueprintRunControlRequest):
    edit_summary: str = Field(default="", max_length=1000)


class BlueprintSemanticAdvisoryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_id: str = Field(min_length=1, max_length=128)
    similarity_threshold: float = Field(default=0.72, ge=0.0, le=1.0)
    max_evidence_strings: int = Field(default=300, ge=1, le=500)
    max_matches_per_requirement: int = Field(default=3, ge=1, le=10)


class BlueprintFullBookCompilationRequest(BlueprintRunControlRequest):
    preferred_arc_chapter_count: int = Field(default=8, ge=2, le=50)
    fallback_chapter_word_count: int = Field(
        default=3000,
        ge=500,
        le=100_000,
    )
    tolerance_ratio: float = Field(default=0.05, ge=0.0, le=0.25)


class BlueprintArcBatchGenerateRequest(BlueprintRunControlRequest):
    max_items: int = Field(default=3, ge=1, le=10)
    retry_failed: bool = True
    instruction: str = Field(default="", max_length=4000)
    reasoning_effort: PlannerReasoningEffort | None = None
    lease_seconds: int = Field(default=900, ge=30, le=3600)


class BlueprintChapterBatchGenerateRequest(BlueprintRunControlRequest):
    max_items: int = Field(default=5, ge=1, le=20)
    retry_failed: bool = True
    instruction: str = Field(default="", max_length=4000)
    reasoning_effort: PlannerReasoningEffort | None = None
    lease_seconds: int = Field(default=900, ge=30, le=3600)


class BlueprintArcCandidateUpdateRequest(BlueprintRunControlRequest):
    candidate: StoryArcCandidate
    edit_summary: str = Field(default="", max_length=1000)
    revision_origin: Literal["author_edit", "model_revision"] = "author_edit"


class BlueprintChapterCandidateUpdateRequest(BlueprintRunControlRequest):
    candidate: ChapterPlanCandidate
    edit_summary: str = Field(default="", max_length=1000)
    revision_origin: Literal["author_edit", "model_revision"] = "author_edit"


class BlueprintFullBookAcceptRequest(BlueprintAcceptRequest):
    lease_seconds: int = Field(default=900, ge=30, le=3600)


class RequirementCoverage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    requirement_id: str
    source: RequirementSource
    requirement: str
    status: RequirementCoverageStatus
    intent: RequirementIntent = "preference"
    subject: str = ""
    validation_method: RequirementValidationMethod = "exact_text"
    evidence_paths: list[str] = Field(default_factory=list)
    evidence_excerpts: list[str] = Field(default_factory=list)
    related_requirement_ids: list[str] = Field(default_factory=list)
    detail: str = ""


class BlueprintCoverageReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    requirements: list[RequirementCoverage] = Field(default_factory=list)
    validator_version: str = "exact_text_v1"
    covered_count: int = Field(ge=0)
    conflict_count: int = Field(ge=0)
    unresolved_count: int = Field(ge=0)
    all_resolved: bool


class BlueprintSemanticEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str
    excerpt: str
    similarity: float = Field(ge=-1.0, le=1.0)


class BlueprintRequirementSemanticAdvisory(BaseModel):
    model_config = ConfigDict(extra="forbid")

    requirement_id: str
    requirement: str
    hard_gate_status: RequirementCoverageStatus
    status: Literal["possible_match", "no_match"]
    best_similarity: float | None = Field(default=None, ge=-1.0, le=1.0)
    evidence: list[BlueprintSemanticEvidence] = Field(default_factory=list)
    detail: str


class BlueprintSemanticAdvisoryReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str
    candidate_revision: int = Field(ge=0)
    validator_version: str
    advisory_method: Literal["embedding_cosine_v1"] = "embedding_cosine_v1"
    provider: str = "ollama"
    model: str = ""
    similarity_threshold: float = Field(ge=0.0, le=1.0)
    available: bool
    error: str | None = None
    advisory_only: Literal[True] = True
    hard_gate_unchanged: Literal[True] = True
    items: list[BlueprintRequirementSemanticAdvisory] = Field(
        default_factory=list
    )


class BlueprintCandidate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    story_bible: StoryBibleCandidate
    novel_plan: NovelPlanCandidate
    coverage: BlueprintCoverageReport


class BlueprintCandidateRevisionSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid")

    story_bible_result: StoryBibleGenerateResult
    novel_plan_result: PlannerGenerateResult | None = None
    coverage: BlueprintCoverageReport | None = None

    @model_validator(mode="after")
    def validate_complete_pair(self) -> "BlueprintCandidateRevisionSnapshot":
        if (self.novel_plan_result is None) != (self.coverage is None):
            raise ValueError(
                "Candidate revision Novel Plan and coverage must coexist."
            )
        return self


class BlueprintCandidateRevisionSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str
    candidate_revision: int = Field(ge=1)
    parent_candidate_revision: int | None = Field(default=None, ge=1)
    kind: BlueprintCandidateRevisionKind
    restored_from_candidate_revision: int | None = Field(
        default=None,
        ge=1,
    )
    edit_summary: str = ""
    changed_paths: list[str] = Field(default_factory=list)
    snapshot_digest: str
    is_complete: bool
    created_at: str


class BlueprintCandidateRevision(BlueprintCandidateRevisionSummary):
    snapshot: BlueprintCandidateRevisionSnapshot


class BlueprintCandidateDiffChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str
    change_type: BlueprintCandidateChangeType
    before: Any = None
    after: Any = None


class BlueprintCandidateDiffImpact(BaseModel):
    model_config = ConfigDict(extra="forbid")

    story_bible_changed: bool = False
    novel_plan_changed: bool = False
    coverage_changed: bool = False
    affected_targets: list[str] = Field(default_factory=list)
    novel_plan_review_required: bool = False


class BlueprintCandidateDiff(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str
    from_candidate_revision: int = Field(ge=1)
    to_candidate_revision: int = Field(ge=1)
    changes: list[BlueprintCandidateDiffChange] = Field(default_factory=list)
    total_change_count: int = Field(ge=0)
    truncated: bool = False
    impact: BlueprintCandidateDiffImpact


class BlueprintAcceptanceImpact(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str
    candidate_revision: int = Field(ge=0)
    authoritative_writes: list[str] = Field(default_factory=list)
    story_bible_change_count: int = Field(ge=0)
    novel_plan_change_count: int = Field(ge=0)
    changed_paths: list[str] = Field(default_factory=list)
    existing_story_arc_count: int = Field(ge=0)
    existing_chapter_plan_count: int = Field(ge=0)
    downstream_count_truncated: bool = False
    downstream_will_be_stale: bool = False
    acceptance_allowed: bool = False
    requires_unresolved_confirmation: bool = False
    blocking_reasons: list[str] = Field(default_factory=list)


class BlueprintChapterAllocation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    chapter_number: int = Field(ge=1)
    volume_number: int = Field(ge=1)
    arc_number: int = Field(ge=1)
    target_word_count: int = Field(ge=1)
    story_stage: BlueprintStoryStageName
    rhythm: BlueprintNarrativeRhythm


class BlueprintArcAllocation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    volume_number: int = Field(ge=1)
    arc_number: int = Field(ge=1)
    target_chapter_start: int = Field(ge=1)
    target_chapter_end: int = Field(ge=1)
    target_chapter_count: int = Field(ge=1)
    target_word_count: int = Field(ge=1)
    stage_start: BlueprintStoryStageName
    stage_end: BlueprintStoryStageName
    objective_hint: str = ""


class BlueprintVolumeAllocation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    volume_number: int = Field(ge=1)
    title: str = ""
    target_chapter_start: int = Field(ge=1)
    target_chapter_end: int = Field(ge=1)
    target_chapter_count: int = Field(ge=1)
    target_word_count: int = Field(ge=1)
    arc_count: int = Field(ge=1)


class BlueprintStoryStageAllocation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    stage: BlueprintStoryStageName
    target_chapter_start: int = Field(ge=1)
    target_chapter_end: int = Field(ge=1)
    target_chapter_count: int = Field(ge=1)
    target_word_count: int = Field(ge=1)
    director_focus: str


class BlueprintDirectorPlotMilestone(BaseModel):
    model_config = ConfigDict(extra="forbid")

    beat_id: str
    order: int = Field(ge=1)
    title: str
    objective: str = ""
    target_chapter: int = Field(ge=1)
    character_ids: list[str] = Field(default_factory=list)


class BlueprintDirectorCharacterArcMilestone(BaseModel):
    model_config = ConfigDict(extra="forbid")

    character_id: str
    character_name: str = ""
    desire: str = ""
    need: str = ""
    start_state: str = ""
    midpoint_shift: str = ""
    midpoint_chapter: int = Field(ge=1)
    end_state: str = ""
    resolution_chapter_start: int = Field(ge=1)
    resolution_chapter_end: int = Field(ge=1)


class BlueprintDirectorNarrativeQuestion(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question_id: str
    question: str
    importance: float = Field(default=1.0, ge=0.0, le=1.0)
    open_chapter: int = Field(ge=1)
    progress_chapters: list[int] = Field(default_factory=list)
    expected_resolution_chapter_start: int = Field(ge=1)
    expected_resolution_chapter_end: int = Field(ge=1)
    status: Literal["planned"] = "planned"


class BlueprintDirectorForeshadowWindow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    foreshadow_id: str
    intended_payoff: str
    setup_chapter_start: int = Field(ge=1)
    setup_chapter_end: int = Field(ge=1)
    reinforce_chapters: list[int] = Field(default_factory=list)
    payoff_chapter_start: int = Field(ge=1)
    payoff_chapter_end: int = Field(ge=1)
    status: Literal["planned"] = "planned"


class BlueprintDirectorStageDirective(BaseModel):
    model_config = ConfigDict(extra="forbid")

    story_stage: BlueprintStoryStageName
    target_chapter_start: int = Field(ge=1)
    target_chapter_end: int = Field(ge=1)
    mainline_objective: str
    core_conflict_pressure: str
    emotional_target: str
    theme_focus: list[str] = Field(default_factory=list)
    rhythm_sequence: list[BlueprintNarrativeRhythm] = Field(
        default_factory=list
    )
    required_plot_beat_ids: list[str] = Field(default_factory=list)


class BlueprintGlobalStoryDirectorPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    director_version: Literal["global_story_director_v1"] = (
        "global_story_director_v1"
    )
    source_candidate_revision: int = Field(ge=1)
    candidate_only: Literal[True] = True
    runtime_progress_initialized: Literal[False] = False
    mainline_goal: str
    core_conflict: str
    central_question: str
    themes: list[str] = Field(default_factory=list)
    ending_direction: str = ""
    ending_constraint: str = ""
    initial_story_stage: Literal["setup"] = "setup"
    climax_chapter_start: int = Field(ge=1)
    climax_chapter_end: int = Field(ge=1)
    plot_milestones: list[BlueprintDirectorPlotMilestone] = Field(
        default_factory=list
    )
    character_arc_milestones: list[
        BlueprintDirectorCharacterArcMilestone
    ] = Field(default_factory=list)
    narrative_questions: list[BlueprintDirectorNarrativeQuestion] = Field(
        default_factory=list
    )
    foreshadow_windows: list[BlueprintDirectorForeshadowWindow] = Field(
        default_factory=list
    )
    stage_directives: list[BlueprintDirectorStageDirective] = Field(
        default_factory=list
    )

    @model_validator(mode="after")
    def validate_director_coordinates(
        self,
    ) -> "BlueprintGlobalStoryDirectorPlan":
        if self.climax_chapter_start > self.climax_chapter_end:
            raise ValueError("Global Director climax window is reversed.")
        if not self.stage_directives:
            raise ValueError("Global Director requires stage directives.")
        stage_order = {
            name: index
            for index, name in enumerate(
                (
                    "setup",
                    "rise",
                    "first_failure",
                    "revelation",
                    "reversal",
                    "low_point",
                    "final_push",
                    "climax_resolution",
                )
            )
        }
        previous_end = 0
        previous_stage_index = -1
        for directive in self.stage_directives:
            stage_index = stage_order[directive.story_stage]
            if stage_index <= previous_stage_index:
                raise ValueError(
                    "Global Director stages must be unique and ordered."
                )
            if directive.target_chapter_start != previous_end + 1:
                raise ValueError(
                    "Global Director stage coordinates must be continuous."
                )
            if (
                directive.target_chapter_end
                < directive.target_chapter_start
            ):
                raise ValueError(
                    "Global Director stage window is reversed."
                )
            if not directive.rhythm_sequence:
                raise ValueError(
                    "Global Director stage requires a rhythm sequence."
                )
            previous_end = directive.target_chapter_end
            previous_stage_index = stage_index
        if previous_end != self.climax_chapter_end:
            raise ValueError(
                "Global Director stages must cover through book end."
            )

        for milestone in self.plot_milestones:
            if milestone.target_chapter > self.climax_chapter_end:
                raise ValueError(
                    "Global Director plot milestone is outside the book."
                )
        for milestone in self.character_arc_milestones:
            if (
                milestone.midpoint_chapter > self.climax_chapter_end
                or milestone.resolution_chapter_start
                > milestone.resolution_chapter_end
                or milestone.resolution_chapter_end
                > self.climax_chapter_end
            ):
                raise ValueError(
                    "Global Director character milestone is invalid."
                )
        for question in self.narrative_questions:
            if (
                question.open_chapter
                > question.expected_resolution_chapter_start
                or question.expected_resolution_chapter_start
                > question.expected_resolution_chapter_end
                or question.expected_resolution_chapter_end
                > self.climax_chapter_end
                or any(
                    chapter <= question.open_chapter
                    or chapter
                    >= question.expected_resolution_chapter_start
                    for chapter in question.progress_chapters
                )
            ):
                raise ValueError(
                    "Global Director narrative question window is invalid."
                )
        for foreshadow in self.foreshadow_windows:
            if (
                foreshadow.setup_chapter_start
                > foreshadow.setup_chapter_end
                or foreshadow.setup_chapter_end
                >= foreshadow.payoff_chapter_start
                or foreshadow.payoff_chapter_start
                > foreshadow.payoff_chapter_end
                or foreshadow.payoff_chapter_end
                > self.climax_chapter_end
                or any(
                    chapter <= foreshadow.setup_chapter_end
                    or chapter >= foreshadow.payoff_chapter_start
                    for chapter in foreshadow.reinforce_chapters
                )
            ):
                raise ValueError(
                    "Global Director foreshadow window is invalid."
                )
        return self


class BlueprintFullBookCompilation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str
    candidate_revision: int = Field(ge=1)
    source_revisions: BlueprintSourceRevisions
    compiler_version: str
    target_word_count: int = Field(ge=1)
    compiled_word_count: int = Field(ge=1)
    word_count_delta: int
    tolerance_ratio: float = Field(ge=0.0, le=0.25)
    within_tolerance: bool
    preferred_chapter_word_count: int = Field(ge=500)
    chapter_count: int = Field(ge=1)
    volume_count: int = Field(ge=1)
    arc_count: int = Field(ge=1)
    volumes: list[BlueprintVolumeAllocation] = Field(default_factory=list)
    arcs: list[BlueprintArcAllocation] = Field(default_factory=list)
    story_stages: list[BlueprintStoryStageAllocation] = Field(
        default_factory=list
    )
    global_director: BlueprintGlobalStoryDirectorPlan | None = None
    chapters: list[BlueprintChapterAllocation] = Field(default_factory=list)
    validation_messages: list[str] = Field(default_factory=list)


class BlueprintFullBookCompilationArtifact(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str
    compilation_revision: int = Field(ge=1)
    source_candidate_revision: int = Field(ge=1)
    compilation: BlueprintFullBookCompilation
    snapshot_digest: str
    is_stale: bool = False
    created_at: str


class BlueprintArcCandidateItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str
    compilation_revision: int = Field(ge=1)
    source_candidate_revision: int = Field(ge=1)
    volume_number: int = Field(ge=1)
    arc_number: int = Field(ge=1)
    candidate_revision: int = Field(ge=1)
    target_chapter_start: int = Field(ge=1)
    target_chapter_end: int = Field(ge=1)
    status: BlueprintArcCandidateStatus
    result: PlannerGenerateResult | None = None
    snapshot_digest: str | None = None
    restored_from_candidate_revision: int | None = Field(
        default=None,
        ge=1,
    )
    edit_summary: str = ""
    error: str | None = None
    is_stale: bool = False
    created_at: str
    updated_at: str


class BlueprintChapterCandidateItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str
    compilation_revision: int = Field(ge=1)
    source_candidate_revision: int = Field(ge=1)
    volume_number: int = Field(ge=1)
    arc_number: int = Field(ge=1)
    arc_candidate_revision: int = Field(ge=1)
    candidate_arc_id: str = Field(min_length=1, max_length=128)
    chapter_number: int = Field(ge=1)
    candidate_revision: int = Field(ge=1)
    target_word_count: int = Field(ge=1)
    story_stage: BlueprintStoryStageName
    rhythm: BlueprintNarrativeRhythm
    status: BlueprintArcCandidateStatus
    result: PlannerGenerateResult | None = None
    snapshot_digest: str | None = None
    restored_from_candidate_revision: int | None = Field(
        default=None,
        ge=1,
    )
    edit_summary: str = ""
    error: str | None = None
    is_stale: bool = False
    created_at: str
    updated_at: str


class BlueprintRunEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_id: str
    run_id: str
    sequence_no: int = Field(ge=1)
    event_type: str
    payload: dict[str, Any] = Field(default_factory=dict)
    created_at: str


class BlueprintRun(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str
    novel_id: str
    user_id: str
    status: BlueprintRunStatus
    revision: int = Field(ge=1)
    candidate_revision: int = Field(default=0, ge=0)
    full_book_compilation_revision: int = Field(default=0, ge=0)
    source_revisions: BlueprintSourceRevisions
    book_brief: BookBrief
    request: BlueprintGenerateRequest
    story_bible_result: StoryBibleGenerateResult | None = None
    novel_plan_result: PlannerGenerateResult | None = None
    candidate: BlueprintCandidate | None = None
    coverage: BlueprintCoverageReport | None = None
    full_book_compilation_artifact: (
        BlueprintFullBookCompilationArtifact | None
    ) = None
    is_stale: bool = False
    stale_reasons: list[str] = Field(default_factory=list)
    workspace_persisted: Literal[True] = True
    authoritative_persisted: bool = False
    acceptance_complete: bool = False
    full_book_acceptance_complete: bool = False
    accepted_story_arc_count: int = Field(default=0, ge=0)
    accepted_chapter_plan_count: int = Field(default=0, ge=0)
    accepted_story_bible_revision: int | None = Field(default=None, ge=1)
    accepted_novel_plan_revision: int | None = Field(default=None, ge=1)
    accepted_at: str | None = None
    error: str | None = None
    created_at: str
    updated_at: str
    completed_at: str | None = None
    events: list[BlueprintRunEvent] = Field(default_factory=list)


class BlueprintRunCreateResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run: BlueprintRun
    deduplicated: bool = False


class BlueprintArcBatchGenerateResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider_insufficient_balance: bool = False
    run: BlueprintRun
    items: list[BlueprintArcCandidateItem] = Field(default_factory=list)
    claimed_count: int = Field(ge=0)
    ready_count: int = Field(ge=0)
    failed_count: int = Field(ge=0)
    remaining_count: int = Field(ge=0)
    authoritative_persisted: Literal[False] = False


class BlueprintChapterBatchGenerateResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider_insufficient_balance: bool = False
    run: BlueprintRun
    items: list[BlueprintChapterCandidateItem] = Field(
        default_factory=list
    )
    claimed_count: int = Field(ge=0)
    claimed_chapter_numbers: list[int] = Field(default_factory=list)
    ready_count: int = Field(ge=0)
    failed_count: int = Field(ge=0)
    remaining_count: int = Field(ge=0)
    blocked_by_arc_count: int = Field(ge=0)
    authoritative_persisted: Literal[False] = False


class BlueprintPlanningCandidateDiff(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str
    target: BlueprintPlanningCandidateTarget
    coordinate_key: str
    compilation_revision: int = Field(ge=1)
    from_candidate_revision: int = Field(ge=1)
    to_candidate_revision: int = Field(ge=1)
    changes: list[BlueprintCandidateDiffChange] = Field(default_factory=list)
    total_change_count: int = Field(ge=0)
    truncated: bool = False
    affected_coordinates: list[str] = Field(default_factory=list)
    requires_chapter_regeneration: bool = False


class BlueprintArcCandidateRestoreResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run: BlueprintRun
    item: BlueprintArcCandidateItem
    invalidated_chapter_count: int = Field(ge=0)
    authoritative_persisted: Literal[False] = False


class BlueprintChapterCandidateRestoreResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run: BlueprintRun
    item: BlueprintChapterCandidateItem
    authoritative_persisted: Literal[False] = False


class BlueprintArcCandidateUpdateResult(BlueprintArcCandidateRestoreResult):
    pass


class BlueprintChapterCandidateUpdateResult(
    BlueprintChapterCandidateRestoreResult
):
    pass


class BlueprintFullBookValidationIssue(BaseModel):
    model_config = ConfigDict(extra="forbid")

    severity: Literal["error", "warning"]
    code: str
    path: str
    detail: str


class BlueprintFullBookValidationReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str
    candidate_revision: int = Field(ge=1)
    compilation_revision: int = Field(ge=1)
    validator_version: Literal["full_book_blueprint_v2"] = (
        "full_book_blueprint_v2"
    )
    expected_arc_count: int = Field(ge=1)
    ready_arc_count: int = Field(ge=0)
    expected_chapter_count: int = Field(ge=1)
    ready_chapter_count: int = Field(ge=0)
    compiled_word_count: int = Field(ge=1)
    ready_chapter_word_count: int = Field(ge=0)
    error_count: int = Field(ge=0)
    warning_count: int = Field(ge=0)
    all_coordinates_ready: bool
    acceptance_allowed: bool
    requires_unresolved_confirmation: bool = False
    authoritative_persisted: Literal[False] = False
    issues: list[BlueprintFullBookValidationIssue] = Field(
        default_factory=list
    )


class BlueprintFullBookAcceptResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run: BlueprintRun
    accepted_story_arc_count: int = Field(ge=0)
    accepted_chapter_plan_count: int = Field(ge=0)
    persisted: Literal[True] = True


class BlueprintRunResponse(BaseModel):
    code: int = 0
    message: str = "success"
    data: BlueprintRun


class BlueprintRunCreateResponse(BaseModel):
    code: int = 0
    message: str = "success"
    data: BlueprintRunCreateResult


class BlueprintRunListResponse(BaseModel):
    code: int = 0
    message: str = "success"
    data: list[BlueprintRun] = Field(default_factory=list)


class BlueprintArcCandidateListResponse(BaseModel):
    code: int = 0
    message: str = "success"
    data: list[BlueprintArcCandidateItem] = Field(default_factory=list)


class BlueprintArcBatchGenerateResponse(BaseModel):
    code: int = 0
    message: str = "success"
    data: BlueprintArcBatchGenerateResult


class BlueprintChapterCandidateListResponse(BaseModel):
    code: int = 0
    message: str = "success"
    data: list[BlueprintChapterCandidateItem] = Field(default_factory=list)


class BlueprintChapterBatchGenerateResponse(BaseModel):
    code: int = 0
    message: str = "success"
    data: BlueprintChapterBatchGenerateResult


class BlueprintPlanningCandidateDiffResponse(BaseModel):
    code: int = 0
    message: str = "success"
    data: BlueprintPlanningCandidateDiff


class BlueprintArcCandidateRestoreResponse(BaseModel):
    code: int = 0
    message: str = "success"
    data: BlueprintArcCandidateRestoreResult


class BlueprintChapterCandidateRestoreResponse(BaseModel):
    code: int = 0
    message: str = "success"
    data: BlueprintChapterCandidateRestoreResult


class BlueprintArcCandidateUpdateResponse(BaseModel):
    code: int = 0
    message: str = "success"
    data: BlueprintArcCandidateUpdateResult


class BlueprintChapterCandidateUpdateResponse(BaseModel):
    code: int = 0
    message: str = "success"
    data: BlueprintChapterCandidateUpdateResult


class BlueprintFullBookValidationResponse(BaseModel):
    code: int = 0
    message: str = "success"
    data: BlueprintFullBookValidationReport


class BlueprintFullBookAcceptResponse(BaseModel):
    code: int = 0
    message: str = "success"
    data: BlueprintFullBookAcceptResult


class BlueprintCandidateRevisionResponse(BaseModel):
    code: int = 0
    message: str = "success"
    data: BlueprintCandidateRevision


class BlueprintCandidateRevisionListResponse(BaseModel):
    code: int = 0
    message: str = "success"
    data: list[BlueprintCandidateRevisionSummary] = Field(
        default_factory=list
    )


class BlueprintCandidateDiffResponse(BaseModel):
    code: int = 0
    message: str = "success"
    data: BlueprintCandidateDiff


class BlueprintAcceptanceImpactResponse(BaseModel):
    code: int = 0
    message: str = "success"
    data: BlueprintAcceptanceImpact


class BlueprintSemanticAdvisoryResponse(BaseModel):
    code: int = 0
    message: str = "success"
    data: BlueprintSemanticAdvisoryReport


class BlueprintFullBookCompilationResponse(BaseModel):
    code: int = 0
    message: str = "success"
    data: BlueprintFullBookCompilation
