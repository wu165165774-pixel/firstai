"""Model-free, source-bound recovery of an explicitly blocked Edition run."""
from __future__ import annotations

import copy
import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.orchestrator.projections import inspect_projections
from app.workflows.attempts import balance_stop, job_ledger_sql, verify_attempt_lineage
from scripts.r8_blueprint_evidence import (
    load_edition_terminal_recovery_source,
    save_edition_evidence,
)
from scripts.r8_edition_resume import (
    chapter_generation_attempt_count,
    require_authorized_auto_acceptance,
    validate_isolated_production_authorization,
)


def load_redraft_decision(root: Path, *, digest: str, terminal_sha256: str, confirm: bool):
    """Only accept a separately confirmed, content-addressed editorial decision."""
    from app.orchestrator.redraft import DECISION_ADAPTER

    if confirm is not True or not re.fullmatch("[0-9a-f]{64}", digest):
        raise RuntimeError("Redraft requires explicit confirmation and decision SHA-256")
    path = root / "evidence" / f"redraft_{digest}.json"
    if not path.is_file() or path.resolve() != path or path.is_symlink():
        raise RuntimeError("Missing or linked redraft decision")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != digest:
        raise RuntimeError("Redraft decision SHA-256 mismatch")
    decision = DECISION_ADAPTER.validate_json(raw)
    if decision.terminal_sha256 != terminal_sha256:
        raise RuntimeError("Redraft decision is bound to a different terminal checkpoint")
    return decision


def consume_redraft(checkpoint: dict, detail: Any, service: Any, story_state: Any,
                    *, root: Path, digest: str, confirm: bool) -> Any:
    """Publish a single new draft job, including crash recovery after queue commit."""
    from app.orchestrator.redraft import apply_redraft

    pending = checkpoint["pending_redraft"]
    if not digest or pending["decision_sha256"] != digest:
        raise RuntimeError("Pending redraft requires the exact separate decision")
    recovery = checkpoint["state_recovery"]
    decision = load_redraft_decision(
        root, digest=digest, terminal_sha256=recovery["parent_sha256"], confirm=confirm,
    )
    parent_path = Path(recovery["parent_path"])
    if (not parent_path.is_relative_to(root) or parent_path.resolve() != parent_path
            or hashlib.sha256(parent_path.read_bytes()).hexdigest() != decision.terminal_sha256):
        raise RuntimeError("Redraft terminal parent changed")
    validate_recorded_acceptances(checkpoint, detail, service.manuscript_service, story_state)
    updated = apply_redraft(service, detail, decision)
    step = service._current_step(updated)
    checkpoint.setdefault("reviewed_redrafts", []).append({
        **pending, "workflow_run_id": step.workflow_run_id, "decision": decision.model_dump(mode="json"),
    })
    del checkpoint["pending_redraft"]
    return updated


