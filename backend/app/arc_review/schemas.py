from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.story_state.schemas import StoryStateObligationIssue


ArcReviewStatus = Literal["pass", "review_required", "not_ready"]
ArcReviewSeverity = Literal["critical", "major", "moderate", "minor"]


class ArcReviewFinding(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str = Field(min_length=1, max_length=128)
    path: str = Field(min_length=1, max_length=256)
    severity: ArcReviewSeverity
    message: str = Field(min_length=1, max_length=4000)
    observed: Any = None
    expected: Any = None
    blocking: bool = False


class ArcReviewChapter(BaseModel):
    model_config = ConfigDict(extra="forbid")

    chapter_number: int = Field(ge=1)
    chapter_plan_id: str = Field(min_length=1, max_length=128)
    chapter_plan_revision: int = Field(ge=1)
    plan_is_stale: bool = False
    target_word_count: int = Field(ge=0)
    manuscript_chapter_id: str | None = None
    accepted_revision: int | None = Field(default=None, ge=1)
    accepted: bool = False
    actual_word_count: int = Field(default=0, ge=0)
    word_count_delta: int = 0
    workflow_run_id: str | None = None
    workflow_status: str | None = None
    committee_decision: str | None = None
    quality_vector: dict[str, float] = Field(default_factory=dict)
    critic_failures: list[str] = Field(default_factory=list)
    committee_findings_count: int = Field(default=0, ge=0)
    review_required: bool = False


class ArcReviewStoryState(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["available", "no_plan"]
    plan_revision: int | None = Field(default=None, ge=1)
    snapshot_revision: int | None = Field(default=None, ge=1)
    as_of_chapter: int | None = Field(default=None, ge=1)
    through_chapter: int = Field(default=0, ge=0)
    due_count: int = Field(default=0, ge=0)
    overdue_count: int = Field(default=0, ge=0)
    issues: list[StoryStateObligationIssue] = Field(default_factory=list)


class ArcReviewSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    planned_chapters: int = Field(ge=0)
    accepted_chapters: int = Field(ge=0)
    missing_acceptance_chapters: list[int] = Field(default_factory=list)
    accepted_sequence_contiguous: bool = True
    target_word_count: int = Field(default=0, ge=0)
    actual_word_count: int = Field(default=0, ge=0)
    word_count_delta: int = 0
    quality_vector: dict[str, float] = Field(default_factory=dict)
    quality_evaluated_chapters: int = Field(default=0, ge=0)
    quality_missing_chapters: list[int] = Field(default_factory=list)
    critic_failures: int = Field(default=0, ge=0)
    committee_findings: int = Field(default=0, ge=0)
    review_required_chapters: list[int] = Field(default_factory=list)
    story_state_due_count: int = Field(default=0, ge=0)
    story_state_overdue_count: int = Field(default=0, ge=0)


class ArcReview(BaseModel):
    model_config = ConfigDict(extra="forbid")

    novel_id: str
    arc_id: str
    arc_revision: int = Field(ge=1)
    volume_number: int = Field(ge=1)
    arc_number: int = Field(ge=1)
    title: str
    arc_is_stale: bool = False
    chapter_range_start: int | None = Field(default=None, ge=1)
    chapter_range_end: int | None = Field(default=None, ge=1)
    status: ArcReviewStatus
    generated_at: str
    summary: ArcReviewSummary
    story_state: ArcReviewStoryState
    chapters: list[ArcReviewChapter] = Field(default_factory=list)
    findings: list[ArcReviewFinding] = Field(default_factory=list)


class ArcReviewResponse(BaseModel):
    code: int = 0
    message: str = "success"
    data: ArcReview
