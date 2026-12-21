"""Replay the machine assessment for the exact versions in a frozen Edition."""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

from app.book_edition.schemas import BookEdition
from app.book_review.schemas import BookReview
from app.book_review.service import BookReviewService
from app.chapter_length import character_count
from app.release_engineering.service import ReleaseValidationError
from app.workflows.book_passages import PASSAGES, BookPassages
from app.workflows.committee import ReviewCommitteeReport
from app.workflows.length_edit import result_digest
from app.workflows.quality_evidence import MINIMUM_DIMENSION, MINIMUM_OVERALL, QUALITY_DIMENSIONS
from app.workflows.rejected_review import checkpoint_rejection
from app.workflows.schemas import ChapterWorkflowRequest, ChapterWorkflowResult


def _load_workflow(conn, run_id, unique_keys):
    row = conn.execute(
        """SELECT run_id, parent_run_id, root_run_id, novel_id, user_id, workflow_type,
                  quality_gate_passed, execution_status, workflow_status, latest_content,
                  request_json, result_json FROM workflow_runs WHERE run_id = ?""", (run_id,),
    ).fetchone()
    if row is None:
        raise ValueError("Missing checkpoint parent or retained revision.")
    return {**dict(row), "request": json.loads(row["request_json"], object_pairs_hook=unique_keys),
            "result": json.loads(row["result_json"] or "null", object_pairs_hook=unique_keys)}


def _replay_book_edit(conn, run, model, unique_keys):
    """Reassemble a scoped edit against the versions available at edit time."""
    from app.workflows.grounding import ChapterWorkflowGroundingService

    request = ChapterWorkflowRequest.model_validate(run["request"])
    raw = run["result"]
    meta = raw["metadata"]
    number = meta["chapter_number"]
    if (run["workflow_type"] != "chapter_production" or run["parent_run_id"]
            or run["root_run_id"] != run["run_id"] or request.model != model
            or request.user_id != run["user_id"] or request.novel_id != run["novel_id"]
            or request.chapter_plan_id != meta["chapter_plan_id"]
            or request.chapter_plan_revision != meta["chapter_plan_revision"]
            or meta["book_revision_source_validated"] is not True
            or type(number) is not int or number < 1
            or any(request.metadata[k] != meta[k] for k in (
                PASSAGES, "generation_target", "source_content_hash", "source_accepted_revision",
                "source_manuscript_chapter_id", "book_revision_branch_id", "book_revision_task_id",
                "book_revision_finding_ids", "book_revision_parent_sha256",
            ))):
        raise ValueError("Book edit has a different source, request or task.")

    def historical_text(n, digest):
        # A later Edition may also have replaced either adjacent chapter.
        rows = conn.execute(
            """SELECT v.content, w.result_json FROM workflow_chapter_versions v
               JOIN workflow_runs w ON w.run_id = v.run_id
               WHERE v.content_hash=? AND v.content=w.latest_content AND w.novel_id=? AND w.user_id=?
               AND w.execution_status='succeeded' AND w.workflow_status='completed'
               AND w.quality_gate_passed=1 AND w.run_id != ?""",
            (digest, run["novel_id"], run["user_id"], run["run_id"]),
        )
        for content, result in rows:
            recorded = json.loads(result, object_pairs_hook=unique_keys)
            if (recorded["metadata"]["chapter_number"] == n and recorded["final_content"] == content
                    and hashlib.sha256(content.encode()).hexdigest() == digest):
                return content
        raise ValueError("Missing original text or historical chapter context for book edit.")

    def retained(run_id):
        sibling = _load_workflow(conn, run_id, unique_keys)
        if sibling["user_id"] != request.user_id or any(
                (s["provider"], s["model"]) != ("deepseek", model)
                for s in sibling["result"]["workflow_steps"]):
            raise ValueError("Unexpected retained book edit origin.")
        return sibling

    original = historical_text(number, meta["source_content_hash"])
    audit, = [s["metadata"]["book_edit_audit"] for s in raw["workflow_steps"]
              if "book_edit_audit" in s.get("metadata", {})]
    start = max(1, number - ChapterWorkflowGroundingService.ADJACENT_PREVIOUS_LIMIT)
    prior = tuple((n, historical_text(n, audit["prior_sha256"][str(n)])) for n in range(start, number))
    if "chapter_boundary_contract" in meta:
        request.metadata["chapter_boundary_contract"] = meta["chapter_boundary_contract"]
    BookPassages.bind(request, original, meta["target_word_count"], prior, get_run=retained).replay(run)