def accepted_record(detail: Any, step: Any, manuscripts: Any, story_state: Any,
                    source_revisions: tuple[int, int, int]) -> dict:
    """Read and verify one exact accepted revision, without repairing anything."""
    policy = detail.workflow
    authorization = require_authorized_auto_acceptance(
        detail, sequence_no=step.sequence_no, candidate_revision=step.accepted_revision,
        workflow_run_id=step.workflow_run_id, authorization_id=policy.authorization_id,
        authorization_revision=policy.authorization_revision,
        authorization_expires_at=policy.authorization_expires_at.isoformat(),
    )
    chapter = manuscripts.get_chapter(detail.novel_id, step.manuscript_chapter_id)
    revision = chapter.accepted
    if (revision is None or chapter.chapter.accepted_revision != step.accepted_revision
            or revision.revision != step.accepted_revision
            or revision.source_workflow_run_id != step.workflow_run_id
            or revision.source_chapter_plan_id != step.chapter_plan_id
            or revision.source_chapter_plan_revision != step.chapter_plan_revision
            or revision.source_story_arc_id != step.arc_id
            or revision.source_story_arc_revision != step.arc_revision
            or (revision.source_project_revision, revision.source_story_bible_revision,
                revision.source_novel_plan_revision) != source_revisions
            or hashlib.sha256(revision.content.encode()).hexdigest() != revision.content_hash):
        raise RuntimeError("Accepted Manuscript content or planning source changed")
    # The stored projection must still be supported by the reviewed workflow,
    # even when the text hash is unchanged across state reassessments.
    from app.manuscripts.service import ManuscriptService
    from app.manuscripts.storage import ManuscriptConflictError

    try:
        workflow = manuscripts.workflow_storage.get_run(step.workflow_run_id)
        if (workflow["run_id"] != revision.source_workflow_run_id
                or workflow["novel_id"] != detail.novel_id or workflow["user_id"] != detail.user_id
                or workflow["execution_status"] != "succeeded" or workflow["workflow_status"] != "completed"
                or workflow["workflow_type"] not in {"chapter_production", "state_reassessment"}
                or not workflow["quality_gate_passed"] or workflow["latest_content"] != revision.content
                or workflow["result"]["final_content"] != revision.content):
            raise ValueError("Source workflow changed.")
        ManuscriptService.verify_revision_review(workflow, revision, get_run=manuscripts.workflow_storage.get_run)
    except (ManuscriptConflictError, KeyError, TypeError, ValueError) as exc:
        raise RuntimeError("Accepted workflow or final registry evidence changed") from exc
    projections = inspect_projections(
        manuscripts, story_state.storage, detail.novel_id,
        step.manuscript_chapter_id, step.accepted_revision,
    )
    if projections.blockers:
        raise RuntimeError(f"Accepted recovery projections are incomplete: {projections.blockers}")
    return {
        "sequence_no": step.sequence_no, "chapter_number": step.chapter_number,
        "manuscript_chapter_id": step.manuscript_chapter_id,
        "candidate_revision": step.candidate_revision,
        "accepted_revision": revision.revision,
        "workflow_run_id": step.workflow_run_id,
        "content_characters": len(revision.content), "content_sha256": revision.content_hash,
        "fact_projection_status": projections.fact_status,
        "story_state_projection_status": projections.state_status,
        "authorization_id": policy.authorization_id,
        "authorization_revision": policy.authorization_revision,
        "authorization_accepted_revision": authorization["accepted_revision"],
    }


def validate_recorded_acceptances(evidence: dict, detail: Any, manuscripts: Any,
                                  story_state: Any) -> list[dict]:
    """Never skip a checkpointed acceptance merely because its sequence exists."""
    sources = tuple(evidence[key] for key in (
        "source_project_revision", "source_story_bible_revision", "source_novel_plan_revision",
    ))
    seen: set[int] = set()
    verified = []
    for record in evidence["accepted_chapters"]:
        sequence = record.get("sequence_no")
        if sequence in seen:
            raise RuntimeError("Duplicate accepted checkpoint sequence")
        seen.add(sequence)
        matches = [step for step in detail.steps if step.sequence_no == sequence]
        if len(matches) != 1:
            raise RuntimeError("Accepted checkpoint sequence is missing")
        actual = accepted_record(detail, matches[0], manuscripts, story_state, sources)
        if any(record[key] != value for key, value in actual.items() if key in record):
            raise RuntimeError("Accepted checkpoint differs from current domain evidence")
        required = {"sequence_no", "chapter_number", "manuscript_chapter_id",
                    "candidate_revision", "accepted_revision", "authorization_id",
                    "authorization_revision"}
        if not required.issubset(record):
            raise RuntimeError("Accepted checkpoint is missing source coordinates")
        verified.append(actual)
    return verified


