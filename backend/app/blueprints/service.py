from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from copy import deepcopy

from collections import Counter
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any, Iterator

from app.llm.retry_policy import is_insufficient_balance_error
from app.novels.schemas import StoryBibleEntityAlignRequest
from app.novels.service import NovelProjectService
from app.planner.schemas import (
    ChapterPlanCandidate,
    NovelPlanCandidate,
    PlannerAcceptRequest,
    PlannerGenerateRequest,
    PlannerSourceRevisions,
    StoryArcCandidate,
)
from app.planner.constraints import (
    assigned_turns,
    chapter_state_issue,
    chapter_viewpoint_violations,
    early_arc_dialogue_issue,
    early_arc_plot_issues,
    fixed_viewpoint,
    is_evidence_sensitive_text,
    premature_memory_issue,
    validate_brief_grounding,
    validate_novel_plan_grounding,
    validate_chapter_plan_constraints,
    validate_story_bible_constraints,
    validate_story_arc_constraints,
)
from app.story_bible_generation.schemas import (
    StoryBibleAcceptRequest,
    StoryBibleCandidate,
    StoryBibleGenerateRequest,
    StoryBibleSourceRevisions,
)
from app.story_bible_generation.grounding_review import (
    StoryBibleGroundingReviewService,
    author_answer_topics,
    delegated_author_layer_requirements,
    named_nickname_violations,
    personal_memory_commission,
    requires_author_layer_resolution,
)

from .compiler import FullBookBlueprintCompiler
from .chronology import (
    deadline_violations, deferred_deadlines, midpoint_violations, plot_deadline_violations, timeline_day_violations,
    validate_irreversible_event_chronology,
)
from .critic_advisory import (
    BlueprintCoverageCriticService,
    BlueprintCriticAdvisoryReport,
    BlueprintCriticAdvisoryRequest,
)

if TYPE_CHECKING:
    from app.planner.service import PlannerService
    from app.story_bible_generation.service import StoryBibleGenerationService
    from app.story_state.service import StoryStateService

from .schemas import (
    BlueprintAcceptanceImpact,
    BlueprintArcBatchGenerateRequest,
    BlueprintArcBatchGenerateResult,
    BlueprintArcCandidateItem,
    BlueprintArcCandidateRestoreResult,
    BlueprintArcCandidateUpdateRequest,
    BlueprintArcCandidateUpdateResult,
    BlueprintChapterBatchGenerateRequest,
    BlueprintChapterBatchGenerateResult,
    BlueprintChapterCandidateItem,
    BlueprintChapterCandidateRestoreResult,
    BlueprintChapterCandidateUpdateRequest,
    BlueprintChapterCandidateUpdateResult,
    BlueprintCandidateDiff,
    BlueprintCandidateDiffChange,
    BlueprintCandidateDiffImpact,
    BlueprintCandidateRestoreRequest,
    BlueprintCandidateRevision,
    BlueprintCandidateRevisionSummary,
    BlueprintCoverageReport,
    BlueprintDirectorPlotMilestone,
    BlueprintFullBookCompilation,
    BlueprintFullBookCompilationRequest,
    BlueprintFullBookAcceptRequest,
    BlueprintFullBookAcceptResult,
    BlueprintFullBookValidationIssue,
    BlueprintFullBookValidationReport,
    BlueprintPlanningCandidateDiff,
    BlueprintAcceptRequest,
    BlueprintCandidateUpdateRequest,
    BlueprintGenerateRequest,
    BlueprintRun,
    BlueprintRunCreateResult,
    BlueprintRunControlRequest,
    BlueprintSemanticAdvisoryReport,
    BlueprintSemanticAdvisoryRequest,
    BlueprintSemanticEvidence,
    BlueprintSourceRevisions,
    BlueprintRequirementSemanticAdvisory,
    RequirementCoverage,
)
from .storage import (
    BlueprintRunConflictError,
    BlueprintRunNotFoundError,
    BlueprintRunStorage,
)


class BlueprintBriefNotReadyError(RuntimeError):
    pass


class BlueprintOwnerConflictError(RuntimeError):
    pass


class BlueprintSourceStaleError(RuntimeError):
    pass


class BlueprintCoverageGateError(RuntimeError):
    pass


class BlueprintCandidateValidationError(ValueError):
    pass