def _verify_deterministic_cross_chapter_cleanup(
    step: dict, previous: dict, chapter_number: int, frozen_chapters: dict[int, str],
) -> None:
    """Replay the one providerless rewrite step emitted by the workflow."""
    from app.workflows.chapter_workflow import ChapterWorkflow

    metadata = step.get("metadata")
    repetition = metadata.get("cross_chapter_repetition") if isinstance(metadata, dict) else None
    if (step.get("stage") != "rewrite" or step.get("agent") != "deterministic_cross_chapter_cleanup"
            or step.get("provider") != "" or step.get("model") != "" or step.get("success") is not True
            or step.get("finish_reason") is not None
            or not isinstance(metadata, dict)
            or set(metadata) != {
                "rewrite_mode", "source_rewrite_mode", "removed_cross_chapter_occurrences",
                "removed_cross_chapter_non_whitespace_characters", "cross_chapter_repetition",
            }
            or metadata.get("rewrite_mode") != "deterministic_cross_chapter_cleanup"
            or metadata.get("source_rewrite_mode") != "full_revision"
            or type(metadata.get("removed_cross_chapter_occurrences")) is not int
            or metadata["removed_cross_chapter_occurrences"] != 1
            or type(metadata.get("removed_cross_chapter_non_whitespace_characters")) is not int
            or not isinstance(repetition, dict)
            or set(repetition) != {"chapter_number", "character_count", "content_start", "excerpt"}
            or type(repetition.get("chapter_number")) is not int
            or not 1 <= repetition["chapter_number"] < chapter_number
            or type(repetition.get("character_count")) is not int
            or repetition["character_count"] < ChapterWorkflow._cross_chapter_repeat_min_chars
            or type(repetition.get("content_start")) is not int or repetition["content_start"] < 0
            or not isinstance(repetition.get("excerpt"), str)):
        raise RuntimeError("Unexpected deterministic cross-chapter cleanup evidence.")

    if (previous.get("stage") != "rewrite" or previous.get("agent") != "rewrite"
            or previous.get("provider") == "" or previous.get("model") == ""
            or previous.get("success") is not True or previous.get("finish_reason") != "stop"
            or previous.get("metadata", {}).get("llm_called") is not True
            or previous.get("metadata", {}).get("rewrite_mode") != "full_revision"
            or type(step.get("round_index")) is not int
            or step["round_index"] != previous.get("round_index")
            or type(step.get("attempt_index")) is not int
            or step["attempt_index"] != previous.get("attempt_index")
            or not isinstance(previous.get("content"), str)
            or not isinstance(step.get("content"), str)):
        raise RuntimeError("Deterministic cleanup is not bound to a completed model rewrite.")

    source = ChapterWorkflow._strip_leading_meta_output(previous["content"])
    normalized = re.sub(r"\s+", "", source)
    start = repetition["content_start"]
    size = repetition["character_count"]
    raw_positions = [index for index, character in enumerate(source) if not character.isspace()]
    if start + size > len(normalized) or start + size > len(raw_positions):
        raise RuntimeError("Deterministic cleanup range is outside the rewritten text.")
    repeated_text = normalized[start:start + size]
    excerpt = repeated_text[:160]
    if repetition["excerpt"] != excerpt:
        raise RuntimeError("Deterministic cleanup excerpt differs from the rewritten text.")
    source_content = frozen_chapters.get(repetition["chapter_number"])
    if (not isinstance(source_content, str)
            or repeated_text not in re.sub(r"\s+", "", source_content)):
        raise RuntimeError("Deterministic cleanup excerpt is absent from the frozen prior chapter.")

    raw_start = raw_positions[start]
    raw_end = raw_positions[start + size - 1] + 1
    before = source[:raw_start].rstrip()
    after = source[raw_end:].lstrip()
    separator = "\n\n" if before and after else ""
    cleaned = before + separator + after
    removed = max(0, character_count(source) - character_count(cleaned))
    if (not removed or step["content"] != cleaned
            or metadata["removed_cross_chapter_non_whitespace_characters"] != removed):
        raise RuntimeError("Deterministic cleanup does not replay against the rewritten text.")


def verify_steps(
    run: dict, model: str, *, conn=None, frozen_chapters: dict[int, str] | None = None, unique_keys=None,
) -> str:
    result = run["result"]
    steps = result["workflow_steps"]
    if not steps or not any(s["stage"] == "review" and s["success"] is True for s in steps):
        raise RuntimeError("Missing final review evidence.")
    for index, step in enumerate(steps):
        if (step["provider"], step["model"]) == ("deepseek", model):
            continue
        if (step["stage"], step["provider"], step["model"]) != ("draft", "workflow_checkpoint", "stored-content"):
            if (step.get("stage") == "rewrite"
                    and step.get("agent") == "deterministic_cross_chapter_cleanup"
                    and step.get("provider") == "" and step.get("model") == ""):
                chapter_number = result.get("metadata", {}).get("chapter_number")
                if (type(chapter_number) is not int or chapter_number < 1 or index == 0
                        or not isinstance(frozen_chapters, dict)):
                    raise RuntimeError("Missing chapter binding for deterministic cleanup.")
                _verify_deterministic_cross_chapter_cleanup(
                    step, steps[index - 1], chapter_number, frozen_chapters,
                )
                continue
            raise RuntimeError("Unexpected text generation or review provider.")
    if PASSAGES in result.get("metadata", {}) or any(
            s.get("metadata", {}).get("rewrite_mode") == PASSAGES for s in steps):
        if conn is None or unique_keys is None:
            raise RuntimeError("Missing book edit workflow snapshot.")
        _replay_book_edit(conn, run, model, unique_keys)
        return "rewrite"
    if not any(s["stage"] == "draft" and s["success"] is True for s in steps):
        raise RuntimeError("Missing source draft or checkpoint.")
    return "draft"


