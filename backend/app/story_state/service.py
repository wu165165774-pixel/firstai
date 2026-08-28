from __future__ import annotations

import hashlib
import json

from typing import Any

from app.consistency.schemas import ConsistencyFactCandidate
from app.manuscripts.storage import ManuscriptStorage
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
    ProposedStateEvidence,
    RelationshipMetricChange,
    RelationshipStateDelta,
    StateEvidence,
    PlannedForeshadow,
    PlannedNarrativeQuestion,
    PlannedNarrativeThread,
    StoryStateObligationIssue,
    StoryStateObligationReport,
    StoryStatePlan,
    StoryStatePlanRecord,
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

    def _proposal_changes(
        self,
        novel_id: str,
        *,
        content: str,
        chapter_number: int,
        snapshot: Any,
        proposal: Any,
    ) -> dict[str, list[Any]]:
        character_changes: list[CharacterStateDelta] = []
        relationship_changes: list[RelationshipStateDelta] = []
        foreshadow_changes: list[ForeshadowStateDelta] = []
        question_changes: list[NarrativeQuestionStateDelta] = []
        thread_changes: list[NarrativeThreadStateDelta] = []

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
            self._assert_registry_window(
                registry_type="foreshadow",
                registry_id=item.foreshadow_id,
                after=item.after,
                chapter_number=chapter_number,
                planned=planned,
            )
            foreshadow_changes.append(
                ForeshadowStateDelta(
                    foreshadow_id=item.foreshadow_id,
                    before=snapshot.foreshadow_states.get(
                        item.foreshadow_id,
                        "planned",
                    ),
                    after=item.after,
                    evidence=self._proposal_evidence(content, item.evidence),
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
            question_changes.append(
                NarrativeQuestionStateDelta(
                    question_id=item.question_id,
                    before=snapshot.question_states.get(
                        item.question_id,
                        "planned",
                    ),
                    after=item.after,
                    partial_answer=item.partial_answer,
                    evidence=self._proposal_evidence(content, item.evidence),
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
            thread_changes.append(
                NarrativeThreadStateDelta(
                    thread_id=item.thread_id,
                    before=snapshot.thread_states.get(
                        item.thread_id,
                        "planned",
                    ),
                    after=item.after,
                    progress_summary=item.progress_summary,
                    evidence=self._proposal_evidence(content, item.evidence),
                )
            )

        return {
            "character_changes": character_changes,
            "relationship_changes": relationship_changes,
            "foreshadow_changes": foreshadow_changes,
            "question_changes": question_changes,
            "thread_changes": thread_changes,
        }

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
        facts = revision.candidate_facts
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

        book_end = int(director.climax_chapter_end)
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
            threads.append(
                PlannedNarrativeThread(
                    thread_id=f"THREAD-CHAR-{milestone.character_id}",
                    thread_type="character_goal",
                    title=(
                        f"人物弧："
                        f"{milestone.character_name or milestone.character_id}"
                    ),
                    objective=objective,
                    open_chapter=1,
                    resolution_chapter_start=int(
                        milestone.resolution_chapter_start
                    ),
                    resolution_chapter_end=int(
                        milestone.resolution_chapter_end
                    ),
                    importance=0.9,
                    entity_ids=[milestone.character_id],
                )
            )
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
        plan = StoryStatePlan(
            novel_id=novel_id,
            plan_revision=self.storage.next_plan_revision(novel_id),
            source=StoryStateSource(
                source_type="full_book_blueprint",
                source_id=run_id,
                source_revision=compilation_revision,
            ),
            threads=threads,
            foreshadows=foreshadows,
            questions=questions,
        )
        return self.storage.save_plan(plan)

    def get_current_plan(self, novel_id: str) -> StoryStatePlanRecord:
        return self.storage.get_current_plan(novel_id)

    def obligation_report(
        self,
        novel_id: str,
        *,
        as_of_chapter: int,
    ) -> StoryStateObligationReport:
        record = self.storage.get_current_plan(novel_id)
        try:
            snapshot = self.storage.get_current_snapshot(novel_id)
        except StoryStateNotFoundError:
            snapshot = None
        thread_states = snapshot.thread_states if snapshot else {}
        foreshadow_states = snapshot.foreshadow_states if snapshot else {}
        question_states = snapshot.question_states if snapshot else {}
        issues: list[StoryStateObligationIssue] = []

        for item in record.plan.threads:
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

        for item in record.plan.foreshadows:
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

        for item in record.plan.questions:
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
            novel_id=novel_id,
            plan_revision=record.plan.plan_revision,
            as_of_chapter=as_of_chapter,
            snapshot_revision=(
                snapshot.snapshot_revision if snapshot else None
            ),
            through_chapter=snapshot.through_chapter if snapshot else 0,
            overdue_count=sum(
                "overdue" in issue.issue_type for issue in issues
            ),
            due_count=sum(
                issue.issue_type.endswith("_due") for issue in issues
            ),
            issues=issues,
        )
