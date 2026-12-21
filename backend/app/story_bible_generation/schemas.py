from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.llm.schemas import TokenUsage
from app.novels.schemas import StoryBible
from app.planner.schemas import PlannerReasoningEffort


class StoryBibleWorldCandidate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(default="", max_length=256)
    era: str = Field(default="", max_length=512)
    premise: str = Field(default="", max_length=8000)
    geography: list[str] = Field(default_factory=list)
    society: list[str] = Field(default_factory=list)
    technology_or_magic: list[str] = Field(default_factory=list)
    history: list[str] = Field(default_factory=list)
    current_tensions: list[str] = Field(default_factory=list)
    atmosphere: str = Field(default="", max_length=4000)
    metadata: dict[str, Any] = Field(default_factory=dict)


class StoryBibleCharacterCandidate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    canonical_name: str = Field(min_length=1, max_length=256)
    aliases: list[str] = Field(default_factory=list)
    role: str = Field(default="", max_length=256)
    description: str = Field(default="", max_length=8000)
    goal: str = Field(default="", max_length=4000)
    motivation: str = Field(default="", max_length=4000)
    fear: str = Field(default="", max_length=4000)
    flaw: str = Field(default="", max_length=4000)
    strengths: list[str] = Field(default_factory=list)
    secret: str = Field(default="", max_length=8000)
    relationships: list[dict[str, Any]] = Field(default_factory=list)
    initial_state: str = Field(default="", max_length=8000)
    arc_direction: str = Field(default="", max_length=8000)
    voice: str = Field(default="", max_length=4000)
    metadata: dict[str, Any] = Field(default_factory=dict)


class StoryBibleFactionCandidate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=256)
    purpose: str = Field(default="", max_length=4000)
    agenda: str = Field(default="", max_length=8000)
    resources: list[str] = Field(default_factory=list)
    methods: list[str] = Field(default_factory=list)
    internal_conflict: str = Field(default="", max_length=8000)
    relationships: list[dict[str, Any]] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class StoryBibleLocationCandidate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=256)
    description: str = Field(default="", max_length=8000)
    narrative_function: str = Field(default="", max_length=4000)
    sensory_details: list[str] = Field(default_factory=list)
    dangers: list[str] = Field(default_factory=list)
    local_rules: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class StoryBibleRuleCandidate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=256)
    description: str = Field(default="", max_length=8000)
    constraint: str = Field(default="", max_length=8000)
    consequence: str = Field(default="", max_length=8000)
    exceptions: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class StoryBibleTimelineEventCandidate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order: int = Field(ge=1, le=1_000_000)
    event: str = Field(min_length=1, max_length=8000)
    location: str = Field(default="", max_length=256)
    cause: str = Field(default="", max_length=8000)
    consequence: str = Field(default="", max_length=8000)
    participants: list[str] = Field(default_factory=list)
    public_knowledge: str = Field(default="", max_length=4000)
    hidden_truth: str = Field(default="", max_length=8000)
    metadata: dict[str, Any] = Field(default_factory=dict)


class StoryBibleOptionalProposal(BaseModel):
    model_config = ConfigDict(extra="forbid")

    proposal_id: str = Field(min_length=1, max_length=128)
    title: str = Field(min_length=1, max_length=256)
    proposal: str = Field(min_length=1, max_length=4000)
    affected_fields: list[str] = Field(min_length=1, max_length=12)
    rationale: str = Field(default="", max_length=2000)
    risks: str = Field(default="", max_length=2000)
    requires_author_approval: Literal[True]