def _verify_final_review(source, raw, result, chapter, unique_keys, source_stage) -> None:
    """Replay the primary scorecard actually selected by the workflow against frozen prose."""
    from app.workflows.chapter_workflow import ChapterWorkflow

    steps = raw["workflow_steps"]
    # A truncated retry may follow a complete scorecard whose optional facts
    # were salvaged. Only the selected response has a final evidence audit.
    audited = [(i, step) for i, step in enumerate(steps) if step["stage"] == "review"
               and "review_evidence_audit" in step.get("metadata", {})]
    if not audited or len(audited) != len(result.review_history):
        raise ValueError("Missing or inconsistent final review audit.")
    index, step = audited[-1]
    metadata = step["metadata"]
    body = chapter.content
    reply = result.review_raw
    if (step["success"] is not True or not reply or step["content"] != reply
            or step.get("finish_reason") == "length" or metadata.get("review_output_truncated")
            or result.review_raw_history[-1:] != [reply]
            or result.quality_score_history[-1:] != [result.quality_scores]
            or not any(s["stage"] == source_stage and s["success"] is True and s["content"].strip()
                       for s in steps[:index])
            or any(s["stage"] in ("draft", "rewrite") for s in steps[index + 1:])
            or metadata["review_evidence_audit"] != ChapterWorkflow._review_evidence_audit(
                result.review_report, body)):
        raise ValueError("Final review evidence does not match the frozen chapter.")
    salvage = metadata.get("review_optional_payload_salvage_used") is True
    if any(s["stage"] == "review" and not (
            salvage and (s.get("finish_reason") == "length" or s["success"] is False or not s["content"].strip())
    ) for s in steps[index + 1:]):
        raise ValueError("A later primary review is not accounted for.")
    if salvage:
        original, dropped = ChapterWorkflow._parse_review_salvaging_candidate_facts(
            reply, live=True, chapter_number=chapter.chapter_number,
        )
        if not dropped:
            raise ValueError("No optional payload required salvage.")
    else:
        original = ChapterWorkflow._parse_review(reply, live=True, chapter_number=chapter.chapter_number)
    if original.issues and metadata.get("unverified_chapter_boundary_issues_removed"):
        request = ChapterWorkflowRequest.model_validate(json.loads(source["request_json"], object_pairs_hook=unique_keys))
        original, _ = ChapterWorkflow._filter_unverified_boundary_issues(request, body, original)
    # The live workflow treats minor-only suggestions on approved text as advisory.
    if (not original.approved or original.scores_inferred or original.scores != result.quality_scores
            or any(issue.severity != "minor" for issue in original.issues)):
        raise ValueError("The original primary review does not support this approval or scorecard.")


def _verify_checkpoint(conn, source, result, unique_keys):
    """Use the database lineage, including retries after an interrupted review."""
    def load(run_id):
        return _load_workflow(conn, run_id, unique_keys)

    request = ChapterWorkflowRequest.model_validate(json.loads(source["request_json"], object_pairs_hook=unique_keys))
    parent_id = source["parent_run_id"]
    if (not parent_id or request.metadata.get("resumed_from_run_id") != parent_id
            or result.metadata.get("resumed_from_run_id") != parent_id
            or request.user_id != source["user_id"] or request.novel_id != source["novel_id"]
            or request.metadata.get("production_authorization") != result.metadata.get("production_authorization")):
        raise ValueError("Unbound chapter checkpoint.")
    parent = load(parent_id)
    if (source["root_run_id"] != parent["root_run_id"] or parent["latest_content"] != result.draft
            or request.chapter_plan_id != result.metadata.get("chapter_plan_id")
            or request.chapter_plan_revision != result.metadata.get("chapter_plan_revision")
            or not any(s.stage == "draft" and s.provider == "workflow_checkpoint"
                       and s.content == result.draft and s.metadata.get("source_run_id") == parent_id
                       for s in result.workflow_steps)):
        raise ValueError("Retained draft differs from its checkpoint.")
    rejection = checkpoint_rejection(parent, request, load)
    if rejection and rejection.unchanged(result.final_content):
        raise ValueError("Rejected manuscript passed without revision.")


