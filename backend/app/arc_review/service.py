from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from app.manuscripts.service import ManuscriptService
from app.manuscripts.storage import ManuscriptStorage
from app.novels.service import NovelProjectService
from app.story_state.service import StoryStateService
from app.story_state.storage import StoryStateNotFoundError
from app.workflows.storage import WorkflowRunStorage

from .schemas import (
    ArcReview,
    ArcReviewChapter,
    ArcReviewFinding,
    ArcReviewStoryState,
    ArcReviewSummary,
)


QUALITY_DIMENSIONS = (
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


class ArcReviewRevisionConflictError(RuntimeError):
    pass


class ArcReviewService:
    """Build a deterministic, read-only health report for one Story Arc."""

    def __init__(
        self,
        novel_service: NovelProjectService | None = None,
        manuscript_service: ManuscriptService | None = None,
        workflow_storage: WorkflowRunStorage | None = None,
        story_state_service: StoryStateService | None = None,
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
    ) -> ArcReviewFinding:
        return ArcReviewFinding(
            code=code,
            path=path,
            severity=severity,  # type: ignore[arg-type]
            message=message,
            observed=observed,
            expected=expected,
            blocking=blocking,
        )

    @staticmethod
    def _quality_vector(
        revision_quality: dict[str, Any],
        committee: dict[str, Any],
    ) -> dict[str, float]:
        raw = committee.get("quality_vector")
        raw = raw if isinstance(raw, dict) else revision_quality
        result: dict[str, float] = {}
        for key in QUALITY_DIMENSIONS:
            value = raw.get(key) if isinstance(raw, dict) else None
            try:
                if value is not None:
                    result[key] = round(float(value), 4)
            except (TypeError, ValueError):
                continue
        return result

    def _workflow_evidence(
        self,
        workflow_run_id: str | None,
        revision_quality: dict[str, Any],
    ) -> tuple[dict[str, Any], dict[str, float], list[str], int, bool]:
        committee: dict[str, Any] = {}
        workflow_status: str | None = None
        if workflow_run_id:
            try:
                run = self.workflow_storage.get_run(workflow_run_id)
            except KeyError:
                run = None
            if run:
                workflow_status = str(run.get("workflow_status") or "")
                result = run.get("result")
                result = result if isinstance(result, dict) else {}
                candidate = result.get("committee_report")
                committee = candidate if isinstance(candidate, dict) else {}
        vector = self._quality_vector(revision_quality, committee)
        failures = committee.get("critic_failures")
        failures = [str(item) for item in failures] if isinstance(failures, list) else []
        findings = committee.get("findings")
        finding_count = len(findings) if isinstance(findings, list) else 0
        review_required = bool(
            workflow_status == "review_required"
            or committee.get("decision") not in (None, "pass")
            or finding_count
            or failures
            or committee.get("hard_gate_failures")
        )
        committee["workflow_status"] = workflow_status
        return committee, vector, failures, finding_count, review_required

    def review(
        self,
        novel_id: str,
        arc_id: str,
        *,
        expected_arc_revision: int | None = None,
    ) -> ArcReview:
        arc = self.novel_service.get_story_arc(novel_id, arc_id)
        if (
            expected_arc_revision is not None
            and arc.revision != expected_arc_revision
        ):
            raise ArcReviewRevisionConflictError(
                "Story Arc revision changed while the review was requested: "
                f"expected={expected_arc_revision}, current={arc.revision}."
            )
        plans = self.novel_service.list_chapter_plans(
            novel_id,
            arc_id=arc_id,
            limit=1_000_000,
        )
        plans.sort(key=lambda item: (item.chapter_number, item.chapter_plan_id))
        findings: list[ArcReviewFinding] = []
        if arc.is_stale:
            findings.append(self._finding(
                "arc_stale", "arc.is_stale", "critical",
                "Story Arc 来源修订已过期，不能作为当前生产基线。",
                observed=True, expected=False, blocking=True,
            ))
        if not plans:
            findings.append(self._finding(
                "chapter_plans_missing", "chapters", "critical",
                "Story Arc 没有任何 Chapter Plan，尚未具备可审阅的章节范围。",
                observed=0, expected="至少 1 个", blocking=True,
            ))

        manuscript_by_number = {
            item.chapter_number: item
            for item in self.manuscript_service.list_chapters(
                novel_id, limit=1_000_000
            )
        }
        chapter_reports: list[ArcReviewChapter] = []
        missing: list[int] = []
        quality_missing: list[int] = []
        quality_evaluated_count = 0
        review_required_chapters: list[int] = []
        target_total = 0
        actual_total = 0
        quality_values: dict[str, list[float]] = {}
        critic_failure_count = 0
        committee_finding_count = 0

        for plan in plans:
            target_total += plan.target_word_count
            manuscript = manuscript_by_number.get(plan.chapter_number)
            accepted = None
            if manuscript is not None:
                detail = self.manuscript_service.get_chapter(
                    novel_id, manuscript.manuscript_chapter_id
                )
                accepted = detail.accepted
            is_accepted = bool(accepted and accepted.is_accepted)
            if not is_accepted:
                missing.append(plan.chapter_number)
            actual = len(accepted.content) if accepted else 0
            actual_total += actual
            workflow_id = accepted.source_workflow_run_id if accepted else None
            committee, vector, failures, finding_count, chapter_review = (
                self._workflow_evidence(
                    workflow_id,
                    accepted.quality_scores if accepted else {},
                )
            )
            if is_accepted and not vector:
                quality_missing.append(plan.chapter_number)
            elif is_accepted and vector:
                quality_evaluated_count += 1
            if chapter_review:
                review_required_chapters.append(plan.chapter_number)
            critic_failure_count += len(failures)
            committee_finding_count += finding_count
            for key, value in vector.items():
                quality_values.setdefault(key, []).append(value)
            if plan.is_stale:
                findings.append(self._finding(
                    "chapter_plan_stale",
                    f"chapters[{plan.chapter_number}].plan_is_stale",
                    "critical",
                    "Chapter Plan 来源修订已过期。",
                    observed=True, expected=False, blocking=True,
                ))
            if is_accepted and (
                accepted.source_chapter_plan_id != plan.chapter_plan_id
                or accepted.source_chapter_plan_revision != plan.revision
            ):
                findings.append(self._finding(
                    "accepted_source_mismatch",
                    f"chapters[{plan.chapter_number}].accepted",
                    "critical",
                    "accepted Manuscript 并非当前 Chapter Plan 的产物。",
                    observed={
                        "chapter_plan_id": accepted.source_chapter_plan_id,
                        "revision": accepted.source_chapter_plan_revision,
                    },
                    expected={
                        "chapter_plan_id": plan.chapter_plan_id,
                        "revision": plan.revision,
                    },
                    blocking=True,
                ))
            if is_accepted and plan.target_word_count:
                delta = actual - plan.target_word_count
                threshold = max(100, int(plan.target_word_count * 0.2))
                if abs(delta) > threshold:
                    findings.append(self._finding(
                        "chapter_word_count_out_of_range",
                        f"chapters[{plan.chapter_number}].actual_word_count",
                        "moderate",
                        "accepted 章节实际字数偏离目标超过 20%（且超过 100 字）。",
                        observed=actual,
                        expected=plan.target_word_count,
                    ))
            chapter_reports.append(ArcReviewChapter(
                chapter_number=plan.chapter_number,
                chapter_plan_id=plan.chapter_plan_id,
                chapter_plan_revision=plan.revision,
                plan_is_stale=plan.is_stale,
                target_word_count=plan.target_word_count,
                manuscript_chapter_id=(manuscript.manuscript_chapter_id if manuscript else None),
                accepted_revision=(accepted.revision if accepted else None),
                accepted=is_accepted,
                actual_word_count=actual,
                word_count_delta=(actual - plan.target_word_count),
                workflow_run_id=workflow_id,
                workflow_status=committee.get("workflow_status"),
                committee_decision=(committee.get("decision") if committee.get("decision") is not None else None),
                quality_vector=vector,
                critic_failures=failures,
                committee_findings_count=finding_count,
                review_required=chapter_review,
            ))

        if missing:
            findings.append(self._finding(
                "accepted_chapters_incomplete", "summary.missing_acceptance_chapters",
                "major", "Arc 内仍有章节没有 accepted Manuscript。",
                observed=missing, expected="全部 Chapter Plan 均 accepted", blocking=True,
            ))
        if quality_missing:
            findings.append(self._finding(
                "quality_evidence_missing", "summary.quality_missing_chapters",
                "major", "accepted 章节缺少委员会或质量向量证据。",
                observed=quality_missing, expected="每个 accepted 章节均有质量证据",
            ))
        if review_required_chapters:
            findings.append(self._finding(
                "chapter_review_required", "summary.review_required_chapters",
                "major", "部分 accepted 章节的委员会结果仍要求复核。",
                observed=review_required_chapters, expected=[],
            ))

        planned_numbers = [item.chapter_number for item in plans]
        if arc.target_chapter_start is not None:
            outside_start = [
                number
                for number in planned_numbers
                if number < arc.target_chapter_start
            ]
            if outside_start:
                findings.append(self._finding(
                    "chapter_before_arc_range",
                    "chapters",
                    "major",
                    "Chapter Plan 位于 Arc 声明的起始章节之前。",
                    observed=outside_start,
                    expected={"start": arc.target_chapter_start},
                    blocking=True,
                ))
        if arc.target_chapter_end is not None:
            outside_end = [
                number
                for number in planned_numbers
                if number > arc.target_chapter_end
            ]
            if outside_end:
                findings.append(self._finding(
                    "chapter_after_arc_range",
                    "chapters",
                    "major",
                    "Chapter Plan 超出 Arc 声明的结束章节。",
                    observed=outside_end,
                    expected={"end": arc.target_chapter_end},
                    blocking=True,
                ))
        contiguous = planned_numbers == list(range(min(planned_numbers), max(planned_numbers) + 1)) if planned_numbers else True
        if not contiguous:
            findings.append(self._finding(
                "chapter_sequence_gap", "chapters", "major",
                "Chapter Plan 序号存在缺口，Arc 不能作为连续生产范围。",
                observed=planned_numbers, expected="连续章节序列", blocking=True,
            ))

        as_of = max(planned_numbers) if planned_numbers else None
        try:
            obligation = self.story_state_service.obligation_report(
                novel_id, as_of_chapter=as_of or 1
            )
            story_state = ArcReviewStoryState(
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
            story_state = ArcReviewStoryState(status="no_plan")
        if story_state.overdue_count:
            findings.append(self._finding(
                "story_state_obligations_overdue", "story_state.overdue_count",
                "major", "Story State 义务已越过兑现或收束窗口。",
                observed=story_state.overdue_count, expected=0,
            ))
        if story_state.due_count:
            findings.append(self._finding(
                "story_state_obligations_due", "story_state.due_count",
                "minor", "Story State 义务已进入当前 Arc 的计划窗口。",
                observed=story_state.due_count, expected=0,
            ))

        quality_vector = {
            key: round(sum(values) / len(values), 4)
            for key, values in sorted(quality_values.items())
            if values
        }
        summary = ArcReviewSummary(
            planned_chapters=len(plans),
            accepted_chapters=len(plans) - len(missing),
            missing_acceptance_chapters=missing,
            accepted_sequence_contiguous=contiguous,
            target_word_count=target_total,
            actual_word_count=actual_total,
            word_count_delta=actual_total - target_total,
            quality_vector=quality_vector,
            quality_evaluated_chapters=quality_evaluated_count,
            quality_missing_chapters=quality_missing,
            critic_failures=critic_failure_count,
            committee_findings=committee_finding_count,
            review_required_chapters=review_required_chapters,
            story_state_due_count=story_state.due_count,
            story_state_overdue_count=story_state.overdue_count,
        )

        blocking = any(item.blocking for item in findings)
        if blocking:
            status = "not_ready"
        elif findings:
            status = "review_required"
        else:
            status = "pass"
        return ArcReview(
            novel_id=novel_id,
            arc_id=arc.arc_id,
            arc_revision=arc.revision,
            volume_number=arc.volume_number,
            arc_number=arc.arc_number,
            title=arc.title,
            arc_is_stale=arc.is_stale,
            chapter_range_start=(arc.target_chapter_start or (min(planned_numbers) if planned_numbers else None)),
            chapter_range_end=(arc.target_chapter_end or (max(planned_numbers) if planned_numbers else None)),
            status=status,
            generated_at=datetime.now(timezone.utc).isoformat(),
            summary=summary,
            story_state=story_state,
            chapters=chapter_reports,
            findings=findings,
        )
