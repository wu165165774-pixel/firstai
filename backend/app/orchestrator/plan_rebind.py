"""Bind reviewed Chapter Plan revisions without authorizing any generation."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from app.novels.storage import NovelEntityReferenceError, NovelProjectNotFoundError
from app.workflows.attempts import (
    job_ledger_sql, lineage_attempts, nonretryable_workflow_blocker, verify_attempt_lineage,
)
from app.workflows.continuity_sources import references
from app.workflows.length_edit import result_digest
from .storage import NovelOrchestrationConflictError, _json_dump, _utc_now


EVENT = "chapter_plans_rebound"
HEAD = "chapter_plan_history_sha256"


def _require(condition, message):
    if not condition:
        raise NovelOrchestrationConflictError(message)


def _snapshot(novels, detail, step, revision):
    try:
        plan = novels.get_chapter_plan_revision(detail.novel_id, step.chapter_plan_id, revision).snapshot
    except NovelProjectNotFoundError as exc:
        raise NovelOrchestrationConflictError("Chapter Plan history is missing.") from exc
    _require(
        (plan.novel_id, plan.chapter_plan_id, plan.revision, plan.chapter_number,
         plan.arc_id, plan.source_story_arc_revision) ==
        (detail.novel_id, step.chapter_plan_id, revision, step.chapter_number, step.arc_id, step.arc_revision),
        "Historical chapter or arc coordinates changed.",
    )
    return plan


def _attempt_digest(row):
    # Exclude operational timestamps. Include old requests, failed reviews,
    # original prose and real queue claims, even if no prose was produced.
    return result_digest({key: row[key] for key in (
        "run_id", "parent_run_id", "root_run_id", "novel_id", "user_id", "workflow_type",
        "request_json", "result_json", "latest_content", "quality_gate_passed", "job_attempts",
        "execution_status", "workflow_status", "error", "queue_status", "job_error",
    )})


def _rows(conn, detail):
    jobs, attempts = job_ledger_sql(conn)
    return conn.execute(f"""
        SELECT r.*, {attempts} AS job_attempts, j.queue_status, j.last_error AS job_error
        FROM workflow_runs r LEFT JOIN {jobs} j ON r.run_id=j.run_id
        WHERE r.novel_id=? AND r.user_id=?
          AND json_extract(r.request_json, '$.metadata.orchestration_id')=?
    """, (detail.novel_id, detail.user_id, detail.orchestration_id)).fetchall()


def verify_plan_history(detail, novels, rows):
    """Return the *exact* historical (step, revision) allowed for each sealed run."""
    events = [event for event in detail.events if event.event_type == EVENT]
    if not events and HEAD not in getattr(detail, "metadata", {}):
        return {}
    _require(events and novels is not None, "Missing Chapter Plan revision evidence.")
    steps = {step.sequence_no: step for step in detail.steps}
    by_id = {row["run_id"]: row for row in rows}
    prior, current, head = {}, {}, None
    revision = 0
    for event in events:
        receipt = event.payload
        _require(receipt["previous_sha256"] == head and receipt["novel_id"] == detail.novel_id
                 and revision < receipt["expected_revision"] < detail.revision
                 and receipt["authorized_for_generation"] is False
                 and receipt["orchestration_id"] == detail.orchestration_id
                 and receipt["owner"] == detail.user_id and receipt["changes"]
                 and receipt["cursor"] == event.chapter_sequence_no,
                 "Chapter Plan revision audit changed.")
        revision = receipt["expected_revision"]
        seen = set()
        for change in receipt["changes"]:
            sequence = change["sequence_no"]
            step = steps.get(sequence)
            before, after = change["from_revision"], change["to_revision"]
            _require(step and step.chapter_plan_id == change["chapter_plan_id"]
                     and step.chapter_number == change["chapter_number"] and sequence not in seen
                     and sequence >= receipt["cursor"] and after == before + 1
                     and current.get(sequence, before) == before, "Chapter Plan revision chain is incomplete.")
            seen.add(sequence)
            for rev, key in ((before, "from_sha256"), (after, "to_sha256")):
                snap = _snapshot(novels, detail, step, rev)
                _require(result_digest(snap.model_dump(mode="json")) == change[key],
                         "Chapter Plan snapshot changed.")
            current[sequence] = after
            for run_id, digest in change["attempts"].items():
                row = by_id.get(run_id)
                _require(row is not None and run_id not in prior and _attempt_digest(row) == digest,
                         "Superseded workflow evidence changed.")
                request = json.loads(row["request_json"])
                _require(request["metadata"]["orchestration_id"] == detail.orchestration_id
                         and request["metadata"]["orchestration_sequence_no"] == sequence
                         and request["chapter_plan_id"] == step.chapter_plan_id
                         and request["chapter_plan_revision"] == before,
                         "Superseded workflow plan changed.")
                prior[run_id] = (sequence, before)
        head = result_digest(receipt)
    _require(head == detail.metadata.get(HEAD) and all(
        steps[seq].chapter_plan_revision == revision for seq, revision in current.items()
    ), "Chapter Plan revision head changed.")
    for row in rows:
        request = json.loads(row["request_json"])
        metadata = request.get("metadata") or {}
        sequence = metadata.get("orchestration_sequence_no")
        if metadata.get("orchestration_id") == detail.orchestration_id and sequence in current:
            _require(request["chapter_plan_id"] == steps[sequence].chapter_plan_id and
                     (sequence, request["chapter_plan_revision"]) ==
                     prior.get(row["run_id"], (sequence, current[sequence])),
                     "Workflow is outside the approved plan history.")
    return prior


def verify_bound_history(service, conn, detail):
    if HEAD not in detail.metadata and not any(event.event_type == EVENT for event in detail.events):
        return {}
    try:
        return verify_plan_history(detail, service.novel_service, _rows(conn, detail))
    except (KeyError, TypeError, ValueError) as exc:
        raise NovelOrchestrationConflictError("Invalid chapter plan revision audit.") from exc


def active_authorization(detail):
    policy = detail.workflow
    return bool(policy.production_mode == "authorized_auto" and policy.authorization_expires_at
                and policy.authorization_expires_at > datetime.now(timezone.utc))


def retry_rebound_plan(service, detail, step, run):
    """Begin an empty draft in the old lineage, charged against the old policy."""
    _require(active_authorization(detail), "Plan change requires an active authorization.")
    service.assert_accepted_projections(detail)
    review = service._previous_arc_review(detail, step, crossing_only=True)
    _require(not review or review["status"] != "not_ready", "Previous Story Arc is not ready.")
    _require(not run["quality_gate_passed"] and not nonretryable_workflow_blocker(
        (run.get("result") or {}).get("metadata") or {}), "Explicit review resolution required.")
    remaining = service._remaining_job_attempts(detail, step)
    _require(remaining > 0, f"chapter_attempt_limit_reached: chapter={step.chapter_number}")
    assessment = service.assess_recovery(detail.novel_id, detail.orchestration_id,
                                         expected_revision=detail.revision, user_id=detail.user_id)
    _require(assessment.retry_allowed and assessment.evidence.get("replanned_draft"),
             "Replanning does not resolve outstanding review or authorization requirements.")
    request = service._workflow_request(detail, step)
    key = f"orchestrator:{detail.orchestration_id}:step:{step.sequence_no}:attempt:{step.workflow_attempt + 1}"

    def bind(conn, run_id):
        history = verify_bound_history(service, conn, detail)
        _require(history.get(step.workflow_run_id) == (step.sequence_no, run["request"]["chapter_plan_revision"]),
                 "Unrecognized historical plan attempt.")
        spent = lineage_attempts(conn, service._chapter_run_ids(detail, step), pending_key=key)
        _require(not spent.active and spent.charged + remaining <= detail.queue.max_chapter_attempts,
                 "Concurrent change to chapter attempts.")
        service.storage.attach_workflow(
            detail.novel_id, detail.orchestration_id, expected_revision=detail.revision,
            workflow_run_id=run_id, workflow_attempt=step.workflow_attempt + 1, retry=True,
            previous_arc_review=review, transaction=conn,
        )

    run_id, _ = service.workflow_queue.enqueue(
        request, replan_from_run_id=step.workflow_run_id, bind_in_transaction=bind,
        idempotency_key=key, priority=detail.queue.priority, max_attempts=remaining,
        retry_base_seconds=detail.queue.retry_base_seconds, timeout_seconds=service._effective_timeout_seconds(detail),
    )
    updated = service.get(detail.novel_id, detail.orchestration_id)
    _require(service._current_step(updated).workflow_run_id == run_id, "Replanned job binding changed.")
    return updated


def _build(service, conn, detail, reason):
    policy = detail.workflow
    cursor = detail.current_sequence_no
    _require(detail.status == "failed" and cursor == detail.accepted_chapters + 1
             and (detail.metadata.get("state_rebind") or {}).get("status") != "prepared",
             "Only a stopped orchestration with an intact accepted prefix can be rebound.")
    _require(active_authorization(detail),
             "A current automatic production authorization is required.")
    service.assert_accepted_projections(detail)
    novels = service.novel_service
    rows = _rows(conn, detail)
    prior = verify_plan_history(detail, novels, rows)
    verify_attempt_lineage(rows)
    grouped = {step.sequence_no: {} for step in detail.steps}
    for row in rows:
        request = json.loads(row["request_json"])
        sequence = request["metadata"]["orchestration_sequence_no"]
        grouped[sequence][row["run_id"]] = (row, request)
    counts = lineage_attempts(conn, {row["run_id"] for row in rows})
    _require(not counts.active, "Plan changes require a quiescent workflow ledger.")
    changes = []
    for step in detail.steps:
        sequence = step.sequence_no
        chapter = grouped[sequence]
        bound = service._chapter_run_ids(detail, step)
        _require(bound <= chapter.keys(), "Bound workflow is missing or belongs to another chapter.")
        roots = {chapter[run_id][0]["root_run_id"] for run_id in bound}
        for run_id, (row, request) in chapter.items():
            _require(row["root_run_id"] in roots and row["root_run_id"] in chapter
                     and chapter[row["root_run_id"]][0]["workflow_type"] == "chapter_production"
                     and row["workflow_type"] in {"chapter_production", "state_reassessment"}
                     and request["chapter_plan_id"] == step.chapter_plan_id
                     and (sequence, request["chapter_plan_revision"]) ==
                     prior.get(run_id, (sequence, step.chapter_plan_revision)),
                     "Workflow does not belong to the bound Chapter Plan lineage.")
        old = _snapshot(novels, detail, step, step.chapter_plan_revision)
        new = novels.get_chapter_plan(detail.novel_id, step.chapter_plan_id)
        _require(not new.is_stale and new == _snapshot(novels, detail, step, new.revision),
                 "Current plan is stale or differs from the recorded snapshot.")
        if sequence < cursor:
            _require(step.status == "accepted" and step.accepted_revision and old == new,
                     "Cannot rebind an accepted chapter.")
            continue
        _require(not step.accepted_revision and not step.candidate_revision
                 and step.status == ("failed" if sequence == cursor else "pending"),
                 "Only failed or unstarted chapters can be rebound.")
        if old == new:
            continue
        _require(new.revision == old.revision + 1 and new.target_word_count == old.target_word_count
                 and old.source_project_revision == new.source_project_revision
                 and old.source_story_bible_revision == new.source_story_bible_revision
                 and old.source_novel_plan_revision == new.source_novel_plan_revision
                 and all(old.metadata.get(k) == new.metadata.get(k) for k in (
                     "blueprint_story_stage", "blueprint_narrative_rhythm")),
                 "Rebind requires adjacent revisions under identical upstream plans and word budget.")
        _require("novelforge_blueprint_full_book_acceptance" not in new.metadata,
                 "A revised Chapter Plan cannot claim original Blueprint acceptance.")
        _require(references(old.continuity_dependencies, old.chapter_number).keys()
                 <= references(new.continuity_dependencies, new.chapter_number).keys(),
                 "Revised plan omits previously bound continuity sources.")
        # Grounding reconciles Story State using another write transaction.
        # It belongs at enqueue, never inside this read-only novel guard.
        novels.validate_planning_entity_references(detail.novel_id, "chapter_plan", new)
        attempts = {}
        for run_id, (row, _) in chapter.items():
            if run_id not in prior:
                _require(not row["quality_gate_passed"], "Previous attempt is not a rejected draft.")
                attempts[run_id] = _attempt_digest(row)
        spent = lineage_attempts(conn, bound).charged
        changes.append(dict(
            sequence_no=sequence, chapter_number=new.chapter_number, chapter_plan_id=new.chapter_plan_id,
            from_revision=old.revision, to_revision=new.revision, title=new.title,
            from_sha256=result_digest(old.model_dump(mode="json")), to_sha256=result_digest(new.model_dump(mode="json")),
            attempts=attempts, charged_attempts=spent,
            remaining_attempts=max(0, detail.queue.max_chapter_attempts - spent),
        ))
    _require(changes, "No newer Chapter Plan revision to bind.")
    return dict(
        novel_id=detail.novel_id, orchestration_id=detail.orchestration_id, owner=detail.user_id,
        expected_revision=detail.revision, cursor=cursor, reason=reason, changes=changes,
        previous_sha256=detail.metadata.get(HEAD), authorized_for_generation=False,
        workflow_sha256=result_digest(policy.model_dump(mode="json")),
        queue_sha256=result_digest(detail.queue.model_dump(mode="json")),
    )


def rebind_chapter_plans(service, novel_id, orchestration_id, payload):
    """Preview or acknowledge plans already revised through the Novel domain.

    Hold the novel database against concurrent writes. Only the workflow DB
    is written, so the event, steps and orchestration revision commit together.
    """
    novels = service.novel_service.storage
    store = service.storage
    _require(Path(store.db_path).resolve() == Path(service.workflow_queue.db_path).resolve()
             and Path(novels.db_path).resolve() != Path(store.db_path).resolve(),
             "Expected separate Novel and shared Workflow/Orchestration stores.")
    with store.state_rebind_transaction(novel_id, orchestration_id,
                                        expected_revision=payload.expected_revision) as (conn, detail):
        service._assert_owner(detail, payload.user_id)
        with novels._connect() as guard:
            guard.execute("BEGIN IMMEDIATE")
            try:
                receipt = _build(service, conn, detail, payload.reason)
            except (KeyError, TypeError, ValueError, NovelEntityReferenceError) as exc:
                raise NovelOrchestrationConflictError("Cannot verify plan binding evidence.") from exc
            digest = result_digest(receipt)
            if payload.action == "preview":
                return {"applied": False, "sha256": digest, "receipt": receipt}
            _require(payload.action == "apply" and payload.preview_sha256 == digest,
                     "Plan rebind preview changed.")
            now = _utc_now()
            for item in receipt["changes"]:
                changed = conn.execute(
                    """UPDATE novel_orchestration_steps SET chapter_plan_revision=?, chapter_title=?, updated_at=?
                       WHERE orchestration_id=? AND sequence_no=? AND chapter_plan_revision=?
                       AND accepted_revision IS NULL AND candidate_revision IS NULL""",
                    (item["to_revision"], item["title"], now, orchestration_id, item["sequence_no"],
                     item["from_revision"]),
                )
                _require(changed.rowcount == 1, "Plan revision compare-and-swap failed.")
            conn.execute(
                """UPDATE novel_orchestrations SET metadata_json=?, revision=revision+1, updated_at=?
                   WHERE orchestration_id=?""",
                (_json_dump({**detail.metadata, HEAD: digest}), now, orchestration_id),
            )
            store._insert_event(conn, orchestration_id, EVENT, chapter_sequence_no=detail.current_sequence_no,
                                payload=receipt)
            # Commit while the separate novel guard still protects both snapshots.
            conn.commit()
            return {"applied": True, "sha256": digest, "receipt": receipt, "revision": detail.revision + 1}