class StoryBibleCandidate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    world: StoryBibleWorldCandidate = Field(
        default_factory=StoryBibleWorldCandidate
    )
    characters: list[StoryBibleCharacterCandidate] = Field(
        default_factory=list
    )
    factions: list[StoryBibleFactionCandidate] = Field(default_factory=list)
    locations: list[StoryBibleLocationCandidate] = Field(default_factory=list)
    rules: list[StoryBibleRuleCandidate] = Field(default_factory=list)
    themes: list[str] = Field(default_factory=list)
    timeline: list[StoryBibleTimelineEventCandidate] = Field(
        default_factory=list
    )
    optional_proposals: list[StoryBibleOptionalProposal] = Field(
        default_factory=list, max_length=32
    )
    metadata: dict[str, Any] = Field(default_factory=dict)

    @staticmethod
    def _has_meaningful_content(value: Any) -> bool:
        if isinstance(value, str):
            return bool(value.strip())
        if isinstance(value, list):
            return any(
                StoryBibleCandidate._has_meaningful_content(item)
                for item in value
            )
        if isinstance(value, dict):
            return any(
                StoryBibleCandidate._has_meaningful_content(item)
                for item in value.values()
            )
        return value not in (None, False)

    @model_validator(mode="after")
    def require_complete_core(self) -> "StoryBibleCandidate":
        missing: list[str] = []
        world = self.world.model_dump(exclude={"metadata"})
        if not self._has_meaningful_content(world):
            missing.append("world")
        if not self.characters:
            missing.append("characters")
        if not self.locations:
            missing.append("locations")
        if not self.rules:
            missing.append("rules")
        if not self._has_meaningful_content(self.themes):
            missing.append("themes")
        if missing:
            raise ValueError(
                "Complete Story Bible candidate requires non-empty core "
                "sections: " + ", ".join(missing)
            )
        return self

    @model_validator(mode="after")
    def keep_optional_proposals_at_candidate_root(self) -> "StoryBibleCandidate":
        def contains_proposal_key(value: Any) -> bool:
            if isinstance(value, dict):
                return "optional_proposals" in value or any(
                    contains_proposal_key(item) for item in value.values()
                )
            if isinstance(value, list):
                return any(contains_proposal_key(item) for item in value)
            return False

        nested_metadata = {
            "world": self.world.metadata,
            "characters": [item.metadata for item in self.characters],
            "factions": [item.metadata for item in self.factions],
            "locations": [item.metadata for item in self.locations],
            "rules": [item.metadata for item in self.rules],
            "timeline": [item.metadata for item in self.timeline],
            "metadata": self.metadata,
        }
        if contains_proposal_key(nested_metadata):
            raise ValueError(
                "optional_proposals must appear only in the dedicated "
                "candidate-level field"
            )
        return self


class StoryBibleSourceRevisions(BaseModel):
    project_revision: int = Field(ge=1)
    story_bible_revision: int = Field(ge=1)


class StoryBibleGenerateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    instruction: str = Field(min_length=1, max_length=16000)
    provider: str = Field(default="deepseek", min_length=1, max_length=128)
    model: str | None = Field(default=None, max_length=256)
    use_memory: bool = False
    reasoning_effort: PlannerReasoningEffort = "medium"
    temperature: float | None = Field(default=0.25, ge=0.0, le=2.0)
    max_tokens: int | None = Field(default=6000, gt=0, le=32000)


class StoryBibleGenerateResult(BaseModel):
    candidate: StoryBibleCandidate
    source_revisions: StoryBibleSourceRevisions
    provider: str
    model: str
    finish_reason: str | None = None
    usage: TokenUsage | None = None
    latency_ms: float | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    persisted: bool = False


class StoryBibleGenerateResponse(BaseModel):
    code: int = 0
    message: str = "success"
    data: StoryBibleGenerateResult


class StoryBibleAcceptRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    candidate: StoryBibleCandidate
    source_revisions: StoryBibleSourceRevisions


class StoryBibleAcceptResult(BaseModel):
    story_bible: StoryBible
    source_revisions: StoryBibleSourceRevisions
    persisted: Literal[True] = True


class StoryBibleAcceptResponse(BaseModel):
    code: int = 0
    message: str = "success"
    data: StoryBibleAcceptResult
