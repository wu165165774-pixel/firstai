"""Durable, model-free reattachment of same-prose state reassessments."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from app.manuscripts.schemas import ManuscriptAcceptRequest, ManuscriptImportRequest
from app.manuscripts.storage import ManuscriptConflictError
from app.workflows.attempts import DEFAULT_CHAPTER_ATTEMPTS, lineage_attempts
from app.workflows.state_reassessment import validate_reassessment_sources

from .schemas import NovelOrchestrationStateRebindRequest
from .storage import NovelOrchestrationConflictError


def _conflict(message: str) -> None:
    raise NovelOrchestrationConflictError(message)


def _fingerprint(run: dict[str, Any]) -> str:
    frozen = {key: run.get(key) for key in (
        "run_id", "parent_run_id", "root_run_id", "user_id", "novel_id",
        "workflow_type", "execution_status", "workflow_status", "quality_gate_passed",
        "request", "result", "versions",
    )}
    return hashlib.sha256(json.dumps(
        frozen, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        allow_nan=False,
    ).encode()).hexdigest()


def _authorization(detail: Any) -> dict[str, Any]:
    policy = detail.workflow
    return {
        "production_mode": policy.production_mode,
        "authorization_id": policy.authorization_id,
        "authorization_revision": policy.authorization_revision,
        "authorization_expires_at": (
            policy.authorization_expires_at.isoformat()
            if policy.authorization_expires_at else None
        ),
    }


def _validate(service: Any, conn: Any, detail: Any, step: Any, run: dict[str, Any],
              *, accepted_reassessment: Any = None) -> tuple[Any, int]:
    if (run.get("workflow_type") != "state_reassessment"
        or run.get("parent_run_id") != step.workflow_run_id
        or run.get("novel_id") != detail.novel_id or run.get("user_id") != detail.user_id
        or run.get("execution_status") != "succeeded"
        or run.get("workflow_status") != "completed" or not run.get("quality_gate_passed")):
        _conflict("Rebind requires the successful same-source state reassessment.")
    parent = service.workflow_queue.run_storage.get_run(step.workflow_run_id)
    request = run.get("request") or {}
    metadata = request.get("metadata") or {}
    binding = metadata.get("state_reassessment", {}).get("request", {})
    if (run.get("root_run_id") != parent.get("root_run_id")
        or metadata.get("orchestration_id") != detail.orchestration_id
        or metadata.get("orchestration_sequence_no") != step.sequence_no
        or binding.get("manuscript_chapter_id") != step.manuscript_chapter_id
        or binding.get("manuscript_revision") != step.candidate_revision
        or request.get("chapter_plan_id") != step.chapter_plan_id
        or request.get("chapter_plan_revision") != step.chapter_plan_revision):
        _conflict("Reassessment lineage or orchestration coordinates changed.")
    attempts = lineage_attempts(conn, {run["root_run_id"]})
    if attempts.active:
        _conflict("State rebind lineage is still active.")
    spent = attempts.total
    if spent > DEFAULT_CHAPTER_ATTEMPTS:
        _conflict("Rebind exceeds the cumulative three-attempt lineage budget.")
    if attempts.charged > detail.queue.max_chapter_attempts:
        _conflict("Rebind exceeds the chapter attempt budget.")
    source = validate_reassessment_sources(
        run, manuscript_storage=service.manuscript_service.storage,
        grounding_service=service.grounding_service,
        accepted_reassessment=accepted_reassessment,
    )
    # Preview uses source coordinates with the new run ID only. The actual
    # imported candidate is checked again before acceptance; no score is invented.
    preview_step = step.model_copy(update={"workflow_run_id": run["run_id"]})
    preview = source.model_copy(update={"source_workflow_run_id": run["run_id"]})
    blockers, _ = service._auto_accept_decision(detail, preview_step, SimpleNamespace(latest=preview))
    if blockers:
        _conflict(f"State rebind quality/authorization gates: {blockers}")
    return source, spent


def rebind_state_reassessment(service: Any, novel_id: str, orchestration_id: str,
                             payload: NovelOrchestrationStateRebindRequest) -> Any:
    """Prepare separately, then apply with a held workflow/authorization lock.

    A crash rolls back only the workflow DB transaction. The earlier prepared
    intent remains, allowing recovery of an already imported/accepted candidate
    through its immutable run binding. Neither phase invokes a text model.
    """
    try:
        return _rebind(service, novel_id, orchestration_id, payload)
    except (ManuscriptConflictError, KeyError, ValueError) as exc:
        raise NovelOrchestrationConflictError(str(exc)) from exc


def _rebind(service: Any, novel_id: str, orchestration_id: str,
            payload: NovelOrchestrationStateRebindRequest) -> Any:
    if Path(service.storage.db_path).resolve() != Path(service.workflow_queue.db_path).resolve():
        _conflict("Rebind requires the orchestration and workflow authority in the same database.")
    # A lost prepare/apply response can be retried without another DB write.
    current = service.storage.get(novel_id, orchestration_id)
    existing = current.metadata.get("state_rebind", {})
    same = (existing.get("workflow_run_id") == payload.workflow_run_id
            and existing.get("sequence_no") == payload.sequence_no)
    if same and (payload.action == "prepare" or existing.get("status") == "applied"):
        if payload.expected_revision not in {existing.get("prepared_from_revision"),
                                             existing.get("apply_from_revision"), current.revision}:
            _conflict("State rebind replay revision conflict.")
        return current
    with service.storage.state_rebind_transaction(
        novel_id, orchestration_id, expected_revision=payload.expected_revision,
    ) as (conn, detail):
        step = next((s for s in detail.steps if s.sequence_no == payload.sequence_no), None)
        if step is None or not step.manuscript_chapter_id:
            _conflict("Rebind chapter is not a persisted orchestration candidate.")
        if step.status not in {"accepted", "candidate_ready"}:
            _conflict("Only an accepted or candidate-ready chapter can be rebound.")
        active = conn.execute(
            """SELECT 1 FROM novel_orchestration_steps s JOIN workflow_runs r
               ON r.run_id=s.workflow_run_id LEFT JOIN workflow_run_jobs j ON j.run_id=r.run_id
               WHERE s.orchestration_id=? AND
               (r.execution_status IN ('queued','running','retrying','cancelling') OR
                j.queue_status IN ('queued','running','retry_wait','cancelling')) LIMIT 1""",
            (orchestration_id,),
        ).fetchone()
        if active:
            _conflict("A chapter workflow is still active; rebind requires a quiescent orchestration.")
        # Future accepted chapters would need full downstream replay, not this
        # narrowly authorized same-prose recovery operation.
        if any(s.sequence_no > step.sequence_no and s.status == "accepted" for s in detail.steps):
            _conflict("Rebind cannot invalidate later accepted chapters.")
        with service.manuscript_service.storage._connect() as novel_conn:
            later = novel_conn.execute(
                """SELECT 1 FROM manuscript_chapters WHERE novel_id=?
                   AND chapter_number>? AND accepted_revision IS NOT NULL LIMIT 1""",
                (novel_id, step.chapter_number),
            ).fetchone()
        if later:
            _conflict("Rebind cannot invalidate later accepted Manuscripts.")
        run = service.workflow_queue.run_storage.get_run(payload.workflow_run_id)
        manuscript = service.manuscript_service.get_chapter(novel_id, step.manuscript_chapter_id)
        if payload.action == "prepare":
            if detail.status not in {"paused", "waiting_for_acceptance"}:
                _conflict("Pause a quiescent candidate-waiting orchestration before rebind.")
            previous = detail.metadata.get("state_rebind", {})
            if previous.get("status") == "prepared":
                _conflict("Another state rebind is still prepared.")
            if (manuscript.chapter.accepted_revision != step.accepted_revision
                or manuscript.chapter.latest_revision != step.candidate_revision
                or manuscript.chapter.latest_source_workflow_run_id != step.workflow_run_id):
                _conflict("Manuscript no longer matches the original step snapshot.")
            source, _ = _validate(service, conn, detail, step, run)
            intent = {
                "status": "prepared", "sequence_no": step.sequence_no,
                "workflow_run_id": run["run_id"], "workflow_sha256": _fingerprint(run),
                "source_step": step.model_dump(mode="json"),
                "source_content_sha256": source.content_hash,
                "source_manuscript_revision": manuscript.chapter.revision,
                "authorization": _authorization(detail),
                "prepared_from_revision": detail.revision,
                "prepared_at": datetime.now(timezone.utc).isoformat(),
            }
            return service.storage.save_state_rebind(conn, detail, intent)
        intent = detail.metadata.get("state_rebind", {})
        if (detail.status != "paused" or intent.get("status") != "prepared"
            or intent.get("workflow_run_id") != run["run_id"]
            or intent.get("sequence_no") != step.sequence_no
            or intent.get("source_step") != step.model_dump(mode="json")
            or intent.get("workflow_sha256") != _fingerprint(run)
            or intent.get("authorization") != _authorization(detail)):
            _conflict("State rebind prepared intent, source, or authorization changed.")
        recovered_accept = (manuscript.accepted if manuscript.accepted is not None
                            and manuscript.accepted.source_workflow_run_id == run["run_id"] else None)
        _, spent = _validate(service, conn, detail, step, run,
                             accepted_reassessment=recovered_accept)
        if manuscript.chapter.latest_source_workflow_run_id != run["run_id"]:
            if manuscript.chapter.revision != intent["source_manuscript_revision"]:
                _conflict("Manuscript aggregate changed after rebind prepare.")
            service.manuscript_service.import_workflow_candidate(
                novel_id, ManuscriptImportRequest(workflow_run_id=run["run_id"],
                    expected_manuscript_revision=manuscript.chapter.revision),
            )
            manuscript = service.manuscript_service.get_chapter(novel_id, step.manuscript_chapter_id)
        candidate = manuscript.latest
        if candidate is None or candidate.source_workflow_run_id != run["run_id"]:
            _conflict("Rebind import did not produce the exact latest candidate.")
        rebound = step.model_copy(update={
            "workflow_run_id": run["run_id"], "candidate_revision": candidate.revision,
            "workflow_attempt": max(step.workflow_attempt, spent),
        })
        blockers, evidence = service._auto_accept_decision(detail, rebound, manuscript)
        if blockers:
            _conflict(f"Imported rebind candidate remains blocked: {blockers}")
        acceptance = None
        if step.status == "accepted":
            if recovered_accept is None:
                service.manuscript_service.accept_revision(
                    novel_id, step.manuscript_chapter_id, candidate.revision,
                    ManuscriptAcceptRequest(expected_manuscript_revision=manuscript.chapter.revision),
                )
            rebound.accepted_revision = candidate.revision
            acceptance = {
                **intent["authorization"], "acceptance_mode": "authorized_auto",
                "accepted_revision": candidate.revision, "workflow_run_id": run["run_id"],
                "quality_vector": evidence.get("quality_vector"),
                "source_revisions": evidence.get("source_revisions"),
                "chapter_plan_id": step.chapter_plan_id,
                "chapter_plan_revision": step.chapter_plan_revision,
                "story_arc_id": step.arc_id, "story_arc_revision": step.arc_revision,
                "replaces_accepted_revision": step.accepted_revision,
                "recovered_acceptance": recovered_accept is not None,
            }
        elif recovered_accept is not None:
            _conflict("An unaccepted rebind step was accepted outside this recovery intent.")
        intent = {**intent, "status": "applied", "apply_from_revision": detail.revision,
                  "candidate_revision": candidate.revision,
                  "accepted_revision": rebound.accepted_revision,
                  "cumulative_attempts": spent, "applied_at": datetime.now(timezone.utc).isoformat()}
        return service.storage.save_state_rebind(
            conn, detail, intent, step=rebound, acceptance_payload=acceptance,
        )


def assert_rebind_projections(service: Any, detail: Any) -> None:
    intent = detail.metadata.get("state_rebind", {})
    if not intent:
        return
    if intent.get("status") == "prepared":
        _conflict("Complete the prepared state rebind before resume.")
    service.assert_accepted_projections(detail, require_state=True)
