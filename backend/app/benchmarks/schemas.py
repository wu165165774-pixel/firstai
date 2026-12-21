from __future__ import annotations

import hashlib
import json
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.novels.schemas import BookBriefUpdate
from app.scene_engine.schemas import SceneValidationResult
from app.workflows.committee import CommitteeQualityVector, ReviewCommitteeReport


FIXED_BOOK_BRIEF_FIXTURE_VERSION = "book_brief_fixture_v1"
SUPPORTED_BOOK_BRIEF_PROFILES = (
    "mystery",
    "fantasy",
    "realism",
)
BookBriefProfile = Literal["mystery", "fantasy", "realism"]


def fixed_book_brief_digest(
    profile: BookBriefProfile,
    brief: BookBriefUpdate,
) -> str:
    """Hash author intent without binding it to a runtime project revision."""

    payload = {
        "fixture_version": FIXED_BOOK_BRIEF_FIXTURE_VERSION,
        "profile": profile,
        "brief": brief.model_dump(
            mode="json",
            exclude={"expected_project_revision"},
        ),
    }
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


class FixedBookBriefFixture(BaseModel):
    """Versioned, replayable R8 input using the production Book Brief contract."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    fixture_version: Literal["book_brief_fixture_v1"] = (
        FIXED_BOOK_BRIEF_FIXTURE_VERSION
    )
    profile: BookBriefProfile
    fixture_digest: str = Field(min_length=64, max_length=64)
    persisted: bool = False
    writes_performed: bool = False
    brief: BookBriefUpdate

    @model_validator(mode="after")
    def enforce_fixture_contract(self) -> "FixedBookBriefFixture":
        if self.persisted or self.writes_performed:
            raise ValueError("fixed Book Brief fixtures are read-only")
        if self.brief.expected_project_revision != 1:
            raise ValueError(
                "fixed Book Brief template revision must remain 1"
            )
        expected = fixed_book_brief_digest(self.profile, self.brief)
        if self.fixture_digest != expected:
            raise ValueError("fixed Book Brief fixture digest mismatch")
        return self

    def to_update(self, expected_project_revision: int) -> BookBriefUpdate:
        """Bind the immutable fixture intent to a caller-owned project revision."""

        payload = self.brief.model_dump(mode="json")
        payload["expected_project_revision"] = expected_project_revision
        return BookBriefUpdate.model_validate(payload)


BenchmarkStatus = Literal[
    "pass",
    "review_required",
    "provider_error",
    "parse_error",
]


class BenchmarkStageMetrics(BaseModel):
    model_config = ConfigDict(extra="forbid")

    stage: Literal["draft", "review", "rewrite", "re_review"]
    calls: int = Field(default=0, ge=0)
    successful_calls: int = Field(default=0, ge=0)
    failed_calls: int = Field(default=0, ge=0)
    prompt_tokens: int = Field(default=0, ge=0)
    completion_tokens: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)
    latency_ms: float = Field(default=0.0, ge=0.0)
    content_characters: int = Field(default=0, ge=0)
    error: str = ""


class HumanRating(BaseModel):
    """Optional human score; empty means no human judgement was supplied."""

    model_config = ConfigDict(
        extra="forbid", str_strip_whitespace=True, strict=True,
        allow_inf_nan=False,
    )

    reviewer_id: str = Field(min_length=1, max_length=160)
    overall: float = Field(ge=0.0, le=100.0)
    continuity: float | None = Field(default=None, ge=0.0, le=100.0)
    character_consistency: float | None = Field(default=None, ge=0.0, le=100.0)
    world_consistency: float | None = Field(default=None, ge=0.0, le=100.0)
    plot_logic: float | None = Field(default=None, ge=0.0, le=100.0)
    prose_quality: float | None = Field(default=None, ge=0.0, le=100.0)
    pacing: float | None = Field(default=None, ge=0.0, le=100.0)
    emotion: float | None = Field(default=None, ge=0.0, le=100.0)
    originality: float | None = Field(default=None, ge=0.0, le=100.0)
    notes: str = Field(default="", max_length=4000)


class BlindReviewSample(BaseModel):
    """Machine-score-free packet entry for an offline human review."""

    model_config = ConfigDict(extra="forbid")

    sample_id: str = Field(min_length=1, max_length=160)
    scenario_id: str = Field(min_length=1, max_length=160)
    scenario_label: str = ""
    target_characters: int = Field(ge=1)
    final_content: str = ""


class BlindReviewPacket(BaseModel):
    """Serializable blind-review artifact; no machine quality fields."""

    model_config = ConfigDict(extra="forbid")

    packet_version: str = "chapter_quality_blind_review_v1"
    benchmark_id: str = Field(min_length=1, max_length=160)
    created_at: str
    samples: list[BlindReviewSample] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class BenchmarkSampleReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sample_id: str = Field(min_length=1, max_length=160)
    scenario_id: str = Field(min_length=1, max_length=160)
    scenario_label: str = ""
    target_characters: int = Field(ge=1)
    fixture_digest: str = Field(min_length=64, max_length=64)
    provider: str
    model: str
    status: BenchmarkStatus
    persisted: bool = False
    writes_performed: bool = False
    draft_content: str = ""
    final_content: str = ""
    stage_metrics: list[BenchmarkStageMetrics] = Field(default_factory=list)
    scene_validations: list[SceneValidationResult] = Field(default_factory=list)
    quality_vector: CommitteeQualityVector | None = None
    committee_report: ReviewCommitteeReport | None = None
    review_required_reasons: list[str] = Field(default_factory=list)
    machine_quality: dict[str, Any] = Field(default_factory=dict)
    human_rating: HumanRating | None = None
    calibration_delta: dict[str, float] = Field(default_factory=dict)
    error: str = ""

    @model_validator(mode="after")
    def enforce_read_only(self) -> "BenchmarkSampleReport":
        if self.persisted or self.writes_performed:
            raise ValueError("benchmark samples are read-only and candidate-only")
        return self


class BenchmarkAggregate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sample_count: int = Field(default=0, ge=0)
    pass_count: int = Field(default=0, ge=0)
    review_required_count: int = Field(default=0, ge=0)
    provider_error_count: int = Field(default=0, ge=0)
    parse_error_count: int = Field(default=0, ge=0)
    average_latency_ms: float = Field(default=0.0, ge=0.0)
    average_total_tokens: float = Field(default=0.0, ge=0.0)
    average_quality_vector: dict[str, float] = Field(default_factory=dict)
    human_rated_count: int = Field(default=0, ge=0)
    average_calibration_delta: dict[str, float] = Field(default_factory=dict)


class BenchmarkReport(BaseModel):
    """Serializable benchmark artifact, deliberately outside domain storage."""

    model_config = ConfigDict(extra="forbid")

    benchmark_id: str = Field(min_length=1, max_length=160)
    created_at: str
    provider: str
    model: str
    fixture_digest: str = Field(min_length=64, max_length=64)
    persisted: bool = False
    writes_performed: bool = False
    samples: list[BenchmarkSampleReport] = Field(default_factory=list)
    aggregate: BenchmarkAggregate = Field(default_factory=BenchmarkAggregate)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def enforce_read_only(self) -> "BenchmarkReport":
        if self.persisted or self.writes_performed:
            raise ValueError("benchmark reports cannot be persisted as novel state")
        if any(item.persisted or item.writes_performed for item in self.samples):
            raise ValueError("benchmark samples must remain candidate-only")
        sample_ids = [sample.sample_id for sample in self.samples]
        if len(sample_ids) != len(set(sample_ids)):
            raise ValueError("benchmark sample_id values must be unique")
        return self

    def with_human_ratings(
        self,
        ratings: dict[str, HumanRating],
    ) -> "BenchmarkReport":
        """Return a copy with human scores and machine-minus-human deltas."""

        known_ids = {sample.sample_id for sample in self.samples}
        unknown_ids = sorted(set(ratings) - known_ids)
        if unknown_ids:
            raise ValueError(
                "ratings contain unknown sample_id values: "
                + ", ".join(unknown_ids)
            )
        updated = self.model_copy(deep=True)
        vector_names = (
            "continuity",
            "character_consistency",
            "world_consistency",
            "plot_logic",
            "prose_quality",
            "pacing",
            "emotion",
            "originality",
            "overall",
        )
        for sample in updated.samples:
            rating = ratings.get(sample.sample_id)
            if rating is not None:
                # Revalidate even model_copy/model_construct inputs before
                # treating a value as supplied human evidence.
                sample.human_rating = HumanRating.model_validate(rating.model_dump())
            sample.calibration_delta = {}
            rating = sample.human_rating
            if rating is not None and sample.quality_vector is not None:
                sample.calibration_delta = {
                    name: round(
                        float(getattr(sample.quality_vector, name))
                        - float(getattr(rating, name)),
                        4,
                    )
                    for name in vector_names
                    if getattr(rating, name) is not None
                    or name == "overall"
                }
        updated.aggregate = _aggregate(updated.samples)
        return updated

    def to_blind_review_packet(self) -> BlindReviewPacket:
        """Export only prose and stable IDs for offline human scoring."""

        return BlindReviewPacket(
            benchmark_id=self.benchmark_id,
            created_at=self.created_at,
            samples=[
                BlindReviewSample(
                    sample_id=item.sample_id,
                    scenario_id=item.scenario_id,
                    scenario_label=item.scenario_label,
                    target_characters=item.target_characters,
                    final_content=item.final_content,
                )
                for item in self.samples
            ],
            metadata={
                "machine_scores_included": False,
                "provider_included": False,
                "model_included": False,
                "reviewer_should_rate_each_sample": True,
            },
        )


def _aggregate(samples: list[BenchmarkSampleReport]) -> BenchmarkAggregate:
    count = len(samples)
    vectors = [item.quality_vector for item in samples if item.quality_vector]
    vector_names = (
        "continuity",
        "character_consistency",
        "world_consistency",
        "plot_logic",
        "prose_quality",
        "pacing",
        "emotion",
        "originality",
        "overall",
    )
    average_vector = {
        name: round(sum(float(getattr(vector, name)) for vector in vectors) / len(vectors), 4)
        for name in vector_names
    } if vectors else {}
    rated = [item for item in samples if item.human_rating is not None]
    average_delta = {
        name: round(
            sum(item.calibration_delta[name] for item in rated if name in item.calibration_delta)
            / sum(1 for item in rated if name in item.calibration_delta),
            4,
        )
        for name in vector_names
        if any(name in item.calibration_delta for item in rated)
    }
    return BenchmarkAggregate(
        sample_count=count,
        pass_count=sum(item.status == "pass" for item in samples),
        review_required_count=sum(item.status == "review_required" for item in samples),
        provider_error_count=sum(item.status == "provider_error" for item in samples),
        parse_error_count=sum(item.status == "parse_error" for item in samples),
        average_latency_ms=round(
            sum(sum(stage.latency_ms for stage in item.stage_metrics) for item in samples) / count,
            4,
        ) if count else 0.0,
        average_total_tokens=round(
            sum(sum(stage.total_tokens for stage in item.stage_metrics) for item in samples) / count,
            4,
        ) if count else 0.0,
        average_quality_vector=average_vector,
        human_rated_count=len(rated),
        average_calibration_delta=average_delta,
    )


def aggregate_samples(samples: list[BenchmarkSampleReport]) -> BenchmarkAggregate:
    return _aggregate(samples)
