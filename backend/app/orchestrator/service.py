from __future__ import annotations

from datetime import datetime, timezone
import math
import os
from typing import Any

from app.chapter_length import character_count
from app.manuscripts.schemas import ManuscriptAcceptRequest, ManuscriptImportRequest
from app.manuscripts.service import ManuscriptService
from app.manuscripts.storage import (
    ManuscriptConflictError,
    ManuscriptNotFoundError,
    ManuscriptStorage,
)
from app.novels.service import NovelProjectService
from app.novels.storage import NovelProjectNotFoundError
from app.planner.constraints import validate_adjacent_chapter_plan_contract
from app.story_state.storage import StoryStateNotFoundError
from app.workflows.attempts import (
    LineageAttempts, balance_stop, lineage_attempts, nonretryable_workflow_blocker,
)
from app.workflows.async_queue import WorkflowAsyncQueue
from app.workflows.grounding import (
    ChapterWorkflowGroundingConflictError,
    ChapterWorkflowGroundingNotFoundError,
    ChapterWorkflowGroundingService,
)
from app.workflows.schemas import ChapterWorkflowRequest

from .projections import accepted_step_issue
from .schemas import (
    NovelOrchestrationCreateRequest,
    NovelOrchestrationCreateResult,
    NovelOrchestrationDetail,
    NovelOrchestrationRecovery,
    NovelOrchestrationRecoveryCheckpoint,
    NovelOrchestrationRecoveryFinding,
    NovelOrchestrationStep,
    NovelOrchestrationSummary,
)
from .storage import (
    NovelOrchestrationConflictError,
    NovelOrchestrationNotFoundError,
    NovelOrchestrationStorage,
)


def _workflow_run_has_insufficient_balance_blocker(
    run: dict[str, Any] | None,
    control: dict[str, Any] | None = None,
) -> bool:
    if run is None:
        return False
    result = run.get("result")
    result = result if isinstance(result, dict) else {}
    metadata = result.get("metadata")
    metadata = metadata if isinstance(metadata, dict) else {}
    termination_reason = str(metadata.get("termination_reason") or "")
    provider_error = str(
        metadata.get("error")
        or run.get("error")
        or ((control or {}).get("last_error"))
        or ""
    )
    return balance_stop(termination_reason, provider_error)