def _attempt_ledger(parent: dict, detail: Any, run_storage: Any, *, novels=None) -> list[dict]:
    """Read the full ledger, including failed reassessments and queue retries."""
    with run_storage._connect() as conn:
        jobs, attempts = job_ledger_sql(conn)
        rows = conn.execute(
            f"""SELECT r.*, {attempts} AS job_attempts, j.queue_status, j.last_error AS job_error
               FROM workflow_runs r LEFT JOIN {jobs} j ON j.run_id=r.run_id
               WHERE r.novel_id=? AND r.user_id=? ORDER BY r.created_at, r.run_id""",
            (detail.novel_id, detail.user_id),
        ).fetchall()
    from app.orchestrator.plan_rebind import verify_plan_history

    historical = verify_plan_history(detail, novels, rows)
    previous = {record["workflow_run_id"]: record for record in parent["chapter_runs"]}
    if len(previous) != len(parent["chapter_runs"]):
        raise RuntimeError("Duplicate parent workflow attempts")
    steps = {step.sequence_no: step for step in detail.steps}
    selected = {}
    for row in rows:
        request = json.loads(row["request_json"])
        metadata = request.get("metadata") or {}
        if metadata.get("orchestration_id") != detail.orchestration_id:
            if row["run_id"] in previous or any(s.workflow_run_id == row["run_id"] for s in detail.steps):
                raise RuntimeError("Workflow attempt has a different orchestration binding")
            continue
        sequence = metadata.get("orchestration_sequence_no")
        step = steps.get(sequence)
        if (step is None or request.get("chapter_plan_id") != step.chapter_plan_id
                or (sequence, request.get("chapter_plan_revision")) !=
                   historical.get(row["run_id"], (sequence, step.chapter_plan_revision))
                or request.get("provider") != "deepseek"
                or request.get("model") != detail.workflow.model
                or row["workflow_type"] not in {"chapter_production", "state_reassessment"}):
            raise RuntimeError("Workflow attempt coordinates or model changed")
        if (row["execution_status"] in {"queued", "running", "retrying", "cancelling"}
                or row["queue_status"] in {"queued", "running", "retry_wait", "cancelling"}):
            raise RuntimeError("Recovery requires a quiescent workflow ledger")
        selected[row["run_id"]] = (row, step)
    if not set(previous).issubset(selected):
        raise RuntimeError("Parent workflow attempt is missing from the domain ledger")
    try:
        verify_attempt_lineage(row for row, _ in selected.values())
    except ValueError as exc:
        raise RuntimeError("Workflow attempt lineage is incomplete or cyclic") from exc
    records = []
    for run_id, (row, step) in selected.items():
        root = selected[row["root_run_id"]]
        if root[0]["workflow_type"] != "chapter_production" or root[1].sequence_no != step.sequence_no:
            raise RuntimeError("Workflow attempt lineage is incomplete")
        old = copy.deepcopy(previous.get(run_id, {}))
        if "root_run_id" in old and old["root_run_id"] != row["root_run_id"]:
            raise RuntimeError("Parent workflow attempt changed root")
        if old and (old["sequence_no"] != step.sequence_no
                    or old["chapter_number"] != step.chapter_number):
            raise RuntimeError("Parent workflow attempt changed chapter coordinates")
        result = json.loads(row["result_json"]) if row["result_json"] else {}
        termination = (result.get("metadata") or {}).get("termination_reason")
        records.append({
            **old, "sequence_no": step.sequence_no, "chapter_number": step.chapter_number,
            "workflow_run_id": run_id, "root_run_id": row["root_run_id"],
            "workflow_type": row["workflow_type"],
            "workflow_attempt": old.get("workflow_attempt", 1 + sum(
                item["sequence_no"] == step.sequence_no for item in records)),
            "budget_attempts": max(1, row["job_attempts"] or 0),
            "queue_status": row["queue_status"], "execution_status": row["execution_status"],
            "workflow_status": row["workflow_status"],
            "quality_gate_passed": bool(row["quality_gate_passed"]),
            "provider_insufficient_balance": balance_stop(
                termination, (result.get("metadata") or {}).get("error") or row["error"] or row["job_error"],
            ),
            "termination_reason": termination, "error": row["error"],
            "latest_content_length": len(row["latest_content"]),
        })
    for step in detail.steps:
        if step.workflow_run_id and step.workflow_run_id not in selected:
            raise RuntimeError("Current workflow is missing from the attempt ledger")
        spent = chapter_generation_attempt_count(records, step.chapter_number)
        limit = parent["workflow"]["max_chapter_attempts"]
        if spent > limit:
            # An explicit rejection grants one separate, single-claim child.
            # Never infer an allowance from a counter or a checkpoint alone.
            reviewed = [event.payload for event in detail.events
                        if event.chapter_sequence_no == step.sequence_no
                        and event.event_type == "chapter_workflow_retried"
                        and event.payload.get("reviewed_redraft")]
            if not _verified_exceptions(reviewed, parent, selected, step, limit, spent):
                raise RuntimeError("Recovery exceeds the cumulative chapter attempt budget")
    return records


