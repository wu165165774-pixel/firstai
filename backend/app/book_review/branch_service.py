from __future__ import annotations

import asyncio
import hashlib
import json
import re
import uuid

from datetime import datetime, timedelta, timezone

from app.chapter_length import ChapterLength
from app.manuscripts.service import ManuscriptService
from app.manuscripts.storage import ManuscriptNotFoundError, ManuscriptStorage
from app.fact_projection.service import FactProjectionService
from app.novels.service import NovelProjectService
from app.story_state.service import StoryStateNoChangeError, StoryStateService
from app.workflows.async_queue import WorkflowAsyncQueue
from app.workflows.schemas import ChapterWorkflowRequest

from .branch_storage import (
    BookRevisionBranchConflictError,
    BookRevisionBranchNotFoundError,
    BookRevisionAuthorizationNotFoundError,
    BookRevisionBranchStorage,
)
from .schemas import (
    BookReview,
    BookReviewFinding,
    BookEditorialRevisionRequest,
    BookRevisionBranch,
    BookRevisionBranchChapterSource,
    BookRevisionBranchCreateRequest,
    BookRevisionActionAuthorization,
    BookRevisionActionAuthorizationCreateRequest,
    BookRevisionActionAuthorizationRevokeRequest,
    BookRevisionActionCoordinator,
    BookRevisionActionCoordinatorStartRequest,
    BookRevisionActionCoordinatorAdvanceRequest,
    BookRevisionAuthorizedBatchRequest,
    BookRevisionExecutionPlan,
    BookRevisionBranchImpact,
    BookRevisionAssessmentBlocker,
    BookRevisionAssessmentAction,
    BookRevisionAssessmentBatchRequest,
    BookRevisionAssessmentBatchResult,
    BookRevisionAssessmentBatchStep,
    BookRevisionChapterAssessment,
    BookRevisionPostAcceptanceAssessment,
    BookRevisionContinuityRecheckReport,
    BookRevisionAssessmentActionRequest,
    BookRevisionAssessmentActionResult,
    BookRevisionAssessmentPlan,
    BookRevisionAssessmentPlanStep,
    BookRevisionTask,
    BookRevisionTaskBlocker,
    BookRevisionTaskEnqueueResult,
)
from .service import BookReviewService