class NovelOrchestrationService:
    """Coordinate existing Workflow and Manuscript boundaries by chapter."""

    ACTIVE_QUEUE_STATUSES = {
        "queued",
        "retry_wait",
        "running",
        "cancelling",
    }
    TERMINAL_QUEUE_STATUSES = {
        "cancelled",
        "completed",
        "failed",
        "dead_letter",
    }

    def __init__(
        self,
        storage: NovelOrchestrationStorage | None = None,
        workflow_queue: WorkflowAsyncQueue | None = None,
        novel_service: NovelProjectService | None = None,
        manuscript_service: ManuscriptService | None = None,
        grounding_service: ChapterWorkflowGroundingService | None = None,
    ) -> None:
        self.workflow_queue = workflow_queue or WorkflowAsyncQueue()
        self.storage = storage or NovelOrchestrationStorage(
            self.workflow_queue.db_path
        )
        self.novel_service = novel_service or NovelProjectService()
        if manuscript_service is None:
            manuscript_storage = ManuscriptStorage(
                self.novel_service.storage.db_path
            )
            manuscript_service = ManuscriptService(
                manuscript_storage,
                self.workflow_queue.run_storage,
            )
        self.manuscript_service = manuscript_service
        self.grounding_service = grounding_service or (
            ChapterWorkflowGroundingService(
                self.novel_service,
                manuscript_storage=self.manuscript_service.storage,
                workflow_storage=self.workflow_queue.run_storage,
            )
        )

    @staticmethod
    def _current_step(
        detail: NovelOrchestrationDetail,
    ) -> NovelOrchestrationStep:
        if detail.current_sequence_no is None:
            raise NovelOrchestrationConflictError(
                "Novel Orchestration has no current chapter."
            )
        for step in detail.steps:
            if step.sequence_no == detail.current_sequence_no:
                return step
        raise NovelOrchestrationConflictError(
            "Novel Orchestration current chapter snapshot is missing."
        )

    @staticmethod
    def _assert_owner(
        detail: NovelOrchestrationDetail,
        user_id: str | None,
    ) -> None:
        if user_id is not None and detail.user_id != user_id:
            raise NovelOrchestrationConflictError(
                "user_id does not own this Novel Orchestration."
            )

    @staticmethod
    def _instruction(template: str, step: NovelOrchestrationStep) -> str:
        return template.replace(
            "{chapter_number}",
            str(step.chapter_number),
        ).replace(
            "{chapter_title}",
            step.chapter_title,
        )

    def _workflow_request(
        self,
        detail: NovelOrchestrationDetail,
        step: NovelOrchestrationStep,
    ) -> ChapterWorkflowRequest:
        policy = detail.workflow
        critic_names = self._critic_names_for_step(detail, step)
        metadata = dict(policy.workflow_metadata)
        metadata.update(
            {
                "orchestration_id": detail.orchestration_id,
                "orchestration_sequence_no": step.sequence_no,
                "orchestration_revision": detail.revision,
                "max_chapter_attempts": detail.queue.max_chapter_attempts,
                "critic_routing": policy.critic_routing,
                "critic_routing_selected": list(critic_names),
                "production_authorization": {
                    "production_mode": policy.production_mode,
                    "authorization_id": policy.authorization_id,
                    "authorization_revision": policy.authorization_revision,
                    "authorization_expires_at": (
                        policy.authorization_expires_at.isoformat()
                        if policy.authorization_expires_at is not None
                        else None
                    ),
                },
            }
        )
        return ChapterWorkflowRequest(
            user_id=detail.user_id,
            novel_id=detail.novel_id,
            instruction=self._instruction(policy.instruction_template, step),
            chapter_plan_id=step.chapter_plan_id,
            chapter_plan_revision=step.chapter_plan_revision,
            provider=policy.provider,
            model=policy.model,
            use_memory=policy.use_memory,
            auto_rewrite=policy.auto_rewrite,
            max_revision_rounds=policy.max_revision_rounds,
            review_retry_attempts=policy.review_retry_attempts,
            review_retry_reasoning_effort=(
                policy.review_retry_reasoning_effort
            ),
            minimum_overall_score=policy.minimum_overall_score,
            minimum_dimension_score=policy.minimum_dimension_score,
            require_all_issues_resolved=policy.require_all_issues_resolved,
            chapter_reasoning_effort=policy.chapter_reasoning_effort,
            review_reasoning_effort=policy.review_reasoning_effort,
            rewrite_reasoning_effort=policy.rewrite_reasoning_effort,
            chapter_temperature=policy.chapter_temperature,
            review_temperature=policy.review_temperature,
            rewrite_temperature=policy.rewrite_temperature,
            chapter_max_tokens=policy.chapter_max_tokens,
            # Legacy orchestrations persisted the old 1200-token default.
            # Keep explicit larger budgets intact while ensuring retries of
            # those records use the current review contract.
            review_max_tokens=max(policy.review_max_tokens, 3600),
            rewrite_max_tokens=policy.rewrite_max_tokens,
            rewrite_on_severities=policy.rewrite_on_severities,
            critic_mode=policy.critic_mode,
            critic_names=critic_names,
            critic_provider=policy.critic_provider,
            critic_model=policy.critic_model,
            critic_reasoning_effort=policy.critic_reasoning_effort,
            critic_temperature=policy.critic_temperature,
            critic_max_tokens=policy.critic_max_tokens,
            critic_timeout_ms=policy.critic_timeout_ms,
            critic_budget_tokens=policy.critic_budget_tokens,
            metadata=metadata,
        )

    @staticmethod
    def _critic_names_for_step(
        detail: NovelOrchestrationDetail,
        step: NovelOrchestrationStep,
    ) -> list[str]:
        policy = detail.workflow
        if policy.critic_routing == "configured":
            return list(policy.critic_names)

        explicit = policy.workflow_metadata.get("full_committee_chapters", [])
        explicit_numbers = {
            int(item)
            for item in explicit
            if isinstance(item, (int, str)) and str(item).isdigit()
        } if isinstance(explicit, list) else set()
        is_boundary = step.sequence_no in {1, detail.total_chapters}
        neighbors = detail.steps
        for other in neighbors:
            if other.sequence_no == step.sequence_no - 1 or other.sequence_no == step.sequence_no + 1:
                if other.arc_id != step.arc_id:
                    is_boundary = True
        if step.chapter_number in explicit_numbers or is_boundary:
            return list(policy.critic_names)
        return list(policy.core_critic_names)

    def _validate_grounding(self, request: ChapterWorkflowRequest) -> None:
        try:
            grounding = self.grounding_service.resolve(request)
        except ChapterWorkflowGroundingNotFoundError as exc:
            raise NovelOrchestrationNotFoundError(str(exc)) from exc
        except ChapterWorkflowGroundingConflictError as exc:
            raise NovelOrchestrationConflictError(str(exc)) from exc

        unresolved: list[str] = []
        for entity_id in grounding.metadata.get(
            "active_entity_ids",
            [],
        ):
            try:
                self.novel_service.get_entity(
                    request.novel_id,
                    str(entity_id),
                )
            except NovelProjectNotFoundError:
                unresolved.append(str(entity_id))
        if unresolved:
            raise NovelOrchestrationConflictError(
                "Chapter Plan references canonical entities that are not "
                "registered in the Story Bible: "
                + ", ".join(dict.fromkeys(unresolved))
                + ". Complete and align the Story Bible, then refresh the "
                "Novel Plan, Story Arc, and Chapter Plan before retrying."
            )

    def _requires_story_state(self, detail: NovelOrchestrationDetail) -> bool:
        if detail.workflow.production_mode != "authorized_auto":
            return False
        try:
            self.grounding_service.story_state_storage.get_current_plan(detail.novel_id)
        except StoryStateNotFoundError:
            return False
        return True

    def assert_accepted_projections(
        self, detail: NovelOrchestrationDetail, *, require_state: bool = False,
    ) -> None:
        """Every enqueue path must see the same accepted revision and settled facts."""
        accepted = [step for step in detail.steps if step.status == "accepted"]
        if not accepted:
            return
        state = self.grounding_service.story_state_storage
        require_state = require_state or self._requires_story_state(detail)
        for step in accepted:
            issue = accepted_step_issue(
                self.manuscript_service, state, detail.novel_id, step, require_state=require_state,
            )
            if issue:
                raise NovelOrchestrationConflictError(
                    f"Unsettled accepted projections: chapter={step.chapter_number}, {issue}"
                )

    @staticmethod
    def _chapter_run_ids(detail: NovelOrchestrationDetail, step: NovelOrchestrationStep) -> set[str]:
        run_ids = {
            event.payload["workflow_run_id"] for event in detail.events
            if event.chapter_sequence_no == step.sequence_no
            and event.event_type in {"chapter_workflow_queued", "chapter_workflow_retried"}
            and event.payload.get("workflow_run_id")
        }
        if step.workflow_run_id:
            run_ids.add(step.workflow_run_id)
        return run_ids

    def _chapter_attempts(
        self, detail: NovelOrchestrationDetail, step: NovelOrchestrationStep,
        *, pending_key: str | None = None,
    ) -> LineageAttempts:
        from .plan_rebind import verify_bound_history

        run_ids = self._chapter_run_ids(detail, step)
        try:
            with self.workflow_queue.run_storage._connect() as conn:
                verify_bound_history(self, conn, detail)
                return lineage_attempts(conn, run_ids, pending_key=pending_key)
        except ValueError as exc:
            raise NovelOrchestrationConflictError(str(exc)) from exc

    def _remaining_job_attempts(
        self, detail: NovelOrchestrationDetail, step: NovelOrchestrationStep,
        *, pending_key: str | None = None,
    ) -> int:
        if detail.workflow.production_mode != "authorized_auto":
            return detail.queue.max_attempts
        attempts = self._chapter_attempts(detail, step, pending_key=pending_key)
        if attempts.active:
            raise NovelOrchestrationConflictError("Current chapter lineage is still active.")
        return min(detail.queue.max_attempts, detail.queue.max_chapter_attempts - attempts.charged)

    def _previous_arc_review(
        self, detail: NovelOrchestrationDetail, current: NovelOrchestrationStep,
        *, crossing_only: bool,
    ) -> dict[str, Any] | None:
        """Review the last completed arc at its own horizon, before the next draft."""
        if detail.workflow.production_mode != "authorized_auto":
            return None
        previous = max(
            (step for step in detail.steps if step.sequence_no < current.sequence_no
             and step.arc_id != current.arc_id),
            key=lambda step: step.sequence_no, default=None,
        )
        if previous is None or (crossing_only and previous.sequence_no != current.sequence_no - 1):
            return None
        if any(step.status != "accepted" for step in detail.steps if step.arc_id == previous.arc_id):
            return None
        from app.arc_review.service import ArcReviewRevisionConflictError, ArcReviewService

        try:
            report = ArcReviewService(
                novel_service=self.novel_service, manuscript_service=self.manuscript_service,
                workflow_storage=self.workflow_queue.run_storage,
                story_state_service=self.grounding_service.story_state_service,
            ).review(detail.novel_id, previous.arc_id, expected_arc_revision=previous.arc_revision)
        except (ArcReviewRevisionConflictError, NovelProjectNotFoundError) as exc:
            raise NovelOrchestrationConflictError(str(exc)) from exc
        # A selected range may only include part of an arc. Never treat its
        # unwritten chapters as completed or its future obligations as late.
        if report.summary.missing_acceptance_chapters:
            return None
        return {
            "arc_id": report.arc_id, "arc_revision": report.arc_revision,
            "through_chapter": report.chapter_range_end, "status": report.status,
            "accepted_revisions": [c.accepted_revision for c in report.chapters],
            "actual_word_count": report.summary.actual_word_count,
            "review_required_chapters": report.summary.review_required_chapters,
            "findings": [{"code": f.code, "path": f.path, "blocking": f.blocking}
                         for f in report.findings],
        }

    def _enqueue_current(
        self,
        detail: NovelOrchestrationDetail,
        *,
        retry: bool = False,
        workflow_attempt: int | None = None,
    ) -> NovelOrchestrationDetail:
        allowed_statuses = {"ready", "failed"}
        if retry:
            allowed_statuses.update(
                {
                    "waiting_for_acceptance",
                    "waiting_for_workflow",
                }
            )
        if detail.status not in allowed_statuses:
            raise NovelOrchestrationConflictError(
                "Current orchestration state cannot enqueue a chapter."
            )
        self.assert_accepted_projections(detail)
        step = self._current_step(detail)
        previous_arc = self._previous_arc_review(detail, step, crossing_only=True)
        if previous_arc and previous_arc["status"] == "not_ready":
            raise NovelOrchestrationConflictError(
                f"Previous Story Arc is not ready: {previous_arc['arc_id']}"
            )
        request = self._workflow_request(detail, step)
        try:
            self._validate_grounding(request)
        except (NovelOrchestrationNotFoundError, NovelOrchestrationConflictError):
            if detail.status != "failed":
                self.storage.mark_failed(
                    detail.novel_id,
                    detail.orchestration_id,
                    expected_revision=detail.revision,
                    error="Chapter planning binding is no longer executable.",
                )
            raise

        attempt = workflow_attempt or max(step.workflow_attempt + 1, 1)
        resume_from_run_id: str | None = None
        if retry and step.workflow_run_id:
            try:
                previous_run = self.workflow_queue.run_storage.get_run(
                    step.workflow_run_id
                )
            except KeyError:
                previous_run = None
            if previous_run and previous_run.get("resumable"):
                resume_from_run_id = step.workflow_run_id
        key = (
            f"orchestrator:{detail.orchestration_id}:"
            f"step:{step.sequence_no}:attempt:{attempt}"
        )
        remaining = self._remaining_job_attempts(detail, step, pending_key=key)
        if remaining <= 0:
            error = f"chapter_attempt_limit_reached: chapter={step.chapter_number}"
            if detail.status != "waiting_for_workflow":
                raise NovelOrchestrationConflictError(error)
            return self.storage.mark_failed(
                detail.novel_id, detail.orchestration_id,
                expected_revision=detail.revision, error=error,
            )
        try:
            run_id, _ = self.workflow_queue.enqueue(
                request,
                resume_from_run_id=resume_from_run_id,
                idempotency_key=key,
                priority=detail.queue.priority,
                max_attempts=remaining,
                retry_base_seconds=detail.queue.retry_base_seconds,
                timeout_seconds=self._effective_timeout_seconds(detail),
            )
        except Exception as exc:
            if detail.status != "failed":
                self.storage.mark_failed(
                    detail.novel_id,
                    detail.orchestration_id,
                    expected_revision=detail.revision,
                    error=str(exc),
                )
            raise
        return self.storage.attach_workflow(
            detail.novel_id,
            detail.orchestration_id,
            expected_revision=detail.revision,
            workflow_run_id=run_id,
            workflow_attempt=attempt,
            retry=retry,
            previous_arc_review=previous_arc,
        )

    @staticmethod
    def _effective_timeout_seconds(
        detail: NovelOrchestrationDetail,
    ) -> float:
        """Adopt a longer deployment default for legacy 900-second policies.

        Older orchestrations persisted the schema default of 900 seconds.
        Local Qwen chapter production now advertises a larger worker timeout;
        using that value for the legacy default prevents an explicit retry from
        silently reintroducing the old timeout. Non-default queue policies are
        kept unchanged.
        """

        configured = float(detail.queue.timeout_seconds)
        try:
            deployment_default = float(
                os.getenv("NOVELFORGE_WORKFLOW_TIMEOUT_SECONDS", "900")
            )
        except (TypeError, ValueError):
            deployment_default = 900.0
        if configured == 900.0 and deployment_default > configured:
            return deployment_default
        return configured

    def _accepted_snapshot(
        self,
        novel_id: str,
    ) -> dict[int, dict[str, Any]]:
        result: dict[int, dict[str, Any]] = {}
        for chapter in self.manuscript_service.list_chapters(
            novel_id,
            limit=1_000_000,
        ):
            if chapter.accepted_revision is None:
                continue
            detail = self.manuscript_service.get_chapter(
                novel_id,
                chapter.manuscript_chapter_id,
            )
            if detail.accepted is None:
                continue
            result[chapter.chapter_number] = {
                "chapter": chapter,
                "accepted": detail.accepted,
            }
        return result

    def create(
        self,
        novel_id: str,
        payload: NovelOrchestrationCreateRequest,
        *,
        idempotency_key: str | None = None,
    ) -> NovelOrchestrationCreateResult:
        try:
            project = self.novel_service.get_project(novel_id)
            plan = self.novel_service.get_novel_plan(novel_id)
            chapters = self.novel_service.list_chapter_plans(
                novel_id,
                limit=1000,
            )
        except NovelProjectNotFoundError as exc:
            raise NovelOrchestrationNotFoundError(str(exc)) from exc

        if project.user_id != payload.user_id:
            raise NovelOrchestrationConflictError(
                "user_id does not own the selected Novel Project."
            )
        if plan.is_stale:
            raise NovelOrchestrationConflictError(
                "Novel Plan is stale; refresh it before orchestration."
            )

        selected_arc_ids = set(payload.arc_ids)
        if selected_arc_ids:
            existing_arc_ids = {
                item.arc_id
                for item in self.novel_service.list_story_arcs(
                    novel_id,
                    limit=1000,
                )
            }
            missing = sorted(selected_arc_ids - existing_arc_ids)
            if missing:
                raise NovelOrchestrationNotFoundError(
                    "Story Arc not found: " + ", ".join(missing)
                )

        selected = [
            chapter
            for chapter in chapters
            if (
                not selected_arc_ids
                or chapter.arc_id in selected_arc_ids
            )
            and (
                payload.start_chapter_number is None
                or chapter.chapter_number >= payload.start_chapter_number
            )
            and (
                payload.end_chapter_number is None
                or chapter.chapter_number <= payload.end_chapter_number
            )
        ]
        selected.sort(key=lambda item: item.chapter_number)
        if not selected:
            raise NovelOrchestrationConflictError(
                "No Chapter Plans match the orchestration selection."
            )

        chapters_by_number = {
            chapter.chapter_number: chapter for chapter in chapters
        }
        planning_violations: list[str] = []
        for chapter in selected:
            previous = chapters_by_number.get(chapter.chapter_number - 1)
            if previous is None:
                continue
            planning_violations.extend(
                validate_adjacent_chapter_plan_contract(previous, chapter)
            )
        if planning_violations:
            raise NovelOrchestrationConflictError(
                "Chapter Plan preflight failed: "
                + ", ".join(dict.fromkeys(planning_violations))
                + ". Revise the authoritative Chapter Plans before "
                "orchestration."
            )

        accepted = self._accepted_snapshot(novel_id)
        step_payloads: list[dict[str, Any]] = []
        for sequence_no, chapter in enumerate(selected, 1):
            arc = self.novel_service.get_story_arc(
                novel_id,
                chapter.arc_id,
            )
            validation_detail = NovelOrchestrationDetail(
                orchestration_id="validation",
                novel_id=novel_id,
                user_id=payload.user_id,
                status="ready",
                revision=1,
                current_sequence_no=sequence_no,
                total_chapters=len(selected),
                accepted_chapters=0,
                created_at="validation",
                updated_at="validation",
                selection={},
                workflow=payload.workflow,
                queue=payload.queue,
                steps=[
                    NovelOrchestrationStep(
                        orchestration_id="validation",
                        sequence_no=sequence_no,
                        chapter_plan_id=chapter.chapter_plan_id,
                        chapter_plan_revision=chapter.revision,
                        chapter_number=chapter.chapter_number,
                        chapter_title=chapter.title,
                        arc_id=chapter.arc_id,
                        arc_revision=arc.revision,
                        status="pending",
                        created_at="validation",
                        updated_at="validation",
                    )
                ],
            )
            self._validate_grounding(
                self._workflow_request(
                    validation_detail,
                    validation_detail.steps[0],
                )
            )

            prior = accepted.get(chapter.chapter_number)
            is_current_accepted = bool(
                prior
                and prior["accepted"].source_chapter_plan_id
                == chapter.chapter_plan_id
                and prior["accepted"].source_chapter_plan_revision
                == chapter.revision
            )
            step_payloads.append(
                {
                    "sequence_no": sequence_no,
                    "chapter_plan_id": chapter.chapter_plan_id,
                    "chapter_plan_revision": chapter.revision,
                    "chapter_number": chapter.chapter_number,
                    "chapter_title": chapter.title,
                    "arc_id": chapter.arc_id,
                    "arc_revision": arc.revision,
                    "status": (
                        "accepted" if is_current_accepted else "pending"
                    ),
                    "manuscript_chapter_id": (
                        prior["chapter"].manuscript_chapter_id
                        if is_current_accepted
                        else None
                    ),
                    "accepted_revision": (
                        prior["chapter"].accepted_revision
                        if is_current_accepted
                        else None
                    ),
                }
            )

        selection = {
            "arc_ids": payload.arc_ids,
            "start_chapter_number": payload.start_chapter_number,
            "end_chapter_number": payload.end_chapter_number,
            "novel_plan_revision": plan.revision,
        }
        detail, deduplicated = self.storage.create(
            novel_id=novel_id,
            user_id=payload.user_id,
            selection=selection,
            workflow_policy=payload.workflow,
            queue_policy=payload.queue,
            metadata=payload.metadata,
            steps=step_payloads,
            idempotency_key=idempotency_key,
        )
        if not deduplicated and detail.status == "ready":
            detail = self._enqueue_current(detail)
        return NovelOrchestrationCreateResult(
            orchestration=detail,
            deduplicated=deduplicated,
        )

    def get(
        self,
        novel_id: str,
        orchestration_id: str,
    ) -> NovelOrchestrationDetail:
        return self.storage.get(novel_id, orchestration_id)

    def list(
        self,
        novel_id: str,
        *,
        limit: int = 100,
        offset: int = 0,
    ) -> list[NovelOrchestrationSummary]:
        try:
            self.novel_service.get_project(novel_id)
        except NovelProjectNotFoundError as exc:
            raise NovelOrchestrationNotFoundError(str(exc)) from exc
        return self.storage.list(novel_id, limit=limit, offset=offset)

    def _import_candidate(
        self,
        detail: NovelOrchestrationDetail,
        step: NovelOrchestrationStep,
    ) -> NovelOrchestrationDetail:
        run = self.workflow_queue.run_storage.get_run(
            str(step.workflow_run_id)
        )
        workflow_metrics = self._workflow_metrics(detail, step, run)
        existing = {
            item.chapter_number: item
            for item in self.manuscript_service.list_chapters(
                detail.novel_id,
                limit=1_000_000,
            )
        }.get(step.chapter_number)
        imported = self.manuscript_service.import_workflow_candidate(
            detail.novel_id,
            ManuscriptImportRequest(
                workflow_run_id=str(step.workflow_run_id),
                expected_manuscript_revision=(
                    existing.revision if existing is not None else None
                ),
            ),
        )
        approved = [
            item
            for item in imported.imported_revisions
            if item.source_workflow_run_id == step.workflow_run_id
            and item.review_status == "approved"
        ]
        if not approved:
            raise NovelOrchestrationConflictError(
                "Imported Workflow Run has no approved manuscript candidate."
            )
        return self.storage.mark_candidate(
            detail.novel_id,
            detail.orchestration_id,
            expected_revision=detail.revision,
            manuscript_chapter_id=(
                imported.chapter.manuscript_chapter_id
            ),
            candidate_revision=approved[-1].revision,
            workflow_metrics=workflow_metrics,
        )

    @staticmethod
    def _workflow_metrics(
        detail: NovelOrchestrationDetail,
        step: NovelOrchestrationStep,
        run: dict[str, Any],
    ) -> dict[str, Any]:
        """Extract immutable per-run review usage for orchestration totals."""

        result = run.get("result")
        result = result if isinstance(result, dict) else {}
        metadata = result.get("metadata")
        metadata = metadata if isinstance(metadata, dict) else {}
        usage = metadata.get("critic_usage")
        usage = usage if isinstance(usage, dict) else {}
        committee = result.get("committee_report")
        committee = committee if isinstance(committee, dict) else {}
        committee_usage = committee.get("critic_usage")
        committee_usage = (
            committee_usage if isinstance(committee_usage, dict) else {}
        )
        def number(name: str) -> float:
            value = usage.get(name, committee_usage.get(name, 0))
            try:
                return float(value or 0)
            except (TypeError, ValueError):
                return 0.0

        prompt_tokens = int(number("prompt_tokens"))
        completion_tokens = int(number("completion_tokens"))
        total_tokens = int(number("total_tokens"))
        input_cost = detail.workflow.critic_input_cost_per_1k
        output_cost = detail.workflow.critic_output_cost_per_1k
        estimated_cost = round(
            prompt_tokens / 1000 * input_cost
            + completion_tokens / 1000 * output_cost,
            4,
        )
        vector = result.get("quality_scores")
        vector = vector if isinstance(vector, dict) else None
        return {
            "workflow_runs": 1,
            "critic_calls": int(number("calls")),
            "critic_failed_calls": int(number("failed_calls")),
            "critic_prompt_tokens": prompt_tokens,
            "critic_completion_tokens": completion_tokens,
            "critic_total_tokens": total_tokens,
            "critic_latency_ms": round(number("latency_ms"), 4),
            "critic_estimated_cost": estimated_cost,
            "chapter_number": step.chapter_number,
            "workflow_run_id": step.workflow_run_id,
            "quality_vector": vector,
            "decision": committee.get("decision"),
            "currency": detail.workflow.critic_cost_currency,
        }

    def _auto_accept_decision(
        self,
        detail: NovelOrchestrationDetail,
        step: NovelOrchestrationStep,
        manuscript: Any,
    ) -> tuple[list[str], dict[str, Any]]:
        """Return fail-closed blockers and auditable evidence for auto accept."""

        policy = detail.workflow
        blockers: list[str] = []
        evidence: dict[str, Any] = {
            "authorization_id": policy.authorization_id,
            "authorization_revision": policy.authorization_revision,
            "authorization_expires_at": (
                policy.authorization_expires_at.isoformat()
                if policy.authorization_expires_at is not None
                else None
            ),
            "production_mode": policy.production_mode,
            "chapter_number": step.chapter_number,
            "workflow_run_id": step.workflow_run_id,
            "candidate_revision": step.candidate_revision,
        }
        if policy.production_mode != "authorized_auto":
            return ["production_mode_not_authorized"], evidence
        now = datetime.now(timezone.utc)
        if (
            policy.authorization_expires_at is None
            or policy.authorization_expires_at <= now
        ):
            blockers.append("authorization_expired")

        try:
            run = self.workflow_queue.run_storage.get_run(str(step.workflow_run_id))
        except KeyError:
            return ["workflow_run_missing"], evidence
        result = run.get("result") if isinstance(run.get("result"), dict) else {}
        metadata = result.get("metadata") if isinstance(result.get("metadata"), dict) else {}
        request = run.get("request") if isinstance(run.get("request"), dict) else {}
        request_metadata = (
            request.get("metadata")
            if isinstance(request.get("metadata"), dict)
            else {}
        )
        committee = result.get("committee_report")
        committee = committee if isinstance(committee, dict) else {}
        evidence["source_revisions"] = {
            key: metadata.get(key)
            for key in (
                "source_project_revision",
                "source_story_bible_revision",
                "novel_plan_revision",
                "story_arc_revision",
                "chapter_plan_revision",
            )
        }
        evidence["quality_vector"] = committee.get("quality_vector")
        evidence["committee_decision"] = committee.get("decision")
        bound_authorization = request_metadata.get("production_authorization")
        evidence["authorization_binding"] = bound_authorization
        expected_binding = {
            "production_mode": policy.production_mode,
            "authorization_id": policy.authorization_id,
            "authorization_revision": policy.authorization_revision,
            "authorization_expires_at": (
                policy.authorization_expires_at.isoformat()
                if policy.authorization_expires_at is not None
                else None
            ),
        }
        if not isinstance(bound_authorization, dict):
            blockers.append("authorization_binding_missing")
        elif bound_authorization != expected_binding:
            blockers.append("authorization_binding_changed")

        if run.get("execution_status") != "succeeded" or run.get("workflow_status") != "completed":
            blockers.append("workflow_not_completed")
        if not run.get("quality_gate_passed"):
            blockers.append("quality_gate_not_passed")
        if metadata.get("grounding_mode") != "chapter_plan" or not metadata.get("planning_freshness_validated"):
            blockers.append("stale_or_missing_grounding")
        if committee.get("decision") != "pass":
            blockers.append("committee_decision_not_pass")
        findings = committee.get("findings")
        if not isinstance(findings, list) or findings:
            blockers.append("committee_findings_present_or_missing")
        hard_failures = committee.get("hard_gate_failures")
        if isinstance(hard_failures, list) and hard_failures:
            blockers.append("hard_gate_failures")
        elif not isinstance(hard_failures, list):
            blockers.append("committee_hard_gate_evidence_missing")
        critic_failures = committee.get("critic_failures")
        if policy.auto_accept_require_no_critic_failures and (
            not isinstance(critic_failures, list) or critic_failures
        ):
            blockers.append("critic_failures")
        overdue = committee.get("story_state_overdue_count")
        if policy.auto_accept_require_no_story_state_overdue and (
            not isinstance(overdue, int) or overdue > 0
        ):
            blockers.append("story_state_overdue")
        reasons = result.get("quality_gate_reasons")
        if isinstance(reasons, list) and reasons:
            blockers.append("quality_gate_reasons_present")

        vector = committee.get("quality_vector")
        if not isinstance(vector, dict):
            blockers.append("quality_vector_missing")
        else:
            try:
                required_dimensions = {
                    "continuity",
                    "character_consistency",
                    "world_consistency",
                    "plot_logic",
                    "prose_quality",
                    "pacing",
                    "emotion",
                    "originality",
                }
                missing_dimensions = sorted(
                    required_dimensions - set(vector)
                )
                if missing_dimensions:
                    blockers.append("quality_dimensions_missing")
                overall = float(vector["overall"])
                dimensions = {
                    key: float(value)
                    for key, value in vector.items()
                    if key in required_dimensions
                }
                if any(
                    isinstance(vector[key], bool)
                    or not math.isfinite(value)
                    or not 0 <= value <= 100
                    for key, value in {"overall": overall, **dimensions}.items()
                ):
                    raise ValueError("quality scores must be finite numbers from 0 to 100")
                evidence["quality_overall"] = overall
                evidence["quality_dimensions"] = dimensions
                if overall < policy.auto_accept_minimum_overall_score:
                    blockers.append("overall_score_below_auto_threshold")
                if any(
                    value < policy.auto_accept_minimum_dimension_score
                    for value in dimensions.values()
                ):
                    blockers.append("dimension_score_below_auto_threshold")
            except (KeyError, TypeError, ValueError, OverflowError):
                blockers.append("quality_vector_invalid")
                evidence["quality_vector"] = None

        request = self._workflow_request(detail, step)
        current_sources: dict[str, Any] = {}
        try:
            grounding = self.grounding_service.resolve(request)
            current_sources = grounding.metadata.get("source_revisions", {})
            if not isinstance(current_sources, dict) or not current_sources:
                current_sources = {
                    "project_revision": grounding.metadata.get(
                        "source_project_revision"
                    ),
                    "story_bible_revision": grounding.metadata.get(
                        "source_story_bible_revision"
                    ),
                    "novel_plan_revision": grounding.metadata.get(
                        "novel_plan_revision"
                    ),
                    "story_arc_revision": grounding.metadata.get(
                        "source_story_arc_revision",
                        grounding.metadata.get("story_arc_revision"),
                    ),
                    "chapter_plan_revision": grounding.metadata.get(
                        "source_chapter_plan_revision",
                        grounding.metadata.get("chapter_plan_revision"),
                    ),
                }
            for key, metadata_key in (
                ("project_revision", "source_project_revision"),
                ("story_bible_revision", "source_story_bible_revision"),
                ("novel_plan_revision", "novel_plan_revision"),
                ("story_arc_revision", "story_arc_revision"),
                ("chapter_plan_revision", "chapter_plan_revision"),
            ):
                if int(metadata.get(metadata_key, -1)) != int(current_sources.get(key, -2)):
                    blockers.append("stale_grounding_sources")
                    break
        except Exception:
            blockers.append("stale_grounding_sources")

        latest = getattr(manuscript, "latest", None)
        if (
            latest is None
            or latest.review_status != "approved"
            or latest.revision != step.candidate_revision
            or latest.source_workflow_run_id != step.workflow_run_id
            or latest.source_chapter_plan_id != step.chapter_plan_id
            or latest.source_chapter_plan_revision != step.chapter_plan_revision
            or latest.source_story_arc_id != step.arc_id
        ):
            blockers.append("candidate_revision_source_mismatch")
        if latest is not None:
            candidate_sources = {
                "project_revision": latest.source_project_revision,
                "story_bible_revision": latest.source_story_bible_revision,
                "novel_plan_revision": latest.source_novel_plan_revision,
                "story_arc_revision": latest.source_story_arc_revision,
                "chapter_plan_revision": latest.source_chapter_plan_revision,
            }
            for key, value in candidate_sources.items():
                if int(value) != int(current_sources.get(key, -2)):
                    blockers.append("candidate_source_revisions_stale")
                    break
        return list(dict.fromkeys(blockers)), evidence

    def _try_auto_accept(
        self,
        detail: NovelOrchestrationDetail,
        step: NovelOrchestrationStep,
    ) -> NovelOrchestrationDetail:
        try:
            manuscript = self.manuscript_service.get_chapter(
                detail.novel_id,
                str(step.manuscript_chapter_id),
            )
        except (ManuscriptConflictError, ManuscriptNotFoundError) as exc:
            return self.storage.record_auto_acceptance_blocked(
                detail.novel_id,
                detail.orchestration_id,
                expected_revision=detail.revision,
                blockers=["manuscript_candidate_missing"],
                evidence={
                    "authorization_id": detail.workflow.authorization_id,
                    "authorization_revision": detail.workflow.authorization_revision,
                    "error": str(exc),
                },
            )
        blockers, evidence = self._auto_accept_decision(detail, step, manuscript)
        if blockers:
            return self.storage.record_auto_acceptance_blocked(
                detail.novel_id,
                detail.orchestration_id,
                expected_revision=detail.revision,
                blockers=blockers,
                evidence=evidence,
            )
        try:
            accepted = self.manuscript_service.accept_revision(
                detail.novel_id,
                str(step.manuscript_chapter_id),
                int(step.candidate_revision),
                ManuscriptAcceptRequest(
                    expected_manuscript_revision=manuscript.chapter.revision,
                ),
            )
        except Exception as exc:
            return self.storage.record_auto_acceptance_blocked(
                detail.novel_id,
                detail.orchestration_id,
                expected_revision=detail.revision,
                blockers=["manuscript_acceptance_rejected"],
                evidence={**evidence, "error": str(exc)},
            )
        payload = {
            "authorization_id": detail.workflow.authorization_id,
            "authorization_revision": detail.workflow.authorization_revision,
            "authorization_expires_at": (
                detail.workflow.authorization_expires_at.isoformat()
                if detail.workflow.authorization_expires_at is not None
                else None
            ),
            "quality_vector": evidence.get("quality_vector"),
            "quality_overall": evidence.get("quality_overall"),
            "source_revisions": evidence.get("source_revisions", {}),
            "chapter_plan_id": step.chapter_plan_id,
            "chapter_plan_revision": step.chapter_plan_revision,
            "story_arc_id": step.arc_id,
            "story_arc_revision": step.arc_revision,
            "novel_plan_revision": evidence.get("source_revisions", {}).get(
                "novel_plan_revision"
            ),
            "acceptance_mode": "authorized_auto",
        }
        return self.storage.mark_accepted(
            detail.novel_id,
            detail.orchestration_id,
            expected_revision=detail.revision,
            accepted_revision=accepted.accepted_revision.revision,
            acceptance_event_type="chapter_auto_accepted",
            acceptance_payload=payload,
        )

    def assess_recovery(
        self,
        novel_id: str,
        orchestration_id: str,
        *,
        expected_revision: int | None = None,
        user_id: str | None = None,
    ) -> NovelOrchestrationRecovery:
        """Return a read-only, fail-closed recovery assessment.

        This method deliberately does not enqueue, retry, accept, or mutate
        any workflow state.  It describes the safest next action from the
        persisted orchestration, planning, manuscript, and workflow evidence.
        """

        detail = self.storage.get(novel_id, orchestration_id)
        self._assert_owner(detail, user_id)
        if expected_revision is not None and detail.revision != expected_revision:
            raise NovelOrchestrationConflictError(
                "Novel Orchestration revision conflict: "
                f"expected={expected_revision}, current={detail.revision}."
            )

        findings: list[NovelOrchestrationRecoveryFinding] = []
        reasons: list[str] = []
        evidence: dict[str, Any] = {}
        current_step: NovelOrchestrationStep | None = None
        current_sequence = detail.current_sequence_no
        if current_sequence is not None:
            current_step = next(
                (
                    item
                    for item in detail.steps
                    if item.sequence_no == current_sequence
                ),
                None,
            )
            if current_step is None:
                findings.append(
                    NovelOrchestrationRecoveryFinding(
                        code="current_step_missing",
                        severity="critical",
                        message="当前章节快照缺失，无法安全恢复。",
                        sequence_no=current_sequence,
                    )
                )
                reasons.append("current_step_missing")

        # A checkpoint is only reusable when every preceding step has an
        # accepted Manuscript produced by exactly the persisted Chapter Plan.
        checkpoint: NovelOrchestrationRecoveryCheckpoint | None = None
        prior_blockers: list[int] = []
        if current_sequence is not None:
            require_state = self._requires_story_state(detail) if current_sequence > 1 else False
            for step in sorted(detail.steps, key=lambda item: item.sequence_no):
                if step.sequence_no >= current_sequence:
                    break
                issue = accepted_step_issue(
                    self.manuscript_service, self.grounding_service.story_state_storage,
                    novel_id, step, require_state=require_state,
                )
                if issue:
                    prior_blockers.append(step.sequence_no)
                    missing = issue == "prior_chapter_not_accepted"
                    reasons.append(issue if missing else "prior_chapter_projection_incomplete")
                    findings.append(
                        NovelOrchestrationRecoveryFinding(
                            code=issue if missing else "prior_chapter_projection_incomplete",
                            severity="critical",
                            message=("前置章节的已接受版本与编排快照不符。" if missing
                                     else "前置章节的事实或故事状态尚未同步完成。"),
                            sequence_no=step.sequence_no,
                            observed=step.status if missing else issue,
                            expected="accepted" if missing else "completed",
                        )
                    )
                    # A later accepted step cannot be reused across a gap;
                    # the checkpoint is the longest contiguous prefix only.
                    break
                checkpoint = NovelOrchestrationRecoveryCheckpoint(
                    sequence_no=step.sequence_no,
                    chapter_number=step.chapter_number,
                    chapter_plan_id=step.chapter_plan_id,
                    chapter_plan_revision=step.chapter_plan_revision,
                    manuscript_chapter_id=str(step.manuscript_chapter_id),
                    accepted_revision=int(step.accepted_revision),
                )

        arc_review_status: str | None = None
        plan_stale = False
        if current_step is not None:
            try:
                arc = self.novel_service.get_story_arc(
                    novel_id,
                    current_step.arc_id,
                )
                plan = self.novel_service.get_chapter_plan(
                    novel_id,
                    current_step.chapter_plan_id,
                )
                novel_plan = self.novel_service.get_novel_plan(novel_id)
                evidence["planning_revisions"] = {
                    "novel_plan": novel_plan.revision,
                    "story_arc": arc.revision,
                    "chapter_plan": plan.revision,
                    "bound_story_arc": current_step.arc_revision,
                    "bound_chapter_plan": current_step.chapter_plan_revision,
                }
                if novel_plan.is_stale:
                    plan_stale = True
                    reasons.append("novel_plan_stale")
                    findings.append(
                        NovelOrchestrationRecoveryFinding(
                            code="novel_plan_stale",
                            severity="critical",
                            message="Novel Plan 来源修订已过期，恢复前必须刷新规划链。",
                            sequence_no=current_step.sequence_no,
                            observed=True,
                            expected=False,
                        )
                    )
                if (
                    arc.is_stale
                    or arc.revision != current_step.arc_revision
                    or plan.is_stale
                    or plan.revision != current_step.chapter_plan_revision
                ):
                    plan_stale = True
                    reasons.append("planning_binding_stale")
                    findings.append(
                        NovelOrchestrationRecoveryFinding(
                            code="planning_binding_stale",
                            severity="critical",
                            message="Story Arc 或 Chapter Plan 已变化，当前编排绑定不能继续使用。",
                            sequence_no=current_step.sequence_no,
                            observed={
                                "arc_is_stale": arc.is_stale,
                                "arc_revision": arc.revision,
                                "chapter_plan_is_stale": plan.is_stale,
                                "chapter_plan_revision": plan.revision,
                            },
                            expected={
                                "arc_revision": current_step.arc_revision,
                                "chapter_plan_revision": current_step.chapter_plan_revision,
                            },
                        )
                    )
            except NovelProjectNotFoundError as exc:
                plan_stale = True
                reasons.append("planning_binding_missing")
                findings.append(
                    NovelOrchestrationRecoveryFinding(
                        code="planning_binding_missing",
                        severity="critical",
                        message="恢复所需的 Story Arc 或 Chapter Plan 不存在。",
                        sequence_no=current_step.sequence_no,
                        observed=str(exc),
                    )
                )

        run: dict[str, Any] | None = None
        control: dict[str, Any] | None = None
        committee: dict[str, Any] = {}
        termination = None
        if current_step is not None and current_step.workflow_run_id:
            try:
                control = self.workflow_queue.get_control(
                    current_step.workflow_run_id
                )
                run = self.workflow_queue.run_storage.get_run(
                    current_step.workflow_run_id
                )
            except KeyError:
                reasons.append("workflow_run_missing")
                findings.append(
                    NovelOrchestrationRecoveryFinding(
                        code="workflow_run_missing",
                        severity="critical",
                        message="当前章节没有可读取的 Workflow Run 证据。",
                        sequence_no=current_step.sequence_no,
                    )
                )
        if run is not None:
            result = run.get("result")
            result = result if isinstance(result, dict) else {}
            candidate = result.get("committee_report")
            committee = candidate if isinstance(candidate, dict) else {}
            termination = nonretryable_workflow_blocker(result.get("metadata") or {})
            if termination:
                reasons.append(termination)
                evidence["draft_non_whitespace_characters"] = character_count(run.get("latest_content") or "")
                if termination == "continuity_edit_quality_regression":
                    evidence["continuity_edit_regressions"] = [
                        reason for reason in (result.get("quality_gate_reasons") or [])
                        if isinstance(reason, str) and reason.startswith("continuity:")
                    ]
                    findings.append(NovelOrchestrationRecoveryFinding(
                        code=termination, severity="major", sequence_no=current_step.sequence_no,
                        message="前文校订稿有评分下降，已保留两稿和逐项评分。此委托不能重试。",
                        observed=evidence["continuity_edit_regressions"], expected=[],
                    ))
                if termination == "length_edit_quality_regression":
                    evidence["length_edit_regressions"] = [
                        reason for reason in (result.get("quality_gate_reasons") or [])
                        if isinstance(reason, str) and reason.startswith("length_edit:")
                    ]
                    for reason in result.get("quality_gate_reasons") or []:
                        if isinstance(reason, str) and reason.startswith("chapter_boundary:content_length_above_boundary:"):
                            ceiling = reason.rsplit(":", 1)[-1]
                            if ceiling.isdecimal() and len(ceiling) <= 8:
                                evidence["chapter_hard_maximum"] = int(ceiling)
                    findings.append(NovelOrchestrationRecoveryFinding(
                        code=termination, severity="major", sequence_no=current_step.sequence_no,
                        message="精简稿未达到原稿的质量要求，已保留原稿与复审记录。请复核退步项，不能直接重试。",
                        observed=evidence["length_edit_regressions"], expected=[],
                    ))
            evidence.update(
                {
                    "queue_status": control.get("queue_status") if control else None,
                    "execution_status": run.get("execution_status"),
                    "workflow_status": run.get("workflow_status"),
                    "quality_gate_passed": run.get("quality_gate_passed"),
                    "draft_resumable": bool(run.get("resumable")),
                    "draft_characters": len(
                        str(run.get("latest_content") or "")
                    ),
                    "committee_decision": committee.get("decision"),
                    "committee_findings": len(committee.get("findings", []))
                    if isinstance(committee.get("findings"), list)
                    else None,
                    "critic_failures": len(committee.get("critic_failures", []))
                    if isinstance(committee.get("critic_failures"), list)
                    else None,
                }
            )
        provider_balance_blocked = (
            _workflow_run_has_insufficient_balance_blocker(run, control)
        )
        if provider_balance_blocked:
            reasons.append("provider_insufficient_balance")
            findings.append(
                NovelOrchestrationRecoveryFinding(
                    code="provider_insufficient_balance",
                    severity="major",
                    message=(
                        "LLM 提供方返回 HTTP 402；当前草稿已保留但质量门未通过。"
                        "补足额度后，可显式 retry 并从该草稿继续。"
                    ),
                    sequence_no=(
                        current_step.sequence_no
                        if current_step is not None
                        else None
                    ),
                    observed="provider_insufficient_balance",
                    expected="provider balance restored before retry",
                )
            )

        manuscript_detail = None
        accepted_matches_candidate = False
        if current_step is not None and current_step.manuscript_chapter_id:
            try:
                manuscript_detail = self.manuscript_service.get_chapter(
                    novel_id,
                    str(current_step.manuscript_chapter_id),
                )
            except (ManuscriptConflictError, ManuscriptNotFoundError):
                reasons.append("manuscript_candidate_missing")
                findings.append(
                    NovelOrchestrationRecoveryFinding(
                        code="manuscript_candidate_missing",
                        severity="critical",
                        message="当前章节候选正文不存在，不能把它作为恢复依据。",
                        sequence_no=current_step.sequence_no,
                    )
                )
            if manuscript_detail is not None and manuscript_detail.accepted is not None:
                accepted = manuscript_detail.accepted
                accepted_matches_candidate = bool(
                    accepted.is_accepted
                    and accepted.revision == current_step.candidate_revision
                    and accepted.source_workflow_run_id
                    == current_step.workflow_run_id
                    and accepted.source_chapter_plan_id
                    == current_step.chapter_plan_id
                    and accepted.source_chapter_plan_revision
                    == current_step.chapter_plan_revision
                    and accepted.source_story_arc_id == current_step.arc_id
                    and accepted.source_story_arc_revision == current_step.arc_revision
                )
                evidence["accepted_revision"] = accepted.revision
                evidence["candidate_revision"] = current_step.candidate_revision

        # Arc Review is advisory for an active chapter but becomes a hard
        # recovery gate when it has non-blocking findings that need author
        # attention.  A not_ready report is handled by the chapter gates above.
        if current_step is not None:
            try:
                from app.arc_review.service import ArcReviewService

                arc_report = ArcReviewService(
                    novel_service=self.novel_service,
                    manuscript_service=self.manuscript_service,
                    workflow_storage=self.workflow_queue.run_storage,
                ).review(novel_id, current_step.arc_id)
                arc_review_status = arc_report.status
                evidence["arc_review_status"] = arc_report.status
                previous_arc = self._previous_arc_review(detail, current_step, crossing_only=False)
                if previous_arc:
                    evidence["previous_arc_review"] = previous_arc
                    if previous_arc["status"] != "pass":
                        reasons.append("previous_arc_review_required")
                    if previous_arc["status"] == "not_ready":
                        arc_review_status = "unavailable"
                if arc_report.status == "review_required":
                    reasons.append("arc_review_required")
                    findings.append(
                        NovelOrchestrationRecoveryFinding(
                            code="arc_review_required",
                            severity="major",
                            message="当前 Story Arc 存在需要作者处理的跨章节质量或连续性问题。",
                            sequence_no=current_step.sequence_no,
                            observed=arc_report.status,
                            expected="pass",
                        )
                    )
            except Exception as exc:
                # Do not silently treat an unavailable cross-chapter report as
                # a clean arc.  The report remains read-only and fail-closed.
                arc_review_status = "unavailable"
                reasons.append("arc_review_unavailable")
                findings.append(
                    NovelOrchestrationRecoveryFinding(
                        code="arc_review_unavailable",
                        severity="major",
                        message="跨章节 Arc Review 无法完成，恢复需要先重新审阅。",
                        sequence_no=current_step.sequence_no,
                        observed=str(exc),
                    )
                )

        review_blocked = False
        if detail.status == "waiting_for_acceptance":
            review_blocked = not accepted_matches_candidate
            if review_blocked:
                reasons.append("candidate_acceptance_required")
                findings.append(
                    NovelOrchestrationRecoveryFinding(
                        code="candidate_acceptance_required",
                        severity="major",
                        message="当前候选正文尚未被作者接受，不能向后续章节投影连续性。",
                        sequence_no=current_step.sequence_no if current_step else None,
                        observed=False,
                        expected=True,
                    )
                )
        if run is not None and (
            run.get("workflow_status") in {"review_required", "review_failed"}
            or committee.get("decision") not in (None, "pass")
            or committee.get("findings")
            or committee.get("critic_failures")
            or committee.get("hard_gate_failures")
        ):
            review_blocked = True
            reasons.append("workflow_review_required")
            findings.append(
                NovelOrchestrationRecoveryFinding(
                    code="workflow_review_required",
                    severity="major",
                    message="Workflow/Committee 证据要求针对当前章节复核或重写。",
                    sequence_no=current_step.sequence_no if current_step else None,
                    observed={
                        "workflow_status": run.get("workflow_status"),
                        "committee_decision": committee.get("decision"),
                    },
                    expected="pass",
                )
            )

        workflow_ready_for_advance = bool(
            detail.status == "waiting_for_workflow"
            and control is not None
            and control.get("queue_status") == "completed"
            and run is not None
            and run.get("execution_status") == "succeeded"
            and run.get("quality_gate_passed")
        )

        if detail.status == "completed":
            status = "completed"
            recommended_action = "none"
        elif plan_stale:
            status = "blocked_by_stale_plan"
            recommended_action = "refresh_plan"
        elif prior_blockers:
            status = "blocked_by_prior_chapter"
            recommended_action = "advance"
        elif review_blocked:
            status = "blocked_by_review"
            recommended_action = (
                "accept_candidate"
                if detail.status == "waiting_for_acceptance"
                else "retry"
            )
        elif arc_review_status in {"review_required", "unavailable"}:
            status = "arc_review_required"
            recommended_action = "review_arc"
        elif detail.status == "paused":
            status = "paused"
            recommended_action = "resume"
        elif (
            detail.status == "waiting_for_workflow"
            and control is not None
            and control.get("queue_status") in self.ACTIVE_QUEUE_STATUSES
        ):
            status = "in_progress"
            recommended_action = "wait_for_workflow"
        elif detail.status == "waiting_for_acceptance" and accepted_matches_candidate:
            status = "ready_to_retry"
            recommended_action = "advance"
        elif workflow_ready_for_advance:
            status = "ready_to_retry"
            recommended_action = "advance"
        else:
            status = "ready_to_retry"
            recommended_action = "retry"

        if (detail.workflow.production_mode == "authorized_auto"
                and current_step is not None and run is not None
                and not workflow_ready_for_advance):
            attempts = self._chapter_attempts(detail, current_step)
            limit = detail.queue.max_chapter_attempts
            evidence.update(chapter_attempts_spent=attempts.charged, chapter_attempt_limit=limit)
            if not attempts.active and attempts.charged >= limit:
                reasons.append("chapter_attempt_limit_reached")
                if recommended_action == "retry":
                    status, recommended_action = "blocked_by_review", "none"
                findings.append(NovelOrchestrationRecoveryFinding(
                    code="chapter_attempt_limit_reached", severity="major",
                    message="本章累计尝试次数已达授权上限，已保留全部运行记录。",
                    sequence_no=current_step.sequence_no, observed=attempts.charged, expected=limit,
                ))
        review_stop = termination is not None
        if detail.status == "failed" and current_step and current_step.workflow_run_id:
            from .plan_rebind import HEAD, active_authorization

            if HEAD in detail.metadata and (run is None or
                    run["request"].get("chapter_plan_revision") != current_step.chapter_plan_revision):
                if run is None or not active_authorization(detail):
                    review_stop = True
                    if run is not None:
                        reasons.append("plan_rebind_authorization_required")
                        findings.append(NovelOrchestrationRecoveryFinding(
                            code="plan_rebind_authorization_required", severity="major",
                            message="改纲后原自动授权已撤销或到期，不能重新起稿。",
                            sequence_no=current_step.sequence_no,
                        ))
                else:
                    evidence["replanned_draft"] = {
                        "from_revision": run["request"]["chapter_plan_revision"],
                        "to_revision": current_step.chapter_plan_revision,
                        "remaining_attempts": max(0, evidence["chapter_attempt_limit"]
                                                  - evidence["chapter_attempts_spent"]),
                    }
                    evidence["draft_resumable"] = False
                    review_stop = review_stop or review_blocked
        if review_stop and recommended_action == "retry":
            status, recommended_action = "blocked_by_review", "none"
        retry_allowed = (
            status == "ready_to_retry" and recommended_action == "retry"
        ) or bool(
            provider_balance_blocked
            and not review_stop
            and "chapter_attempt_limit_reached" not in reasons
            and detail.status == "failed"
            and not plan_stale
            and not prior_blockers
            and arc_review_status not in {"review_required", "unavailable"}
        )
        advance_allowed = bool(
            (
                detail.status == "waiting_for_acceptance"
                and accepted_matches_candidate
            )
            or workflow_ready_for_advance
        ) and not plan_stale and not prior_blockers and not review_blocked and (
            arc_review_status not in {"review_required", "unavailable"}
        )
        affected = (
            [
                item.sequence_no
                for item in detail.steps
                if current_sequence is not None
                and item.sequence_no >= current_sequence
            ]
            if current_sequence is not None
            else []
        )
        if prior_blockers:
            affected = sorted(
                set(affected).union(
                    item.sequence_no
                    for item in detail.steps
                    if item.sequence_no in prior_blockers
                )
            )
        return NovelOrchestrationRecovery(
            novel_id=novel_id,
            orchestration_id=orchestration_id,
            orchestration_revision=detail.revision,
            status=status,
            retry_allowed=retry_allowed,
            advance_allowed=advance_allowed,
            recommended_action=recommended_action,
            current_sequence_no=current_step.sequence_no if current_step else None,
            current_chapter_number=current_step.chapter_number if current_step else None,
            current_arc_id=current_step.arc_id if current_step else None,
            current_arc_revision=current_step.arc_revision if current_step else None,
            affected_sequence_nos=affected,
            blocks_following_chapters=bool(affected and status != "completed"),
            arc_review_required=arc_review_status in {"review_required", "unavailable"},
            reusable_checkpoint=checkpoint,
            reasons=list(dict.fromkeys(reasons)),
            findings=findings,
            evidence=evidence,
            generated_at=datetime.now(timezone.utc).isoformat(),
        )

    def recover(
        self,
        novel_id: str,
        orchestration_id: str,
        *,
        expected_revision: int,
        action: str,
        reset_attempts: bool = True,
        user_id: str | None = None,
    ) -> NovelOrchestrationDetail:
        """Execute only an action explicitly permitted by the read-only assessment."""

        assessment = self.assess_recovery(
            novel_id,
            orchestration_id,
            expected_revision=expected_revision,
            user_id=user_id,
        )
        normalized = str(action or "").strip().lower()
        updated: NovelOrchestrationDetail
        if normalized == "retry":
            if not assessment.retry_allowed:
                raise NovelOrchestrationConflictError(
                    "Recovery assessment does not permit retry; "
                    f"status={assessment.status}, "
                    f"recommended_action={assessment.recommended_action}."
                )
            updated = self.retry(
                novel_id,
                orchestration_id,
                expected_revision=expected_revision,
                reset_attempts=reset_attempts,
                user_id=user_id,
            )
        elif normalized == "advance":
            if not assessment.advance_allowed:
                raise NovelOrchestrationConflictError(
                    "Recovery assessment does not permit advance; "
                    f"status={assessment.status}, "
                    f"recommended_action={assessment.recommended_action}."
                )
            updated = self.advance(
                novel_id,
                orchestration_id,
                expected_revision=expected_revision,
                user_id=user_id,
            )
        elif normalized == "resume":
            if assessment.status != "paused":
                raise NovelOrchestrationConflictError(
                    "Recovery assessment does not permit resume; "
                    f"status={assessment.status}."
                )
            updated = self.resume(
                novel_id,
                orchestration_id,
                expected_revision=expected_revision,
                user_id=user_id,
            )
        else:
            raise NovelOrchestrationConflictError(
                "Unsupported recovery action. Use retry, advance, or resume."
            )
        return self.storage.record_recovery_action(
            novel_id,
            orchestration_id,
            expected_revision=updated.revision,
            action=normalized,
            assessment_revision=assessment.orchestration_revision,
            assessment_status=assessment.status,
            recommended_action=assessment.recommended_action,
            payload={
                "assessment_reasons": assessment.reasons,
                "affected_sequence_nos": assessment.affected_sequence_nos,
                "reusable_checkpoint": (
                    assessment.reusable_checkpoint.model_dump(mode="json")
                    if assessment.reusable_checkpoint is not None
                    else None
                ),
            },
        )

    def advance(
        self,
        novel_id: str,
        orchestration_id: str,
        *,
        expected_revision: int,
        user_id: str | None = None,
    ) -> NovelOrchestrationDetail:
        detail = self.storage.get(novel_id, orchestration_id)
        self._assert_owner(detail, user_id)
        if detail.revision != expected_revision:
            raise NovelOrchestrationConflictError(
                "Novel Orchestration revision conflict: "
                f"expected={expected_revision}, current={detail.revision}."
            )

        for _ in range(4):
            if detail.status in {"completed", "failed", "paused"}:
                return detail
            if detail.status == "ready":
                return self._enqueue_current(detail)

            step = self._current_step(detail)
            if detail.status == "waiting_for_workflow":
                if not step.workflow_run_id:
                    return self.storage.mark_failed(
                        novel_id,
                        orchestration_id,
                        expected_revision=detail.revision,
                        error="Current chapter has no Workflow Run binding.",
                    )
                try:
                    control = self.workflow_queue.get_control(
                        step.workflow_run_id
                    )
                    run = self.workflow_queue.run_storage.get_run(
                        step.workflow_run_id
                    )
                except KeyError as exc:
                    return self.storage.mark_failed(
                        novel_id,
                        orchestration_id,
                        expected_revision=detail.revision,
                        error=str(exc),
                    )
                if control["queue_status"] in self.ACTIVE_QUEUE_STATUSES:
                    return detail
                if run["execution_status"] == "resumable":
                    # A retained draft permits explicit recovery. Background
                    # advance must respect the committee's review-only stop.
                    result = run.get("result") or {}
                    reason = nonretryable_workflow_blocker(result.get("metadata") or {})
                    if reason:
                        return self.storage.mark_failed(
                            novel_id,
                            orchestration_id,
                            expected_revision=detail.revision,
                            error=f"{reason}: draft retained for explicit review resolution.",
                        )
                    if _workflow_run_has_insufficient_balance_blocker(
                        run,
                        control,
                    ):
                        return self.storage.mark_failed(
                            novel_id,
                            orchestration_id,
                            expected_revision=detail.revision,
                            error=(
                                "The LLM provider returned HTTP 402 "
                                "(insufficient balance). The quality gate "
                                "did not pass; the draft checkpoint is retained. "
                                "Restore provider balance, then explicitly retry "
                                "to resume from this draft."
                            ),
                        )
                    return self._enqueue_current(
                        detail,
                        retry=True,
                        workflow_attempt=step.workflow_attempt + 1,
                    )
                if (
                    control["queue_status"] == "completed"
                    and run["execution_status"] == "succeeded"
                    and run["quality_gate_passed"]
                ):
                    try:
                        detail = self._import_candidate(detail, step)
                        continue
                    except Exception as exc:
                        return self.storage.mark_failed(
                            novel_id,
                            orchestration_id,
                            expected_revision=detail.revision,
                            error=str(exc),
                        )
                error = (
                    run.get("error")
                    or control.get("last_error")
                    or (
                        "Workflow did not produce a completed, "
                        "quality-gate-passed candidate."
                    )
                )
                return self.storage.mark_failed(
                    novel_id,
                    orchestration_id,
                    expected_revision=detail.revision,
                    error=error,
                )

            if detail.status == "waiting_for_acceptance":
                if not step.manuscript_chapter_id:
                    return self.storage.mark_failed(
                        novel_id,
                        orchestration_id,
                        expected_revision=detail.revision,
                        error="Current chapter has no Manuscript candidate.",
                    )
                manuscript = self.manuscript_service.get_chapter(
                    novel_id,
                    step.manuscript_chapter_id,
                )
                accepted = manuscript.accepted
                if (
                    accepted is None
                    or accepted.revision != step.candidate_revision
                    or accepted.source_workflow_run_id
                    != step.workflow_run_id
                ):
                    if detail.workflow.production_mode == "authorized_auto":
                        detail = self._try_auto_accept(detail, step)
                        if detail.status == "ready":
                            # Leave the next chapter durable and unqueued.
                            # Background orchestration recovery first settles
                            # accepted-state projections before advancing it.
                            return detail
                        return detail
                    return detail
                detail = self.storage.mark_accepted(
                    novel_id,
                    orchestration_id,
                    expected_revision=detail.revision,
                    accepted_revision=accepted.revision,
                )
                continue

        return detail

    def pause(
        self,
        novel_id: str,
        orchestration_id: str,
        *,
        expected_revision: int,
        user_id: str | None = None,
    ) -> NovelOrchestrationDetail:
        detail = self.storage.get(novel_id, orchestration_id)
        self._assert_owner(detail, user_id)
        return self.storage.pause(
            novel_id,
            orchestration_id,
            expected_revision=expected_revision,
        )

    def revoke_authorization(
        self,
        novel_id: str,
        orchestration_id: str,
        *,
        expected_revision: int,
        reason: str = "author_revoked",
        user_id: str | None = None,
    ) -> NovelOrchestrationDetail:
        detail = self.storage.get(novel_id, orchestration_id)
        self._assert_owner(detail, user_id)
        return self.storage.revoke_authorization(
            novel_id,
            orchestration_id,
            expected_revision=expected_revision,
            reason=reason,
        )

    def update_authorization(
        self,
        novel_id: str,
        orchestration_id: str,
        *,
        expected_revision: int,
        authorization_id: str,
        authorization_revision: int,
        authorization_expires_at: datetime,
        reason: str = "author_updated",
    ) -> NovelOrchestrationDetail:
        return self.storage.update_authorization(
            novel_id,
            orchestration_id,
            expected_revision=expected_revision,
            authorization_id=authorization_id,
            authorization_revision=authorization_revision,
            authorization_expires_at=authorization_expires_at,
            reason=reason,
        )

    def resume(
        self,
        novel_id: str,
        orchestration_id: str,
        *,
        expected_revision: int,
        user_id: str | None = None,
    ) -> NovelOrchestrationDetail:
        detail = self.storage.get(novel_id, orchestration_id)
        self._assert_owner(detail, user_id)
        from .state_rebind import assert_rebind_projections

        assert_rebind_projections(self, detail)
        resumed = self.storage.resume(
            novel_id,
            orchestration_id,
            expected_revision=expected_revision,
        )
        return self.advance(
            novel_id,
            orchestration_id,
            expected_revision=resumed.revision,
            user_id=user_id,
        )

    def retry(
        self,
        novel_id: str,
        orchestration_id: str,
        *,
        expected_revision: int,
        reset_attempts: bool = True,
        user_id: str | None = None,
    ) -> NovelOrchestrationDetail:
        detail = self.storage.get(novel_id, orchestration_id)
        self._assert_owner(detail, user_id)
        if detail.revision != expected_revision:
            raise NovelOrchestrationConflictError(
                "Novel Orchestration revision conflict: "
                f"expected={expected_revision}, current={detail.revision}."
            )
        if detail.status not in {"failed", "waiting_for_acceptance"}:
            raise NovelOrchestrationConflictError(
                "Only a failed or candidate-waiting Novel Orchestration "
                "can be retried."
            )
        step = self._current_step(detail)
        request = self._workflow_request(detail, step)
        self._validate_grounding(request)

        if detail.status == "waiting_for_acceptance":
            return self._enqueue_current(
                detail,
                retry=True,
                workflow_attempt=step.workflow_attempt + 1,
            )

        if step.workflow_run_id:
            try:
                control = self.workflow_queue.get_control(step.workflow_run_id)
                run = self.workflow_queue.run_storage.get_run(
                    step.workflow_run_id
                )
            except KeyError:
                from .plan_rebind import HEAD

                if HEAD in detail.metadata:
                    raise NovelOrchestrationConflictError("Replanned chapter workflow is missing.")
                control = None
                run = None
            if run:
                reason = nonretryable_workflow_blocker((run.get("result") or {}).get("metadata") or {})
                if reason:
                    raise NovelOrchestrationConflictError(f"{reason}: explicit review resolution required.")
                if run["request"].get("chapter_plan_revision") != step.chapter_plan_revision:
                    from .plan_rebind import retry_rebound_plan

                    return retry_rebound_plan(self, detail, step, run)
            if control and control["queue_status"] in {"failed", "dead_letter"}:
                self.assert_accepted_projections(detail)
                remaining = self._remaining_job_attempts(detail, step)
                if remaining <= 0:
                    raise NovelOrchestrationConflictError(
                        f"chapter_attempt_limit_reached: chapter={step.chapter_number}"
                    )
                automatic = detail.workflow.production_mode == "authorized_auto"
                self.workflow_queue.retry_run(
                    step.workflow_run_id,
                    reset_attempts=False if automatic else reset_attempts,
                    max_attempts=(min(10, control["attempt_count"] + remaining) if automatic else None),
                    request=request,
                    timeout_seconds=self._effective_timeout_seconds(detail),
                )
                return self.storage.attach_workflow(
                    novel_id,
                    orchestration_id,
                    expected_revision=detail.revision,
                    workflow_run_id=step.workflow_run_id,
                    workflow_attempt=step.workflow_attempt + 1,
                    retry=True,
                )
            if (
                control
                and control["queue_status"] == "completed"
                and run
                and run["execution_status"] == "succeeded"
            ):
                return self.storage.attach_workflow(
                    novel_id,
                    orchestration_id,
                    expected_revision=detail.revision,
                    workflow_run_id=step.workflow_run_id,
                    workflow_attempt=step.workflow_attempt + 1,
                    retry=True,
                )
            if control and control["queue_status"] in self.ACTIVE_QUEUE_STATUSES:
                raise NovelOrchestrationConflictError(
                    "Current Workflow Run is still active."
                )

        return self._enqueue_current(
            detail,
            retry=True,
            workflow_attempt=step.workflow_attempt + 1,
        )
