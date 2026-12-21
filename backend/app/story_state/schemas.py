from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


KnowledgePerspective = Literal[
    "WORLD_TRUTH",
    "CHARACTER_KNOWLEDGE",
    "CHARACTER_BELIEF",
    "READER_KNOWLEDGE",
    "RUMOR",
    "HYPOTHESIS",
    "LIE",
]
WorldStateType = Literal[
    "world",
    "inventory",
    "location",
    "injury",
    "life_state",
    "resource",
    "timeline_event",
    "arc_progress",
]
ChapterStateDeltaStatus = Literal[
    "validated",
    "needs_revalidation",
    "retracted",
]
StoryStateProjectionStatus = Literal[
    "pending",
    "processing",
    "completed",
    "no_change",
    "failed",
]
StoryStateSourceType = Literal[
    "full_book_blueprint",
    "story_arc",
    "chapter_plan",
    "accepted_manuscript",
]
ForeshadowStatus = Literal[
    "planned",
    "seeded",
    "reinforced",
    "misdirected",
    "partially_revealed",
    "paid_off",
    "abandoned",
]
NarrativeQuestionStatus = Literal[
    "planned",
    "open",
    "progressed",
    "partially_answered",
    "resolved",
    "abandoned",
]
NarrativeThreadStatus = Literal[
    "planned",
    "introduced",
    "advanced",
    "resolved",
    "abandoned",
]