def _verified_exceptions(events, parent, selected, step, limit, spent) -> bool:
    from app.orchestrator.redraft import (
        AppendixCorrection, CrashReplayDecision, DECISION_ADAPTER, RejectedReviewContinuation,
        EmptyDraftReplay, LengthEditDecision, DialogueReviewDecision, extension_source, verify_empty_completion,
        TransitionCorrectionDecision, check_transition_correction, SourceEditDecision,
    )
    from app.orchestrator.storage import NovelOrchestrationConflictError
    from app.workflows.length_edit import ACTIONS, REVIEWED_EDITS, LengthEditSource
    from app.workflows.dialogue_revision import DIALOGUE
    from app.workflows.continuity_repair import SOURCE_EDIT
    from app.workflows.schemas import ChapterWorkflowRequest
    from app.workflows.rejected_review import rejected_review_checkpoint

    if not events or spent != limit + len(events):
        return False
    # Copy editing is independent of how the rejected draft was produced.
    # Only the exact ordered suffix is valid. No repeats or intervening draft.
    actions = [e["reviewed_redraft"].get("action") for e in events if isinstance(e.get("reviewed_redraft"), dict)]
    if "reject_review_within_budget_once" in actions:
        # A budgeted rejection has no authority to exceed the original cap.
        return False
    if SOURCE_EDIT in actions and actions not in (
        [SOURCE_EDIT], ["reject_misreported_transition_once", SOURCE_EDIT],
    ):
        return False
    edits = tuple(action for action in actions if action in REVIEWED_EDITS or action == SOURCE_EDIT)
    if edits != (SOURCE_EDIT,):
        reductions = edits[:-1] if edits and edits[-1] == DIALOGUE else edits
        if (reductions != ACTIONS[:len(reductions)] or (edits and not reductions)
                or (edits and tuple(actions[-len(edits):]) != edits)):
            return False
    draft_events = events[:len(events)-len(edits)]
    last = draft_events[-1].get("reviewed_redraft") if draft_events else None
    empty_last = isinstance(last, dict) and last.get("action") == "recover_empty_completion_once"
    editorial_count = len(draft_events) - int(empty_last)
    if draft_events and editorial_count not in (1, 2, 3):
        return False
    previous_id = None
    for index, event in enumerate(events):
        audit = event.get("reviewed_redraft")
        try:
            decision = DECISION_ADAPTER.validate_python(audit)
            if isinstance(decision, (LengthEditDecision, DialogueReviewDecision, SourceEditDecision)):
                if index < len(draft_events) or (previous_id and decision.rejected_run_id != previous_id):
                    return False
            elif isinstance(decision, EmptyDraftReplay):
                if index != editorial_count or not previous_id:
                    return False
            elif isinstance(decision, AppendixCorrection):
                if not index or index != editorial_count - 1:
                    return False
            elif index != int(isinstance(decision, (CrashReplayDecision, RejectedReviewContinuation))):
                return False
        except ValueError:
            return False
        run_id = event.get("workflow_run_id")
        child = selected.get(run_id) if isinstance(run_id, str) else None
        rejected = selected.get(decision.rejected_run_id)
        if not child or not rejected or child[1] != step or rejected[1] != step:
            return False
        row, source = child[0], rejected[0]
        if (row["parent_run_id"] != (previous_id or decision.rejected_run_id)
                or row["root_run_id"] != decision.root_run_id or source["root_run_id"] != decision.root_run_id
                or row["job_attempts"] != 1 or decision.spent_attempts != limit + index
                or decision.rejected_sha256 != hashlib.sha256(source["latest_content"].encode()).hexdigest()
                or (json.loads(row["request_json"]).get("metadata") or {}).get("reviewed_redraft") != audit
                or not any(isinstance(item, dict) and item.get("decision") == audit
                           and item.get("workflow_run_id") == run_id for item in parent.get("reviewed_redrafts", []))):
            return False
        if isinstance(decision, SourceEditDecision):
            try:
                old = {**dict(source), "request": json.loads(source["request_json"]),
                       "result": json.loads(source["result_json"])}
                decision.load(old, ChapterWorkflowRequest.model_validate_json(row["request_json"]))
                data = json.loads(row["result_json"]) if row["result_json"] else {}
                if row["quality_gate_passed"] or data.get("review_report"):
                    decision.replay(old, {**dict(row), "request": json.loads(row["request_json"]), "result": data})
            except (TypeError, KeyError, ValueError):
                return False
        elif isinstance(decision, TransitionCorrectionDecision):
            def parsed(item):
                return {**dict(item), "request": json.loads(item["request_json"]),
                        "result": json.loads(item["result_json"])}
            try:
                baseline, original_step = selected[decision.reviewed_run_id]
                if original_step != step or baseline["queue_status"] != "completed" or index != 0:
                    return False
                check_transition_correction(parsed(source), parsed(baseline), decision)
            except (TypeError, KeyError, ValueError, NovelOrchestrationConflictError):
                return False
        elif isinstance(decision, (LengthEditDecision, DialogueReviewDecision)):
            def recorded(run_id):
                item = selected[run_id][0]
                return {**dict(item), "result": json.loads(item["result_json"]),
                        "request": json.loads(item["request_json"])}
            try:
                editor = LengthEditSource.load(recorded(decision.rejected_run_id),
                                               ChapterWorkflowRequest.model_validate_json(row["request_json"]),
                                               get_run=recorded)
                if isinstance(decision, DialogueReviewDecision) and row["latest_content"]:
                    editor.verify_dialogue_result(recorded(run_id))
            except (TypeError, ValueError, KeyError):
                return False
        elif isinstance(decision, EmptyDraftReplay):
            failed = selected[previous_id][0]
            if failed["queue_status"] != "dead_letter" or failed["job_attempts"] != 1:
                return False
            try:
                verify_empty_completion({
                    **dict(failed), "result": json.loads(failed["result_json"]),
                    "request": json.loads(failed["request_json"]),
                }, decision, json.loads(row["request_json"]))
            except (TypeError, ValueError, KeyError, NovelOrchestrationConflictError):
                return False
        elif isinstance(decision, AppendixCorrection):
            request = json.loads(row["request_json"])
            if (decision.rejected_run_id != previous_id
                    or request.get("auto_rewrite") is not False or request.get("max_revision_rounds") != 0
                    or request["metadata"].get("disable_segmented_draft") is not True):
                return False
            try:
                base = extension_source({**dict(source), "result": json.loads(source["result_json"])}, decision)
            except (TypeError, ValueError, KeyError, NovelOrchestrationConflictError):
                return False
            if not request.get("instruction", "").endswith("\n待修订原稿开始\n" + base + "\n待修订原稿结束"):
                return False
        elif isinstance(decision, RejectedReviewContinuation):
            if (decision.rejected_run_id != previous_id
                    or events[0]["reviewed_redraft"].get("action") != "reject_misgrounded_draft_once"
                    or json.loads(row["request_json"])["metadata"].get("resumed_from_run_id") != previous_id):
                return False
            try:
                rejected_review_checkpoint({**dict(source), "result": json.loads(source["result_json"])}, audit)
            except (TypeError, ValueError, KeyError):
                return False
        elif index:
            failed = selected[previous_id][0]
            if (decision.crashed_run_id != previous_id or failed["parent_run_id"] != decision.rejected_run_id
                    or failed["execution_status"] != "dead_letter" or failed["queue_status"] != "dead_letter"
                    or failed["error"] != decision.crash_error or failed["job_error"] != decision.crash_error
                    or failed["result_json"] or failed["latest_content"] or failed["quality_gate_passed"]):
                return False
        previous_id = run_id
    return True