class BookRevisionBranchService:
    """Plan revision work without mutating Manuscript or story authorities."""

    DEFAULT_ASSESSMENT_ACTION_LEASE_SECONDS = 15 * 60
    MAX_ACTION_AUTHORIZATION_SECONDS = 24 * 60 * 60

    def __init__(
        self,
        novel_service: NovelProjectService | None = None,
        manuscript_service: ManuscriptService | None = None,
        review_service: BookReviewService | None = None,
        storage: BookRevisionBranchStorage | None = None,
        workflow_queue: WorkflowAsyncQueue | None = None,
        fact_projection_service: FactProjectionService | None = None,
        assessment_action_lease_seconds: int = DEFAULT_ASSESSMENT_ACTION_LEASE_SECONDS,
    ) -> None:
        self.novel_service = novel_service or NovelProjectService()
        self.manuscript_service = manuscript_service or ManuscriptService(
            ManuscriptStorage(self.novel_service.storage.db_path)
        )
        self.review_service = review_service or BookReviewService(
            novel_service=self.novel_service,
            manuscript_service=self.manuscript_service,
        )
        self.storage = storage or BookRevisionBranchStorage(
            self.novel_service.storage.db_path
        )
        self.workflow_queue = workflow_queue
        self.fact_projection_service = fact_projection_service or FactProjectionService(
            manuscript_storage=ManuscriptStorage(self.storage.db_path),
            novel_service=self.novel_service,
        )
        self.assessment_action_lease_seconds = max(
            int(assessment_action_lease_seconds), 1
        )

    def _assessment_action_lease_active(
        self,
        action: BookRevisionAssessmentActionResult,
        *,
        now: datetime | None = None,
    ) -> bool:
        """Return whether a processing attempt is still owned by its worker."""
        if action.status != "processing":
            return False
        try:
            lease_refreshed_at = datetime.fromisoformat(
                action._lease_refreshed_at or action.created_at
            )
            if lease_refreshed_at.tzinfo is None:
                lease_refreshed_at = lease_refreshed_at.replace(tzinfo=timezone.utc)
        except (TypeError, ValueError):
            # An unreadable timestamp is not safe to steal.  The caller can
            # still retry explicitly after repairing the evidence.
            return True
        current = now or datetime.now(timezone.utc)
        return (
            current - lease_refreshed_at
        ).total_seconds() < self.assessment_action_lease_seconds

    def list(self, novel_id: str) -> list[BookRevisionBranch]:
        self.novel_service.get_project(novel_id)
        return self.storage.list(novel_id)

    def get(self, novel_id: str, branch_id: str) -> BookRevisionBranch:
        self.novel_service.get_project(novel_id)
        return self.storage.get(novel_id, branch_id)

    @classmethod
    def _normalize_authorization_expiry(
        cls,
        value: str,
        *,
        require_future: bool = True,
    ) -> str:
        try:
            expires_at = datetime.fromisoformat(value)
        except (TypeError, ValueError) as exc:
            raise BookRevisionBranchConflictError(
                "Authorization expiry must be a valid ISO-8601 timestamp."
            ) from exc
        if expires_at.tzinfo is None:
            raise BookRevisionBranchConflictError(
                "Authorization expiry must include a timezone."
            )
        normalized = expires_at.astimezone(timezone.utc)
        now = datetime.now(timezone.utc)
        if require_future and normalized <= now:
            raise BookRevisionBranchConflictError(
                "Authorization expiry must be in the future."
            )
        if (
            require_future
            and normalized
            > now + timedelta(seconds=cls.MAX_ACTION_AUTHORIZATION_SECONDS)
        ):
            raise BookRevisionBranchConflictError(
                "Book revision action authorization cannot exceed 24 hours."
            )
        return normalized.isoformat()

    @staticmethod
    def _validate_batch_scope(
        plan: BookRevisionAssessmentPlan,
        actions: list[BookRevisionAssessmentAction],
        *,
        require_ready: bool = False,
        completed_actions: set[BookRevisionAssessmentAction] | None = None,
    ) -> None:
        plan_steps = {item.action: item for item in plan.steps}
        positions: list[int] = []
        for action_name in actions:
            step = plan_steps.get(action_name)
            if step is None:
                raise BookRevisionBranchConflictError(
                    f"Action is not present in the current plan: {action_name}."
                )
            if require_ready and step.status != "ready":
                raise BookRevisionBranchConflictError(
                    f"Authorization can only include ready actions: {action_name}."
                )
            positions.append(step.sequence)
        if positions != sorted(positions):
            raise BookRevisionBranchConflictError(
                "Batch actions must follow the action-plan dependency order."
            )
        selected = set(actions)
        completed = completed_actions or set()
        for action_name in actions:
            step = plan_steps[action_name]
            for dependency in step.depends_on:
                dependency_step = plan_steps.get(dependency)
                if (
                    dependency not in selected
                    and dependency_step is not None
                    and dependency not in completed
                    and dependency_step.status not in {"completed", "not_required"}
                ):
                    raise BookRevisionBranchConflictError(
                        f"Batch action {action_name} requires unfinished dependency {dependency}."
                    )

    def create_action_authorization(
        self,
        novel_id: str,
        branch_id: str,
        payload: BookRevisionActionAuthorizationCreateRequest,
    ) -> tuple[BookRevisionActionAuthorization, bool]:
        """Persist a revocable, plan-bound scope without accepting Manuscript."""
        self.get(novel_id, branch_id)
        existing = self.storage.get_action_authorization_by_key(
            novel_id, branch_id, payload.idempotency_key
        )
        normalized_expiry = self._normalize_authorization_expiry(
            payload.expires_at,
            require_future=existing is None,
        )
        if existing is not None:
            if (
                existing.assessment_digest != payload.assessment_digest
                or existing.plan_digest != payload.plan_digest
                or existing.actions != list(payload.actions)
                or existing.expires_at != normalized_expiry
            ):
                raise BookRevisionBranchConflictError(
                    "Authorization idempotency key already exists with different inputs."
                )
            return existing, True
        assessment = self.post_acceptance_assessment(novel_id, branch_id)
        if assessment.assessment_digest != payload.assessment_digest:
            raise BookRevisionBranchConflictError(
                "Post-acceptance assessment is stale; refresh it before authorizing."
            )
        plan = self.assessment_action_plan(novel_id, branch_id)
        if plan.plan_digest != payload.plan_digest:
            raise BookRevisionBranchConflictError(
                "Post-acceptance action plan is stale; refresh it before authorizing."
            )
        if plan.status != "ready":
            raise BookRevisionBranchConflictError(
                "Post-acceptance action plan is not ready for authorization."
            )
        actions = list(payload.actions)
        self._validate_batch_scope(plan, actions, require_ready=True)
        now = datetime.now(timezone.utc).isoformat()
        authorization = BookRevisionActionAuthorization(
            authorization_id=f"book_revision_authorization_{uuid.uuid4().hex}",
            branch_id=branch_id,
            novel_id=novel_id,
            revision=1,
            status="active",
            assessment_digest=payload.assessment_digest,
            plan_digest=payload.plan_digest,
            actions=actions,
            expires_at=normalized_expiry,
            idempotency_key=payload.idempotency_key,
            created_at=now,
            updated_at=now,
            authorizes_manuscript_acceptance=False,
        )
        return self.storage.create_action_authorization(authorization)

    def get_action_authorization(
        self,
        novel_id: str,
        branch_id: str,
        authorization_id: str,
    ) -> BookRevisionActionAuthorization:
        self.get(novel_id, branch_id)
        return self.storage.get_action_authorization(
            novel_id, branch_id, authorization_id
        )

    def list_action_authorizations(
        self,
        novel_id: str,
        branch_id: str,
        *,
        limit: int = 100,
    ) -> list[BookRevisionActionAuthorization]:
        self.get(novel_id, branch_id)
        return self.storage.list_action_authorizations(
            novel_id, branch_id, limit=limit
        )

    def revoke_action_authorization(
        self,
        novel_id: str,
        branch_id: str,
        authorization_id: str,
        payload: BookRevisionActionAuthorizationRevokeRequest,
    ) -> tuple[BookRevisionActionAuthorization, bool]:
        self.get(novel_id, branch_id)
        return self.storage.revoke_action_authorization(
            novel_id,
            branch_id,
            authorization_id,
            expected_revision=payload.expected_revision,
            idempotency_key=payload.idempotency_key,
            reason=payload.reason,
        )

    def _coordinator_with_authorization_status(
        self,
        coordinator: BookRevisionActionCoordinator,
    ) -> BookRevisionActionCoordinator:
        """Decorate persisted coordinator state with the current auth status."""
        try:
            authorization = self.storage.get_action_authorization(
                coordinator.novel_id,
                coordinator.branch_id,
                coordinator.authorization_id,
            )
        except BookRevisionAuthorizationNotFoundError:
            return coordinator.model_copy(update={"authorization_status": "revoked"})
        return coordinator.model_copy(
            update={"authorization_status": authorization.status}
        )

    def create_action_coordinator(
        self,
        novel_id: str,
        branch_id: str,
        payload: BookRevisionActionCoordinatorStartRequest,
    ) -> tuple[BookRevisionActionCoordinator, bool]:
        """Create a durable coordinator bound to one authorization scope."""
        self.get(novel_id, branch_id)
        existing = self.storage.get_action_coordinator_by_key(
            novel_id, branch_id, payload.idempotency_key
        )
        if existing is not None:
            if (
                existing.authorization_id != payload.authorization_id
                or existing.authorization_revision != payload.authorization_revision
                or existing.assessment_digest != payload.assessment_digest
                or existing.plan_digest != payload.plan_digest
                or existing.actions != list(payload.actions)
                or existing.max_attempts_per_action != payload.max_attempts_per_action
            ):
                raise BookRevisionBranchConflictError(
                    "Coordinator idempotency key already exists with different inputs."
                )
            return self._coordinator_with_authorization_status(existing), True
        authorization = self.storage.get_action_authorization(
            novel_id, branch_id, payload.authorization_id
        )
        if authorization.revision != payload.authorization_revision:
            raise BookRevisionBranchConflictError(
                "Book revision action authorization revision is stale."
            )
        if authorization.status != "active":
            raise BookRevisionBranchConflictError(
                f"Book revision action authorization is {authorization.status}."
            )
        if (
            authorization.assessment_digest != payload.assessment_digest
            or authorization.plan_digest != payload.plan_digest
            or authorization.actions != list(payload.actions)
        ):
            raise BookRevisionBranchConflictError(
                "Coordinator scope does not match the stored authorization."
            )
        assessment = self.post_acceptance_assessment(novel_id, branch_id)
        if assessment.assessment_digest != payload.assessment_digest:
            raise BookRevisionBranchConflictError(
                "Post-acceptance assessment is stale; refresh it before starting a coordinator."
            )
        plan = self.assessment_action_plan(novel_id, branch_id)
        if plan.plan_digest != payload.plan_digest or plan.status != "ready":
            raise BookRevisionBranchConflictError(
                "Post-acceptance action plan is stale or not ready for coordination."
            )
        self._validate_batch_scope(plan, list(payload.actions), require_ready=True)
        now = datetime.now(timezone.utc).isoformat()
        coordinator = BookRevisionActionCoordinator(
            coordinator_id=f"book_revision_coordinator_{uuid.uuid4().hex}",
            branch_id=branch_id,
            novel_id=novel_id,
            revision=1,
            status="ready",
            authorization_id=authorization.authorization_id,
            authorization_revision=authorization.revision,
            authorization_status="active",
            assessment_digest=payload.assessment_digest,
            latest_assessment_digest=payload.assessment_digest,
            plan_digest=payload.plan_digest,
            actions=list(payload.actions),
            current_action_index=0,
            current_action_attempt=0,
            max_attempts_per_action=payload.max_attempts_per_action,
            steps=[],
            next_action=payload.actions[0] if payload.actions else None,
            writes_performed=False,
            candidate_only=True,
            manuscript_acceptance_performed=False,
            authorizes_manuscript_acceptance=False,
            blockers=[],
            idempotency_key=payload.idempotency_key,
            created_at=now,
            updated_at=now,
        )
        coordinator._source_digest = self._action_checkpoint_source_digest(assessment)
        stored, deduplicated = self.storage.create_action_coordinator(coordinator)
        return self._coordinator_with_authorization_status(stored), deduplicated

    def get_action_coordinator(
        self,
        novel_id: str,
        branch_id: str,
        coordinator_id: str,
    ) -> BookRevisionActionCoordinator:
        self.get(novel_id, branch_id)
        return self._coordinator_with_authorization_status(
            self.storage.get_action_coordinator(novel_id, branch_id, coordinator_id)
        )

    def list_action_coordinators(
        self,
        novel_id: str,
        branch_id: str,
        *,
        limit: int = 100,
    ) -> list[BookRevisionActionCoordinator]:
        self.get(novel_id, branch_id)
        return [
            self._coordinator_with_authorization_status(item)
            for item in self.storage.list_action_coordinators(
                novel_id, branch_id, limit=limit
            )
        ]

    async def advance_action_coordinator(
        self,
        novel_id: str,
        branch_id: str,
        coordinator_id: str,
        payload: BookRevisionActionCoordinatorAdvanceRequest,
        *,
        lease_owner: str | None = None,
    ) -> BookRevisionActionCoordinator:
        """Advance at most one authorized action and persist a recoverable tick."""
        self.get(novel_id, branch_id)
        current = self.storage.get_action_coordinator(
            novel_id, branch_id, coordinator_id
        )
        if current._last_advance_idempotency_key == payload.idempotency_key:
            return self._coordinator_with_authorization_status(
                current.model_copy(update={"idempotent": True})
            )
        if current.status in {"completed", "failed", "cancelled"}:
            raise BookRevisionBranchConflictError(
                f"Book revision coordinator is terminal: {current.status}."
            )

        authorization = self.storage.get_action_authorization(
            novel_id, branch_id, current.authorization_id
        )
        if (
            authorization.status != "active"
            or authorization.revision != current.authorization_revision
            or authorization.assessment_digest != current.assessment_digest
            or authorization.plan_digest != current.plan_digest
            or authorization.actions != current.actions
        ):
            raise BookRevisionBranchConflictError(
                "Book revision action authorization changed while the coordinator was paused."
            )
        assessment = self.post_acceptance_assessment(novel_id, branch_id)
        source_digest = self._action_checkpoint_source_digest(assessment)
        if source_digest != current._source_digest:
            raise BookRevisionBranchConflictError(
                "Accepted branch source changed while the coordinator was paused."
            )
        plan = self.assessment_action_plan(novel_id, branch_id)
        if not current.steps and plan.plan_digest != current.plan_digest:
            raise BookRevisionBranchConflictError(
                "Post-acceptance action plan changed before the coordinator started."
            )
        coordinator_completed = {
            item.action
            for item in current.steps
            if item.status in {"completed", "skipped"}
        }
        self._validate_batch_scope(
            plan,
            current.actions,
            completed_actions=coordinator_completed,
        )
        if plan.status not in {"ready", "complete"}:
            raise BookRevisionBranchConflictError(
                "Post-acceptance action plan is no longer executable."
            )

        claimed, idempotent, did_claim = self.storage.claim_action_coordinator(
            novel_id,
            branch_id,
            coordinator_id,
            expected_revision=payload.expected_revision,
            idempotency_key=payload.idempotency_key,
            lease_seconds=self.assessment_action_lease_seconds,
            lease_owner=lease_owner,
        )
        if idempotent or not did_claim:
            return self._coordinator_with_authorization_status(claimed)

        lease_token = claimed._lease_token
        if not lease_token:
            raise BookRevisionBranchConflictError("Coordinator lease token is missing.")
        working = claimed.model_copy(deep=True)
        working._source_digest = claimed._source_digest
        working._active_action_key = claimed._active_action_key

        def finish() -> BookRevisionActionCoordinator:
            if (
                working.status in {"completed", "failed", "cancelled"}
                and working.completed_at is None
            ):
                working.completed_at = datetime.now(timezone.utc).isoformat()
            working.next_action = (
                working.actions[working.current_action_index]
                if working.current_action_index < len(working.actions)
                else None
            )
            stored = self.storage.finish_action_coordinator_tick(
                working,
                expected_revision=claimed.revision,
                lease_token=lease_token,
            )
            return self._coordinator_with_authorization_status(stored)

        if working.current_action_index >= len(working.actions):
            working.status = "completed"
            working.completed_at = datetime.now(timezone.utc).isoformat()
            working._active_action_key = None
            return finish()

        action_name = working.actions[working.current_action_index]
        step = next((item for item in plan.steps if item.action == action_name), None)
        if step is None:
            working.status = "failed"
            working.blockers = [
                BookRevisionAssessmentBlocker(
                    code="coordinator_action_removed",
                    message=f"当前 action-plan 已移除动作：{action_name}。",
                )
            ]
            return finish()
        if step.status in {"completed", "not_required"}:
            working.steps.append(
                BookRevisionAssessmentBatchStep(
                    sequence=step.sequence,
                    action=action_name,
                    status="skipped",
                    action_id=step.latest_action_id,
                    assessment_digest=assessment.assessment_digest,
                )
            )
            working.current_action_index += 1
            working.current_action_attempt = 0
            working._active_action_key = None
            working.status = "completed" if working.current_action_index >= len(working.actions) else "ready"
            if working.status == "completed":
                working.completed_at = datetime.now(timezone.utc).isoformat()
            return finish()
        if step.status == "blocked":
            working.status = "failed"
            working.blockers = list(step.blockers)
            return finish()

        nested = self.storage.get_latest_assessment_action(
            novel_id, branch_id, action_name
        )
        nested_key = working._active_action_key
        if step.status == "processing" and nested is not None:
            if self._assessment_action_lease_active(nested):
                working.steps.append(
                    BookRevisionAssessmentBatchStep(
                        sequence=step.sequence,
                        action=action_name,
                        status="processing",
                        action_id=nested.action_id,
                        assessment_digest=assessment.assessment_digest,
                        result=nested.result,
                        blockers=nested.blockers,
                    )
                )
                working.status = "waiting"
                working.latest_assessment_digest = assessment.assessment_digest
                return finish()
            # The nested lease expired. Start a new, auditable attempt.
            working.current_action_attempt += 1
            working._active_action_key = None
            nested_key = None
        if not nested_key:
            nested_key = (
                f"book-revision-coordinator-step:{coordinator_id}:"
                f"{working.current_action_index}:attempt:{working.current_action_attempt}"
            )
            working._active_action_key = nested_key
        heartbeat_stop = asyncio.Event()
        heartbeat_errors: list[Exception] = []

        async def heartbeat() -> None:
            # Keep a long-running nested action owned by this request.  The
            # durable row remains the source of truth, so a lost heartbeat
            # causes the final compare-and-swap to fail closed.
            interval = max(
                min(self.assessment_action_lease_seconds / 3.0, 30.0),
                0.1,
            )
            while True:
                try:
                    await asyncio.wait_for(heartbeat_stop.wait(), timeout=interval)
                    return
                except asyncio.TimeoutError:
                    try:
                        self.storage.refresh_action_coordinator_lease(
                            novel_id,
                            branch_id,
                            coordinator_id,
                            expected_revision=claimed.revision,
                            lease_token=lease_token,
                            lease_seconds=self.assessment_action_lease_seconds,
                        )
                    except Exception as exc:  # pragma: no cover - race dependent
                        heartbeat_errors.append(exc)
                        return

        heartbeat_task = asyncio.create_task(
            heartbeat(),
            name=f"book-revision-coordinator-heartbeat:{coordinator_id}",
        )
        try:
            nested_result = await self.execute_assessment_action(
                novel_id,
                branch_id,
                BookRevisionAssessmentActionRequest(
                    assessment_digest=assessment.assessment_digest,
                    action=action_name,
                    idempotency_key=nested_key,
                ),
            )
        finally:
            heartbeat_stop.set()
            await heartbeat_task
        if heartbeat_errors:
            raise BookRevisionBranchConflictError(
                "Book revision coordinator heartbeat lost its lease."
            ) from heartbeat_errors[0]
        working.latest_assessment_digest = nested_result.assessment_digest
        working.writes_performed = working.writes_performed or nested_result.writes_performed
        step_status = {
            "completed": "completed",
            "processing": "processing",
            "failed": "failed",
        }.get(nested_result.status, "failed")
        working.steps.append(
            BookRevisionAssessmentBatchStep(
                sequence=step.sequence,
                action=action_name,
                status=step_status,
                action_id=nested_result.action_id,
                assessment_digest=nested_result.assessment_digest,
                result=nested_result.result,
                blockers=nested_result.blockers,
            )
        )
        if nested_result.status == "completed":
            working.current_action_index += 1
            working.current_action_attempt = 0
            working._active_action_key = None
            working.status = "completed" if working.current_action_index >= len(working.actions) else "ready"
            if working.status == "completed":
                working.completed_at = datetime.now(timezone.utc).isoformat()
        elif nested_result.status == "processing":
            working.status = "waiting"
        else:
            if working.current_action_attempt >= working.max_attempts_per_action:
                working.status = "failed"
                working.blockers = list(nested_result.blockers)
                working.completed_at = datetime.now(timezone.utc).isoformat()
            else:
                working.status = "ready"
                working._active_action_key = None
                working.blockers = list(nested_result.blockers)
        return finish()

    def _assert_action_authorization(
        self,
        novel_id: str,
        branch_id: str,
        payload: BookRevisionAuthorizedBatchRequest,
    ) -> BookRevisionActionAuthorization:
        authorization = self.storage.get_action_authorization(
            novel_id, branch_id, payload.authorization_id
        )
        if authorization.revision != payload.authorization_revision:
            raise BookRevisionBranchConflictError(
                "Book revision action authorization revision is stale."
            )
        if authorization.status != "active":
            raise BookRevisionBranchConflictError(
                f"Book revision action authorization is {authorization.status}."
            )
        if (
            authorization.assessment_digest != payload.assessment_digest
            or authorization.plan_digest != payload.plan_digest
            or authorization.actions != list(payload.actions)
        ):
            raise BookRevisionBranchConflictError(
                "Authorized batch does not match the stored branch authorization scope."
            )
        return authorization

    @staticmethod
    def _action_checkpoint_source_digest(
        assessment: BookRevisionPostAcceptanceAssessment,
    ) -> str:
        """Fingerprint accepted sources so a refreshed assessment can resume safely."""
        payload = [
            {
                "chapter_number": item.chapter_number,
                "role": item.role,
                "manuscript_chapter_id": item.manuscript_chapter_id,
                "current_accepted_revision": item.current_accepted_revision,
                "current_content_hash": item.current_content_hash,
                "branch_candidate_accepted": item.branch_candidate_accepted,
            }
            for item in assessment.chapters
        ]
        return hashlib.sha256(
            json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()

    def _workflow_metadata(self, workflow_run_id: str | None) -> dict[str, object]:
        """Read source binding metadata without making Workflow authoritative."""
        if not workflow_run_id:
            return {}
        try:
            run = self.manuscript_service.workflow_storage.get_run(
                str(workflow_run_id)
            )
        except (KeyError, TypeError, ValueError):
            return {}
        request = run.get("request") if isinstance(run, dict) else {}
        result = run.get("result") if isinstance(run, dict) else {}
        request_metadata = (
            request.get("metadata")
            if isinstance(request, dict)
            and isinstance(request.get("metadata"), dict)
            else {}
        )
        result_metadata = (
            result.get("metadata")
            if isinstance(result, dict)
            and isinstance(result.get("metadata"), dict)
            else {}
        )
        metadata = dict(request_metadata)
        metadata.update(result_metadata)
        return metadata

    def _is_branch_candidate(
        self,
        branch: BookRevisionBranch,
        source: BookRevisionBranchChapterSource,
        revision: object | None,
    ) -> bool:
        if revision is None:
            return False
        metadata = self._workflow_metadata(
            getattr(revision, "source_workflow_run_id", None)
        )
        try:
            source_revision = int(
                metadata.get("source_accepted_revision", -1)
            )
        except (TypeError, ValueError):
            source_revision = -1
        return (
            metadata.get("generation_target") == "book_revision"
            and metadata.get("book_revision_branch_id") == branch.branch_id
            and metadata.get("source_manuscript_chapter_id")
            == source.manuscript_chapter_id
            and source_revision == source.accepted_revision
            and metadata.get("source_content_hash") == source.content_hash
        )

    def post_acceptance_assessment(
        self,
        novel_id: str,
        branch_id: str,
    ) -> BookRevisionPostAcceptanceAssessment:
        """Return a read-only, fail-closed post-acceptance impact report.

        The report deliberately does not enqueue rechecks or replay state. It
        only observes accepted Manuscript, projection outboxes, and the latest
        Book Review so a later controlled scheduler can act on explicit data.
        """
        branch = self.get(novel_id, branch_id)
        report = self.review_service.review(novel_id)
        story_state_service = getattr(self.review_service, "story_state_service", None)
        if story_state_service is None:
            story_state_service = StoryStateService(
                manuscript_storage=ManuscriptStorage(self.storage.db_path),
                novel_service=self.novel_service,
            )

        source_by_number = {
            item.chapter_number: item for item in branch.source_chapters
        }
        direct_numbers = list(branch.impact.direct_chapter_numbers)
        downstream_numbers = list(branch.impact.downstream_chapter_numbers)
        chapters: list[BookRevisionChapterAssessment] = []
        blockers: list[BookRevisionAssessmentBlocker] = []
        branch_accepted: list[int] = []
        pending_candidates: list[int] = []
        external_changes: list[int] = []
        fact_pending: list[int] = []
        fact_counts: dict[str, int] = {}
        story_counts: dict[str, int] = {}

        def add_blocker(
            code: str,
            message: str,
            chapter_number: int | None = None,
        ) -> BookRevisionAssessmentBlocker:
            item = BookRevisionAssessmentBlocker(
                code=code,
                message=message,
                chapter_number=chapter_number,
            )
            blockers.append(item)
            return item

        for chapter_number in direct_numbers:
            source = source_by_number.get(chapter_number)
            chapter_blockers: list[BookRevisionAssessmentBlocker] = []
            if source is None:
                chapter_blockers.append(add_blocker(
                    "accepted_source_missing",
                    f"第 {chapter_number} 章没有分支冻结的 accepted 来源。",
                    chapter_number,
                ))
                chapters.append(BookRevisionChapterAssessment(
                    chapter_number=chapter_number,
                    role="direct",
                    acceptance_status="missing",
                    fact_projection_status="unknown",
                    story_state_projection_status="unknown",
                    continuity_recheck_status="blocked",
                    blockers=chapter_blockers,
                ))
                continue

            try:
                detail = self.manuscript_service.get_chapter(
                    novel_id,
                    source.manuscript_chapter_id,
                )
            except ManuscriptNotFoundError:
                detail = None
            accepted = detail.accepted if detail is not None else None
            latest = detail.latest if detail is not None else None
            accepted_status = "missing"
            branch_candidate_accepted = False
            candidate_revision = None
            candidate_run_id = None
            if accepted is None:
                add = add_blocker(
                    "accepted_revision_missing",
                    f"第 {chapter_number} 章当前没有 accepted Manuscript。",
                    chapter_number,
                )
                chapter_blockers.append(add)
            elif (
                accepted.revision == source.accepted_revision
                and accepted.content_hash == source.content_hash
            ):
                accepted_status = "unchanged"
                if latest is not None and self._is_branch_candidate(
                    branch,
                    source,
                    latest,
                ):
                    candidate_revision = latest.revision
                    candidate_run_id = latest.source_workflow_run_id
                    if latest.revision != accepted.revision:
                        accepted_status = "candidate_pending_acceptance"
                        pending_candidates.append(chapter_number)
            else:
                if self._is_branch_candidate(branch, source, accepted):
                    accepted_status = "branch_candidate_accepted"
                    branch_candidate_accepted = True
                    candidate_revision = accepted.revision
                    candidate_run_id = accepted.source_workflow_run_id
                    branch_accepted.append(chapter_number)
                else:
                    accepted_status = "external_change"
                    external_changes.append(chapter_number)
                    chapter_blockers.append(add_blocker(
                        "accepted_revision_changed_outside_branch",
                        f"第 {chapter_number} 章 accepted revision/hash 已变化，但来源不是该修订分支。",
                        chapter_number,
                    ))

            fact_status = "not_required"
            story_status = "not_required"
            if branch_candidate_accepted and accepted is not None:
                try:
                    fact_status = self.manuscript_service.get_fact_projection(
                        novel_id,
                        source.manuscript_chapter_id,
                        accepted.revision,
                    ).status
                except Exception as exc:
                    fact_status = "unknown"
                    chapter_blockers.append(add_blocker(
                        "fact_projection_unavailable",
                        f"第 {chapter_number} 章事实投影状态不可读取：{str(exc)[:500]}",
                        chapter_number,
                    ))
                revision = self.manuscript_service.get_revision(
                    novel_id,
                    source.manuscript_chapter_id,
                    accepted.revision,
                )
                if revision.candidate_facts or revision.story_state_proposal:
                    job = story_state_service.storage.find_projection_job(
                        novel_id,
                        source.manuscript_chapter_id,
                        accepted.revision,
                    )
                    if job is None:
                        story_status = "missing"
                        chapter_blockers.append(add_blocker(
                            "story_state_projection_missing",
                            f"第 {chapter_number} 章 accepted Story State projection outbox 不存在。",
                            chapter_number,
                        ))
                    else:
                        story_status = job.status
                else:
                    story_status = "not_required"
                if fact_status in {"pending", "processing", "failed", "unknown"}:
                    fact_pending.append(chapter_number)
                    if fact_status == "failed":
                        chapter_blockers.append(add_blocker(
                            "fact_projection_failed",
                            f"第 {chapter_number} 章事实投影失败，需要重试后才能重放。",
                            chapter_number,
                        ))
                if story_status in {"pending", "processing", "failed", "missing"}:
                    if story_status == "failed":
                        chapter_blockers.append(add_blocker(
                            "story_state_projection_failed",
                            f"第 {chapter_number} 章 Story State projection 失败，需要重试后才能重放。",
                            chapter_number,
                        ))
            fact_counts[fact_status] = fact_counts.get(fact_status, 0) + 1
            story_counts[story_status] = story_counts.get(story_status, 0) + 1
            continuity_status = (
                "pending"
                if branch_candidate_accepted
                else "blocked"
                if chapter_blockers
                else "not_required"
            )
            chapters.append(BookRevisionChapterAssessment(
                chapter_number=chapter_number,
                role="direct",
                manuscript_chapter_id=source.manuscript_chapter_id,
                source_accepted_revision=source.accepted_revision,
                source_content_hash=source.content_hash,
                current_accepted_revision=accepted.revision if accepted else None,
                current_content_hash=accepted.content_hash if accepted else None,
                acceptance_status=accepted_status,
                branch_candidate_accepted=branch_candidate_accepted,
                candidate_revision=candidate_revision,
                candidate_workflow_run_id=candidate_run_id,
                fact_projection_status=fact_status,
                story_state_projection_status=story_status,
                continuity_recheck_status=continuity_status,
                blockers=chapter_blockers,
            ))

        accepted_any = bool(branch_accepted)
        continuity_numbers = (
            list(branch.impact.continuity_recheck_chapters)
            if accepted_any
            else []
        )
        fact_recheck_numbers = (
            list(branch.impact.fact_projection_recheck_chapters)
            if accepted_any
            else []
        )
        story_replay_from = (
            branch.impact.story_state_replay_from_chapter
            if accepted_any
            else None
        )
        story_replay_required = accepted_any and story_replay_from is not None
        if accepted_any:
            # Downstream accepted chapters still need a controlled recheck;
            # this list is deliberately separate from direct outbox state.
            # Being in the recheck impact range does not mean that a fact
            # projection is pending: retry_fact_projection only operates on
            # actual incomplete projection jobs. Keep the impact range in its
            # dedicated field and do not turn completed downstream chapters
            # into a permanently retryable action.
            report_chapters = {
                item.chapter_number: item for item in report.chapters
            }
            for chapter_number in downstream_numbers:
                chapter_report = report_chapters.get(chapter_number)
                if chapter_report is None:
                    continue
                accepted = None
                if chapter_report.manuscript_chapter_id:
                    try:
                        accepted = self.manuscript_service.get_chapter(
                            novel_id,
                            chapter_report.manuscript_chapter_id,
                        ).accepted
                    except ManuscriptNotFoundError:
                        accepted = None
                fact_status = "missing" if accepted is None else "not_required"
                story_status = "missing" if accepted is None else "not_required"
                if accepted is not None:
                    try:
                        fact_status = self.manuscript_service.get_fact_projection(
                            novel_id,
                            chapter_report.manuscript_chapter_id,
                            accepted.revision,
                        ).status
                    except Exception:
                        fact_status = "unknown"
                    revision = self.manuscript_service.get_revision(
                        novel_id,
                        chapter_report.manuscript_chapter_id,
                        accepted.revision,
                    )
                    if revision.candidate_facts or revision.story_state_proposal:
                        job = story_state_service.storage.find_projection_job(
                            novel_id,
                            chapter_report.manuscript_chapter_id,
                            accepted.revision,
                        )
                        story_status = job.status if job is not None else "missing"
                fact_counts[fact_status] = fact_counts.get(fact_status, 0) + 1
                story_counts[story_status] = story_counts.get(story_status, 0) + 1
                chapters.append(BookRevisionChapterAssessment(
                    chapter_number=chapter_number,
                    role="downstream",
                    manuscript_chapter_id=chapter_report.manuscript_chapter_id,
                    current_accepted_revision=accepted.revision if accepted else None,
                    current_content_hash=accepted.content_hash if accepted else None,
                    acceptance_status="unchanged" if accepted else "missing",
                    fact_projection_status=fact_status,
                    story_state_projection_status=story_status,
                    continuity_recheck_status="pending",
                    blockers=(
                        [add_blocker(
                            "downstream_accepted_missing",
                            f"第 {chapter_number} 章是受影响下游章节，但当前没有 accepted Manuscript。",
                            chapter_number,
                        )]
                        if accepted is None
                        else []
                    ),
                ))
            if report.snapshot_token == branch.snapshot_token:
                add_blocker(
                    "book_review_snapshot_not_refreshed",
                    "accepted 修订已发生，但 Book Review snapshot 尚未反映新的正文。",
                )

        current_review_matches = report.snapshot_token == branch.snapshot_token
        current_review_stale = not current_review_matches
        if pending_candidates and not accepted_any:
            recommended = ["accept_candidate"]
        else:
            recommended = []
            if fact_pending:
                recommended.append("retry_fact_projection")
            if accepted_any and any(
                item.story_state_projection_status in {"pending", "processing", "failed", "missing"}
                for item in chapters
            ):
                recommended.append("retry_story_state_projection")
            if accepted_any:
                recommended.extend([
                    "run_continuity_recheck",
                    "replay_story_state",
                    "refresh_book_review",
                ])
            elif not pending_candidates:
                recommended.append("generate_candidate")

        if not accepted_any:
            status = "awaiting_acceptance"
        elif blockers:
            status = "blocked"
        else:
            status = "recheck_required"
        assessment = BookRevisionPostAcceptanceAssessment(
            branch_id=branch.branch_id,
            novel_id=novel_id,
            branch_status=branch.status,
            status=status,
            current_review_snapshot_token=report.snapshot_token,
            current_review_status=report.status,
            current_review_matches_branch_snapshot=current_review_matches,
            current_review_stale=current_review_stale,
            direct_chapter_numbers=direct_numbers,
            downstream_chapter_numbers=downstream_numbers,
            branch_candidate_accepted_chapter_numbers=branch_accepted,
            candidate_pending_acceptance_chapter_numbers=pending_candidates,
            external_change_chapter_numbers=external_changes,
            continuity_recheck_chapter_numbers=continuity_numbers,
            fact_projection_recheck_chapter_numbers=fact_recheck_numbers,
            fact_projection_pending_chapter_numbers=sorted(set(fact_pending)),
            story_state_replay_from_chapter=story_replay_from,
            story_state_replay_required=story_replay_required,
            story_state_replay_status=(
                "blocked" if blockers and accepted_any
                else "pending" if story_replay_required
                else "not_required"
            ),
            fact_projection_status_counts=fact_counts,
            story_state_projection_status_counts=story_counts,
            chapters=chapters,
            blockers=blockers,
            recommended_actions=list(dict.fromkeys(recommended)),
            generated_at=datetime.now(timezone.utc).isoformat(),
            assessment_digest="0" * 64,
        )
        digest_payload = assessment.model_dump(mode="json", exclude={"generated_at", "assessment_digest"})
        digest = hashlib.sha256(
            json.dumps(digest_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        return assessment.model_copy(update={"assessment_digest": digest})

    @staticmethod
    def _continuity_scope(
        finding: BookReviewFinding,
        affected_chapters: set[int],
    ) -> bool:
        """Return whether a book finding touches the requested chapter scope."""
        chapter_scope = {
            int(match.group(1))
            for match in re.finditer(r"chapters\[(\d+)\]", finding.path)
        }
        if finding.code == "cross_chapter_exact_repetition":
            observed = finding.observed if isinstance(finding.observed, list) else []
            for value in observed:
                pair = re.match(r"(\d+):(\d+):\d+", str(value))
                if pair:
                    chapter_scope.update((int(pair.group(1)), int(pair.group(2))))
        if finding.code == "accepted_chapters_incomplete" and isinstance(
            finding.observed, list
        ):
            chapter_scope.update(int(value) for value in finding.observed)
        return not chapter_scope or bool(chapter_scope.intersection(affected_chapters))

    def continuity_recheck_report(
        self,
        novel_id: str,
        branch_id: str,
    ) -> BookRevisionContinuityRecheckReport:
        """Build a deterministic, read-only continuity report for a branch."""
        branch = self.get(novel_id, branch_id)
        assessment = self.post_acceptance_assessment(novel_id, branch_id)
        # A continuity check may run while the book-review snapshot or
        # projection outboxes are still awaiting their separate explicit
        # actions.  Keep true source/authority conflicts blocking, but do not
        # let those expected transitional states suppress the report.
        transient_codes = {
            "book_review_snapshot_not_refreshed",
            "fact_projection_failed",
            "fact_projection_unavailable",
            "story_state_projection_failed",
            "story_state_projection_missing",
        }
        blockers = [
            item for item in assessment.blockers if item.code not in transient_codes
        ]
        checked = sorted(set(assessment.continuity_recheck_chapter_numbers))
        if not assessment.branch_candidate_accepted_chapter_numbers:
            blockers.append(
                BookRevisionAssessmentBlocker(
                    code="branch_candidate_not_accepted",
                    message="分支候选尚未被接受，不能生成接受后连续性复查报告。",
                )
            )
        if blockers:
            status = "blocked" if assessment.branch_candidate_accepted_chapter_numbers else "not_ready"
            findings: list[BookReviewFinding] = []
        else:
            refreshed = self.review_service.review(novel_id)
            findings = [
                item
                for item in refreshed.findings
                if self._continuity_scope(item, set(checked))
            ]
            status = "review_required" if findings else "pass"
            current_snapshot_token = refreshed.snapshot_token
        if blockers:
            current_snapshot_token = assessment.current_review_snapshot_token
        else:
            current_snapshot_token = refreshed.snapshot_token
        report = BookRevisionContinuityRecheckReport(
            branch_id=branch.branch_id,
            novel_id=novel_id,
            status=status,
            current_review_snapshot_token=current_snapshot_token,
            checked_chapter_numbers=checked,
            findings=findings,
            blockers=blockers,
            finding_count=len(findings),
            candidate_only=True,
            writes_performed=False,
            report_digest="0" * 64,
            generated_at=datetime.now(timezone.utc).isoformat(),
        )
        digest_payload = report.model_dump(
            mode="json", exclude={"generated_at", "report_digest"}
        )
        digest = hashlib.sha256(
            json.dumps(
                digest_payload,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        return report.model_copy(update={"report_digest": digest})

    def assessment_action_plan(
        self,
        novel_id: str,
        branch_id: str,
    ) -> BookRevisionAssessmentPlan:
        """Build a deterministic, read-only order for post-acceptance work.

        The plan is intentionally advisory: it never enqueues, projects,
        replays, accepts, or refreshes anything.  Each step still goes through
        the existing assessment-digest and action idempotency gates when an
        operator explicitly executes it.
        """
        assessment = self.post_acceptance_assessment(novel_id, branch_id)
        history = self.storage.list_assessment_actions(
            novel_id, branch_id, limit=500
        )
        if not assessment.branch_candidate_accepted_chapter_numbers:
            blockers = list(assessment.blockers)
            if not blockers:
                blockers.append(
                    BookRevisionAssessmentBlocker(
                        code="branch_candidate_not_accepted",
                        message="分支候选尚未被接受，暂不能编排接受后动作。",
                    )
                )
            plan = BookRevisionAssessmentPlan(
                branch_id=branch_id,
                novel_id=novel_id,
                status="awaiting_acceptance",
                assessment_digest=assessment.assessment_digest,
                steps=[],
                blockers=blockers,
                candidate_only=True,
                writes_performed=False,
                plan_digest="0" * 64,
                generated_at=datetime.now(timezone.utc).isoformat(),
            )
            digest_payload = plan.model_dump(
                mode="json", exclude={"generated_at", "plan_digest"}
            )
            digest = hashlib.sha256(
                json.dumps(
                    digest_payload,
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode("utf-8")
            ).hexdigest()
            return plan.model_copy(update={"plan_digest": digest})

        ordered_actions: list[BookRevisionAssessmentAction] = [
            "retry_fact_projection",
            "retry_story_state_projection",
            "run_continuity_recheck",
            "replay_story_state",
            "refresh_book_review",
        ]
        fact_chapters = list(assessment.fact_projection_pending_chapter_numbers)
        story_chapters = [
            item.chapter_number
            for item in assessment.chapters
            if item.role == "direct"
            and item.branch_candidate_accepted
            and item.story_state_projection_status
            in {"pending", "processing", "failed", "missing"}
        ]
        continuity_chapters = list(assessment.continuity_recheck_chapter_numbers)
        replay_chapters = [
            item.chapter_number
            for item in assessment.chapters
            if assessment.story_state_replay_from_chapter is not None
            and item.chapter_number >= assessment.story_state_replay_from_chapter
        ]
        required: dict[BookRevisionAssessmentAction, bool] = {
            "retry_fact_projection": bool(fact_chapters),
            "retry_story_state_projection": bool(story_chapters),
            "run_continuity_recheck": bool(continuity_chapters),
            "replay_story_state": bool(assessment.story_state_replay_required),
            "refresh_book_review": True,
        }
        dependencies: dict[BookRevisionAssessmentAction, list[BookRevisionAssessmentAction]] = {
            "retry_fact_projection": [],
            "retry_story_state_projection": (
                ["retry_fact_projection"] if required["retry_fact_projection"] else []
            ),
            "run_continuity_recheck": [
                action
                for action in ("retry_fact_projection", "retry_story_state_projection")
                if required[action]
            ],
            "replay_story_state": [
                action
                for action in ("retry_fact_projection", "retry_story_state_projection")
                if required[action]
            ],
            "refresh_book_review": [
                action
                for action in ("run_continuity_recheck", "replay_story_state")
                if required[action]
            ],
        }
        retryable_by_action: dict[BookRevisionAssessmentAction, set[str]] = {
            "retry_fact_projection": {
                "book_review_snapshot_not_refreshed",
                "fact_projection_failed",
                "fact_projection_unavailable",
            },
            "retry_story_state_projection": {
                "book_review_snapshot_not_refreshed",
                "story_state_projection_failed",
                "story_state_projection_missing",
            },
            "run_continuity_recheck": {
                "book_review_snapshot_not_refreshed",
                "fact_projection_failed",
                "fact_projection_unavailable",
                "story_state_projection_failed",
                "story_state_projection_missing",
            },
            "replay_story_state": {
                "book_review_snapshot_not_refreshed",
                "story_state_projection_failed",
                "story_state_projection_missing",
            },
            "refresh_book_review": {"book_review_snapshot_not_refreshed"},
        }
        chapter_map = {
            "retry_fact_projection": fact_chapters,
            "retry_story_state_projection": story_chapters,
            "run_continuity_recheck": continuity_chapters,
            "replay_story_state": replay_chapters,
            "refresh_book_review": [],
        }
        steps: list[BookRevisionAssessmentPlanStep] = []
        for sequence, action_name in enumerate(ordered_actions, start=1):
            latest = next(
                (
                    item
                    for item in history
                    if item.action == action_name
                    and item.assessment_digest == assessment.assessment_digest
                ),
                None,
            )
            step_blockers = [
                item
                for item in assessment.blockers
                if item.code not in retryable_by_action[action_name]
            ]
            if not required[action_name]:
                step_status = "not_required"
            elif step_blockers:
                step_status = "blocked"
            elif latest is not None and latest.status == "completed":
                step_status = "completed"
            elif latest is not None and latest.status == "processing":
                step_status = "processing"
            else:
                step_status = "ready"
            steps.append(
                BookRevisionAssessmentPlanStep(
                    sequence=sequence,
                    action=action_name,
                    status=step_status,
                    chapter_numbers=sorted(set(chapter_map[action_name])),
                    depends_on=dependencies[action_name],
                    latest_action_id=latest.action_id if latest else None,
                    attempt_count=sum(
                        1
                        for item in history
                        if item.action == action_name
                        and item.assessment_digest == assessment.assessment_digest
                    ),
                    blockers=step_blockers,
                )
            )

        hard_blockers = [
            item
            for item in assessment.blockers
            if item.code not in set().union(*retryable_by_action.values())
        ]
        if hard_blockers or any(item.status == "blocked" for item in steps):
            plan_status = "blocked"
        elif all(item.status in {"completed", "not_required"} for item in steps):
            plan_status = "complete"
        else:
            plan_status = "ready"
        plan = BookRevisionAssessmentPlan(
            branch_id=branch_id,
            novel_id=novel_id,
            status=plan_status,
            assessment_digest=assessment.assessment_digest,
            steps=steps,
            blockers=hard_blockers,
            candidate_only=True,
            writes_performed=False,
            plan_digest="0" * 64,
            generated_at=datetime.now(timezone.utc).isoformat(),
        )
        digest_payload = plan.model_dump(
            mode="json", exclude={"generated_at", "plan_digest"}
        )
        digest = hashlib.sha256(
            json.dumps(
                digest_payload,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        return plan.model_copy(update={"plan_digest": digest})

    async def execute_assessment_action(
        self,
        novel_id: str,
        branch_id: str,
        payload: BookRevisionAssessmentActionRequest,
    ) -> BookRevisionAssessmentActionResult:
        """Execute one explicitly authorized, revision-bound action."""
        branch = self.get(novel_id, branch_id)
        existing = self.storage.get_assessment_action_by_key(
            novel_id, branch_id, payload.idempotency_key
        )
        if existing is not None:
            if existing.action != payload.action or existing.assessment_digest != payload.assessment_digest:
                raise BookRevisionBranchConflictError(
                    "Assessment action idempotency key already exists with different inputs."
                )
            return existing.model_copy(update={"idempotent": True})

        assessment = self.post_acceptance_assessment(novel_id, branch_id)
        if assessment.assessment_digest != payload.assessment_digest:
            raise BookRevisionBranchConflictError(
                "Post-acceptance assessment is stale; refresh it before executing an action."
            )
        now = datetime.now(timezone.utc).isoformat()
        action_id = f"book_revision_action_{uuid.uuid4().hex}"
        previous_attempt = self.storage.get_latest_assessment_action(
            novel_id,
            branch_id,
            payload.action,
            payload.assessment_digest,
        )
        checkpoint_source_digest = self._action_checkpoint_source_digest(assessment)
        checkpointed_actions = {
            "retry_fact_projection",
            "retry_story_state_projection",
            "replay_story_state",
        }
        if (
            previous_attempt is not None
            and payload.action in checkpointed_actions
            and previous_attempt._checkpoint_source_digest != checkpoint_source_digest
        ):
            previous_attempt = None
        if (
            previous_attempt is None
            and payload.action in checkpointed_actions
        ):
            prior = self.storage.get_latest_assessment_action(
                novel_id,
                branch_id,
                payload.action,
            )
            if (
                prior is not None
                and prior.status in {"processing", "failed"}
                and prior._checkpoint_source_digest == checkpoint_source_digest
            ):
                previous_attempt = prior
        # A fresh retry key must not start a second worker while an existing
        # attempt still owns the action lease.  Once the lease expires, close
        # the abandoned attempt with an auditable blocker and resume from its
        # last per-chapter checkpoint.
        if previous_attempt is not None and previous_attempt.status == "processing":
            if self._assessment_action_lease_active(previous_attempt):
                return previous_attempt.model_copy(update={"idempotent": True})
            expired_blockers = list(previous_attempt.blockers)
            if not any(item.code == "action_lease_expired" for item in expired_blockers):
                expired_blockers.append(
                    BookRevisionAssessmentBlocker(
                        code="action_lease_expired",
                        message=(
                            "接受后动作租约已过期，已安全接管并从最近 checkpoint 继续。"
                        ),
                    )
                )
            expired = previous_attempt.model_copy(
                update={
                    "status": "failed",
                    "blockers": expired_blockers,
                    "completed_at": now,
                }
            )
            expired._checkpoint_source_digest = previous_attempt._checkpoint_source_digest
            expired._lease_refreshed_at = previous_attempt._lease_refreshed_at
            previous_attempt = self.storage.update_assessment_action(expired)
        blockers: list[BookRevisionAssessmentBlocker] = []
        result: dict[str, object] = {}
        writes = False
        status = "completed"
        checkpoint_action: BookRevisionAssessmentActionResult | None = None

        def block(code: str, message: str, chapter_number: int | None = None) -> None:
            blockers.append(BookRevisionAssessmentBlocker(code=code, message=message, chapter_number=chapter_number))

        allowed = {
            "refresh_book_review",
            "retry_fact_projection",
            "retry_story_state_projection",
            "run_continuity_recheck",
            "replay_story_state",
        }
        if payload.action not in allowed:
            block("unsupported_action", f"不支持的接受后动作：{payload.action}")
        elif payload.action != "refresh_book_review" and not assessment.branch_candidate_accepted_chapter_numbers:
            block("branch_candidate_not_accepted", "分支候选尚未被接受，不能执行接受后动作。")
        else:
            retryable_blockers = {
                "book_review_snapshot_not_refreshed",
            }
            if payload.action == "run_continuity_recheck":
                retryable_blockers.update({
                    "fact_projection_failed",
                    "fact_projection_unavailable",
                    "story_state_projection_failed",
                    "story_state_projection_missing",
                })
            elif payload.action == "retry_fact_projection":
                retryable_blockers.update({
                    "fact_projection_failed",
                    "fact_projection_unavailable",
                })
            elif payload.action in {"retry_story_state_projection", "replay_story_state"}:
                retryable_blockers.update({
                    "story_state_projection_failed",
                    "story_state_projection_missing",
                })
            relevant_blockers = [
                item
                for item in assessment.blockers
                if item.code not in retryable_blockers
            ]
            if relevant_blockers:
                blockers.extend(relevant_blockers)
            else:
                checkpoint_action = BookRevisionAssessmentActionResult(
                    action_id=action_id,
                    branch_id=branch_id,
                    novel_id=novel_id,
                    action=payload.action,
                    status="processing",
                    assessment_digest=payload.assessment_digest,
                    idempotency_key=payload.idempotency_key,
                    writes_performed=False,
                    result={},
                    blockers=[],
                    created_at=now,
                    completed_at=None,
                )
                checkpoint_action._checkpoint_source_digest = checkpoint_source_digest
                checkpoint_action._lease_refreshed_at = now
                claimed = self.storage.save_assessment_action(
                    checkpoint_action,
                    lease_seconds=self.assessment_action_lease_seconds,
                )
                if claimed.idempotent:
                    return claimed

                def checkpoint() -> None:
                    if checkpoint_action is None:
                        return
                    checkpoint_action.writes_performed = writes
                    checkpoint_action.result = result
                    checkpoint_action.blockers = blockers
                    checkpoint_action._lease_refreshed_at = (
                        datetime.now(timezone.utc).isoformat()
                    )
                    self.storage.update_assessment_action(checkpoint_action)

                try:
                    if payload.action == "refresh_book_review":
                        refreshed = self.review_service.review(novel_id)
                        result = {
                            "snapshot_token": refreshed.snapshot_token,
                            "status": refreshed.status,
                            "finding_count": len(refreshed.findings),
                        }
                    elif payload.action == "run_continuity_recheck":
                        continuity = self.continuity_recheck_report(
                            novel_id, branch_id
                        )
                        result = {
                            "snapshot_token": continuity.current_review_snapshot_token,
                            "status": continuity.status,
                            "checked_chapters": continuity.checked_chapter_numbers,
                            "finding_count": continuity.finding_count,
                            "report_digest": continuity.report_digest,
                        }
                    elif payload.action == "retry_fact_projection":
                        projection_results: dict[str, str] = dict(
                            (previous_attempt.result if previous_attempt else {}).get(
                                "projection_status", {}
                            )
                        )
                        for chapter in sorted(assessment.chapters, key=lambda item: item.chapter_number):
                            if chapter.role != "direct" or not chapter.branch_candidate_accepted:
                                continue
                            if projection_results.get(str(chapter.chapter_number)) in {
                                "completed",
                                "no_change",
                                "not_required",
                            }:
                                continue
                            if not chapter.manuscript_chapter_id or not chapter.current_accepted_revision:
                                block("accepted_revision_missing", f"第 {chapter.chapter_number} 章 accepted 来源不可用。", chapter.chapter_number)
                                projection_results[str(chapter.chapter_number)] = "blocked"
                                result = {"projection_status": projection_results}
                                checkpoint()
                                continue
                            try:
                                summary = await self.fact_projection_service.project_revision(
                                    novel_id, chapter.manuscript_chapter_id, chapter.current_accepted_revision
                                )
                                writes = True
                                projection_results[str(chapter.chapter_number)] = summary.status
                            except Exception as exc:
                                projection_results[str(chapter.chapter_number)] = "failed"
                                block(
                                    "action_execution_failed",
                                    f"第 {chapter.chapter_number} 章事实投影失败：{str(exc)[:1800]}",
                                    chapter.chapter_number,
                                )
                            result = {"projection_status": projection_results}
                            checkpoint()
                        writes = writes or bool(projection_results)
                        result = {"projection_status": projection_results}
                        checkpoint()
                    elif payload.action == "retry_story_state_projection":
                        projection_results = dict(
                            (previous_attempt.result if previous_attempt else {}).get(
                                "projection_status", {}
                            )
                        )
                        for chapter in sorted(assessment.chapters, key=lambda item: item.chapter_number):
                            if chapter.role != "direct" or not chapter.branch_candidate_accepted:
                                continue
                            if chapter.story_state_projection_status not in {"pending", "processing", "failed", "missing"}:
                                continue
                            if projection_results.get(str(chapter.chapter_number)) in {
                                "completed",
                                "no_change",
                                "not_required",
                            }:
                                continue
                            if not chapter.manuscript_chapter_id or not chapter.current_accepted_revision:
                                block("accepted_revision_missing", f"第 {chapter.chapter_number} 章 accepted 来源不可用。", chapter.chapter_number)
                                projection_results[str(chapter.chapter_number)] = "blocked"
                                result = {"projection_status": projection_results}
                                checkpoint()
                                continue
                            try:
                                revision = self.manuscript_service.get_revision(
                                    novel_id, chapter.manuscript_chapter_id, chapter.current_accepted_revision
                                )
                                if not revision.candidate_facts and revision.story_state_proposal is None:
                                    projection_results[str(chapter.chapter_number)] = "not_required"
                                    result = {"projection_status": projection_results}
                                    checkpoint()
                                    continue
                                projection = self.review_service.story_state_service.project_revision(
                                    novel_id, chapter.manuscript_chapter_id, chapter.current_accepted_revision
                                )
                                writes = True
                                projection_results[str(chapter.chapter_number)] = projection.delta.status
                            except StoryStateNoChangeError:
                                writes = True
                                projection_results[str(chapter.chapter_number)] = "no_change"
                            except Exception as exc:
                                projection_results[str(chapter.chapter_number)] = "failed"
                                block(
                                    "action_execution_failed",
                                    f"第 {chapter.chapter_number} 章 Story State 投影失败：{str(exc)[:1800]}",
                                    chapter.chapter_number,
                                )
                            result = {"projection_status": projection_results}
                            checkpoint()
                        writes = writes or bool(projection_results)
                        result = {"projection_status": projection_results}
                        checkpoint()
                    elif payload.action == "replay_story_state":
                        start = assessment.story_state_replay_from_chapter
                        if start is None:
                            block("story_state_replay_not_required", "当前没有需要重放的 Story State 起点。")
                        else:
                            statuses: dict[str, str] = dict(
                                (previous_attempt.result if previous_attempt else {}).get(
                                    "projection_status", {}
                                )
                            )
                            for chapter in sorted(assessment.chapters, key=lambda item: item.chapter_number):
                                if chapter.chapter_number < start or not chapter.manuscript_chapter_id or not chapter.current_accepted_revision:
                                    continue
                                if chapter.fact_projection_status not in {"completed", "not_required"}:
                                    block("fact_projection_not_ready", f"第 {chapter.chapter_number} 章事实投影尚未完成，需要重试后才能重放。", chapter.chapter_number)
                                    statuses[str(chapter.chapter_number)] = "blocked"
                                    result = {"replay_from_chapter": start, "projection_status": statuses}
                                    checkpoint()
                                    continue
                                if statuses.get(str(chapter.chapter_number)) in {
                                    "completed",
                                    "no_change",
                                    "not_required",
                                }:
                                    continue
                                try:
                                    revision = self.manuscript_service.get_revision(
                                        novel_id, chapter.manuscript_chapter_id, chapter.current_accepted_revision
                                    )
                                    if not revision.candidate_facts and revision.story_state_proposal is None:
                                        statuses[str(chapter.chapter_number)] = "not_required"
                                        result = {"replay_from_chapter": start, "projection_status": statuses}
                                        checkpoint()
                                        continue
                                    projection = self.review_service.story_state_service.project_revision(
                                        novel_id, chapter.manuscript_chapter_id, chapter.current_accepted_revision
                                    )
                                    writes = True
                                    statuses[str(chapter.chapter_number)] = projection.delta.status
                                except StoryStateNoChangeError:
                                    writes = True
                                    statuses[str(chapter.chapter_number)] = "no_change"
                                except Exception as exc:
                                    statuses[str(chapter.chapter_number)] = "failed"
                                    block(
                                        "action_execution_failed",
                                        f"第 {chapter.chapter_number} 章 Story State 重放失败：{str(exc)[:1800]}",
                                        chapter.chapter_number,
                                    )
                                result = {"replay_from_chapter": start, "projection_status": statuses}
                                checkpoint()
                            writes = writes or bool(statuses)
                            result = {"replay_from_chapter": start, "projection_status": statuses}
                            checkpoint()
                except Exception as exc:
                    block("action_execution_failed", str(exc)[:2000])
                    checkpoint()
        if blockers:
            status = "failed"
        action = BookRevisionAssessmentActionResult(
            action_id=action_id,
            branch_id=branch_id,
            novel_id=novel_id,
            action=payload.action,
            status=status,
            assessment_digest=payload.assessment_digest,
            idempotency_key=payload.idempotency_key,
            writes_performed=writes,
            result=result,
            blockers=blockers,
            created_at=now,
            completed_at=datetime.now(timezone.utc).isoformat(),
        )
        if payload.action in checkpointed_actions:
            action._checkpoint_source_digest = checkpoint_source_digest
        if checkpoint_action is not None:
            action._lease_refreshed_at = checkpoint_action._lease_refreshed_at
            return self.storage.update_assessment_action(action)
        return self.storage.save_assessment_action(action)

    @staticmethod
    def _batch_result_from_action(
        action: BookRevisionAssessmentActionResult,
        *,
        idempotent: bool = False,
    ) -> BookRevisionAssessmentBatchResult:
        """Decode the batch checkpoint stored in the existing action ledger."""
        raw = action.result if isinstance(action.result, dict) else {}
        parsed_steps: list[BookRevisionAssessmentBatchStep] = []
        for item in raw.get("steps", []):
            if not isinstance(item, dict):
                continue
            try:
                parsed_steps.append(BookRevisionAssessmentBatchStep.model_validate(item))
            except Exception:
                # A damaged checkpoint must remain visible as a failed batch;
                # never silently invent a successful step.
                continue
        raw_actions = [
            item
            for item in raw.get("actions", [])
            if item in {
                "refresh_book_review",
                "retry_fact_projection",
                "retry_story_state_projection",
                "run_continuity_recheck",
                "replay_story_state",
            }
        ]
        next_action = raw.get("next_action")
        if next_action not in {
            "refresh_book_review",
            "retry_fact_projection",
            "retry_story_state_projection",
            "run_continuity_recheck",
            "replay_story_state",
        }:
            next_action = None
        return BookRevisionAssessmentBatchResult(
            batch_id=action.action_id,
            branch_id=action.branch_id,
            novel_id=action.novel_id,
            status=action.status,
            assessment_digest=action.assessment_digest,
            latest_assessment_digest=str(
                raw.get("latest_assessment_digest") or action.assessment_digest
            ),
            plan_digest=str(raw.get("plan_digest") or "0" * 64),
            idempotency_key=action.idempotency_key,
            actions=raw_actions,
            steps=parsed_steps,
            next_action=next_action,
            execution_mode=(
                "authorized"
                if raw.get("execution_mode") == "authorized"
                else "manual_confirmed"
            ),
            authorization_id=(
                str(raw["authorization_id"])
                if raw.get("authorization_id")
                else None
            ),
            authorization_revision=(
                int(raw["authorization_revision"])
                if raw.get("authorization_revision") is not None
                else None
            ),
            candidate_only=True,
            manuscript_acceptance_performed=False,
            writes_performed=action.writes_performed,
            blockers=action.blockers,
            created_at=action.created_at,
            completed_at=action.completed_at,
            idempotent=idempotent or action.idempotent,
        )

    async def execute_assessment_action_batch(
        self,
        novel_id: str,
        branch_id: str,
        payload: BookRevisionAssessmentBatchRequest,
    ) -> BookRevisionAssessmentBatchResult:
        return await self._execute_assessment_action_batch(
            novel_id,
            branch_id,
            payload,
            execution_mode="manual_confirmed",
            authorization=None,
        )

    async def execute_authorized_assessment_action_batch(
        self,
        novel_id: str,
        branch_id: str,
        payload: BookRevisionAuthorizedBatchRequest,
    ) -> BookRevisionAssessmentBatchResult:
        """Execute only the exact branch/action-plan scope previously granted."""
        self.get(novel_id, branch_id)
        existing = self.storage.get_assessment_action_by_key(
            novel_id, branch_id, payload.idempotency_key
        )
        if existing is not None:
            if (
                existing.action != "run_post_acceptance_batch"
                or existing.assessment_digest != payload.assessment_digest
                or existing.result.get("plan_digest") != payload.plan_digest
                or existing.result.get("actions") != list(payload.actions)
                or existing.result.get("execution_mode") != "authorized"
                or existing.result.get("authorization_id")
                != payload.authorization_id
                or existing.result.get("authorization_revision")
                != payload.authorization_revision
            ):
                raise BookRevisionBranchConflictError(
                    "Authorized batch idempotency key already exists with different inputs."
                )
            return self._batch_result_from_action(existing, idempotent=True)

        authorization = self._assert_action_authorization(
            novel_id, branch_id, payload
        )
        manual_payload = BookRevisionAssessmentBatchRequest(
            assessment_digest=payload.assessment_digest,
            plan_digest=payload.plan_digest,
            actions=payload.actions,
            idempotency_key=payload.idempotency_key,
            confirm_plan=True,
        )
        return await self._execute_assessment_action_batch(
            novel_id,
            branch_id,
            manual_payload,
            execution_mode="authorized",
            authorization=authorization,
        )

    async def _execute_assessment_action_batch(
        self,
        novel_id: str,
        branch_id: str,
        payload: BookRevisionAssessmentBatchRequest,
        *,
        execution_mode: str,
        authorization: BookRevisionActionAuthorization | None,
    ) -> BookRevisionAssessmentBatchResult:
        """Execute a bounded action allowlist with a plan/digest confirmation.

        This is deliberately a thin coordinator over the existing single
        action endpoint.  Every step re-reads the assessment plan and invokes
        the normal digest, source, lease and checkpoint gates.  A failed or
        processing step stops the batch; already-completed nested actions are
        retained in both their own ledger rows and the batch checkpoint.
        """
        self.get(novel_id, branch_id)
        existing = self.storage.get_assessment_action_by_key(
            novel_id, branch_id, payload.idempotency_key
        )
        if existing is not None:
            if (
                existing.action != "run_post_acceptance_batch"
                or existing.assessment_digest != payload.assessment_digest
                or existing.result.get("plan_digest") != payload.plan_digest
                or existing.result.get("actions") != list(payload.actions)
                or existing.result.get(
                    "execution_mode", "manual_confirmed"
                ) != execution_mode
                or existing.result.get("authorization_id")
                != (
                    authorization.authorization_id
                    if authorization is not None
                    else None
                )
                or existing.result.get("authorization_revision")
                != (
                    authorization.revision
                    if authorization is not None
                    else None
                )
            ):
                raise BookRevisionBranchConflictError(
                    "Batch idempotency key already exists with different inputs."
                )
            return self._batch_result_from_action(existing, idempotent=True)

        assessment = self.post_acceptance_assessment(novel_id, branch_id)
        if assessment.assessment_digest != payload.assessment_digest:
            raise BookRevisionBranchConflictError(
                "Post-acceptance assessment is stale; refresh it before executing a batch."
            )
        plan = self.assessment_action_plan(novel_id, branch_id)
        if plan.plan_digest != payload.plan_digest:
            raise BookRevisionBranchConflictError(
                "Post-acceptance action plan is stale; refresh it before executing a batch."
            )
        if plan.status != "ready":
            raise BookRevisionBranchConflictError(
                "Post-acceptance action plan is not executable in its current state."
            )

        selected = list(payload.actions)
        self._validate_batch_scope(plan, selected)

        now = datetime.now(timezone.utc).isoformat()
        action_id = f"book_revision_batch_{uuid.uuid4().hex}"
        checkpoint_source_digest = self._action_checkpoint_source_digest(assessment)
        previous = self.storage.get_latest_assessment_action(
            novel_id,
            branch_id,
            "run_post_acceptance_batch",
            payload.assessment_digest,
        )
        if (
            previous is None
            or previous._checkpoint_source_digest != checkpoint_source_digest
        ):
            prior = self.storage.get_latest_assessment_action(
                novel_id, branch_id, "run_post_acceptance_batch"
            )
            if (
                prior is not None
                and prior.status in {"processing", "failed"}
                and prior._checkpoint_source_digest == checkpoint_source_digest
            ):
                previous = prior
        if previous is not None and previous.status == "processing":
            if self._assessment_action_lease_active(previous):
                return self._batch_result_from_action(previous, idempotent=True)
            expired_blockers = list(previous.blockers)
            if not any(item.code == "action_lease_expired" for item in expired_blockers):
                expired_blockers.append(
                    BookRevisionAssessmentBlocker(
                        code="action_lease_expired",
                        message="接受后批量动作租约已过期，已安全接管。",
                    )
                )
            expired = previous.model_copy(
                update={
                    "status": "failed",
                    "blockers": expired_blockers,
                    "completed_at": now,
                }
            )
            expired._checkpoint_source_digest = previous._checkpoint_source_digest
            expired._lease_refreshed_at = previous._lease_refreshed_at
            self.storage.update_assessment_action(expired)

        checkpoint_action = BookRevisionAssessmentActionResult(
            action_id=action_id,
            branch_id=branch_id,
            novel_id=novel_id,
            action="run_post_acceptance_batch",
            status="processing",
            assessment_digest=payload.assessment_digest,
            idempotency_key=payload.idempotency_key,
            writes_performed=False,
            result={
                "plan_digest": payload.plan_digest,
                "actions": selected,
                "steps": [],
                "latest_assessment_digest": payload.assessment_digest,
                "next_action": selected[0] if selected else None,
                "execution_mode": execution_mode,
                "authorization_id": (
                    authorization.authorization_id
                    if authorization is not None
                    else None
                ),
                "authorization_revision": (
                    authorization.revision
                    if authorization is not None
                    else None
                ),
            },
            blockers=[],
            created_at=now,
            completed_at=None,
        )
        checkpoint_action._checkpoint_source_digest = checkpoint_source_digest
        checkpoint_action._lease_refreshed_at = now
        claimed = self.storage.save_assessment_action(
            checkpoint_action,
            lease_seconds=self.assessment_action_lease_seconds,
        )
        if claimed.idempotent:
            return self._batch_result_from_action(claimed, idempotent=True)

        step_results: list[BookRevisionAssessmentBatchStep] = []
        blockers: list[BookRevisionAssessmentBlocker] = []
        writes = False
        latest_assessment_digest = payload.assessment_digest
        status = "completed"

        def checkpoint(next_action: BookRevisionAssessmentAction | None = None) -> None:
            checkpoint_action.result = {
                "plan_digest": payload.plan_digest,
                "actions": selected,
                "steps": [item.model_dump(mode="json") for item in step_results],
                "latest_assessment_digest": latest_assessment_digest,
                "next_action": next_action,
                "execution_mode": execution_mode,
                "authorization_id": (
                    authorization.authorization_id
                    if authorization is not None
                    else None
                ),
                "authorization_revision": (
                    authorization.revision
                    if authorization is not None
                    else None
                ),
            }
            checkpoint_action.writes_performed = writes
            checkpoint_action.blockers = blockers
            checkpoint_action._lease_refreshed_at = (
                datetime.now(timezone.utc).isoformat()
            )
            self.storage.update_assessment_action(checkpoint_action)

        try:
            for action_name in selected:
                if authorization is not None:
                    current_authorization = self.storage.get_action_authorization(
                        novel_id,
                        branch_id,
                        authorization.authorization_id,
                    )
                    if (
                        current_authorization.revision != authorization.revision
                        or current_authorization.status != "active"
                    ):
                        raise BookRevisionBranchConflictError(
                            "Book revision action authorization changed while the batch was executing."
                        )
                current_plan = self.assessment_action_plan(novel_id, branch_id)
                latest_assessment_digest = current_plan.assessment_digest
                current_step = next(
                    (item for item in current_plan.steps if item.action == action_name),
                    None,
                )
                if current_step is None:
                    blocker = BookRevisionAssessmentBlocker(
                        code="batch_action_removed",
                        message=f"当前 action-plan 已移除动作：{action_name}。",
                    )
                    blockers.append(blocker)
                    step_results.append(
                        BookRevisionAssessmentBatchStep(
                            sequence=len(step_results) + 1,
                            action=action_name,
                            status="blocked",
                            assessment_digest=latest_assessment_digest,
                            blockers=[blocker],
                        )
                    )
                    status = "failed"
                    checkpoint(None)
                    break
                if current_step.status in {"completed", "not_required"}:
                    step_results.append(
                        BookRevisionAssessmentBatchStep(
                            sequence=current_step.sequence,
                            action=action_name,
                            status="skipped",
                            action_id=current_step.latest_action_id,
                            assessment_digest=latest_assessment_digest,
                        )
                    )
                    checkpoint(None)
                    continue
                if current_step.status == "processing":
                    latest_attempt = self.storage.get_latest_assessment_action(
                        novel_id, branch_id, action_name
                    )
                    if latest_attempt is None or self._assessment_action_lease_active(
                        latest_attempt
                    ):
                        step_results.append(
                            BookRevisionAssessmentBatchStep(
                                sequence=current_step.sequence,
                                action=action_name,
                                status="processing",
                                action_id=(
                                    latest_attempt.action_id
                                    if latest_attempt is not None
                                    else current_step.latest_action_id
                                ),
                                assessment_digest=latest_assessment_digest,
                                blockers=current_step.blockers,
                            )
                        )
                        status = "processing"
                        checkpoint(action_name)
                        break
                    # A stale nested processing attempt is handed to the
                    # normal single-action executor below, which appends its
                    # lease-expired blocker and safely resumes its checkpoint.
                if current_step.status == "blocked":
                    blockers.extend(current_step.blockers)
                    step_results.append(
                        BookRevisionAssessmentBatchStep(
                            sequence=current_step.sequence,
                            action=action_name,
                            status="blocked",
                            assessment_digest=latest_assessment_digest,
                            blockers=current_step.blockers,
                        )
                    )
                    status = "failed"
                    checkpoint(None)
                    break

                nested_key = "book-revision-batch-step:" + hashlib.sha256(
                    f"{payload.idempotency_key}|{branch_id}|{current_step.sequence}|{action_name}".encode(
                        "utf-8"
                    )
                ).hexdigest()
                nested = await self.execute_assessment_action(
                    novel_id,
                    branch_id,
                    BookRevisionAssessmentActionRequest(
                        assessment_digest=latest_assessment_digest,
                        action=action_name,
                        idempotency_key=nested_key,
                    ),
                )
                writes = writes or nested.writes_performed
                step_status = {
                    "completed": "completed",
                    "processing": "processing",
                    "failed": "failed",
                }[nested.status]
                step_results.append(
                    BookRevisionAssessmentBatchStep(
                        sequence=current_step.sequence,
                        action=action_name,
                        status=step_status,
                        action_id=nested.action_id,
                        assessment_digest=nested.assessment_digest,
                        result=nested.result,
                        blockers=nested.blockers,
                    )
                )
                if nested.status != "completed":
                    blockers.extend(nested.blockers)
                    status = nested.status
                    checkpoint(action_name if nested.status == "processing" else None)
                    break
                checkpoint(None)
        except Exception as exc:
            blockers.append(
                BookRevisionAssessmentBlocker(
                    code="action_batch_execution_failed",
                    message=str(exc)[:2000],
                )
            )
            status = "failed"
            checkpoint(None)

        if status == "completed":
            try:
                final_plan = self.assessment_action_plan(novel_id, branch_id)
                latest_assessment_digest = final_plan.assessment_digest
                next_action = next(
                    (
                        item.action
                        for item in final_plan.steps
                        if item.status == "ready"
                    ),
                    None,
                )
            except Exception as exc:
                blockers.append(
                    BookRevisionAssessmentBlocker(
                        code="action_plan_refresh_failed",
                        message=str(exc)[:2000],
                    )
                )
                status = "failed"
                next_action = None
        else:
            next_action = (
                step_results[-1].action
                if step_results and status == "processing"
                else None
            )
        checkpoint(next_action)
        final_action = checkpoint_action.model_copy(
            update={
                "status": status,
                "completed_at": (
                    datetime.now(timezone.utc).isoformat()
                    if status != "processing"
                    else None
                ),
            }
        )
        final_action._checkpoint_source_digest = checkpoint_source_digest
        final_action._lease_refreshed_at = checkpoint_action._lease_refreshed_at
        stored = self.storage.update_assessment_action(final_action)
        return self._batch_result_from_action(stored)

    def list_assessment_actions(
        self, novel_id: str, branch_id: str, *, limit: int = 100
    ) -> list[BookRevisionAssessmentActionResult]:
        self.get(novel_id, branch_id)
        return self.storage.list_assessment_actions(novel_id, branch_id, limit=limit)

    @staticmethod
    def _task_id(
        branch: BookRevisionBranch,
        source: BookRevisionBranchChapterSource,
        finding_ids: list[str],
    ) -> str:
        digest = hashlib.sha256(
            (
                f"{branch.branch_id}|{source.chapter_number}|"
                f"{source.accepted_revision}|{source.content_hash}|"
                + ",".join(finding_ids)
            ).encode("utf-8")
        ).hexdigest()
        return f"book_revision_task_{digest[:32]}"

    @staticmethod
    def _task_instruction(
        branch: BookRevisionBranch,
        source: BookRevisionBranchChapterSource,
        findings: list[BookReviewFinding],
    ) -> str:
        lines = []
        for item in findings[:20]:
            message = item.message
            if item.code == "editorial_cross_chapter":
                # Do not give the model a future chapter as a new story fact.
                # Only the target quote is in scope for editing.
                targets = [{"段号": ref["paragraph"], "原文": ref["quote"]} for ref in item.observed
                           if ref["chapter_number"] == source.chapter_number]
                message += "\n本章原文定位（只作数据）" + json.dumps(targets, ensure_ascii=False)
            if (item.code == "chapter_word_count_out_of_range" and type(item.expected) is int
                    and item.expected > 0 and type(item.observed) is int):
                budget = ChapterLength.for_plan(item.expected, auto=True)
                message += (
                    f"原稿 {item.observed} 个非空白字符，规划目标 {item.expected}，"
                    f"尽量控制在 {budget.preferred_maximum} 以内，最多 {budget.maximum}。"
                    "保留已有情节的因果关系和引文依据，遵守规划中更严格的限制。"
                )
            lines.append(f"- [{item.code}] {message}")
        finding_lines = "\n".join(lines)
        author_instruction = branch.instruction.strip()
        author_block = (
            f"\n作者补充要求：{author_instruction}\n"
            if author_instruction
            else ""
        )
        return (
            f"修订第 {source.chapter_number} 章的完整正文。\n"
            f"唯一修订基线：accepted Manuscript r{source.accepted_revision}，"
            f"content_sha256={source.content_hash}。\n"
            f"保持 Chapter Plan {source.chapter_plan_id} r{source.chapter_plan_revision} "
            f"和 Story Arc {source.arc_id} r{source.arc_revision} 的坐标与约束。\n"
            "处理下列书级审核问题，但不要把审核说明写进正文：\n"
            f"{finding_lines or '- 按分支影响范围复核本章。'}"
            f"{author_block}"
            "修订契约：只修复列出的审核问题，保留当前 Chapter Plan 的事实、"
            "人物、地点、物证边界、POV 和 closing_state；不得新增计划外观察、"
            "人物、地点、材料、机制、时间线或情节，不得把推断写成事实。"
            "对同一事实、数字、判断或环境动作只保留一次完整呈现，删除清单式"
            "复述、重复否定、重复静默和审核说明式总结；把仍需核验的状态落在"
            "正文中可观察的动作、字段或物件上。若 Chapter Plan 的 closing_state"
            "规定了终止句或 closing marker，必须原样保留并作为全文最后内容，"
            "其后不得追加离场、下一步或解释。候选长度应服从 Chapter Plan 的"
            "target_word_count 和既有 length_band，不得为凑长度扩写。"
            "输出完整修订正文。修订结果必须继续通过现有 Workflow 质量门，"
            "再显式导入并接受为 Manuscript revision；本任务本身不写入权威状态。"
        )[:8000]

    @staticmethod
    def _findings_for_chapter(
        findings: list[BookReviewFinding],
        chapter_number: int,
    ) -> list[BookReviewFinding]:
        selected: list[BookReviewFinding] = []
        for finding in findings:
            scoped: set[int] = set()
            match = re.search(r"chapters\[(\d+)\]", finding.path)
            if match:
                scoped.add(int(match.group(1)))
            if finding.code == "cross_chapter_exact_repetition":
                observed = finding.observed if isinstance(finding.observed, list) else []
                for value in observed:
                    pair = re.match(r"(\d+):(\d+):\d+", str(value))
                    if pair:
                        scoped.update((int(pair.group(1)), int(pair.group(2))))
            if finding.code == "accepted_chapters_incomplete":
                observed = finding.observed if isinstance(finding.observed, list) else []
                scoped.update(int(item) for item in observed)
            if not scoped or chapter_number in scoped:
                selected.append(finding)
        return selected

    def execution_plan(
        self,
        novel_id: str,
        branch_id: str,
    ) -> BookRevisionExecutionPlan:
        branch = self.get(novel_id, branch_id)
        project = self.novel_service.get_project(novel_id)
        bible = self.novel_service.get_story_bible(novel_id)
        plan = self.novel_service.get_novel_plan(novel_id)
        arcs = {
            item.arc_id: item
            for item in self.novel_service.list_story_arcs(
                novel_id,
                limit=1_000_000,
            )
        }
        chapter_plans = {
            item.chapter_number: item
            for item in self.novel_service.list_chapter_plans(
                novel_id,
                limit=1_000_000,
            )
        }
        source_by_number = {
            item.chapter_number: item for item in branch.source_chapters
        }
        tasks: list[BookRevisionTask] = []
        plan_blockers: list[BookRevisionTaskBlocker] = []
        for chapter_number in branch.impact.direct_chapter_numbers:
            source = source_by_number.get(chapter_number)
            if source is None:
                plan_blockers.append(BookRevisionTaskBlocker(
                    code="accepted_source_missing",
                    message=(
                        f"第 {chapter_number} 章没有冻结的 accepted Manuscript 来源，"
                        "不能创建正文修订任务。"
                    ),
                ))
                continue
            task_findings = self._findings_for_chapter(
                branch.findings,
                chapter_number,
            )
            task_finding_ids = [item.finding_id for item in task_findings]
            task_id = self._task_id(branch, source, task_finding_ids)
            blockers: list[BookRevisionTaskBlocker] = []

            def block(code: str, message: str) -> None:
                blockers.append(BookRevisionTaskBlocker(code=code, message=message))

            for finding in task_findings:
                if finding.code != "editorial_cross_chapter":
                    continue
                # Importing a candidate advances the chapter head but leaves
                # accepted sources intact. Compare those sources explicitly.
                for ref in finding.observed:
                    cited = source_by_number.get(ref["chapter_number"])
                    try:
                        accepted_ref = self.manuscript_service.get_chapter(
                            novel_id, cited.manuscript_chapter_id,
                        ).accepted if cited else None
                    except ManuscriptNotFoundError:
                        accepted_ref = None
                    if (not accepted_ref or accepted_ref.revision != ref["accepted_revision"]
                            or accepted_ref.content_hash != ref["content_hash"]
                            or hashlib.sha256(accepted_ref.content.encode()).hexdigest() != ref["content_hash"]):
                        block("editorial_source_changed", "编辑引文来源已变化，请基于当前全书重新核对。")
                        break

            if project.revision != branch.project_revision:
                block(
                    "project_revision_changed",
                    "Novel Project revision 已变化，必须重新生成 Book Review 和修订分支。",
                )
            if bible.revision != branch.story_bible_revision:
                block(
                    "story_bible_revision_changed",
                    "Story Bible revision 已变化，旧分支不能继续作为修订来源。",
                )
            if plan.revision != branch.novel_plan_revision or plan.is_stale:
                block(
                    "novel_plan_changed_or_stale",
                    "Novel Plan revision 已变化或已过期。",
                )
            current_plan = chapter_plans.get(chapter_number)
            if current_plan is None:
                block("chapter_plan_missing", "当前章节的 Chapter Plan 已不存在。")
            elif (
                current_plan.chapter_plan_id != source.chapter_plan_id
                or current_plan.revision != source.chapter_plan_revision
                or current_plan.is_stale
            ):
                block(
                    "chapter_plan_changed_or_stale",
                    "Chapter Plan ID/revision 已变化或已过期。",
                )
            current_arc = arcs.get(source.arc_id)
            if current_arc is None:
                block("story_arc_missing", "当前章节所属 Story Arc 已不存在。")
            elif current_arc.revision != source.arc_revision or current_arc.is_stale:
                block(
                    "story_arc_changed_or_stale",
                    "Story Arc revision 已变化或已过期。",
                )
            try:
                chapter = self.manuscript_service.get_chapter(
                    novel_id,
                    source.manuscript_chapter_id,
                )
                accepted = chapter.accepted
            except ManuscriptNotFoundError:
                accepted = None
            if (
                accepted is None
                or not accepted.is_accepted
                or accepted.revision != source.accepted_revision
                or accepted.content_hash != source.content_hash
            ):
                block(
                    "accepted_source_changed",
                    "accepted Manuscript revision/hash 已变化，不能基于旧正文执行修订。",
                )
            tasks.append(BookRevisionTask(
                task_id=task_id,
                branch_id=branch.branch_id,
                chapter_number=chapter_number,
                title=current_plan.title if current_plan is not None else "",
                chapter_plan_id=source.chapter_plan_id,
                chapter_plan_revision=source.chapter_plan_revision,
                arc_id=source.arc_id,
                arc_revision=source.arc_revision,
                manuscript_chapter_id=source.manuscript_chapter_id,
                source_accepted_revision=source.accepted_revision,
                source_content_hash=source.content_hash,
                finding_ids=task_finding_ids,
                finding_codes=[item.code for item in task_findings],
                editorial_paragraphs=[
                    ref["paragraph"] for item in task_findings if item.code == "editorial_cross_chapter"
                    for ref in item.observed if ref["chapter_number"] == chapter_number
                ],
                instruction=self._task_instruction(branch, source, task_findings),
                status="blocked" if blockers else "ready",
                blockers=blockers,
                workflow_metadata={
                    "generation_target": "book_revision",
                    **({"book_revision_compact_output_contract": True} if any(
                        item.code == "chapter_word_count_out_of_range"
                        and type(item.observed) is int and type(item.expected) is int
                        and item.observed > item.expected for item in task_findings
                    ) else {}),
                    "book_revision_branch_id": branch.branch_id,
                    "book_revision_task_id": task_id,
                    "book_review_snapshot_token": branch.snapshot_token,
                    "book_revision_source_project_revision": branch.project_revision,
                    "book_revision_source_story_bible_revision": branch.story_bible_revision,
                    "book_revision_source_novel_plan_revision": branch.novel_plan_revision,
                    "book_revision_source_story_arc_id": source.arc_id,
                    "book_revision_source_story_arc_revision": source.arc_revision,
                    "book_revision_source_chapter_plan_id": source.chapter_plan_id,
                    "book_revision_source_chapter_plan_revision": source.chapter_plan_revision,
                    "source_manuscript_chapter_id": source.manuscript_chapter_id,
                    "source_accepted_revision": source.accepted_revision,
                    "source_content_hash": source.content_hash,
                    "book_revision_finding_ids": task_finding_ids,
                },
            ))
        ready_count = sum(item.status == "ready" for item in tasks)
        blocked_task_count = sum(item.status == "blocked" for item in tasks)
        return BookRevisionExecutionPlan(
            branch_id=branch.branch_id,
            novel_id=novel_id,
            snapshot_token=branch.snapshot_token,
            ready_count=ready_count,
            blocked_count=blocked_task_count + len(plan_blockers),
            blockers=plan_blockers,
            tasks=tasks,
        )

    def prepare_workflow_request(
        self,
        novel_id: str,
        branch_id: str,
        task_id: str,
        request: ChapterWorkflowRequest,
    ) -> ChapterWorkflowRequest:
        execution = self.execution_plan(novel_id, branch_id)
        task = next(
            (item for item in execution.tasks if item.task_id == task_id),
            None,
        )
        if task is None:
            raise BookRevisionBranchNotFoundError(
                f"Book revision task not found: {task_id}"
            )
        if task.status != "ready":
            reasons = "; ".join(item.message for item in task.blockers)
            raise BookRevisionBranchConflictError(
                "Book revision task is blocked: " + (reasons or task_id)
            )
        project = self.novel_service.get_project(novel_id)
        if request.user_id != project.user_id:
            raise BookRevisionBranchConflictError(
                "Workflow user_id does not own the selected Novel Project."
            )
        expected = {
            "novel_id": novel_id,
            "instruction": task.instruction,
            "chapter_plan_id": task.chapter_plan_id,
            "chapter_plan_revision": task.chapter_plan_revision,
        }
        actual = {
            "novel_id": request.novel_id,
            "instruction": request.instruction,
            "chapter_plan_id": request.chapter_plan_id,
            "chapter_plan_revision": request.chapter_plan_revision,
        }
        if actual != expected:
            raise BookRevisionBranchConflictError(
                "Workflow request does not match the frozen book revision task."
            )
        reserved = set(task.workflow_metadata)
        conflicts = sorted(
            key
            for key in reserved
            if key in request.metadata
            and request.metadata[key] != task.workflow_metadata[key]
        )
        if conflicts:
            raise BookRevisionBranchConflictError(
                "Workflow metadata conflicts with the frozen revision task: "
                + ", ".join(conflicts)
            )
        metadata = dict(request.metadata)
        metadata.update(task.workflow_metadata)
        if task.editorial_paragraphs:
            from app.chapter_length import character_count
            from app.workflows.book_passages import PASSAGES

            if PASSAGES not in metadata:
                accepted = self.manuscript_service.get_chapter(novel_id, task.manuscript_chapter_id).accepted
                if not accepted or accepted.content_hash != task.source_content_hash:
                    raise BookRevisionBranchConflictError("Editorial source changed during preparation.")
                lines = [line for line in accepted.content.splitlines() if line.strip()]
                metadata[PASSAGES] = {
                    "task_id": task.task_id, "sha256": task.source_content_hash,
                    "spans": [
                        dict(start=n, end=n, aim=character_count(lines[n-1]), reconstruct=True,
                             objective="按编辑要求只修订本段的矛盾，保留原口吻和前后接缝，不预告未来事件。")
                        for n in task.editorial_paragraphs
                    ],
                    "supplement_once": True,
                }
            if not task.matches_editorial_scope(metadata):
                raise BookRevisionBranchConflictError("Editorial edit must target only the cited paragraphs.")
        return request.model_copy(update={"metadata": metadata})

    def enqueue_task(
        self,
        novel_id: str,
        branch_id: str,
        task_id: str,
        request: ChapterWorkflowRequest,
        *,
        idempotency_key: str | None = None,
        priority: int = 0,
        max_attempts: int = 3,
        retry_base_seconds: float = 2.0,
        timeout_seconds: float | None = None,
    ) -> BookRevisionTaskEnqueueResult:
        prepared = self.prepare_workflow_request(
            novel_id,
            branch_id,
            task_id,
            request,
        )
        queue = self.workflow_queue or WorkflowAsyncQueue()
        run_id, deduplicated = queue.enqueue(
            prepared,
            idempotency_key=(
                idempotency_key
                or f"book-revision:{branch_id}:{task_id}"
            ),
            priority=priority,
            max_attempts=max_attempts,
            retry_base_seconds=retry_base_seconds,
            timeout_seconds=(900.0 if timeout_seconds is None else timeout_seconds),
        )
        control = queue.get_control(run_id)
        return BookRevisionTaskEnqueueResult(
            branch_id=branch_id,
            task_id=task_id,
            workflow_run_id=run_id,
            queue_status=str(control["queue_status"]),
            deduplicated=deduplicated,
        )

    def _editorial_finding(
        self, report: BookReview, payload: BookEditorialRevisionRequest,
    ) -> BookReviewFinding:
        """Bind editor-supplied concerns to exact accepted paragraphs, never to model scores."""
        if report.status != "pass":
            raise BookRevisionBranchConflictError("Resolve outstanding book review issues before editorial review.")
        chapters = {chapter.chapter_number: chapter for chapter in report.chapters}
        observed = []
        for ref in payload.citations:
            chapter = chapters.get(ref.chapter_number)
            if not chapter or not chapter.accepted or not chapter.manuscript_chapter_id:
                raise BookRevisionBranchConflictError("Editorial citation refers to an unavailable chapter.")
            source = self.manuscript_service.get_chapter(report.novel_id, chapter.manuscript_chapter_id).accepted
            if (not source or source.revision != chapter.accepted_revision
                    or hashlib.sha256(source.content.encode()).hexdigest() != source.content_hash):
                raise BookRevisionBranchConflictError("Editorial citation source changed.")
            lines = [line for line in source.content.splitlines() if line.strip()]
            if (ref.paragraph > len(lines) or ref.quote not in lines[ref.paragraph - 1]
                    or source.content.find(ref.quote) != source.content.rfind(ref.quote)):
                raise BookRevisionBranchConflictError("Editorial citation is ambiguous or not at the given paragraph.")
            observed.append(dict(**ref.model_dump(), accepted_revision=source.revision, content_hash=source.content_hash))
        digest = hashlib.sha256(json.dumps(
            [report.novel_id, report.snapshot_token, payload.chapter_number, payload.observation, observed],
            sort_keys=True, ensure_ascii=False, separators=(",", ":"),
        ).encode()).hexdigest()
        return BookReviewFinding(
            finding_id="editorial_" + digest, code="editorial_cross_chapter",
            path=f"chapters[{payload.chapter_number}].editorial", severity="moderate",
            message=payload.observation, observed=observed,
        )

    def create(
        self,
        novel_id: str,
        payload: BookRevisionBranchCreateRequest | BookEditorialRevisionRequest,
    ) -> tuple[BookRevisionBranch, bool]:
        report = self.review_service.review(
            novel_id,
            expected_project_revision=payload.expected_project_revision,
        )
        if report.snapshot_token != payload.snapshot_token:
            raise BookRevisionBranchConflictError(
                "Book Review snapshot token is stale; refresh before creating a revision branch."
            )
        finding_by_id = {item.finding_id: item for item in report.findings}
        if isinstance(payload, BookEditorialRevisionRequest):
            editorial = self._editorial_finding(report, payload)
            finding_by_id[editorial.finding_id] = editorial
            unique_ids = [editorial.finding_id]
        else:
            unique_ids = list(dict.fromkeys(payload.finding_ids))
        selected = [finding_by_id.get(finding_id) for finding_id in unique_ids]
        missing = [
            finding_id
            for finding_id, finding in zip(unique_ids, selected, strict=True)
            if finding is None
        ]
        if missing:
            raise BookRevisionBranchConflictError(
                "Revision branch findings are not present in the current snapshot: "
                + ", ".join(missing)
            )
        findings = [item for item in selected if item is not None]
        source_chapters = self._source_chapters(report)
        impact = self._impact(report, findings)
        default_title = "书级修订"
        if impact.direct_chapter_numbers:
            coordinates = "、".join(
                f"第{number}章" for number in impact.direct_chapter_numbers[:5]
            )
            default_title = f"{coordinates}修订"
        branch = BookRevisionBranch(
            branch_id=f"book_revision_{uuid.uuid4().hex}",
            novel_id=novel_id,
            branch_number=1,
            title=payload.title or default_title,
            instruction=payload.instruction,
            snapshot_token=report.snapshot_token,
            project_revision=report.project_revision,
            story_bible_revision=report.story_bible_revision,
            novel_plan_revision=report.novel_plan_revision,
            finding_ids=unique_ids,
            findings=findings,
            source_chapters=source_chapters,
            impact=impact,
            idempotency_key=payload.idempotency_key,
            created_at="1970-01-01T00:00:00+00:00",
            updated_at="1970-01-01T00:00:00+00:00",
        )
        return self.storage.create(
            branch,
            expected_project_revision=report.project_revision,
        )

    def _source_chapters(
        self,
        report: BookReview,
    ) -> list[BookRevisionBranchChapterSource]:
        arc_revisions = {item.arc_id: item.arc_revision for item in report.arcs}
        sources: list[BookRevisionBranchChapterSource] = []
        for chapter in report.chapters:
            if not chapter.accepted or not chapter.manuscript_chapter_id or not chapter.accepted_revision:
                continue
            accepted = self.manuscript_service.get_revision(
                report.novel_id,
                chapter.manuscript_chapter_id,
                chapter.accepted_revision,
            )
            sources.append(BookRevisionBranchChapterSource(
                chapter_number=chapter.chapter_number,
                manuscript_chapter_id=chapter.manuscript_chapter_id,
                accepted_revision=chapter.accepted_revision,
                content_hash=accepted.content_hash,
                chapter_plan_id=chapter.chapter_plan_id,
                chapter_plan_revision=chapter.chapter_plan_revision,
                arc_id=chapter.arc_id,
                arc_revision=arc_revisions[chapter.arc_id],
            ))
        return sources

    @classmethod
    def _impact(
        cls,
        report: BookReview,
        findings: list[BookReviewFinding],
    ) -> BookRevisionBranchImpact:
        all_numbers = [item.chapter_number for item in report.chapters]
        direct: set[int] = set()
        planning_refresh_required = False
        global_scope = False
        for finding in findings:
            finding_scoped = False
            match = re.search(r"chapters\[(\d+)\]", finding.path)
            if match:
                direct.add(int(match.group(1)))
                finding_scoped = True
            if finding.code == "cross_chapter_exact_repetition":
                for value in finding.observed if isinstance(finding.observed, list) else []:
                    pair = re.match(r"(\d+):(\d+):\d+", str(value))
                    if pair:
                        direct.update((int(pair.group(1)), int(pair.group(2))))
                        finding_scoped = True
            if finding.code == "accepted_chapters_incomplete" and isinstance(finding.observed, list):
                direct.update(int(item) for item in finding.observed)
                finding_scoped = True
            if finding.code in {
                "novel_plan_stale",
                "story_arc_stale",
                "chapter_plan_stale",
                "accepted_source_mismatch",
                "planned_book_word_count_mismatch",
            }:
                planning_refresh_required = True
            if not finding_scoped and finding.path.startswith(("summary.", "story_state.", "novel_plan.")):
                global_scope = True
        if global_scope or not direct:
            direct.update(all_numbers)
        direct_numbers = sorted(number for number in direct if number in set(all_numbers))
        first = min(direct_numbers) if direct_numbers else None
        continuity = [number for number in all_numbers if first is not None and number >= first]
        downstream = [number for number in continuity if number not in direct]
        arc_by_chapter = {item.chapter_number: item.arc_id for item in report.chapters}
        affected_arcs = sorted({arc_by_chapter[number] for number in direct_numbers})
        return BookRevisionBranchImpact(
            direct_chapter_numbers=direct_numbers,
            downstream_chapter_numbers=downstream,
            affected_arc_ids=affected_arcs,
            continuity_recheck_chapters=continuity,
            fact_projection_recheck_chapters=continuity,
            story_state_replay_from_chapter=first,
            planning_refresh_required=planning_refresh_required,
            whole_book_review_required=True,
            scope_reason=(
                "直接修订章节取自 finding path/证据；从最早受影响章节起，后续章节需要重新检查连续性、事实投影依赖和 Story State 重放。"
            ),
        )
