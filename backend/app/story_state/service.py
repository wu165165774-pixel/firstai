from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from datetime import datetime
from typing import Any

from app.consistency.schemas import ConsistencyFactCandidate
from app.manuscripts.storage import ManuscriptStorage
from app.novels.schemas import ChapterPlan, EntityResolveRequest
from app.novels.service import NovelProjectService
from app.novels.storage import (
    NovelProjectNotFoundError,
    NovelProjectStorage,
)

from .schemas import (
    ChapterStateDelta,
    CharacterFieldChange,
    CharacterStateDelta,
    ForeshadowStateDelta,
    KnowledgeStateDelta,
    NarrativeQuestionStateDelta,
    NarrativeThreadStateDelta,
    NovelStateSnapshot,
    ProposedStateEvidence,
    RelationshipMetricChange,
    RelationshipStateDelta,
    StateEvidence,
    PlannedForeshadow,
    PlannedNarrativeQuestion,
    PlannedNarrativeThread,
    StoryStateObligationIssue,
    StoryStateObligationReport,
    StoryStateContinuationRequest,
    StoryStatePlan,
    StoryStatePlanRecord,
    StoryStateScheduleRepairPreviewRequest,
    StoryStateScheduleRepairPreviewResult,
    StoryStateScheduleRepairRequest,
    StoryStateProjectionResult,
    StoryStateProjectionJob,
    StoryStateSource,
    WorldStateDelta,
)
from .storage import (
    StoryStateConflictError,
    StoryStateNotFoundError,
    StoryStateStorage,
)


def _canonical_json(value: object) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )


def _stable_id(prefix: str, value: object) -> str:
    digest = hashlib.sha256(
        _canonical_json(value).encode("utf-8")
    ).hexdigest()
    return f"{prefix}_{digest[:40]}"


class StoryStateNoChangeError(StoryStateConflictError):
    pass


def late_book_foreshadow_policy(
    *,
    chapter_number: int,
    total_chapters: int | None,
) -> dict[str, int | bool | None]:
    """Return the deterministic no-new-foreshadowing book phase."""

    if not total_chapters or total_chapters < 1:
        return {
            "enabled": False,
            "total_chapters": total_chapters,
            "cutoff_chapter": None,
            "current_chapter": chapter_number,
            "is_late_book": False,
            "new_foreshadow_allowed": True,
        }
    cutoff = (total_chapters * 9 + 9) // 10
    is_late_book = chapter_number > cutoff
    return {
        "enabled": True,
        "total_chapters": total_chapters,
        "cutoff_chapter": cutoff,
        "current_chapter": chapter_number,
        "is_late_book": is_late_book,
        "new_foreshadow_allowed": not is_late_book,
    }


