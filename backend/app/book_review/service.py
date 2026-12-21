from __future__ import annotations

import hashlib
import json
import re

from datetime import datetime, timezone
from typing import Any

from app.chapter_length import character_count, review_tolerance
from app.manuscripts.service import ManuscriptService
from app.manuscripts.storage import ManuscriptStorage
from app.novels.service import NovelProjectService
from app.novels.storage import NovelProjectNotFoundError
from app.story_state.service import StoryStateService
from app.story_state.storage import StoryStateNotFoundError
from app.workflows.continuity_sources import (
    playback_period_change, quoted_count_conflict, registered_slot_change, visible_operation_conflict,
)
from app.workflows.quality_evidence import (
    MINIMUM_DIMENSION,
    MINIMUM_OVERALL,
    chapter_quality_evidence,
)
from app.workflows.storage import WorkflowRunStorage

from .finding_storage import BookReviewFindingStorage
from .finding_storage import (
    BookReviewFindingConflictError,
    BookReviewFindingNotFoundError,
)
from .schemas import (
    BookReview,
    BookReviewArc,
    BookReviewChapter,
    BookReviewFinding,
    BookReviewStoryState,
    BookReviewSummary,
)


REPETITION_MIN_CHARACTERS = 80


class BookReviewRevisionConflictError(RuntimeError):
    pass


