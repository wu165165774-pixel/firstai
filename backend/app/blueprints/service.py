from __future__ import annotations

import hashlib
import json
import unicodedata

from typing import TYPE_CHECKING, Any, Iterator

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
from app.story_bible_generation.schemas import (
    StoryBibleAcceptRequest,
    StoryBibleGenerateRequest,
    StoryBibleSourceRevisions,
)

from .compiler import FullBookBlueprintCompiler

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
    _COVERAGE_VALIDATOR_VERSION = "intent_polarity_v2"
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
    _NEGATION_MARKERS = (
        "不允许",
        "不包含",
        "不出现",
        "不使用",
        "不采用",
        "不需要",
        "不追求",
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
    ) -> None:
        self.storage = storage or BlueprintRunStorage()
        self.novel_service = novel_service or NovelProjectService()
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
                    "blueprint_author_edited": True,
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
    def _arc_batch_instruction(
        run: BlueprintRun,
        item: BlueprintArcCandidateItem,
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
        director = compilation.global_director
        director_context: dict[str, Any] = {}
        if director is not None:
            director_context = {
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
                    directive.model_dump(mode="json")
                    for directive in director.stage_directives
                    if not (
                        directive.target_chapter_end
                        < allocation.target_chapter_start
                        or directive.target_chapter_start
                        > allocation.target_chapter_end
                    )
                ],
                "plot_milestones": [
                    milestone.model_dump(mode="json")
                    for milestone in director.plot_milestones
                    if allocation.target_chapter_start
                    <= milestone.target_chapter
                    <= allocation.target_chapter_end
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
            ),
            "fixed_allocation": allocation.model_dump(mode="json"),
            "global_director": director_context,
            "author_instruction": run.request.instruction,
        }
        return json.dumps(
            payload,
            ensure_ascii=False,
            separators=(",", ":"),
        )[:16000]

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
                if item.status == "ready" and item.result is not None
            ]
            for item in claimed:
                try:
                    planner_request = PlannerGenerateRequest(
                        target="story_arc",
                        instruction=(
                            self._arc_batch_instruction(claimed_run, item)
                            + (
                                "\n作者本批补充："
                                + request.instruction.strip()
                                if request.instruction.strip()
                                else ""
                            )
                        )[:16000],
                        provider=run.request.provider,
                        model=run.request.model,
                        use_memory=False,
                        reasoning_effort=run.request.reasoning_effort,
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
                        existing_story_arc_candidates=prior_candidates[-24:],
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
                                beat_id
                                for directive in director.stage_directives
                                if not (
                                    directive.target_chapter_end
                                    < allocation.target_chapter_start
                                    or directive.target_chapter_start
                                    > allocation.target_chapter_end
                                )
                                for beat_id in (
                                    directive.required_plot_beat_ids
                                )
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
        ready_count = sum(item.status == "ready" for item in items)
        failed_count = sum(item.status == "failed" for item in items)
        return BlueprintArcBatchGenerateResult(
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
        if (
            not candidate.opening_state.strip()
            or not candidate.closing_state.strip()
            or candidate.opening_state.strip()
            == candidate.closing_state.strip()
            or len(candidate.scene_beats) < 2
        ):
            raise BlueprintCandidateValidationError(
                "Edited Chapter requires a state change and at least two "
                "scene beats."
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
                    "blueprint_author_edited": True,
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

    @staticmethod
    def _chapter_batch_instruction(
        run: BlueprintRun,
        item: BlueprintChapterCandidateItem,
        arc_candidate: StoryArcCandidate,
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
            director_context = {
                "mainline_goal": director.mainline_goal,
                "central_question": director.central_question,
                "stage_directive": stage.model_dump(mode="json"),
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
        payload = {
            "task": (
                "生成一个 Chapter Plan 候选，不写正文、不持久化。"
                "严格保持 candidate_arc_id、chapter_number、"
                "target_word_count；至少规划两个有因果变化的 scene beats。"
                "opening_state 与 closing_state 必须具体、非空且不同。"
            ),
            "fixed_allocation": allocation.model_dump(mode="json"),
            "candidate_arc_id": item.candidate_arc_id,
            "story_arc_candidate": arc_candidate.model_dump(mode="json"),
            "global_director": director_context,
            "author_instruction": run.request.instruction,
        }
        return json.dumps(
            payload,
            ensure_ascii=False,
            separators=(",", ":"),
        )[:16000]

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
                if item.status == "ready" and item.result is not None
            ]
            for item in claimed:
                coordinate = (item.volume_number, item.arc_number)
                arc_result = ready_arcs[coordinate].result
                assert arc_result is not None
                arc_candidate = arc_result.candidate
                assert isinstance(arc_candidate, StoryArcCandidate)
                try:
                    planner_request = PlannerGenerateRequest(
                        target="chapter_plan",
                        instruction=(
                            self._chapter_batch_instruction(
                                claimed_run,
                                item,
                                arc_candidate,
                            )
                            + (
                                "\n作者本批补充："
                                + request.instruction.strip()
                                if request.instruction.strip()
                                else ""
                            )
                        )[:16000],
                        provider=run.request.provider,
                        model=run.request.model,
                        use_memory=False,
                        reasoning_effort=run.request.reasoning_effort,
                        temperature=run.request.novel_plan_temperature,
                        max_tokens=min(
                            max(run.request.novel_plan_max_tokens, 3200),
                            32000,
                        ),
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
                        nearby_chapter_plan_candidates=prior_candidates[-12:],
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
                    if (
                        not candidate.opening_state.strip()
                        or not candidate.closing_state.strip()
                        or candidate.opening_state.strip()
                        == candidate.closing_state.strip()
                    ):
                        raise BlueprintCandidateValidationError(
                            "Chapter candidate must change concrete state."
                        )
                    if len(candidate.scene_beats) < 2:
                        raise BlueprintCandidateValidationError(
                            "Chapter candidate requires at least two scene "
                            "beats."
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
        ready_count = sum(item.status == "ready" for item in items)
        failed_count = sum(item.status == "failed" for item in items)
        return BlueprintChapterBatchGenerateResult(
            run=decorated,
            items=items,
            claimed_count=len(claimed),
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
            if (
                not candidate.opening_state.strip()
                or not candidate.closing_state.strip()
                or candidate.opening_state.strip()
                == candidate.closing_state.strip()
                or len(candidate.scene_beats) < 2
            ):
                issue(
                    "error",
                    "chapter_state_or_scene_gate_failed",
                    path,
                    "Chapter requires state change and at least two scenes.",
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
            ready_chapters[item.chapter_number] = item

        missing_chapters = sorted(
            set(expected_chapters) - set(ready_chapters)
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
                all_coordinates_ready and error_count == 0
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
        task = (
            "生成完整 Story Bible 候选，覆盖世界、人物、地点、规则、"
            "主题与因果时间线。不要生成正文或 entity_id。"
            if target == "story_bible"
            else (
                "基于本 Blueprint Run 中尚未接受的 Story Bible candidate，"
                "生成完整 Novel Plan 候选，覆盖核心冲突、人物弧、分卷、"
                "主线节拍与结局方向。不要假装任何候选已经持久化。"
            )
        )
        text = (
            f"{task}\n冻结 Book Brief："
            + json.dumps(
                brief,
                ensure_ascii=False,
                separators=(",", ":"),
            )
        )
        if run.request.instruction.strip():
            text += "\n作者补充指令：" + run.request.instruction.strip()
        return text[:16000]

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
    def _requirement_semantics(cls, requirement: str) -> tuple[str, str]:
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

            matches: list[dict[str, Any]] = []
            requirement_compact = cls._semantic_text(requirement)
            if len(subject) >= 2:
                for path, text in searchable:
                    compact = cls._semantic_text(text)
                    offset = 0
                    while len(matches) < 20:
                        position = compact.find(subject, offset)
                        if position < 0:
                            break
                        before = compact[max(0, position - 12) : position]
                        after = compact[
                            position + len(subject) :
                            position + len(subject) + 12
                        ]
                        reversed_negation = any(
                            marker in before
                            for marker in cls._NEGATION_REVERSALS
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
                        )
                        matches.append(
                            {
                                "path": path,
                                "excerpt": " ".join(text.split())[:240],
                                "negated": negated,
                                "exact": (
                                    bool(requirement_compact)
                                    and requirement_compact in compact
                                ),
                            }
                        )
                        offset = position + max(len(subject), 1)
                    if len(matches) >= 20:
                        break

            if intent == "forbid":
                conflicting = [item for item in matches if not item["negated"]]
                supporting = [item for item in matches if item["negated"]]
            else:
                conflicting = [item for item in matches if item["negated"]]
                supporting = [item for item in matches if not item["negated"]]

            if conflicting:
                status = "conflict"
                selected = conflicting
                detail = (
                    "Candidate evidence contradicts the parsed author "
                    f"intent for subject: {subject}."
                )
            elif supporting:
                status = "covered"
                selected = supporting
                detail = (
                    "Deterministic intent and polarity evidence found for "
                    f"subject: {subject}."
                )
            else:
                status = "unresolved"
                selected = []
                detail = (
                    "No deterministic intent/polarity evidence; absence or "
                    "semantic paraphrase still requires review."
                )

            evidence_paths: list[str] = []
            evidence_excerpts: list[str] = []
            for match in selected:
                if match["path"] in evidence_paths:
                    continue
                evidence_paths.append(match["path"])
                evidence_excerpts.append(match["excerpt"])
            validation_method = "none"
            if selected:
                validation_method = (
                    "exact_text"
                    if any(match["exact"] for match in selected)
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
    def _assert_candidate_relationships(cls, run: BlueprintRun) -> None:
        if run.story_bible_result is None or run.novel_plan_result is None:
            return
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

        for beat_index, beat in enumerate(novel_plan.main_plot):
            for reference_index, reference in enumerate(
                beat.character_ids
            ):
                normalized = cls._normalize(reference)
                if (
                    normalized not in character_lookup
                    and normalized not in arc_aliases
                ):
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
        fields = type(candidate).model_fields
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
        return cls._canonical_json(entity_payload) == cls._canonical_json(
            candidate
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
        lookup = cls._character_entity_lookup(story_bible)
        if run.novel_plan_result is None or not isinstance(
            run.novel_plan_result.candidate,
            NovelPlanCandidate,
        ):
            return lookup
        original = run.novel_plan_result.candidate
        canonical = cls._canonical_novel_plan_candidate(run, story_bible)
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
    ) -> BlueprintRun:
        current = self.get(novel_id, run_id, request.user_id)
        self._assert_fresh(current)
        claimed, operation_id, stage = self.storage.claim_stage(
            novel_id,
            run_id,
            request.user_id,
            expected_revision=request.expected_revision,
        )
        try:
            if stage == "story_bible":
                result = await self.story_bible_service.generate(
                    novel_id,
                    StoryBibleGenerateRequest(
                        instruction=self._compiled_instruction(
                            claimed,
                            target="story_bible",
                        ),
                        provider=claimed.request.provider,
                        model=claimed.request.model,
                        use_memory=claimed.request.use_memory,
                        reasoning_effort=(
                            claimed.request.reasoning_effort
                        ),
                        temperature=(
                            claimed.request.story_bible_temperature
                        ),
                        max_tokens=(
                            claimed.request.story_bible_max_tokens
                        ),
                    ),
                )
                self._assert_story_bible_sources(claimed, result)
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
                )
                self._assert_novel_plan_sources(claimed, result)
                with_plan = claimed.model_copy(
                    update={"novel_plan_result": result}
                )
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
            self.storage.fail_stage(
                novel_id,
                run_id,
                request.user_id,
                operation_id=operation_id,
                stage=stage,
                error=str(exc),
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
        director = artifact.compilation.global_director
        milestones = []
        for milestone in director.character_arc_milestones:
            entity_id = lookup.get(
                self._normalize(milestone.character_id or "")
            )
            if entity_id is None:
                entity_id = lookup.get(
                    self._normalize(milestone.character_name or "")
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
        canonical_director = director.model_copy(
            update={"character_arc_milestones": milestones}
        )
        self._story_state().persist_blueprint_plan(
            run.novel_id,
            run_id=run.run_id,
            compilation_revision=artifact.compilation_revision,
            director=canonical_director,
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