class StoryStateService:
    """Validate accepted facts and project them into the occurred-state ledger."""

    def __init__(
        self,
        storage: StoryStateStorage | None = None,
        manuscript_storage: ManuscriptStorage | None = None,
        novel_service: NovelProjectService | None = None,
    ) -> None:
        self.manuscript_storage = manuscript_storage or ManuscriptStorage()
        self.storage = storage or StoryStateStorage(
            self.manuscript_storage.db_path
        )
        self.novel_service = novel_service or NovelProjectService(
            NovelProjectStorage(self.manuscript_storage.db_path)
        )

    @staticmethod
    def _evidence(
        content: str,
        fact: ConsistencyFactCandidate,
    ) -> StateEvidence:
        start = content.find(fact.evidence)
        if start < 0:
            raise StoryStateConflictError(
                "State evidence must be an exact excerpt of the accepted "
                f"Manuscript content: {fact.fact_id or fact.fact_type}"
            )
        return StateEvidence(
            excerpt=fact.evidence,
            reason=(
                "Accepted consistency fact projected into the occurred "
                "Story State ledger."
            ),
            confidence=fact.confidence,
            start_offset=start,
            end_offset=start + len(fact.evidence),
        )

    @staticmethod
    def _subject_id(fact: ConsistencyFactCandidate) -> str:
        if not fact.subject_entity_id:
            raise StoryStateConflictError(
                "Story State projection requires a resolved subject_entity_id: "
                f"{fact.fact_id or fact.subject_name or fact.fact_type}"
            )
        return fact.subject_entity_id

    def _assert_entity(
        self,
        novel_id: str,
        entity_id: str,
        *,
        role: str,
    ) -> None:
        try:
            self.novel_service.get_entity(novel_id, entity_id)
        except NovelProjectNotFoundError as exc:
            raise StoryStateConflictError(
                f"Story State {role} entity is unresolved: {entity_id}"
            ) from exc

    def _assert_entity_type(
        self,
        novel_id: str,
        entity_id: str,
        *,
        expected_type: str,
        role: str,
    ) -> None:
        try:
            entity = self.novel_service.get_entity(novel_id, entity_id)
        except NovelProjectNotFoundError as exc:
            raise StoryStateConflictError(
                f"Story State {role} entity is unresolved: {entity_id}"
            ) from exc
        if entity.entity_type != expected_type:
            raise StoryStateConflictError(
                f"Story State {role} must resolve to a {expected_type} entity: "
                f"{entity_id}"
            )

    @staticmethod
    def _object_value(fact: ConsistencyFactCandidate) -> str:
        return str(
            fact.object_entity_id
            or fact.object_name
            or fact.value
        ).strip()

    @classmethod
    def _statement(cls, fact: ConsistencyFactCandidate) -> str:
        subject = fact.subject_entity_id or fact.subject_name or ""
        predicate = fact.predicate or fact.fact_type
        target = cls._object_value(fact)
        return " | ".join(item for item in (subject, predicate, target) if item)

    @classmethod
    def _proposition_id(cls, fact: ConsistencyFactCandidate) -> str:
        return _stable_id(
            "proposition",
            {
                "fact_type": fact.fact_type,
                "subject": fact.subject_entity_id or fact.subject_name,
                "predicate": fact.predicate,
                "object": fact.object_entity_id or fact.object_name,
                "value": fact.value,
            },
        )

    @staticmethod
    def _bounded_key(prefix: str, value: str) -> str:
        candidate = f"{prefix}:{value}" if value else prefix
        if len(candidate) <= 128:
            return candidate
        digest = hashlib.sha256(candidate.encode("utf-8")).hexdigest()[:16]
        return f"{candidate[:110]}:{digest}"

    @classmethod
    def _world_coordinate(
        cls,
        fact: ConsistencyFactCandidate,
    ) -> tuple[str, str, str]:
        target = cls._object_value(fact)
        if not target:
            raise StoryStateConflictError(
                "World fact requires an object or value: "
                f"{fact.fact_id or fact.fact_type}"
            )
        if fact.fact_type == "location":
            return "location", "current_location", target
        if fact.fact_type == "life_state":
            return "life_state", "life_state", target
        if fact.fact_type == "relationship":
            relation_target = fact.object_entity_id or fact.object_name or ""
            key = cls._bounded_key(
                "relationship",
                f"{fact.predicate}:{relation_target}",
            )
            return "world", key, target
        if fact.fact_type == "identity":
            return (
                "world",
                cls._bounded_key("identity", fact.predicate),
                target,
            )
        event_identity = fact.fact_id or _stable_id(
            "event",
            {
                "predicate": fact.predicate,
                "target": target,
                "evidence": fact.evidence,
            },
        )
        return (
            "timeline_event",
            cls._bounded_key("event", event_identity),
            cls._statement(fact),
        )

    @staticmethod
    def _proposal_evidence(
        content: str,
        proposal: ProposedStateEvidence,
    ) -> StateEvidence:
        start = content.find(proposal.excerpt)
        if start < 0:
            raise StoryStateConflictError(
                "Story State proposal evidence must be an exact excerpt of "
                "the accepted Manuscript content: "
                f"{proposal.excerpt[:120]}"
            )
        return StateEvidence(
            excerpt=proposal.excerpt,
            reason=proposal.reason,
            confidence=proposal.confidence,
            start_offset=start,
            end_offset=start + len(proposal.excerpt),
        )

    @staticmethod
    def _assert_registry_window(
        *,
        registry_type: str,
        registry_id: str,
        after: str,
        chapter_number: int,
        planned: Any,
    ) -> None:
        if registry_type == "foreshadow":
            if after == "seeded":
                start = planned.setup_chapter_start
                end = planned.setup_chapter_end
            elif after == "paid_off":
                start = planned.earliest_payoff_chapter
                end = planned.latest_payoff_chapter
            else:
                start = planned.setup_chapter_start
                end = planned.latest_payoff_chapter
        elif registry_type == "question":
            if after == "resolved":
                start = planned.resolution_chapter_start
                end = planned.resolution_chapter_end
            else:
                start = planned.open_chapter
                end = planned.resolution_chapter_end
        else:
            if after == "resolved":
                start = planned.resolution_chapter_start
                end = planned.resolution_chapter_end
            else:
                start = planned.open_chapter
                end = planned.resolution_chapter_end
        if after == "abandoned":
            start = 1
        if not start <= chapter_number <= end:
            raise StoryStateConflictError(
                f"{registry_type} transition is outside its authorized "
                f"chapter window: {registry_id}, chapter={chapter_number}, "
                f"allowed={start}-{end}, after={after}."
            )

    def _planned_total_chapters(self, novel_id: str) -> int | None:
        """Resolve the agreed book length, never the accepted count."""
        return self.novel_service.planned_chapter_count(novel_id)

    def _assert_late_book_foreshadow_policy(
        self,
        novel_id: str,
        *,
        chapter_number: int,
        foreshadow_id: str,
        before: str,
        after: str,
    ) -> None:
        policy = late_book_foreshadow_policy(
            chapter_number=chapter_number,
            total_chapters=self._planned_total_chapters(novel_id),
        )
        if not policy["is_late_book"] or before != "planned":
            return
        # A direct seed and the validator's implicit seed are equivalent:
        # both introduce a previously unseeded promise in the closed phase.
        if after in {
            "seeded",
            "reinforced",
            "misdirected",
            "partially_revealed",
        }:
            raise StoryStateConflictError(
                "late_book_new_foreshadow_forbidden: "
                f"chapter={chapter_number}, "
                f"total_chapters={policy['total_chapters']}, "
                f"cutoff_chapter={policy['cutoff_chapter']}, "
                f"foreshadow_id={foreshadow_id}, "
                f"transition={before}->{after}"
            )

    def _proposal_changes(
        self,
        novel_id: str,
        *,
        content: str,
        chapter_number: int,
        snapshot: Any,
        proposal: Any,
        candidate_facts: list[ConsistencyFactCandidate] | None = None,
    ) -> dict[str, list[Any]]:
        character_changes: list[CharacterStateDelta] = []
        relationship_changes: list[RelationshipStateDelta] = []
        world_changes: list[WorldStateDelta] = []
        foreshadow_changes: list[ForeshadowStateDelta] = []
        question_changes: list[NarrativeQuestionStateDelta] = []
        thread_changes: list[NarrativeThreadStateDelta] = []

        candidate_fact_coordinates: set[str] = set()
        for fact in candidate_facts or []:
            if fact.knowledge_scope != "WORLD_TRUTH" or not fact.subject_entity_id:
                continue
            state_type, key, _ = self._world_coordinate(fact)
            candidate_fact_coordinates.add(
                f"{state_type}:{fact.subject_entity_id}:{key}"
            )

        for item in proposal.world_changes:
            self._assert_entity(
                novel_id,
                item.subject_entity_id,
                role="world state subject",
            )
            if item.state_type == "location":
                self._assert_entity_type(
                    novel_id,
                    item.after,
                    expected_type="location",
                    role="world state location",
                )
            coordinate = (
                f"{item.state_type}:{item.subject_entity_id}:{item.key}"
            )
            if coordinate in candidate_fact_coordinates:
                raise StoryStateConflictError(
                    "World State proposal conflicts with a candidate fact "
                    f"coordinate: {coordinate}"
                )
            current = snapshot.world_states.get(coordinate)
            before = str(current.get("value", "")) if current else ""
            if before == item.after:
                continue
            world_changes.append(
                WorldStateDelta(
                    state_type=item.state_type,
                    subject_entity_id=item.subject_entity_id,
                    key=item.key,
                    before=before,
                    after=item.after,
                    perspective="WORLD_TRUTH",
                    evidence=self._proposal_evidence(content, item.evidence),
                )
            )

        for group in proposal.character_changes:
            self._assert_entity(
                novel_id,
                group.character_entity_id,
                role="character state",
            )
            current = snapshot.character_states.get(
                group.character_entity_id,
                {},
            )
            changes: list[CharacterFieldChange] = []
            for item in group.changes:
                if item.knowledge_holder_entity_id:
                    self._assert_entity(
                        novel_id,
                        item.knowledge_holder_entity_id,
                        role="character state knowledge holder",
                    )
                before_item = current.get(item.field)
                before = (
                    str(before_item.get("value", ""))
                    if before_item
                    else ""
                )
                if before == item.after:
                    continue
                changes.append(
                    CharacterFieldChange(
                        field=item.field,
                        before=before,
                        after=item.after,
                        perspective=item.perspective,
                        knowledge_holder_entity_id=(
                            item.knowledge_holder_entity_id
                        ),
                        evidence=self._proposal_evidence(
                            content,
                            item.evidence,
                        ),
                    )
                )
            if changes:
                character_changes.append(
                    CharacterStateDelta(
                        character_entity_id=group.character_entity_id,
                        changes=changes,
                    )
                )

        for item in proposal.relationship_changes:
            self._assert_entity(
                novel_id,
                item.from_character_entity_id,
                role="relationship source",
            )
            self._assert_entity(
                novel_id,
                item.to_character_entity_id,
                role="relationship target",
            )
            key = (
                f"{item.from_character_entity_id}->"
                f"{item.to_character_entity_id}"
            )
            current = snapshot.relationship_states.get(key, {})
            metrics = current.get("metrics", {})
            metric_changes: list[RelationshipMetricChange] = []
            for metric in item.metric_changes:
                current_metric = metrics.get(metric.metric)
                before = (
                    float(current_metric["value"])
                    if current_metric is not None
                    else 0.5
                )
                if abs(before - metric.after) <= 1e-9:
                    continue
                metric_changes.append(
                    RelationshipMetricChange(
                        metric=metric.metric,
                        before=before,
                        after=metric.after,
                        evidence=self._proposal_evidence(
                            content,
                            metric.evidence,
                        ),
                        allow_large_change=metric.allow_large_change,
                        large_change_justification=(
                            metric.large_change_justification
                        ),
                    )
                )
            public_before_item = current.get("public_relationship")
            public_before = (
                str(public_before_item.get("value", ""))
                if public_before_item
                else ""
            )
            public_after = (
                item.public_relationship_after
                if item.public_relationship_after is not None
                else public_before
            )
            hidden_before_item = current.get("hidden_intention")
            hidden_before = (
                str(hidden_before_item.get("value", ""))
                if hidden_before_item
                else ""
            )
            hidden_after = (
                item.hidden_intention_after
                if item.hidden_intention_after is not None
                else hidden_before
            )
            if (
                metric_changes
                or public_before != public_after
                or hidden_before != hidden_after
            ):
                relationship_changes.append(
                    RelationshipStateDelta(
                        from_character_entity_id=(
                            item.from_character_entity_id
                        ),
                        to_character_entity_id=item.to_character_entity_id,
                        metric_changes=metric_changes,
                        public_relationship_before=public_before,
                        public_relationship_after=public_after,
                        hidden_intention_before=hidden_before,
                        hidden_intention_after=hidden_after,
                        evidence=self._proposal_evidence(
                            content,
                            item.evidence,
                        ),
                    )
                )

        registry_requested = any(
            (
                proposal.foreshadow_changes,
                proposal.question_changes,
                proposal.thread_changes,
            )
        )
        plan = self.storage.get_current_plan(novel_id) if registry_requested else None
        foreshadows = {
            item.foreshadow_id: item
            for item in (plan.plan.foreshadows if plan else [])
        }
        questions = {
            item.question_id: item
            for item in (plan.plan.questions if plan else [])
        }
        threads = {
            item.thread_id: item
            for item in (plan.plan.threads if plan else [])
        }

        for item in proposal.foreshadow_changes:
            planned = foreshadows.get(item.foreshadow_id)
            if planned is None:
                raise StoryStateConflictError(
                    "Foreshadow transition is not authorized by the current "
                    f"Story State plan: {item.foreshadow_id}"
                )
            before = snapshot.foreshadow_states.get(
                item.foreshadow_id,
                "planned",
            )
            self._assert_late_book_foreshadow_policy(
                novel_id,
                chapter_number=chapter_number,
                foreshadow_id=item.foreshadow_id,
                before=before,
                after=item.after,
            )
            self._assert_registry_window(
                registry_type="foreshadow",
                registry_id=item.foreshadow_id,
                after=item.after,
                chapter_number=chapter_number,
                planned=planned,
            )
            evidence = self._proposal_evidence(content, item.evidence)
            # Review models occasionally collapse the setup and first
            # reinforcement into one proposal. Preserve the strict state
            # machine by materializing the missing planned -> seeded step;
            # both transitions use the same exact accepted-prose evidence.
            if before == "planned" and item.after in {
                "reinforced",
                "misdirected",
                "partially_revealed",
            }:
                foreshadow_changes.append(
                    ForeshadowStateDelta(
                        foreshadow_id=item.foreshadow_id,
                        before="planned",
                        after="seeded",
                        evidence=evidence,
                    )
                )
                before = "seeded"
            foreshadow_changes.append(
                ForeshadowStateDelta(
                    foreshadow_id=item.foreshadow_id,
                    before=before,
                    after=item.after,
                    evidence=evidence,
                )
            )

        for item in proposal.question_changes:
            planned = questions.get(item.question_id)
            if planned is None:
                raise StoryStateConflictError(
                    "Question transition is not authorized by the current "
                    f"Story State plan: {item.question_id}"
                )
            self._assert_registry_window(
                registry_type="question",
                registry_id=item.question_id,
                after=item.after,
                chapter_number=chapter_number,
                planned=planned,
            )
            before = snapshot.question_states.get(
                item.question_id,
                "planned",
            )
            evidence = self._proposal_evidence(content, item.evidence)
            if before == "planned" and item.after in {
                "progressed",
                "partially_answered",
                "resolved",
            }:
                question_changes.append(
                    NarrativeQuestionStateDelta(
                        question_id=item.question_id,
                        before="planned",
                        after="open",
                        partial_answer="",
                        evidence=evidence,
                    )
                )
                before = "open"
            question_changes.append(
                NarrativeQuestionStateDelta(
                    question_id=item.question_id,
                    before=before,
                    after=item.after,
                    partial_answer=item.partial_answer,
                    evidence=evidence,
                )
            )

        for item in proposal.thread_changes:
            planned = threads.get(item.thread_id)
            if planned is None:
                raise StoryStateConflictError(
                    "Thread transition is not authorized by the current "
                    f"Story State plan: {item.thread_id}"
                )
            self._assert_registry_window(
                registry_type="thread",
                registry_id=item.thread_id,
                after=item.after,
                chapter_number=chapter_number,
                planned=planned,
            )
            before = snapshot.thread_states.get(
                item.thread_id,
                "planned",
            )
            evidence = self._proposal_evidence(content, item.evidence)
            if before == "planned" and item.after in {
                "advanced",
                "resolved",
            }:
                thread_changes.append(
                    NarrativeThreadStateDelta(
                        thread_id=item.thread_id,
                        before="planned",
                        after="introduced",
                        progress_summary=item.progress_summary,
                        evidence=evidence,
                    )
                )
                before = "introduced"
            thread_changes.append(
                NarrativeThreadStateDelta(
                    thread_id=item.thread_id,
                    before=before,
                    after=item.after,
                    progress_summary=item.progress_summary,
                    evidence=evidence,
                )
            )

        return {
            "character_changes": character_changes,
            "relationship_changes": relationship_changes,
            "world_changes": world_changes,
            "foreshadow_changes": foreshadow_changes,
            "question_changes": question_changes,
            "thread_changes": thread_changes,
        }

    def validate_proposal(
        self,
        novel_id: str,
        *,
        content: str,
        chapter_number: int,
        proposal: Any,
        candidate_facts: list[ConsistencyFactCandidate] | None = None,
    ) -> None:
        """Validate an optional proposal without writing Story State.

        Manuscript acceptance and isolated evidence runners need the same
        fail-closed checks as projection. Keeping this read-only entry point
        avoids accepting a candidate whose registry transition can only fail
        after the accepted revision has already been recorded.
        """

        if proposal is None:
            return
        snapshot = self.storage.build_snapshot_before(
            novel_id,
            chapter_number,
        )
        self._proposal_changes(
            novel_id,
            content=content,
            chapter_number=chapter_number,
            snapshot=snapshot,
            proposal=proposal,
            candidate_facts=candidate_facts,
        )

    def _bind_accepted_relationship(
        self, novel_id: str, fact: ConsistencyFactCandidate, created_at: str,
    ) -> ConsistencyFactCandidate:
        """Recover a missing ID only from an unchanged, pre-existing canonical character."""
        if fact.fact_type != "relationship" or fact.object_entity_id or not fact.object_name:
            return fact
        resolution = self.novel_service.resolve_entity(novel_id, EntityResolveRequest(name=fact.object_name))
        entity = resolution.entity
        if (resolution.status != "resolved" or resolution.match_strategy != "exact_canonical"
                or not entity or entity.entity_type != "character" or entity.novel_id != novel_id
                or entity.canonical_name != fact.object_name):
            return fact
        try:
            created, updated, recorded = (datetime.fromisoformat(ts)
                                          for ts in (entity.created_at, entity.updated_at, created_at))
            if not all(ts.tzinfo for ts in (created, updated, recorded)) or not created <= updated <= recorded:
                return fact
        except (TypeError, ValueError):
            return fact
        return fact.model_copy(update={"object_entity_id": entity.entity_id})

    def project_accepted_facts(
        self,
        novel_id: str,
        manuscript_chapter_id: str,
        manuscript_revision: int,
    ) -> StoryStateProjectionResult:
        revision = self.manuscript_storage.get_revision(
            novel_id,
            manuscript_chapter_id,
            manuscript_revision,
        )
        if not revision.is_accepted:
            raise StoryStateConflictError(
                "Only the current accepted Manuscript revision may produce "
                "an occurred ChapterStateDelta."
            )
        chapter = self.manuscript_storage.get_chapter(
            novel_id,
            manuscript_chapter_id,
        ).chapter
        # Leave the immutable accepted revision intact. Use the same resolved
        # coordinates for changes, proposal collisions and the deterministic ID.
        facts = [self._bind_accepted_relationship(novel_id, fact, revision.created_at)
                 for fact in revision.candidate_facts]
        proposal = revision.story_state_proposal
        if not facts and proposal is None:
            raise StoryStateConflictError(
                "Accepted Manuscript revision has no validated candidate "
                "facts or Story State proposal."
            )

        snapshot = self.storage.build_snapshot_before(
            novel_id,
            chapter.chapter_number,
        )
        world_values = {
            key: str(item.get("value", ""))
            for key, item in snapshot.world_states.items()
        }
        knowledge_values = {
            key: str(item.get("status", "unknown"))
            for key, item in snapshot.knowledge_states.items()
        }
        world_changes: list[WorldStateDelta] = []
        knowledge_changes: list[KnowledgeStateDelta] = []

        for fact in facts:
            if (
                fact.chapter_number is not None
                and fact.chapter_number != chapter.chapter_number
            ):
                raise StoryStateConflictError(
                    "Candidate fact chapter_number does not match its accepted "
                    f"Manuscript chapter: {fact.fact_id or fact.fact_type}"
                )
            subject_id = self._subject_id(fact)
            self._assert_entity(
                novel_id,
                subject_id,
                role="subject",
            )
            if fact.fact_type in {"relationship", "location"}:
                if not fact.object_entity_id:
                    raise StoryStateConflictError(
                        "Story State relationship/location fact requires a "
                        "resolved object_entity_id: "
                        f"{fact.fact_id or fact.fact_type}"
                    )
                if fact.fact_type == "location":
                    self._assert_entity_type(
                        novel_id,
                        fact.object_entity_id,
                        expected_type="location",
                        role="fact location",
                    )
                else:
                    self._assert_entity(
                        novel_id,
                        fact.object_entity_id,
                        role="object",
                    )
            elif fact.object_entity_id:
                self._assert_entity(
                    novel_id,
                    fact.object_entity_id,
                    role="object",
                )
            evidence = self._evidence(revision.content, fact)
            if fact.knowledge_scope == "WORLD_TRUTH":
                state_type, key, after = self._world_coordinate(fact)
                coordinate = f"{state_type}:{subject_id}:{key}"
                before = world_values.get(coordinate, "")
                if before == after:
                    continue
                world_changes.append(
                    WorldStateDelta(
                        state_type=state_type,
                        subject_entity_id=subject_id,
                        key=key,
                        before=before,
                        after=after,
                        perspective="WORLD_TRUTH",
                        evidence=evidence,
                    )
                )
                world_values[coordinate] = after
                continue

            if fact.knowledge_scope in {
                "CHARACTER_KNOWLEDGE",
                "CHARACTER_BELIEF",
            } and not fact.knowledge_holder_entity_id:
                raise StoryStateConflictError(
                    "Character-scoped fact requires "
                    "knowledge_holder_entity_id: "
                    f"{fact.fact_id or fact.fact_type}"
                )
            if fact.knowledge_holder_entity_id:
                self._assert_entity(
                    novel_id,
                    fact.knowledge_holder_entity_id,
                    role="knowledge holder",
                )
            proposition_id = self._proposition_id(fact)
            holder = fact.knowledge_holder_entity_id or "reader"
            coordinate = (
                f"{fact.knowledge_scope}:{holder}:{proposition_id}"
            )
            before = knowledge_values.get(coordinate, "unknown")
            after = (
                "believed"
                if fact.knowledge_scope == "CHARACTER_BELIEF"
                else "known"
            )
            if before == after:
                continue
            knowledge_changes.append(
                KnowledgeStateDelta(
                    proposition_id=proposition_id,
                    statement=self._statement(fact),
                    perspective=fact.knowledge_scope,
                    knowledge_holder_entity_id=(
                        fact.knowledge_holder_entity_id
                    ),
                    before=before,
                    after=after,
                    evidence=evidence,
                )
            )
            knowledge_values[coordinate] = after

        proposal_changes: dict[str, list[Any]] = {
            "character_changes": [],
            "relationship_changes": [],
            "foreshadow_changes": [],
            "question_changes": [],
            "thread_changes": [],
        }
        if proposal is not None:
            try:
                proposal_changes = self._proposal_changes(
                    novel_id,
                    content=revision.content,
                    chapter_number=chapter.chapter_number,
                    snapshot=snapshot,
                    proposal=proposal,
                    candidate_facts=facts,
                )
            except ValueError as exc:
                raise StoryStateConflictError(
                    f"Story State proposal validation failed: {exc}"
                ) from exc

        if not world_changes and not knowledge_changes and not any(
            proposal_changes.values()
        ):
            raise StoryStateNoChangeError(
                "Accepted facts and proposal do not produce any new Story "
                "State change."
            )

        source = StoryStateSource(
            source_type="accepted_manuscript",
            source_id=manuscript_chapter_id,
            source_revision=manuscript_revision,
            chapter_number=chapter.chapter_number,
        )
        fact_payload = [fact.model_dump(mode="json") for fact in facts]
        proposal_payload = (
            proposal.model_dump(mode="json") if proposal is not None else None
        )
        world_changes.extend(proposal_changes.pop("world_changes", []))
        delta = ChapterStateDelta(
            delta_id=_stable_id(
                "state_delta",
                {
                    "novel_id": novel_id,
                    "manuscript_chapter_id": manuscript_chapter_id,
                    "manuscript_revision": manuscript_revision,
                    "facts": fact_payload,
                    "proposal": proposal_payload,
                },
            ),
            novel_id=novel_id,
            manuscript_chapter_id=manuscript_chapter_id,
            manuscript_revision=manuscript_revision,
            chapter_number=chapter.chapter_number,
            source=source,
            world_changes=world_changes,
            knowledge_changes=knowledge_changes,
            **proposal_changes,
        )
        return self.storage.project_validated_delta(delta)

    def project_revision(
        self,
        novel_id: str,
        manuscript_chapter_id: str,
        manuscript_revision: int,
    ) -> StoryStateProjectionResult:
        job = self.storage.find_projection_job(
            novel_id,
            manuscript_chapter_id,
            manuscript_revision,
        )
        if job is None:
            return self.project_accepted_facts(
                novel_id,
                manuscript_chapter_id,
                manuscript_revision,
            )
        claimed = self.storage.claim_projection(job.projection_id)
        if claimed is None:
            current = self.storage.get_projection_job(job.projection_id)
            if current.status == "completed":
                return self.project_accepted_facts(
                    novel_id,
                    manuscript_chapter_id,
                    manuscript_revision,
                )
            if current.status == "no_change":
                raise StoryStateNoChangeError(
                    "Accepted facts and proposal do not produce any new Story "
                    "State change."
                )
            raise StoryStateConflictError(
                current.last_error
                or "Story State Projection is already processing."
            )
        try:
            result = self.project_accepted_facts(
                novel_id,
                manuscript_chapter_id,
                manuscript_revision,
            )
        except StoryStateNoChangeError:
            self.storage.complete_projection(job.projection_id, None)
            raise
        except Exception as exc:
            self.storage.fail_projection(job.projection_id, str(exc))
            raise
        self.storage.complete_projection(job.projection_id, result)
        return result

    def process_projection(
        self,
        projection_id: str,
    ) -> StoryStateProjectionJob:
        job = self.storage.claim_projection(projection_id)
        if job is None:
            return self.storage.get_projection_job(projection_id)
        try:
            result = self.project_accepted_facts(
                job.novel_id,
                job.manuscript_chapter_id,
                job.manuscript_revision,
            )
        except StoryStateNoChangeError:
            return self.storage.complete_projection(projection_id, None)
        except Exception as exc:
            return self.storage.fail_projection(projection_id, str(exc))
        return self.storage.complete_projection(projection_id, result)

    def process_revision_job(
        self,
        novel_id: str,
        manuscript_chapter_id: str,
        manuscript_revision: int,
    ) -> StoryStateProjectionJob | None:
        job = self.storage.find_projection_job(
            novel_id,
            manuscript_chapter_id,
            manuscript_revision,
        )
        if job is None:
            return None
        return self.process_projection(job.projection_id)

    def recover_incomplete(self, *, limit: int = 1000) -> int:
        self.storage.recover_processing_projections()
        projection_ids = self.storage.list_incomplete_projection_ids(
            limit=limit
        )
        completed = 0
        blocked_novels: set[str] = set()
        for projection_id in projection_ids:
            before = self.storage.get_projection_job(projection_id)
            if before.novel_id in blocked_novels:
                continue
            result = self.process_projection(projection_id)
            if result.status in {"completed", "no_change"}:
                completed += 1
            else:
                blocked_novels.add(result.novel_id)
        return completed

    def get_current_snapshot(self, novel_id: str):
        return self.storage.get_current_snapshot(novel_id)

    def list_deltas(self, novel_id: str, *, limit: int = 500):
        return self.storage.list_deltas(novel_id, limit=limit)

    def list_projection_jobs(self, novel_id: str, *, limit: int = 500):
        return self.storage.list_projection_jobs(novel_id, limit=limit)

    def persist_blueprint_plan(
        self,
        novel_id: str,
        *,
        run_id: str,
        compilation_revision: int,
        director: Any,
    ) -> StoryStatePlanRecord:
        existing = self.storage.find_plan_by_source(
            novel_id,
            source_type="full_book_blueprint",
            source_id=run_id,
            source_revision=compilation_revision,
        )
        if existing is not None:
            return existing

        def planned_chapters():
            offset = 0
            while True:
                chapters = self.novel_service.list_chapter_plans(
                    novel_id, limit=500, offset=offset,
                )
                yield from chapters
                if len(chapters) < 500:
                    break
                offset += len(chapters)

        plan = self.derive_blueprint_plan(
            novel_id, run_id=run_id, compilation_revision=compilation_revision,
            plan_revision=self.storage.next_plan_revision(novel_id),
            director=director, chapters=planned_chapters(),
        )
        return self.storage.save_plan(plan)

    @staticmethod
    def derive_blueprint_plan(
        novel_id: str, *, run_id: str, compilation_revision: int, plan_revision: int,
        director: Any, chapters: Iterable[ChapterPlan],
    ) -> StoryStatePlan:
        """Derive identical promises from live plans and frozen review inputs."""
        book_end = int(director.climax_chapter_end)
        # Only structured POV and scene coordinates establish first appearances.
        character_open_chapters: dict[str, int] = {}
        if director.character_arc_milestones:
            for chapter in chapters:
                if chapter.chapter_number > book_end:
                    continue
                if chapter.is_stale:
                    raise StoryStateConflictError(
                        "Character scheduling requires fresh Chapter Plans."
                    )
                participants = [chapter.pov_character_id]
                for beat in chapter.scene_beats:
                    participants.extend(beat.character_ids)
                for identifier in participants:
                    if identifier:
                        character_open_chapters[identifier] = min(
                            chapter.chapter_number,
                            character_open_chapters.get(identifier, chapter.chapter_number),
                        )
        threads = [
            PlannedNarrativeThread(
                thread_id="THREAD-MAINLINE",
                thread_type="mainline",
                title="全书主线",
                objective=director.mainline_goal,
                open_chapter=1,
                resolution_chapter_start=int(
                    director.climax_chapter_start
                ),
                resolution_chapter_end=book_end,
                importance=1.0,
            )
        ]
        character_threads: dict[str, PlannedNarrativeThread] = {}
        for milestone in director.character_arc_milestones:
            objective = "；".join(
                value
                for value in (
                    milestone.desire,
                    milestone.need,
                    milestone.end_state,
                )
                if value
            ) or f"完成人物 {milestone.character_name or milestone.character_id} 的弧光"
            character_id = str(milestone.character_id)
            thread_id = f"THREAD-CHAR-{character_id}"
            existing = character_threads.get(character_id)
            if existing is None:
                open_chapter = character_open_chapters.get(character_id)
                if open_chapter is None:
                    raise StoryStateConflictError(
                        "Character has no structured appearance in accepted "
                        f"Chapter Plans: {character_id}"
                    )
                character_threads[character_id] = PlannedNarrativeThread(
                    thread_id=thread_id,
                    thread_type="character_goal",
                    title=(
                        f"人物弧："
                        f"{milestone.character_name or character_id}"
                    ),
                    objective=objective,
                    open_chapter=open_chapter,
                    resolution_chapter_start=int(
                        milestone.resolution_chapter_start
                    ),
                    resolution_chapter_end=int(
                        milestone.resolution_chapter_end
                    ),
                    importance=0.9,
                    entity_ids=[character_id],
                )
                continue

            objectives = [
                item
                for item in existing.objective.split("；")
                if item
            ]
            for item in objective.split("；"):
                if item and item not in objectives:
                    objectives.append(item)
            character_threads[character_id] = existing.model_copy(
                update={
                    "objective": "；".join(objectives),
                    "resolution_chapter_start": min(
                        existing.resolution_chapter_start,
                        int(milestone.resolution_chapter_start),
                    ),
                    "resolution_chapter_end": max(
                        existing.resolution_chapter_end,
                        int(milestone.resolution_chapter_end),
                    ),
                    "importance": max(existing.importance, 0.9),
                }
            )
        threads.extend(character_threads.values())
        questions = [
            PlannedNarrativeQuestion(
                question_id=item.question_id,
                question=item.question,
                open_chapter=item.open_chapter,
                resolution_chapter_start=(
                    item.expected_resolution_chapter_start
                ),
                resolution_chapter_end=(
                    item.expected_resolution_chapter_end
                ),
                importance=item.importance,
                reader_interest=item.importance,
            )
            for item in director.narrative_questions
        ]
        foreshadows = [
            PlannedForeshadow(
                foreshadow_id=item.foreshadow_id,
                setup=(
                    "为预期兑现建立可回看的前置线索："
                    + item.intended_payoff
                ),
                intended_payoff=item.intended_payoff,
                setup_chapter_start=item.setup_chapter_start,
                setup_chapter_end=item.setup_chapter_end,
                earliest_payoff_chapter=item.payoff_chapter_start,
                latest_payoff_chapter=item.payoff_chapter_end,
                importance=0.8,
                knowledge_perspective="READER_KNOWLEDGE",
            )
            for item in director.foreshadow_windows
        ]
        return StoryStatePlan(
            novel_id=novel_id,
            plan_revision=plan_revision,
            source=StoryStateSource(
                source_type="full_book_blueprint",
                source_id=run_id,
                source_revision=compilation_revision,
            ),
            threads=threads,
            foreshadows=foreshadows,
            questions=questions,
        )

    def preview_character_schedule_repair(
        self, novel_id: str, request: StoryStateScheduleRepairPreviewRequest,
    ) -> StoryStateScheduleRepairPreviewResult:
        candidate = self.storage.preview_character_schedule_repair(novel_id, request)
        return StoryStateScheduleRepairPreviewResult(
            candidate=candidate, source_digest=candidate.source.chapter_source_digest,
        )

    def repair_character_schedule(
        self, novel_id: str, request: StoryStateScheduleRepairRequest,
    ) -> StoryStatePlanRecord:
        if request.confirm is not True:
            raise StoryStateConflictError("Schedule repair requires explicit confirmation.")
        candidate = self.storage.preview_character_schedule_repair(novel_id, request, allow_replay=True)
        if candidate.source.chapter_source_digest != request.expected_source_digest:
            raise StoryStateConflictError("Schedule repair Chapter Plan source digest mismatch.")
        return self.storage.save_plan(candidate)

    def persist_continuation_plan(
        self,
        novel_id: str,
        request: StoryStateContinuationRequest,
    ) -> StoryStatePlanRecord:
        """Version the open obligations against a fresh accepted Story Arc.

        This changes planned windows only. It never changes occurred status or
        treats the planned payoff as evidence that the story has resolved it.
        """
        current = self.storage.get_current_plan(novel_id)
        if current.plan.plan_revision != request.expected_plan_revision:
            raise StoryStateConflictError(
                "StoryStatePlan revision conflict: "
                f"expected={request.expected_plan_revision}, "
                f"actual={current.plan.plan_revision}."
            )
        arc = self.novel_service.get_story_arc(novel_id, request.arc_id)
        if arc.is_stale:
            raise StoryStateConflictError(
                "Continuation planning requires a fresh Story Arc."
            )
        if arc.target_chapter_start is None or arc.target_chapter_end is None:
            raise StoryStateConflictError(
                "Continuation Story Arc must declare chapter coordinates."
            )
        if (
            request.payoff_chapter_start < arc.target_chapter_start
            or request.payoff_chapter_end > arc.target_chapter_end
        ):
            raise StoryStateConflictError(
                "Continuation payoff window must fit within its Story Arc."
            )

        try:
            snapshot = self.storage.get_current_snapshot(novel_id)
        except StoryStateNotFoundError:
            snapshot = None
        if snapshot and request.payoff_chapter_start <= snapshot.through_chapter:
            raise StoryStateConflictError(
                "Continuation payoff window must follow accepted occurred chapters."
            )
        foreshadow_states = snapshot.foreshadow_states if snapshot else {}
        question_states = snapshot.question_states if snapshot else {}
        thread_states = snapshot.thread_states if snapshot else {}

        foreshadows = []
        for item in current.plan.foreshadows:
            state = foreshadow_states.get(item.foreshadow_id, "planned")
            if (
                state not in {"paid_off", "abandoned"}
                and item.latest_payoff_chapter < request.payoff_chapter_end
                and item.setup_chapter_end < request.payoff_chapter_start
            ):
                item = item.model_copy(update={
                    "earliest_payoff_chapter": max(
                        item.earliest_payoff_chapter, request.payoff_chapter_start,
                    ),
                    "latest_payoff_chapter": request.payoff_chapter_end,
                })
            foreshadows.append(item)

        questions = []
        for item in current.plan.questions:
            state = question_states.get(item.question_id, "planned")
            if (
                state not in {"resolved", "abandoned"}
                and item.resolution_chapter_end < request.payoff_chapter_end
            ):
                item = item.model_copy(update={
                    "resolution_chapter_start": max(
                        item.resolution_chapter_start,
                        request.payoff_chapter_start,
                    ),
                    "resolution_chapter_end": request.payoff_chapter_end,
                })
            questions.append(item)

        threads = []
        for item in current.plan.threads:
            state = thread_states.get(item.thread_id, "planned")
            if (
                state not in {"resolved", "abandoned"}
                and item.resolution_chapter_end < request.payoff_chapter_end
            ):
                item = item.model_copy(update={
                    "resolution_chapter_start": max(
                        item.resolution_chapter_start,
                        request.payoff_chapter_start,
                    ),
                    "resolution_chapter_end": request.payoff_chapter_end,
                })
            threads.append(item)

        plan = current.plan.model_copy(update={
            "plan_revision": current.plan.plan_revision + 1,
            "source": StoryStateSource(
                source_type="story_arc",
                source_id=arc.arc_id,
                source_revision=arc.revision,
            ),
            "threads": threads,
            "foreshadows": foreshadows,
            "questions": questions,
        })
        return self.storage.save_plan(plan)

    def get_current_plan(self, novel_id: str) -> StoryStatePlanRecord:
        return self.storage.get_current_plan(novel_id)

    def obligation_report(
        self,
        novel_id: str,
        *,
        as_of_chapter: int,
        prior_snapshot: NovelStateSnapshot | None = None,
    ) -> StoryStateObligationReport:
        record = self.storage.get_current_plan(novel_id)
        persisted_snapshot_revision = None
        if prior_snapshot is not None:
            # During generation the current chapter must earn its transitions
            # again, even when an older version has already been accepted.
            if prior_snapshot.novel_id != novel_id or prior_snapshot.through_chapter >= as_of_chapter:
                raise StoryStateConflictError("Obligations require a snapshot before this chapter.")
            snapshot = prior_snapshot
        else:
            try:
                snapshot = self.storage.get_current_snapshot(novel_id)
            except StoryStateNotFoundError:
                snapshot = None
            if snapshot and snapshot.through_chapter > as_of_chapter:
                snapshot = self.storage.build_snapshot_before(novel_id, as_of_chapter + 1)
            elif snapshot is not None:
                persisted_snapshot_revision = snapshot.snapshot_revision
        return self.evaluate_obligations(
            record.plan, snapshot, as_of_chapter=as_of_chapter,
            persisted_snapshot_revision=persisted_snapshot_revision,
        )

    @staticmethod
    def evaluate_obligations(
        plan: StoryStatePlan,
        snapshot: NovelStateSnapshot | None,
        *,
        as_of_chapter: int,
        persisted_snapshot_revision: int | None,
    ) -> StoryStateObligationReport:
        """Use the same deadline rules for live chapters and frozen historical Editions."""
        if snapshot is not None and (
            snapshot.novel_id != plan.novel_id or snapshot.through_chapter > as_of_chapter
        ):
            raise StoryStateConflictError("Story State snapshot is outside the requested book or horizon.")
        thread_states = snapshot.thread_states if snapshot else {}
        foreshadow_states = snapshot.foreshadow_states if snapshot else {}
        question_states = snapshot.question_states if snapshot else {}
        issues: list[StoryStateObligationIssue] = []

        for item in plan.threads:
            state = thread_states.get(item.thread_id, "planned")
            if state in {"resolved", "abandoned"}:
                continue
            if as_of_chapter > item.resolution_chapter_end:
                issues.append(
                    StoryStateObligationIssue(
                        issue_type="thread_resolution_overdue",
                        registry_id=item.thread_id,
                        status=state,
                        due_chapter_start=item.resolution_chapter_start,
                        due_chapter_end=item.resolution_chapter_end,
                        importance=item.importance,
                        detail="叙事线程已越过计划收束窗口。",
                    )
                )
            elif as_of_chapter > item.open_chapter and state == "planned":
                issues.append(
                    StoryStateObligationIssue(
                        issue_type="thread_introduction_overdue",
                        registry_id=item.thread_id,
                        status=state,
                        due_chapter_start=item.open_chapter,
                        due_chapter_end=item.open_chapter,
                        importance=item.importance,
                        detail="叙事线程尚未按计划引入。",
                    )
                )
            # A thread may open on its final legal chapter. In that case
            # the stronger resolution deadline must not be masked by entry.
            elif (as_of_chapter == item.open_chapter and state == "planned"
                  and as_of_chapter < item.resolution_chapter_end):
                issues.append(
                    StoryStateObligationIssue(
                        issue_type="thread_introduction_due",
                        registry_id=item.thread_id,
                        status=state,
                        due_chapter_start=item.open_chapter,
                        due_chapter_end=item.open_chapter,
                        importance=item.importance,
                        detail="叙事线程进入计划引入章节，需从本章正文提取引入证据。",
                    )
                )
            elif as_of_chapter >= item.resolution_chapter_start:
                issues.append(
                    StoryStateObligationIssue(
                        issue_type="thread_resolution_due",
                        registry_id=item.thread_id,
                        status=state,
                        due_chapter_start=item.resolution_chapter_start,
                        due_chapter_end=item.resolution_chapter_end,
                        importance=item.importance,
                        detail="叙事线程进入计划收束窗口。",
                    )
                )

        for item in plan.foreshadows:
            state = foreshadow_states.get(item.foreshadow_id, "planned")
            if state in {"paid_off", "abandoned"}:
                continue
            if as_of_chapter > item.latest_payoff_chapter:
                issue_type = "foreshadow_payoff_overdue"
                start = item.earliest_payoff_chapter
                end = item.latest_payoff_chapter
                detail = "伏笔已越过最晚兑现章节。"
            elif as_of_chapter >= item.earliest_payoff_chapter:
                issue_type = "foreshadow_payoff_due"
                start = item.earliest_payoff_chapter
                end = item.latest_payoff_chapter
                detail = "伏笔已经进入兑现窗口。"
            elif (
                as_of_chapter > item.setup_chapter_end
                and state == "planned"
            ):
                issue_type = "foreshadow_setup_overdue"
                start = item.setup_chapter_start
                end = item.setup_chapter_end
                detail = "伏笔尚未在计划铺设窗口内落地。"
            elif as_of_chapter >= item.setup_chapter_start and state == "planned":
                issue_type = "foreshadow_setup_due"
                start = item.setup_chapter_start
                end = item.setup_chapter_end
                detail = "伏笔进入计划铺设窗口，需从本章正文提取铺设证据。"
            else:
                continue
            issues.append(
                StoryStateObligationIssue(
                    issue_type=issue_type,
                    registry_id=item.foreshadow_id,
                    status=state,
                    due_chapter_start=start,
                    due_chapter_end=end,
                    importance=item.importance,
                    detail=detail,
                )
            )

        for item in plan.questions:
            state = question_states.get(item.question_id, "planned")
            if state in {"resolved", "abandoned"}:
                continue
            if as_of_chapter > item.resolution_chapter_end:
                issue_type = "question_resolution_overdue"
                start = item.resolution_chapter_start
                end = item.resolution_chapter_end
                detail = "叙事问题已越过计划解答窗口。"
            elif as_of_chapter >= item.resolution_chapter_start:
                issue_type = "question_resolution_due"
                start = item.resolution_chapter_start
                end = item.resolution_chapter_end
                detail = "叙事问题已经进入解答窗口。"
            elif as_of_chapter > item.open_chapter and state == "planned":
                issue_type = "question_open_overdue"
                start = item.open_chapter
                end = item.open_chapter
                detail = "叙事问题尚未按计划向读者打开。"
            elif as_of_chapter == item.open_chapter and state == "planned":
                issue_type = "question_open_due"
                start = item.open_chapter
                end = item.open_chapter
                detail = "叙事问题进入计划打开章节，需从本章正文提取问题证据。"
            else:
                continue
            issues.append(
                StoryStateObligationIssue(
                    issue_type=issue_type,
                    registry_id=item.question_id,
                    status=state,
                    due_chapter_start=start,
                    due_chapter_end=end,
                    importance=item.importance,
                    detail=detail,
                )
            )
        issues.sort(
            key=lambda issue: (
                0 if "overdue" in issue.issue_type else 1,
                -issue.importance,
                issue.due_chapter_end,
                issue.registry_id,
            )
        )
        return StoryStateObligationReport(
            novel_id=plan.novel_id,
            plan_revision=plan.plan_revision,
            as_of_chapter=as_of_chapter,
            snapshot_revision=persisted_snapshot_revision,
            through_chapter=snapshot.through_chapter if snapshot else 0,
            overdue_count=sum(
                "overdue" in issue.issue_type for issue in issues
            ),
            due_count=sum(
                issue.issue_type.endswith("_due") for issue in issues
            ),
            issues=issues,
        )