def _load_accepted_candidate_facts(novel_conn, novel_id, chapter, result, unique_keys):
    """Bind a chapter's frozen facts to the exact accepted manuscript revision."""
    row = novel_conn.execute(
        """SELECT c.novel_id, c.chapter_number, r.content, r.content_hash,
                  r.source_workflow_run_id, r.source_workflow_version_id,
                  r.candidate_facts_json
             FROM manuscript_chapters c
             JOIN manuscript_revisions r
               ON r.manuscript_chapter_id = c.manuscript_chapter_id
              AND r.novel_id = c.novel_id
            WHERE c.manuscript_chapter_id = ? AND r.revision = ?""",
        (chapter.manuscript_chapter_id, chapter.manuscript_revision),
    ).fetchone()
    if (row is None or row["novel_id"] != novel_id
            or row["chapter_number"] != chapter.chapter_number
            or row["content"] != chapter.content or row["content_hash"] != chapter.content_hash
            or row["source_workflow_run_id"] != chapter.source_workflow_run_id
            or row["source_workflow_version_id"] != chapter.source_workflow_version_id):
        raise ValueError("Frozen chapter differs from its accepted Manuscript revision.")
    accepted_facts = json.loads(row["candidate_facts_json"], object_pairs_hook=unique_keys)
    review = result.review_report
    if review is None:
        raise ValueError("Accepted Manuscript has no final review facts.")
    reviewed_facts = [fact.model_dump(mode="json") for fact in review.candidate_facts]
    if (json.dumps(accepted_facts, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
            != json.dumps(reviewed_facts, ensure_ascii=False, sort_keys=True,
                           separators=(",", ":"), allow_nan=False)):
        raise ValueError("Accepted facts differ from the frozen Workflow review.")
    if any(not fact.get("evidence") or fact["evidence"] not in chapter.content
           for fact in accepted_facts):
        raise ValueError("An accepted fact has no exact evidence in the frozen chapter.")
    return accepted_facts


def _only_filtered_unsupported_evidence_conflicts(result, chapter) -> bool:
    """Allow only diagnostics for exact-evidence facts excluded before acceptance."""
    conflicts = result.consistency_conflicts
    if not conflicts:
        return True
    if result.review_report is None or not result.review_raw:
        return False
    try:
        from app.workflows.chapter_workflow import ChapterWorkflow
        from app.consistency.service import ConsistencyEngine

        source_review, dropped = ChapterWorkflow._parse_review_salvaging_candidate_facts(
            result.review_raw, live=True, chapter_number=chapter.chapter_number,
        )
    except (AttributeError, TypeError, ValueError):
        return False
    if dropped:
        return False
    active_fact_ids = {fact.fact_id for fact in result.review_report.candidate_facts}
    raw_by_id: dict[str, list] = {}
    for fact in source_review.candidate_facts:
        if fact.fact_id:
            raw_by_id.setdefault(fact.fact_id, []).append(fact)
    for conflict in conflicts:
        if (conflict.conflict_type != "unsupported_evidence" or conflict.blocking
                or conflict.status != "confirmed" or conflict.candidate_fact_id in active_fact_ids):
            return False
        matches = raw_by_id.get(conflict.candidate_fact_id, [])
        if len(matches) != 1:
            return False
        fact = matches[0]
        if (not fact.evidence or fact.evidence != conflict.generated
                or conflict.expected != "A verbatim excerpt from the supplied content"
                or ConsistencyEngine._normalize(fact.evidence)
                in ConsistencyEngine._normalize(chapter.content)
                or not any(source.source_type == "generated_text"
                           and source.source_id == conflict.candidate_fact_id
                           and source.excerpt == fact.evidence
                           for source in conflict.evidence)):
            return False
    return True


def _chapter_scores(conn, novel_conn, chapter, item, run, unique_keys, target, frozen_chapters):
    # A revision may replace any original workflow. Resolve both identifiers
    # from the verified Edition, never from the initial production attempts.
    row = conn.execute(
        """SELECT w.run_id, w.novel_id, w.user_id, w.execution_status, w.workflow_status,
                  w.parent_run_id, w.root_run_id, w.request_json, w.workflow_type,
                  w.quality_gate_passed, w.result_json, w.latest_content, v.content, v.content_hash
             FROM workflow_runs w JOIN workflow_chapter_versions v ON v.run_id = w.run_id
            WHERE w.run_id = ? AND v.version_id = ?""",
        (chapter.source_workflow_run_id, chapter.source_workflow_version_id),
    ).fetchmany(2)
    if len(row) != 1:
        raise ValueError("Missing or ambiguous workflow version.")
    source = row[0]
    if (source["novel_id"] != run["novel_id"] or source["user_id"] != run["user_id"]
            or source["execution_status"] != "succeeded" or source["workflow_status"] != "completed"
            or source["quality_gate_passed"] != 1 or source["latest_content"] != chapter.content
            or source["content"] != chapter.content or source["content_hash"] != chapter.content_hash):
        raise ValueError("Workflow or version differs from the frozen manuscript.")
    raw = json.loads(source["result_json"], object_pairs_hook=unique_keys)
    result = ChapterWorkflowResult.model_validate(raw)
    _load_accepted_candidate_facts(novel_conn, run["novel_id"], chapter, result, unique_keys)
    workflow = {**dict(source), "result": raw}
    if PASSAGES in result.metadata:
        workflow["request"] = json.loads(source["request_json"], object_pairs_hook=unique_keys)
        meta = result.metadata
        if ("revision_origin" not in run or meta["chapter_number"] != chapter.chapter_number
                or meta["target_word_count"] != target
                or meta["source_manuscript_chapter_id"] != chapter.manuscript_chapter_id
                or meta["source_accepted_revision"] >= chapter.manuscript_revision
                or meta["book_revision_task_id"] != item["revision_task_id"]
                or meta["book_revision_branch_id"] != item["revision_branch_id"]):
            raise ValueError("Book edit differs from its accepted chapter.")
    source_stage = verify_steps(
        workflow, run["workflow"]["effective_model"], conn=conn, frozen_chapters=frozen_chapters,
        unique_keys=unique_keys,
    )
    if source["workflow_type"] == "chapter_production" and (
            result.metadata.get("resumed_from_run_id")
            or any(step.provider == "workflow_checkpoint" for step in result.workflow_steps)):
        _verify_checkpoint(conn, source, result, unique_keys)
    review = result.review_report
    if (result.status != "completed" or raw["quality_gate_passed"] is not True
            or result.final_content != chapter.content or result.quality_gate_reasons
            or result.unresolved_issue_ids
            or not _only_filtered_unsupported_evidence_conflicts(result, chapter)
            or result.metadata.get("chapter_plan_id") != chapter.chapter_plan_id
            or type(result.metadata.get("chapter_plan_revision")) is not int
            or result.metadata["chapter_plan_revision"] != chapter.chapter_plan_revision
            or not review or raw["review_report"]["approved"] is not True
            or review.scores_inferred or review.issues or result.quality_scores != review.scores
            or result.review_history[-1:] != [review]):
        raise ValueError("Chapter approval or plan binding is incomplete.")
    _verify_final_review(source, raw, result, chapter, unique_keys, source_stage)
    panel = ReviewCommitteeReport.model_validate(result.committee_report)
    scores = result.committee_report["quality_vector"]
    if (panel.decision != "pass" or panel.findings or panel.critic_failures or panel.hard_gate_failures
            or panel.quality_regressions or result.committee_history[-1:] != [result.committee_report]
            or any(type(scores[key]) not in (int, float)
                   or scores[key] < (MINIMUM_OVERALL if key == "overall" else MINIMUM_DIMENSION)
                   for key in QUALITY_DIMENSIONS)):
        raise ValueError("Committee decision, history or minimum scores failed.")
    if ("revision_origin" in run or "committee" in item or "result_sha256" in item) and (
            item.get("committee") != scores or item.get("result_sha256") != result_digest(raw)):
        raise ValueError("Accepted revision differs from its committee evidence.")
    return panel.quality_vector.model_dump()


def _verify_auto_acceptances(conn, book, run, vectors, unique_keys):
    """Replay the original automatic Edition against the same workflow snapshot."""
    from app.orchestrator.projections import accepted_projection_blockers
    from app.orchestrator.storage import NovelOrchestrationStorage
    from scripts.r8_edition_resume import require_authorized_auto_acceptance

    row = NovelOrchestrationStorage._row(conn, run["novel_id"], run["orchestration_id"])
    detail = NovelOrchestrationStorage._detail_from_conn(conn, row)
    auth = run["production_authorization"]
    issued = datetime.fromisoformat(auth["issued_at"])
    expires = datetime.fromisoformat(auth["authorization_expires_at"])
    count = len(vectors)
    if (row["idempotency_key"] != run["idempotency_key"] or detail.user_id != run["user_id"]
            or detail.status != "completed" or detail.revision != run["orchestration_terminal"]["revision"]
            or detail.total_chapters != count or detail.accepted_chapters != count
            or len(detail.steps) != count or auth["scope"]["production_mode"] != "authorized_auto"
            or auth["scope"]["idempotency_key"] != run["idempotency_key"]
            or auth["scope"]["blueprint_evidence_sha256"] != run["blueprint_source"]["evidence_sha256"]
            or detail.workflow.auto_accept_minimum_overall_score < MINIMUM_OVERALL
            or detail.workflow.auto_accept_minimum_dimension_score < MINIMUM_DIMENSION
            or not detail.workflow.auto_accept_require_no_critic_failures
            or not detail.workflow.auto_accept_require_no_story_state_overdue):
        raise ValueError("Automatic production differs from the frozen orchestration.")
    events = [event for event in detail.events if event.event_type == "chapter_auto_accepted"]
    if len(events) != count or any(not issued <= datetime.fromisoformat(event.created_at) < expires for event in events):
        raise ValueError("Missing, duplicate or out-of-scope automatic acceptance.")
    # Storage normally decodes JSON permissively. Ambiguous audit fields must
    # not pass offline verification just because the last occurrence matches.
    for raw, in conn.execute(
        "SELECT payload_json FROM novel_orchestration_events "
        "WHERE orchestration_id=? AND event_type='chapter_auto_accepted'", (run["orchestration_id"],),
    ):
        json.loads(raw, object_pairs_hook=unique_keys)
    for step, chapter, item, scores in zip(detail.steps, book.chapters, run["accepted_chapters"], vectors, strict=True):
        payload = require_authorized_auto_acceptance(
            detail, sequence_no=step.sequence_no, candidate_revision=chapter.manuscript_revision,
            workflow_run_id=chapter.source_workflow_run_id, authorization_id=auth["authorization_id"],
            authorization_revision=auth["authorization_revision"], authorization_expires_at=expires.isoformat(),
        )
        if (step.chapter_number != chapter.chapter_number or step.sequence_no != item["sequence_no"]
                or step.manuscript_chapter_id != chapter.manuscript_chapter_id
                or step.chapter_plan_id != chapter.chapter_plan_id or step.chapter_plan_revision != chapter.chapter_plan_revision
                or step.arc_id != chapter.arc_id or step.arc_revision != chapter.arc_revision
                or payload["chapter_plan_id"] != step.chapter_plan_id or payload["chapter_plan_revision"] != step.chapter_plan_revision
                or payload["story_arc_id"] != step.arc_id or payload["story_arc_revision"] != step.arc_revision
                or payload["quality_vector"] != scores or payload["quality_overall"] != scores["overall"]
                or item["authorization_id"] != auth["authorization_id"]
                or item["authorization_revision"] != auth["authorization_revision"]
                or item["authorization_accepted_revision"] != chapter.manuscript_revision
                or item["candidate_revision"] != chapter.manuscript_revision
                or accepted_projection_blockers(item["story_state_projection_status"], item["fact_projection_status"])):
            raise ValueError(f"Automatic acceptance differs from chapter {chapter.chapter_number}.")
    return count


def _automatic_attempts(conn, run, unique_keys) -> dict:
    """Count queued workflows and reviewed rounds separately, using the original orchestration."""
    from app.workflows.attempts import balance_stop

    attempts = {item["sequence_no"]: 0 for item in run["accepted_chapters"]}
    latest = {}
    seen = set()
    failures = rounds = stopped = redrafts = 0
    rows = conn.execute(
        """SELECT chapter_sequence_no, payload_json FROM novel_orchestration_events
           WHERE orchestration_id=? AND event_type IN ('chapter_workflow_queued', 'chapter_workflow_retried')
           ORDER BY sequence_no""", (run["orchestration_id"],),
    )
    for sequence, payload in rows:
        event = json.loads(payload, object_pairs_hook=unique_keys)
        workflow_id = event["workflow_run_id"]
        redrafts += int("reviewed_redraft" in event)
        if workflow_id in seen or sequence not in attempts:
            raise ValueError("Unexpected or repeated orchestration workflow.")
        seen.add(workflow_id)
        latest[sequence] = workflow_id
        row = conn.execute(
            "SELECT result_json, error FROM workflow_runs WHERE run_id=? AND novel_id=? AND user_id=?",
            (workflow_id, run["novel_id"], run["user_id"]),
        ).fetchone()
        if not row:
            raise ValueError("Missing workflow attempt for the frozen book.")
        result = json.loads(row[0] or "null", object_pairs_hook=unique_keys) or {}
        metadata = result.get("metadata") or {}
        if balance_stop(metadata.get("termination_reason"), metadata.get("error") or row[1]):
            stopped += 1
        else:
            attempts[sequence] += 1
        for panel in result.get("committee_history", []):
            rounds += 1
            failures += int(bool(panel["hard_gate_failures"]))
    if (not attempts or not all(attempts.values()) or not rounds
            or any(latest.get(c["sequence_no"]) != c["workflow_run_id"] for c in run["accepted_chapters"])):
        raise ValueError("Incomplete automatic workflow history.")
    retries = sum(n > 1 for n in attempts.values())
    return {
        "workflows": sum(attempts.values()), "balance_stops": stopped, "reviewed_redrafts": redrafts,
        "retried_chapters": retries, "chapter_retry_rate": round(retries / len(attempts), 6),
        "committee_rounds": rounds, "hard_gate_failed_rounds": failures,
        "hard_gate_failure_rate": round(failures / rounds, 6),
    }


def verify_revision_link(child: dict, parent: dict, root: Path) -> None:
    """A reader-facing revision may cite an automatic original only through its actual approvals."""
    from types import SimpleNamespace
    from scripts.r8_revised_edition import _digest, decisions, validate_continuity

    if (child["revision_origin"]["edition"] != parent["edition"]
            or child["edition"]["edition_number"] <= parent["edition"]["edition_number"]
            or child["edition"]["edition_id"] == parent["edition"]["edition_id"]
            or child["edition"]["snapshot_token"] == parent["edition"]["snapshot_token"]
            or any(child[k] != parent[k] for k in (
                "novel_id", "user_id", "idempotency_key", "orchestration_id", "production_authorization",
                "blueprint_source", "run_binding", "brief", "workflow", "orchestration_terminal",
            ))):
        raise ValueError("Revision belongs to a different original book or authorization.")
    saved = child["revision_decisions"]
    records = decisions(root, [record["slug"] for record in saved], parent)
    checks = child["revision_continuity"]
    if (list(records.values()) != saved or child["approved_candidates_sha256"] != _digest(saved)
            or set(checks) != {str(n) for n in records}):
        raise ValueError("Revision decisions or continuity checks changed.")
    for n, (old, new) in enumerate(zip(parent["accepted_chapters"], child["accepted_chapters"], strict=True), 1):
        if n not in records:
            if any(old[k] != new[k] for k in (
                "manuscript_chapter_id", "accepted_revision", "workflow_run_id", "content_sha256",
            )):
                raise ValueError("Undeclared change to an accepted chapter.")
            continue
        decision, accepted = records[n]["decision"], records[n]["accepted"]
        check = checks[str(n)]
        if (accepted["manuscript_id"] != new["manuscript_chapter_id"]
                or accepted["revision"] != new["accepted_revision"]
                or accepted["decision_sha256"] != new["decision_sha256"]
                or decision["workflow_run_id"] != new["workflow_run_id"]
                or decision["candidate_sha256"] != new["content_sha256"]
                or decision["result_sha256"] != new["result_sha256"]
                or decision["task_id"] != new["revision_task_id"]
                or decision["branch_id"] != new["revision_branch_id"]
                or check["novel_id"] != child["novel_id"] or check["branch_id"] != decision["branch_id"]):
            raise ValueError("Accepted chapter differs from its approved replacement.")
        validate_continuity(SimpleNamespace(**check), child["edition"]["snapshot_token"], n,
                            len(child["accepted_chapters"]))


def _frozen_review(book, run, vectors, average) -> dict:
    """Verify the embedded Book Review, including its original Story State horizon."""
    try:
        review = BookReview.model_validate(book.review, strict=True)
    except ValueError as exc:
        raise ReleaseValidationError("Missing or invalid frozen Book Review.") from exc
    summary, state = review.summary, review.story_state
    count = book.chapter_count
    # No-change projections do not advance the delta snapshot. The obligation
    # report still needs to cover the final chapter, even for a quiet ending.
    snapshot_lag = any(
        item["chapter_number"] > state.through_chapter and item["story_state_projection_status"] != "no_change"
        for item in run["accepted_chapters"]
    )
    if (review.status != "pass" or review.snapshot_token != book.snapshot_token or review.novel_id != book.novel_id
            or review.project_revision != book.project_revision or review.story_bible_revision != book.story_bible_revision
            or review.novel_plan_revision != book.novel_plan_revision or review.novel_plan_is_stale
            or any(f.blocking for f in review.findings) or summary.stale_plan_count
            or summary.planned_chapters != count or summary.accepted_chapters != count
            or not summary.accepted_sequence_contiguous or summary.missing_acceptance_chapters
            or summary.accepted_word_count != run["book_review"]["accepted_word_count"]
            or summary.quality_vector != average or summary.quality_evaluated_chapters != count
            or summary.review_required_chapters or summary.quality_missing_chapters
            or summary.duplicate_chapter_pairs or len(review.chapters) != count
            or summary.story_state_due_count or summary.story_state_overdue_count
            or state.status != "available" or state.through_chapter > count or snapshot_lag or state.as_of_chapter != count
            or state.due_count or state.overdue_count or state.issues):
        raise ReleaseValidationError("Frozen Book Review or Story State differs from the completed book.")
    for item, chapter, scores in zip(review.chapters, book.chapters, vectors, strict=True):
        if (item.chapter_number != chapter.chapter_number or item.chapter_plan_id != chapter.chapter_plan_id
                or item.chapter_plan_revision != chapter.chapter_plan_revision or item.plan_is_stale
                or item.arc_id != chapter.arc_id or item.manuscript_chapter_id != chapter.manuscript_chapter_id
                or not item.accepted or item.accepted_revision != chapter.manuscript_revision
                or item.actual_word_count != character_count(chapter.content) or item.quality_vector != scores
                or item.workflow_status != "completed" or item.committee_decision != "pass"
                or item.review_required or item.critic_failures or item.committee_findings_count):
            raise ReleaseValidationError(f"Frozen Book Review differs from chapter {chapter.chapter_number}.")
    target = run["brief"]["target_word_count"]
    return {
        "target_word_count": target, "word_count_delta": summary.accepted_word_count - target,
        "story_state": state.model_dump(exclude={"issues"}),
    }


def _planning_coverage(blueprint):
    if "planning_review" not in blueprint:
        return None
    coverage = blueprint["planning_review"]["input_payload"]["coverage_report"]
    requirements = coverage["requirements"]
    total = len(requirements)
    covered = sum(item["status"] == "covered" for item in requirements)
    if (type(coverage.get("covered_count")) is not int or coverage["covered_count"] != covered or covered != total
            or coverage["conflict_count"] or coverage["unresolved_count"]):
        raise ReleaseValidationError("Frozen planning coverage differs from the requirement records.")
    return {"requirements": total, "covered": covered,
            "coverage_rate": round(covered / total, 6) if total else None}


def verify_machine_review(path: Path, book: BookEdition, run: dict, unique_keys, *, blueprint, novel_path) -> dict:
    """Read one database snapshot, without running migrations or initializing providers."""
    number = 0
    vectors = []
    automatic = 0
    attempts = None
    try:
        novel_uri = Path(novel_path).resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn, \
                closing(sqlite3.connect(novel_uri, uri=True)) as novel_conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA query_only=ON")
            conn.execute("BEGIN")
            novel_conn.row_factory = sqlite3.Row
            novel_conn.execute("PRAGMA query_only=ON")
            novel_conn.execute("BEGIN")
            frozen_chapters = {item.chapter_number: item.content for item in book.chapters}
            for chapter, item in zip(book.chapters, run["accepted_chapters"], strict=True):
                number = chapter.chapter_number
                target = book.review["chapters"][number-1]["target_word_count"]
                vectors.append(_chapter_scores(
                    conn, novel_conn, chapter, item, run, unique_keys, target, frozen_chapters,
                ))
            # A revised book has separate replacement workflows. The original
            # orchestration cannot attest to those later acceptance decisions.
            if ("revision_origin" not in run and "book_revision" not in run and (
                    str(run.get("idempotency_key", "")).startswith("r8-auto-")
                    or run["workflow"].get("production_mode") == "authorized_auto"
                    or "production_authorization" in run)):
                number = 0
                automatic = _verify_auto_acceptances(conn, book, run, vectors, unique_keys)
                attempts = _automatic_attempts(conn, run, unique_keys)
    except (sqlite3.Error, ValueError, TypeError, LookupError, AttributeError,
            RuntimeError, OverflowError, OSError) as exc:
        if not number:
            raise ReleaseValidationError("Cannot verify frozen workflow and automatic acceptance history.") from exc
        raise ReleaseValidationError(
            f"Cannot verify frozen chapter {number} workflow and machine review."
        ) from exc
    if not vectors:
        raise ReleaseValidationError("Missing chapter machine reviews.")
    average = {key: round(sum(v[key] for v in vectors) / len(vectors), 4) for key in QUALITY_DIMENSIONS}
    report = run["book_review"]
    duplicates = BookReviewService._duplicate_pairs({c.chapter_number: c.content for c in book.chapters})
    if (report.get("quality_vector") != average or report.get("duplicate_chapter_pairs") != duplicates
            or duplicates):
        raise ReleaseValidationError("Machine review scores or repeated paragraphs differ from the frozen book.")
    frozen = _frozen_review(book, run, vectors, average)
    from app.release_engineering.edition_story_state import verify_story_state

    closure = verify_story_state(novel_path, book, run, blueprint, unique_keys)
    pair_count = len(vectors) * (len(vectors) - 1) // 2
    return {
        **frozen,
        "planning_coverage": _planning_coverage(blueprint),
        "narrative_closure": closure,
        "automatic_attempts": attempts,
        "verified_chapters": len(vectors), "quality_vector": average,
        "chapter_scores": [
            {"chapter_number": chapter.chapter_number, "quality_vector": vector}
            for chapter, vector in zip(book.chapters, vectors, strict=True)
        ],
        "verified_auto_acceptances": automatic,
        "minimum_chapter_overall": min(v["overall"] for v in vectors),
        "minimum_chapter_dimension": min(v[k] for v in vectors for k in QUALITY_DIMENSIONS if k != "overall"),
        "duplicate_chapter_pairs": duplicates, "compared_chapter_pairs": pair_count,
        "duplicate_chapter_pair_rate": round(len(duplicates) / pair_count, 6) if pair_count else None,
    }