class BlueprintRunService:
    _ACCEPTANCE_METADATA_KEY = "novelforge_blueprint_acceptance"
    _FULL_BOOK_ACCEPTANCE_METADATA_KEY = (
        "novelforge_blueprint_full_book_acceptance"
    )
    _COVERAGE_VALIDATOR_VERSION = "intent_polarity_v8"
    _FORBID_PREFIXES = (
        "不得包含",
        "禁止使用",
        "禁止出现",
        "避免使用",
        "避免出现",
        "不允许",
        "mustnotinclude",
        "donotinclude",
        "mustnot",
        "without",
        "forbid",
        "exclude",
        "禁止",
        "不得",
        "不要",
        "避免",
    )
    _REQUIRE_PREFIXES = (
        "必须包含",
        "必须出现",
        "必须使用",
        "mustinclude",
        "musthave",
        "required",
        "include",
        "务必",
        "必须",
        "需要",
        "至少",
    )
    _INTENT_CONNECTORS = (
        "包含",
        "出现",
        "使用",
        "采用",
        "具有",
        "include",
        "have",
        "use",
    )
    _INLINE_FORBID_MARKERS = (
        "不冒充",
        "不允许",
        "不得",
        "禁止",
        "不能",
        "不可",
        "避免",
    )
    _INLINE_REQUIRE_MARKERS = (
        "必须",
        "务必",
        "至少",
        "需要",
    )
    _NEGATION_MARKERS = (
        "不允许",
        "不包含",
        "不出现",
        "不使用",
        "不采用",
        "不需要",
        "不追求",
        "不会",
        "不冒充",
        "不具有",
        "不保有",
        "不能",
        "不可",
        "禁止",
        "不得",
        "不要",
        "避免",
        "排除",
        "拒绝",
        "没有",
        "without",
        "mustnot",
        "donot",
        "exclude",
        "avoid",
        "forbid",
    )
    _POST_NEGATION_MARKERS = (
        "被禁止",
        "被排除",
        "被取消",
        "不存在",
        "不可用",
        "isforbidden",
        "isexcluded",
    )
    _NEGATION_REVERSALS = (
        "不禁止",
        "不得禁止",
        "不排除",
        "不避免",
        "notforbidden",
    )

    def __init__(
        self,
        storage: BlueprintRunStorage | None = None,
        novel_service: NovelProjectService | None = None,
        story_bible_service: "StoryBibleGenerationService | None" = None,
        planner_service: "PlannerService | None" = None,
        embedding_client: Any | None = None,
        story_state_service: "StoryStateService | None" = None,
        story_bible_grounding_reviewer: Any | None = None,
        blueprint_coverage_critic: Any | None = None,
        require_recurring_locations: bool = False,
        outline_fallback_chapter_word_count: int | None = None,
    ) -> None:
        # Only a caller that has already selected its compilation budget can
        # supply this value. Do not write that choice into the author's Brief.
        self.outline_fallback_chapter_word_count = outline_fallback_chapter_word_count
        self.require_recurring_locations = require_recurring_locations
        self.storage = storage or BlueprintRunStorage()
        self.novel_service = novel_service or NovelProjectService()
        default_story_bible_service = story_bible_service is None
        if story_bible_service is None:
            from app.story_bible_generation.service import (
                StoryBibleGenerationService,
            )

            story_bible_service = StoryBibleGenerationService(
                novel_service=self.novel_service
            )
        if planner_service is None:
            from app.planner.service import PlannerService

            planner_service = PlannerService(
                novel_service=self.novel_service
            )
        self.story_bible_service = story_bible_service
        self.planner_service = planner_service
        self.embedding_client = embedding_client
        self.story_state_service = story_state_service
        if story_bible_grounding_reviewer is None and default_story_bible_service:
            from app.story_bible_generation.grounding_review import (
                StoryBibleGroundingReviewService,
            )

            story_bible_grounding_reviewer = (
                StoryBibleGroundingReviewService()
            )
        self.story_bible_grounding_reviewer = (
            story_bible_grounding_reviewer
        )
        self.blueprint_coverage_critic = (
            blueprint_coverage_critic or BlueprintCoverageCriticService()
        )

    def _story_state(self) -> "StoryStateService":
        if self.story_state_service is None:
            from app.manuscripts.storage import ManuscriptStorage
            from app.story_state.service import StoryStateService

            self.story_state_service = StoryStateService(
                manuscript_storage=ManuscriptStorage(
                    self.novel_service.storage.db_path
                ),
                novel_service=self.novel_service,
            )
        return self.story_state_service

    def _current_sources(
        self,
        novel_id: str,
    ) -> BlueprintSourceRevisions:
        project = self.novel_service.get_project(novel_id)
        bible = self.novel_service.get_story_bible(novel_id)
        plan = self.novel_service.get_novel_plan(novel_id)
        return BlueprintSourceRevisions(
            project_revision=project.revision,
            story_bible_revision=bible.revision,
            novel_plan_revision=plan.revision,
        )

    def _decorate(self, run: BlueprintRun) -> BlueprintRun:
        current = self._current_sources(run.novel_id)
        expected = {
            "project_revision": run.source_revisions.project_revision,
            "story_bible_revision": (
                run.accepted_story_bible_revision
                or run.source_revisions.story_bible_revision
            ),
            "novel_plan_revision": (
                run.accepted_novel_plan_revision
                or run.source_revisions.novel_plan_revision
            ),
        }
        reasons = [
            field
            for field, expected_revision in expected.items()
            if expected_revision != getattr(current, field)
        ]
        compilation_artifact = run.full_book_compilation_artifact
        if compilation_artifact is not None and reasons:
            compilation_artifact = compilation_artifact.model_copy(
                update={"is_stale": True}
            )
        return run.model_copy(
            update={
                "is_stale": bool(reasons),
                "stale_reasons": reasons,
                "full_book_compilation_artifact": compilation_artifact,
            }
        )

    @staticmethod
    def _assert_fresh(run: BlueprintRun) -> None:
        if run.is_stale:
            raise BlueprintSourceStaleError(
                "Blueprint Run sources changed: "
                + ", ".join(run.stale_reasons)
            )

    @staticmethod
    def _chapter_scene_orders_valid(
        candidate: ChapterPlanCandidate,
    ) -> bool:
        """Keep accepted Chapter Plans executable by Scene Engine."""

        orders = [beat.order for beat in candidate.scene_beats]
        return len(set(orders)) == len(orders) and sorted(orders) == list(
            range(1, len(orders) + 1)
        )

    @classmethod
    def _chapter_candidate_fingerprint(
        cls,
        candidate: ChapterPlanCandidate,
    ) -> str:
        """Return a punctuation/whitespace-insensitive chapter shape key.

        This identifies a whole-chapter duplicate independently from the
        stricter title and state-field reuse gates. Beat IDs and blueprint
        metadata are deliberately excluded: they are coordinates, not
        narrative substance.
        """

        payload = {
            "title": candidate.title,
            "objective": candidate.objective,
            "summary": candidate.summary,
            "pov_character_id": candidate.pov_character_id,
            "pov_character_name": candidate.pov_character_name,
            "opening_state": candidate.opening_state,
            "closing_state": candidate.closing_state,
            "conflict": candidate.conflict,
            "reveal": candidate.reveal,
            "hook": candidate.hook,
            "scene_beats": [
                {
                    "order": beat.order,
                    "title": beat.title,
                    "summary": beat.summary,
                    "purpose": beat.purpose,
                    "character_ids": sorted(beat.character_ids),
                    "location_id": beat.location_id,
                }
                for beat in sorted(candidate.scene_beats, key=lambda item: item.order)
            ],
        }
        return cls._semantic_text(
            json.dumps(payload, ensure_ascii=False, sort_keys=True)
        )

    @classmethod
    def _find_duplicate_chapter_candidate(
        cls,
        candidate: ChapterPlanCandidate,
        prior_candidates: Iterator[ChapterPlanCandidate],
    ) -> int | None:
        """Return the prior chapter number with the same narrative shape."""

        fingerprint = cls._chapter_candidate_fingerprint(candidate)
        for prior in prior_candidates:
            if cls._chapter_candidate_fingerprint(prior) == fingerprint:
                return prior.chapter_number
        return None

    @classmethod
    def _find_duplicate_chapter_state(
        cls,
        candidate: ChapterPlanCandidate,
        prior_candidates: Iterator[ChapterPlanCandidate],
        *,
        field: str,
    ) -> int | None:
        """Return a prior chapter reusing an identical semantic field."""

        value = cls._semantic_text(str(getattr(candidate, field, "")))
        if not value:
            return None
        for prior in prior_candidates:
            prior_value = cls._semantic_text(str(getattr(prior, field, "")))
            if value == prior_value:
                return prior.chapter_number
        return None

    @classmethod
    def _chapter_reused_fields(
        cls,
        candidate: ChapterPlanCandidate,
        prior_candidates: Iterator[ChapterPlanCandidate],
    ) -> dict[str, int]:
        """Return exact title/state reuse without blocking boundary handoff."""

        prior = list(prior_candidates)
        reused: dict[str, int] = {}
        for field in ("title", "opening_state", "closing_state"):
            duplicate_of = cls._find_duplicate_chapter_state(
                candidate,
                iter(prior),
                field=field,
            )
            if duplicate_of is not None:
                reused[field] = duplicate_of
        return reused

    @classmethod
    def _find_duplicate_chapter_transition(
        cls,
        candidate: ChapterPlanCandidate,
        prior_candidates: Iterator[ChapterPlanCandidate],
    ) -> int | None:
        """Return a prior chapter repeating the same titled transition."""

        opening = cls._semantic_text(candidate.opening_state)
        closing = cls._semantic_text(candidate.closing_state)
        if not opening or not closing:
            return None
        for prior in prior_candidates:
            if (
                cls._semantic_text(candidate.title)
                == cls._semantic_text(prior.title)
                and
                opening == cls._semantic_text(prior.opening_state)
                and closing == cls._semantic_text(prior.closing_state)
            ):
                return prior.chapter_number
        return None

    @staticmethod
    def _premature_payoffs(run: BlueprintRun, candidate: ChapterPlanCandidate) -> list[str]:
        artifact = run.full_book_compilation_artifact
        director = artifact.compilation.global_director if artifact else None
        if not director:
            return []
        # Only an affirmative, numbered declaration about *this* chapter.
        # Negations, future promises and prose require semantic review.
        declared = {
            match[1] for dependency in candidate.continuity_dependencies
            for match in re.finditer(
                r"(?:^|[。；;\n])\s*(?:伏笔\s*[:：]\s*)?(FS-PLAN-\d+)\s*[:：]?\s*"
                r"(?:在)?本章兑现(?=\s*(?:$|[，,：:；;。]))", dependency,
            )
        }
        issues = [
            f"{w.foreshadow_id} 第{candidate.chapter_number}章声明提前兑现，"
            f"最早可在第{w.payoff_chapter_start}章兑现。"
            "按当前任务重排分场、开场、收束和依赖，把关键选择与结果留到规定章节，不能只改标签。"
            for w in director.foreshadow_windows
            if w.foreshadow_id in declared and candidate.chapter_number < w.payoff_chapter_start
        ]
        if not run.novel_plan_result:
            return issues

        # A reinforcement label cannot override an exact first occurrence
        # from a reserved beat. Do not match partial or paraphrased scenes.
        def first_events(text: str) -> set[str]:
            return {
                sentence.strip() for sentence in re.split(r"[。！？；;\n]", text)
                if len(sentence.strip()) >= 12 and re.search(r"首次|第一次|头一回", sentence)
            }

        performed = first_events(candidate.summary) | first_events(candidate.closing_state)
        for scene in candidate.scene_beats:
            performed.update(first_events(scene.summary))
        if performed:
            beats = {b.beat_id: b for b in run.novel_plan_result.candidate.main_plot}
            for milestone in director.plot_milestones:
                beat = beats.get(milestone.beat_id)
                if (beat and milestone.target_chapter > candidate.chapter_number
                        and performed.intersection(first_events(beat.summary))):
                    issues.append(
                        f"{beat.beat_id} 第{candidate.chapter_number}章逐字提前执行了第"
                        f"{milestone.target_chapter}章的首次事件「{milestone.title}」。"
                        "本章只能铺垫其必要条件，不能用改写、换标签或增加后果代替移除早演的动作。"
                    )
        return issues

    def _chapter_constraint_violations(
        self,
        run: BlueprintRun,
        candidate: ChapterPlanCandidate,
        *,
        compilation_revision: int,
        chapter_number: int,
        prior_candidates: Iterator[ChapterPlanCandidate] = (),
    ) -> list[str]:
        """Recheck editable/stored Chapter candidates before acceptance."""

        story_result = run.story_bible_result
        plan_result = run.novel_plan_result
        story_bible = (
            story_result.candidate if story_result is not None else None
        )
        novel_plan = (
            plan_result.candidate if plan_result is not None else None
        )
        supporting: list[Any] = [
            value for value in (novel_plan,) if value is not None
        ]
        artifact = run.full_book_compilation_artifact
        if artifact is not None:
            allocation = next(
                (
                    item
                    for item in artifact.compilation.chapters
                    if item.chapter_number == chapter_number
                ),
                None,
            )
            if allocation is not None:
                for arc_item in self.list_arc_candidates(
                    run.novel_id,
                    run.run_id,
                    run.user_id,
                    compilation_revision=compilation_revision,
                ):
                    if (
                        arc_item.volume_number == allocation.volume_number
                        and arc_item.arc_number == allocation.arc_number
                        and arc_item.result is not None
                    ):
                        supporting.append(arc_item.result.candidate)
                        break
        if story_bible is None:
            return []
        issues = deadline_violations(run.book_brief, novel_plan, candidate, chapter_number)
        issues.extend(chapter_viewpoint_violations(run.book_brief, story_bible, candidate))
        return issues + self._premature_payoffs(run, candidate) + validate_chapter_plan_constraints(
            candidate,
            story_bible,
            project_constraints=(
                getattr(run.book_brief, "constraints", []) or []
            ),
            supporting_context=supporting,
            prior_chapters=prior_candidates,
        ) + validate_brief_grounding(
            candidate,
            brief_context=(
                getattr(run, "book_brief", None),
                getattr(run.request, "instruction", ""),
            ),
        )

    @staticmethod
    def _arc_timing_violations(
        run: BlueprintRun,
        candidate: StoryArcCandidate,
        neighbors: Iterable[StoryArcCandidate],
    ) -> list[str]:
        """Reject direct reuse. Paraphrases and thematic echoes still need review."""
        for other in neighbors:
            if (other.target_chapter_end + 1 == candidate.target_chapter_start
                    or candidate.target_chapter_end + 1 == other.target_chapter_start):
                if candidate.closing_state.strip() == other.closing_state.strip():
                    return [
                        "相邻两弧的 closing_state 完全相同。前弧收尾可用于开场，"
                        "本弧必须安排新行动和可核查的新后果，不能靠换措辞重复前弧。"
                    ]

        artifact = run.full_book_compilation_artifact
        director = artifact.compilation.global_director if artifact else None
        if not director or not run.novel_plan_result:
            return []
        plan = run.novel_plan_result.candidate
        issues = early_arc_plot_issues(candidate, plan, milestones=director.plot_milestones)
        if issue := early_arc_dialogue_issue(candidate, plan):
            issues.append(issue)
        if issue := premature_memory_issue(candidate, run.book_brief):
            issues.append(issue)
        return issues

    def _arc_constraint_violations(
        self,
        run: BlueprintRun,
        candidate: StoryArcCandidate,
        *,
        neighbors: Iterable[StoryArcCandidate] = (),
    ) -> list[str]:
        """Recheck stored Arc prose against Story Bible world rules."""

        story_result = run.story_bible_result
        plan_result = run.novel_plan_result
        story_bible = (
            story_result.candidate if story_result is not None else None
        )
        novel_plan = (
            plan_result.candidate if plan_result is not None else None
        )
        if story_bible is None:
            return []
        deadlines = deadline_violations(run.book_brief, novel_plan, candidate, candidate.target_chapter_end)
        return deadlines + self._arc_timing_violations(run, candidate, neighbors) + validate_story_arc_constraints(
            candidate,
            story_bible,
            project_constraints=(
                getattr(run.book_brief, "constraints", []) or []
            ),
            supporting_context=(novel_plan,),
        ) + validate_brief_grounding(
            candidate,
            brief_context=(
                getattr(run, "book_brief", None),
                getattr(run.request, "instruction", ""),
            ),
        )

    @staticmethod
    def _story_bible_constraint_violations(
        run: BlueprintRun,
        candidate: Any | None = None,
    ) -> list[str]:
        """Recheck evidence handling against the frozen author brief."""

        if candidate is None:
            if run.story_bible_result is None:
                return []
            candidate = run.story_bible_result.candidate
        return named_nickname_violations(run.book_brief, candidate) + validate_story_bible_constraints(
            candidate,
            brief_context=(
                getattr(run, "book_brief", None),
                getattr(run.request, "instruction", ""),
            ),
        ) + validate_brief_grounding(
            candidate,
            brief_context=(
                getattr(run, "book_brief", None),
                getattr(run.request, "instruction", ""),
            ),
        )

    @staticmethod
    def _unregistered_recurring_locations(candidate: StoryBibleCandidate) -> list[str]:
        # The timeline permits descriptive text. A place needed repeatedly
        # by the automatic chapter planner must also have a usable scene ID.
        places = {p.name.strip() for p in candidate.locations}
        unspecified = {"", "未知", "不详", "未指定", "待定", "无", "不适用", "n/a", "-"}
        counts = Counter(
            entry.location.strip() for entry in candidate.timeline
            if entry.location.strip().lower() not in unspecified
        )
        return [name for name, count in counts.items() if count > 1 and name not in places]

    def create(
        self,
        novel_id: str,
        request: BlueprintGenerateRequest,
        *,
        idempotency_key: str | None = None,
    ) -> BlueprintRunCreateResult:
        project = self.novel_service.get_project(novel_id)
        if request.user_id != project.user_id:
            raise BlueprintOwnerConflictError(
                "Blueprint Run user does not own the Novel Project."
            )
        brief = self.novel_service.get_book_brief(novel_id)
        if not brief.is_ready_for_outline:
            raise BlueprintBriefNotReadyError(
                "Book Brief is not ready for outline generation: "
                + ", ".join(brief.blocking_fields)
            )
        sources = self._current_sources(novel_id)
        run, deduplicated = self.storage.create(
            novel_id=novel_id,
            user_id=project.user_id,
            source_revisions=sources,
            book_brief=brief,
            request=request,
            idempotency_key=idempotency_key,
        )
        return BlueprintRunCreateResult(
            run=self._decorate(run),
            deduplicated=deduplicated,
        )

    def get(
        self,
        novel_id: str,
        run_id: str,
        user_id: str,
    ) -> BlueprintRun:
        return self._decorate(
            self.storage.get(novel_id, run_id, user_id)
        )

    def list(
        self,
        novel_id: str,
        user_id: str,
        *,
        limit: int = 100,
    ) -> list[BlueprintRun]:
        return [
            self._decorate(run)
            for run in self.storage.list(
                novel_id,
                user_id,
                limit=limit,
            )
        ]

    def list_candidate_revisions(
        self,
        novel_id: str,
        run_id: str,
        user_id: str,
        *,
        limit: int = 100,
    ) -> list[BlueprintCandidateRevisionSummary]:
        return self.storage.list_candidate_revisions(
            novel_id,
            run_id,
            user_id,
            limit=limit,
        )

    def get_candidate_revision(
        self,
        novel_id: str,
        run_id: str,
        user_id: str,
        candidate_revision: int,
    ) -> BlueprintCandidateRevision:
        return self.storage.get_candidate_revision(
            novel_id,
            run_id,
            user_id,
            candidate_revision,
        )

    @classmethod
    def _candidate_revision_document(
        cls,
        revision: BlueprintCandidateRevision,
    ) -> dict[str, Any]:
        snapshot = revision.snapshot
        return {
            "story_bible": cls._json_value(
                snapshot.story_bible_result.candidate
            ),
            "novel_plan": cls._json_value(
                snapshot.novel_plan_result.candidate
            )
            if snapshot.novel_plan_result is not None
            else None,
            "coverage": cls._json_value(snapshot.coverage),
        }

    @classmethod
    def _run_candidate_document(
        cls,
        run: BlueprintRun,
    ) -> dict[str, Any]:
        return {
            "story_bible": cls._json_value(
                run.story_bible_result.candidate
            )
            if run.story_bible_result is not None
            else None,
            "novel_plan": cls._json_value(
                run.novel_plan_result.candidate
            )
            if run.novel_plan_result is not None
            else None,
            "coverage": cls._json_value(run.coverage),
        }

    @classmethod
    def _diff_documents(
        cls,
        before: Any,
        after: Any,
    ) -> list[BlueprintCandidateDiffChange]:
        before = cls._json_value(before)
        after = cls._json_value(after)
        missing = object()
        changes: list[BlueprintCandidateDiffChange] = []

        def walk(left: Any, right: Any, path: str) -> None:
            if left is missing:
                if isinstance(right, dict) and right:
                    for key in sorted(right):
                        walk(missing, right[key], f"{path}.{key}" if path else key)
                    return
                if isinstance(right, list) and right:
                    for index, value in enumerate(right):
                        walk(missing, value, f"{path}[{index}]")
                    return
                changes.append(
                    BlueprintCandidateDiffChange(
                        path=path,
                        change_type="added",
                        after=right,
                    )
                )
                return
            if right is missing:
                if isinstance(left, dict) and left:
                    for key in sorted(left):
                        walk(left[key], missing, f"{path}.{key}" if path else key)
                    return
                if isinstance(left, list) and left:
                    for index, value in enumerate(left):
                        walk(value, missing, f"{path}[{index}]")
                    return
                changes.append(
                    BlueprintCandidateDiffChange(
                        path=path,
                        change_type="removed",
                        before=left,
                    )
                )
                return
            if isinstance(left, dict) and isinstance(right, dict):
                for key in sorted(set(left) | set(right)):
                    walk(
                        left.get(key, missing),
                        right.get(key, missing),
                        f"{path}.{key}" if path else key,
                    )
                return
            if isinstance(left, list) and isinstance(right, list):
                for index in range(max(len(left), len(right))):
                    walk(
                        left[index] if index < len(left) else missing,
                        right[index] if index < len(right) else missing,
                        f"{path}[{index}]",
                    )
                return
            if left != right:
                changes.append(
                    BlueprintCandidateDiffChange(
                        path=path,
                        change_type="replaced",
                        before=left,
                        after=right,
                    )
                )

        walk(before, after, "")
        return changes

    @staticmethod
    def _diff_impact(
        changes: list[BlueprintCandidateDiffChange],
    ) -> BlueprintCandidateDiffImpact:
        paths = [change.path for change in changes]
        story_changed = any(
            path == "story_bible" or path.startswith("story_bible.")
            for path in paths
        )
        plan_changed = any(
            path == "novel_plan" or path.startswith("novel_plan.")
            for path in paths
        )
        coverage_changed = any(
            path == "coverage" or path.startswith("coverage.")
            for path in paths
        )
        targets: list[str] = []
        if story_changed:
            targets.extend(
                [
                    "story_bible_candidate",
                    "novel_plan_candidate_review",
                    "story_arc",
                    "chapter_plan",
                ]
            )
        elif plan_changed:
            targets.extend(
                [
                    "novel_plan_candidate",
                    "story_arc",
                    "chapter_plan",
                ]
            )
        if coverage_changed:
            targets.append("acceptance_review")
        return BlueprintCandidateDiffImpact(
            story_bible_changed=story_changed,
            novel_plan_changed=plan_changed,
            coverage_changed=coverage_changed,
            affected_targets=list(dict.fromkeys(targets)),
            novel_plan_review_required=story_changed,
        )

    def diff_candidate_revisions(
        self,
        novel_id: str,
        run_id: str,
        user_id: str,
        *,
        from_candidate_revision: int,
        to_candidate_revision: int,
        max_changes: int = 500,
    ) -> BlueprintCandidateDiff:
        before = self.get_candidate_revision(
            novel_id,
            run_id,
            user_id,
            from_candidate_revision,
        )
        after = self.get_candidate_revision(
            novel_id,
            run_id,
            user_id,
            to_candidate_revision,
        )
        changes = self._diff_documents(
            self._candidate_revision_document(before),
            self._candidate_revision_document(after),
        )
        normalized_max = min(max(int(max_changes), 1), 2000)
        return BlueprintCandidateDiff(
            run_id=run_id,
            from_candidate_revision=from_candidate_revision,
            to_candidate_revision=to_candidate_revision,
            changes=changes[:normalized_max],
            total_change_count=len(changes),
            truncated=len(changes) > normalized_max,
            impact=self._diff_impact(changes),
        )

    @classmethod
    def _authoritative_content(
        cls,
        value: Any,
        *,
        excluded: set[str],
    ) -> dict[str, Any]:
        content = value.model_dump(mode="json", exclude=excluded)
        metadata = dict(content.get("metadata") or {})
        metadata.pop(cls._ACCEPTANCE_METADATA_KEY, None)
        content["metadata"] = metadata
        return content

    @staticmethod
    def _count_planning_entities(
        list_method: Any,
        novel_id: str,
        *,
        maximum: int = 10_000,
    ) -> tuple[int, bool]:
        count = 0
        while count < maximum:
            page = list_method(
                novel_id,
                limit=min(500, maximum - count),
                offset=count,
            )
            count += len(page)
            if len(page) < 500:
                return count, False
        return count, True

    def acceptance_impact(
        self,
        novel_id: str,
        run_id: str,
        user_id: str,
    ) -> BlueprintAcceptanceImpact:
        run = self.get(novel_id, run_id, user_id)
        bible = self.novel_service.get_story_bible(novel_id)
        plan = self.novel_service.get_novel_plan(novel_id)
        authoritative_bible = self._authoritative_content(
            bible,
            excluded={"novel_id", "revision", "updated_at"},
        )
        authoritative_plan = self._authoritative_content(
            plan,
            excluded={
                "novel_id",
                "revision",
                "source_project_revision",
                "source_story_bible_revision",
                "is_stale",
                "created_at",
                "updated_at",
            },
        )
        candidate_bible = (
            self._json_value(run.story_bible_result.candidate)
            if run.story_bible_result is not None
            else {}
        )
        candidate_plan = (
            self._json_value(run.novel_plan_result.candidate)
            if run.novel_plan_result is not None
            else {}
        )
        bible_changes = self._diff_documents(
            authoritative_bible,
            candidate_bible,
        )
        plan_changes = self._diff_documents(
            authoritative_plan,
            candidate_plan,
        )
        arc_count, arc_truncated = self._count_planning_entities(
            self.novel_service.list_story_arcs,
            novel_id,
        )
        chapter_count, chapter_truncated = self._count_planning_entities(
            self.novel_service.list_chapter_plans,
            novel_id,
        )

        blocking_reasons: list[str] = []
        if run.status not in {"ready", "pending_novel_plan_acceptance"}:
            blocking_reasons.append(f"status:{run.status}")
        if run.is_stale:
            blocking_reasons.extend(
                f"stale:{reason}" for reason in run.stale_reasons
            )
        if run.story_bible_result is None or run.novel_plan_result is None:
            blocking_reasons.append("incomplete_candidate")
        if run.status == "ready":
            if run.coverage is None:
                blocking_reasons.append("missing_coverage")
            elif (
                run.coverage.validator_version
                != self._COVERAGE_VALIDATOR_VERSION
            ):
                blocking_reasons.append("outdated_coverage")
            elif run.coverage.conflict_count:
                blocking_reasons.append("coverage_conflict")
        changed_paths = [
            *[f"story_bible.{change.path}" for change in bible_changes],
            *[f"novel_plan.{change.path}" for change in plan_changes],
        ]
        authoritative_writes = (
            []
            if run.acceptance_complete
            else ["story_bible", "novel_plan"]
        )
        return BlueprintAcceptanceImpact(
            run_id=run_id,
            candidate_revision=run.candidate_revision,
            authoritative_writes=authoritative_writes,
            story_bible_change_count=len(bible_changes),
            novel_plan_change_count=len(plan_changes),
            changed_paths=changed_paths[:500],
            existing_story_arc_count=arc_count,
            existing_chapter_plan_count=chapter_count,
            downstream_count_truncated=(
                arc_truncated or chapter_truncated
            ),
            downstream_will_be_stale=bool(
                authoritative_writes and (arc_count or chapter_count)
            ),
            acceptance_allowed=not blocking_reasons,
            requires_unresolved_confirmation=bool(
                run.status == "ready"
                and run.coverage is not None
                and run.coverage.unresolved_count
            ),
            blocking_reasons=list(dict.fromkeys(blocking_reasons)),
        )

    def compile_full_book(
        self,
        novel_id: str,
        run_id: str,
        user_id: str,
        *,
        preferred_arc_chapter_count: int = 8,
        fallback_chapter_word_count: int = 3000,
        tolerance_ratio: float = 0.05,
    ) -> BlueprintFullBookCompilation:
        run = self.get(novel_id, run_id, user_id)
        self._assert_fresh(run)
        if run.status != "ready":
            raise BlueprintRunConflictError(
                "Blueprint Run status cannot compile full-book plan: "
                f"{run.status}"
            )
        if run.authoritative_persisted:
            raise BlueprintRunConflictError(
                "Full-book candidate compilation must run before "
                "authoritative acceptance starts."
            )
        if run.story_bible_result is None or run.novel_plan_result is None:
            raise BlueprintRunConflictError(
                "Full-book compilation requires complete Blueprint candidate."
            )
        return FullBookBlueprintCompiler.compile(
            run,
            preferred_arc_chapter_count=preferred_arc_chapter_count,
            fallback_chapter_word_count=fallback_chapter_word_count,
            tolerance_ratio=tolerance_ratio,
        )

    def save_full_book_compilation(
        self,
        novel_id: str,
        run_id: str,
        request: BlueprintFullBookCompilationRequest,
    ) -> BlueprintRun:
        compilation = self.compile_full_book(
            novel_id,
            run_id,
            request.user_id,
            preferred_arc_chapter_count=(
                request.preferred_arc_chapter_count
            ),
            fallback_chapter_word_count=(
                request.fallback_chapter_word_count
            ),
            tolerance_ratio=request.tolerance_ratio,
        )
        saved = self.storage.save_full_book_compilation(
            novel_id,
            run_id,
            request.user_id,
            expected_revision=request.expected_revision,
            request=request,
            compilation=compilation,
        )
        return self._decorate(saved)

    def list_arc_candidates(
        self,
        novel_id: str,
        run_id: str,
        user_id: str,
        *,
        compilation_revision: int | None = None,
    ) -> list[BlueprintArcCandidateItem]:
        run = self.get(novel_id, run_id, user_id)
        items = self.storage.list_arc_candidates(
            novel_id,
            run_id,
            user_id,
            compilation_revision=compilation_revision,
        )
        if run.is_stale or (
            run.full_book_compilation_artifact is not None
            and run.full_book_compilation_artifact.is_stale
        ):
            return [
                item.model_copy(update={"is_stale": True})
                for item in items
            ]
        return items

    def list_arc_candidate_history(
        self,
        novel_id: str,
        run_id: str,
        user_id: str,
        *,
        compilation_revision: int,
        volume_number: int,
        arc_number: int,
    ) -> list[BlueprintArcCandidateItem]:
        run = self.get(novel_id, run_id, user_id)
        items = self.storage.list_arc_candidate_history(
            novel_id,
            run_id,
            user_id,
            compilation_revision=compilation_revision,
            volume_number=volume_number,
            arc_number=arc_number,
        )
        if run.is_stale:
            return [item.model_copy(update={"is_stale": True}) for item in items]
        return items

    @classmethod
    def _planning_candidate_document(
        cls,
        item: BlueprintArcCandidateItem | BlueprintChapterCandidateItem,
    ) -> dict[str, Any]:
        if item.result is not None:
            return cls._json_value(item.result.candidate)
        return {
            "status": item.status,
            "error": item.error,
        }

    def diff_arc_candidate_revisions(
        self,
        novel_id: str,
        run_id: str,
        user_id: str,
        *,
        compilation_revision: int,
        volume_number: int,
        arc_number: int,
        from_candidate_revision: int,
        to_candidate_revision: int,
        max_changes: int = 500,
    ) -> BlueprintPlanningCandidateDiff:
        history = self.list_arc_candidate_history(
            novel_id,
            run_id,
            user_id,
            compilation_revision=compilation_revision,
            volume_number=volume_number,
            arc_number=arc_number,
        )
        by_revision = {item.candidate_revision: item for item in history}
        try:
            before = by_revision[int(from_candidate_revision)]
            after = by_revision[int(to_candidate_revision)]
        except KeyError as exc:
            raise BlueprintRunNotFoundError(
                f"{run_id}:arc:V{volume_number}:A{arc_number}:"
                f"r{exc.args[0]}"
            ) from exc
        changes = self._diff_documents(
            self._planning_candidate_document(before),
            self._planning_candidate_document(after),
        )
        normalized_max = min(max(int(max_changes), 1), 2000)
        chapters = self.list_chapter_candidates(
            novel_id,
            run_id,
            user_id,
            compilation_revision=compilation_revision,
        )
        affected = [
            f"chapter:{item.chapter_number}"
            for item in chapters
            if item.volume_number == volume_number
            and item.arc_number == arc_number
        ]
        return BlueprintPlanningCandidateDiff(
            run_id=run_id,
            target="story_arc",
            coordinate_key=f"v{volume_number}:a{arc_number}",
            compilation_revision=compilation_revision,
            from_candidate_revision=from_candidate_revision,
            to_candidate_revision=to_candidate_revision,
            changes=changes[:normalized_max],
            total_change_count=len(changes),
            truncated=len(changes) > normalized_max,
            affected_coordinates=affected,
            requires_chapter_regeneration=bool(affected),
        )

    def restore_arc_candidate_revision(
        self,
        novel_id: str,
        run_id: str,
        *,
        compilation_revision: int,
        volume_number: int,
        arc_number: int,
        candidate_revision: int,
        request: BlueprintCandidateRestoreRequest,
    ) -> BlueprintArcCandidateRestoreResult:
        run = self.get(novel_id, run_id, request.user_id)
        self._assert_fresh(run)
        if (
            run.full_book_compilation_artifact is None
            or run.full_book_compilation_artifact.is_stale
        ):
            raise BlueprintRunConflictError(
                "Arc restore requires a fresh full-book compilation."
            )
        saved, item, invalidated = (
            self.storage.restore_arc_candidate_revision(
                novel_id,
                run_id,
                request.user_id,
                expected_revision=request.expected_revision,
                compilation_revision=compilation_revision,
                volume_number=volume_number,
                arc_number=arc_number,
                candidate_revision=candidate_revision,
                edit_summary=request.edit_summary,
            )
        )
        return BlueprintArcCandidateRestoreResult(
            run=self._decorate(saved),
            item=item,
            invalidated_chapter_count=invalidated,
        )

    def update_arc_candidate(
        self,
        novel_id: str,
        run_id: str,
        *,
        compilation_revision: int,
        volume_number: int,
        arc_number: int,
        request: BlueprintArcCandidateUpdateRequest,
    ) -> BlueprintArcCandidateUpdateResult:
        run = self.get(novel_id, run_id, request.user_id)
        self._assert_fresh(run)
        artifact = run.full_book_compilation_artifact
        if artifact is None or artifact.is_stale:
            raise BlueprintRunConflictError(
                "Arc editing requires a fresh full-book compilation."
            )
        if artifact.compilation_revision != compilation_revision:
            raise BlueprintRunConflictError(
                "Arc editing requires the current compilation revision."
            )
        allocation = next(
            (
                item
                for item in artifact.compilation.arcs
                if item.volume_number == volume_number
                and item.arc_number == arc_number
            ),
            None,
        )
        if allocation is None:
            raise BlueprintRunConflictError(
                f"Arc coordinate is not in compilation: V{volume_number}/"
                f"A{arc_number}"
            )
        candidate = request.candidate
        if (
            candidate.volume_number != volume_number
            or candidate.arc_number != arc_number
            or candidate.target_chapter_start
            != allocation.target_chapter_start
            or candidate.target_chapter_end != allocation.target_chapter_end
        ):
            raise BlueprintCandidateValidationError(
                "Edited Arc candidate cannot change fixed coordinates or "
                "chapter range."
            )
        if (
            not candidate.opening_state.strip()
            or not candidate.closing_state.strip()
            or candidate.opening_state.strip()
            == candidate.closing_state.strip()
            or not candidate.turning_points
        ):
            raise BlueprintCandidateValidationError(
                "Edited Arc requires distinct states and a turning point."
            )
        constraint_violations = self._arc_constraint_violations(
            run,
            candidate,
            neighbors=(
                item.result.candidate
                for item in self.list_arc_candidates(
                    novel_id, run_id, request.user_id, compilation_revision=compilation_revision,
                )
                if item.status == "ready" and not item.is_stale and item.result is not None
            ),
        )
        if constraint_violations:
            raise BlueprintCandidateValidationError(
                "Edited Arc violates deterministic planning constraints: "
                + " | ".join(constraint_violations[:3])
            )
        history = self.list_arc_candidate_history(
            novel_id,
            run_id,
            request.user_id,
            compilation_revision=compilation_revision,
            volume_number=volume_number,
            arc_number=arc_number,
        )
        if not history or history[0].result is None:
            raise BlueprintRunConflictError(
                "Arc editing requires a current ready candidate."
            )
        current = history[0]
        required_metadata = {
            key: value
            for key, value in current.result.candidate.metadata.items()
            if key.startswith("blueprint_")
        }
        candidate = candidate.model_copy(
            update={
                "metadata": {
                    **candidate.metadata,
                    **required_metadata,
                }
            }
        )
        result = current.result.model_copy(
            update={
                "candidate": candidate,
                "metadata": {
                    **current.result.metadata,
                    "blueprint_arc_candidate_revision": (
                        current.candidate_revision + 1
                    ),
                    "blueprint_revision_origin": request.revision_origin,
                    "blueprint_author_edited": (
                        request.revision_origin == "author_edit"
                    ),
                    "blueprint_model_revised": (
                        request.revision_origin == "model_revision"
                    ),
                },
            }
        )
        saved, item, invalidated = self.storage.update_arc_candidate(
            novel_id,
            run_id,
            request.user_id,
            expected_revision=request.expected_revision,
            compilation_revision=compilation_revision,
            volume_number=volume_number,
            arc_number=arc_number,
            result=result,
            edit_summary=request.edit_summary,
        )
        return BlueprintArcCandidateUpdateResult(
            run=self._decorate(saved),
            item=item,
            invalidated_chapter_count=invalidated,
        )

    @staticmethod
    def _story_sources(run: BlueprintRun, *, outline: bool) -> Iterable[dict[str, Any]]:
        """Fit by whole fields across the cast, never by the first N characters."""
        if run.story_bible_result is None:
            return
        bible = run.story_bible_result.candidate

        def fields(item: Any, keys: tuple[str, ...]) -> dict[str, Any]:
            return {key: value for key in keys if (value := getattr(item, key, None))}

        cast = ("canonical_name", "role", "initial_state")
        event = ("order", "participants", "location", "cause", "consequence")
        place = ("name", "narrative_function")
        levels = [
            (cast + ("goal", "arc_direction"), event, place),
            (cast, event, place),
            (cast + ("goal", "arc_direction"), (), ()),
            (cast, (), ()),
        ]
        if outline:
            levels.insert(0, (
                cast + ("description", "goal", "motivation", "arc_direction", "secret"),
                event + ("public_knowledge", "hidden_truth"), place + ("description",),
            ))
        for cast_keys, event_keys, place_keys in levels:
            sources: dict[str, Any] = {
                "rule": "候选设定。核对人物最初立场和事件因果，后续变化须有行动依据。"
                        "背景隐情不等于角色已知，也不自动构成必须揭开的伏笔。",
                "cast": [fields(c, cast_keys) for c in bible.characters],
            }
            if event_keys and bible.timeline:
                sources["event_details"] = [
                    fields(e, event_keys) for e in sorted(bible.timeline, key=lambda e: e.order)
                ]
            if place_keys:
                sources["places"] = [fields(p, place_keys) for p in bible.locations]
            yield sources

    @classmethod
    def _with_batch_sources(cls, run: BlueprintRun, payload: dict, encoded: str) -> str:
        # At minimum try to keep the whole cast. Remove duplicate chapter
        # shapes and distant scene detail before omitting a person's role.
        # Never trade away a chapter entry or its closing state/dependencies.
        minimal = None
        for sources in cls._story_sources(run, outline=False):
            minimal = sources
            candidate = json.dumps(
                {**payload, "story_sources": sources}, ensure_ascii=False, separators=(",", ":"),
            )
            if len(candidate) <= 16000:
                return candidate
        if minimal is not None and payload.get("prior_chapter_progress"):
            progress = [entry.copy() for entry in payload["prior_chapter_progress"]]
            compact = {**payload, "prior_chapter_shapes": [], "prior_chapter_progress": progress,
                       "story_sources": minimal}
            candidate = json.dumps(compact, ensure_ascii=False, separators=(",", ":"))
            for entry in progress[:-3]:
                if len(candidate) <= 16000:
                    break
                if entry.pop("scene_progress", None) is not None:
                    candidate = json.dumps(compact, ensure_ascii=False, separators=(",", ":"))
            if len(candidate) <= 16000:
                return candidate
        return encoded

    @staticmethod
    def _timeline_contract(run: BlueprintRun) -> dict[str, Any]:
        # Generic context fitting can omit complete events. Preserve the
        # original order across dated and undated commitments in both batches.
        bible = run.story_bible_result.candidate
        registered = {place.name.strip(): place.name for place in bible.locations if place.name.strip()}
        dated = []
        ordered = []
        for entry in sorted(bible.timeline, key=lambda item: item.order):
            if re.search(r"第\s*[0-9０-９零〇一二两三四五六七八九十百千万]+\s*章", entry.event):
                ordered.append({"order": entry.order, "dated_index": len(dated)})
                dated.append(entry.event)
            else:
                ordered.append({"order": entry.order, "event": entry.event})
            # Event details in story_sources are optional, so keep confirmed
            # locations next to the actions even when that layer is omitted.
            if entry.location and entry.location.strip() in registered:
                ordered[-1]["location"] = registered[entry.location.strip()]
        located = any("location" in item for item in ordered)
        contract = {}
        # The separate, compact planner context can drop later timeline entries
        # or shorten a quotation. Preserve delegated answers and the limits on
        # who knows them, even when the optional story_sources section is cut.
        if requires_author_layer_resolution(run.book_brief.model_dump(mode="json"), run.request.instruction):
            hidden = [
                {"order": entry.order, "hidden_truth": entry.hidden_truth}
                for entry in sorted(bible.timeline, key=lambda item: item.order)
                if entry.hidden_truth.strip()
            ]
            secrets = [
                {"character": character.canonical_name, "secret": character.secret}
                for character in bible.characters if character.secret.strip()
            ]
            if hidden or secrets:
                contract["author_answers"] = {"timeline": hidden, "characters": secrets}
                contract["answer_boundary"] = (
                    "author_answers 是作者层既定事实，按 order 对照事件。它不授予角色新知识，也不要求提前揭底。"
                    "在应揭示的节拍用分场写清谁亲历、谁只听过转述、向谁说了什么、凭什么判断及如何改变选择。"
                    "复述原话须逐字核对说话人、受话人和原句，不能换成对另一件事的解释或新证词。"
                    "分别追踪知情、承认、当众表态和得知原因。后续重提须带来新的决定或代价。"
                    "收束时以实际行动呈现谁作决定、谁承担哪项后果及关系变化的触发事件，章末状态与分场一致。"
                )
        if dated:
            contract["dated_timeline"] = dated
            contract["timeline_rule"] = (
                "逐条核对 dated_timeline 的原文、章号和否定条件。后文安排不代表任何人已经知情。"
                "区分权限、实际使用和转告范围，许可按对象和用途分别生效。保全清单中的动作也须获准。"
                "未获准不得复制、转交、公开或让他人预先知情。既有许可限制持续到明确改变为止。"
            )
        if len(ordered) > len(dated) or located:
            contract["ordered_timeline"] = ordered
            contract["event_boundary"] = (
                "按 ordered_timeline 中的先后、人物归属和实际结果展开。dated_index 是 dated_timeline 的零起始下标。"
                "未指定章号的事件按当前节拍安排，不能提前兑现或改换当事人。未来设计不等于角色已知。"
            )
            if located:
                contract["event_boundary"] += (
                    "带 location 的事件须在该地点发生，核对分场 location_id。区分事发地与事后交接地，"
                    "写清转场经过和耗时，不能把不同地点合并。"
                )
        contract["state_boundary"] = (
            "逐场核对关键物品的数量、所在、持有人和可用条件。账面登记与实物分开追踪。"
            "损坏、交出或消耗后，除非有符合既定规则的修复、取回或补充过程，后文不得恢复使用或重复计数。"
        )
        plan = run.novel_plan_result.candidate if run.novel_plan_result else None
        deadlines = deferred_deadlines(run.book_brief, plan)
        if deadlines:
            contract["author_deadlines"] = [
                {"requirement": rule.source, "preceding_event": rule.event, "event_chapter": rule.chapter}
                for rule in deadlines
            ]
            transfers = [list(rule.transfer_subjects) for rule in deadlines if rule.transfer_subjects]
            if transfers:
                contract["deferred_transfer_subjects"] = transfers
                contract["transfer_rule"] = (
                    "逐一核对这些财物的实际归属。典期未满时可以决定不再筹赎，"
                    "但不能在节拍、卷末或下一卷卷初写成已经归典主。把届满和归属变化放在前置事件结束后的节拍。"
                )
            contract["deadline_rule"] = (
                "按作者原句区分决定和生效。前置事件发生前，期限仍未到，不能交接、移交所有权或将届满写成已发生。"
                "把决定与到期的实际后果拆到相应节拍，前置事件结束后才安排届满和交接。"
            )
        return contract

    @staticmethod
    def _with_future_time_cues(run: BlueprintRun, end: int, encoded: str) -> str:
        """Preserve prospective dates beyond the next three plot beats, if space permits."""
        if not run.novel_plan_result:
            return encoded
        cues = []
        for beat in run.novel_plan_result.candidate.main_plot:
            if not beat.target_chapter or beat.target_chapter <= end:
                continue
            clause = re.split(r"[，,。；;！!？?\n]", beat.summary, maxsplit=1)[0].strip()
            if re.fullmatch(r"[\u4e00-\u9fff]{2,12}(?:将至|将临|临近|前夕|开始前|到来前|尚未开始|尚未到来)", clause):
                cues.append([beat.target_chapter, clause])
        if not cues:
            return encoded
        data = json.loads(encoded)
        data["future_time_cues"] = sorted(cues)
        data["time_check"] = (
            "按章号核对后续节拍开头的时间原句，不把将至当成已发生。"
            "为途中、过夜和跨日留足时间，不把笼统的事前擅自缩成前一日或前夜。"
        )
        expanded = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        return expanded if len(expanded) <= 16000 else encoded

    @staticmethod
    def _future_plot_boundary(
        milestones: Iterable[BlueprintDirectorPlotMilestone],
        plan: NovelPlanCandidate,
        end_chapter: int,
    ) -> dict[str, Any]:
        # The ending and foreshadow payoff can otherwise read like instructions
        # to perform an action now, even when this window only grants permission.
        future = sorted(
            (m for m in milestones if m.target_chapter > end_chapter),
            key=lambda m: (m.target_chapter, m.order),
        )[:3]
        if not future:
            return {}
        summaries = {beat.beat_id: beat.summary for beat in plan.main_plot}
        return {
            "future_only": [
                {
                    "beat_id": m.beat_id,
                    "target_chapter": m.target_chapter,
                    "title": m.title,
                    "summary": summaries.get(m.beat_id, ""),
                }
                for m in future
            ],
            "timing_rule": (
                "future_only 只标明后续节拍，不能提前执行，也不能把后果写入本次收尾、"
                "人物变化或知情范围。标为首次的行动连同它的同义表达都须留到目标章，"
                "不得照搬到本章分场再标为加强。区分商议、获准、实际行动和承担后果。只铺垫本期获准的条件。"
            ),
        }

    @staticmethod
    def _with_prior_arc_changes(encoded: str, earlier: list[StoryArcCandidate]) -> str:
        """Preserve outcomes first, then pair them with whole actions in spare space."""
        if not earlier or len(encoded) >= 16000:
            return encoded
        data = json.loads(encoded)
        data["prior_arc_changes"] = []
        data["prior_arc_guidance"] = (
            "prior_arc_changes 按时间列出前弧候选中的部分转折，依次是卷号、弧号、弧内顺序、"
            "标题与后果原文。它们不是已接受正文。以最近的明确变化为准，不能因省略而重置。"
            "逐项核对已交付物品由谁保管、谁已经知情、哪些事尚未办完。后续使用须交代取回或转交，"
            "再次确认与第一次得知要分清。"
        )
        # The required sources, adjacent closing state and Director have already
        # been fitted. Use only spare space, never a prefix of a condition.
        remaining = min(2400, 16000 - len(json.dumps(data, ensure_ascii=False, separators=(",", ":"))))
        chosen = data["prior_arc_changes"]
        actions = []
        for arc in reversed(earlier):
            for turn in sorted(arc.turning_points, key=lambda t: t.order, reverse=True):
                if not turn.consequence.strip():
                    continue
                entry = [arc.volume_number, arc.arc_number, turn.order, turn.title, turn.consequence]
                size = len(json.dumps(entry, ensure_ascii=False, separators=(",", ":"))) + bool(chosen)
                if size <= remaining:
                    chosen.append(entry)
                    remaining -= size
                    if turn.description.strip():
                        actions.append([*entry[:3], turn.description])
        if not chosen:
            return encoded
        chosen.reverse()
        # Transfers may appear only in a description. Preserve the same
        # coordinates as the linked outcome without evicting any outcome.
        if actions:
            paired = {
                **data, "prior_arc_actions": [],
                "action_check": (
                    "prior_arc_actions 按相同卷号、弧号、弧内顺序补充上述转折的动作原文。"
                    "合看动作和后果，核对已交出、留下或取走的物品。再来同一地点不代表再办同一件事。"
                ),
            }
            space = 16000 - len(json.dumps(paired, ensure_ascii=False, separators=(",", ":")))
            included = paired["prior_arc_actions"]
            for action in actions:
                size = len(json.dumps(action, ensure_ascii=False, separators=(",", ":"))) + bool(included)
                if size <= space:
                    included.append(action)
                    space -= size
            if included:
                included.reverse()
                data = paired
        return json.dumps(data, ensure_ascii=False, separators=(",", ":"))

    @classmethod
    def _arc_batch_instruction(
        cls,
        run: BlueprintRun,
        item: BlueprintArcCandidateItem,
        *,
        prior_candidates: Iterable[Any] = (),
        batch_instruction: str = "",
        previous_failure: str = "",
    ) -> str:
        artifact = run.full_book_compilation_artifact
        assert artifact is not None
        compilation = artifact.compilation
        allocation = next(
            arc
            for arc in compilation.arcs
            if arc.volume_number == item.volume_number
            and arc.arc_number == item.arc_number
        )
        earlier = sorted(
            (arc for arc in prior_candidates if arc.target_chapter_end is not None
             and arc.target_chapter_end < allocation.target_chapter_start),
            key=lambda arc: arc.target_chapter_end,
        )
        director = compilation.global_director
        director_context: dict[str, Any] = {}
        if director is not None:
            # Project old saved allocations into the same local scope without
            # rewriting historical compilation snapshots or their revisions.
            allocation = allocation.model_copy(update={
                "objective_hint": FullBookBlueprintCompiler.arc_objective(allocation, director),
            })
            owned_milestones = [
                milestone for milestone in director.plot_milestones
                if allocation.target_chapter_start
                <= milestone.target_chapter <= allocation.target_chapter_end
            ]
            owned_ids = {milestone.beat_id for milestone in owned_milestones}
            plot_by_id = {
                beat.beat_id: beat for beat in run.novel_plan_result.candidate.main_plot
            }
            director_context = {
                **cls._timeline_contract(run),
                **cls._future_plot_boundary(
                    director.plot_milestones, run.novel_plan_result.candidate,
                    allocation.target_chapter_end,
                ),
                "mainline_goal": director.mainline_goal,
                "core_conflict": director.core_conflict,
                "central_question": director.central_question,
                "themes": director.themes,
                "ending_direction": director.ending_direction,
                "ending_constraint": director.ending_constraint,
                "climax_window": [
                    director.climax_chapter_start,
                    director.climax_chapter_end,
                ],
                "stage_directives": [
                    {
                        **directive.model_dump(mode="json"),
                        "target_chapter_start": max(directive.target_chapter_start, allocation.target_chapter_start),
                        "target_chapter_end": min(directive.target_chapter_end, allocation.target_chapter_end),
                        "required_plot_beat_ids": [beat_id for beat_id in directive.required_plot_beat_ids if beat_id in owned_ids],
                        "mainline_objective": "推进本弧窗口内节拍：" + "、".join(
                            milestone.title for milestone in owned_milestones
                            if directive.target_chapter_start <= milestone.target_chapter <= directive.target_chapter_end
                        ),
                    }
                    for directive in director.stage_directives
                    if not (
                        directive.target_chapter_end
                        < allocation.target_chapter_start
                        or directive.target_chapter_start
                        > allocation.target_chapter_end
                    )
                ],
                "plot_milestones": [
                    {
                        **milestone.model_dump(mode="json"),
                        "summary": plot_by_id[milestone.beat_id].summary
                        if milestone.beat_id in plot_by_id else "",
                    }
                    for milestone in owned_milestones
                ],
                "foreshadow_windows": [
                    window.model_dump(mode="json")
                    for window in director.foreshadow_windows
                    if not (
                        window.payoff_chapter_end
                        < allocation.target_chapter_start
                        or window.setup_chapter_start
                        > allocation.target_chapter_end
                    )
                ],
            }
        payload = {
            "task": (
                "生成一个 Story Arc 候选。只规划该弧，不写正文，不持久化，"
                "不得改变固定坐标或章节范围。opening_state 与 closing_state "
                "必须不同，并通过 turning_points 展示因果变化。"
                "所有 turning_points.character_ids 必须逐字复制 Story Bible "
                "characters 的 canonical_name 或 aliases，不得创造新人物。"
                "plot_milestones 的 target_chapter 决定节拍归属，只在本弧窗口完成相应事件；"
                "跨弧的阶段提示不授权重演前弧事件或提前完成后弧事件。"
                "卷末、全书结局、人物最终状态和时间线只提供全局背景，不能照搬作弧末目标。"
                "previous_arc_closing_state 是前弧候选的计划结果，须从该状态继续，"
                "不得重置人物关系、认知或已完成行动；它不代表正文已发生或已接受。"
            ) + (
                "私人记忆只有当事人听见。按章分清记忆触发和现场开口，旁人只能从实际喊话或独立来源获知。"
                "逐项核对转折的 description、consequence 与人物线，不得让旁人提前听见小名。"
                if personal_memory_commission(run.book_brief) else ""
            ) + (
                "证物安全硬规则：当前剧情中任何角色、机构、机械或方案都不得"
                "擦除、销毁、破坏、移动、改写证物或档案，也不得启动证据销毁预案；"
                "即使作为威胁、两难或结局也不允许。冲突只能通过保存、封存、拍摄、"
                "复制、对照或公开既有证据解决。历史篡改只能明确写成此前已发生并被"
                "观察到，不能写成当前行动。turning_points 中涉及证物时，必须使用"
                "‘保存、封存、拍摄、复制、对照或公开核验’，不得使用‘销毁、破坏、"
                "修改、移动、焚毁’。除非 Story Bible 或上游计划已明确建立，既有物证"
                "不得自行发声、震动、发出异常频率、与时间戳共振或自动激活。"
                if is_evidence_sensitive_text(
                    json.dumps(run.book_brief.model_dump(mode="json"), ensure_ascii=False)
                    + run.request.instruction + batch_instruction
                ) else ""
            ),
            "fixed_allocation": allocation.model_dump(mode="json"),
            "global_director": director_context,
            "author_instruction": run.request.instruction,
            "batch_instruction": batch_instruction.strip(),
            "previous_arc_closing_state": (
                earlier[-1].closing_state
                if earlier and earlier[-1].target_chapter_end == allocation.target_chapter_start - 1 else ""
            ),
        }
        if previous_failure:
            payload["retry_feedback"] = previous_failure[:800]
        if director:
            end = allocation.target_chapter_end
            later = [m for m in director.plot_milestones if m.target_chapter > end]
            # Repeat compact coordinates after the global ending and the
            # character arcs. Include distant beats missing from future_only.
            payload["arc_boundary"] = {
                "end_chapter": end,
                "reserved": [[m.target_chapter, m.title] for m in later],
                "check": (
                    "核对所有转折、人物变化、概述和收束。reserved 为后弧专属的章号和事件，"
                    "须保留其未完成状态，只能推进其前提。弧末只写本弧实际造成的新结果，"
                    "没有指定节拍的章节用来展开此前选择的后果，不能把下一弧的转折挪来填空。"
                    "人物已经判断和已经开口告知是两件事。后弧才说的话及听者由此得知的消息不得写入本弧。"
                    "逐项查明交出去的物品和仍可动用的资源。"
                ),
            }
        encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        if len(encoded) > 16000 and director:
            payload["arc_boundary"]["reserved"] = payload["arc_boundary"]["reserved"][:3]
            encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        if len(encoded) > 16000:
            for milestone in director_context.get("future_only", []):
                milestone.pop("summary", None)
            encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        if len(encoded) > 16000:
            raise BlueprintCandidateValidationError(
                "Arc batch instruction exceeds the bounded request limit; "
                "cannot preserve Director tasks, prior state and author instructions."
            )
        encoded = cls._with_batch_sources(run, payload, encoded)
        if director:
            outcomes = [
                {"character_name": m.character_name, "end_state": m.end_state,
                 "window": [m.resolution_chapter_start, m.resolution_chapter_end]}
                for m in director.character_arc_milestones
                if m.end_state.strip() and m.resolution_chapter_start <= allocation.target_chapter_end
                and m.resolution_chapter_end >= allocation.target_chapter_start
            ]
            if outcomes:
                # Keep the full existing character context and author rules. This
                # additional index must not silently cut a qualifier or omit a person.
                data = json.loads(encoded)
                data["character_outcomes"] = outcomes
                data["outcome_check"] = (
                    "逐项核对每位人物的 end_state，包括并列的具体生活结果。"
                    "在 window 与本弧交集内安排实现条件、行动和可见后果，已完成的只承接。"
                    "不得提前完成后弧节拍，也不能只写人物登场或改变态度就忽略具体结果。"
                )
                expanded = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
                if len(expanded) <= 16000:
                    encoded = expanded
        encoded = cls._with_future_time_cues(run, allocation.target_chapter_end, encoded)
        return cls._with_prior_arc_changes(encoded, earlier)

    async def generate_arc_candidate_batch(
        self,
        novel_id: str,
        run_id: str,
        request: BlueprintArcBatchGenerateRequest,
    ) -> BlueprintArcBatchGenerateResult:
        run = self.get(novel_id, run_id, request.user_id)
        self._assert_fresh(run)
        if run.status not in {"ready", "building_arc_candidates"}:
            raise BlueprintRunConflictError(
                "Blueprint Run status cannot generate Arc candidates: "
                f"{run.status}"
            )
        artifact = run.full_book_compilation_artifact
        if artifact is None:
            raise BlueprintRunConflictError(
                "Arc batch generation requires a saved full-book "
                "compilation."
            )
        if artifact.is_stale:
            raise BlueprintRunConflictError(
                "Arc batch generation requires a fresh full-book "
                "compilation."
            )
        if artifact.compilation.global_director is None:
            raise BlueprintRunConflictError(
                "Arc batch generation requires Global Director v1; "
                "recompile the full-book artifact."
            )
        claimed_run, operation_id, claimed = (
            self.storage.claim_arc_candidate_batch(
                novel_id,
                run_id,
                request.user_id,
                expected_revision=request.expected_revision,
                compilation_revision=artifact.compilation_revision,
                source_candidate_revision=run.candidate_revision,
                allocations=artifact.compilation.arcs,
                max_items=request.max_items,
                retry_failed=request.retry_failed,
                lease_seconds=request.lease_seconds,
            )
        )
        balance_stop = False
        if operation_id is not None:
            existing_items = self.storage.list_arc_candidates(
                novel_id,
                run_id,
                request.user_id,
                compilation_revision=artifact.compilation_revision,
            )
            prior_candidates = [
                item.result.candidate
                for item in existing_items
                if item.status == "ready"
                and not item.is_stale
                and item.result is not None
            ]
            for item in sorted(claimed, key=lambda row: row.target_chapter_start):
                try:
                    if balance_stop:
                        raise RuntimeError("Not sent: provider_insufficient_balance earlier in this batch.")
                    prior = sorted(
                        (arc for arc in prior_candidates if arc.target_chapter_end < item.target_chapter_start),
                        key=lambda arc: arc.target_chapter_end,
                    )
                    ready_ends = {arc.target_chapter_end for arc in prior}
                    missing = next((
                        arc for arc in artifact.compilation.arcs
                        if arc.target_chapter_end < item.target_chapter_start
                        and arc.target_chapter_end not in ready_ends
                    ), None)
                    if missing:
                        raise BlueprintCandidateValidationError(
                            f"Not sent: missing preceding fresh Arc V{missing.volume_number}/A{missing.arc_number}."
                        )
                    feedback = ""
                    if item.candidate_revision > 1:
                        history = self.storage.list_arc_candidate_history(
                            novel_id, run_id, request.user_id, compilation_revision=artifact.compilation_revision,
                            volume_number=item.volume_number, arc_number=item.arc_number,
                        )
                        feedback = next((
                            row.error for row in history
                            if row.candidate_revision < item.candidate_revision
                            and (row.error or "").startswith("Story Arc candidate violates deterministic")
                        ), "")
                    planner_request = PlannerGenerateRequest(
                        target="story_arc",
                        instruction=self._arc_batch_instruction(
                            claimed_run, item, prior_candidates=prior, previous_failure=feedback,
                            batch_instruction=request.instruction,
                        ),
                        provider=run.request.provider,
                        model=run.request.model,
                        use_memory=False,
                        reasoning_effort=(
                            request.reasoning_effort
                            or run.request.reasoning_effort
                        ),
                        temperature=run.request.novel_plan_temperature,
                        max_tokens=min(
                            max(run.request.novel_plan_max_tokens, 3600),
                            32000,
                        ),
                        volume_number=item.volume_number,
                        arc_number=item.arc_number,
                    )
                    result = await self.planner_service.generate(
                        novel_id,
                        planner_request,
                        story_bible_candidate=(
                            claimed_run.story_bible_result.candidate
                        ),
                        novel_plan_candidate=(
                            claimed_run.novel_plan_result.candidate
                        ),
                        existing_story_arc_candidates=prior[-24:],
                        source_author_instruction=claimed_run.request.instruction,
                        source_book_brief=claimed_run.book_brief,
                    )
                    candidate = result.candidate
                    if not isinstance(candidate, StoryArcCandidate):
                        raise BlueprintCandidateValidationError(
                            "Arc batch returned a non-Story-Arc candidate."
                        )
                    if (
                        candidate.target_chapter_start
                        != item.target_chapter_start
                        or candidate.target_chapter_end
                        != item.target_chapter_end
                    ):
                        raise BlueprintCandidateValidationError(
                            "Story Arc candidate changed fixed chapter "
                            "range: expected="
                            f"{item.target_chapter_start}-"
                            f"{item.target_chapter_end}, actual="
                            f"{candidate.target_chapter_start}-"
                            f"{candidate.target_chapter_end}"
                        )
                    if (
                        not candidate.opening_state.strip()
                        or not candidate.closing_state.strip()
                        or candidate.opening_state.strip()
                        == candidate.closing_state.strip()
                    ):
                        raise BlueprintCandidateValidationError(
                            "Story Arc candidate must change concrete state."
                        )
                    if not candidate.turning_points:
                        raise BlueprintCandidateValidationError(
                            "Story Arc candidate requires at least one "
                            "turning point."
                        )
                    constraint_violations = self._arc_constraint_violations(
                        claimed_run,
                        candidate,
                        neighbors=prior_candidates,
                    )
                    if constraint_violations:
                        raise BlueprintCandidateValidationError(
                            "Story Arc candidate violates deterministic "
                            "planning constraints: "
                            + " | ".join(constraint_violations[:3])
                        )
                    allocation = next(
                        allocation
                        for allocation in artifact.compilation.arcs
                        if allocation.volume_number == item.volume_number
                        and allocation.arc_number == item.arc_number
                    )
                    director = artifact.compilation.global_director
                    required_plot_beat_ids = []
                    foreshadow_window_ids = []
                    if director is not None:
                        required_plot_beat_ids = list(
                            dict.fromkeys(
                                milestone.beat_id
                                for milestone in director.plot_milestones
                                if allocation.target_chapter_start
                                <= milestone.target_chapter
                                <= allocation.target_chapter_end
                            )
                        )
                        foreshadow_window_ids = [
                            window.foreshadow_id
                            for window in director.foreshadow_windows
                            if not (
                                window.payoff_chapter_end
                                < allocation.target_chapter_start
                                or window.setup_chapter_start
                                > allocation.target_chapter_end
                            )
                        ]
                    candidate = candidate.model_copy(
                        update={
                            "metadata": {
                                **candidate.metadata,
                                "blueprint_stage_start": (
                                    allocation.stage_start
                                ),
                                "blueprint_stage_end": allocation.stage_end,
                                "blueprint_required_plot_beat_ids": (
                                    required_plot_beat_ids
                                ),
                                "blueprint_foreshadow_window_ids": (
                                    foreshadow_window_ids
                                ),
                            }
                        }
                    )
                    result = result.model_copy(
                        update={"candidate": candidate}
                    )
                    result = result.model_copy(
                        update={
                            "metadata": {
                                **result.metadata,
                                "blueprint_run_id": run_id,
                                "blueprint_candidate_revision": (
                                    run.candidate_revision
                                ),
                                "blueprint_compilation_revision": (
                                    artifact.compilation_revision
                                ),
                                "blueprint_arc_candidate_revision": (
                                    item.candidate_revision
                                ),
                            }
                        }
                    )
                    self.storage.complete_arc_candidate(
                        novel_id,
                        run_id,
                        request.user_id,
                        operation_id=operation_id,
                        item=item,
                        result=result,
                    )
                    prior_candidates.append(candidate)
                except Exception as exc:
                    balance_stop = balance_stop or is_insufficient_balance_error(exc)
                    self.storage.fail_arc_candidate(
                        novel_id,
                        run_id,
                        request.user_id,
                        operation_id=operation_id,
                        item=item,
                        error=str(exc),
                    )
            claimed_run = self.storage.finalize_arc_candidate_batch(
                novel_id,
                run_id,
                request.user_id,
                operation_id=operation_id,
                compilation_revision=artifact.compilation_revision,
            )

        decorated = self._decorate(claimed_run)
        items = self.list_arc_candidates(
            novel_id,
            run_id,
            request.user_id,
            compilation_revision=artifact.compilation_revision,
        )
        ready_count = sum(item.status == "ready" and not item.is_stale for item in items)
        failed_count = sum(item.status == "failed" and not item.is_stale for item in items)
        return BlueprintArcBatchGenerateResult(
            provider_insufficient_balance=balance_stop,
            run=decorated,
            items=items,
            claimed_count=len(claimed),
            ready_count=ready_count,
            failed_count=failed_count,
            remaining_count=max(
                artifact.compilation.arc_count - ready_count,
                0,
            ),
        )

    def list_chapter_candidates(
        self,
        novel_id: str,
        run_id: str,
        user_id: str,
        *,
        compilation_revision: int | None = None,
    ) -> list[BlueprintChapterCandidateItem]:
        run = self.get(novel_id, run_id, user_id)
        items = self.storage.list_chapter_candidates(
            novel_id,
            run_id,
            user_id,
            compilation_revision=compilation_revision,
        )
        if run.is_stale or (
            run.full_book_compilation_artifact is not None
            and run.full_book_compilation_artifact.is_stale
        ):
            return [
                item.model_copy(update={"is_stale": True})
                for item in items
            ]
        return items

    def list_chapter_candidate_history(
        self,
        novel_id: str,
        run_id: str,
        user_id: str,
        *,
        compilation_revision: int,
        chapter_number: int,
    ) -> list[BlueprintChapterCandidateItem]:
        run = self.get(novel_id, run_id, user_id)
        items = self.storage.list_chapter_candidate_history(
            novel_id,
            run_id,
            user_id,
            compilation_revision=compilation_revision,
            chapter_number=chapter_number,
        )
        if run.is_stale:
            return [item.model_copy(update={"is_stale": True}) for item in items]
        return items

    def diff_chapter_candidate_revisions(
        self,
        novel_id: str,
        run_id: str,
        user_id: str,
        *,
        compilation_revision: int,
        chapter_number: int,
        from_candidate_revision: int,
        to_candidate_revision: int,
        max_changes: int = 500,
    ) -> BlueprintPlanningCandidateDiff:
        history = self.list_chapter_candidate_history(
            novel_id,
            run_id,
            user_id,
            compilation_revision=compilation_revision,
            chapter_number=chapter_number,
        )
        by_revision = {item.candidate_revision: item for item in history}
        try:
            before = by_revision[int(from_candidate_revision)]
            after = by_revision[int(to_candidate_revision)]
        except KeyError as exc:
            raise BlueprintRunNotFoundError(
                f"{run_id}:chapter:{chapter_number}:r{exc.args[0]}"
            ) from exc
        changes = self._diff_documents(
            self._planning_candidate_document(before),
            self._planning_candidate_document(after),
        )
        normalized_max = min(max(int(max_changes), 1), 2000)
        return BlueprintPlanningCandidateDiff(
            run_id=run_id,
            target="chapter_plan",
            coordinate_key=f"chapter:{chapter_number}",
            compilation_revision=compilation_revision,
            from_candidate_revision=from_candidate_revision,
            to_candidate_revision=to_candidate_revision,
            changes=changes[:normalized_max],
            total_change_count=len(changes),
            truncated=len(changes) > normalized_max,
            affected_coordinates=[f"chapter:{chapter_number}"],
            requires_chapter_regeneration=False,
        )

    def restore_chapter_candidate_revision(
        self,
        novel_id: str,
        run_id: str,
        *,
        compilation_revision: int,
        chapter_number: int,
        candidate_revision: int,
        request: BlueprintCandidateRestoreRequest,
    ) -> BlueprintChapterCandidateRestoreResult:
        run = self.get(novel_id, run_id, request.user_id)
        self._assert_fresh(run)
        if (
            run.full_book_compilation_artifact is None
            or run.full_book_compilation_artifact.is_stale
        ):
            raise BlueprintRunConflictError(
                "Chapter restore requires a fresh full-book compilation."
            )
        saved, item = self.storage.restore_chapter_candidate_revision(
            novel_id,
            run_id,
            request.user_id,
            expected_revision=request.expected_revision,
            compilation_revision=compilation_revision,
            chapter_number=chapter_number,
            candidate_revision=candidate_revision,
            edit_summary=request.edit_summary,
        )
        return BlueprintChapterCandidateRestoreResult(
            run=self._decorate(saved),
            item=item,
        )

    def update_chapter_candidate(
        self,
        novel_id: str,
        run_id: str,
        *,
        compilation_revision: int,
        chapter_number: int,
        request: BlueprintChapterCandidateUpdateRequest,
    ) -> BlueprintChapterCandidateUpdateResult:
        run = self.get(novel_id, run_id, request.user_id)
        self._assert_fresh(run)
        artifact = run.full_book_compilation_artifact
        if artifact is None or artifact.is_stale:
            raise BlueprintRunConflictError(
                "Chapter editing requires a fresh full-book compilation."
            )
        if artifact.compilation_revision != compilation_revision:
            raise BlueprintRunConflictError(
                "Chapter editing requires the current compilation revision."
            )
        allocation = next(
            (
                item
                for item in artifact.compilation.chapters
                if item.chapter_number == chapter_number
            ),
            None,
        )
        if allocation is None:
            raise BlueprintRunConflictError(
                f"Chapter coordinate is not in compilation: {chapter_number}"
            )
        history = self.list_chapter_candidate_history(
            novel_id,
            run_id,
            request.user_id,
            compilation_revision=compilation_revision,
            chapter_number=chapter_number,
        )
        if not history or history[0].result is None:
            raise BlueprintRunConflictError(
                "Chapter editing requires a current ready candidate."
            )
        current = history[0]
        candidate = request.candidate
        if (
            candidate.chapter_number != chapter_number
            or candidate.arc_id != current.candidate_arc_id
            or candidate.target_word_count != allocation.target_word_count
        ):
            raise BlueprintCandidateValidationError(
                "Edited Chapter cannot change arc_id, chapter_number, or "
                "target_word_count."
            )
        if chapter_state_issue(candidate) or len(candidate.scene_beats) < 2:
            raise BlueprintCandidateValidationError(
                "Edited Chapter requires a state change and at least two "
                "scene beats."
            )
        prior_candidates = [
            item.result.candidate
            for item in self.list_chapter_candidates(
                novel_id,
                run_id,
                request.user_id,
                compilation_revision=compilation_revision,
            )
            if (
                item.chapter_number != chapter_number
                and item.status == "ready"
                and item.result is not None
                and isinstance(item.result.candidate, ChapterPlanCandidate)
            )
        ]
        constraint_violations = self._chapter_constraint_violations(
            run,
            candidate,
            compilation_revision=compilation_revision,
            chapter_number=chapter_number,
            prior_candidates=iter(prior_candidates),
        )
        if constraint_violations:
            raise BlueprintCandidateValidationError(
                "Edited Chapter violates deterministic planning constraints: "
                + " | ".join(constraint_violations[:3])
            )
        duplicate_of = self._find_duplicate_chapter_candidate(
            candidate,
            iter(prior_candidates),
        )
        if duplicate_of is not None:
            raise BlueprintCandidateValidationError(
                "Edited Chapter duplicates the narrative shape of chapter "
                f"{duplicate_of}."
            )
        reused_fields = self._chapter_reused_fields(
            candidate,
            iter(prior_candidates),
        )
        if reused_fields:
            field, duplicate_of = next(iter(reused_fields.items()))
            raise BlueprintCandidateValidationError(
                f"Edited Chapter reuses an identical {field} from chapter "
                f"{duplicate_of}."
            )
        required_metadata = {
            key: value
            for key, value in current.result.candidate.metadata.items()
            if key.startswith("blueprint_")
        }
        candidate = candidate.model_copy(
            update={
                "metadata": {
                    **candidate.metadata,
                    **required_metadata,
                    "blueprint_story_stage": allocation.story_stage,
                    "blueprint_narrative_rhythm": allocation.rhythm,
                }
            }
        )
        result = current.result.model_copy(
            update={
                "candidate": candidate,
                "metadata": {
                    **current.result.metadata,
                    "blueprint_chapter_candidate_revision": (
                        current.candidate_revision + 1
                    ),
                    "blueprint_revision_origin": request.revision_origin,
                    "blueprint_author_edited": (
                        request.revision_origin == "author_edit"
                    ),
                    "blueprint_model_revised": (
                        request.revision_origin == "model_revision"
                    ),
                },
            }
        )
        saved, item = self.storage.update_chapter_candidate(
            novel_id,
            run_id,
            request.user_id,
            expected_revision=request.expected_revision,
            compilation_revision=compilation_revision,
            chapter_number=chapter_number,
            result=result,
            edit_summary=request.edit_summary,
        )
        return BlueprintChapterCandidateUpdateResult(
            run=self._decorate(saved),
            item=item,
        )

    @staticmethod
    def _candidate_arc_id(
        run_id: str,
        compilation_revision: int,
        volume_number: int,
        arc_number: int,
    ) -> str:
        return (
            f"blueprint:{run_id}:c{compilation_revision}:"
            f"v{volume_number}:a{arc_number}"
        )

    @classmethod
    def _character_scene_history(cls, run: BlueprintRun, chapters: Iterable[Any]) -> dict[str, list[int]]:
        """Index structured participants only. A name in a summary is not an assigned scene."""
        references = cls._candidate_character_references(run)
        scenes: dict[str, set[int]] = {}
        for chapter in chapters:
            for beat in getattr(chapter, "scene_beats", ()):
                for reference in getattr(beat, "character_ids", None) or ():
                    owner = references.get(cls._normalize(reference))
                    if owner:
                        scenes.setdefault(owner, set()).add(chapter.chapter_number)
        return {key: sorted(scenes[owner]) for key, owner in references.items() if owner in scenes}

    @staticmethod
    def _with_future_arc_handoffs(end: int, future_arcs: Iterable[StoryArcCandidate], encoded: str) -> str:
        """Later arcs can schedule transfers absent from the main plot. Keep the whole turn or omit it."""
        if len(encoded) >= 16000:
            return encoded
        transfer = re.compile(
            r"交还|交给|交回|交出[\u4e00-\u9fff]|[未没不已]交出|交接|交付|交清|转交|移交|"
            r"收回|取回|领回|归还|仍在手里|尚未还"
        )
        rows = []
        data = json.loads(encoded)
        data["handoff_check"] = (
            "后弧候选的章号、动作和后果，仅供核对交接时点，不能提前执行或当成人物已知。"
            "分清来意、暂存和实际交付。若后弧明确仍由原主保管，本章须为此保留条件。"
        )
        data["future_arc_handoffs"] = rows
        remaining = min(1400, 16000 - len(json.dumps(data, ensure_ascii=False, separators=(",", ":"))))
        for arc in sorted(future_arcs, key=lambda a: a.target_chapter_start):
            if arc.target_chapter_start <= end:
                continue
            for n, turn in sorted(assigned_turns(arc, arc.target_chapter_start), key=lambda pair: (pair[0], pair[1].order)):
                if not transfer.search(turn.description) and not transfer.search(turn.consequence or ""):
                    continue
                row = [n, turn.description, turn.consequence]
                cost = len(json.dumps(row, ensure_ascii=False, separators=(",", ":"))) + 1
                if cost <= remaining:
                    rows.append(row)
                    remaining -= cost
        return json.dumps(data, ensure_ascii=False, separators=(",", ":")) if rows else encoded

    @classmethod
    def _chapter_batch_instruction(
        cls,
        run: BlueprintRun,
        item: BlueprintChapterCandidateItem,
        arc_candidate: StoryArcCandidate,
        *,
        prior_candidates: Iterable[Any] = (),
        future_arcs: Iterable[StoryArcCandidate] = (),
        previous_failure: str | None = None,
        batch_instruction: str = "",
    ) -> str:
        artifact = run.full_book_compilation_artifact
        assert artifact is not None
        compilation = artifact.compilation
        allocation = next(
            chapter
            for chapter in compilation.chapters
            if chapter.chapter_number == item.chapter_number
        )
        director = compilation.global_director
        director_context: dict[str, Any] = {}
        if director is not None:
            stage = next(
                directive
                for directive in director.stage_directives
                if directive.target_chapter_start
                <= item.chapter_number
                <= directive.target_chapter_end
            )
            chapter_milestones = [
                milestone for milestone in director.plot_milestones
                if milestone.target_chapter == item.chapter_number
            ]
            plot_by_id = {
                beat.beat_id: beat for beat in run.novel_plan_result.candidate.main_plot
            }
            director_context = {
                **cls._timeline_contract(run),
                **cls._future_plot_boundary(
                    director.plot_milestones, run.novel_plan_result.candidate,
                    item.chapter_number,
                ),
                "mainline_goal": director.mainline_goal,
                "central_question": director.central_question,
                "stage_directive": {
                    **stage.model_dump(mode="json"),
                    "required_plot_beat_ids": [milestone.beat_id for milestone in chapter_milestones],
                    "mainline_objective": (
                        "推进本章节拍：" + "、".join(milestone.title for milestone in chapter_milestones)
                        if chapter_milestones else "承接前章结果，推进本弧内尚未完成的铺垫或后果。"
                    ),
                },
                "plot_milestones": [
                    {
                        **milestone.model_dump(mode="json"),
                        "summary": plot_by_id[milestone.beat_id].summary
                        if milestone.beat_id in plot_by_id else "",
                    }
                    for milestone in chapter_milestones
                ],
                "character_arc_milestones": [
                    milestone.model_dump(mode="json")
                    for milestone in director.character_arc_milestones
                ],
                "narrative_questions": [
                    question.model_dump(mode="json")
                    for question in director.narrative_questions
                    if question.open_chapter <= item.chapter_number
                    <= question.expected_resolution_chapter_end
                ],
                "foreshadow_windows": [
                    window.model_dump(mode="json")
                    for window in director.foreshadow_windows
                    if window.setup_chapter_start <= item.chapter_number
                    <= window.payoff_chapter_end
                ],
            }
        # Nearby structured context alone loses earlier discoveries when a
        # book crosses an arc/context window. Keep a chronological ledger of
        # every preceding candidate, explicitly distinct from accepted prose.
        # Retain early discoveries as well as the latest changes of state.
        def _bounded(value: Any, limit: int) -> str:
            text = str(value or "").strip()
            return text if len(text) <= limit else text[:limit].rstrip() + "…"

        history = sorted(
            (
                prior for prior in prior_candidates
                if prior.chapter_number < item.chapter_number
            ),
            key=lambda prior: prior.chapter_number,
        )
        if director is not None:
            # A shared climax window can otherwise leave a supporting arc
            # without a scene. An appearance is never proof of resolution.
            participants = cls._character_scene_history(run, history)
            for milestone in director_context["character_arc_milestones"]:
                start = milestone["resolution_chapter_start"]
                end = milestone["resolution_chapter_end"]
                if not start <= item.chapter_number <= end:
                    continue
                appearances = participants.get(cls._normalize(milestone["character_id"]))
                if not appearances:
                    appearances = participants.get(cls._normalize(milestone["character_name"]), [])
                milestone["last_planned_scene_in_resolution_window"] = (
                    appearances[-1] if appearances and appearances[-1] >= start else None
                )
            if any("last_planned_scene_in_resolution_window" in m
                   for m in director_context["character_arc_milestones"]):
                director_context["character_resolution_guidance"] = (
                    "仅带有 last_planned_scene_in_resolution_window 的人物线处在收束期。该字段仅表示窗口内"
                    "最近安排的出场章号，空值表示尚无分场，不是收束证明。对照前序进展，优先为尚无分场的"
                    "人物安排能体现本人最终选择和后果的行动，列明对应 character_ids。"
                    "拆开核对 end_state 的每个结果，尤其是仍待完成的具体事务。已有出场也要核对是否办完。"
                    "遵守出场条件和节拍时序，分摊到剩余章节。不能靠提名、他人代办或重演已完成的行动收束。"
                )
            for window in director_context["foreshadow_windows"]:
                number = item.chapter_number
                if window["setup_chapter_start"] <= number <= window["setup_chapter_end"]:
                    window["current_task"] = "铺垫"
                elif window["payoff_chapter_start"] <= number <= window["payoff_chapter_end"]:
                    window["current_task"] = "兑现"
                elif number in window["reinforce_chapters"]:
                    window["current_task"] = "加强"
            if any("current_task" in w for w in director_context["foreshadow_windows"]):
                director_context["foreshadow_guidance"] = (
                    "按 current_task 区分本章铺垫、加强与兑现。铺垫须留下可回查的条件或阻碍，不能提前写结果。"
                    "加强只能推进条件或代价，主线的首次选择、反驳、交付等标志动作必须留到指定节拍。"
                    "逐项核对 future_only 的完整事件，保留后续节拍中的关键动作，不能只留下日子或地点。"
                    "若交接留到后文，本章铺垫只写需要与阻碍，东西仍须由原持有人保管。"
                    "兑现须安排产生变化与后果的行动，不能仅靠讨论或预告。把对应编号和具体安排写在"
                    " continuity_dependencies 中，编号不进小说正文。"
                )

        def _progress_ledger(
            summary_limit: int,
            reveal_limit: int,
            state_limit: int,
            beat_limit: int,
            dependency_depth: int = 3,
            recent_limit: int = 320,
        ) -> list[dict[str, Any]]:
            entries = []
            for index, prior in enumerate(history):
                distance = len(history) - index
                state = prior.closing_state.strip()
                limit = recent_limit if distance <= 3 else state_limit
                if len(state) > limit:
                    # Qualifiers and reversals often come at the end.
                    head = limit // 2
                    state = state[:head] + "…" + state[-(limit - head - 1):]
                entry = {
                    "chapter_number": prior.chapter_number,
                    "title": _bounded(prior.title, 64),
                    "summary": _bounded(prior.summary, summary_limit),
                    "reveal": _bounded(prior.reveal, reveal_limit),
                    "closing_state": state,
                }
                # Include intact sets only. A prefix of a list or sentence
                # could omit the condition that limits an earlier promise.
                if distance <= dependency_depth and prior.continuity_dependencies:
                    entry["continuity_dependencies"] = prior.continuity_dependencies
                if beat_limit:
                    entry["scene_progress"] = [
                        _bounded(beat.summary, beat_limit)
                        for beat in prior.scene_beats
                        if beat.summary.strip()
                    ]
                entries.append(entry)
            return entries

        prior_shape: list[dict[str, Any]] = []
        for prior in history[-20:]:
            prior_shape.append(
                {
                    "chapter_number": getattr(prior, "chapter_number", None),
                    "title": _bounded(getattr(prior, "title", ""), 160),
                    "opening_state": _bounded(
                        getattr(prior, "opening_state", ""), 280
                    ),
                    "closing_state": _bounded(
                        getattr(prior, "closing_state", ""), 280
                    ),
                }
            )
        payload = {
            "task": (
                "生成一个 Chapter Plan 候选，不写正文、不持久化。"
                "严格保持 candidate_arc_id、chapter_number、"
                "target_word_count；至少规划两个有因果变化的 scene beats。"
                "opening_state 与 closing_state 必须具体、非空且不同；"
                "标题不得与前面任何章节完全相同；不得复用前面章节完全相同的 "
                "opening_state 或 closing_state，每章承接前序候选的已规划进展。"
                "prior_chapter_progress 是候选规划账本，不代表正文已发生或已接受。"
                "同一人或物按章号追踪，以最近一次明确变更为准。逐项复核近期 closing_state 和 "
                "continuity_dependencies，区分退出与接任、临时代办与正式承担、在手与可用。"
                "省略号表示节选，不能据缺文推断条件已经解除。跨日写清相对哪一天、实际经过多久。"
                "分场要呈现改变开场状态的原因。上章约好的替手、去向或期限若有变化，"
                "先交代谁因何未履约或改约，再写缺口与补救。跨日转场要在相邻分场写出行程，"
                "不能只记在 continuity_dependencies 中。"
                "账本中已规划完成的信息获取、行动和关系变化等事件，"
                "不得在本章重新作为首次取得、尚未发生或重复高潮。复用材料时必须明确"
                "它是既有材料，并写明此次新增的检验、决定或后果，不能改措辞重演旧事。"
                "已经产生不可逆后果的状态不得倒退；若 Arc 的笼统目标已被前章完成，"
                "应推进其后果，不能为了重新满足 Arc 描述而重置剧情。"
                "按 story_arc_candidate.turning_points 的先后，对照前章已做、当前要做和留待后章的行动。"
                "逐项核对当事人、交接物及实际代价。相邻节拍若写明同一天，分配各章时段和路程，不能再过一夜。"
                "plot_milestones 只列归属本章的节拍；本章没有节拍时应铺垫或推进后果，"
                "不得提前兑现未来节拍，也不得把所属阶段的全部事件重复塞入每一章。"
            ) + (
                "证物安全硬规则：当前剧情中任何角色、机构、机械或方案都不得"
                "擦除、销毁、破坏、移动、改写证物或档案，也不得启动证据销毁预案；"
                "即使作为威胁、两难或结局也不允许。冲突只能通过保存、封存、拍摄、"
                "复制、对照或公开既有证据解决。历史篡改只能明确写成此前已发生并被"
                "观察到，不能写成当前行动。除非 Story Bible 或上游计划已明确建立，"
                "既有物证不得自行发声、震动、发出异常频率、与时间戳共振或自动激活。"
                if is_evidence_sensitive_text(
                    json.dumps(run.book_brief.model_dump(mode="json"), ensure_ascii=False)
                    + run.request.instruction + batch_instruction
                ) else ""
            ),
            "fixed_allocation": allocation.model_dump(mode="json"),
            "candidate_arc_id": item.candidate_arc_id,
            "planned_total_chapters": compilation.chapter_count,
            "story_arc_candidate": arc_candidate.model_dump(mode="json"),
            "global_director": director_context,
            "author_instruction": run.request.instruction,
            "batch_instruction": batch_instruction.strip(),
            "prior_chapter_shapes": prior_shape,
            "prior_chapter_progress": _progress_ledger(320, 160, 200, 120),
            "retry_feedback": (
                "上一轮候选未通过确定性门禁："
                + _bounded(previous_failure, 1200)
                if previous_failure
                else ""
            ),
        }

        def _dump() -> str:
            return json.dumps(
                payload,
                ensure_ascii=False,
                separators=(",", ":"),
            )

        # Never slice the serialized JSON: a character-boundary cut can make
        # the planner prompt unparsable exactly when a retry carries long
        # evidence/state text.  Keep the hard request limit by progressively
        # dropping optional context while preserving a complete JSON object.
        encoded = _dump()
        while len(encoded) > 16000 and len(prior_shape) > 1:
            prior_shape.pop(0)
            payload["prior_chapter_shapes"] = prior_shape
            encoded = _dump()
        if len(encoded) > 16000:
            payload["prior_chapter_shapes"] = []
            encoded = _dump()
        if len(encoded) > 16000:
            # The fixed allocation and task are the minimum contract needed
            # for deterministic parsing; retain a compact arc summary rather
            # than returning malformed/truncated JSON.
            arc = payload.get("story_arc_candidate") or {}
            payload["story_arc_candidate"] = {
                key: arc.get(key)
                for key in (
                    "volume_number",
                    "arc_number",
                    "title",
                    "objective",
                    "summary",
                    "opening_state",
                    "closing_state",
                    "target_chapter_start",
                    "target_chapter_end",
                )
                if key in arc
            }
            # The separately fitted planner context can lose the entire list.
            # Keep the ordered actions together, including the final handoff,
            # before fitting optional details of older chapters.
            if arc.get("turning_points"):
                payload["story_arc_candidate"]["turning_points"] = [
                    {"order": turn["order"], "description": turn.get("description") or turn["title"],
                     "consequence": turn.get("consequence", "")}
                    for turn in sorted(arc["turning_points"], key=lambda t: t["order"])
                ]
            encoded = _dump()
        for limits in (
            (240, 120, 200, 80),
            (180, 80, 200, 48),
            (180, 80, 200, 0),
            (120, 64, 160, 0),
            (80, 40, 100, 0),
            (80, 40, 80, 0, 2, 240),
            (80, 40, 60, 0, 1, 200),
            (80, 40, 60, 0, 0, 160),
            (80, 40, 60, 0, 0, 60),
        ):
            if len(encoded) <= 16000:
                break
            if len(limits) > 4:
                # Preserve the last three handoffs before spending their budget
                # on long consequences. Never truncate an individual action.
                for turn in payload["story_arc_candidate"].get("turning_points", []):
                    turn.pop("consequence", None)
                encoded = _dump()
                if len(encoded) <= 16000:
                    break
            payload["prior_chapter_progress"] = _progress_ledger(*limits)
            encoded = _dump()
        if len(encoded) > 16000 and director_context:
            # Keep the current chapter's tasks intact even in a long book.
            # Do not drop the Director to make room for optional history.
            for milestone in director_context.get("future_only", []):
                milestone.pop("summary", None)
            encoded = _dump()
        if len(encoded) > 16000 and director_context:
            compact = dict(director_context)
            compact["character_arc_milestones"] = [
                {key: value for key, value in m.items() if key in {
                    "character_id", "character_name", "end_state", "resolution_chapter_start",
                    "resolution_chapter_end", "last_planned_scene_in_resolution_window",
                    "midpoint_chapter", "midpoint_shift",
                }}
                for m in director_context["character_arc_milestones"]
                if "last_planned_scene_in_resolution_window" in m or m["midpoint_chapter"] == item.chapter_number
            ]
            compact["foreshadow_windows"] = [
                w for w in director_context["foreshadow_windows"] if "current_task" in w
            ]
            payload["global_director"] = compact
            encoded = _dump()
        if len(encoded) > 16000:
            raise BlueprintCandidateValidationError(
                "Chapter batch instruction exceeds the bounded request limit; "
                "cannot preserve arc actions, current Director tasks, all prior chapter progress and author instructions."
            )
        # Fit later transfers before optional event details, never at the cost of the cast.
        later = list(future_arcs)
        end = arc_candidate.target_chapter_end
        enriched = cls._with_future_arc_handoffs(end, later, encoded) if later else encoded
        if enriched != encoded:
            fitted = cls._with_batch_sources(run, json.loads(enriched), enriched)
            if fitted != enriched:
                return cls._with_future_time_cues(run, item.chapter_number, fitted)
        encoded = cls._with_batch_sources(run, payload, encoded)
        encoded = cls._with_future_time_cues(run, item.chapter_number, encoded)
        return cls._with_future_arc_handoffs(end, later, encoded) if later else encoded

    async def generate_chapter_candidate_batch(
        self,
        novel_id: str,
        run_id: str,
        request: BlueprintChapterBatchGenerateRequest,
    ) -> BlueprintChapterBatchGenerateResult:
        run = self.get(novel_id, run_id, request.user_id)
        self._assert_fresh(run)
        if run.status not in {"ready", "building_chapter_candidates"}:
            raise BlueprintRunConflictError(
                "Blueprint Run status cannot generate Chapter candidates: "
                f"{run.status}"
            )
        artifact = run.full_book_compilation_artifact
        if artifact is None or artifact.is_stale:
            raise BlueprintRunConflictError(
                "Chapter batch generation requires a fresh saved "
                "full-book compilation."
            )
        if artifact.compilation.global_director is None:
            raise BlueprintRunConflictError(
                "Chapter batch generation requires Global Director v1."
            )
        arc_items = self.list_arc_candidates(
            novel_id,
            run_id,
            request.user_id,
            compilation_revision=artifact.compilation_revision,
        )
        ready_arcs = {
            (item.volume_number, item.arc_number): item
            for item in arc_items
            if item.status == "ready"
            and not item.is_stale
            and item.result is not None
            and isinstance(item.result.candidate, StoryArcCandidate)
        }
        candidate_arc_ids = {
            coordinate: self._candidate_arc_id(
                run_id,
                artifact.compilation_revision,
                coordinate[0],
                coordinate[1],
            )
            for coordinate in ready_arcs
        }
        claimed_run, operation_id, claimed = (
            self.storage.claim_chapter_candidate_batch(
                novel_id,
                run_id,
                request.user_id,
                expected_revision=request.expected_revision,
                compilation_revision=artifact.compilation_revision,
                source_candidate_revision=run.candidate_revision,
                allocations=artifact.compilation.chapters,
                ready_arcs=ready_arcs,
                candidate_arc_ids=candidate_arc_ids,
                max_items=request.max_items,
                retry_failed=request.retry_failed,
                lease_seconds=request.lease_seconds,
            )
        )
        balance_stop = False
        if operation_id is not None:
            existing_items = self.storage.list_chapter_candidates(
                novel_id,
                run_id,
                request.user_id,
                compilation_revision=artifact.compilation_revision,
            )
            prior_candidates = [
                item.result.candidate
                for item in existing_items
                if item.status == "ready"
                and not item.is_stale
                and item.result is not None
            ]
            for item in sorted(claimed, key=lambda item: item.chapter_number):
                coordinate = (item.volume_number, item.arc_number)
                arc_result = ready_arcs[coordinate].result
                assert arc_result is not None
                arc_candidate = arc_result.candidate
                assert isinstance(arc_candidate, StoryArcCandidate)
                try:
                    if balance_stop:
                        raise RuntimeError("Not sent: provider_insufficient_balance earlier in this batch.")
                    prior_for_item = sorted(
                        (
                            prior for prior in prior_candidates
                            if prior.chapter_number < item.chapter_number
                        ),
                        key=lambda prior: prior.chapter_number,
                    )
                    prior_numbers = {
                        prior.chapter_number for prior in prior_for_item
                    }
                    missing_predecessor = next(
                        (
                            allocation.chapter_number
                            for allocation in artifact.compilation.chapters
                            if allocation.chapter_number < item.chapter_number
                            and allocation.chapter_number not in prior_numbers
                        ),
                        None,
                    )
                    if missing_predecessor is not None:
                        raise BlueprintCandidateValidationError(
                            "Chapter generation requires all preceding fresh "
                            "candidates; missing chapter "
                            f"{missing_predecessor}. Retry that chapter first."
                        )
                    previous_failure: str | None = None
                    # Preserve the latest bounded validator feedback for a
                    # retry of the same chapter.  It is sent only to the
                    # model as corrective context; failed candidates remain
                    # append-only audit rows and are never reused as data.
                    try:
                        history = self.storage.list_chapter_candidate_history(
                            novel_id,
                            run_id,
                            request.user_id,
                            compilation_revision=artifact.compilation_revision,
                            chapter_number=item.chapter_number,
                        )
                        previous_failure = next(
                            (
                                history_item.error
                                for history_item in history
                                if history_item.candidate_revision
                                < item.candidate_revision
                                and history_item.error
                                # Only candidate diagnostics belong in a writing prompt.
                                # Provider errors and unissued requests stay in the audit log.
                                and history_item.error.startswith((
                                    "Chapter candidate ", "Chapter Plan candidate ",
                                    "Planner structured output remained invalid ",
                                    "Planner changed fixed Chapter Plan coordinates.",
                                    "Planner candidate contains an invalid canonical ",
                                ))
                            ),
                            None,
                        )
                    except Exception:
                        # A diagnostic read must never block generation.  The
                        # normal structural/semantic validators below remain
                        # the source of truth if history is unavailable.
                        previous_failure = None
                    planner_request = PlannerGenerateRequest(
                        target="chapter_plan",
                        instruction=(
                            self._chapter_batch_instruction(
                                claimed_run,
                                item,
                                arc_candidate,
                                prior_candidates=prior_for_item,
                                future_arcs=(a.result.candidate for a in ready_arcs.values()
                                             if a.target_chapter_start > arc_candidate.target_chapter_end),
                                previous_failure=previous_failure,
                                batch_instruction=request.instruction,
                            )
                        ),
                        provider=run.request.provider,
                        model=run.request.model,
                        use_memory=False,
                        reasoning_effort=(
                            request.reasoning_effort
                            or run.request.reasoning_effort
                        ),
                        temperature=run.request.novel_plan_temperature,
                        max_tokens=run.request.chapter_token_budget,
                        arc_id=item.candidate_arc_id,
                        chapter_number=item.chapter_number,
                    )
                    result = await self.planner_service.generate(
                        novel_id,
                        planner_request,
                        story_bible_candidate=(
                            claimed_run.story_bible_result.candidate
                        ),
                        novel_plan_candidate=(
                            claimed_run.novel_plan_result.candidate
                        ),
                        story_arc_candidate=arc_candidate,
                        nearby_chapter_plan_candidates=prior_for_item[-12:],
                        prior_chapter_closings={
                            prior.chapter_number: prior.closing_state.strip() for prior in prior_for_item
                        },
                        source_book_brief=claimed_run.book_brief,
                        fixed_chapter_words=item.target_word_count,
                        planned_total_chapters=(
                            artifact.compilation.chapter_count
                        ),
                        source_author_instruction=(
                            claimed_run.request.instruction + "\n" + request.instruction
                        ),
                    )
                    candidate = result.candidate
                    if not isinstance(candidate, ChapterPlanCandidate):
                        raise BlueprintCandidateValidationError(
                            "Chapter batch returned a non-Chapter candidate."
                        )
                    if candidate.target_word_count != item.target_word_count:
                        raise BlueprintCandidateValidationError(
                            "Chapter candidate changed fixed word budget: "
                            f"expected={item.target_word_count}, "
                            f"actual={candidate.target_word_count}"
                        )
                    if state_issue := chapter_state_issue(candidate):
                        raise BlueprintCandidateValidationError(state_issue)
                    if len(candidate.scene_beats) < 2:
                        raise BlueprintCandidateValidationError(
                            "Chapter candidate requires at least two scene "
                            "beats."
                        )
                    if not self._chapter_scene_orders_valid(candidate):
                        raise BlueprintCandidateValidationError(
                            "Chapter candidate scene beat orders must start "
                            "at 1 and be contiguous."
                        )
                    duplicate_of = self._find_duplicate_chapter_candidate(
                        candidate,
                        iter(prior_for_item),
                    )
                    if duplicate_of is not None:
                        raise BlueprintCandidateValidationError(
                            "Chapter candidate duplicates the narrative shape "
                            f"of chapter {duplicate_of}."
                        )
                    reused_fields = self._chapter_reused_fields(
                        candidate,
                        iter(prior_for_item),
                    )
                    if reused_fields:
                        field, duplicate_of = next(iter(reused_fields.items()))
                        raise BlueprintCandidateValidationError(
                            "Chapter candidate reuses an identical "
                            f"{field} from chapter {duplicate_of}."
                        )
                    constraint_violations = self._chapter_constraint_violations(
                        claimed_run,
                        candidate,
                        compilation_revision=artifact.compilation_revision,
                        chapter_number=item.chapter_number,
                        prior_candidates=iter(prior_for_item),
                    )
                    if constraint_violations:
                        raise BlueprintCandidateValidationError(
                            "Chapter Plan candidate violates deterministic "
                            "planning constraints: "
                            + " | ".join(constraint_violations[:5])
                        )
                    candidate = candidate.model_copy(
                        update={
                            "metadata": {
                                **candidate.metadata,
                                "blueprint_story_stage": item.story_stage,
                                "blueprint_narrative_rhythm": item.rhythm,
                            }
                        }
                    )
                    result = result.model_copy(
                        update={
                            "candidate": candidate,
                            "metadata": {
                                **result.metadata,
                                "blueprint_run_id": run_id,
                                "blueprint_candidate_revision": (
                                    run.candidate_revision
                                ),
                                "blueprint_compilation_revision": (
                                    artifact.compilation_revision
                                ),
                                "blueprint_arc_candidate_revision": (
                                    item.arc_candidate_revision
                                ),
                                "blueprint_chapter_candidate_revision": (
                                    item.candidate_revision
                                ),
                            },
                        }
                    )
                    self.storage.complete_chapter_candidate(
                        novel_id,
                        run_id,
                        request.user_id,
                        operation_id=operation_id,
                        item=item,
                        result=result,
                    )
                    prior_candidates.append(candidate)
                except Exception as exc:
                    balance_stop = balance_stop or is_insufficient_balance_error(exc)
                    self.storage.fail_chapter_candidate(
                        novel_id,
                        run_id,
                        request.user_id,
                        operation_id=operation_id,
                        item=item,
                        error=str(exc),
                    )
            claimed_run = self.storage.finalize_chapter_candidate_batch(
                novel_id,
                run_id,
                request.user_id,
                operation_id=operation_id,
                compilation_revision=artifact.compilation_revision,
            )

        decorated = self._decorate(claimed_run)
        items = self.list_chapter_candidates(
            novel_id,
            run_id,
            request.user_id,
            compilation_revision=artifact.compilation_revision,
        )
        ready_count = sum(item.status == "ready" and not item.is_stale for item in items)
        failed_count = sum(item.status == "failed" and not item.is_stale for item in items)
        return BlueprintChapterBatchGenerateResult(
            provider_insufficient_balance=balance_stop,
            run=decorated,
            items=items,
            claimed_count=len(claimed),
            claimed_chapter_numbers=[item.chapter_number for item in claimed],
            ready_count=ready_count,
            failed_count=failed_count,
            remaining_count=max(
                artifact.compilation.chapter_count - ready_count,
                0,
            ),
            blocked_by_arc_count=max(
                artifact.compilation.arc_count - len(ready_arcs),
                0,
            ),
        )

    def validate_full_book_blueprint(
        self,
        novel_id: str,
        run_id: str,
        user_id: str,
    ) -> BlueprintFullBookValidationReport:
        return self._validate_full_book(novel_id, run_id, user_id)

    def preview_chapter_replacements(
        self,
        novel_id: str,
        run_id: str,
        user_id: str,
        *,
        compilation_revision: int,
        candidates: list[ChapterPlanCandidate],
    ) -> BlueprintFullBookValidationReport:
        """Run all book checks on an in-memory proposal. Never authorize acceptance."""
        changes = {candidate.chapter_number: candidate for candidate in candidates}
        if not candidates or len(changes) != len(candidates):
            raise BlueprintCandidateValidationError("Expected a nonempty set of unique chapters.")
        return self._validate_full_book(
            novel_id, run_id, user_id, replacements=changes, expected_compilation=compilation_revision,
        )

    def _validate_full_book(
        self,
        novel_id: str,
        run_id: str,
        user_id: str,
        *,
        replacements: dict[int, ChapterPlanCandidate] | None = None,
        expected_compilation: int | None = None,
    ) -> BlueprintFullBookValidationReport:
        run = self.get(novel_id, run_id, user_id)
        artifact = run.full_book_compilation_artifact
        if artifact is None:
            raise BlueprintRunConflictError(
                "Full-book validation requires a saved compilation."
            )
        compilation = artifact.compilation
        arc_items = self.list_arc_candidates(
            novel_id,
            run_id,
            user_id,
            compilation_revision=artifact.compilation_revision,
        )
        chapter_items = self.list_chapter_candidates(
            novel_id,
            run_id,
            user_id,
            compilation_revision=artifact.compilation_revision,
        )
        if replacements is not None:
            if expected_compilation != artifact.compilation_revision:
                raise BlueprintRunConflictError("Preview compilation revision changed.")
            chapter_items = list(chapter_items)
            pending = set(replacements)
            for index, item in enumerate(chapter_items):
                proposed = replacements.get(item.chapter_number)
                if proposed is None:
                    continue
                if (item.status != "ready" or item.result is None or item.chapter_number not in pending
                        or not isinstance(item.result.candidate, ChapterPlanCandidate)):
                    raise BlueprintRunConflictError("Preview requires unique ready chapter candidates.")
                pending.remove(item.chapter_number)
                # Generated proposals lack the compilation tags. Preserve only
                # those two tags, never the original acceptance or provenance.
                metadata = dict(proposed.metadata)
                for key in ("blueprint_story_stage", "blueprint_narrative_rhythm"):
                    metadata.setdefault(key, item.result.candidate.metadata.get(key))
                candidate = proposed.model_copy(update={"metadata": metadata})
                chapter_items[index] = item.model_copy(update={
                    "result": item.result.model_copy(update={"candidate": candidate}),
                })
            if pending:
                raise BlueprintCandidateValidationError("Preview chapter is outside the compilation.")
        issues: list[BlueprintFullBookValidationIssue] = []

        def issue(
            severity: str,
            code: str,
            path: str,
            detail: str,
        ) -> None:
            issues.append(
                BlueprintFullBookValidationIssue(
                    severity=severity,
                    code=code,
                    path=path,
                    detail=detail,
                )
                )

        story_bible_violations = self._story_bible_constraint_violations(
            run
        )
        for violation in story_bible_violations[:3]:
            issue(
                "error",
                "story_bible_planning_constraint_failed",
                "story_bible.rules",
                violation,
            )

        if run.is_stale:
            issue(
                "error",
                "run_sources_stale",
                "source_revisions",
                "Blueprint sources changed: "
                + ", ".join(run.stale_reasons),
            )
        if artifact.is_stale:
            issue(
                "error",
                "compilation_stale",
                "full_book_compilation_artifact",
                "Compilation is not bound to the current Candidate/source.",
            )
        if compilation.global_director is None:
            issue(
                "error",
                "global_director_missing",
                "compilation.global_director",
                "Global Story Director v1 is required.",
            )
        else:
            cutoff = (compilation.chapter_count * 9 + 9) // 10
            for index, window in enumerate(compilation.global_director.foreshadow_windows):
                if window.setup_chapter_end > cutoff:
                    issue(
                        "error",
                        "late_book_new_foreshadow_forbidden",
                        f"compilation.global_director.foreshadow_windows.{index}",
                        f"{window.foreshadow_id}: setup must end by chapter "
                        f"{cutoff} of {compilation.chapter_count}; "
                        "late-book payoff and reinforcement remain allowed.",
                    )
        if not compilation.within_tolerance:
            issue(
                "error",
                "word_budget_outside_tolerance",
                "compilation.word_count_delta",
                "Compiled word budget is outside configured tolerance.",
            )

        expected_arcs = {
            (item.volume_number, item.arc_number): item
            for item in compilation.arcs
        }
        ready_arcs: dict[tuple[int, int], BlueprintArcCandidateItem] = {}
        for item in arc_items:
            coordinate = (item.volume_number, item.arc_number)
            path = f"story_arcs.v{coordinate[0]}.a{coordinate[1]}"
            allocation = expected_arcs.get(coordinate)
            if allocation is None:
                issue(
                    "error",
                    "unexpected_arc_coordinate",
                    path,
                    "Arc candidate coordinate is not in compilation.",
                )
                continue
            if item.status != "ready" or item.result is None:
                issue(
                    "error",
                    "arc_candidate_not_ready",
                    path,
                    item.error or f"Arc candidate status is {item.status}.",
                )
                continue
            candidate = item.result.candidate
            if not isinstance(candidate, StoryArcCandidate):
                issue(
                    "error",
                    "arc_candidate_type_invalid",
                    path,
                    "Stored Planner result is not a Story Arc candidate.",
                )
                continue
            if item.is_stale:
                issue(
                    "error",
                    "arc_candidate_stale",
                    path,
                    "Arc candidate is stale against current compilation.",
                )
                continue
            if (
                candidate.target_chapter_start
                != allocation.target_chapter_start
                or candidate.target_chapter_end
                != allocation.target_chapter_end
            ):
                issue(
                    "error",
                    "arc_chapter_range_mismatch",
                    path,
                    "Arc candidate changed compilation chapter range.",
                )
                continue
            if (
                not candidate.opening_state.strip()
                or not candidate.closing_state.strip()
                or candidate.opening_state.strip()
                == candidate.closing_state.strip()
                or not candidate.turning_points
            ):
                issue(
                    "error",
                    "arc_state_change_missing",
                    path,
                    "Arc requires distinct states and a turning point.",
                )
                continue
            if item.result.persisted:
                issue(
                    "error",
                    "arc_authority_boundary_violated",
                    path,
                    "Arc candidate result must remain persisted=false.",
                )
                continue
            constraint_violations = self._arc_constraint_violations(
                run,
                candidate,
                neighbors=(
                    other.result.candidate for other in arc_items
                    if other.status == "ready" and not other.is_stale and other.result is not None
                ),
            )
            if constraint_violations:
                issue(
                    "error",
                    "arc_planning_constraint_failed",
                    path,
                    " | ".join(constraint_violations[:3]),
                )
                continue
            ready_arcs[coordinate] = item

        missing_arcs = sorted(set(expected_arcs) - set(ready_arcs))
        if missing_arcs:
            issue(
                "error",
                "arc_coordinate_coverage_incomplete",
                "story_arcs",
                f"Missing/non-ready Arc coordinates: {len(missing_arcs)}; "
                + ", ".join(
                    f"V{volume}/A{arc}"
                    for volume, arc in missing_arcs[:20]
                ),
            )

        expected_chapters = {
            item.chapter_number: item for item in compilation.chapters
        }
        ready_chapters: dict[int, BlueprintChapterCandidateItem] = {}
        for item in chapter_items:
            path = f"chapters.{item.chapter_number}"
            allocation = expected_chapters.get(item.chapter_number)
            if allocation is None:
                issue(
                    "error",
                    "unexpected_chapter_coordinate",
                    path,
                    "Chapter candidate number is not in compilation.",
                )
                continue
            if item.status != "ready" or item.result is None:
                issue(
                    "error",
                    "chapter_candidate_not_ready",
                    path,
                    item.error
                    or f"Chapter candidate status is {item.status}.",
                )
                continue
            candidate = item.result.candidate
            if not isinstance(candidate, ChapterPlanCandidate):
                issue(
                    "error",
                    "chapter_candidate_type_invalid",
                    path,
                    "Stored Planner result is not a Chapter candidate.",
                )
                continue
            coordinate = (
                allocation.volume_number,
                allocation.arc_number,
            )
            arc_item = ready_arcs.get(coordinate)
            expected_arc_id = self._candidate_arc_id(
                run_id,
                artifact.compilation_revision,
                coordinate[0],
                coordinate[1],
            )
            if item.is_stale or arc_item is None:
                issue(
                    "error",
                    "chapter_candidate_stale",
                    path,
                    "Chapter is stale or its Arc candidate is not ready.",
                )
                continue
            if (
                item.arc_candidate_revision
                != arc_item.candidate_revision
                or candidate.arc_id != expected_arc_id
                or item.candidate_arc_id != expected_arc_id
            ):
                issue(
                    "error",
                    "chapter_arc_binding_mismatch",
                    path,
                    "Chapter temporary Arc binding does not match Arc "
                    "candidate revision.",
                )
                continue
            if (
                candidate.target_word_count
                != allocation.target_word_count
                or item.target_word_count
                != allocation.target_word_count
            ):
                issue(
                    "error",
                    "chapter_word_budget_mismatch",
                    path,
                    "Chapter candidate changed fixed word budget.",
                )
                continue
            if (
                candidate.metadata.get("blueprint_story_stage")
                != allocation.story_stage
                or candidate.metadata.get("blueprint_narrative_rhythm")
                != allocation.rhythm
            ):
                issue(
                    "error",
                    "chapter_director_contract_mismatch",
                    path,
                    "Chapter stage/rhythm metadata changed.",
                )
                continue
            if chapter_state_issue(candidate) or len(candidate.scene_beats) < 2:
                issue(
                    "error",
                    "chapter_state_or_scene_gate_failed",
                    path,
                    "Chapter requires state change and at least two scenes.",
                )
                continue
            if not self._chapter_scene_orders_valid(candidate):
                issue(
                    "error",
                    "chapter_scene_order_gate_failed",
                    f"{path}.scene_beats",
                    "Chapter scene beat orders must start at 1 and be contiguous.",
                )
                continue
            if item.result.persisted:
                issue(
                    "error",
                    "chapter_authority_boundary_violated",
                    path,
                    "Chapter candidate result must remain persisted=false.",
                )
                continue
            constraint_violations = self._chapter_constraint_violations(
                run,
                candidate,
                compilation_revision=artifact.compilation_revision,
                chapter_number=item.chapter_number,
                prior_candidates=iter(
                    prior.result.candidate
                    for prior in ready_chapters.values()
                    if prior.result is not None
                    and isinstance(
                        prior.result.candidate,
                        ChapterPlanCandidate,
                    )
                ),
            )
            if constraint_violations:
                issue(
                    "error",
                    "chapter_planning_constraint_failed",
                    path,
                    " | ".join(constraint_violations[:3]),
                )
                continue
            duplicate_of = self._find_duplicate_chapter_candidate(
                candidate,
                (
                    prior.result.candidate
                    for prior in ready_chapters.values()
                    if prior.result is not None
                    and isinstance(prior.result.candidate, ChapterPlanCandidate)
                ),
            )
            if duplicate_of is not None:
                issue(
                    "error",
                    "chapter_candidate_duplicate_content",
                    path,
                    "Chapter candidate repeats the normalized narrative shape "
                    f"of chapter {duplicate_of}.",
                )
                continue
            reused_fields = self._chapter_reused_fields(
                candidate,
                (
                    prior.result.candidate
                    for prior in ready_chapters.values()
                    if prior.result is not None
                    and isinstance(prior.result.candidate, ChapterPlanCandidate)
                ),
            )
            for field, duplicate_of in reused_fields.items():
                issue_code = {
                    "title": "chapter_candidate_duplicate_title",
                    "opening_state": (
                        "chapter_candidate_duplicate_opening_state"
                    ),
                    "closing_state": (
                        "chapter_candidate_duplicate_closing_state"
                    ),
                }[field]
                issue(
                    "error",
                    issue_code,
                    f"{path}.{field}",
                    f"Chapter candidate reuses {field} from chapter "
                    f"{duplicate_of}.",
                )
            if reused_fields:
                continue
            ready_chapters[item.chapter_number] = item

        missing_chapters = sorted(
            set(expected_chapters) - set(ready_chapters)
        )
        if not missing_chapters and ready_chapters:
            director = compilation.global_director
            if director and director.character_arc_milestones:
                participants = self._character_scene_history(
                    run, (entry.result.candidate for entry in ready_chapters.values()),
                )
                for index, milestone in enumerate(director.character_arc_milestones):
                    start = milestone.resolution_chapter_start
                    end = milestone.resolution_chapter_end
                    appearances = participants.get(self._normalize(milestone.character_id))
                    if not appearances:
                        appearances = participants.get(self._normalize(milestone.character_name), [])
                    if any(start <= number <= end for number in appearances):
                        continue
                    earlier = [number for number in appearances if number < start]
                    prior = f"此前最近一次分场在第{earlier[-1]}章。" if earlier else "此前也没有分场。"
                    issue(
                        "warning", "character_resolution_scene_missing",
                        f"compilation.global_director.character_arc_milestones.{index}",
                        f"{milestone.character_name or milestone.character_id}在第{start}至{end}章的收束期"
                        f"没有分场角色记录。{prior}核对本人选择及后果的安排，不能仅凭提名认定收束。",
                    )
            for chronology_issue in validate_irreversible_event_chronology(
                item.result.candidate
                for item in ready_chapters.values()
                if item.result is not None
            ):
                issue(
                    "error",
                    chronology_issue["code"],
                    chronology_issue["path"],
                    chronology_issue["detail"],
                )
        if missing_chapters:
            issue(
                "error",
                "chapter_coordinate_coverage_incomplete",
                "chapters",
                f"Missing/non-ready chapters: {len(missing_chapters)}; "
                + ", ".join(
                    str(chapter) for chapter in missing_chapters[:20]
                ),
            )
        ready_word_count = sum(
            item.target_word_count for item in ready_chapters.values()
        )
        if (
            len(ready_chapters) == compilation.chapter_count
            and ready_word_count != compilation.compiled_word_count
        ):
            issue(
                "error",
                "ready_chapter_word_sum_mismatch",
                "chapters.target_word_count",
                "Ready Chapter word budgets do not sum to compilation.",
            )

        requires_unresolved_confirmation = bool(
            run.coverage and run.coverage.unresolved_count
        )
        if run.status == "ready" and (
            run.coverage is None or run.coverage.validator_version != self._COVERAGE_VALIDATOR_VERSION
        ):
            issue(
                "error",
                "author_requirement_coverage_outdated",
                "coverage",
                "Revalidate author requirements before accepting this full-book plan.",
            )
        if run.coverage and run.coverage.conflict_count:
            issue(
                "error",
                "author_requirement_conflict",
                "coverage",
                "Author requirement coverage contains conflicts.",
            )
        elif requires_unresolved_confirmation:
            issue(
                "warning",
                "author_requirement_unresolved",
                "coverage",
                "Unresolved author requirements require explicit confirmation.",
            )

        error_count = sum(item.severity == "error" for item in issues)
        warning_count = sum(item.severity == "warning" for item in issues)
        all_coordinates_ready = (
            len(ready_arcs) == compilation.arc_count
            and len(ready_chapters) == compilation.chapter_count
        )
        return BlueprintFullBookValidationReport(
            run_id=run_id,
            candidate_revision=run.candidate_revision,
            compilation_revision=artifact.compilation_revision,
            expected_arc_count=compilation.arc_count,
            ready_arc_count=len(ready_arcs),
            expected_chapter_count=compilation.chapter_count,
            ready_chapter_count=len(ready_chapters),
            compiled_word_count=compilation.compiled_word_count,
            ready_chapter_word_count=ready_word_count,
            error_count=error_count,
            warning_count=warning_count,
            all_coordinates_ready=all_coordinates_ready,
            acceptance_allowed=(
                replacements is None and all_coordinates_ready and error_count == 0
            ),
            requires_unresolved_confirmation=(
                requires_unresolved_confirmation
            ),
            issues=issues[:500],
        )

    @staticmethod
    def _compiled_instruction(
        run: BlueprintRun,
        *,
        target: str,
        include_rejected_seed: bool = True,
        fallback_chapter_word_count: int | None = None,
        require_explicit_midpoints: bool = False,
    ) -> str:
        brief = run.book_brief.model_dump(
            mode="json",
            exclude={
                "novel_id",
                "project_revision",
                "is_ready_for_outline",
                "blocking_fields",
                "advisory_fields",
                "updated_at",
            },
        )
        evidence_sensitive = is_evidence_sensitive_text(
            json.dumps(brief, ensure_ascii=False, separators=(",", ":"))
            + "\n"
            + run.request.instruction
        )
        task = (
            "生成完整 Story Bible 候选，覆盖世界、人物、地点、规则、"
            "主题与因果时间线。不要生成正文或 entity_id。"
            "有明确期限的后果须按生效先后列入时间线，区分选择时的预期与期限届满后的事实。"
            if target == "story_bible"
            else (
                "基于本 Blueprint Run 中尚未接受的 Story Bible candidate，"
                "生成完整 Novel Plan 候选，覆盖核心冲突、人物弧、分卷、"
                "主线节拍与结局方向。不要假装任何候选已经持久化。"
                "人物、地点、机构和世界规则只能使用冻结 Book Brief "
                "或 Story Bible candidate 确认区明确建立的内容；Story Bible 的"
                " optional_proposals 均未获作者批准，绝不可写入 Novel Plan 正史。"
                "Novel Plan 的 character_arcs 只能引用 Story Bible characters "
                "中的 canonical_name，不得另造角色。人物或组织的动机与责任归属"
                "只有在来源明确建立时才能写成事实。作者设计中的隐藏事实不等于"
                "人物已经知道，人物认知的变化须有剧情来源。事件先后、能力使用次数"
                "与代价必须前后一致；终局方案须承接已建立的规则和前序铺垫。"
                "若有明确期限，必须区分当下的决定、尚未到期的预期和到期后的实际结果。"
                "逐卷的 start_state、end_state 与主线节拍都要核对这一时间差。"
                "时间线指定某日的动作，不能为了分章移到前一天或次日。可分配同日不同的时段给相邻章节。"
                "先按总章数和各卷目标字数划分连续的章节范围，再安排主线节拍。"
                "多卷时 major_events 按先后逐字引用本卷 main_plot 的节拍标题。"
                "检查每个 target_chapter 都落在所属卷内，卷末不能提前执行下一卷事件，"
                "下一卷卷初不得退回到前卷最后一个节拍之前。"
            )
        )
        if target == "novel_plan" and require_explicit_midpoints:
            task += (
                "每位人物的 character_arcs[].midpoint_shift 只写一次转折，以“第N章：”开头，"
                "N 换成实际发生的全书阿拉伯数字章号。逐人核对 main_plot 的 target_chapter，"
                "不必集中在全书中间。其他转折放在 key_turning_points，勿合写多个章号或区间。"
            )
        if target in {"story_bible", "novel_plan"}:
            author_requirements = []
            for source, field in (
                ("constraint", "constraints"),
                ("additional_requirement", "additional_requirements"),
            ):
                for value in brief.get(field, []):
                    author_requirements.append({
                        "requirement_id": f"REQ-{len(author_requirements) + 1:03d}",
                        "source": source,
                        "text": value,
                    })
            if author_requirements:
                task += (
                    " 作者要求落实核对：下面每条 Brief 原文都必须在本候选的相关字段中以连续原文出现，"
                    "保留否定、必须、至少等极性词；在同一字段或相邻字段用具体人物选择、规则边界、"
                    "证据推进或场景结果落实要求。不得只堆成清单或放进无关字段。原文锚点只供覆盖审计定位，"
                    "不能代替后续逐章质量核查。Story Bible 将人物要求落到人物目标/关系与因果时间线，"
                    "规则要求落到 rules；Novel Plan 将逐章推进和场景差异落到 main_plot、character_arcs 与分卷计划。"
                    "Brief 原文要求："
                    + json.dumps(author_requirements, ensure_ascii=False, separators=(",", ":"))
                )
        if (
            target == "novel_plan"
            and FullBookBlueprintCompiler.has_per_chapter_progression_requirement(
                run.book_brief
            )
        ):
            chapter_count = run.book_brief.estimated_chapter_count
            if type(chapter_count) is int and chapter_count > 0:
                task += (
                    f" 逐章推进是硬性要求：全书预计{chapter_count}章，main_plot 必须为第1章至第{chapter_count}章"
                    "各安排至少一个不同的有效节拍，target_chapter 不得漏章，且顺序须与剧情先后相符。"
                    "每章至少一个节拍必须在 metadata.chapter_progression 中给出结构化状态变化，"
                    "对象键为 kind、subject、before、after、cause；kind 只能是 evidence、relationship 或 action，"
                    "其余值均为非空字符串，before 与 after 必须不同。summary 或 purpose 必须逐字包含这四项的内容，"
                    "并说明本章发生的选择、证据或行动及其后果。允许一章有多个节拍，但不能仅在 metadata、"
                    "卷计划或通用说明里写逐章要求，也不能用重复空泛节拍填补章号。"
                    "为保证文本绑定，把每个节拍的 purpose 按以下短句填写，并将四个占位符替换为本章真实值；"
                    "subject、before、after、cause 必须与 metadata 中对应值逐字一致："
                    '"状态变化：<<subject>>；之前：<<before>>；之后：<<after>>；原因：<<cause>>。" '
                    "summary 保持自然、具体的剧情描述。每章节拍的完整对象形状如下："
                    '{"target_chapter":1,"summary":"人物通过具体行动推动本章事件。",'
                    '"purpose":"状态变化：<<subject>>；之前：<<before>>；之后：<<after>>；原因：<<cause>>。",'
                    '"metadata":{"chapter_progression":{"kind":"action","subject":"<<subject>>",'
                    '"before":"<<before>>","after":"<<after>>","cause":"<<cause>>"}}}。'
                    "尖括号里的文字是占位符，必须全部替换，不能照抄。kind 按本章实际变化选择，"
                    "summary 或 purpose 中的四项文字必须与 metadata 完全一致。"
                )
            else:
                task += (
                    " 逐章推进是硬性要求，但冻结 Brief 缺少有效 estimated_chapter_count；"
                    "不得猜测章数或以元数据原句代替逐章计划，候选须保持未解决。"
                )
        if target == "story_bible" and evidence_sensitive:
            task += (
                " 对于明确要求物证公平推理的 Book Brief，必须把"
                "非侵入式规则写入 rules，并禁止让当前人物触摸、按压、"
                "敲击、移动、拆解、擦拭、取样、激活、操纵或改变既有"
                "物证；历史记录中的既有事件只能作为被观察、扫描、"
                "测量、比对或引用的对象。公平推理不授权从现有物证推导"
                "未写明的录音装置、隐藏结构、声纹/频率共振或自动显影/"
                "发声/震动等新能力；录音或信件若在 Brief 中出现，只能按"
                "已存在材料使用，不得推定其藏在别的物证内。可选提案不得"
                "写入 world、rules、timeline 或人物既定经历，除非 Brief 明确要求。"
                "Story Bible 是作者设计层，可以在人物 secret 和时间线 hidden_truth "
                "中设计隐藏责任人及其动机；这不等于主角、公众或叙述者已掌握证据。"
                "公开知识和人物 initial_state 只能包含 Brief 已建立的事实。"
                "先设计能解释 Brief 所需结局的完整因果链，再安排发现与误读；"
                "不能只把‘发现线索、开始调查’重复成完整时间线。"
                "Story Bible 必须把 Brief premise、pov_strategy、ending_constraint "
                "和 additional_requirements 中明确点名且承担叙事作用的人物写入"
                "characters 正史字段，不得只放进 optional_proposals；这些字段中"
                "明示的物证、记录和事件也必须进入因果设计。timeline 应从 Brief "
                "已建立的起点推进到 ending_constraint 所要求的结果，至少覆盖其"
                "明确列出的核心对象及因果联系；不能只输出开篇发现或把结局要求"
                "改成未经证实的提案。"
                "不要把失踪擅自改成死亡、遗愿或遗物，也不要把待批准提案的内容"
                "同时写进正式地点、历史或人物既定经历。"
            )
        elif target == "novel_plan" and evidence_sensitive:
            task += (
                " 物证载体和调查机制只能使用冻结 Book Brief 或 Story Bible candidate "
                "确认区明确建立的内容。物证被调换不自动证明谁调换、为何调换；"
                "尚无证据的指控应保持为待查问题。"
                " 对物证只能按冻结 Book Brief 的限制进行非侵入式调查；"
                "已有证据的历史变化只能作为待核查记录或已建立的事实，"
                "不得安排当前人物触摸、敲击、移动、取样、激活或改写物证。"
                "不得从已出现的物证推导出 Brief 或确认 Story Bible 未建立的"
                "新载体、装置或自动机制；Brief 允许录音或信件作为材料，"
                "不等于授权在其他物品内新增录音装置。"
                "Brief 未指认责任人时，不得把人物或组织的罪责、动机或参与行为写成"
                "既定事实；将其保留为待查问题，并由后续已经出现的证据逐步支持。"
            )
        if target in {"story_bible", "novel_plan"} and evidence_sensitive:
            task += (
                "证物 grounding 门禁会拒绝 Brief 未建立的新载体、设备、机制、"
                "记录及其推论。不得从线索名称、类型惯例、人物称谓或相邻事件"
                "推导这类新设定；来源不明确时省略整个概念与依赖它的因果结论。"
            )
        text = (
            f"{task}\n冻结 Book Brief："
            + json.dumps(
                brief,
                ensure_ascii=False,
                separators=(",", ":"),
            )
        )
        if target == "novel_plan" and run.story_bible_result is not None:
            text += (
                "\nStory Bible 事件顺序与状态约束。逐项核对 main_plot、character_arcs 和分卷中的"
                "选择、获益者、受损者及其后果，不能把事件中的双方合并或互换："
                + json.dumps(BlueprintRunService._timeline_contract(run), ensure_ascii=False, separators=(",", ":"))
            )
        author = "\n作者补充指令：" + run.request.instruction.strip() if run.request.instruction.strip() else ""
        required = text
        if len(required) + len(author) > 16000:
            raise BlueprintCandidateValidationError(
                "The complete Brief, timeline and author instructions exceed the 16000-character limit."
            )
        stage_failures = [
            event.payload for event in run.events
            if event.event_type == "blueprint_stage_failed"
            and event.payload.get("stage") == target
            and str(event.payload.get("error") or "").strip()
        ]
        stage_errors = [
            BlueprintRunService._instruction_safe_stage_error(
                BlueprintRunService._retry_stage_error(failure, run.book_brief), brief=brief,
            )
            for failure in stage_failures
        ]
        if run.error and not any(event["error"] == run.error for event in stage_failures):
            stage_errors.append(
                BlueprintRunService._instruction_safe_stage_error(
                    str(run.error).strip(), brief=brief,
                )
            )
        stage_errors = list(dict.fromkeys(stage_errors))
        if target in {"story_bible", "novel_plan"} and stage_errors:
            text += (
                "\n此前候选未通过校验或审读。逐项阅读下面每次失败"
                "及原因；本次必须避开累计列出的全部问题，即使某一条未出现在"
                "最近一次错误中也不能重新引入。不要解释错误或复述触发错误的句子：\n"
                + "\n".join(stage_errors)[-3600:]
            )
            if target == "story_bible" and any(
                "candidate violates Brief grounding" in error
                for error in stage_errors
            ):
                text += (
                    "\nBrief grounding 修复要求：错误中的字段路径指出了上次"
                    "正史候选里出现禁项的位置。请从这些位置删除整个未授权概念，"
                    "而非只改名称或把它移入 secret/hidden_truth；需要该信息才能"
                    "成立的实体、地点或时间线条目可以省略。若仅作为创作提案有价值，"
                    "只能放在 optional_proposals，且不得在任何正史字段重复。"
                    "返回前逐项自查错误列出的字段路径和所有禁项。"
                )
            if target == "story_bible" and any(
                "timeline participant is not listed in characters" in error
                for error in stage_errors
            ):
                text += (
                    "\nStory Bible 参与者修复要求：timeline[].participants 是人物"
                    "canonical_name 引用数组，只能填写 characters[].canonical_name "
                    "中的逐字姓名。职业、群体、机构、地点和泛称都不得放入该数组；"
                    "如需表达群体活动，将其写在 event/cause/consequence 叙述中，"
                    "或者省略 participants 中的群体项。"
                )
            if target == "story_bible" and any(
                marker in error
                for error in stage_errors
                for marker in (
                    "omits explicit Brief character",
                    "omits ending anchor from causal timeline",
                    "causal timeline must include at least",
                )
            ):
                text += (
                    "\nStory Bible 完整度修复要求：Brief 明示的人物必须以逐字"
                    "canonical_name 出现在 characters；结局约束中列出的证物与记录"
                    "必须进入 timeline 的因果事件，不能只写在 world.history、premise、"
                    "optional_proposals 或背景说明中。时间线要覆盖从开篇发现到结局"
                    "所需因果链的多个不同事件；不得为了满足数量增加 Brief 未授权的"
                    "载体、机制、角色或历史事实。"
                )
            if target == "story_bible" and any(
                re.search(
                    r"characters\[\d+\]\.strengths(?:\[\d+\])?",
                    error,
                )
                for error in stage_errors
            ):
                text += (
                    "\n人物能力字段修复要求：strengths 只能填写冻结 Brief 明确"
                    "支持的人物技能或一般认知/人际优势；不得仅凭职业推导设备、"
                    "证据载体或调查机制方面的能力。来源没有支持时删除该项或留空，"
                    "不要把它迁移到角色的其他字段，也不要用近义表达重新引入。"
                )
            if target == "story_bible" and any(
                "failed semantic grounding review" in error or "author-layer identity conflict" in error
                for error in stage_errors
            ):
                author_layer_resolution = requires_author_layer_resolution(
                    brief,
                    run.request.instruction,
                )
                if author_layer_resolution:
                    topics = author_answer_topics(brief, run.request.instruction)
                    text += (
                        "\n语义来源复核修复要求：本 Brief 明确委托作者先决定谜底，"
                        "所需答案事实本身已获授权，不能因为它们没有出现在 Brief 中"
                        "就删除、留白或移入 optional_proposals。按冻结 Brief 与作者指令，"
                        "补全路径所指的不完整答案；把相关完整答案集中在一个"
                        "timeline[].hidden_truth 字段内，以短标签逐项列出人物姓名与关系、"
                        "具体行动、动机与因果。作者层答案不等于"
                        "角色已知或已有公开证据。只删除与受委托问题无关且确实无来源的"
                        "旁支事实；不得增加额外证据或隐藏机制。一次 hidden_truth 字段完整给出答案后，"
                        "无需在人物 secret 重复动机；不得写‘缘由之后揭晓’或‘只在作者层落定’。"
                    )
                    if "nickname" in topics:
                        text += (
                            "写明误叫依据。涉及记忆时写清记忆听者、原话及说话人/受话人，"
                            "逐字区分 canonical speaker、addressee 和小名指向者。"
                            "不让指向者对旁人用自己的小名自称。涉及演出时，明确说明台上把该小名叫给了哪个错误人物。"
                            "按时间分开写听者当年在何处亲耳听见谁对谁说了什么、这次谁误叫了谁、"
                            "听者从哪个具体动作或称呼认出被叫的人。不能把‘叫错了人’本身当作判断依据。"
                        )
                    if "painting" in topics:
                        text += (
                            "涉及合画时写清每位具名画者和所画部分。若要求解释单署名，写清"
                            "单署名决定者、具体理由及被保护/牺牲的利益。说明当时若共同署名，"
                            "谁会因何改变哪一项决定，进而让谁失去什么。只列收入或声誉不足以说明因果。对一般技能与单幅作品的"
                            "具体分工，除非 Brief 明确要求相同分工，不得推断二者矛盾。"
                            "将画作完成时间安排在人物明确的绘画经历范围内，不得仅凭从业年数推断完成日期。"
                        )
                else:
                    text += (
                        "\n语义来源复核修复要求：失败路径中的重大主张未能由冻结 Brief "
                        "的精确来源支持。删除或重构这些主张及其依赖因果，不得只换说法、"
                        "移到 secret/hidden_truth 或转入其他正史字段；若是可选创作方向，"
                        "只留在需要作者批准的 optional_proposals。来源不足时不要补造证据。"
                    )
            if target == "novel_plan" and any(
                "candidate violates Brief grounding" in error
                for error in stage_errors
            ):
                text += (
                    "\nNovel Plan grounding 修复要求：失败路径指出了正史字段中"
                    "出现的未授权证物载体或机制。删除整个未授权对象及依赖它的"
                    "推论，不得仅改名、换同义词或转写成 hidden truth；也不得从"
                    "Story Bible optional_proposals、人物称谓或一般类型惯例补出来源。"
                    "只保留冻结 Brief 与 Story Bible 已确认区明确建立的对象和行为；"
                    "如果某个节拍无法在这些来源内成立，就重新设计该节拍，而不是"
                    "用新设备、新记录或新人物填补。"
                )
        repair_context = (
            BlueprintRunService._failed_candidate_repair_context(run, target=target)
            if include_rejected_seed else ""
        )
        if len(text) + len(author) > 16000:
            text = required
        # Reserve compiler boundaries before optional rejected seeds and cast detail.
        if target == "novel_plan":
            allocation = FullBookBlueprintCompiler.volume_guidance(
                run, fallback_chapter_word_count=fallback_chapter_word_count,
            )
            if len(text) + len(allocation) + len(author) <= 16000:
                text += allocation
        if repair_context and len(text) + len(repair_context) + len(author) <= 16000:
            text += repair_context
        if target == "novel_plan":
            for sources in BlueprintRunService._story_sources(run, outline=True):
                details = "\nStory Bible 人物、事件与地点：" + json.dumps(
                    sources, ensure_ascii=False, separators=(",", ":"),
                )
                if len(text) + len(details) + len(author) <= 16000:
                    text += details
                    break
            if run.story_bible_result and (focus := fixed_viewpoint(run.book_brief, run.story_bible_result.candidate)):
                guidance = (
                    f"\n全书限知视角跟随{focus[0]}。逐个节拍区分事件参与者和视角人物。"
                    "对视角人物未亲历的关键事件，安排其看到后果、听取转述或核实的时点和来源。"
                    "不要让读者直接旁观场外事件，也不要把作者层答案提前交给人物。"
                )
                if len(text) + len(guidance) + len(author) <= 16000:
                    text += guidance
        return text + author

    @classmethod
    def _retry_stage_error(cls, failure: dict[str, Any], book_brief: Any) -> str:
        """Recover cited feedback when storage clipped the diagnostic, never the audit."""
        error = str(failure.get("error") or "").strip()
        marker = "Story Bible candidate failed semantic grounding review:"
        if failure.get("stage") != "story_bible" or not error.startswith(marker):
            return error
        try:
            json.loads(error[len(marker):])
            return error
        except ValueError:
            pass
        candidate = failure.get("rejected_candidate")
        attempts = failure.get("grounding_review_attempts")
        if not isinstance(candidate, dict) or not isinstance(attempts, list):
            return error
        brief = book_brief.model_dump(mode="json")
        candidate_hash = cls._stable_json_digest(candidate)
        brief_hash = cls._stable_json_digest(brief)
        verified = [
            item for item in attempts
            if isinstance(item, dict) and isinstance(item.get("content"), str)
            and item.get("candidate_sha256") == candidate_hash
            and item.get("brief_sha256") == brief_hash
            and item.get("output_sha256") == hashlib.sha256(item["content"].encode()).hexdigest()
        ]
        findings = StoryBibleGroundingReviewService.cited_findings(
            verified, brief=brief, candidate=candidate, include_advisory=True,
        )
        if not findings:
            return error
        return marker + json.dumps({
            "findings": [item.model_dump(include={"candidate_path", "brief_path", "brief_excerpt"})
                         for item in findings[:8]],
        }, ensure_ascii=False, separators=(",", ":"))

    @classmethod
    def _failed_candidate_repair_context(
        cls,
        run: BlueprintRun,
        *,
        target: str,
    ) -> str:
        """Build bounded, field-scoped feedback from append-only failures."""

        failures = [
            event
            for event in run.events
            if event.event_type == "blueprint_stage_failed"
            and event.payload.get("stage") == target
            and isinstance(event.payload.get("rejected_candidate"), dict)
        ][-3:]
        if not failures:
            return ""
        candidate = deepcopy(failures[-1].payload["rejected_candidate"])
        paths: list[str] = []
        for event in failures:
            error = cls._retry_stage_error(event.payload, run.book_brief)
            review_marker = "Story Bible candidate failed semantic grounding review:"
            if review_marker in error:
                try:
                    payload = json.loads(error.split(review_marker, 1)[1].strip())
                except (TypeError, ValueError):
                    payload = {}
                if isinstance(payload, dict):
                    findings = payload.get("findings") or []
                    if isinstance(findings, list):
                        paths.extend(
                            str(item.get("candidate_path") or "").strip()
                            for item in findings
                            if isinstance(item, dict)
                            and str(item.get("candidate_path") or "").strip()
                        )
            for match in re.finditer(
                r"candidate introduces Brief-ungrounded evidence term: "
                r".+? at (.+?)(?= \| candidate introduces|$)",
                error,
            ):
                paths.extend(
                    path.strip()
                    for path in match.group(1).split(",")
                    if path.strip()
                )
            paths.extend(
                match.group(1)
                for match in re.finditer(
                    r"((?:[A-Za-z_]\w*)(?:\[\d+\])?"
                    r"(?:\.[A-Za-z_]\w*(?:\[\d+\])?)*)=",
                    error,
                )
            )
        paths = list(dict.fromkeys(paths))[:8]
        sanitized_paths = [
            path
            for path in paths
            if cls._blank_candidate_path(candidate, path)
        ]
        if not sanitized_paths:
            return ""
        seed = json.dumps(
            candidate,
            ensure_ascii=False,
            separators=(",", ":"),
        )
        if len(seed) > 9000:
            seed = ""
        delegated = target == "story_bible" and requires_author_layer_resolution(
            run.book_brief.model_dump(mode="json"), run.request.instruction,
        )
        seed_instruction = (
            "上次候选仅供参考。按冻结 Brief 和已授权的委托重建清空字段，"
            "必须完整回答委托的问题，同步修正相互依赖的人物、原话和因果。"
            "不相关且缺乏来源的内容仍须省略。\n已清空字段："
            if delegated else
            "上一份结构候选中其余字段可作为保留种子；以下位置已从种子中置空，"
            "请只按冻结来源重建这些字段。若没有来源支持就继续留空/省略；不要"
            "从空字段之外的新设定填补，不要恢复已移除内容。\n"
            "已清空字段："
        ) + ", ".join(sanitized_paths)
        if seed:
            seed_instruction += (
                "\n上次未通过的候选种子（非正史、非来源证据；失败字段已清空）："
                + seed
            )
        return (
            "\n定向字段修复（只依据来源，不把先前失败候选当作证据）："
            + seed_instruction
        )

    @classmethod
    def _blank_candidate_path(cls, candidate: Any, path: str) -> bool:
        """Blank one failed leaf in a mutable rejected-candidate copy."""

        matches = list(
            re.finditer(r"([A-Za-z_]\w*)(?:\[(\d+)\])?", path)
        )
        normalized = re.sub(r"\.(?=[A-Za-z_])", "", path)
        if not matches or "".join(
            match.group(0) for match in matches
        ) != normalized:
            return False
        value = candidate
        for match in matches[:-1]:
            key = match.group(1)
            if not isinstance(value, dict) or key not in value:
                return False
            value = value[key]
            index = match.group(2)
            if index is not None:
                if not isinstance(value, list) or int(index) >= len(value):
                    return False
                value = value[int(index)]
        final = matches[-1]
        key = final.group(1)
        if not isinstance(value, dict) or key not in value:
            return False
        child = value[key]
        index = final.group(2)
        if index is None:
            value[key] = [] if isinstance(child, list) else ""
            return True
        if not isinstance(child, list) or int(index) >= len(child):
            return False
        child[int(index)] = ""
        return True

    @staticmethod
    def _instruction_safe_stage_error(error: str, *, brief: dict[str, Any] | None = None) -> str:
        """Avoid echoing ungrounded evidence terms back into model prompts."""

        review_marker = "Story Bible candidate failed semantic grounding review:"
        if review_marker in error:
            try:
                payload = json.loads(error.split(review_marker, 1)[1].strip())
            except (TypeError, ValueError):
                payload = {}
            paths = []
            findings = payload.get("findings") if isinstance(payload, dict) else None
            for item in findings[:8] if isinstance(findings, list) else []:
                if not isinstance(item, dict):
                    continue
                path = str(item.get("candidate_path") or "").strip()
                if not re.fullmatch(r"[A-Za-z_]\w*(?:\[\d+\])?(?:\.[A-Za-z_]\w*(?:\[\d+\])?)*", path):
                    continue
                # A rejected field can be evidence of an omission elsewhere.
                # Re-check the source before repeating it, never the reviewer's
                # proposed facts, free text or the rejected candidate excerpt.
                key, quote = item.get("brief_path"), item.get("brief_excerpt")
                if brief and isinstance(key, str) and isinstance(quote, str) and quote.strip():
                    try:
                        source = StoryBibleGroundingReviewService._resolve_path(brief, key, root="brief")
                    except ValueError:
                        source = None
                    if isinstance(source, str) and quote in source:
                        path += f"（逐项核对原要求「{quote}」，补齐遗漏并同步相关字段）"
                if path not in paths:
                    paths.append(path)
            suffix = ", ".join(paths) if paths else "source review"
            return (
                "Story Bible candidate failed semantic grounding review at: "
                + suffix
            )

        pattern = re.compile(
            r"candidate introduces Brief-ungrounded evidence term: "
            r"(.+?) at ([^|]+?)(?= \| candidate introduces|$)"
        )

        def redact(match: re.Match[str]) -> str:
            paths = match.group(2).strip()
            return "candidate introduces a Brief-ungrounded concept at " + paths

        return pattern.sub(redact, error)

    @staticmethod
    def _normalize(value: str) -> str:
        return "".join(
            unicodedata.normalize("NFKC", value).casefold().split()
        )

    @classmethod
    def _semantic_text(cls, value: str) -> str:
        return "".join(
            character
            for character in cls._normalize(value)
            if not unicodedata.category(character).startswith(("P", "Z"))
        )

    @classmethod
    def _coverage_excerpt(cls, text: str, position: int) -> str:
        """Keep the matched passage visible when the evidence occurs late in a field."""
        excerpt = " ".join(text.split())
        if len(excerpt) <= 240:
            return excerpt
        # Position is in the normalized string without punctuation. Locate it
        # in the original so a later denial does not cite an unrelated opening.
        low, high = 0, len(excerpt)
        while low < high:
            middle = (low + high) // 2
            if len(cls._semantic_text(excerpt[:middle + 1])) <= position:
                low = middle + 1
            else:
                high = middle
        start = min(max(0, low - 80), len(excerpt) - 240)
        return excerpt[start : start + 240]

    @classmethod
    def _quoted_credit_labels(cls, text: str) -> dict[int, str]:
        """Index quoted credits before normalization loses their boundaries."""
        labels = {}
        for match in re.finditer(r'“\w{2,40}”|「\w{2,40}」|『\w{2,40}』|"\w{2,40}"', text):
            left = text[max(0, match.start() - 10):match.start()].rstrip()
            right = text[match.end():match.end() + 10].lstrip()
            if (re.search(r"(?:署名?|落款)(?:为|写|写作|是)?$", left)
                    or re.match(r"(?:的|多人)?(?:落款|署名)", right)):
                labels[len(cls._semantic_text(text[:match.start()]))] = cls._semantic_text(match[0])
        return labels

    @classmethod
    def _coverage_clauses(cls, text: str, people: tuple[str, ...]) -> Iterator[tuple[int, str]]:
        """Preserve sentence boundaries and completed exclusions before stripping punctuation."""
        offset = 0
        parts = []
        for chunk in re.split(r"([,，。；;！？!?\n])", text):
            if chunk in (",", "，"):
                # "排除…的某人，画作的来历也已查明" ends the exclusion
                # at the named person. Keep ordinary lists in a single scope.
                tail = "".join(parts).rsplit("排除", 1)
                if len(tail) != 2 or not tail[1].endswith(people):
                    continue
            elif chunk not in ("。", "；", ";", "！", "？", "!", "?", "\n"):
                parts.append(cls._semantic_text(chunk))
                continue
            if parts:
                value = "".join(parts)
                yield offset, value
                offset += len(value)
                parts = []
        if parts:
            yield offset, "".join(parts)

    @classmethod
    def _chapter_progression_evidence(
        cls,
        run: BlueprintRun,
        chapter_count: int | None,
    ) -> tuple[list[dict[str, str]] | None, str]:
        """Bind an every-chapter Brief requirement to explicit plan state changes."""

        if type(chapter_count) is not int or chapter_count < 1:
            return None, "Frozen Brief has no positive estimated_chapter_count."
        if run.novel_plan_result is None:
            return None, "Novel Plan candidate is missing."

        covered: dict[int, dict[str, str]] = {}
        transitions: set[tuple[str, ...]] = set()
        summaries: set[str] = set()
        allowed_kinds = {"evidence", "relationship", "action"}
        beats = sorted(
            run.novel_plan_result.candidate.main_plot,
            key=lambda item: (item.order, item.beat_id),
        )
        if len({beat.order for beat in beats}) != len(beats):
            return None, "main_plot beat order values must be unique."
        prior_chapter = 0
        for beat in beats:
            chapter_number = beat.target_chapter
            if type(chapter_number) is not int or not 1 <= chapter_number <= chapter_count:
                return None, "Every main_plot beat must have a target_chapter within the estimated range."
            if chapter_number < prior_chapter:
                return None, "main_plot target_chapter values must follow plot order."
            prior_chapter = chapter_number
        for index, beat in enumerate(beats):
            chapter_number = beat.target_chapter
            if chapter_number in covered:
                continue
            metadata = beat.metadata if isinstance(beat.metadata, dict) else {}
            progression = metadata.get("chapter_progression")
            if not isinstance(progression, dict):
                continue
            kind = progression.get("kind")
            values = {
                key: progression.get(key)
                for key in ("subject", "before", "after", "cause")
            }
            if (
                not isinstance(kind, str)
                or kind not in allowed_kinds
                or not all(isinstance(value, str) and value.strip() for value in values.values())
                or cls._semantic_text(values["before"])
                == cls._semantic_text(values["after"])
            ):
                continue
            summary = " ".join(part.strip() for part in (beat.summary, beat.purpose) if part.strip())
            summary_compact = cls._semantic_text(summary)
            if not summary_compact or any(
                cls._semantic_text(value) not in summary_compact
                for value in values.values()
            ):
                continue
            transition = (
                str(kind),
                *(cls._semantic_text(value) for value in values.values()),
            )
            if transition in transitions or summary_compact in summaries:
                continue
            transitions.add(transition)
            summaries.add(summary_compact)
            excerpt = (
                f"第{chapter_number}章：{summary}；{kind} 状态变化："
                f"{values['subject']}，由「{values['before']}」变为「{values['after']}」；"
                f"原因：{values['cause']}"
            )
            covered[chapter_number] = {
                "path": f"novel_plan.main_plot[{index}].metadata.chapter_progression",
                "excerpt": excerpt,
            }

        missing = [number for number in range(1, chapter_count + 1) if number not in covered]
        if missing:
            preview = ", ".join(str(number) for number in missing[:12])
            suffix = "…" if len(missing) > 12 else ""
            return None, (
                f"No valid, text-bound evidence/relationship/action progression for chapter(s): "
                f"{preview}{suffix}."
            )
        return [covered[number] for number in range(1, chapter_count + 1)], ""

    @classmethod
    def _requirement_semantics(
        cls, requirement: str, *, parse_inline: bool = True,
    ) -> tuple[str, str]:
        compact = cls._semantic_text(requirement)
        intent = "preference"
        subject = compact
        for prefix in cls._FORBID_PREFIXES:
            if compact.startswith(prefix) and len(compact) > len(prefix):
                intent = "forbid"
                subject = compact[len(prefix) :]
                break
        else:
            for prefix in cls._REQUIRE_PREFIXES:
                if compact.startswith(prefix) and len(compact) > len(prefix):
                    intent = "require"
                    subject = compact[len(prefix) :]
                    break
            else:
                inline_forbid = [
                    (compact.find(marker), marker)
                    for marker in (cls._INLINE_FORBID_MARKERS if parse_inline else ())
                    if compact.find(marker) > 0
                    and compact.find(marker) + len(marker) < len(compact)
                    and not (
                        marker == "不得"
                        and compact[compact.find(marker) + len(marker) :].startswith("不")
                    )
                    and not (
                        marker == "不可"
                        and compact[compact.find(marker) + len(marker) :].startswith("逆")
                    )
                ]
                if inline_forbid:
                    position, marker = min(
                        inline_forbid,
                        key=lambda item: (item[0], -len(item[1])),
                    )
                    intent = "forbid"
                    subject = compact[position + len(marker) :]
                else:
                    inline_require = [
                        (compact.find(marker), marker)
                        for marker in (cls._INLINE_REQUIRE_MARKERS if parse_inline else ())
                        if compact.find(marker) > 0
                        and compact.find(marker) + len(marker) < len(compact)
                    ]
                    if inline_require:
                        position, marker = min(
                            inline_require,
                            key=lambda item: (item[0], -len(item[1])),
                        )
                        intent = "require"
                        subject = compact[position + len(marker) :]
        changed = True
        while changed and subject:
            changed = False
            for connector in cls._INTENT_CONNECTORS:
                if subject.startswith(connector) and len(subject) > len(
                    connector
                ):
                    subject = subject[len(connector) :]
                    changed = True
                    break
        return intent, subject

    @classmethod
    def _has_inline_requirement_intent(cls, requirement: str) -> bool:
        compact = cls._semantic_text(requirement)
        if any(compact.startswith(prefix) for prefix in (
            *cls._FORBID_PREFIXES,
            *cls._REQUIRE_PREFIXES,
        )):
            return False
        for marker in cls._INLINE_FORBID_MARKERS:
            position = compact.find(marker)
            if position <= 0 or position + len(marker) >= len(compact):
                continue
            suffix = compact[position + len(marker) :]
            if marker == "不得" and suffix.startswith("不"):
                continue
            if marker == "不可" and suffix.startswith("逆"):
                continue
            return True
        return any(
            compact.find(marker) > 0
            and compact.find(marker) + len(marker) < len(compact)
            for marker in cls._INLINE_REQUIRE_MARKERS
        )

    @classmethod
    def _string_paths(
        cls,
        value: Any,
        path: str,
    ) -> Iterator[tuple[str, str]]:
        if hasattr(value, "model_dump"):
            value = value.model_dump(mode="json")
        if isinstance(value, str):
            if value.strip():
                yield path, value
            return
        if isinstance(value, list):
            for index, item in enumerate(value):
                yield from cls._string_paths(
                    item,
                    f"{path}[{index}]",
                )
            return
        if isinstance(value, dict):
            for key, item in value.items():
                if str(key) == "metadata":
                    continue
                yield from cls._string_paths(
                    item,
                    f"{path}.{key}" if path else str(key),
                )

    @staticmethod
    def _stable_json_digest(value: Any) -> str:
        encoded = json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    @classmethod
    def _validated_author_layer_coverage(
        cls,
        run: BlueprintRun,
    ) -> dict[str, tuple[str, str]]:
        """Accept only exact, source-bound DeepSeek evidence for delegated answers."""

        result = run.story_bible_result
        if result is None:
            return {}
        brief = run.book_brief.model_dump(mode="json")
        expected = {
            row["requirement_id"]: row
            for row in delegated_author_layer_requirements(brief)
        }
        if not expected or result.provider != "deepseek":
            return {}
        metadata = result.metadata if isinstance(result.metadata, dict) else {}
        audit = metadata.get("brief_grounding_review")
        if not isinstance(audit, dict) or (
            audit.get("decision") != "pass"
            or audit.get("findings") != []
            or audit.get("provider") != "deepseek"
            or audit.get("model") != result.model
        ):
            return {}
        candidate = result.candidate.model_dump(mode="json")
        attempts = audit.get("attempts")
        if not isinstance(attempts, list) or StoryBibleGroundingReviewService.cited_findings(
            attempts, brief=brief, candidate=candidate,
        ):
            return {}
        matching_attempts = [
            attempt
            for attempt in attempts
            if isinstance(attempt, dict)
            and attempt.get("valid") is True
            and attempt.get("provider") == "deepseek"
            and attempt.get("model") == result.model
            and attempt.get("brief_sha256") == cls._stable_json_digest(brief)
            and attempt.get("candidate_sha256") == cls._stable_json_digest(candidate)
            and isinstance(attempt.get("content"), str)
            and attempt.get("output_sha256") == hashlib.sha256(
                attempt["content"].encode("utf-8")
            ).hexdigest()
        ]
        if not matching_attempts:
            return {}
        raw_content = matching_attempts[-1]["content"]

        def unique_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
            value: dict[str, Any] = {}
            for key, item in pairs:
                if key in value:
                    raise ValueError("Duplicate review field.")
                value[key] = item
            return value

        try:
            raw_report = json.loads(raw_content, object_pairs_hook=unique_fields)
            if isinstance(raw_report, dict) and isinstance(
                raw_report.get("story_bible_grounding_review"), dict
            ):
                raw_report = raw_report["story_bible_grounding_review"]
        except (TypeError, ValueError):
            return {}
        if not isinstance(raw_report, dict) or (
            raw_report.get("decision") != "pass"
            or raw_report.get("findings") != []
        ):
            return {}
        rows = raw_report.get("author_layer_coverage")
        audited_rows = audit.get("author_layer_coverage")
        if (
            not isinstance(rows, list)
            or len(rows) != len(expected)
            or not isinstance(audited_rows, list)
            or len(audited_rows) != len(expected)
            or {
                item.get("requirement_id")
                for item in audited_rows
                if isinstance(item, dict)
            } != set(expected)
        ):
            return {}

        normalized: dict[str, tuple[str, str]] = {}
        try:
            for row in rows:
                if not isinstance(row, dict):
                    return {}
                requirement_id = row.get("requirement_id")
                expected_row = expected.get(requirement_id)
                if (
                    expected_row is None
                    or requirement_id in normalized
                    or row.get("brief_path") != expected_row["brief_path"]
                ):
                    return {}
                brief_text = StoryBibleGroundingReviewService._resolve_path(
                    brief,
                    row["brief_path"],
                    root="brief",
                )
                if (
                    not isinstance(brief_text, str)
                    or not isinstance(row.get("brief_excerpt"), str)
                    or row["brief_excerpt"] not in brief_text
                ):
                    return {}
                candidate_path = StoryBibleGroundingReviewService._normalize_path(
                    row["candidate_path"], "candidate",
                )
                candidate_text = StoryBibleGroundingReviewService._resolve_path(
                    candidate,
                    candidate_path,
                )
                candidate_excerpt = row.get("candidate_excerpt")
                if (
                    not isinstance(candidate_text, str)
                    or not isinstance(candidate_excerpt, str)
                    or candidate_excerpt not in candidate_text
                ):
                    return {}
                parsed_audit_row = next(
                    (
                        item
                        for item in audit.get("author_layer_coverage", [])
                        if isinstance(item, dict)
                        and item.get("requirement_id") == requirement_id
                    ),
                    None,
                )
                if not isinstance(parsed_audit_row, dict) or (
                    parsed_audit_row.get("brief_path") != row["brief_path"]
                    or parsed_audit_row.get("brief_excerpt") != row["brief_excerpt"]
                    or StoryBibleGroundingReviewService._normalize_path(
                        parsed_audit_row.get("candidate_path", ""), "candidate",
                    ) != candidate_path
                    or parsed_audit_row.get("candidate_excerpt") != candidate_excerpt
                ):
                    return {}
                normalized[requirement_id] = (candidate_path, candidate_excerpt)
        except (KeyError, TypeError, ValueError):
            return {}
        return normalized if set(normalized) == set(expected) else {}

    @classmethod
    def _coverage(cls, run: BlueprintRun) -> BlueprintCoverageReport:
        if (
            run.story_bible_result is None
            or run.novel_plan_result is None
        ):
            raise ValueError(
                "Coverage requires Story Bible and Novel Plan candidates."
            )
        searchable = list(
            cls._string_paths(
                run.story_bible_result.candidate,
                "story_bible",
            )
        ) + list(
            cls._string_paths(
                run.novel_plan_result.candidate,
                "novel_plan",
            )
        )
        requirements = [
            ("constraint", value)
            for value in run.book_brief.constraints
        ] + [
            ("additional_requirement", value)
            for value in run.book_brief.additional_requirements
        ]
        delegated_coverage = cls._validated_author_layer_coverage(run)
        people = tuple(
            cls._semantic_text(person.canonical_name)
            for person in run.story_bible_result.candidate.characters if person.canonical_name
        )
        passages = []
        for path, text in searchable:
            labels = cls._quoted_credit_labels(text)
            for start, clause in cls._coverage_clauses(text, people):
                if clause:
                    passages.append((path, text, start, clause, labels))
        records = []
        for index, (source, requirement) in enumerate(
            requirements,
            start=1,
        ):
            intent, subject = cls._requirement_semantics(requirement)
            records.append(
                {
                    "requirement_id": f"REQ-{index:03d}",
                    "source": source,
                    "requirement": requirement,
                    "intent": intent,
                    "subject": subject,
                }
            )

        subject_groups: dict[str, list[dict[str, str]]] = {}
        for record in records:
            subject = record["subject"]
            if len(subject) >= 2:
                subject_groups.setdefault(subject, []).append(record)
        cross_conflicts: dict[str, list[str]] = {}
        for group in subject_groups.values():
            intents = {record["intent"] for record in group}
            if not {"forbid", "require"}.issubset(intents):
                continue
            for record in group:
                if record["intent"] not in {"forbid", "require"}:
                    continue
                opposite = "require" if record["intent"] == "forbid" else "forbid"
                cross_conflicts[record["requirement_id"]] = [
                    other["requirement_id"]
                    for other in group
                    if other["intent"] == opposite
                ]

        items: list[RequirementCoverage] = []
        for record in records:
            requirement_id = record["requirement_id"]
            source = record["source"]
            requirement = record["requirement"]
            intent = record["intent"]
            subject = record["subject"]
            chapter_progression_required = (
                FullBookBlueprintCompiler.is_per_chapter_progression_requirement(
                    requirement
                )
            )
            related = cross_conflicts.get(requirement_id, [])
            if related:
                items.append(
                    RequirementCoverage(
                        requirement_id=requirement_id,
                        source=source,
                        requirement=requirement,
                        status="conflict",
                        intent=intent,
                        subject=subject,
                        validation_method="cross_requirement",
                        related_requirement_ids=related,
                        detail=(
                            "Book Brief contains opposing require/forbid "
                            "instructions for the same subject."
                        ),
                    )
                )
                continue

            supporting: list[dict[str, Any]] = []
            conflicting: list[dict[str, Any]] = []
            requirement_compact = cls._semantic_text(requirement)
            if requirement_compact:
                # A complete Brief sentence is valid exact evidence even when
                # its commas separate multiple clauses for polarity analysis.
                for path, text in searchable:
                    for sentence in re.finditer(r"[^。；;！？!?\n]+", text):
                        sentence_compact = cls._semantic_text(sentence.group())
                        position = sentence_compact.find(requirement_compact)
                        if position < 0:
                            continue
                        global_position = (
                            len(cls._semantic_text(text[: sentence.start()]))
                            + position
                        )
                        supporting.append({
                            "path": path,
                            "excerpt": cls._coverage_excerpt(text, global_position),
                            "exact": True,
                            "requirement_exact": True,
                        })
                        break
            if len(subject) >= 2:
                for path, text, start, compact, labels in passages:
                    offset = 0
                    while True:
                        position = compact.find(subject, offset)
                        if position < 0:
                            break
                        before = compact[max(0, position - 12) : position]
                        offset = position + len(subject)
                        after = compact[offset : offset + 12]
                        # A name inside a longer credit is not a scene at that
                        # place. In “没有撤回…的落款” the negation modifies
                        # withdrawal, not the existence of the namesake.
                        label = labels.get(start + position)
                        if (label and label.startswith(subject) and label != subject
                                and not any(m in after for m in cls._POST_NEGATION_MARKERS)):
                            if before.endswith("没有撤回") and not any(
                                m in before[:-4] for m in cls._NEGATION_MARKERS
                            ):
                                continue
                            if intent == "require" and not any(m in before for m in cls._NEGATION_MARKERS):
                                continue
                        # In "没有告诉她自己画了…哪一部分" the negation
                        # concerns disclosure. Require separate evidence in
                        # either direction, retaining direct denials.
                        if (re.search(r"没有(?:告诉|告知|说明|透露|交代)[\u4e00-\u9fff]{0,4}"
                                      r"自己(?:画|绘制|写|撰写|制作|创作|修复)了$", before)
                                and re.match(r"的?哪(?:一)?(?:部分|角|段|处|章|页|笔)", after)
                                and not any(m in after for m in cls._POST_NEGATION_MARKERS)
                                and not any(m in before.replace("没有", "", 1) for m in cls._NEGATION_MARKERS)):
                            continue
                        reversed_negation = any(
                            marker in before
                            for marker in cls._NEGATION_REVERSALS
                        )
                        # “并非孤立事件，开始记录…” does not negate 记录.
                        # Only bind 并非 directly to the matched predicate.
                        immediate_negation = before.endswith("并非") or (
                            before.endswith("不")
                            and not compact.startswith(("只", "仅"), position)
                        )
                        negated = not reversed_negation and (
                            any(
                                marker in before
                                for marker in cls._NEGATION_MARKERS
                            )
                            or any(
                                marker in after
                                for marker in cls._POST_NEGATION_MARKERS
                            )
                            or immediate_negation
                        )
                        # Limit citations, never the search for contrary evidence.
                        matches = supporting if negated == (intent == "forbid") else conflicting
                        if len(matches) >= 20 or (matches and matches[-1]["path"] == path):
                            continue
                        matches.append(
                            {
                                "path": path,
                                "excerpt": cls._coverage_excerpt(text, start + position),
                                "exact": (
                                    bool(requirement_compact)
                                    and requirement_compact in compact
                                ),
                                "requirement_exact": (
                                    bool(requirement_compact)
                                    and requirement_compact in compact
                                ),
                            }
                        )
            reviewed = delegated_coverage.get(requirement_id)
            progression_evidence: list[dict[str, str]] | None = None
            progression_detail = ""
            if chapter_progression_required:
                progression_evidence, progression_detail = cls._chapter_progression_evidence(
                    run,
                    run.book_brief.estimated_chapter_count,
                )

            if conflicting:
                status = "conflict"
                selected = conflicting
                semantically_reviewed = False
                detail = (
                    "Candidate evidence contradicts the parsed author "
                    f"intent for subject: {subject}."
                )
            elif chapter_progression_required and progression_evidence is None:
                status = "unresolved"
                selected = []
                semantically_reviewed = False
                detail = (
                    "The complete per-chapter progression contract is not evidenced. "
                    + progression_detail
                )
            elif chapter_progression_required:
                status = "covered"
                selected = progression_evidence
                semantically_reviewed = False
                detail = (
                    "Every estimated chapter is represented by a text-bound "
                    "evidence, relationship, or action state transition."
                )
            elif (
                supporting
                and cls._has_inline_requirement_intent(requirement)
                and not any(match.get("requirement_exact") for match in supporting)
            ):
                status = "unresolved"
                selected = []
                semantically_reviewed = False
                detail = (
                    "Inline author intent is only partially cited; the complete requirement "
                    "must appear in a candidate field before deterministic coverage can pass."
                )
            elif supporting:
                status = "covered"
                selected = supporting
                semantically_reviewed = False
                detail = (
                    "Deterministic intent and polarity evidence found for "
                    f"subject: {subject}."
                )
            elif reviewed:
                status = "covered"
                selected = [{"path": reviewed[0], "excerpt": reviewed[1]}]
                semantically_reviewed = True
                detail = (
                    "Delegated author-layer requirement was checked by the "
                    "DeepSeek grounding review with exact Brief and candidate citations."
                )
            else:
                status = "unresolved"
                selected = []
                semantically_reviewed = False
                detail = (
                    "No deterministic intent/polarity evidence; absence or "
                    "semantic paraphrase still requires review."
                )

            # A complete-sentence match and a later polarity/subject match
            # can cite the same candidate field. Keep one stable citation per
            # field, preferring the complete requirement when both are found.
            selected_by_path: dict[str, dict[str, Any]] = {}
            for match in selected:
                path = match["path"]
                existing = selected_by_path.get(path)
                if existing is None or (
                    match.get("requirement_exact")
                    and not existing.get("requirement_exact")
                ):
                    selected_by_path[path] = match
            selected = list(selected_by_path.values())
            evidence_paths = [match["path"] for match in selected]
            evidence_excerpts = [match["excerpt"] for match in selected]
            validation_method = "none"
            if selected:
                if semantically_reviewed:
                    validation_method = "deepseek_grounded"
                elif chapter_progression_required:
                    validation_method = "chapter_progression_contract"
                else:
                    validation_method = (
                        "exact_text"
                        if any(match.get("exact") for match in selected)
                        else "intent_phrase"
                    )
            items.append(
                RequirementCoverage(
                    requirement_id=requirement_id,
                    source=source,
                    requirement=requirement,
                    status=status,
                    intent=intent,
                    subject=subject,
                    validation_method=validation_method,
                    evidence_paths=evidence_paths,
                    evidence_excerpts=evidence_excerpts,
                    detail=detail,
                )
            )
        covered_count = sum(item.status == "covered" for item in items)
        conflict_count = sum(item.status == "conflict" for item in items)
        unresolved_count = sum(
            item.status == "unresolved" for item in items
        )
        return BlueprintCoverageReport(
            requirements=items,
            validator_version=cls._COVERAGE_VALIDATOR_VERSION,
            covered_count=covered_count,
            conflict_count=conflict_count,
            unresolved_count=unresolved_count,
            all_resolved=(conflict_count == 0 and unresolved_count == 0),
        )

    @classmethod
    def _candidate_character_references(cls, run: BlueprintRun) -> dict[str, str]:
        if run.story_bible_result is None or run.novel_plan_result is None:
            return {}
        story_bible = run.story_bible_result.candidate
        novel_plan = run.novel_plan_result.candidate
        character_lookup: dict[str, str] = {}
        for index, character in enumerate(story_bible.characters):
            canonical = character.canonical_name
            canonical_key = cls._normalize(canonical)
            for reference in [canonical, *character.aliases]:
                normalized = cls._normalize(reference)
                if not normalized:
                    continue
                existing = character_lookup.get(normalized)
                if existing is not None and existing != canonical_key:
                    raise BlueprintCandidateValidationError(
                        "Story Bible character reference is ambiguous: "
                        f"characters[{index}]={reference}"
                    )
                character_lookup[normalized] = canonical_key

        arc_aliases: dict[str, str] = {}
        for index, arc in enumerate(novel_plan.character_arcs):
            resolved = None
            for reference in (arc.character_name, arc.character_id):
                resolved = character_lookup.get(
                    cls._normalize(reference or "")
                )
                if resolved:
                    break
            if resolved is None:
                raise BlueprintCandidateValidationError(
                    "Novel Plan character cannot be matched to Story Bible: "
                    f"character_arcs[{index}], "
                    f"character_id={arc.character_id}, "
                    f"character_name={arc.character_name}"
                )
            alias = cls._normalize(arc.character_id)
            existing = arc_aliases.get(alias)
            if existing is not None and existing != resolved:
                raise BlueprintCandidateValidationError(
                    "Novel Plan character_id is ambiguous: "
                    f"{arc.character_id}"
                )
            arc_aliases[alias] = resolved
        return {**character_lookup, **arc_aliases}

    @classmethod
    def _assert_candidate_relationships(
        cls, run: BlueprintRun, *, fallback_chapter_word_count: int | None = None,
    ) -> None:
        if run.story_bible_result is None or run.novel_plan_result is None:
            return
        references = cls._candidate_character_references(run)
        novel_plan = run.novel_plan_result.candidate

        errors = plot_deadline_violations(
            run.book_brief, novel_plan, fallback_chapter_word_count=fallback_chapter_word_count,
        )
        errors.extend(timeline_day_violations(run.story_bible_result.candidate, novel_plan))
        if errors:
            raise BlueprintCandidateValidationError(" | ".join(errors[:5]))
        if FullBookBlueprintCompiler.has_per_chapter_progression_requirement(
            run.book_brief
        ):
            progression_evidence, progression_detail = cls._chapter_progression_evidence(
                run,
                run.book_brief.estimated_chapter_count,
            )
            if progression_evidence is None:
                raise BlueprintCandidateValidationError(
                    "Novel Plan chapter progression contract is incomplete: "
                    + progression_detail
                )
        for beat_index, beat in enumerate(novel_plan.main_plot):
            for reference_index, reference in enumerate(
                beat.character_ids
            ):
                normalized = cls._normalize(reference)
                if normalized not in references:
                    raise BlueprintCandidateValidationError(
                        "Novel Plan plot character cannot be matched to "
                        "Story Bible: "
                        f"main_plot[{beat_index}]."
                        f"character_ids[{reference_index}]={reference}"
                    )

    @staticmethod
    def _edited_result(
        result: Any,
        candidate: Any,
        edit_summary: str,
        revision_origin: str = "author_edit",
    ) -> Any:
        metadata = dict(result.metadata)
        try:
            edit_count = int(metadata.get("candidate_edit_count") or 0)
        except (TypeError, ValueError):
            edit_count = 0
        metadata.update(
            {
                "candidate_edited": True,
                "candidate_edit_count": edit_count + 1,
                "blueprint_revision_origin": revision_origin,
                "blueprint_author_edited": revision_origin == "author_edit",
                "blueprint_model_revised": revision_origin == "model_revision",
            }
        )
        if edit_summary.strip():
            metadata["candidate_last_edit_summary"] = edit_summary.strip()
        return result.model_copy(
            update={"candidate": candidate, "metadata": metadata}
        )

    def update_candidate(
        self,
        novel_id: str,
        run_id: str,
        request: BlueprintCandidateUpdateRequest,
    ) -> BlueprintRun:
        current = self.get(novel_id, run_id, request.user_id)
        self._assert_fresh(current)
        if current.status not in {"pending_novel_plan", "ready"}:
            raise BlueprintRunConflictError(
                "Blueprint Run status cannot edit candidates: "
                f"{current.status}"
            )
        if current.story_bible_result is None:
            raise BlueprintRunConflictError(
                "Blueprint Run has no Story Bible candidate to edit."
            )

        story_result = current.story_bible_result
        plan_result = current.novel_plan_result
        targets: list[str] = []
        if (
            request.story_bible is not None
            and self._canonical_json(request.story_bible)
            != self._canonical_json(story_result.candidate)
        ):
            targets.append("story_bible")
            story_result = self._edited_result(
                story_result,
                request.story_bible,
                request.edit_summary,
                request.revision_origin,
            )
        if request.novel_plan is not None:
            if plan_result is None:
                raise BlueprintRunConflictError(
                    "Blueprint Run has no Novel Plan candidate to edit."
                )
            if (
                self._canonical_json(request.novel_plan)
                != self._canonical_json(plan_result.candidate)
            ):
                targets.append("novel_plan")
                plan_result = self._edited_result(
                    plan_result,
                    request.novel_plan,
                    request.edit_summary,
                    request.revision_origin,
                )
        if not targets:
            raise BlueprintCandidateValidationError(
                "Blueprint candidate update contains no changes."
            )

        updated = current.model_copy(
            update={
                "story_bible_result": story_result,
                "novel_plan_result": plan_result,
            }
        )
        story_bible_violations = self._story_bible_constraint_violations(
            updated,
            story_result.candidate,
        )
        if story_bible_violations:
            raise BlueprintCandidateValidationError(
                "Story Bible candidate violates deterministic constraints: "
                + " | ".join(story_bible_violations[:3])
            )
        if plan_result is not None:
            grounding_violations = validate_novel_plan_grounding(
                plan_result.candidate,
                story_bible=story_result.candidate,
                brief_context=(
                    getattr(current, "book_brief", None),
                    getattr(current.request, "instruction", ""),
                ),
            )
            if grounding_violations:
                raise BlueprintCandidateValidationError(
                    "Novel Plan candidate violates Brief grounding: "
                    + " | ".join(grounding_violations[:3])
                )
        self._assert_candidate_relationships(updated)
        coverage = self._coverage(updated) if plan_result is not None else None
        updated = updated.model_copy(update={"coverage": coverage})
        changes = self._diff_documents(
            self._run_candidate_document(current),
            self._run_candidate_document(updated),
        )
        saved = self.storage.update_candidate(
            novel_id,
            run_id,
            request.user_id,
            expected_revision=request.expected_revision,
            story_bible_result=story_result,
            novel_plan_result=plan_result,
            coverage=coverage,
            updated_targets=targets,
            changed_paths=[change.path for change in changes],
            edit_summary=request.edit_summary,
        )
        return self._decorate(saved)

    def revalidate(
        self,
        novel_id: str,
        run_id: str,
        request: BlueprintRunControlRequest,
    ) -> BlueprintRun:
        current = self.get(novel_id, run_id, request.user_id)
        self._assert_fresh(current)
        if current.status != "ready":
            raise BlueprintRunConflictError(
                "Blueprint Run status cannot revalidate coverage: "
                f"{current.status}"
            )
        if (
            current.story_bible_result is None
            or current.novel_plan_result is None
        ):
            raise BlueprintRunConflictError(
                "Blueprint Run has no complete candidate to revalidate."
            )
        self._assert_candidate_relationships(current)
        coverage = self._coverage(current)
        updated = current.model_copy(update={"coverage": coverage})
        changes = self._diff_documents(
            self._run_candidate_document(current),
            self._run_candidate_document(updated),
        )
        saved = self.storage.update_coverage(
            novel_id,
            run_id,
            request.user_id,
            expected_revision=request.expected_revision,
            coverage=coverage,
            changed_paths=[change.path for change in changes],
        )
        return self._decorate(saved)

    @staticmethod
    def _embedding_similarity(left: Any, right: Any) -> float:
        try:
            return float(left @ right)
        except (TypeError, ValueError):
            left_values = [float(value) for value in left]
            right_values = [float(value) for value in right]
            if len(left_values) != len(right_values) or not left_values:
                raise ValueError("Embedding vectors have incompatible shapes.")
            left_norm = sum(value * value for value in left_values) ** 0.5
            right_norm = sum(value * value for value in right_values) ** 0.5
            if left_norm <= 0 or right_norm <= 0:
                raise ValueError("Embedding vectors must be non-zero.")
            return sum(
                left_value * right_value
                for left_value, right_value in zip(
                    left_values,
                    right_values,
                )
            ) / (left_norm * right_norm)

    async def semantic_coverage_advisory(
        self,
        novel_id: str,
        run_id: str,
        request: BlueprintSemanticAdvisoryRequest,
    ) -> BlueprintSemanticAdvisoryReport:
        current = self.get(novel_id, run_id, request.user_id)
        self._assert_fresh(current)
        if current.status != "ready":
            raise BlueprintRunConflictError(
                "Blueprint Run status cannot run semantic advisory: "
                f"{current.status}"
            )
        if (
            current.story_bible_result is None
            or current.novel_plan_result is None
            or current.coverage is None
        ):
            raise BlueprintRunConflictError(
                "Blueprint Run has no complete candidate coverage."
            )
        if (
            current.coverage.validator_version
            != self._COVERAGE_VALIDATOR_VERSION
        ):
            raise BlueprintRunConflictError(
                "Blueprint coverage must be revalidated before semantic "
                "advisory."
            )

        unresolved = [
            item
            for item in current.coverage.requirements
            if item.status == "unresolved"
        ]
        if not unresolved:
            return BlueprintSemanticAdvisoryReport(
                run_id=run_id,
                candidate_revision=current.candidate_revision,
                validator_version=current.coverage.validator_version,
                model="",
                similarity_threshold=request.similarity_threshold,
                available=True,
                items=[],
            )

        searchable = list(
            self._string_paths(
                current.story_bible_result.candidate,
                "story_bible",
            )
        ) + list(
            self._string_paths(
                current.novel_plan_result.candidate,
                "novel_plan",
            )
        )
        deduplicated: list[tuple[str, str]] = []
        seen_text: set[str] = set()
        for path, evidence_text in searchable:
            normalized = " ".join(evidence_text.split())[:2000]
            if not normalized or normalized in seen_text:
                continue
            seen_text.add(normalized)
            deduplicated.append((path, normalized))
            if len(deduplicated) >= request.max_evidence_strings:
                break

        client = self.embedding_client
        try:
            if client is None:
                from app.rag.embedding import embedding_client

                client = embedding_client
            inputs = [item.requirement for item in unresolved] + [
                evidence_text for _, evidence_text in deduplicated
            ]
            vectors = await client.embed_texts(inputs)
            if len(vectors) != len(inputs):
                raise ValueError(
                    "Embedding result count does not match advisory inputs."
                )
        except Exception as exc:
            return BlueprintSemanticAdvisoryReport(
                run_id=run_id,
                candidate_revision=current.candidate_revision,
                validator_version=current.coverage.validator_version,
                model=str(getattr(client, "model", "")),
                similarity_threshold=request.similarity_threshold,
                available=False,
                error=str(exc or "Embedding advisory unavailable")[:1000],
                items=[],
            )

        requirement_count = len(unresolved)
        items: list[BlueprintRequirementSemanticAdvisory] = []
        for index, requirement in enumerate(unresolved):
            scored = []
            for evidence_index, (path, excerpt) in enumerate(deduplicated):
                similarity = max(
                    -1.0,
                    min(
                        1.0,
                        self._embedding_similarity(
                            vectors[index],
                            vectors[requirement_count + evidence_index],
                        ),
                    ),
                )
                scored.append((similarity, path, excerpt))
            scored.sort(key=lambda item: (-item[0], item[1]))
            best_similarity = scored[0][0] if scored else None
            matches = [
                BlueprintSemanticEvidence(
                    path=path,
                    excerpt=excerpt[:500],
                    similarity=round(similarity, 6),
                )
                for similarity, path, excerpt in scored
                if similarity >= request.similarity_threshold
            ][: request.max_matches_per_requirement]
            status = "possible_match" if matches else "no_match"
            items.append(
                BlueprintRequirementSemanticAdvisory(
                    requirement_id=requirement.requirement_id,
                    requirement=requirement.requirement,
                    hard_gate_status=requirement.status,
                    status=status,
                    best_similarity=(
                        round(best_similarity, 6)
                        if best_similarity is not None
                        else None
                    ),
                    evidence=matches,
                    detail=(
                        "Embedding found semantically related candidate "
                        "text. The author must still verify intent and "
                        "polarity; the hard gate remains unresolved."
                        if matches
                        else (
                            "No candidate text reached the advisory "
                            "similarity threshold; the hard gate remains "
                            "unresolved."
                        )
                    ),
                )
            )

        latest = self.get(novel_id, run_id, request.user_id)
        if latest.revision != current.revision:
            raise BlueprintRunConflictError(
                "Blueprint Run changed while semantic advisory was running."
            )
        return BlueprintSemanticAdvisoryReport(
            run_id=run_id,
            candidate_revision=current.candidate_revision,
            validator_version=current.coverage.validator_version,
            model=str(getattr(client, "model", "")),
            similarity_threshold=request.similarity_threshold,
            available=True,
            items=items,
        )

    def _critic_planning_snapshot(self, run: BlueprintRun) -> dict[str, Any]:
        artifact = run.full_book_compilation_artifact
        if (
            artifact is None
            or artifact.is_stale
            or artifact.source_candidate_revision != run.candidate_revision
        ):
            raise BlueprintRunConflictError(
                "Full-book Critic requires a fresh saved compilation."
            )
        arcs = self.list_arc_candidates(
            run.novel_id, run.run_id, run.user_id,
            compilation_revision=artifact.compilation_revision,
        )
        chapters = self.list_chapter_candidates(
            run.novel_id, run.run_id, run.user_id,
            compilation_revision=artifact.compilation_revision,
        )
        expected_arcs = {
            (item.volume_number, item.arc_number)
            for item in artifact.compilation.arcs
        }
        actual_arcs = [(item.volume_number, item.arc_number) for item in arcs]
        actual_chapters = [item.chapter_number for item in chapters]
        if (
            len(actual_arcs) != len(expected_arcs)
            or set(actual_arcs) != expected_arcs
            or len(actual_chapters) != artifact.compilation.chapter_count
            or set(actual_chapters) != {
                item.chapter_number for item in artifact.compilation.chapters
            }
            or any(
                item.status != "ready"
                or item.is_stale
                or item.result is None
                or item.source_candidate_revision != run.candidate_revision
                or item.compilation_revision != artifact.compilation_revision
                for item in [*arcs, *chapters]
            )
        ):
            raise BlueprintRunConflictError(
                "Full-book Critic requires every fresh Arc and Chapter candidate; "
                "use explicit foundation scope to review only Story Bible and Novel Plan."
            )
        arc_revisions = {
            (item.volume_number, item.arc_number): item.candidate_revision
            for item in arcs
        }
        if any(
            arc_revisions.get((item.volume_number, item.arc_number))
            != item.arc_candidate_revision
            for item in chapters
        ):
            raise BlueprintRunConflictError(
                "Full-book Critic Chapter candidates reference outdated Arc revisions."
            )
        return {
            "compilation_revision": artifact.compilation_revision,
            "compilation": artifact.compilation.model_dump(mode="json"),
            "arcs": [
                {
                    "volume_number": item.volume_number,
                    "arc_number": item.arc_number,
                    "candidate_revision": item.candidate_revision,
                    "candidate": item.result.candidate.model_dump(mode="json"),
                }
                for item in sorted(arcs, key=lambda item: (item.volume_number, item.arc_number))
            ],
            "chapters": [
                {
                    "chapter_number": item.chapter_number,
                    "arc_candidate_revision": item.arc_candidate_revision,
                    "candidate_revision": item.candidate_revision,
                    "candidate": item.result.candidate.model_dump(mode="json"),
                }
                for item in sorted(chapters, key=lambda item: item.chapter_number)
            ],
        }

    async def coverage_critic_advisory(
        self,
        novel_id: str,
        run_id: str,
        request: BlueprintCriticAdvisoryRequest,
    ) -> BlueprintCriticAdvisoryReport:
        current = self.get(novel_id, run_id, request.user_id)
        self._assert_fresh(current)
        if current.status != "ready" or current.authoritative_persisted:
            raise BlueprintRunConflictError(
                "Blueprint Run status cannot run Critic advisory: "
                f"{current.status}"
            )
        if current.candidate is None or current.coverage is None:
            raise BlueprintRunConflictError(
                "Blueprint Run has no complete candidate coverage."
            )
        if current.coverage.validator_version != self._COVERAGE_VALIDATOR_VERSION:
            raise BlueprintRunConflictError(
                "Blueprint coverage must be revalidated before Critic advisory."
            )
        snapshot = (
            self._critic_planning_snapshot(current)
            if request.scope == "full_book" else None
        )
        if snapshot is None:
            report = await self.blueprint_coverage_critic.review(current)
        else:
            report = await self.blueprint_coverage_critic.review(
                current, planning_snapshot=snapshot,
            )
        latest = self.get(novel_id, run_id, request.user_id)
        self._assert_fresh(latest)
        if (
            latest.revision != current.revision
            or latest.candidate_revision != current.candidate_revision
        ):
            raise BlueprintRunConflictError(
                "Blueprint Run changed while Critic advisory was running."
            )
        if snapshot is not None and (
            self._critic_planning_snapshot(latest) != snapshot
        ):
            raise BlueprintRunConflictError(
                "Blueprint planning candidates changed while Critic advisory was running."
            )
        return report

    @staticmethod
    def _restored_result(
        result: Any,
        from_candidate_revision: int,
    ) -> Any:
        metadata = dict(result.metadata)
        metadata.update(
            {
                "candidate_restored": True,
                "candidate_restored_from_revision": (
                    from_candidate_revision
                ),
            }
        )
        return result.model_copy(update={"metadata": metadata})

    def restore_candidate_revision(
        self,
        novel_id: str,
        run_id: str,
        candidate_revision: int,
        request: BlueprintCandidateRestoreRequest,
    ) -> BlueprintRun:
        current = self.get(novel_id, run_id, request.user_id)
        if current.revision != request.expected_revision:
            raise BlueprintRunConflictError(
                "Blueprint Run revision conflict: "
                f"expected={request.expected_revision}, "
                f"actual={current.revision}"
            )
        self._assert_fresh(current)
        if current.status not in {"pending_novel_plan", "ready"}:
            raise BlueprintRunConflictError(
                "Blueprint Run status cannot restore candidates: "
                f"{current.status}"
            )
        if current.authoritative_persisted:
            raise BlueprintRunConflictError(
                "Blueprint candidate cannot be restored after "
                "authoritative acceptance has started."
            )
        target = self.get_candidate_revision(
            novel_id,
            run_id,
            request.user_id,
            candidate_revision,
        )
        changes = self._diff_documents(
            self._run_candidate_document(current),
            self._candidate_revision_document(target),
        )
        if not changes:
            raise BlueprintCandidateValidationError(
                "Selected candidate revision matches the current candidate."
            )

        story_result = self._restored_result(
            target.snapshot.story_bible_result,
            candidate_revision,
        )
        plan_result = (
            self._restored_result(
                target.snapshot.novel_plan_result,
                candidate_revision,
            )
            if target.snapshot.novel_plan_result is not None
            else None
        )
        proposed = current.model_copy(
            update={
                "story_bible_result": story_result,
                "novel_plan_result": plan_result,
                "coverage": target.snapshot.coverage,
            }
        )
        self._assert_candidate_relationships(proposed)
        saved = self.storage.restore_candidate_revision(
            novel_id,
            run_id,
            request.user_id,
            expected_revision=request.expected_revision,
            restored_from_candidate_revision=candidate_revision,
            story_bible_result=story_result,
            novel_plan_result=plan_result,
            coverage=target.snapshot.coverage,
            changed_paths=[change.path for change in changes],
            edit_summary=request.edit_summary,
        )
        return self._decorate(saved)

    @staticmethod
    def _assert_story_bible_sources(run: BlueprintRun, result: Any) -> None:
        if (
            result.source_revisions.project_revision
            != run.source_revisions.project_revision
            or result.source_revisions.story_bible_revision
            != run.source_revisions.story_bible_revision
        ):
            raise BlueprintSourceStaleError(
                "Story Bible generation used different source revisions."
            )

    @staticmethod
    def _assert_novel_plan_sources(run: BlueprintRun, result: Any) -> None:
        expected = run.source_revisions
        actual = result.source_revisions
        if (
            actual.project_revision != expected.project_revision
            or actual.story_bible_revision
            != expected.story_bible_revision
            or actual.novel_plan_revision != expected.novel_plan_revision
        ):
            raise BlueprintSourceStaleError(
                "Novel Plan generation used different source revisions."
            )

    @classmethod
    def _json_value(cls, value: Any) -> Any:
        if hasattr(value, "model_dump"):
            value = value.model_dump(mode="json")
        if isinstance(value, dict):
            return {
                key: cls._json_value(item)
                for key, item in value.items()
            }
        if isinstance(value, (list, tuple)):
            return [cls._json_value(item) for item in value]
        return value

    @classmethod
    def _canonical_json(cls, value: Any) -> str:
        return json.dumps(
            cls._json_value(value),
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        )

    @classmethod
    def _candidate_digest(cls, candidate: Any) -> str:
        return hashlib.sha256(
            cls._canonical_json(candidate).encode("utf-8")
        ).hexdigest()

    @classmethod
    def _accepted_candidate(
        cls,
        run: BlueprintRun,
        *,
        stage: str,
        candidate: Any,
    ) -> Any:
        metadata = dict(candidate.metadata)
        metadata[cls._ACCEPTANCE_METADATA_KEY] = {
            "run_id": run.run_id,
            "stage": stage,
            "candidate_sha256": cls._candidate_digest(candidate),
        }
        return candidate.model_copy(update={"metadata": metadata})

    @classmethod
    def _entity_matches_candidate(
        cls,
        entity: Any,
        candidate: Any,
    ) -> bool:
        fields = type(candidate).model_fields
        entity_payload = {
            field: getattr(entity, field)
            for field in fields
        }
        return cls._canonical_json(entity_payload) == cls._canonical_json(
            candidate
        )

    @classmethod
    def _story_bible_matches_candidate(
        cls,
        story_bible: Any,
        candidate: Any,
    ) -> bool:
        fields = tuple(
            field
            for field in type(candidate).model_fields
            if field != "optional_proposals"
        )
        entity_payload = {
            field: getattr(story_bible, field)
            for field in fields
        }
        for field in ("characters", "locations"):
            entity_payload[field] = [
                {
                    key: value
                    for key, value in dict(item).items()
                    if key != "entity_id"
                }
                for item in entity_payload[field]
            ]
        candidate_payload = candidate.model_dump(exclude={"optional_proposals"})
        return cls._canonical_json(entity_payload) == cls._canonical_json(
            candidate_payload
        )

    @classmethod
    def _character_entity_lookup(
        cls,
        story_bible: Any,
    ) -> dict[str, str]:
        lookup: dict[str, str] = {}
        for index, character in enumerate(story_bible.characters):
            entity_id = str(character.get("entity_id") or "").strip()
            if not entity_id:
                raise BlueprintRunConflictError(
                    "Accepted Story Bible character is not aligned: "
                    f"index={index}"
                )
            references = [
                entity_id,
                character.get("canonical_name"),
                character.get("name"),
                *(character.get("aliases") or []),
            ]
            for reference in references:
                normalized = cls._normalize(str(reference or ""))
                if not normalized:
                    continue
                existing = lookup.get(normalized)
                if existing is not None and existing != entity_id:
                    raise BlueprintRunConflictError(
                        "Story Bible character reference is ambiguous: "
                        f"{reference}"
                    )
                lookup[normalized] = entity_id
        return lookup

    @classmethod
    def _canonical_novel_plan_candidate(
        cls,
        run: BlueprintRun,
        story_bible: Any,
    ) -> NovelPlanCandidate:
        if run.novel_plan_result is None:
            raise BlueprintRunConflictError(
                "Blueprint Run has no Novel Plan candidate to accept."
            )
        candidate = run.novel_plan_result.candidate
        if not isinstance(candidate, NovelPlanCandidate):
            raise BlueprintRunConflictError(
                "Blueprint candidate is not a Novel Plan."
            )
        return cls.canonicalize_plan_characters(candidate, story_bible)

    @classmethod
    def canonicalize_plan_characters(
        cls, candidate: NovelPlanCandidate, story_bible: Any,
    ) -> NovelPlanCandidate:
        lookup = cls._character_entity_lookup(story_bible)
        aliases: dict[str, str] = {}
        character_arcs = []
        for index, arc in enumerate(candidate.character_arcs):
            resolved = None
            for reference in (arc.character_name, arc.character_id):
                resolved = lookup.get(cls._normalize(reference or ""))
                if resolved:
                    break
            if resolved is None:
                raise BlueprintRunConflictError(
                    "Novel Plan character cannot be aligned: "
                    f"character_arcs[{index}], "
                    f"character_id={arc.character_id}, "
                    f"character_name={arc.character_name}"
                )
            aliases[cls._normalize(arc.character_id)] = resolved
            character_arcs.append(
                arc.model_copy(update={"character_id": resolved})
            )

        main_plot = []
        valid_entity_ids = set(lookup.values())
        for beat_index, beat in enumerate(candidate.main_plot):
            character_ids = []
            for entity_index, reference in enumerate(beat.character_ids):
                normalized = cls._normalize(reference)
                resolved = aliases.get(normalized) or lookup.get(normalized)
                if resolved is None and reference in valid_entity_ids:
                    resolved = reference
                if resolved is None:
                    raise BlueprintRunConflictError(
                        "Novel Plan plot character cannot be aligned: "
                        f"main_plot[{beat_index}]."
                        f"character_ids[{entity_index}]={reference}"
                    )
                character_ids.append(resolved)
            main_plot.append(
                beat.model_copy(update={"character_ids": character_ids})
            )
        return candidate.model_copy(
            update={
                "character_arcs": character_arcs,
                "main_plot": main_plot,
            }
        )

    def _accept_story_bible(
        self,
        run: BlueprintRun,
    ) -> Any:
        if run.story_bible_result is None:
            raise BlueprintRunConflictError(
                "Blueprint Run has no Story Bible candidate to accept."
            )
        story_bible_violations = self._story_bible_constraint_violations(
            run
        )
        if story_bible_violations:
            raise BlueprintCandidateValidationError(
                "Story Bible candidate violates deterministic constraints: "
                + " | ".join(story_bible_violations[:3])
            )
        project = self.novel_service.get_project(run.novel_id)
        bible = self.novel_service.get_story_bible(run.novel_id)
        plan = self.novel_service.get_novel_plan(run.novel_id)
        candidate = self._accepted_candidate(
            run,
            stage="story_bible",
            candidate=run.story_bible_result.candidate,
        )
        expected_revisions = {
            run.source_revisions.story_bible_revision + 1,
            run.source_revisions.story_bible_revision + 2,
        }
        already_accepted = (
            project.revision == run.source_revisions.project_revision
            and plan.revision == run.source_revisions.novel_plan_revision
            and bible.revision in expected_revisions
            and self._story_bible_matches_candidate(bible, candidate)
        )
        if already_accepted:
            alignment = self.novel_service.align_story_bible_entities(
                run.novel_id,
                StoryBibleEntityAlignRequest(
                    expected_revision=bible.revision,
                    create_missing=True,
                ),
            )
            return alignment.story_bible

        actual = self._current_sources(run.novel_id)
        if actual != run.source_revisions:
            raise BlueprintSourceStaleError(
                "Blueprint authority changed before Story Bible acceptance."
            )
        try:
            result = self.story_bible_service.accept(
                run.novel_id,
                StoryBibleAcceptRequest(
                    candidate=candidate,
                    source_revisions=StoryBibleSourceRevisions(
                        project_revision=actual.project_revision,
                        story_bible_revision=actual.story_bible_revision,
                    ),
                ),
            )
        except RuntimeError as exc:
            raise BlueprintSourceStaleError(str(exc)) from exc
        alignment = self.novel_service.align_story_bible_entities(
            run.novel_id,
            StoryBibleEntityAlignRequest(
                expected_revision=result.story_bible.revision,
                create_missing=True,
            ),
        )
        return alignment.story_bible

    def _accept_novel_plan(
        self,
        run: BlueprintRun,
    ) -> Any:
        if run.story_bible_result is None or run.novel_plan_result is None:
            raise BlueprintRunConflictError(
                "Blueprint Run has no complete candidate to accept."
            )
        project = self.novel_service.get_project(run.novel_id)
        bible = self.novel_service.get_story_bible(run.novel_id)
        plan = self.novel_service.get_novel_plan(run.novel_id)
        story_candidate = self._accepted_candidate(
            run,
            stage="story_bible",
            candidate=run.story_bible_result.candidate,
        )
        story_revision = (
            run.accepted_story_bible_revision
            or run.source_revisions.story_bible_revision + 1
        )
        story_is_accepted = (
            project.revision == run.source_revisions.project_revision
            and bible.revision == story_revision
            and self._story_bible_matches_candidate(
                bible,
                story_candidate,
            )
        )
        if not story_is_accepted:
            raise BlueprintSourceStaleError(
                "Accepted Story Bible changed before Novel Plan acceptance."
            )

        plan_candidate = self._accepted_candidate(
            run,
            stage="novel_plan",
            candidate=self._canonical_novel_plan_candidate(run, bible),
        )
        grounding_violations = validate_novel_plan_grounding(
            plan_candidate,
            story_bible=story_candidate,
            brief_context=(
                getattr(run, "book_brief", None),
                getattr(run.request, "instruction", ""),
            ),
        )
        if grounding_violations:
            raise BlueprintCandidateValidationError(
                "Novel Plan candidate violates Brief grounding: "
                + " | ".join(grounding_violations[:3])
            )
        expected_plan_revision = run.source_revisions.novel_plan_revision + 1
        already_accepted = (
            plan.revision == expected_plan_revision
            and plan.source_project_revision == project.revision
            and plan.source_story_bible_revision == bible.revision
            and self._entity_matches_candidate(plan, plan_candidate)
        )
        if already_accepted:
            return plan
        if plan.revision != run.source_revisions.novel_plan_revision:
            raise BlueprintSourceStaleError(
                "Novel Plan changed before Blueprint acceptance."
            )

        try:
            result = self.planner_service.accept(
                run.novel_id,
                PlannerAcceptRequest(
                    target="novel_plan",
                    candidate=plan_candidate,
                    source_revisions=PlannerSourceRevisions(
                        project_revision=project.revision,
                        story_bible_revision=bible.revision,
                        novel_plan_revision=plan.revision,
                    ),
                ),
            )
        except RuntimeError as exc:
            raise BlueprintSourceStaleError(str(exc)) from exc
        if result.novel_plan is None:
            raise RuntimeError(
                "Planner acceptance returned no Novel Plan."
            )
        return result.novel_plan

    @classmethod
    def _location_entity_lookup(
        cls,
        story_bible: Any,
    ) -> dict[str, str]:
        lookup: dict[str, str] = {}
        for index, location in enumerate(story_bible.locations):
            entity_id = str(location.get("entity_id") or "").strip()
            if not entity_id:
                raise BlueprintRunConflictError(
                    "Accepted Story Bible location is not aligned: "
                    f"index={index}"
                )
            for reference in (
                entity_id,
                location.get("name"),
                location.get("canonical_name"),
                *(location.get("aliases") or []),
            ):
                normalized = cls._normalize(str(reference or ""))
                if not normalized:
                    continue
                existing = lookup.get(normalized)
                if existing is not None and existing != entity_id:
                    raise BlueprintRunConflictError(
                        "Story Bible location reference is ambiguous: "
                        f"{reference}"
                    )
                lookup[normalized] = entity_id
        return lookup

    @classmethod
    def _candidate_character_lookup(
        cls,
        run: BlueprintRun,
        story_bible: Any,
    ) -> dict[str, str]:
        """Resolve both canonical and pre-acceptance character references."""
        if run.novel_plan_result is None or not isinstance(
            run.novel_plan_result.candidate,
            NovelPlanCandidate,
        ):
            return cls._character_entity_lookup(story_bible)
        original = run.novel_plan_result.candidate
        canonical = cls._canonical_novel_plan_candidate(run, story_bible)
        return cls.plan_character_lookup(story_bible, original, canonical)

    @classmethod
    def plan_character_lookup(
        cls, story_bible: Any, original: NovelPlanCandidate, canonical: NovelPlanCandidate,
    ) -> dict[str, str]:
        lookup = cls._character_entity_lookup(story_bible)
        for original_arc, canonical_arc in zip(
            original.character_arcs,
            canonical.character_arcs,
            strict=True,
        ):
            entity_id = canonical_arc.character_id
            for reference in (
                original_arc.character_id,
                original_arc.character_name,
                canonical_arc.character_id,
                canonical_arc.character_name,
            ):
                normalized = cls._normalize(reference or "")
                if not normalized:
                    continue
                existing = lookup.get(normalized)
                if existing is not None and existing != entity_id:
                    raise BlueprintRunConflictError(
                        "Novel Plan character reference is ambiguous: "
                        f"{reference}"
                    )
                lookup[normalized] = entity_id
        return lookup

    @classmethod
    def _full_book_accepted_candidate(
        cls,
        run: BlueprintRun,
        *,
        compilation_revision: int,
        target_type: str,
        coordinate_key: str,
        candidate: Any,
        original_digest: str,
    ) -> Any:
        metadata = dict(candidate.metadata)
        metadata[cls._FULL_BOOK_ACCEPTANCE_METADATA_KEY] = {
            "run_id": run.run_id,
            "compilation_revision": compilation_revision,
            "target_type": target_type,
            "coordinate_key": coordinate_key,
            "candidate_sha256": original_digest,
        }
        return candidate.model_copy(update={"metadata": metadata})

    @classmethod
    def _canonical_story_arc_candidate(
        cls,
        run: BlueprintRun,
        item: BlueprintArcCandidateItem,
        story_bible: Any,
    ) -> tuple[StoryArcCandidate, str, str]:
        if item.result is None or not isinstance(
            item.result.candidate,
            StoryArcCandidate,
        ):
            raise BlueprintRunConflictError(
                "Full-book acceptance requires ready Story Arc candidate."
            )
        original = item.result.candidate
        original_digest = cls._candidate_digest(original)
        character_lookup = cls._candidate_character_lookup(
            run,
            story_bible,
        )

        def resolve(reference: str, source: str) -> str:
            entity_id = character_lookup.get(
                cls._normalize(reference or "")
            )
            if entity_id is None:
                raise BlueprintRunConflictError(
                    "Story Arc character cannot be aligned: "
                    f"{source}={reference}"
                )
            return entity_id

        progression = [
            entry.model_copy(
                update={
                    "character_id": resolve(
                        entry.character_id,
                        f"character_progression[{index}]",
                    )
                }
            )
            for index, entry in enumerate(original.character_progression)
        ]
        turning_points = []
        for beat_index, turning_point in enumerate(
            original.turning_points
        ):
            turning_points.append(
                turning_point.model_copy(
                    update={
                        "character_ids": [
                            resolve(
                                reference,
                                "turning_points"
                                f"[{beat_index}].character_ids"
                                f"[{reference_index}]",
                            )
                            for reference_index, reference in enumerate(
                                turning_point.character_ids
                            )
                        ]
                    }
                )
            )
        coordinate_key = f"v{item.volume_number}:a{item.arc_number}"
        rebound = original.model_copy(
            update={
                "character_progression": progression,
                "turning_points": turning_points,
            }
        )
        return (
            cls._full_book_accepted_candidate(
                run,
                compilation_revision=item.compilation_revision,
                target_type="story_arc",
                coordinate_key=coordinate_key,
                candidate=rebound,
                original_digest=original_digest,
            ),
            original_digest,
            coordinate_key,
        )

    @classmethod
    def _canonical_chapter_candidate(
        cls,
        run: BlueprintRun,
        item: BlueprintChapterCandidateItem,
        story_bible: Any,
        formal_arc: Any,
    ) -> tuple[ChapterPlanCandidate, str, str]:
        if item.result is None or not isinstance(
            item.result.candidate,
            ChapterPlanCandidate,
        ):
            raise BlueprintRunConflictError(
                "Full-book acceptance requires ready Chapter candidate."
            )
        original = item.result.candidate
        original_digest = cls._candidate_digest(original)
        character_lookup = cls._candidate_character_lookup(
            run,
            story_bible,
        )
        location_lookup = cls._location_entity_lookup(story_bible)

        def resolve_character(reference: str, source: str) -> str:
            entity_id = character_lookup.get(
                cls._normalize(reference or "")
            )
            if entity_id is None:
                raise BlueprintRunConflictError(
                    "Chapter character cannot be aligned: "
                    f"{source}={reference}"
                )
            return entity_id

        pov_character_id = (
            resolve_character(
                original.pov_character_id,
                "pov_character_id",
            )
            if original.pov_character_id
            else None
        )
        scene_beats = []
        for beat_index, beat in enumerate(original.scene_beats):
            location_id = None
            if beat.location_id:
                location_id = location_lookup.get(
                    cls._normalize(beat.location_id)
                )
                if location_id is None:
                    raise BlueprintRunConflictError(
                        "Chapter location cannot be aligned: "
                        f"scene_beats[{beat_index}].location_id="
                        f"{beat.location_id}"
                    )
            scene_beats.append(
                beat.model_copy(
                    update={
                        "character_ids": [
                            resolve_character(
                                reference,
                                "scene_beats"
                                f"[{beat_index}].character_ids"
                                f"[{reference_index}]",
                            )
                            for reference_index, reference in enumerate(
                                beat.character_ids
                            )
                        ],
                        "location_id": location_id,
                    }
                )
            )
        coordinate_key = f"chapter:{item.chapter_number}"
        rebound = original.model_copy(
            update={
                "arc_id": formal_arc.arc_id,
                "pov_character_id": pov_character_id,
                "scene_beats": scene_beats,
            }
        )
        return (
            cls._full_book_accepted_candidate(
                run,
                compilation_revision=item.compilation_revision,
                target_type="chapter_plan",
                coordinate_key=coordinate_key,
                candidate=rebound,
                original_digest=original_digest,
            ),
            original_digest,
            coordinate_key,
        )

    @classmethod
    def _full_book_entity_matches(
        cls,
        entity: Any,
        *,
        run_id: str,
        compilation_revision: int,
        target_type: str,
        coordinate_key: str,
        candidate_digest: str,
    ) -> bool:
        marker = entity.metadata.get(
            cls._FULL_BOOK_ACCEPTANCE_METADATA_KEY
        )
        return marker == {
            "run_id": run_id,
            "compilation_revision": compilation_revision,
            "target_type": target_type,
            "coordinate_key": coordinate_key,
            "candidate_sha256": candidate_digest,
        }

    def _accept_full_book_story_arc(
        self,
        run: BlueprintRun,
        item: BlueprintArcCandidateItem,
        story_bible: Any,
        novel_plan: Any,
    ) -> tuple[Any, str, str]:
        candidate, digest, coordinate_key = (
            self._canonical_story_arc_candidate(
                run,
                item,
                story_bible,
            )
        )
        existing = [
            arc
            for arc in self.novel_service.list_story_arcs(
                run.novel_id,
                limit=10000,
            )
            if arc.volume_number == item.volume_number
            and arc.arc_number == item.arc_number
        ]
        if existing:
            arc = existing[0]
            if not self._full_book_entity_matches(
                arc,
                run_id=run.run_id,
                compilation_revision=item.compilation_revision,
                target_type="story_arc",
                coordinate_key=coordinate_key,
                candidate_digest=digest,
            ):
                raise BlueprintRunConflictError(
                    "Formal Story Arc coordinate already contains different "
                    f"content: {coordinate_key}"
                )
            return arc, digest, coordinate_key
        project = self.novel_service.get_project(run.novel_id)
        result = self.planner_service.accept(
            run.novel_id,
            PlannerAcceptRequest(
                target="story_arc",
                candidate=candidate,
                source_revisions=PlannerSourceRevisions(
                    project_revision=project.revision,
                    story_bible_revision=story_bible.revision,
                    novel_plan_revision=novel_plan.revision,
                ),
                volume_number=item.volume_number,
                arc_number=item.arc_number,
            ),
        )
        if result.story_arc is None:
            raise RuntimeError("Planner acceptance returned no Story Arc.")
        return result.story_arc, digest, coordinate_key

    def _accept_full_book_chapter(
        self,
        run: BlueprintRun,
        item: BlueprintChapterCandidateItem,
        story_bible: Any,
        novel_plan: Any,
        formal_arc: Any,
    ) -> tuple[Any, str, str]:
        candidate, digest, coordinate_key = (
            self._canonical_chapter_candidate(
                run,
                item,
                story_bible,
                formal_arc,
            )
        )
        existing = [
            chapter
            for chapter in self.novel_service.list_chapter_plans(
                run.novel_id,
                limit=100000,
            )
            if chapter.chapter_number == item.chapter_number
        ]
        if existing:
            chapter = existing[0]
            if not self._full_book_entity_matches(
                chapter,
                run_id=run.run_id,
                compilation_revision=item.compilation_revision,
                target_type="chapter_plan",
                coordinate_key=coordinate_key,
                candidate_digest=digest,
            ):
                raise BlueprintRunConflictError(
                    "Formal Chapter coordinate already contains different "
                    f"content: {coordinate_key}"
                )
            return chapter, digest, coordinate_key
        project = self.novel_service.get_project(run.novel_id)
        result = self.planner_service.accept(
            run.novel_id,
            PlannerAcceptRequest(
                target="chapter_plan",
                candidate=candidate,
                source_revisions=PlannerSourceRevisions(
                    project_revision=project.revision,
                    story_bible_revision=story_bible.revision,
                    novel_plan_revision=novel_plan.revision,
                    story_arc_revision=formal_arc.revision,
                ),
                arc_id=formal_arc.arc_id,
                chapter_number=item.chapter_number,
            ),
        )
        if result.chapter_plan is None:
            raise RuntimeError(
                "Planner acceptance returned no Chapter Plan."
            )
        return result.chapter_plan, digest, coordinate_key

    async def resume(
        self,
        novel_id: str,
        run_id: str,
        request: BlueprintRunControlRequest,
        *,
        author_design: str | None = None,
        direct_story_bible: bool = False,
        require_explicit_midpoints: bool = False,
    ) -> BlueprintRun:
        current = self.get(novel_id, run_id, request.user_id)
        self._assert_fresh(current)
        if direct_story_bible and author_design is None:
            raise BlueprintCandidateValidationError("Direct Story Bible generation requires a design.")
        if author_design is not None and (
            current.status != "pending_story_bible" or current.request.provider != "deepseek"
            or not delegated_author_layer_requirements(current.book_brief)
            or self.story_bible_grounding_reviewer is None
        ):
            raise BlueprintCandidateValidationError("Author design requires a delegated, reviewed Story Bible.")
        claimed, operation_id, stage = self.storage.claim_stage(
            novel_id,
            run_id,
            request.user_id,
            expected_revision=request.expected_revision,
        )
        result = None
        try:
            if stage == "story_bible":
                result = await self.story_bible_service.generate(
                    novel_id,
                    StoryBibleGenerateRequest(
                        instruction=self._compiled_instruction(
                            claimed,
                            target="story_bible",
                            include_rejected_seed=author_design is None,
                        ),
                        provider=claimed.request.provider,
                        model=claimed.request.model,
                        use_memory=claimed.request.use_memory,
                        reasoning_effort=(
                            "none" if direct_story_bible else claimed.request.reasoning_effort
                        ),
                        temperature=(
                            claimed.request.story_bible_temperature
                        ),
                        max_tokens=(
                            claimed.request.story_bible_max_tokens
                        ),
                    ),
                    **({"author_design": author_design} if author_design is not None else {}),
                )
                self._assert_story_bible_sources(claimed, result)
                if self.require_recurring_locations:
                    missing = self._unregistered_recurring_locations(result.candidate)
                    if missing:
                        raise BlueprintCandidateValidationError(
                            "Story Bible 时间线多次使用未登记地点：" + "、".join(missing[:6])
                            + "。保留原定行动，按实际场所补全 locations，或统一为已登记地点的原名。"
                            "不能删减事件或改借无关地点。"
                        )
                story_bible_violations = (
                    self._story_bible_constraint_violations(
                        claimed,
                        result.candidate,
                    )
                )
                if story_bible_violations:
                    label = (
                        "Story Bible author-layer identity conflict: "
                        if named_nickname_violations(claimed.book_brief, result.candidate)
                        else "Story Bible candidate violates Brief grounding: "
                    )
                    raise BlueprintCandidateValidationError(
                        label + " | ".join(story_bible_violations[:20])
                    )
                if self.story_bible_grounding_reviewer is not None:
                    brief_text = json.dumps(
                        claimed.book_brief.model_dump(mode="json"),
                        ensure_ascii=False,
                        separators=(",", ":"),
                    ) + "\n" + claimed.request.instruction
                    if (
                        is_evidence_sensitive_text(brief_text)
                        or requires_author_layer_resolution(
                            claimed.book_brief.model_dump(mode="json"),
                            claimed.request.instruction,
                        )
                    ):
                        review = (
                            await self.story_bible_grounding_reviewer.review(
                                user_id=claimed.user_id,
                                brief=claimed.book_brief,
                                candidate=result.candidate,
                                request=StoryBibleGenerateRequest(
                                    instruction=self._compiled_instruction(
                                        claimed,
                                        target="story_bible",
                                    ),
                                    provider=claimed.request.provider,
                                    model=claimed.request.model,
                                    use_memory=False,
                                    reasoning_effort=(
                                        claimed.request.reasoning_effort
                                    ),
                                    max_tokens=(
                                        claimed.request.story_bible_max_tokens
                                    ),
                                ),
                            )
                        )
                        if review.blocking:
                            findings = [
                                item.model_dump(mode="json")
                                for item in review.findings[:8]
                            ]
                            rejection = BlueprintCandidateValidationError(
                                "Story Bible candidate failed semantic "
                                "grounding review: "
                                + json.dumps(
                                    {
                                        "decision": review.decision,
                                        "findings": findings,
                                        "summary": review.summary,
                                    },
                                    ensure_ascii=False,
                                    separators=(",", ":"),
                                )
                            )
                            rejection.review_attempts = review.attempts
                            raise rejection
                        reviewed_metadata = dict(result.metadata)
                        reviewed_metadata["brief_grounding_review"] = (
                            review.model_dump(mode="json")
                        )
                        result = result.model_copy(
                            update={"metadata": reviewed_metadata}
                        )
                completed = self.storage.complete_stage(
                    novel_id,
                    run_id,
                    request.user_id,
                    operation_id=operation_id,
                    stage=stage,
                    result=result,
                )
            elif stage == "novel_plan":
                if claimed.story_bible_result is None:
                    raise BlueprintSourceStaleError(
                        "Blueprint Run has no Story Bible candidate."
                    )
                result = await self.planner_service.generate(
                    novel_id,
                    PlannerGenerateRequest(
                        target="novel_plan",
                        instruction=self._compiled_instruction(
                            claimed,
                            target="novel_plan",
                            fallback_chapter_word_count=self.outline_fallback_chapter_word_count,
                            require_explicit_midpoints=require_explicit_midpoints,
                        ),
                        provider=claimed.request.provider,
                        model=claimed.request.model,
                        use_memory=claimed.request.use_memory,
                        reasoning_effort=(
                            claimed.request.reasoning_effort
                        ),
                        temperature=(
                            claimed.request.novel_plan_temperature
                        ),
                        max_tokens=(
                            claimed.request.novel_plan_max_tokens
                        ),
                    ),
                    story_bible_candidate=(
                        claimed.story_bible_result.candidate
                    ),
                    source_author_instruction=claimed.request.instruction,
                )
                self._assert_novel_plan_sources(claimed, result)
                with_plan = claimed.model_copy(
                    update={"novel_plan_result": result}
                )
                grounding_violations = validate_novel_plan_grounding(
                    result.candidate,
                    story_bible=claimed.story_bible_result.candidate,
                    brief_context=(
                        getattr(claimed, "book_brief", None),
                        getattr(claimed.request, "instruction", ""),
                    ),
                )
                if grounding_violations:
                    raise BlueprintCandidateValidationError(
                        "Novel Plan candidate violates Brief grounding: "
                        + " | ".join(grounding_violations[:20])
                    )
                fallback = self.outline_fallback_chapter_word_count
                self._assert_candidate_relationships(with_plan, fallback_chapter_word_count=fallback)
                if alignment := FullBookBlueprintCompiler.volume_alignment_failure(
                    with_plan, fallback_chapter_word_count=fallback,
                ):
                    raise BlueprintCandidateValidationError(alignment)
                if require_explicit_midpoints:
                    errors = midpoint_violations(
                        claimed.book_brief, result.candidate, fallback_chapter_word_count=fallback,
                    )
                    if errors:
                        raise BlueprintCandidateValidationError(" | ".join(errors))
                coverage = self._coverage(with_plan)
                completed = self.storage.complete_stage(
                    novel_id,
                    run_id,
                    request.user_id,
                    operation_id=operation_id,
                    stage=stage,
                    result=result,
                    coverage=coverage,
                )
            else:
                raise ValueError(f"Unknown Blueprint stage: {stage}")
        except Exception as exc:
            rejected_candidate = None
            rejected_candidates = getattr(exc, "rejected_candidates", None)
            candidate = getattr(result, "candidate", None)
            if candidate is not None and hasattr(candidate, "model_dump"):
                rejected_candidate = candidate.model_dump(mode="json")
            self.storage.fail_stage(
                novel_id,
                run_id,
                request.user_id,
                operation_id=operation_id,
                stage=stage,
                error=str(exc),
                error_type=type(exc).__name__,
                rejected_candidate=rejected_candidate,
                rejected_candidates=(
                    rejected_candidates
                    if isinstance(rejected_candidates, list)
                    else None
                ),
                failure_class=getattr(exc, "failure_class", None),
                review_attempts=getattr(exc, "review_attempts", None),
            )
            raise
        return self._decorate(completed)

    def cancel(
        self,
        novel_id: str,
        run_id: str,
        request: BlueprintRunControlRequest,
    ) -> BlueprintRun:
        return self._decorate(
            self.storage.cancel(
                novel_id,
                run_id,
                request.user_id,
                expected_revision=request.expected_revision,
            )
        )

    def accept(
        self,
        novel_id: str,
        run_id: str,
        request: BlueprintAcceptRequest,
    ) -> BlueprintRun:
        current = self.get(novel_id, run_id, request.user_id)
        if current.revision != request.expected_revision:
            raise BlueprintRunConflictError(
                "Blueprint Run revision conflict: "
                f"expected={request.expected_revision}, "
                f"actual={current.revision}"
            )
        if current.status == "accepted":
            return current
        if current.status == "accepting_full_book":
            raise BlueprintRunConflictError(
                "Full-book acceptance is active; use the full-book "
                "acceptance endpoint."
            )
        if current.status == "ready":
            if current.coverage is None:
                raise BlueprintCoverageGateError(
                    "Blueprint coverage report is missing."
                )
            if (
                current.coverage.validator_version
                != self._COVERAGE_VALIDATOR_VERSION
            ):
                raise BlueprintCoverageGateError(
                    "Blueprint coverage report is outdated; explicit "
                    "revalidation is required."
                )
            if current.coverage.conflict_count:
                raise BlueprintCoverageGateError(
                    "Blueprint has conflicting author requirements."
                )
            if (
                current.coverage.unresolved_count
                and not request.confirm_unresolved_requirements
            ):
                raise BlueprintCoverageGateError(
                    "Blueprint has unresolved author requirements; "
                    "explicit confirmation is required."
                )
            story_bible_candidate = (
                current.story_bible_result.candidate
                if current.story_bible_result is not None
                else None
            )
            plan_candidate = (
                current.novel_plan_result.candidate
                if current.novel_plan_result is not None
                else None
            )
            story_bible_violations = (
                self._story_bible_constraint_violations(
                    current,
                    story_bible_candidate,
                )
                if story_bible_candidate is not None
                else ["Story Bible candidate is missing."]
            )
            if story_bible_violations:
                raise BlueprintCandidateValidationError(
                    "Story Bible candidate violates deterministic constraints: "
                    + " | ".join(story_bible_violations[:3])
                )
            plan_violations = (
                validate_novel_plan_grounding(
                    plan_candidate,
                    story_bible=story_bible_candidate,
                    brief_context=(
                        getattr(current, "book_brief", None),
                        getattr(current.request, "instruction", ""),
                    ),
                )
                if plan_candidate is not None
                and story_bible_candidate is not None
                else ["Novel Plan candidate is missing."]
            )
            if plan_violations:
                raise BlueprintCandidateValidationError(
                    "Novel Plan candidate violates Brief grounding: "
                    + " | ".join(plan_violations[:3])
                )

        for _ in range(2):
            claimed, operation_id, stage = self.storage.claim_acceptance(
                novel_id,
                run_id,
                request.user_id,
                expected_revision=current.revision,
            )
            try:
                if stage == "story_bible":
                    accepted = self._accept_story_bible(claimed)
                elif stage == "novel_plan":
                    accepted = self._accept_novel_plan(claimed)
                else:
                    raise ValueError(
                        "Unknown Blueprint acceptance stage: " + stage
                    )
                completed = self.storage.complete_acceptance(
                    novel_id,
                    run_id,
                    request.user_id,
                    operation_id=operation_id,
                    stage=stage,
                    accepted_revision=accepted.revision,
                )
            except Exception as exc:
                try:
                    self.storage.fail_acceptance(
                        novel_id,
                        run_id,
                        request.user_id,
                        operation_id=operation_id,
                        stage=stage,
                        error=str(exc),
                    )
                except BlueprintRunConflictError:
                    pass
                raise
            current = self._decorate(completed)
            if current.status == "accepted":
                return current

        raise RuntimeError(
            "Blueprint acceptance did not reach a terminal state."
        )

    def _persist_full_book_story_state_plan(
        self,
        run: BlueprintRun,
    ) -> None:
        artifact = run.full_book_compilation_artifact
        if artifact is None or artifact.compilation.global_director is None:
            raise BlueprintRunConflictError(
                "Accepted full-book Blueprint has no Global Director plan."
            )
        story_bible = self.novel_service.get_story_bible(run.novel_id)
        lookup = self._candidate_character_lookup(run, story_bible)
        canonical_director = self.canonicalize_director_characters(
            artifact.compilation.global_director, lookup,
        )
        self._story_state().persist_blueprint_plan(
            run.novel_id,
            run_id=run.run_id,
            compilation_revision=artifact.compilation_revision,
            director=canonical_director,
        )

    @classmethod
    def canonicalize_director_characters(cls, director: Any, lookup: dict[str, str]) -> Any:
        milestones = []
        for milestone in director.character_arc_milestones:
            entity_id = lookup.get(
                cls._normalize(milestone.character_id or "")
            )
            if entity_id is None:
                entity_id = lookup.get(
                    cls._normalize(milestone.character_name or "")
                )
            if entity_id is None:
                raise BlueprintRunConflictError(
                    "Global Director character cannot be aligned: "
                    f"{milestone.character_id or milestone.character_name}"
                )
            milestones.append(
                milestone.model_copy(
                    update={"character_id": entity_id}
                )
            )
        return director.model_copy(
            update={"character_arc_milestones": milestones}
        )

    def accept_full_book(
        self,
        novel_id: str,
        run_id: str,
        request: BlueprintFullBookAcceptRequest,
    ) -> BlueprintFullBookAcceptResult:
        current = self.get(novel_id, run_id, request.user_id)
        if current.revision != request.expected_revision:
            raise BlueprintRunConflictError(
                "Blueprint Run revision conflict: "
                f"expected={request.expected_revision}, "
                f"actual={current.revision}"
            )
        if current.full_book_acceptance_complete:
            self._persist_full_book_story_state_plan(current)
            return BlueprintFullBookAcceptResult(
                run=current,
                accepted_story_arc_count=(
                    current.accepted_story_arc_count
                ),
                accepted_chapter_plan_count=(
                    current.accepted_chapter_plan_count
                ),
            )
        report = self.validate_full_book_blueprint(
            novel_id,
            run_id,
            request.user_id,
        )
        if not report.acceptance_allowed:
            raise BlueprintCoverageGateError(
                "Full-book Blueprint hard gate failed: "
                f"errors={report.error_count}, "
                f"ready_arcs={report.ready_arc_count}/"
                f"{report.expected_arc_count}, ready_chapters="
                f"{report.ready_chapter_count}/"
                f"{report.expected_chapter_count}"
            )
        if (
            report.requires_unresolved_confirmation
            and not request.confirm_unresolved_requirements
        ):
            raise BlueprintCoverageGateError(
                "Full-book Blueprint has unresolved author requirements; "
                "explicit confirmation is required."
            )

        if not current.acceptance_complete:
            current = self.accept(
                novel_id,
                run_id,
                BlueprintAcceptRequest(
                    user_id=request.user_id,
                    expected_revision=current.revision,
                    confirm_unresolved_requirements=(
                        request.confirm_unresolved_requirements
                    ),
                ),
            )
        if current.status not in {"accepted", "accepting_full_book"}:
            raise BlueprintRunConflictError(
                "Full-book acceptance cannot continue from status: "
                f"{current.status}"
            )
        artifact = current.full_book_compilation_artifact
        if artifact is None:
            raise BlueprintRunConflictError(
                "Full-book compilation disappeared before acceptance."
            )
        claimed, operation_id = self.storage.claim_full_book_acceptance(
            novel_id,
            run_id,
            request.user_id,
            expected_revision=current.revision,
            compilation_revision=artifact.compilation_revision,
            source_candidate_revision=current.candidate_revision,
            lease_seconds=request.lease_seconds,
        )
        if operation_id is None:
            decorated = self._decorate(claimed)
            return BlueprintFullBookAcceptResult(
                run=decorated,
                accepted_story_arc_count=(
                    decorated.accepted_story_arc_count
                ),
                accepted_chapter_plan_count=(
                    decorated.accepted_chapter_plan_count
                ),
            )

        try:
            story_bible = self.novel_service.get_story_bible(novel_id)
            novel_plan = self.novel_service.get_novel_plan(novel_id)
            arc_items = sorted(
                (
                    item
                    for item in self.list_arc_candidates(
                        novel_id,
                        run_id,
                        request.user_id,
                        compilation_revision=artifact.compilation_revision,
                    )
                    if item.status == "ready"
                ),
                key=lambda item: (item.volume_number, item.arc_number),
            )
            formal_arcs: dict[tuple[int, int], Any] = {}
            for item in arc_items:
                formal_arc, digest, coordinate_key = (
                    self._accept_full_book_story_arc(
                        claimed,
                        item,
                        story_bible,
                        novel_plan,
                    )
                )
                formal_arcs[
                    (item.volume_number, item.arc_number)
                ] = formal_arc
                self.storage.record_full_book_acceptance_item(
                    novel_id,
                    run_id,
                    request.user_id,
                    operation_id=operation_id,
                    compilation_revision=artifact.compilation_revision,
                    target_type="story_arc",
                    coordinate_key=coordinate_key,
                    candidate_digest=digest,
                    authoritative_id=formal_arc.arc_id,
                    authoritative_revision=formal_arc.revision,
                )

            chapter_items = sorted(
                (
                    item
                    for item in self.list_chapter_candidates(
                        novel_id,
                        run_id,
                        request.user_id,
                        compilation_revision=artifact.compilation_revision,
                    )
                    if item.status == "ready"
                ),
                key=lambda item: item.chapter_number,
            )
            for item in chapter_items:
                formal_arc = formal_arcs.get(
                    (item.volume_number, item.arc_number)
                )
                if formal_arc is None:
                    raise BlueprintRunConflictError(
                        "Accepted Story Arc missing for Chapter: "
                        f"{item.chapter_number}"
                    )
                formal_chapter, digest, coordinate_key = (
                    self._accept_full_book_chapter(
                        claimed,
                        item,
                        story_bible,
                        novel_plan,
                        formal_arc,
                    )
                )
                self.storage.record_full_book_acceptance_item(
                    novel_id,
                    run_id,
                    request.user_id,
                    operation_id=operation_id,
                    compilation_revision=artifact.compilation_revision,
                    target_type="chapter_plan",
                    coordinate_key=coordinate_key,
                    candidate_digest=digest,
                    authoritative_id=formal_chapter.chapter_plan_id,
                    authoritative_revision=formal_chapter.revision,
                )
            completed = self.storage.finalize_full_book_acceptance(
                novel_id,
                run_id,
                request.user_id,
                operation_id=operation_id,
                compilation_revision=artifact.compilation_revision,
                expected_arc_count=artifact.compilation.arc_count,
                expected_chapter_count=artifact.compilation.chapter_count,
            )
            self._persist_full_book_story_state_plan(completed)
        except Exception as exc:
            try:
                self.storage.fail_full_book_acceptance(
                    novel_id,
                    run_id,
                    request.user_id,
                    operation_id=operation_id,
                    error=str(exc),
                )
            except BlueprintRunConflictError:
                pass
            raise
        decorated = self._decorate(completed)
        return BlueprintFullBookAcceptResult(
            run=decorated,
            accepted_story_arc_count=decorated.accepted_story_arc_count,
            accepted_chapter_plan_count=(
                decorated.accepted_chapter_plan_count
            ),
        )