class BookReviewService:
    """Build a deterministic book health report without writing authority."""

    def __init__(
        self,
        novel_service: NovelProjectService | None = None,
        manuscript_service: ManuscriptService | None = None,
        workflow_storage: WorkflowRunStorage | None = None,
        story_state_service: StoryStateService | None = None,
        finding_storage: BookReviewFindingStorage | None = None,
    ) -> None:
        self.novel_service = novel_service or NovelProjectService()
        if manuscript_service is None:
            manuscript_storage = ManuscriptStorage(
                self.novel_service.storage.db_path
            )
            manuscript_service = ManuscriptService(
                manuscript_storage,
                workflow_storage or WorkflowRunStorage(),
            )
        self.manuscript_service = manuscript_service
        self.workflow_storage = workflow_storage or (
            manuscript_service.workflow_storage
        )
        self.story_state_service = story_state_service or StoryStateService(
            manuscript_storage=ManuscriptStorage(
                self.novel_service.storage.db_path
            ),
            novel_service=self.novel_service,
        )
        self.finding_storage = finding_storage or BookReviewFindingStorage(
            self.novel_service.storage.db_path
        )

    @staticmethod
    def _finding(
        code: str,
        path: str,
        severity: str,
        message: str,
        *,
        observed: Any = None,
        expected: Any = None,
        blocking: bool = False,
    ) -> BookReviewFinding:
        return BookReviewFinding(
            code=code,
            path=path,
            severity=severity,  # type: ignore[arg-type]
            message=message,
            observed=observed,
            expected=expected,
            blocking=blocking,
        )

    @staticmethod
    def _normalized(value: str) -> str:
        return re.sub(r"\s+", "", value or "")

    @classmethod
    def _duplicate_pairs(
        cls,
        contents: dict[int, str],
    ) -> list[str]:
        """Find exact repeated paragraph blocks across accepted chapters."""
        seen: dict[str, int] = {}
        duplicates: set[str] = set()
        for chapter_number in sorted(contents):
            paragraphs = re.split(r"\n\s*\n", contents[chapter_number])
            for paragraph in paragraphs:
                normalized = cls._normalized(paragraph)
                if len(normalized) < REPETITION_MIN_CHARACTERS:
                    continue
                previous = seen.get(normalized)
                if previous is not None and previous != chapter_number:
                    first, second = sorted((previous, chapter_number))
                    duplicates.add(f"{first}:{second}:{len(normalized)}")
                else:
                    seen[normalized] = chapter_number
        return sorted(duplicates)

    @staticmethod
    def _snapshot_token(
        project: Any,
        bible: Any,
        plan: Any,
        arcs: list[Any],
        chapter_plans: list[Any],
        manuscripts: list[Any],
        accepted: list[tuple[Any, Any]],
    ) -> str:
        payload = {
            "project": [project.novel_id, project.revision],
            "story_bible": bible.revision,
            "novel_plan": [plan.revision, plan.is_stale],
            "arcs": [[item.arc_id, item.revision, item.is_stale] for item in arcs],
            "chapter_plans": [
                [item.chapter_plan_id, item.revision, item.is_stale]
                for item in chapter_plans
            ],
            "manuscripts": [
                [item.manuscript_chapter_id, item.revision, item.accepted_revision]
                for item in manuscripts
            ],
            "accepted": [
                [chapter.chapter_number, revision.revision, revision.content_hash]
                for chapter, revision in accepted
            ],
        }
        return hashlib.sha256(
            json.dumps(
                payload,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()

    @staticmethod
    def _finding_evidence_digest(finding: BookReviewFinding) -> str:
        evidence = {
            "message": finding.message,
            "observed": finding.observed,
            "expected": finding.expected,
            "blocking": finding.blocking,
        }
        return hashlib.sha256(
            json.dumps(
                evidence,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()

    def _accepted_source_matches_current_plan(
        self, novel_id: str, accepted: Any, plan: Any, arc: Any
    ) -> bool:
        """Accept a superseded source only when its immutable chapter contract survives.

        Later arc-wide replanning can refresh a chapter's source revisions without
        changing that chapter.  The original plan and arc must still exist and
        agree with the accepted revision; missing or changed chapter content
        remains a blocking mismatch.
        """
        if (
            accepted.source_chapter_plan_id != plan.chapter_plan_id
            or accepted.source_story_arc_id != plan.arc_id
            or arc is None
            or accepted.source_chapter_plan_revision > plan.revision
            or accepted.source_story_arc_revision > arc.revision
        ):
            return False
        if (
            accepted.source_chapter_plan_revision == plan.revision
            and accepted.source_story_arc_revision == arc.revision
        ):
            return True
        try:
            original_plan = self.novel_service.get_chapter_plan_revision(
                novel_id, plan.chapter_plan_id,
                accepted.source_chapter_plan_revision,
            ).snapshot
            original_arc = self.novel_service.get_story_arc_revision(
                novel_id, plan.arc_id,
                accepted.source_story_arc_revision,
            ).snapshot
        except (NovelProjectNotFoundError, ValueError):
            return False
        if (
            original_plan.arc_id != plan.arc_id
            or original_plan.chapter_number != plan.chapter_number
            or original_plan.source_story_arc_revision
            != accepted.source_story_arc_revision
            or original_arc.volume_number != arc.volume_number
            or original_arc.arc_number != arc.arc_number
        ):
            return False
        chapter_contract = (
            "title", "objective", "summary", "pov_character_id",
            "pov_character_name", "opening_state", "closing_state",
            "conflict", "reveal", "hook", "scene_beats",
            "continuity_dependencies",
        )
        if any(
            getattr(original_plan, field) != getattr(plan, field)
            for field in chapter_contract
        ):
            return False
        # This marker records a source-only refresh; all creative metadata
        # remains part of the chapter contract.
        def creative_metadata(value: Any) -> dict[str, Any]:
            return {
                key: item for key, item in value.items()
                if key != "source_revision_refresh_round"
            }
        return creative_metadata(original_plan.metadata) == creative_metadata(plan.metadata)

    def review(
        self,
        novel_id: str,
        *,
        expected_project_revision: int | None = None,
    ) -> BookReview:
        project = self.novel_service.get_project(novel_id)
        if (
            expected_project_revision is not None
            and project.revision != expected_project_revision
        ):
            raise BookReviewRevisionConflictError(
                "Novel Project revision changed while the book review was requested: "
                f"expected={expected_project_revision}, current={project.revision}."
            )
        bible = self.novel_service.get_story_bible(novel_id)
        novel_plan = self.novel_service.get_novel_plan(novel_id)
        arcs = self.novel_service.list_story_arcs(
            novel_id,
            limit=1_000_000,
        )
        arcs.sort(key=lambda item: (item.volume_number, item.arc_number, item.arc_id))
        chapter_plans = self.novel_service.list_chapter_plans(
            novel_id,
            limit=1_000_000,
        )
        chapter_plans.sort(key=lambda item: (item.chapter_number, item.chapter_plan_id))
        manuscripts = self.manuscript_service.list_chapters(
            novel_id,
            limit=1_000_000,
        )
        manuscript_by_number = {item.chapter_number: item for item in manuscripts}
        findings: list[BookReviewFinding] = []
        if novel_plan.is_stale:
            findings.append(self._finding(
                "novel_plan_stale", "novel_plan.is_stale", "critical",
                "Novel Plan 来源修订已过期，不能冻结为当前书籍版本。",
                observed=True, expected=False, blocking=True,
            ))
        for arc in arcs:
            if arc.is_stale:
                findings.append(self._finding(
                    "story_arc_stale",
                    f"arcs[{arc.arc_id}].is_stale",
                    "critical",
                    "Story Arc 来源修订已过期。",
                    observed=True,
                    expected=False,
                    blocking=True,
                ))
        if not chapter_plans:
            findings.append(self._finding(
                "chapter_plans_missing", "chapters", "critical",
                "当前 Novel 没有 Chapter Plan，尚未具备可审阅的书籍结构。",
                observed=0, expected="至少 1 个", blocking=True,
            ))

        chapter_reports: list[BookReviewChapter] = []
        accepted_pairs: list[tuple[Any, Any]] = []
        accepted_contents: dict[int, str] = {}
        dependencies_by_chapter = {item.chapter_number: item.continuity_dependencies for item in chapter_plans}
        missing: list[int] = []
        quality_missing: list[int] = []
        review_required_chapters: list[int] = []
        quality_values: dict[str, list[float]] = {}
        target_total = 0
        actual_total = 0
        stale_count = int(novel_plan.is_stale)
        arc_totals: dict[str, dict[str, int]] = {
            arc.arc_id: {
                "planned": 0,
                "accepted": 0,
                "target": 0,
                "actual": 0,
            }
            for arc in arcs
        }

        arc_by_id = {arc.arc_id: arc for arc in arcs}
        for plan in chapter_plans:
            target = int(plan.target_word_count or 0)
            target_total += target
            arc_totals.setdefault(plan.arc_id, {"planned": 0, "accepted": 0, "target": 0, "actual": 0})
            arc_totals[plan.arc_id]["planned"] += 1
            arc_totals[plan.arc_id]["target"] += target
            if plan.is_stale:
                stale_count += 1
                findings.append(self._finding(
                    "chapter_plan_stale",
                    f"chapters[{plan.chapter_number}].plan_is_stale",
                    "critical",
                    "Chapter Plan 来源修订已过期。",
                    observed=True,
                    expected=False,
                    blocking=True,
                ))
            manuscript = manuscript_by_number.get(plan.chapter_number)
            accepted = None
            if manuscript is not None:
                accepted = self.manuscript_service.get_chapter(
                    novel_id, manuscript.manuscript_chapter_id
                ).accepted
            is_accepted = bool(accepted and accepted.is_accepted)
            if not is_accepted:
                missing.append(plan.chapter_number)
            # Chapter length contracts and the generation quality gate count
            # non-whitespace characters, not layout whitespace/newlines.
            actual = character_count(accepted.content) if accepted else 0
            actual_total += actual
            if is_accepted:
                accepted_pairs.append((manuscript, accepted))
                accepted_contents[plan.chapter_number] = accepted.content
                arc_totals[plan.arc_id]["accepted"] += 1
                arc_totals[plan.arc_id]["actual"] += actual
            workflow_id = accepted.source_workflow_run_id if accepted else None
            evidence = chapter_quality_evidence(
                self.workflow_storage, workflow_id, accepted.quality_scores if accepted else {},
            )
            vector = evidence.vector
            failures = evidence.failures
            finding_count = evidence.finding_count
            chapter_review = evidence.review_required
            if is_accepted and not evidence.complete:
                quality_missing.append(plan.chapter_number)
                chapter_review = True
            if is_accepted:
                for key, value in vector.items():
                    threshold = MINIMUM_OVERALL if key == "overall" else MINIMUM_DIMENSION
                    if value < threshold:
                        chapter_review = True
                        findings.append(self._finding(
                            "chapter_quality_dimension_below_threshold",
                            f"chapters[{plan.chapter_number}].quality_vector.{key}",
                            "major",
                            f"accepted 章节 {key} 低于书级验收门槛，不能由其他章节的高分抵消。",
                            observed=value, expected=threshold,
                        ))
            for key, value in vector.items():
                quality_values.setdefault(key, []).append(value)
            if chapter_review:
                findings.append(self._finding(
                    "chapter_review_required",
                    f"chapters[{plan.chapter_number}].quality",
                    "major",
                    "accepted 章节的 Workflow 或委员会结果仍要求复核。",
                    observed={"workflow_status": evidence.workflow_status, "decision": evidence.decision},
                    expected="pass",
                ))
            if is_accepted and not self._accepted_source_matches_current_plan(
                novel_id, accepted, plan, arc_by_id.get(plan.arc_id)
            ):
                findings.append(self._finding(
                    "accepted_source_mismatch",
                    f"chapters[{plan.chapter_number}].accepted",
                    "critical",
                    "accepted Manuscript 并非当前 Chapter Plan/Story Arc 修订的产物。",
                    observed={"chapter_plan_id": accepted.source_chapter_plan_id, "chapter_plan_revision": accepted.source_chapter_plan_revision, "story_arc_id": accepted.source_story_arc_id, "story_arc_revision": accepted.source_story_arc_revision},
                    expected={"chapter_plan_id": plan.chapter_plan_id, "chapter_plan_revision": plan.revision, "story_arc_id": plan.arc_id, "story_arc_revision": self._arc_revision(arcs, plan.arc_id)},
                    blocking=True,
                ))
            if is_accepted and target:
                delta = actual - target
                threshold = review_tolerance(target)
                if abs(delta) > threshold:
                    chapter_review = True
                    findings.append(self._finding(
                        "chapter_word_count_out_of_range",
                        f"chapters[{plan.chapter_number}].actual_word_count",
                        "moderate",
                        "accepted 章节实际字数偏离目标超过 20%（且超过 100 字）。",
                        observed=actual,
                        expected=target,
                    ))
            if is_accepted:
                if count_error := quoted_count_conflict(accepted.content):
                    chapter_review = True
                    findings.append(self._finding(
                        "quoted_character_count",
                        f"chapters[{plan.chapter_number}].quotation",
                        "moderate",
                        f"第{count_error['paragraph']}段的引文字数与原文不符，核对“{count_error['excerpt']}”。"
                        "保留准确的原话，避免无意义的字数说明。",
                        expected=count_error["actual"], observed=count_error,
                    ))
                conflict = visible_operation_conflict(
                    (beat.summary for beat in plan.scene_beats), accepted.content,
                )
                if conflict:
                    required, observed = conflict
                    chapter_review = True
                    findings.append(self._finding(
                        "visible_device_operation",
                        f"chapters[{plan.chapter_number}].device_visibility",
                        "major",
                        f"第{observed['paragraph']}段的设备操作位置与章纲的避开视线要求冲突。"
                        "核对谁能看见操作过程与屏幕，以及能否听见声音。",
                        expected=required, observed=observed,
                    ))
                playback = playback_period_change(plan.continuity_dependencies, accepted_contents, plan.chapter_number)
                if playback:
                    earlier, later = playback
                    chapter_review = True
                    findings.append(self._finding(
                        "single_playback_period_changed",
                        f"chapters[{plan.chapter_number}].playback",
                        "major",
                        f"章纲明确承接前章的一次播放。前章第{earlier['paragraph']}段登记在{earlier['period']}，"
                        f"本章第{later['paragraph']}段回顾时却写成{later['period']}。请核查时间、行程与后续约定。",
                        expected=earlier, observed=later,
                    ))
                change = registered_slot_change(
                    plan.continuity_dependencies, accepted_contents, plan.chapter_number,
                    previous_dependencies=dependencies_by_chapter.get(plan.chapter_number - 1, ()),
                )
                if change:
                    earlier, later = change
                    chapter_review = True
                    findings.append(self._finding(
                        "registered_schedule_changed",
                        f"chapters[{plan.chapter_number}].schedule",
                        "major",
                        f"章纲要求沿用已登记场次。第{earlier['chapter']}章第{earlier['paragraph']}段"
                        f"为{earlier['slot']}，本章第{later['paragraph']}段为{later['slot']}。"
                        "请核对是否同场、是否有改期依据及通知，保留实际登记与口头约定的区别。",
                        expected=earlier, observed=later,
                    ))
            if chapter_review:
                review_required_chapters.append(plan.chapter_number)
            chapter_reports.append(BookReviewChapter(
                chapter_number=plan.chapter_number,
                title=plan.title,
                chapter_plan_id=plan.chapter_plan_id,
                chapter_plan_revision=plan.revision,
                arc_id=plan.arc_id,
                volume_number=plan.volume_number,
                arc_number=plan.arc_number,
                plan_is_stale=plan.is_stale,
                target_word_count=target,
                manuscript_chapter_id=manuscript.manuscript_chapter_id if manuscript else None,
                accepted_revision=accepted.revision if accepted else None,
                accepted=is_accepted,
                actual_word_count=actual,
                word_count_delta=actual - target,
                quality_vector=vector,
                workflow_status=evidence.workflow_status,
                committee_decision=evidence.decision,
                critic_failures=failures,
                committee_findings_count=finding_count,
                review_required=chapter_review,
            ))

        if missing:
            findings.append(self._finding(
                "accepted_chapters_incomplete",
                "summary.missing_acceptance_chapters",
                "critical",
                "书籍仍有 Chapter Plan 没有 accepted Manuscript。",
                observed=missing,
                expected="全部 Chapter Plan 均 accepted",
                blocking=True,
            ))
        numbers = [item.chapter_number for item in chapter_plans]
        contiguous = numbers == list(range(1, len(numbers) + 1)) if numbers else True
        if not contiguous:
            findings.append(self._finding(
                "chapter_sequence_gap",
                "chapters",
                "critical",
                "Chapter Plan 不是从第 1 章开始的连续序列。",
                observed=numbers,
                expected="[1..N]",
                blocking=True,
            ))
        if project.target_word_count and target_total:
            delta = target_total - project.target_word_count
            threshold = review_tolerance(project.target_word_count)
            if abs(delta) > threshold:
                findings.append(self._finding(
                    "planned_book_word_count_mismatch",
                    "summary.planned_word_count",
                    "major",
                    "Chapter Plan 总字数与 Book Brief 目标偏离超过 20%（且超过 100 字）。",
                    observed=target_total,
                    expected=project.target_word_count,
                ))
        if quality_missing:
            findings.append(self._finding(
                "quality_evidence_missing",
                "summary.quality_missing_chapters",
                "major",
                "accepted 章节缺少委员会或质量向量证据。",
                observed=quality_missing,
                expected="每个 accepted 章节均有质量证据",
            ))
        for key, values in sorted(quality_values.items()):
            average = sum(values) / len(values)
            threshold = MINIMUM_OVERALL if key == "overall" else MINIMUM_DIMENSION
            if average < threshold:
                findings.append(self._finding(
                    "book_quality_dimension_below_threshold",
                    f"summary.quality_vector.{key}",
                    "major",
                    f"书级 {key} 平均分低于自动冻结门槛。",
                    observed=round(average, 4),
                    expected=threshold,
                ))

        duplicate_pairs = self._duplicate_pairs(accepted_contents)
        if duplicate_pairs:
            findings.append(self._finding(
                "cross_chapter_exact_repetition",
                "summary.duplicate_chapter_pairs",
                "major",
                "accepted 章节之间存在 80 个以上非空白字符的完全重复段落。",
                observed=duplicate_pairs,
                expected=[],
            ))

        # Future plans cannot make a setup overdue in the current manuscript.
        # Missing acceptances still block freezing independently.
        as_of = max((item.chapter_number for item in chapter_reports if item.accepted), default=1)
        try:
            obligation = self.story_state_service.obligation_report(
                novel_id, as_of_chapter=as_of
            )
            story_state = BookReviewStoryState(
                status="available",
                plan_revision=obligation.plan_revision,
                snapshot_revision=obligation.snapshot_revision,
                as_of_chapter=obligation.as_of_chapter,
                through_chapter=obligation.through_chapter,
                due_count=obligation.due_count,
                overdue_count=obligation.overdue_count,
                issues=obligation.issues,
            )
        except StoryStateNotFoundError:
            story_state = BookReviewStoryState(status="no_plan")
        if story_state.overdue_count:
            findings.append(self._finding(
                "story_state_obligations_overdue",
                "story_state.overdue_count",
                "major",
                "Story State 义务已越过兑现或收束窗口。",
                observed=story_state.overdue_count,
                expected=0,
            ))
        if story_state.due_count:
            findings.append(self._finding(
                "story_state_obligations_due",
                "story_state.due_count",
                "minor",
                "Story State 义务已进入当前书籍的计划窗口。",
                observed=story_state.due_count,
                expected=0,
            ))

        quality_vector = {
            key: round(sum(values) / len(values), 4)
            for key, values in sorted(quality_values.items())
            if values
        }
        summary = BookReviewSummary(
            planned_chapters=len(chapter_plans),
            accepted_chapters=len(chapter_plans) - len(missing),
            completion_ratio=(
                round((len(chapter_plans) - len(missing)) / len(chapter_plans), 4)
                if chapter_plans
                else 0.0
            ),
            missing_acceptance_chapters=missing,
            accepted_sequence_contiguous=contiguous,
            planned_word_count=target_total,
            accepted_word_count=actual_total,
            word_count_delta=actual_total - target_total,
            quality_vector=quality_vector,
            quality_evaluated_chapters=len(chapter_plans) - len(quality_missing) - len(missing),
            quality_missing_chapters=quality_missing,
            review_required_chapters=review_required_chapters,
            duplicate_chapter_pairs=duplicate_pairs,
            stale_plan_count=stale_count,
            story_state_due_count=story_state.due_count,
            story_state_overdue_count=story_state.overdue_count,
        )
        arc_reports: list[BookReviewArc] = []
        for arc in arcs:
            totals = arc_totals.get(arc.arc_id, {"planned": 0, "accepted": 0, "target": 0, "actual": 0})
            arc_findings = [
                item for item in chapter_reports if item.arc_id == arc.arc_id
            ]
            if arc.is_stale or any(item.plan_is_stale for item in arc_findings):
                arc_status: str = "not_ready"
            elif any(item.review_required for item in arc_findings):
                arc_status = "review_required"
            elif totals["planned"] != totals["accepted"]:
                arc_status = "not_ready"
            else:
                arc_status = "pass"
            arc_reports.append(BookReviewArc(
                arc_id=arc.arc_id,
                volume_number=arc.volume_number,
                arc_number=arc.arc_number,
                title=arc.title,
                arc_revision=arc.revision,
                arc_is_stale=arc.is_stale,
                planned_chapters=totals["planned"],
                accepted_chapters=totals["accepted"],
                target_word_count=totals["target"],
                actual_word_count=totals["actual"],
                status=arc_status,  # type: ignore[arg-type]
            ))
        blocking = any(item.blocking for item in findings)
        status = "not_ready" if blocking else ("review_required" if findings else "pass")
        token = self._snapshot_token(
            project,
            bible,
            novel_plan,
            arcs,
            chapter_plans,
            manuscripts,
            accepted_pairs,
        )
        # Finding identity is revision-bound and deterministic.  Handling is
        # loaded from a separate append-only ledger; the machine evidence and
        # the resulting status remain authoritative and immutable here.
        current_findings: list[BookReviewFinding] = []
        for finding in findings:
            evidence_digest = self._finding_evidence_digest(finding)
            finding_id = "finding_" + hashlib.sha256(
                f"{token}:{finding.code}:{finding.path}:{evidence_digest}".encode(
                    "utf-8"
                )
            ).hexdigest()[:32]
            current_findings.append(finding.model_copy(update={"finding_id": finding_id}))
        current_findings = self.finding_storage.overlay(current_findings)
        stale_findings = self.finding_storage.list_stale(novel_id, token)

        return BookReview(
            novel_id=novel_id,
            project_revision=project.revision,
            story_bible_revision=bible.revision,
            novel_plan_revision=novel_plan.revision,
            novel_plan_is_stale=novel_plan.is_stale,
            status=status,  # type: ignore[arg-type]
            generated_at=datetime.now(timezone.utc).isoformat(),
            snapshot_token=token,
            summary=summary,
            story_state=story_state,
            arcs=arc_reports,
            chapters=chapter_reports,
            findings=current_findings,
            stale_findings=stale_findings,
        )

    def list_findings(
        self,
        novel_id: str,
        *,
        snapshot_token: str | None = None,
    ) -> list[BookReviewFinding]:
        report = self.review(novel_id)
        if snapshot_token is None:
            return [*report.findings, *report.stale_findings]
        if snapshot_token == report.snapshot_token:
            return report.findings
        return [
            item.model_copy(update={"stale": True})
            for item in self.finding_storage.list(
                novel_id,
                snapshot_token=snapshot_token,
            )
        ]

    def update_finding(
        self,
        novel_id: str,
        finding_id: str,
        *,
        snapshot_token: str,
        expected_revision: int,
        status: str,
        note: str = "",
    ) -> BookReviewFinding:
        report = self.review(novel_id)
        if report.snapshot_token != snapshot_token:
            raise BookReviewFindingConflictError(
                "Book Review snapshot token is stale; refresh the review before updating a finding."
            )
        current = next(
            (item for item in report.findings if item.finding_id == finding_id),
            None,
        )
        if current is None:
            raise BookReviewFindingNotFoundError(
                f"Book Review finding is not present in the current snapshot: {finding_id}"
            )
        return self.finding_storage.update(
            novel_id,
            finding_id,
            snapshot_token=snapshot_token,
            expected_revision=expected_revision,
            status=status,
            note=note,
            finding=current,
            evidence_digest=self._finding_evidence_digest(current),
        )

    @staticmethod
    def _arc_revision(arcs: list[Any], arc_id: str) -> int | None:
        for arc in arcs:
            if arc.arc_id == arc_id:
                return arc.revision
        return None
