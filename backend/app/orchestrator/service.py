from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from app.manuscripts.schemas import ManuscriptAcceptRequest, ManuscriptImportRequest
from app.manuscripts.service import ManuscriptService
from app.manuscripts.storage import (
    ManuscriptConflictError,
    ManuscriptNotFoundError,
    ManuscriptStorage,
)
from app.novels.service import NovelProjectService
from app.novels.storage import NovelProjectNotFoundError
from app.workflows.async_queue import WorkflowAsyncQueue
from app.workflows.grounding import (
    ChapterWorkflowGroundingConflictError,
    ChapterWorkflowGroundingNotFoundError,
    ChapterWorkflowGroundingService,
)
from app.workflows.schemas import ChapterWorkflowRequest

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
            review_max_tokens=policy.review_max_tokens,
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
        step = self._current_step(detail)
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
        key = (
            f"orchestrator:{detail.orchestration_id}:"
            f"step:{step.sequence_no}:attempt:{attempt}"
        )
        try:
            run_id, _ = self.workflow_queue.enqueue(
                request,
                idempotency_key=key,
                priority=detail.queue.priority,
                max_attempts=detail.queue.max_attempts,
                retry_base_seconds=detail.queue.retry_base_seconds,
                timeout_seconds=detail.queue.timeout_seconds,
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
        )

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
                evidence["quality_overall"] = overall
                evidence["quality_dimensions"] = dimensions
                if overall < policy.auto_accept_minimum_overall_score:
                    blockers.append("overall_score_below_auto_threshold")
                if any(
                    value < policy.auto_accept_minimum_dimension_score
                    for value in dimensions.values()
                ):
                    blockers.append("dimension_score_below_auto_threshold")
            except (KeyError, TypeError, ValueError):
                blockers.append("quality_vector_invalid")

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
            for step in sorted(detail.steps, key=lambda item: item.sequence_no):
                if step.sequence_no >= current_sequence:
                    break
                valid = step.status == "accepted" and bool(
                    step.manuscript_chapter_id and step.accepted_revision
                )
                manuscript_detail = None
                if valid:
                    try:
                        manuscript_detail = self.manuscript_service.get_chapter(
                            novel_id,
                            str(step.manuscript_chapter_id),
                        )
                    except (ManuscriptConflictError, ManuscriptNotFoundError):
                        valid = False
                accepted = manuscript_detail.accepted if manuscript_detail else None
                valid = bool(
                    valid
                    and accepted is not None
                    and accepted.is_accepted
                    and accepted.revision == step.accepted_revision
                    and (
                        not step.workflow_run_id
                        or accepted.source_workflow_run_id == step.workflow_run_id
                    )
                    and accepted.source_chapter_plan_id == step.chapter_plan_id
                    and accepted.source_chapter_plan_revision
                    == step.chapter_plan_revision
                    and accepted.source_story_arc_id == step.arc_id
                    and accepted.source_story_arc_revision == step.arc_revision
                )
                if not valid:
                    prior_blockers.append(step.sequence_no)
                    findings.append(
                        NovelOrchestrationRecoveryFinding(
                            code="prior_chapter_not_accepted",
                            severity="critical",
                            message="前置章节没有与当前编排快照精确匹配的 accepted Manuscript。",
                            sequence_no=step.sequence_no,
                            observed=step.status,
                            expected="accepted",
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
            evidence.update(
                {
                    "queue_status": control.get("queue_status") if control else None,
                    "execution_status": run.get("execution_status"),
                    "workflow_status": run.get("workflow_status"),
                    "quality_gate_passed": run.get("quality_gate_passed"),
                    "committee_decision": committee.get("decision"),
                    "committee_findings": len(committee.get("findings", []))
                    if isinstance(committee.get("findings"), list)
                    else None,
                    "critic_failures": len(committee.get("critic_failures", []))
                    if isinstance(committee.get("critic_failures"), list)
                    else None,
                }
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

        retry_allowed = status == "ready_to_retry" and recommended_action == "retry"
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
                            continue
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
                control = None
                run = None
            if control and control["queue_status"] in {"failed", "dead_letter"}:
                self.workflow_queue.retry_run(
                    step.workflow_run_id,
                    reset_attempts=reset_attempts,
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
