from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


SceneRhythm = Literal[
    "quiet",
    "build",
    "tension",
    "revelation",
    "aftermath",
    "release",
    "climax",
]
SceneStateChangeType = Literal[
    "action",
    "knowledge",
    "relationship",
    "emotion",
    "resource",
    "decision",
]


class SceneStateChange(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    change_type: SceneStateChangeType
    summary: str = Field(min_length=1, max_length=2000)
    evidence_target: str = Field(default="", max_length=500)


class SceneContract(BaseModel):
    """A deterministic contract for one scene; it is not prose."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    scene_id: str = Field(min_length=1, max_length=160)
    chapter_plan_id: str = Field(min_length=1, max_length=128)
    chapter_plan_revision: int = Field(ge=1)
    chapter_number: int = Field(ge=1, le=1_000_000)
    order: int = Field(ge=1, le=100_000)
    beat_id: str = Field(min_length=1, max_length=128)
    title: str = Field(min_length=1, max_length=256)
    pov_character_id: str | None = Field(default=None, max_length=128)
    pov_character_name: str = Field(default="", max_length=256)
    participant_ids: list[str] = Field(default_factory=list, max_length=32)
    location_id: str | None = Field(default=None, max_length=128)
    time: str = Field(default="", max_length=256)
    # These markers are optional because Canon IDs are not normally printed
    # in prose.  When planning supplies them, the validator can enforce the
    # corresponding POV/location/participant contract without guessing.
    pov_markers: list[str] = Field(default_factory=list, max_length=16)
    location_markers: list[str] = Field(default_factory=list, max_length=16)
    time_markers: list[str] = Field(default_factory=list, max_length=16)
    participant_markers: dict[str, list[str]] = Field(
        default_factory=dict,
        max_length=32,
    )
    required_terms: list[str] = Field(default_factory=list, max_length=32)
    forbidden_terms: list[str] = Field(default_factory=list, max_length=32)
    reserved_terms: list[str] = Field(default_factory=list, max_length=32)
    state_change_markers: list[str] = Field(
        default_factory=list,
        max_length=16,
    )
    closing_state_markers: list[str] = Field(
        default_factory=list,
        max_length=16,
    )
    rhythm: SceneRhythm = "build"
    surface_objective: str = Field(min_length=1, max_length=4000)
    conflict: str = Field(default="", max_length=4000)
    information_reveal: str = Field(default="", max_length=4000)
    turning_point: str = Field(min_length=1, max_length=4000)
    opening_state: str = Field(min_length=1, max_length=4000)
    exit_state: str = Field(min_length=1, max_length=4000)
    required_changes: list[SceneStateChange] = Field(
        min_length=1,
        max_length=8,
    )
    target_word_count: int = Field(ge=0, le=1_000_000)
    source_digest: str = Field(min_length=64, max_length=64)

    @model_validator(mode="after")
    def require_state_change(self) -> "SceneContract":
        if self.opening_state == self.exit_state:
            raise ValueError("Scene Contract must change state")
        if not any(item.summary.strip() for item in self.required_changes):
            raise ValueError("Scene Contract requires a state-change summary")
        return self


class ScenePlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    chapter_plan_id: str = Field(min_length=1, max_length=128)
    chapter_plan_revision: int = Field(ge=1)
    chapter_number: int = Field(ge=1, le=1_000_000)
    source_digest: str = Field(min_length=64, max_length=64)
    scenes: list[SceneContract] = Field(min_length=1, max_length=12)

    @model_validator(mode="after")
    def validate_sequence(self) -> "ScenePlan":
        if [item.order for item in self.scenes] != list(
            range(1, len(self.scenes) + 1)
        ):
            raise ValueError("Scene Contract orders must be contiguous")
        if any(
            item.chapter_plan_id != self.chapter_plan_id
            or item.chapter_plan_revision != self.chapter_plan_revision
            or item.chapter_number != self.chapter_number
            for item in self.scenes
        ):
            raise ValueError("Scene Contract source coordinates do not match")
        return self


class SceneValidationIssue(BaseModel):
    """A deterministic, machine-readable Scene Contract violation."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    code: str = Field(min_length=1, max_length=128)
    message: str = Field(min_length=1, max_length=2000)
    evidence: str = Field(default="", max_length=500)
    scene_id: str = Field(min_length=1, max_length=160)


class SceneValidationResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scene_id: str = Field(min_length=1, max_length=160)
    valid: bool
    content_hash: str = Field(min_length=64, max_length=64)
    issues: list[SceneValidationIssue] = Field(default_factory=list, max_length=64)

    @property
    def violation_codes(self) -> list[str]:
        return [issue.code for issue in self.issues]
