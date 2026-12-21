"""Pure helpers for fail-closed R8 Edition checkpoint recovery."""

from __future__ import annotations

import hashlib
import os
import uuid
from pathlib import Path
from typing import Any

from app.orchestrator.projections import accepted_projection_blockers
from app.workflows.attempts import chapter_generation_attempt_count, nonretryable_workflow_blocker


def _dump(value: Any) -> Any:
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    return value


def workflow_result_payload(value: Any) -> dict[str, Any]:
    """Submission results are Pydantic objects, not necessarily dictionaries."""
    payload = _dump(value)
    if payload is None:
        return {}
    if not isinstance(payload, dict):
        raise RuntimeError("Workflow result must be a structured object")
    return payload


def append_once(
    items: list[dict[str, Any]],
    record: dict[str, Any],
    keys: tuple[str, ...],
) -> None:
    identity = tuple(record.get(key) for key in keys)
    matches = [
        index
        for index, item in enumerate(items)
        if tuple(item.get(key) for key in keys) == identity
    ]
    if len(matches) > 1:
        raise RuntimeError(f"evidence contains duplicate records for {keys}: {identity}")
    if matches:
        items[matches[0]] = record
    else:
        items.append(record)


def write_export_once(path: Path, content: bytes) -> None:
    expected_hash = hashlib.sha256(content).hexdigest()
    if path.exists():
        if hashlib.sha256(path.read_bytes()).hexdigest() != expected_hash:
            raise RuntimeError(f"existing Edition export differs from regenerated output: {path}")
        return
    temporary = path.with_name(f"{path.name}.tmp.{os.getpid()}.{uuid.uuid4().hex}")
    try:
        with temporary.open("xb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.link(temporary, path)
        except FileExistsError:
            if hashlib.sha256(path.read_bytes()).hexdigest() != expected_hash:
                raise RuntimeError(
                    f"Edition export appeared with different bytes during resume: {path}"
                )
    finally:
        temporary.unlink(missing_ok=True)


def assert_orchestration_binding(
    detail: Any,
    *,
    novel_id: str,
    user_id: str,
    chapters: list[Any],
    arcs: list[Any],
    plan_revision: int,
    workflow: Any,
    queue: Any,
    start_chapter_number: int | None,
    end_chapter_number: int | None,
    resuming: bool,
) -> None:
    if detail.novel_id != novel_id or detail.user_id != user_id:
        raise RuntimeError("persisted orchestration owner or novel does not match resume evidence")
    expected_selection = {
        "arc_ids": [],
        "start_chapter_number": start_chapter_number,
        "end_chapter_number": end_chapter_number,
        "novel_plan_revision": plan_revision,
    }
    if _dump(detail.selection) != expected_selection:
        raise RuntimeError("persisted orchestration chapter selection does not match run evidence")
    if _dump(detail.workflow) != _dump(workflow) or _dump(detail.queue) != _dump(queue):
        raise RuntimeError("persisted orchestration policy does not match run evidence")
    selected = [
        chapter
        for chapter in chapters
        if (start_chapter_number is None or chapter.chapter_number >= start_chapter_number)
        and (end_chapter_number is None or chapter.chapter_number <= end_chapter_number)
    ]
    selected.sort(key=lambda item: item.chapter_number)
    arcs_by_id = {arc.arc_id: arc for arc in arcs}
    if len(detail.steps) != len(selected):
        raise RuntimeError("persisted orchestration chapter count does not match run evidence")
    for sequence_no, (step, chapter) in enumerate(zip(detail.steps, selected), 1):
        arc = arcs_by_id.get(chapter.arc_id)
        if (
            arc is None
            or step.sequence_no != sequence_no
            or step.chapter_number != chapter.chapter_number
            or step.chapter_plan_id != chapter.chapter_plan_id
            or step.chapter_plan_revision != chapter.revision
            or step.arc_id != chapter.arc_id
            or step.arc_revision != arc.revision
        ):
            raise RuntimeError("persisted orchestration chapter snapshot does not match run evidence")
    if resuming and detail.status in {"failed", "paused"}:
        raise RuntimeError(
            f"refusing automatic resume of {detail.status} orchestration; keep its evidence unchanged"
        )


def require_authorized_auto_acceptance(
    detail: Any,
    *,
    sequence_no: int,
    candidate_revision: int,
    workflow_run_id: str,
    authorization_id: str,
    authorization_revision: int,
    authorization_expires_at: str,
) -> dict[str, Any]:
    """Require the orchestration's audited authorized-auto acceptance event."""

    matching_steps = [
        step for step in detail.steps if step.sequence_no == sequence_no
    ]
    if len(matching_steps) != 1:
        raise RuntimeError(
            f"automatic acceptance step is missing or duplicated: {sequence_no}"
        )
    step = matching_steps[0]
    matching_events = [
        event
        for event in detail.events
        if event.event_type == "chapter_auto_accepted"
        and event.chapter_sequence_no == sequence_no
        and isinstance(event.payload, dict)
        and event.payload.get("accepted_revision") == candidate_revision
    ]
    if step.status != "accepted" or step.accepted_revision != candidate_revision:
        blocked_events = [
            event
            for event in detail.events
            if event.event_type == "auto_acceptance_blocked"
            and event.chapter_sequence_no == sequence_no
        ]
        blockers = []
        if blocked_events:
            payload = blocked_events[-1].payload
            if isinstance(payload, dict):
                blockers = payload.get("blockers", [])
        raise RuntimeError(
            "authorized automatic acceptance did not accept the exact candidate; "
            f"sequence={sequence_no}, status={step.status}, "
            f"accepted_revision={step.accepted_revision}, blockers={blockers}"
        )
    if len(matching_events) != 1:
        raise RuntimeError(
            "accepted candidate lacks exactly one chapter_auto_accepted audit event: "
            f"sequence={sequence_no}, events={len(matching_events)}"
        )
    event = matching_events[0]
    payload = event.payload if isinstance(event.payload, dict) else {}
    if (
        step.candidate_revision != candidate_revision
        or step.workflow_run_id != workflow_run_id
        or payload.get("accepted_revision") != candidate_revision
        or payload.get("authorization_id") != authorization_id
        or payload.get("authorization_revision") != authorization_revision
        or payload.get("authorization_expires_at") != authorization_expires_at
        or payload.get("acceptance_mode") != "authorized_auto"
        or (payload.get("workflow_run_id") is not None
            and payload["workflow_run_id"] != workflow_run_id)
        or detail.workflow.production_mode != "authorized_auto"
        or detail.workflow.authorization_id != authorization_id
        or detail.workflow.authorization_revision != authorization_revision
        or detail.workflow.authorization_expires_at.isoformat()
        != authorization_expires_at
    ):
        raise RuntimeError(
            "automatic acceptance audit does not match the current candidate "
            "and production authorization"
        )
    return payload


def validate_isolated_production_authorization(
    authorization_id: str,
    authorization_revision: int,
    expires_at: str,
    *,
    now: Any = None,
    maximum_lifetime_seconds: int = 30 * 24 * 60 * 60,
) -> Any:
    """Validate the explicit, bounded authorization offered by the runner CLI."""

    from datetime import datetime, timedelta, timezone

    normalized_id = str(authorization_id or "").strip()
    if not normalized_id or len(normalized_id) > 256:
        raise RuntimeError("production authorization ID must contain 1-256 characters")
    try:
        normalized_revision = int(authorization_revision)
    except (TypeError, ValueError) as exc:
        raise RuntimeError("production authorization revision must be positive") from exc
    if isinstance(authorization_revision, bool) or normalized_revision < 1:
        raise RuntimeError("production authorization revision must be positive")
    if maximum_lifetime_seconds < 1:
        raise ValueError("maximum authorization lifetime must be positive")
    try:
        parsed_expiry = datetime.fromisoformat(
            str(expires_at or "").replace("Z", "+00:00")
        )
    except ValueError as exc:
        raise RuntimeError("production authorization expiry is invalid") from exc
    if parsed_expiry.tzinfo is None:
        raise RuntimeError("production authorization expiry must include a timezone")
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        raise ValueError("authorization validation clock must include a timezone")
    parsed_expiry = parsed_expiry.astimezone(timezone.utc)
    current = current.astimezone(timezone.utc)
    if parsed_expiry <= current:
        raise RuntimeError("production authorization has expired")
    if parsed_expiry > current + timedelta(seconds=maximum_lifetime_seconds):
        raise RuntimeError("isolated Edition production authorization exceeds its lifetime")
    return parsed_expiry


def advance_after_workflow(service: Any, detail: Any, *, user_id: str) -> Any:
    """Honor a concurrent pause without retrying a stale advance or importing the draft."""
    from app.orchestrator.storage import NovelOrchestrationConflictError

    key = (detail.novel_id, detail.orchestration_id)
    try:
        return service.advance(*key, expected_revision=detail.revision, user_id=user_id)
    except NovelOrchestrationConflictError:
        current = service.get(*key)
        # Only a single pause of this exact workflow may supersede the local snapshot.
        # Authorization edits, chapter changes and all other conflicts still fail.
        if (detail.status != "waiting_for_workflow" or current.status != "paused"
                or current.paused_from_status != detail.status or current.revision != detail.revision + 1
                or current.user_id != user_id or current.user_id != detail.user_id
                or (current.novel_id, current.orchestration_id) != key
                or current.current_sequence_no != detail.current_sequence_no
                or current.accepted_chapters != detail.accepted_chapters
                or current.workflow != detail.workflow or current.steps != detail.steps
                or current.metadata != detail.metadata or current.events[:-1] != detail.events
                or not current.events or current.events[-1].event_type != "orchestration_paused"
                or current.events[-1].chapter_sequence_no != detail.current_sequence_no
                or current.events[-1].payload.get("paused_from_status") != detail.status):
            raise
        return current


def edition_freeze_blockers(
    orchestration_status: str,
    runner_result: str | None,
) -> list[str]:
    """Require a completed orchestration and no runner-level quality blocker."""

    blockers: list[str] = []
    if orchestration_status != "completed":
        blockers.append(f"orchestration_{orchestration_status or 'incomplete'}")
    if runner_result not in {None, "completed"}:
        blockers.append(f"runner_{runner_result}")
    return blockers


def provider_recovery_checkpoint(
    run_summary: dict[str, Any],
    *,
    sequence_no: int,
    chapter_number: int,
    workflow_run_id: str,
) -> dict[str, Any] | None:
    """Describe a 402 pause without turning the Edition checkpoint terminal."""

    if (
        run_summary.get("provider_insufficient_balance") is not True
        or run_summary.get("quality_gate_passed") is True
    ):
        return None
    draft_characters = run_summary.get("latest_content_length", 0)
    if type(draft_characters) is not int or draft_characters < 0:
        raise RuntimeError("provider recovery checkpoint has invalid draft length")
    return {
        "status": "waiting_for_provider_recovery",
        "sequence_no": sequence_no,
        "chapter_number": chapter_number,
        "workflow_run_id": workflow_run_id,
        "termination_reason": "provider_insufficient_balance",
        "draft_retained": bool(run_summary.get("resumable") and draft_characters > 0),
        "draft_characters": draft_characters,
        "quality_gate_passed": False,
    }


def validate_provider_recovery_checkpoint(checkpoint: Any) -> dict[str, Any]:
    """Validate the durable 402 pause record shared by writer and loader."""

    if not isinstance(checkpoint, dict) or (
        checkpoint.get("status") != "waiting_for_provider_recovery"
        or checkpoint.get("termination_reason") != "provider_insufficient_balance"
        or checkpoint.get("quality_gate_passed") is not False
        or type(checkpoint.get("sequence_no")) is not int
        or checkpoint["sequence_no"] < 1
        or type(checkpoint.get("chapter_number")) is not int
        or checkpoint["chapter_number"] < 1
        or not isinstance(checkpoint.get("workflow_run_id"), str)
        or not checkpoint["workflow_run_id"].strip()
        or type(checkpoint.get("draft_retained")) is not bool
        or type(checkpoint.get("draft_characters")) is not int
        or checkpoint["draft_characters"] < 0
    ):
        raise RuntimeError("provider recovery checkpoint is invalid")
    return checkpoint


def mark_provider_recovery_pending(
    evidence: dict[str, Any],
    checkpoint: dict[str, Any],
    *,
    error: str | None = None,
) -> None:
    """Persist a provider pause without reopening already-terminal evidence."""

    if evidence.get("result") is not None or evidence.get("finished_at") is not None:
        raise RuntimeError("terminal Edition evidence cannot become resumable")
    validate_provider_recovery_checkpoint(checkpoint)
    evidence["checkpoint_status"] = "waiting_for_provider_recovery"
    evidence["pending_provider_recovery"] = dict(checkpoint)
    evidence["terminal_error"] = (
        error
        or "LLM provider returned HTTP 402; restore balance and explicitly retry."
    )


def assert_provider_recovery_retry_applied(
    checkpoint: dict[str, Any],
    *,
    orchestration_status: str,
    sequence_no: int,
    chapter_number: int,
    workflow_run_id: str | None,
) -> None:
    """Require an explicit orchestration retry to replace the 402 Workflow run."""

    if orchestration_status in {"failed", "paused"}:
        raise RuntimeError(
            "provider recovery requires an explicit orchestration retry before resuming"
        )
    if (
        sequence_no != checkpoint.get("sequence_no")
        or chapter_number != checkpoint.get("chapter_number")
        or not isinstance(workflow_run_id, str)
        or not workflow_run_id.strip()
        or workflow_run_id == checkpoint.get("workflow_run_id")
    ):
        raise RuntimeError(
            "provider recovery retry must create a new Workflow run for the blocked chapter"
        )


def consume_provider_recovery_checkpoint_after_retry(
    evidence: dict[str, Any],
    *,
    orchestration_status: str,
    sequence_no: int,
    chapter_number: int,
    workflow_run_id: str | None,
) -> bool:
    """Clear a 402 checkpoint only after its exact chapter has a new Workflow run."""

    checkpoint = evidence.get("pending_provider_recovery")
    if checkpoint is None:
        return False
    if evidence.get("checkpoint_status") != "waiting_for_provider_recovery":
        raise RuntimeError("provider recovery checkpoint status is inconsistent")
    validate_provider_recovery_checkpoint(checkpoint)
    assert_provider_recovery_retry_applied(
        checkpoint,
        orchestration_status=orchestration_status,
        sequence_no=sequence_no,
        chapter_number=chapter_number,
        workflow_run_id=workflow_run_id,
    )
    evidence.pop("pending_provider_recovery")
    evidence["checkpoint_status"] = "running"
    return True