class StoryStateSource(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    source_type: StoryStateSourceType
    source_id: str = Field(min_length=1, max_length=128)
    source_revision: int = Field(ge=1)
    chapter_number: int | None = Field(default=None, ge=1, le=1_000_000)

    @model_validator(mode="after")
    def require_manuscript_coordinate(self) -> "StoryStateSource":
        if (
            self.source_type == "accepted_manuscript"
            and self.chapter_number is None
        ):
            raise ValueError(
                "accepted_manuscript Story State source requires chapter_number"
            )
        if (
            self.source_type != "accepted_manuscript"
            and self.chapter_number is not None
        ):
            raise ValueError(
                "planned Story State sources must not claim an occurred chapter"
            )
        return self


class StoryStateScheduleChapterSource(BaseModel):
    model_config = ConfigDict(extra="forbid")

    chapter_plan_id: str = Field(min_length=1, max_length=128)
    chapter_number: int = Field(ge=1)
    revision: int = Field(ge=1)
    content_digest: str = Field(pattern=r"^[0-9a-f]{64}$")


class StoryStateScheduleRepairSource(StoryStateSource):
    # A separate union member preserves the exact serialization of old sources.
    source_type: Literal["story_state_plan"] = "story_state_plan"
    base_plan_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    algorithm: Literal["accepted_chapter_participants_v1"] = "accepted_chapter_participants_v1"
    chapter_source_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    chapter_sources: list[StoryStateScheduleChapterSource] = Field(min_length=1)


class StoryStateScheduleRepairPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_plan_id: str = Field(min_length=1, max_length=128)
    expected_plan_revision: int = Field(ge=1)
    expected_plan_digest: str = Field(pattern=r"^[0-9a-f]{64}$")


class StoryStateScheduleRepairRequest(StoryStateScheduleRepairPreviewRequest):
    expected_source_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    confirm: Literal[True]


class StateEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    excerpt: str = Field(min_length=1, max_length=4000)
    reason: str = Field(min_length=1, max_length=2000)
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    start_offset: int | None = Field(default=None, ge=0)
    end_offset: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def validate_offsets(self) -> "StateEvidence":
        if (self.start_offset is None) != (self.end_offset is None):
            raise ValueError("evidence offsets must be supplied together")
        if (
            self.start_offset is not None
            and self.end_offset is not None
            and self.end_offset <= self.start_offset
        ):
            raise ValueError("evidence end_offset must be greater than start")
        return self


class PlannedNarrativeThread(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    thread_id: str = Field(min_length=1, max_length=128)
    thread_type: Literal[
        "mainline",
        "subplot",
        "promise",
        "character_goal",
        "relationship_arc",
    ]
    title: str = Field(min_length=1, max_length=256)
    objective: str = Field(min_length=1, max_length=4000)
    open_chapter: int = Field(ge=1, le=1_000_000)
    resolution_chapter_start: int = Field(ge=1, le=1_000_000)
    resolution_chapter_end: int = Field(ge=1, le=1_000_000)
    importance: float = Field(default=0.5, ge=0.0, le=1.0)
    entity_ids: list[str] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def validate_window(self) -> "PlannedNarrativeThread":
        if not (
            self.open_chapter
            <= self.resolution_chapter_start
            <= self.resolution_chapter_end
        ):
            raise ValueError("narrative thread resolution window is invalid")
        return self


class PlannedForeshadow(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    foreshadow_id: str = Field(min_length=1, max_length=128)
    setup: str = Field(min_length=1, max_length=4000)
    intended_payoff: str = Field(min_length=1, max_length=4000)
    setup_chapter_start: int = Field(ge=1, le=1_000_000)
    setup_chapter_end: int = Field(ge=1, le=1_000_000)
    earliest_payoff_chapter: int = Field(ge=1, le=1_000_000)
    latest_payoff_chapter: int = Field(ge=1, le=1_000_000)
    importance: float = Field(default=0.5, ge=0.0, le=1.0)
    knowledge_perspective: KnowledgePerspective = "READER_KNOWLEDGE"
    knowledge_holder_entity_ids: list[str] = Field(
        default_factory=list,
        max_length=100,
    )

    @model_validator(mode="after")
    def validate_window(self) -> "PlannedForeshadow":
        if not (
            self.setup_chapter_start
            <= self.setup_chapter_end
            < self.earliest_payoff_chapter
            <= self.latest_payoff_chapter
        ):
            raise ValueError("foreshadow setup/payoff window is invalid")
        return self


class PlannedNarrativeQuestion(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    question_id: str = Field(min_length=1, max_length=128)
    question: str = Field(min_length=1, max_length=4000)
    open_chapter: int = Field(ge=1, le=1_000_000)
    resolution_chapter_start: int = Field(ge=1, le=1_000_000)
    resolution_chapter_end: int = Field(ge=1, le=1_000_000)
    importance: float = Field(default=0.5, ge=0.0, le=1.0)
    reader_interest: float = Field(default=0.5, ge=0.0, le=1.0)

    @model_validator(mode="after")
    def validate_window(self) -> "PlannedNarrativeQuestion":
        if not (
            self.open_chapter
            <= self.resolution_chapter_start
            <= self.resolution_chapter_end
        ):
            raise ValueError("narrative question resolution window is invalid")
        return self


class StoryStatePlan(BaseModel):
    """Planned promises; never evidence that an event has occurred."""

    model_config = ConfigDict(extra="forbid")

    novel_id: str = Field(min_length=1, max_length=128)
    plan_revision: int = Field(ge=1)
    source: StoryStateScheduleRepairSource | StoryStateSource
    threads: list[PlannedNarrativeThread] = Field(
        default_factory=list,
        max_length=500,
    )
    foreshadows: list[PlannedForeshadow] = Field(
        default_factory=list,
        max_length=500,
    )
    questions: list[PlannedNarrativeQuestion] = Field(
        default_factory=list,
        max_length=500,
    )

    @model_validator(mode="after")
    def require_planning_source(self) -> "StoryStatePlan":
        if self.source.source_type == "accepted_manuscript":
            raise ValueError("StoryStatePlan cannot use an occurred source")
        identifiers = [
            *(item.thread_id for item in self.threads),
            *(item.foreshadow_id for item in self.foreshadows),
            *(item.question_id for item in self.questions),
        ]
        if len(identifiers) != len(set(identifiers)):
            raise ValueError("StoryStatePlan registry IDs must be unique")
        return self


class StoryStateScheduleRepairPreviewResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    candidate: StoryStatePlan
    source_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    persisted: Literal[False] = False


class StoryStateScheduleRepairPreviewResponse(BaseModel):
    code: int = 0
    message: str = "success"
    data: StoryStateScheduleRepairPreviewResult


class StoryStateContinuationRequest(BaseModel):
    """Move still-open planning obligations into an accepted continuation arc."""

    model_config = ConfigDict(extra="forbid")

    arc_id: str = Field(min_length=1, max_length=128)
    expected_plan_revision: int = Field(ge=1)
    payoff_chapter_start: int = Field(ge=1, le=1_000_000)
    payoff_chapter_end: int = Field(ge=1, le=1_000_000)

    @model_validator(mode="after")
    def validate_window(self) -> "StoryStateContinuationRequest":
        if self.payoff_chapter_start > self.payoff_chapter_end:
            raise ValueError("continuation payoff window is reversed")
        return self


class ProposedStateEvidence(BaseModel):
    """Candidate evidence; offsets are resolved against accepted prose later."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    excerpt: str = Field(min_length=1, max_length=120)
    reason: str = Field(min_length=1, max_length=2000)
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)


class ProposedWorldStateDelta(BaseModel):
    """Optional, non-authoritative world-state change from Review."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    state_type: WorldStateType
    subject_entity_id: str = Field(min_length=1, max_length=128)
    key: str = Field(min_length=1, max_length=128)
    after: str = Field(min_length=1, max_length=4000)
    perspective: Literal["WORLD_TRUTH"] = "WORLD_TRUTH"
    evidence: ProposedStateEvidence

    @model_validator(mode="after")
    def validate_world_change(self) -> "ProposedWorldStateDelta":
        if self.state_type == "location" and self.key != "current_location":
            raise ValueError("location proposals must use current_location")
        if self.state_type == "life_state":
            if self.key != "life_state":
                raise ValueError("life_state proposals must use life_state key")
            if self.after.casefold() not in {"alive", "dead", "存活", "死亡"}:
                raise ValueError("life_state proposal must be alive or dead")
        return self


class ProposedCharacterFieldChange(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    field: Literal[
        "long_term_goal",
        "short_term_goal",
        "desire",
        "fear",
        "secret",
        "misunderstanding",
        "emotion",
        "stance",
        "resource",
        "pressure",
        "recent_stimulus",
        "decision",
    ]
    after: str = Field(min_length=1, max_length=4000)
    perspective: KnowledgePerspective = "WORLD_TRUTH"
    knowledge_holder_entity_id: str | None = Field(
        default=None,
        max_length=128,
    )
    evidence: ProposedStateEvidence

    @model_validator(mode="after")
    def require_subjective_holder(self) -> "ProposedCharacterFieldChange":
        if self.perspective in {
            "CHARACTER_KNOWLEDGE",
            "CHARACTER_BELIEF",
            "RUMOR",
            "HYPOTHESIS",
            "LIE",
        } and not self.knowledge_holder_entity_id:
            raise ValueError("subjective state proposal requires a holder")
        return self


class ProposedCharacterStateDelta(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    character_entity_id: str = Field(min_length=1, max_length=128)
    changes: list[ProposedCharacterFieldChange] = Field(
        min_length=1,
        max_length=30,
    )

    @model_validator(mode="after")
    def require_unique_fields(self) -> "ProposedCharacterStateDelta":
        fields = [item.field for item in self.changes]
        if len(fields) != len(set(fields)):
            raise ValueError("character proposal fields must be unique")
        return self


class ProposedRelationshipMetricChange(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    metric: Literal[
        "trust",
        "affection",
        "hostility",
        "dependence",
        "fear",
        "respect",
    ]
    after: float = Field(ge=0.0, le=1.0)
    evidence: ProposedStateEvidence
    allow_large_change: bool = False
    large_change_justification: str = Field(default="", max_length=2000)


class ProposedRelationshipStateDelta(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    from_character_entity_id: str = Field(min_length=1, max_length=128)
    to_character_entity_id: str = Field(min_length=1, max_length=128)
    metric_changes: list[ProposedRelationshipMetricChange] = Field(
        default_factory=list,
        max_length=20,
    )
    public_relationship_after: str | None = Field(default=None, max_length=1000)
    hidden_intention_after: str | None = Field(default=None, max_length=2000)
    evidence: ProposedStateEvidence

    @model_validator(mode="after")
    def validate_directional_proposal(
        self,
    ) -> "ProposedRelationshipStateDelta":
        if self.from_character_entity_id == self.to_character_entity_id:
            raise ValueError("relationship state proposal must be directional")
        if not self.metric_changes and all(
            value is None
            for value in (
                self.public_relationship_after,
                self.hidden_intention_after,
            )
        ):
            raise ValueError("relationship state proposal requires a change")
        metrics = [item.metric for item in self.metric_changes]
        if len(metrics) != len(set(metrics)):
            raise ValueError("relationship proposal metrics must be unique")
        return self


class ProposedForeshadowStateDelta(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    foreshadow_id: str = Field(min_length=1, max_length=128)
    after: ForeshadowStatus
    evidence: ProposedStateEvidence


class ProposedNarrativeQuestionStateDelta(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    question_id: str = Field(min_length=1, max_length=128)
    after: NarrativeQuestionStatus
    partial_answer: str = Field(default="", max_length=4000)
    evidence: ProposedStateEvidence

    @model_validator(mode="after")
    def require_partial_answer(
        self,
    ) -> "ProposedNarrativeQuestionStateDelta":
        if self.after == "partially_answered" and not self.partial_answer:
            raise ValueError("partial answer text is required")
        return self


class ProposedNarrativeThreadStateDelta(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    thread_id: str = Field(min_length=1, max_length=128)
    after: NarrativeThreadStatus
    progress_summary: str = Field(min_length=1, max_length=4000)
    evidence: ProposedStateEvidence


class ChapterStateDeltaProposal(BaseModel):
    """Non-authoritative Review output frozen with a Manuscript candidate."""

    model_config = ConfigDict(extra="forbid")

    character_changes: list[ProposedCharacterStateDelta] = Field(
        default_factory=list,
        max_length=100,
    )
    relationship_changes: list[ProposedRelationshipStateDelta] = Field(
        default_factory=list,
        max_length=100,
    )
    world_changes: list[ProposedWorldStateDelta] = Field(
        default_factory=list,
        max_length=200,
    )
    foreshadow_changes: list[ProposedForeshadowStateDelta] = Field(
        default_factory=list,
        max_length=100,
    )
    question_changes: list[ProposedNarrativeQuestionStateDelta] = Field(
        default_factory=list,
        max_length=100,
    )
    thread_changes: list[ProposedNarrativeThreadStateDelta] = Field(
        default_factory=list,
        max_length=100,
    )

    @model_validator(mode="after")
    def require_change_and_unique_coordinates(
        self,
    ) -> "ChapterStateDeltaProposal":
        if not any(
            (
                self.character_changes,
                self.relationship_changes,
                self.world_changes,
                self.foreshadow_changes,
                self.question_changes,
                self.thread_changes,
            )
        ):
            raise ValueError("ChapterStateDeltaProposal requires a change")
        coordinates = [
            *(f"character:{item.character_entity_id}" for item in self.character_changes),
            *(
                "relationship:"
                f"{item.from_character_entity_id}->{item.to_character_entity_id}"
                for item in self.relationship_changes
            ),
            *(
                f"world:{item.state_type}:{item.subject_entity_id}:{item.key}"
                for item in self.world_changes
            ),
            *(f"foreshadow:{item.foreshadow_id}" for item in self.foreshadow_changes),
            *(f"question:{item.question_id}" for item in self.question_changes),
            *(f"thread:{item.thread_id}" for item in self.thread_changes),
        ]
        if len(coordinates) != len(set(coordinates)):
            raise ValueError("Story State proposal coordinates must be unique")
        return self


class CharacterFieldChange(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    field: Literal[
        "long_term_goal",
        "short_term_goal",
        "desire",
        "fear",
        "secret",
        "misunderstanding",
        "emotion",
        "stance",
        "resource",
        "pressure",
        "recent_stimulus",
        "decision",
    ]
    before: str = Field(default="", max_length=4000)
    after: str = Field(min_length=1, max_length=4000)
    perspective: KnowledgePerspective = "WORLD_TRUTH"
    knowledge_holder_entity_id: str | None = Field(
        default=None,
        max_length=128,
    )
    evidence: StateEvidence

    @model_validator(mode="after")
    def validate_change(self) -> "CharacterFieldChange":
        if self.before == self.after:
            raise ValueError("character state must actually change")
        if self.perspective in {
            "CHARACTER_KNOWLEDGE",
            "CHARACTER_BELIEF",
            "RUMOR",
            "HYPOTHESIS",
            "LIE",
        } and not self.knowledge_holder_entity_id:
            raise ValueError("subjective state requires a knowledge holder")
        return self


class CharacterStateDelta(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    character_entity_id: str = Field(min_length=1, max_length=128)
    changes: list[CharacterFieldChange] = Field(min_length=1, max_length=30)


class RelationshipMetricChange(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    metric: Literal[
        "trust",
        "affection",
        "hostility",
        "dependence",
        "fear",
        "respect",
    ]
    before: float = Field(ge=0.0, le=1.0)
    after: float = Field(ge=0.0, le=1.0)
    evidence: StateEvidence
    allow_large_change: bool = False
    large_change_justification: str = Field(default="", max_length=2000)

    @model_validator(mode="after")
    def validate_change(self) -> "RelationshipMetricChange":
        delta = abs(self.after - self.before)
        if delta == 0:
            raise ValueError("relationship metric must actually change")
        if delta > 0.35 and not (
            self.allow_large_change and self.large_change_justification
        ):
            raise ValueError(
                "relationship metric jump above 0.35 requires justification"
            )
        return self


class RelationshipStateDelta(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    from_character_entity_id: str = Field(min_length=1, max_length=128)
    to_character_entity_id: str = Field(min_length=1, max_length=128)
    metric_changes: list[RelationshipMetricChange] = Field(
        default_factory=list,
        max_length=20,
    )
    public_relationship_before: str = Field(default="", max_length=1000)
    public_relationship_after: str = Field(default="", max_length=1000)
    hidden_intention_before: str = Field(default="", max_length=2000)
    hidden_intention_after: str = Field(default="", max_length=2000)
    evidence: StateEvidence

    @model_validator(mode="after")
    def validate_directional_change(self) -> "RelationshipStateDelta":
        if self.from_character_entity_id == self.to_character_entity_id:
            raise ValueError("relationship state must be directional")
        textual_change = (
            self.public_relationship_before != self.public_relationship_after
            or self.hidden_intention_before != self.hidden_intention_after
        )
        if not self.metric_changes and not textual_change:
            raise ValueError("relationship state must actually change")
        return self


class KnowledgeStateDelta(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    proposition_id: str = Field(min_length=1, max_length=128)
    statement: str = Field(min_length=1, max_length=4000)
    perspective: KnowledgePerspective
    knowledge_holder_entity_id: str | None = Field(
        default=None,
        max_length=128,
    )
    before: Literal["unknown", "suspected", "believed", "known", "rejected"]
    after: Literal["unknown", "suspected", "believed", "known", "rejected"]
    evidence: StateEvidence

    @model_validator(mode="after")
    def validate_knowledge(self) -> "KnowledgeStateDelta":
        if self.before == self.after:
            raise ValueError("knowledge state must actually change")
        if self.perspective != "WORLD_TRUTH" and not (
            self.knowledge_holder_entity_id
            or self.perspective == "READER_KNOWLEDGE"
        ):
            raise ValueError("subjective knowledge requires a holder")
        return self


class ForeshadowStateDelta(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    foreshadow_id: str = Field(min_length=1, max_length=128)
    before: ForeshadowStatus
    after: ForeshadowStatus
    evidence: StateEvidence

    @model_validator(mode="after")
    def validate_transition(self) -> "ForeshadowStateDelta":
        allowed = {
            "planned": {"seeded", "abandoned"},
            "seeded": {
                "reinforced",
                "misdirected",
                "partially_revealed",
                "paid_off",
                "abandoned",
            },
            "reinforced": {
                "reinforced",
                "misdirected",
                "partially_revealed",
                "paid_off",
                "abandoned",
            },
            "misdirected": {
                "reinforced",
                "partially_revealed",
                "paid_off",
                "abandoned",
            },
            "partially_revealed": {"reinforced", "paid_off", "abandoned"},
            "paid_off": set(),
            "abandoned": set(),
        }
        if self.after not in allowed[self.before]:
            raise ValueError(
                f"invalid foreshadow transition: {self.before}->{self.after}"
            )
        return self


class NarrativeQuestionStateDelta(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    question_id: str = Field(min_length=1, max_length=128)
    before: NarrativeQuestionStatus
    after: NarrativeQuestionStatus
    partial_answer: str = Field(default="", max_length=4000)
    evidence: StateEvidence

    @model_validator(mode="after")
    def validate_transition(self) -> "NarrativeQuestionStateDelta":
        allowed = {
            "planned": {"open", "abandoned"},
            "open": {
                "progressed",
                "partially_answered",
                "resolved",
                "abandoned",
            },
            "progressed": {
                "progressed",
                "partially_answered",
                "resolved",
                "abandoned",
            },
            "partially_answered": {
                "progressed",
                "partially_answered",
                "resolved",
                "abandoned",
            },
            "resolved": set(),
            "abandoned": set(),
        }
        if self.after not in allowed[self.before]:
            raise ValueError(
                "invalid narrative question transition: "
                f"{self.before}->{self.after}"
            )
        if self.after == "partially_answered" and not self.partial_answer:
            raise ValueError("partial answer text is required")
        return self


class NarrativeThreadStateDelta(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    thread_id: str = Field(min_length=1, max_length=128)
    before: NarrativeThreadStatus
    after: NarrativeThreadStatus
    progress_summary: str = Field(min_length=1, max_length=4000)
    evidence: StateEvidence

    @model_validator(mode="after")
    def validate_change(self) -> "NarrativeThreadStateDelta":
        allowed = {
            "planned": {"introduced", "abandoned"},
            "introduced": {"advanced", "resolved", "abandoned"},
            "advanced": {"advanced", "resolved", "abandoned"},
            "resolved": set(),
            "abandoned": set(),
        }
        if self.after not in allowed[self.before]:
            raise ValueError(
                f"invalid narrative thread transition: "
                f"{self.before}->{self.after}"
            )
        return self


class WorldStateDelta(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    state_type: WorldStateType
    subject_entity_id: str = Field(min_length=1, max_length=128)
    key: str = Field(min_length=1, max_length=128)
    before: str = Field(default="", max_length=4000)
    after: str = Field(min_length=1, max_length=4000)
    perspective: KnowledgePerspective = "WORLD_TRUTH"
    evidence: StateEvidence

    @model_validator(mode="after")
    def validate_change(self) -> "WorldStateDelta":
        if self.before == self.after:
            raise ValueError("world state must actually change")
        return self


class ChapterStateDelta(BaseModel):
    """An occurred-state proposal bound to one accepted Manuscript revision."""

    model_config = ConfigDict(extra="forbid")

    delta_id: str = Field(min_length=1, max_length=128)
    novel_id: str = Field(min_length=1, max_length=128)
    manuscript_chapter_id: str = Field(min_length=1, max_length=128)
    manuscript_revision: int = Field(ge=1)
    chapter_number: int = Field(ge=1, le=1_000_000)
    source: StoryStateSource
    character_changes: list[CharacterStateDelta] = Field(
        default_factory=list,
        max_length=100,
    )
    relationship_changes: list[RelationshipStateDelta] = Field(
        default_factory=list,
        max_length=100,
    )
    knowledge_changes: list[KnowledgeStateDelta] = Field(
        default_factory=list,
        max_length=200,
    )
    world_changes: list[WorldStateDelta] = Field(
        default_factory=list,
        max_length=200,
    )
    foreshadow_changes: list[ForeshadowStateDelta] = Field(
        default_factory=list,
        max_length=100,
    )
    question_changes: list[NarrativeQuestionStateDelta] = Field(
        default_factory=list,
        max_length=100,
    )
    thread_changes: list[NarrativeThreadStateDelta] = Field(
        default_factory=list,
        max_length=100,
    )

    @model_validator(mode="after")
    def require_accepted_source_and_change(self) -> "ChapterStateDelta":
        if self.source.source_type != "accepted_manuscript":
            raise ValueError(
                "ChapterStateDelta can only use accepted_manuscript source"
            )
        if (
            self.source.source_id != self.manuscript_chapter_id
            or self.source.source_revision != self.manuscript_revision
            or self.source.chapter_number != self.chapter_number
        ):
            raise ValueError(
                "ChapterStateDelta coordinates must match its source"
            )
        groups = (
            self.character_changes,
            self.relationship_changes,
            self.knowledge_changes,
            self.world_changes,
            self.foreshadow_changes,
            self.question_changes,
            self.thread_changes,
        )
        if not any(groups):
            raise ValueError("ChapterStateDelta requires at least one change")
        return self


class NovelStateSnapshot(BaseModel):
    """Derived read model. It is rebuilt from validated accepted deltas."""

    model_config = ConfigDict(extra="forbid")

    novel_id: str = Field(min_length=1, max_length=128)
    snapshot_revision: int = Field(ge=1)
    through_chapter: int = Field(ge=0, le=1_000_000)
    applied_delta_ids: list[str] = Field(default_factory=list, max_length=20_000)
    character_states: dict[str, dict[str, Any]] = Field(default_factory=dict)
    relationship_states: dict[str, dict[str, Any]] = Field(default_factory=dict)
    knowledge_states: dict[str, dict[str, Any]] = Field(default_factory=dict)
    world_states: dict[str, dict[str, Any]] = Field(default_factory=dict)
    foreshadow_states: dict[str, ForeshadowStatus] = Field(default_factory=dict)
    question_states: dict[str, NarrativeQuestionStatus] = Field(
        default_factory=dict
    )
    thread_states: dict[str, NarrativeThreadStatus] = Field(default_factory=dict)
    source_digest: str = Field(min_length=64, max_length=64)

    @model_validator(mode="after")
    def validate_replay_identity(self) -> "NovelStateSnapshot":
        if len(self.applied_delta_ids) != len(set(self.applied_delta_ids)):
            raise ValueError("snapshot cannot apply the same delta twice")
        return self


class ChapterStateDeltaRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    delta: ChapterStateDelta
    delta_digest: str = Field(min_length=64, max_length=64)
    status: ChapterStateDeltaStatus
    invalidated_by_delta_id: str | None = None
    created_at: str
    updated_at: str


class StoryStateProjectionResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    delta: ChapterStateDeltaRecord
    snapshot: NovelStateSnapshot
    invalidated_delta_count: int = Field(ge=0)
    idempotent: bool = False


class StoryStateProjectionJob(BaseModel):
    model_config = ConfigDict(extra="forbid")

    projection_id: str
    novel_id: str
    manuscript_chapter_id: str
    manuscript_revision: int = Field(ge=1)
    chapter_number: int = Field(ge=1, le=1_000_000)
    status: StoryStateProjectionStatus
    attempts: int = Field(ge=0)
    delta_id: str | None = None
    snapshot_revision: int | None = Field(default=None, ge=1)
    invalidated_delta_count: int = Field(default=0, ge=0)
    last_error: str = ""
    created_at: str
    updated_at: str
    completed_at: str | None = None


class StoryStatePlanRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    plan_id: str
    plan: StoryStatePlan
    plan_digest: str = Field(min_length=64, max_length=64)
    is_current: bool = True
    created_at: str


class StoryStateObligationIssue(BaseModel):
    model_config = ConfigDict(extra="forbid")

    issue_type: Literal[
        "thread_introduction_due",
        "thread_introduction_overdue",
        "thread_resolution_due",
        "thread_resolution_overdue",
        "foreshadow_setup_due",
        "foreshadow_setup_overdue",
        "foreshadow_payoff_due",
        "foreshadow_payoff_overdue",
        "question_open_due",
        "question_open_overdue",
        "question_resolution_due",
        "question_resolution_overdue",
    ]
    registry_id: str
    status: str
    due_chapter_start: int = Field(ge=1)
    due_chapter_end: int = Field(ge=1)
    importance: float = Field(default=0.5, ge=0.0, le=1.0)
    detail: str


class StoryStateObligationReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    novel_id: str
    plan_revision: int = Field(ge=1)
    as_of_chapter: int = Field(ge=1)
    snapshot_revision: int | None = Field(default=None, ge=1)
    through_chapter: int = Field(ge=0)
    overdue_count: int = Field(ge=0)
    due_count: int = Field(ge=0)
    issues: list[StoryStateObligationIssue] = Field(default_factory=list)


class StoryStateProjectionResponse(BaseModel):
    code: int = 0
    message: str = "success"
    data: StoryStateProjectionResult


class NovelStateSnapshotResponse(BaseModel):
    code: int = 0
    message: str = "success"
    data: NovelStateSnapshot


class ChapterStateDeltaListResponse(BaseModel):
    code: int = 0
    message: str = "success"
    data: list[ChapterStateDeltaRecord] = Field(default_factory=list)


class StoryStateProjectionJobListResponse(BaseModel):
    code: int = 0
    message: str = "success"
    data: list[StoryStateProjectionJob] = Field(default_factory=list)


class StoryStatePlanResponse(BaseModel):
    code: int = 0
    message: str = "success"
    data: StoryStatePlanRecord


class StoryStateObligationReportResponse(BaseModel):
    code: int = 0
    message: str = "success"
    data: StoryStateObligationReport