def derive_recovery_checkpoint(*, parent: dict, current_binding: dict, detail: Any,
                               expected_revision: int, manuscripts: Any, story_state: Any,
                               run_storage: Any, source_path: Any, parent_sha256: str,
                               output: Any, root: Any, confirm: bool,
                               redraft_digest: str = "", confirm_redraft: bool = False,
                               orchestration: Any = None) -> dict:
    """Publish a new checkpoint; never reset a terminal parent in place."""
    reloaded = load_edition_terminal_recovery_source(
        root, source_path, expected_sha256=parent_sha256, output=output, confirm=confirm,
    )
    if reloaded != parent:
        raise RuntimeError("Recovery parent changed during validation")
    old_binding = parent["run_binding"]
    if ({k: v for k, v in old_binding.items() if k != "runner_sources"}
            != {k: v for k, v in current_binding.items() if k != "runner_sources"}):
        raise RuntimeError("Recovery cannot change the frozen run binding")
    old_sources, new_sources = old_binding.get("runner_sources"), current_binding.get("runner_sources")
    if (not isinstance(old_sources, dict) or not isinstance(new_sources, dict)
            or (old_sources.keys() != new_sources.keys()
                and set(new_sources) - set(old_sources) != {"edition_state_recovery_helper_sha256"})
            or not set(old_sources).issubset(new_sources) or not new_sources
            or any(not isinstance(value, str) or len(value) != 64
                   or any(c not in "0123456789abcdef" for c in value)
                   for value in [*old_sources.values(), *new_sources.values()])):
        raise RuntimeError("Recovery runner source hashes are invalid")
    if (type(expected_revision) is not int or detail.revision != expected_revision
            or detail.orchestration_id != parent["orchestration_id"]
            or detail.novel_id != parent["novel_id"] or detail.user_id != parent["user_id"]
            or (not redraft_digest and detail.status != "ready")):
        raise RuntimeError("Recovery requires the exact ready orchestration revision")
    if redraft_digest:
        from app.orchestrator.redraft import prepare_redraft

        decision = load_redraft_decision(
            root, digest=redraft_digest, terminal_sha256=parent_sha256, confirm=confirm_redraft,
        )
        if not any(item["workflow_run_id"] == decision.rejected_run_id
                   and item["chapter_number"] == decision.chapter_number
                   and item["root_run_id"] == decision.root_run_id for item in parent["chapter_runs"]):
            raise RuntimeError("Redraft source absent from the terminal run")
        if decision.action == "replay_crashed_redraft_once" and not any(
            item.get("workflow_run_id") == decision.crashed_run_id
            and item.get("queue_status") == "dead_letter" and item.get("error") == decision.crash_error
            and item.get("latest_content_length") == 0 for item in parent["chapter_runs"]
        ):
            raise RuntimeError("Crash replay source absent from the terminal run")
        if decision.action == "recover_empty_completion_once" and not any(
            item.get("workflow_run_id") == decision.crashed_run_id
            and item.get("queue_status") == "dead_letter" and item.get("workflow_status") == "draft_failed"
            and item.get("latest_content_length") == 0 and item.get("root_run_id") == decision.root_run_id
            for item in parent["chapter_runs"]
        ):
            raise RuntimeError("Empty completion absent from the terminal run")
        prepare_redraft(orchestration, detail, decision)
    authorization = parent["production_authorization"]
    validate_isolated_production_authorization(
        authorization["authorization_id"], authorization["authorization_revision"],
        authorization["authorization_expires_at"],
    )
    policy = detail.workflow
    if (policy.production_mode != "authorized_auto"
            or policy.authorization_id != authorization["authorization_id"]
            or policy.authorization_revision != authorization["authorization_revision"]
            or policy.authorization_expires_at.isoformat() != authorization["authorization_expires_at"]):
        raise RuntimeError("Recovery production authorization changed")
    sources = tuple(parent[key] for key in (
        "source_project_revision", "source_story_bible_revision", "source_novel_plan_revision",
    ))
    accepted = [accepted_record(detail, step, manuscripts, story_state, sources)
                for step in detail.steps if step.status == "accepted"]
    if (len(accepted) != detail.accepted_chapters
            or [record["sequence_no"] for record in accepted] != list(range(1, len(accepted)+1))
            or detail.current_sequence_no != len(accepted)+1):
        raise RuntimeError("Recovery accepted chapter cursor is inconsistent")
    # A formerly accepted chapter may only have been replaced by a proven
    # same-prose reassessment, not by an unrelated rewrite or manual acceptance.
    ledger = _attempt_ledger(parent, detail, run_storage, novels=getattr(orchestration, "novel_service", None))
    by_run = {record["workflow_run_id"]: record for record in ledger}
    actual = {record["sequence_no"]: record for record in accepted}
    for old in parent["accepted_chapters"]:
        new = actual.get(old["sequence_no"])
        if new is None or new["manuscript_chapter_id"] != old["manuscript_chapter_id"]:
            raise RuntimeError("Recovery lost a parent accepted chapter")
        before = manuscripts.get_revision(detail.novel_id, old["manuscript_chapter_id"], old["accepted_revision"])
        after = manuscripts.get_revision(detail.novel_id, new["manuscript_chapter_id"], new["accepted_revision"])
        if before.content != after.content or before.candidate_facts != after.candidate_facts:
            raise RuntimeError("Recovery changed a previously accepted body or facts")
        if old["accepted_revision"] != new["accepted_revision"]:
            old_run = by_run.get(before.source_workflow_run_id, {})
            new_run = by_run.get(after.source_workflow_run_id, {})
            revision = old["accepted_revision"]
            for event in detail.events:
                payload = event.payload
                if (event.event_type == "state_rebind_applied"
                        and event.chapter_sequence_no == old["sequence_no"]
                        and payload.get("source_step", {}).get("accepted_revision") == revision
                        and payload.get("source_content_sha256") == before.content_hash):
                    revision = payload.get("accepted_revision")
            if (not old_run or new_run.get("root_run_id") != old_run.get("root_run_id")
                    or new_run.get("workflow_type") != "state_reassessment"
                    or revision != new["accepted_revision"]):
                raise RuntimeError("Recovery lacks the same-root applied state rebind audit")
    with run_storage._connect() as conn:
        current = conn.execute(
            "SELECT revision, idempotency_key FROM novel_orchestrations WHERE orchestration_id=?",
            (detail.orchestration_id,),
        ).fetchone()
    if current is None or current["revision"] != expected_revision or current["idempotency_key"] != parent["idempotency_key"]:
        raise RuntimeError("Recovery orchestration revision or idempotency key changed")
    checkpoint = copy.deepcopy(parent)
    if redraft_digest:
        checkpoint["pending_redraft"] = {"decision_sha256": redraft_digest}
    checkpoint.update({
        "run_binding": copy.deepcopy(current_binding),
        "run_binding_sha256": hashlib.sha256(json.dumps(
            current_binding, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        ).encode()).hexdigest(),
        "result": None, "finished_at": None, "terminal_error": None,
        "checkpoint_status": "running", "accepted_chapters": accepted, "chapter_runs": ledger,
        "orchestration_terminal": None,
        "state_recovery": {
            "parent_path": str(source_path), "parent_sha256": parent_sha256,
            "parent_terminal": {key: copy.deepcopy(parent.get(key)) for key in (
                "result", "finished_at", "terminal_error", "checkpoint_status", "orchestration_terminal",
            )},
            "parent_accepted_chapters": copy.deepcopy(parent["accepted_chapters"]),
            "parent_chapter_runs": copy.deepcopy(parent["chapter_runs"]),
            "previous_recovery": copy.deepcopy(parent.get("state_recovery")),
            "runner_sources_before": old_sources, "runner_sources_after": new_sources,
            "expected_orchestration_revision": expected_revision, "model_calls": 0,
        },
    })
    checkpoint["events"].append({
        "stage": "terminal_state_recovery_prepared", "at": datetime.now(timezone.utc).isoformat(),
        "parent_sha256": parent_sha256, "orchestration_revision": expected_revision,
        "accepted_chapters": len(accepted), "model_calls": 0,
    })
    validate_recorded_acceptances(checkpoint, detail, manuscripts, story_state)
    # Recheck the immutable parent immediately before create-only publication.
    load_edition_terminal_recovery_source(
        root, source_path, expected_sha256=parent_sha256, output=output, confirm=confirm,
    )
    save_edition_evidence(output, checkpoint, create_only=True)
    return checkpoint
