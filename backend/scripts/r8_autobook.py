"""One isolated, pre-authorized Brief -> reviewed Blueprint -> Edition run."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from scripts.audit_blueprint_plan_deepseek import CURRENT_FINDING_SCHEMA_VERSION, chapter_check_fields
from scripts.r8_blueprint_evidence import (
    _is_deepseek_model, _load_sealed_edition_evidence, edition_evidence_lock,
    load_blueprint_evidence, load_edition_resume_evidence, save_edition_evidence,
    validate_current_brief_against_frozen_source, validate_isolated_workspace,
)
from scripts.r8_edition_resume import validate_isolated_production_authorization
from scripts.r8_fixed_brief_policy import BOOK_PROFILES, FALLBACK_CHAPTER_WORD_COUNT
from scripts import r8_chapter_plan_repair as repair


def digest(value) -> str:
    if not isinstance(value, bytes):
        value = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(value).hexdigest()


def _unique_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise RuntimeError("Ambiguous JSON with duplicate fields.")
    return result


def sealed(path: Path) -> dict:
    return _unseal(path.read_bytes(), path.name)


def _unseal(raw: bytes, label: str) -> dict:
    data = json.loads(raw, object_pairs_hook=_unique_fields)
    if not isinstance(data, dict) or data.pop("checkpoint_sha256", None) != digest(data):
        raise RuntimeError(f"Invalid checkpoint seal: {label}")
    return data


def require_resolved_outline(
    coverage: dict | None, *, brief: dict, story_bible: dict, novel_plan: dict, review_input: bool = False,
) -> None:
    """Check every requirement against its frozen source and the cited candidate fields."""
    from app.blueprints.compiler import FullBookBlueprintCompiler
    from app.blueprints.service import BlueprintRunService as Blueprints
    from app.planner.constraints import opening_audience_issue
    from app.story_bible_generation.grounding_review import (
        StoryBibleGroundingReviewService as Grounding, delegated_author_layer_requirements,
    )

    if not isinstance(coverage, dict) or not isinstance(coverage.get("requirements"), list):
        raise RuntimeError("Missing requirement coverage for the automatic outline.")
    rows = coverage["requirements"]
    if any(not isinstance(row, dict) for row in rows):
        raise RuntimeError("Malformed requirement coverage.")
    pending = [
        f"{row.get('requirement_id')} ({row.get('status')})" for row in rows if row.get("status") != "covered"
    ]
    # The versioned review projection omits all_resolved. Never infer it in storage.
    counts = {"covered_count": len(rows), "unresolved_count": 0, "conflict_count": 0}
    if (pending or coverage.get("all_resolved", review_input) is not True
            or any(type(coverage.get(k)) is not int or coverage[k] != n for k, n in counts.items())):
        raise RuntimeError(
            "Automatic planning requires resolved author requirements before Arc generation: "
            + (", ".join(pending[:20]) or "inconsistent coverage report")
        )
    expected = [("constraint", text) for text in brief.get("constraints", [])]
    expected.extend(("additional_requirement", text) for text in brief.get("additional_requirements", []))
    if len(rows) != len(expected):
        raise RuntimeError("Requirement coverage count differs from the frozen Brief.")
    if issue := opening_audience_issue(brief, story_bible, novel_plan):
        raise RuntimeError(issue)
    sources = {"story_bible": story_bible, "novel_plan": novel_plan}
    delegated = {item["requirement_id"] for item in delegated_author_layer_requirements(brief)}
    for number, (row, (source, text)) in enumerate(zip(rows, expected), 1):
        identifier = f"REQ-{number:03d}"
        if (row.get("requirement_id"), row.get("source"), row.get("requirement")) != (identifier, source, text):
            raise RuntimeError(f"Requirement coverage differs from the frozen Brief at {identifier}.")
        paths, excerpts = row.get("evidence_paths"), row.get("evidence_excerpts")
        method = row.get("validation_method")
        progression_required = FullBookBlueprintCompiler.is_per_chapter_progression_requirement(text)
        if (method not in (
                "exact_text", "intent_phrase", "deepseek_grounded",
                "chapter_progression_contract",
            )
                or not isinstance(paths, list) or not paths or not isinstance(excerpts, list)
                or len(paths) != len(excerpts) or any(not isinstance(p, str) for p in paths)
                or len(set(paths)) != len(paths)):
            raise RuntimeError(f"Missing or ambiguous coverage evidence for {identifier}.")
        if method == "chapter_progression_contract":
            if not progression_required:
                raise RuntimeError(f"Unexpected chapter progression evidence for {identifier}.")
            _check_chapter_progression_coverage(
                paths, excerpts, brief=brief, novel_plan=novel_plan,
                identifier=identifier,
            )
            continue
        if progression_required:
            raise RuntimeError(f"Missing chapter progression evidence for {identifier}.")
        if method == "deepseek_grounded" and (identifier not in delegated or len(paths) != 1):
            raise RuntimeError(f"Unexpected delegated coverage for {identifier}.")
        # v5 parsed prefixes only. Reproduce that projection for a frozen
        # historical review, never for a new plan or a pre-review resume.
        legacy_intent = review_input and coverage.get("validator_version") == "intent_polarity_v5"
        intent, subject = Blueprints._requirement_semantics(text, parse_inline=not legacy_intent)
        if row.get("intent", intent) != intent or row.get("subject", subject) != subject:
            raise RuntimeError(f"Incorrect coverage intent for {identifier}.")
        for path, excerpt in zip(paths, excerpts):
            try:
                if method == "deepseek_grounded":
                    value = Grounding._resolve_path(story_bible, path)
                else:
                    value = Grounding._resolve_path(sources, path, root="outline")
                    # Intent coverage normalizes whitespace before taking its excerpt.
                    if isinstance(value, str):
                        value = " ".join(value.split())
            except ValueError as exc:
                raise RuntimeError(f"Invalid coverage evidence path for {identifier}.") from exc
            if not isinstance(value, str) or not isinstance(excerpt, str) or not excerpt.strip() or excerpt not in value:
                raise RuntimeError(f"Unmatched coverage evidence for {identifier}.")
            if method != "deepseek_grounded":
                # Recreate the excerpt at a match, including late matches in long fields.
                if coverage.get("validator_version") == "intent_polarity_v3":
                    # v3 always took the first 240 characters. Require the subject in that window.
                    if len(subject) < 2 or excerpt != value[:240] or subject not in Blueprints._semantic_text(excerpt):
                        raise RuntimeError(f"Misattributed coverage evidence for {identifier}.")
                    continue
                compact = Blueprints._semantic_text(value)
                if len(subject) < 2 or not any(
                    Blueprints._coverage_excerpt(value, match.start()) == excerpt
                    for match in re.finditer(re.escape(subject), compact)
                ):
                    raise RuntimeError(f"Misattributed coverage evidence for {identifier}.")


def _check_review_coverage(payload: dict) -> None:
    require_resolved_outline(
        payload["coverage_report"], brief=payload["book_brief"], review_input=True,
        story_bible=payload.get("story_bible_candidate", {}), novel_plan=payload.get("novel_plan_candidate", {}),
    )


def _check_chapter_progression_coverage(
    paths: list[str],
    excerpts: list[str],
    *,
    brief: dict,
    novel_plan: dict,
    identifier: str,
) -> None:
    """Independently replay one text-bound state transition for every chapter."""
    from app.blueprints.service import BlueprintRunService as Blueprints

    chapter_count = brief.get("estimated_chapter_count")
    beats = novel_plan.get("main_plot") if isinstance(novel_plan, dict) else None
    if type(chapter_count) is not int or chapter_count < 1 or not isinstance(beats, list):
        raise RuntimeError(f"Invalid chapter progression source for {identifier}.")

    seen_chapters: set[int] = set()
    seen_transitions: set[tuple[str, ...]] = set()
    seen_summaries: set[str] = set()
    for path, excerpt in zip(paths, excerpts, strict=True):
        match = re.fullmatch(
            r"novel_plan\.main_plot\[(\d+)\]\.metadata\.chapter_progression",
            path,
        )
        if match is None or not isinstance(excerpt, str) or not excerpt.strip():
            raise RuntimeError(f"Invalid chapter progression citation for {identifier}.")
        beat_index = int(match.group(1))
        if beat_index >= len(beats) or not isinstance(beats[beat_index], dict):
            raise RuntimeError(f"Invalid chapter progression citation for {identifier}.")
        beat = beats[beat_index]
        chapter_number = beat.get("target_chapter")
        metadata = beat.get("metadata")
        progression = metadata.get("chapter_progression") if isinstance(metadata, dict) else None
        if (
            type(chapter_number) is not int
            or not 1 <= chapter_number <= chapter_count
            or chapter_number in seen_chapters
            or not isinstance(progression, dict)
            or progression.get("kind") not in {"evidence", "relationship", "action"}
        ):
            raise RuntimeError(f"Invalid chapter progression source for {identifier}.")
        values = {
            key: progression.get(key)
            for key in ("subject", "before", "after", "cause")
        }
        if (
            not all(isinstance(value, str) and value.strip() for value in values.values())
            or Blueprints._semantic_text(values["before"])
            == Blueprints._semantic_text(values["after"])
        ):
            raise RuntimeError(f"Invalid chapter progression state change for {identifier}.")
        summary = " ".join(
            part.strip()
            for part in (beat.get("summary"), beat.get("purpose"))
            if isinstance(part, str) and part.strip()
        )
        summary_compact = Blueprints._semantic_text(summary)
        if not summary_compact or any(
            Blueprints._semantic_text(value) not in summary_compact
            for value in values.values()
        ):
            raise RuntimeError(f"Chapter progression is not text-bound for {identifier}.")
        transition = (
            str(progression["kind"]),
            *(Blueprints._semantic_text(values[key]) for key in ("subject", "before", "after", "cause")),
        )
        if transition in seen_transitions or summary_compact in seen_summaries:
            raise RuntimeError(f"Duplicate chapter progression evidence for {identifier}.")
        expected_excerpt = (
            f"第{chapter_number}章：{summary}；{progression['kind']} 状态变化："
            f"{values['subject']}，由「{values['before']}」变为「{values['after']}」；"
            f"原因：{values['cause']}"
        )
        if excerpt != expected_excerpt:
            raise RuntimeError(f"Unmatched chapter progression evidence for {identifier}.")
        seen_chapters.add(chapter_number)
        seen_transitions.add(transition)
        seen_summaries.add(summary_compact)

    if seen_chapters != set(range(1, chapter_count + 1)):
        raise RuntimeError(f"Incomplete chapter progression evidence for {identifier}.")


def _check_arc_memory(arc: dict, brief: dict) -> None:
    from app.planner.constraints import premature_memory_issue

    if issue := premature_memory_issue(arc, brief):
        raise RuntimeError(f"Arc memory conflict: {issue}")


def _check_review_outline(payload: dict) -> None:
    _check_review_coverage(payload)
    for arc in payload["arc_candidates"]:
        _check_arc_memory(arc.get("candidate"), payload["book_brief"])


def check_arc_failures(evidence: dict) -> None:
    """Count each failed attempt once, including across an interruption."""
    seen, counts, last = {}, {}, {}
    for batch in evidence["arc_batches"]:
        for row in batch.get("failed_candidates", []):
            arc = row["volume_number"], row["arc_number"]
            key = (*arc, row["candidate_revision"])
            error = row["error"]
            if key in seen:
                if seen[key] != error:
                    raise RuntimeError("Conflicting Arc failure history.")
                continue  # Batch results may include old heads outside the latest claim.
            seen[key] = error
            if error.startswith(("Not sent: missing preceding fresh Arc ", "Not sent: provider_insufficient_balance ")):
                continue
            counts[arc] = counts.get(arc, 0) + 1
            if last.get(arc) == error or counts[arc] >= 4:
                raise RuntimeError(
                    f"Repeated or exhausted Arc failure V{arc[0]}/A{arc[1]}. Original attempts preserved."
                )
            last[arc] = error


def prior_chapter_failures(evidence: dict) -> tuple[dict, dict]:
    counts, last = {}, {}
    timeout_recovery = any(
        isinstance(event, dict)
        and event.get("stage") == "chapter_timeout_recovery_authorized"
        for event in evidence.get("events", [])
    )
    for batch in evidence["chapter_batches"]:
        for failure in batch["failed_candidates"]:
            error = failure["error"]
            if error.startswith(("Chapter generation requires all preceding fresh candidates",
                                 "Not sent: provider_insufficient_balance ")):
                continue
            if timeout_recovery and error == "Request timed out.":
                continue
            number = failure["chapter_number"]
            fingerprint = digest(error.encode())
            counts[number] = counts.get(number, 0) + 1
            if last.get(number) == fingerprint or counts[number] >= 4:
                raise RuntimeError("Repeated or exhausted planning failure cannot be retried.")
            last[number] = fingerprint
    return counts, last


def _retryable_chapter_timeout_stop(plan: dict) -> bool:
    """Recognize only the known short DeepSeek client-timeout stop for one recovery."""
    error = plan.get("error")
    if (
        not isinstance(error, dict)
        or error.get("type") != "RuntimeError"
        or error.get("message") != (
            "Chapter generation stopped after a repeated or exhausted "
            "per-chapter failure; original candidates and errors were preserved."
        )
        or not plan.get("finished_at")
        or any(key in plan for key in (
            "full_book_acceptance", "planning_review", "review_started_at", "chapter_repair",
        ))
    ):
        return False
    if any(
        isinstance(event, dict)
        and event.get("stage") == "chapter_timeout_recovery_authorized"
        for event in plan.get("events", [])
    ):
        return False
    model = plan.get("model_configuration") or {}
    if (
        model.get("provider") != "deepseek"
        or not _is_deepseek_model(str(model.get("requested_model") or ""))
    ):
        return False
    try:
        from app.config.settings import get_settings

        if get_settings().deepseek_request_timeout_seconds < 60:
            return False
    except Exception:
        return False

    failures = [
        failure
        for batch in plan.get("chapter_batches", [])
        for failure in batch.get("failed_candidates", [])
        if not failure.get("error", "").startswith(
            "Chapter generation requires all preceding fresh candidates"
        )
    ]
    if not failures or any(failure.get("error") != "Request timed out." for failure in failures):
        return False
    stopped = [
        event
        for event in plan.get("events", [])
        if isinstance(event, dict)
        and event.get("stage") == "chapter_generation_stopped_repeated_failure"
    ]
    if len(stopped) != 1 or not isinstance(stopped[0].get("failures"), list):
        return False
    stopped_failures = stopped[0]["failures"]
    if not stopped_failures or any(
        not isinstance(row, dict)
        or row.get("error") != "Request timed out."
        or type(row.get("chapter_number")) is not int
        or type(row.get("attempt_count")) is not int
        or row["attempt_count"] < 2
        for row in stopped_failures
    ):
        return False
    return {row["chapter_number"] for row in stopped_failures} == {
        row["chapter_number"] for row in failures
    }


def _full_book_accepted(plan: dict) -> bool:
    accepted = plan.get("full_book_acceptance") or {}
    return bool(
        plan.get("finished_at")
        and not plan.get("error")
        and accepted.get("status") == "accepted"
        and accepted.get("authoritative_persisted") is True
        and accepted.get("full_book_acceptance_complete") is True
        and (plan.get("validation") or {}).get("acceptance_allowed") is True
    )


def _retryable_provider_balance_stop(plan: dict) -> bool:
    """Recognize one pre-review stop caused only by an explicit DeepSeek HTTP 402."""
    error = plan.get("error")
    if (
        not isinstance(error, dict)
        or error.get("type") != "RuntimeError"
        or error.get("message") not in {
            "Arc generation stopped: provider_insufficient_balance (HTTP 402)",
            "Chapter generation stopped: provider_insufficient_balance (HTTP 402)",
        }
        or not plan.get("finished_at")
        or any(key in plan for key in (
            "full_book_acceptance", "planning_review", "review_started_at", "chapter_repair",
        ))
        or any(
            isinstance(event, dict)
            and (
                event.get("stage") == "provider_balance_recovery_authorized"
                or event.get("provider_insufficient_balance") is True
            )
            for event in plan.get("events", [])
        )
    ):
        return False
    model = plan.get("model_configuration") or {}
    if model.get("provider") != "deepseek" or not _is_deepseek_model(
        str(model.get("requested_model") or "")
    ):
        return False

    is_arc_stop = error["message"].startswith("Arc generation stopped:")
    batch_key = "arc_batches" if is_arc_stop else "chapter_batches"
    failure_key = "failed_candidates"
    stopped_batches = [
        batch for batch in plan.get(batch_key, [])
        if isinstance(batch, dict) and batch.get("provider_insufficient_balance") is True
    ]
    other_stops = [
        batch for key in ("arc_batches", "chapter_batches") if key != batch_key
        for batch in plan.get(key, [])
        if isinstance(batch, dict) and batch.get("provider_insufficient_balance") is True
    ]
    if len(stopped_batches) != 1 or other_stops or stopped_batches[0] is not plan[batch_key][-1]:
        return False
    failures = stopped_batches[0].get(failure_key)
    if not isinstance(failures, list) or not failures:
        return False
    balance_failures = [
        row for row in failures
        if isinstance(row, dict)
        and re.match(r"^(?:Error code: |HTTP )402\b", str(row.get("error", "")))
        and "insufficient_balance_error" in str(row.get("error", ""))
        and "Insufficient Balance" in str(row.get("error", ""))
    ]
    if len(balance_failures) != 1:
        return False
    return all(
        isinstance(row, dict)
        and (
            row in balance_failures
            or row.get("error") == "Not sent: provider_insufficient_balance earlier in this batch."
        )
        for row in failures
    )


def _verify_balance_history(plan: dict) -> None:
    """A paid retry may itself be interrupted. Replay the exact authorized stop."""
    events = plan.get("events", [])
    grants = [e for e in events if e.get("stage") == "provider_balance_recovery_authorized"]
    stops = [row for key in ("events", "arc_batches", "chapter_batches")
             for row in plan.get(key, []) if row.get("provider_insufficient_balance")]
    if not grants and not stops:
        return
    if len(grants) != 1 or len(stops) != 1:
        raise RuntimeError("Missing or repeated HTTP 402 recovery authorization.")
    grant = grants[0]
    archived = grant.get("original_checkpoint")
    if not isinstance(archived, str) or digest(archived.encode()) != grant.get("checkpoint_sha256"):
        raise RuntimeError("Missing or changed original HTTP 402 checkpoint.")
    parent = _unseal(archived.encode(), "original HTTP 402 checkpoint")
    if (not _retryable_provider_balance_stop(parent)
            or grant.get("automatic_retry") is not False
            or grant.get("prior_error") != parent["error"]["message"]
            or grant.get("preserved_failed_candidates") != stops[0].get("failed_candidates")
            or grant.get("batch_attempt") != stops[0].get("attempt")
            or any(parent.get(key) != plan.get(key) for key in (
                "autobook_contract_sha256", "profile", "blueprint_db_name", "model_configuration",
                "run_id", "novel_id", "user_id", "source_brief_sha256",
            ))
            or events[:events.index(grant)] != parent["events"]
            or any(plan[key][:len(parent[key])] != parent[key] for key in ("arc_batches", "chapter_batches"))):
        raise RuntimeError("HTTP 402 recovery does not match the original planning history.")


def _check_deepseek_balance() -> None:
    """Only the official endpoint has a known balance contract. Never send a gateway key to it."""
    import httpx
    from app.config.settings import get_settings

    settings = get_settings()
    if settings.deepseek_base_url.rstrip("/") not in ("https://api.deepseek.com", "https://api.deepseek.com/v1"):
        return
    try:
        response = httpx.get(
            "https://api.deepseek.com/user/balance",
            headers={"Authorization": "Bearer " + settings.deepseek_api_key},
            timeout=15, follow_redirects=False,
        )
        response.raise_for_status()
        payload = response.json(object_pairs_hook=_unique_fields)
    except (httpx.HTTPError, ValueError, RuntimeError) as exc:
        reason = f"HTTP {exc.response.status_code}" if isinstance(exc, httpx.HTTPStatusError) else type(exc).__name__
        raise RuntimeError(
            f"Could not verify DeepSeek balance ({reason}). Original checkpoint preserved."
        ) from None
    if not isinstance(payload, dict) or payload.get("is_available") is not True:
        raise RuntimeError("DeepSeek balance unavailable. Original checkpoint preserved.")


def load_interrupted_plan(
    path: Path,
    contract_digest: str,
    *,
    balance_recovery_parent_sha256: str | None = None,
    allow_coverage_validation_stop: bool = False,
) -> dict:
    raw = path.read_bytes()
    plan = _unseal(raw, path.name)
    retryable_timeout = _retryable_chapter_timeout_stop(plan)
    retryable_balance = _retryable_provider_balance_stop(plan)
    coverage_validation_stop = _is_coverage_validation_stop(plan)
    if balance_recovery_parent_sha256 is not None:
        if (not re.fullmatch(r"[0-9a-f]{64}", balance_recovery_parent_sha256)
                or digest(raw) != balance_recovery_parent_sha256
                or not retryable_balance):
            raise RuntimeError(
                "Explicit balance recovery requires the exact unchanged pre-review HTTP 402 checkpoint."
            )
    elif retryable_balance:
        raise RuntimeError(
            "HTTP 402 stops require explicit balance recovery with the checkpoint SHA-256."
        )
    if (plan.get("autobook_contract_sha256") != contract_digest
            or (any(key in plan for key in (
                    "finished_at", "error",
                )) and not (
                    retryable_timeout or retryable_balance
                    or (allow_coverage_validation_stop and coverage_validation_stop)
                ))
            or any(key in plan for key in (
                "full_book_acceptance", "planning_review", "review_started_at", "chapter_repair",
            ))
            or not all(plan.get(k) for k in ("run_id", "novel_id", "user_id", "source_brief_sha256"))):
        raise RuntimeError("Only an interrupted matching pre-review plan can be resumed.")
    if retryable_timeout:
        prior = plan["error"]["message"]
        plan.pop("finished_at", None)
        plan.pop("error", None)
        plan["events"].append({
            "at": datetime.now(timezone.utc).isoformat(),
            "stage": "chapter_timeout_recovery_authorized",
            "prior_error": prior,
            "failed_chapters": sorted({
                row["chapter_number"]
                for event in plan["events"]
                if event.get("stage") == "chapter_generation_stopped_repeated_failure"
                for row in event["failures"]
            }),
            "timeout_seconds": 600,
            "recovery_attempts": 1,
        })
    if retryable_balance and balance_recovery_parent_sha256 is not None:
        prior = plan["error"]["message"]
        stopped_batch = next(
            batch for key in ("arc_batches", "chapter_batches")
            for batch in plan[key]
            if batch.get("provider_insufficient_balance") is True
        )
        plan.pop("finished_at", None)
        plan.pop("error", None)
        plan["events"].append({
            "at": datetime.now(timezone.utc).isoformat(),
            "stage": "provider_balance_recovery_authorized",
            "prior_error": prior,
            "checkpoint_sha256": balance_recovery_parent_sha256,
            "original_checkpoint": raw.decode("utf-8"),
            "batch_attempt": stopped_batch.get("attempt"),
            "preserved_failed_candidates": stopped_batch.get("failed_candidates", []),
            "automatic_retry": False,
        })
    _verify_balance_history(plan)
    check_arc_failures(plan)
    prior_chapter_failures(plan)
    return plan


def _is_coverage_validation_stop(plan: dict) -> bool:
    error = plan.get("error")
    events = plan.get("events")
    last_plan_stage = next((
        event for event in reversed(events or [])
        if isinstance(event, dict) and event.get("stage") == "novel_plan"
    ), None) if isinstance(events, list) else None
    return bool(
        isinstance(error, dict)
        and error.get("type") == "RuntimeError"
        and isinstance(error.get("message"), str)
        and re.fullmatch(
            r"Missing or ambiguous coverage evidence for REQ-\d{3}\.",
            error["message"],
        )
        and isinstance(last_plan_stage, dict)
        and last_plan_stage.get("status") == "ready"
        and plan.get("accepted_chapters", 0) == 0
        and not plan.get("authoritative_persisted")
        and not plan.get("full_book_acceptance")
        and not plan.get("planning_review")
    )


def check_scope(scope: dict) -> None:
    if (not scope["planning_id"].strip() or not scope["edition_id"].strip()
            or scope["planning_id"].strip() == scope["edition_id"].strip()):
        raise RuntimeError("Separate planning and Edition authorizations are required.")
    for key in ("planning_id", "edition_id"):
        validate_isolated_production_authorization(scope[key], 1, scope["expires_at"])
    if not _is_deepseek_model(scope["model"]) or scope["model"] != os.environ.get("DEEPSEEK_MODEL"):
        raise RuntimeError("The authorized DeepSeek model and DEEPSEEK_MODEL must match.")


def review_prompt_hash(scope: dict) -> str:
    from scripts.audit_blueprint_plan_deepseek import planning_review_prompt
    if scope["policy"] not in {"all_chapters_grounded_v1", "all_chapters_grounded_v2", repair.POLICY}:
        raise RuntimeError("Unknown planning review policy.")
    return digest(planning_review_prompt(
        scope["profile"], require_chapter_checks=True,
        continuity_review=scope["policy"] != "all_chapters_grounded_v1",
        report_repair_scope=scope["policy"] == repair.POLICY,
        check_source_attribution=scope.get("check_source_attribution") is True,
        check_arc_alignment=scope.get("check_arc_alignment") is True,
        structured_findings=scope.get("structured_findings") is True,
        finding_schema_version=scope.get("finding_schema_version", 1),
    ).encode())


def accepted_review_prompt_hashes(scope: dict) -> set[str]:
    """Allow only the current prompt or the exact legacy fixed-profile prompt."""
    accepted = {review_prompt_hash(scope)}
    if scope.get("profile") in {"realism", "fantasy"}:
        from scripts.audit_blueprint_plan_deepseek import planning_review_prompt

        accepted.add(digest(planning_review_prompt(
            scope["profile"], require_chapter_checks=True,
            continuity_review=scope["policy"] != "all_chapters_grounded_v1",
            report_repair_scope=scope["policy"] == repair.POLICY,
            check_source_attribution=scope.get("check_source_attribution") is True,
            check_arc_alignment=scope.get("check_arc_alignment") is True,
            structured_findings=scope.get("structured_findings") is True,
            finding_schema_version=scope.get("finding_schema_version", 1),
            include_mystery_fixture_ruling=True,
        ).encode()))
    return accepted


def check_review_source(record: dict, scope: dict, evidence: dict) -> None:
    from scripts.audit_blueprint_plan_deepseek import indexed_review_message, review_prompt_version

    call, payload = record["model_call"], record["input_payload"]
    validation = evidence["validation"]
    saved_prompt_version = record.get("review_prompt_version")
    prompt_matches = (
        record["system_prompt_sha256"] == review_prompt_hash(scope)
        if saved_prompt_version == review_prompt_version(scope["profile"])
        else record["system_prompt_sha256"] in accepted_review_prompt_hashes(scope)
        if saved_prompt_version is None
        else False
    )
    _check_review_outline(payload)
    chapters = payload["chapter_candidates"]
    if (record["planning_id"] != scope["planning_id"]
            or record["input_sha256"] != digest(payload)
            or not prompt_matches
            or payload["run_id"] != evidence["run_id"] or payload["novel_id"] != evidence["novel_id"]
            or digest(payload["book_brief"]) != evidence["source_brief_sha256"]
            or payload["candidate_revision"] != validation["candidate_revision"]
            or payload["compilation_revision"] != validation["compilation_revision"]
            or any(payload["book_brief"].get(k) != v for k, v in scope["brief"].items()
                   if k != "expected_project_revision")
            or not chapters or len(chapters) != validation["expected_chapter_count"]
            or len(payload["arc_candidates"]) != validation["expected_arc_count"]
            or validation["acceptance_allowed"] is not True
            or validation["requires_unresolved_confirmation"] is not False):
        raise RuntimeError("Planning review is not bound to a complete, resolved candidate.")
    if (call["provider"] != "deepseek" or call["request_model"] != scope["model"]
            or call["model"] != scope["model"]
            or (scope.get("finding_schema_version") == 4 and (
                call.get("reasoning_effort") != "medium" or call.get("response_format") != "json_object"
                or call.get("max_tokens") != 32000))
            or (scope.get("finding_schema_version") in (5, 6) and (
                call.get("reasoning_effort") != "none" or call.get("response_format") != "json_object"
                or call.get("max_tokens") != 12000))
            or (scope.get("finding_schema_version") in range(7, CURRENT_FINDING_SCHEMA_VERSION + 1) and (
                call.get("reasoning_effort") != "none" or call.get("response_format") != "json_object"
                or call.get("max_tokens") != 32000))
            or (scope.get("finding_schema_version", 1) >= 3
                and call.get("user_prompt_sha256") != digest(indexed_review_message(
                    payload, finding_schema_version=scope["finding_schema_version"],
                ).encode()))
            or digest(call["raw_content"].encode()) != call["raw_content_sha256"]):
        raise RuntimeError("DeepSeek planning review provenance mismatch.")


def parse_planning_report(record: dict, version: int) -> tuple[dict | None, list[str]]:
    """Read the sealed response once. Only the in-memory view flattens chapter groups."""
    from scripts.audit_blueprint_plan_deepseek import _validate_review

    report = json.loads(record["model_call"]["raw_content"], object_pairs_hook=_unique_fields)
    if 11 <= version <= CURRENT_FINDING_SCHEMA_VERSION:
        chapters = record["input_payload"]["chapter_candidates"]
        numbers = [item["chapter_number"] for item in chapters]
        if (not numbers or any(type(n) is not int or n != i for i, n in enumerate(numbers, 1))):
            return None, ["Incomplete chapter sequence in review input."]
        keys = ["upstream", *map(str, numbers)]
        groups = report.get("findings") if isinstance(report, dict) else None
        if (not isinstance(groups, dict) or list(groups) != keys
                or any(not isinstance(group, list) for group in groups.values())
                or type(report.get("upstream_consistent")) is not bool
                or bool(groups["upstream"]) == report["upstream_consistent"]
                or not isinstance(report.get("unresolved_requirements"), list)
                or report.keys() - {"upstream_consistent", "findings", "unresolved_requirements",
                                    "summary", "overall_status", "arc_checks", "chapter_checks"}):
            return None, ["Invalid planning review groups or inconsistent upstream verdict."]
        findings = [finding for group in groups.values() for finding in group]
        if len({digest(finding) for finding in findings}) != len(findings):
            return None, ["Duplicate finding in grouped planning review."]
        for finding in findings:
            if (not isinstance(finding, dict) or not isinstance(finding.get("analysis"), str)
                    or not finding["analysis"].strip()
                    or not isinstance(finding.get("chapter_actions"), dict)
                    or finding["chapter_actions"].keys() - set(keys[1:])):
                return None, ["Invalid finding or chapter outside review input."]
            repair.action_chapters(finding)
        report = {**report, "findings": findings}
    return _validate_review(report)


def checked_review(record: dict, scope: dict, evidence: dict) -> dict:

    check_review_source(record, scope, evidence)
    call = record["model_call"]
    if call.get("finish_reason") == "length":
        raise RuntimeError("Planning review truncated. No automatic acceptance.")
    review, errors = parse_planning_report(record, scope.get("finding_schema_version", 1))
    if (errors or review is None or review.get("unresolved_requirements") != []
            or (scope["policy"] == repair.POLICY and (
                call.get("finish_reason") != "stop" or review.get("upstream_consistent") is not True
            ))
            or not isinstance(review.get("summary"), str) or not review["summary"].strip()):
        raise RuntimeError("Planning review requires a decision. No automatic acceptance.")
    if scope.get("finding_schema_version", 1) >= 9:
        # The raw response stays sealed. Only the parsed view has the legacy
        # chapter index used by the eligibility and branch checks.
        for finding in review["findings"]:
            finding["repair_chapters"] = repair.action_chapters(finding)
    return review


def arc_check_matches(arc: dict, check: object) -> bool:
    if not isinstance(check, dict) or "volume_number" not in arc or "arc_number" not in arc:
        return False
    path = f"arcs.v{arc['volume_number']}.a{arc['arc_number']}"
    state = arc.get("candidate", {}).get("closing_state")
    excerpt = check.get("closing_excerpt")
    return (
        arc.get("path") == path and isinstance(state, str) and bool(state.strip())
        and isinstance(excerpt, str) and excerpt in state
        and len(excerpt.strip()) >= min(8, len(state.strip()))
        and check.get("path") == path and isinstance(check.get("reason"), str)
        and bool(check["reason"].strip())
    )


def verify_arc_checks(payload: dict, review: dict) -> None:
    checks = review.get("arc_checks")
    arcs = payload["arc_candidates"]
    if not arcs or not isinstance(checks, list) or len(checks) != len(arcs):
        raise RuntimeError("Planning review must substantiate every Arc.")
    for arc, check in zip(arcs, checks):
        if not arc_check_matches(arc, check):
            path = f"arcs.v{arc['volume_number']}.a{arc['arc_number']}"
            raise RuntimeError(f"Planning review has no matching Arc evidence for {path}.")


class ChapterCitationMismatch(RuntimeError):
    """The only failed checks were verbatim chapter quotations."""


def _chapter_check_complete(number: int, item: dict, check: object) -> bool:
    if (not isinstance(check, dict) or type(item.get("chapter_number")) is not int
            or item["chapter_number"] != number or type(check.get("chapter_number")) is not int
            or check["chapter_number"] != number or not isinstance(check.get("reason"), str)
            or not check["reason"].strip()):
        return False
    excerpt = check.get("excerpt")
    return isinstance(excerpt, str) and len(excerpt.strip()) >= 8


def chapter_check_matches(number: int, item: dict, check: object) -> bool:
    """A pass must cite a continuous passage from this exact chapter, in order."""
    if not _chapter_check_complete(number, item, check):
        return False
    excerpt = check["excerpt"]
    return any(excerpt in text for text in chapter_check_fields(item["candidate"]).values())


def verify_repair_history(record: dict, scope: dict, evidence: dict) -> None:
    """Replay the input of the latest review, without interpreting its verdict as approval."""
    payload = record["input_payload"]
    chapters = payload["chapter_candidates"]
    if "citation_review_origin" in evidence or scope.get("review_recovery", {}).get("kind") == "chapter_citation":
        from scripts.r8_plan_revision_branch import verify_citation_origin

        verify_citation_origin(scope, evidence, record)
    elif "review_recovery" in scope or "empty_review_origin" in evidence:
        from scripts.r8_plan_revision_branch import verify_empty_origin

        initial = evidence.get("chapter_repair", {}).get("initial_review", record)
        verify_empty_origin(scope, evidence, initial)
    if "chapter_repair" in evidence:
        if not repair.supports_automatic_review(scope):
            raise RuntimeError("This authorization excludes chapter repair.")
        history = evidence["chapter_repair"]
        initial = history["initial_review"]
        if "review_branch" in scope:
            from scripts.r8_plan_revision_branch import branch_data

            data = branch_data(scope, evidence)
        else:
            data = repair.request_data(
                initial["input_payload"], checked_review(initial, scope, evidence),
                locate=scope.get("locate_chapter_quotes") is True,
                chapter_actions=scope.get("finding_schema_version", 1) >= 9,
            )
        key = "quote_path_corrections"
        if (key in history) != (key in data) or digest(history.get(key)) != digest(data.get(key)):
            raise RuntimeError("Changed chapter quote correction history.")
        expected, changes = repair.replay(data, history["model_call"], scope["model"])
        if expected != payload or record["run_revision"] != initial["run_revision"] + len(changes):
            raise RuntimeError("Reviewed plan differs from the verified chapter repair.")
    elif "supervised_revision" in evidence:
        from scripts.r8_plan_revision_branch import branch_data, fixed_profile_v2

        if not fixed_profile_v2(scope) or "review_branch" not in scope:
            raise RuntimeError("Fixed-profile revision provenance is not authorized.")
        history = evidence["supervised_revision"]
        if not isinstance(history, dict) or set(history) - {
                "parent_checkpoint", "parent_scope", "initial_review", "model_call", "quote_path_corrections",
        } or not {"parent_checkpoint", "parent_scope", "initial_review", "model_call"} <= set(history):
            raise RuntimeError("Incomplete fixed-profile revision provenance.")
        data = branch_data(scope, {**evidence, "chapter_repair": history})
        expected, changes = repair.replay(
            data, history["model_call"], scope["model"], include_revision_origins=False,
        )
        if expected != payload or record["run_revision"] != history["initial_review"]["run_revision"] + len(changes):
            raise RuntimeError("Reviewed fixed-profile plan differs from the verified supervised revision.")
    elif "review_branch" in scope or (
        scope["policy"] == repair.POLICY and any(item.get("revision_origin") != "generated" for item in chapters)
    ):
        raise RuntimeError("Missing chapter repair provenance.")


def verify_citation_failure(first: dict, scope: dict, evidence: dict) -> str:
    """Replay a failed pass from scratch. Findings, missing fields and other errors stay terminal."""
    if (scope.get("profile") != "custom" or scope.get("policy") != repair.POLICY
            or scope.get("finding_schema_version") not in range(13, CURRENT_FINDING_SCHEMA_VERSION + 1)
            or not scope.get("check_arc_alignment")
            or "review_branch" in scope or "review_recovery" in scope
            or any(key in evidence for key in ("chapter_repair", "citation_review_origin", "empty_review_origin",
                                                "first_citation_review", "full_book_acceptance"))):
        raise RuntimeError("Expected an original, unedited planning review.")
    try:
        verify_review(first, scope, evidence)
    except ChapterCitationMismatch as exc:
        return str(exc)
    raise RuntimeError("A valid review cannot be repeated.")


def verify_review(record: dict, scope: dict, evidence: dict) -> None:
    from app.blueprints.chronology import (
        deadline_violations, deferred_deadlines, midpoint_violations, plot_deadline_violations, timeline_day_violations,
        volume_event_violations,
    )

    from app.planner.constraints import (
        chapter_viewpoint_violations, early_arc_dialogue_issue, early_arc_plot_issues, early_plot_dialogue_issue, early_turn_issue,
        ending_mentor_violations, opening_credit_violations,
        relative_deadline_issue, repeated_first_knowledge, repeated_storage_issue, unheard_recollection_issue,
    )
    from app.planner.payment_checks import payment_violations
    from app.story_bible_generation.grounding_review import named_nickname_violations

    if "first_citation_review" in evidence:
        first = evidence["first_citation_review"]
        if (scope.get("chapter_citation_retry") is not True or "chapter_repair" in evidence
                or first["input_payload"] != record["input_payload"]
                or first["run_revision"] != record["run_revision"]):
            raise RuntimeError("Unbound chapter citation recheck.")
        previous = {k: v for k, v in evidence.items() if k not in ("first_citation_review", "full_book_acceptance")}
        verify_citation_failure(first, scope, previous)
    review = checked_review(record, scope, evidence)
    if review["overall_status"] != "pass" or review["findings"]:
        raise RuntimeError("Planning review requires a decision. No automatic acceptance.")
    payload = record["input_payload"]
    if scope.get("check_arc_alignment") is True:
        verify_arc_checks(payload, review)
    verify_repair_history(record, scope, evidence)
    if repair.empty_dependencies(payload):
        raise RuntimeError("Incomplete chapter continuity dependencies.")
    chapters = payload["chapter_candidates"]
    plan = payload.get("novel_plan_candidate")
    for arc in payload["arc_candidates"]:
        if errors := early_arc_plot_issues(arc.get("candidate"), plan):
            raise RuntimeError(f"Premature Arc beat: {errors[0]}")
        if issue := early_arc_dialogue_issue(arc.get("candidate"), plan):
            raise RuntimeError(f"Premature Arc dialogue: {issue}")
    if errors := named_nickname_violations(payload["book_brief"], payload.get("story_bible_candidate")):
        raise RuntimeError(f"Story Bible identity conflict: {errors[0]}")
    if errors := ending_mentor_violations(payload["book_brief"], payload.get("story_bible_candidate")):
        raise RuntimeError(f"Story Bible identity conflict: {errors[0]}")
    if errors := opening_credit_violations(payload["book_brief"], payload.get("story_bible_candidate")):
        raise RuntimeError(f"Story Bible identity conflict: {errors[0]}")
    if errors := timeline_day_violations(payload.get("story_bible_candidate"), plan):
        raise RuntimeError(f"Plot date conflict: {errors[0]}")
    if scope.get("finding_schema_version", 1) >= 16:
        if errors := midpoint_violations(
            payload["book_brief"], plan, fallback_chapter_word_count=FALLBACK_CHAPTER_WORD_COUNT,
        ):
            raise RuntimeError(f"Character midpoint conflict: {errors[0]}")
    if errors := volume_event_violations(
        payload["book_brief"], payload.get("story_bible_candidate"), plan,
        fallback_chapter_word_count=FALLBACK_CHAPTER_WORD_COUNT,
    ):
        raise RuntimeError(f"Plot volume conflict: {errors[0]}")
    if deferred_deadlines(payload["book_brief"], plan):
        if errors := plot_deadline_violations(
            payload["book_brief"], plan, fallback_chapter_word_count=FALLBACK_CHAPTER_WORD_COUNT,
        ):
            raise RuntimeError(f"Plot deadline conflict: {errors[0]}")
        for arc in payload["arc_candidates"]:
            candidate = arc["candidate"]
            violations = deadline_violations(payload["book_brief"], plan, candidate, candidate["target_chapter_end"])
            if violations:
                raise RuntimeError(f"Arc deadline conflict at {arc['path']}: {violations[0]}")
    checks = review.get("chapter_checks")
    if not isinstance(checks, list) or len(checks) != len(chapters):
        raise RuntimeError("Planning review must substantiate every chapter.")
    unmatched = []
    for number, (item, check) in enumerate(zip(chapters, checks), 1):
        candidate = item["candidate"]
        if errors := chapter_viewpoint_violations(
            payload["book_brief"], payload.get("story_bible_candidate"), candidate,
        ):
            raise RuntimeError(f"Chapter viewpoint conflict at {number}: {errors[0]}")
        if errors := payment_violations(candidate, payload.get("story_bible_candidate")):
            raise RuntimeError(f"Conflicting payment records at chapter {number}: {errors[0]}")
        if issue := relative_deadline_issue(candidate):
            raise RuntimeError(f"Chapter deadline conflict at {number}: {issue}")
        if scope.get("finding_schema_version", 1) >= 14 and (issue := repeated_storage_issue(candidate)):
            raise RuntimeError(f"Repeated storage at chapter {number}: {issue}")
        if issue := repeated_first_knowledge(candidate, (c["candidate"] for c in chapters[:number - 1])):
            raise RuntimeError(f"Repeated first disclosure at chapter {number}: {issue}")
        if issue := early_plot_dialogue_issue(candidate, plan):
            raise RuntimeError(f"Premature plot dialogue at chapter {number}: {issue}")
        if number > 1 and (issue := unheard_recollection_issue(candidate, [chapters[number - 2]["candidate"]])):
            raise RuntimeError(f"Unheard dialogue recalled at chapter {number}: {issue}")
        for arc in payload["arc_candidates"]:
            if issue := early_turn_issue(candidate, arc.get("candidate")):
                raise RuntimeError(f"Premature Arc action at chapter {number}: {issue}")
        violations = deadline_violations(payload["book_brief"], plan, candidate, number)
        if violations:
            raise RuntimeError(f"Chapter deadline conflict at {number}: {violations[0]}")
        if not _chapter_check_complete(number, item, check):
            raise RuntimeError(f"Planning review has no matching evidence for chapter {number}.")
        if not chapter_check_matches(number, item, check):
            unmatched.append(number)
    if unmatched:
        raise ChapterCitationMismatch(f"Planning review has no matching evidence for chapter {unmatched[0]}.")


async def review_before_acceptance(evidence, brief, run, save, *, root, contract_digest, service=None):
    """A live review is mandatory. Never consume a supplied pass flag or review file."""
    from scripts.audit_blueprint_plan_deepseek import _load_candidate, _review, review_prompt_version

    scope = sealed(root / "authorization.json")
    check_scope(scope)
    database = root / scope["blueprint_db_name"]
    profile = scope["profile"]
    if (digest(scope) != contract_digest or profile != evidence["profile"]
            or database != Path(os.environ["NOVELFORGE_BLUEPRINT_DB_PATH"])
            or evidence["validation"]["requires_unresolved_confirmation"] is not False
            or not run.coverage or run.coverage.conflict_count or run.coverage.unresolved_count
            or evidence["model_configuration"]["requested_model"] != scope["model"]
            or evidence["model_configuration"]["provider"] != "deepseek"):
        raise RuntimeError("Unresolved requirements or mismatched planning authorization.")
    can_repair = repair.supports_automatic_review(scope)

    def current():
        return _load_candidate(
            database, run.run_id, include_story_sources=True, required_model=scope["model"],
            include_revision_origins=can_repair,
            author_design_binding=(scope, evidence),
        )[0]

    def guard():
        if sealed(root / "authorization.json") != scope:
            raise RuntimeError("Authorization changed during planning review.")
        check_scope(scope)

    payload = current()
    _check_review_outline(payload)
    validate_current_brief_against_frozen_source(
        brief.model_dump(mode="json"), payload["book_brief"], evidence["source_brief_sha256"],
    )
    expected = scope["brief"]
    if any(payload["book_brief"].get(k) != v for k, v in expected.items()
           if k != "expected_project_revision"):
        raise RuntimeError("The generated project does not match the authorized Brief.")
    evidence["review_started_at"] = datetime.now(timezone.utc).isoformat()
    save(evidence)
    for attempt in range(2):
        guard()
        _, call = await _review(
            payload, max_tokens=32000 if scope.get("finding_schema_version") == 4
            or scope.get("finding_schema_version", 1) >= 7 else 12000,
            profile=profile, require_chapter_checks=True,
            continuity_review=scope["policy"] != "all_chapters_grounded_v1", report_repair_scope=can_repair,
            check_source_attribution=scope.get("check_source_attribution") is True,
            check_arc_alignment=scope.get("check_arc_alignment") is True,
            structured_findings=scope.get("structured_findings") is True,
            finding_schema_version=scope.get("finding_schema_version", 1),
        )
        record = {
            "input_payload": payload, "input_sha256": digest(payload),
            "planning_id": scope["planning_id"], "run_revision": run.revision,
            "model_call": call, "independent_human_review": False,
            "review_prompt_version": review_prompt_version(profile),
            "system_prompt_sha256": review_prompt_hash(scope),
        }
        evidence["planning_review"] = record
        save(evidence)
        guard()
        if current() != payload:
            raise RuntimeError("Candidate changed during planning review.")
        review = checked_review(record, scope, evidence)
        if (not can_repair or attempt or "chapter_repair" in evidence or "citation_review_origin" in evidence
                or review["overall_status"] != "review_required"):
            try:
                verify_review(record, scope, evidence)
            except ChapterCitationMismatch:
                if (attempt or scope.get("chapter_citation_retry") is not True
                        or "review_branch" in scope or "review_recovery" in scope or "chapter_repair" in evidence):
                    raise
                verify_citation_failure(record, scope, evidence)
                evidence["first_citation_review"] = record
                save(evidence)
                continue
            guard()
            return run
        data = repair.request_data(
            payload, review, locate=scope.get("locate_chapter_quotes") is True,
            chapter_actions=scope.get("finding_schema_version", 1) >= 9,
        )
        history = {"initial_review": record}
        if "quote_path_corrections" in data:
            history["quote_path_corrections"] = data["quote_path_corrections"]
        evidence["chapter_repair"] = history
        save(evidence)
        guard()
        history["model_call"] = await repair.generate(data, scope["model"])
        save(evidence)
        expected, candidates = repair.replay(data, history["model_call"], scope["model"])
        if current() != payload:
            raise RuntimeError("Candidate changed during chapter repair.")
        run, validation = repair.apply(service, run, candidates, payload["compilation_revision"], guard)
        evidence["validation"] = validation.model_dump(mode="json")
        save(evidence)
        payload = current()
        if payload != expected:
            raise RuntimeError("Saved chapter repair differs from model output.")
    raise RuntimeError("Chapter repair exhausted.")


def runtime_env(root: Path, scope: dict) -> dict:
    # Do not inherit opt-ins, manual decisions, alternate runs or recovery switches.
    env = {k: v for k, v in os.environ.items() if not k.startswith("R8_")}
    env.update({
        "R8_ISOLATED_DATA_ROOT": str(root), "R8_ISOLATED_DATA_PARENT": str(root.parent.parent),
        "R8_BOOK_BRIEF_PROFILE": scope["profile"], "R8_AUTOBOOK_CONTRACT_SHA256": digest(scope),
        "DEEPSEEK_ONLY": "true", "QWEN_CHAT_ENABLED": "false",
        "NOVELFORGE_NOVEL_DB_PATH": str(root / "novels.db"),
        "NOVELFORGE_WORKFLOW_DB_PATH": str(root / "workflow_runs.db"),
        "NOVELFORGE_BLUEPRINT_DB_PATH": str(root / scope["blueprint_db_name"]),
        "NOVELFORGE_TEMPORAL_GRAPH_DB_PATH": str(root / "temporal_graph.db"),
        "MEMORY_DB_PATH": str(root / "memory.db"),
        "EXTERNAL_KNOWLEDGE_DB_PATH": str(root / "external_knowledge.db"),
        "FAISS_INDEX_DIR": str(root / "vector_db"),
    })
    return env


def reviewed_blueprint(root: Path, scope: dict) -> dict:
    from scripts.audit_blueprint_plan_deepseek import _load_candidate

    if not re.fullmatch(r"blueprint_runs_\d{8}T\d{6}\.db", scope["blueprint_db_name"]):
        raise RuntimeError("Invalid planning database name.")
    for name in ("blueprint.json", scope["blueprint_db_name"]):
        path = root / name
        if path.resolve() != path or not path.is_file():
            raise RuntimeError("Invalid isolated planning source.")
    plan = sealed(root / "blueprint.json")
    if (plan.get("autobook_contract_sha256") != digest(scope) or plan.get("error")
            or not plan.get("finished_at") or plan["profile"] != scope["profile"]
            or plan["blueprint_db_name"] != scope["blueprint_db_name"]):
        raise RuntimeError("Wrong planning scope or incomplete planning run.")
    if "review_branch" not in scope and "review_recovery" not in scope:
        _verify_balance_history(plan)
    verify_review(plan["planning_review"], scope, plan)
    current, _ = _load_candidate(
        root / scope["blueprint_db_name"], plan["run_id"], include_story_sources=True,
        accepted_revision=plan["full_book_acceptance"]["revision"], required_model=scope["model"],
        include_revision_origins=scope["policy"] == repair.POLICY,
        author_design_binding=(scope, plan),
    )
    if current != plan["planning_review"]["input_payload"]:
        raise RuntimeError("Accepted candidate no longer matches the reviewed planning source.")
    return plan


def verify_autobook_origin(root: Path, source: dict) -> str:
    """Read the historical authorization without renewing it or granting revision rights."""
    root = Path(root)
    auth = root / "authorization.json"
    if auth.resolve() != auth or not auth.is_file():
        raise RuntimeError("Missing isolated authorization.")
    scope = sealed(auth)
    binding = source["run_binding"]
    original = source["blueprint_source"]
    blueprint_path = original["evidence_path"]
    host_workspace = str(root)
    container_workspace = None
    container_root = PurePosixPath("/app/data")
    if isinstance(blueprint_path, str):
        logical_path = PurePosixPath(blueprint_path)
        if logical_path.is_absolute() and container_root in logical_path.parents:
            relative = logical_path.relative_to(container_root)
            if (
                any(part in {".", ".."} for part in relative.parts)
                or relative.name != "blueprint.json"
            ):
                raise RuntimeError("Unbound automatic blueprint evidence path.")
            container_workspace = str(logical_path.parent)
        elif blueprint_path != str(root / "blueprint.json"):
            raise RuntimeError("Unbound automatic blueprint evidence path.")
    else:
        raise RuntimeError("Unbound automatic blueprint evidence path.")

    valid_workspaces = {host_workspace}
    valid_blueprint_paths = {str(root / "blueprint.json")}
    if container_workspace is not None:
        valid_workspaces.add(container_workspace)
        valid_blueprint_paths.add(
            str(PurePosixPath(container_workspace) / "blueprint.json")
        )
    blueprint_database = scope["blueprint_db_name"]
    valid_database_paths = {str(root / blueprint_database)}
    if container_workspace is not None:
        valid_database_paths.add(
            str(PurePosixPath(container_workspace) / blueprint_database)
        )
    storage_paths = binding.get("storage_paths")
    expiry = datetime.fromisoformat(scope["expires_at"])
    if (expiry.tzinfo is None or any(
            record.get("authorization_revision") != 1
            or datetime.fromisoformat(record["authorization_expires_at"]) != expiry
            for record in (source["production_authorization"], source["workflow"])
    )):
        raise RuntimeError("Unbound automatic book authorization period.")
    if (scope["workspace"] not in valid_workspaces or not _is_deepseek_model(scope["model"])
            or scope["model"] != source["workflow"]["effective_model"]
            or source["workflow"]["authorization_id"] != scope["edition_id"]
            or source["production_authorization"]["authorization_id"] != scope["edition_id"]
            or source["idempotency_key"] != "r8-auto-" + digest(scope)
            or blueprint_path not in valid_blueprint_paths
            or original["evidence_sha256"] != binding["blueprint_evidence_sha256"]
            or not isinstance(storage_paths, dict)
            or storage_paths.get("NOVELFORGE_BLUEPRINT_DB_PATH") not in valid_database_paths):
        raise RuntimeError("Unbound automatic book origin.")
    plan = reviewed_blueprint(root, scope)
    if (digest((root / "blueprint.json").read_bytes()) != original["evidence_sha256"]
            or plan["novel_id"] != source["novel_id"] or plan["user_id"] != source["user_id"]
            or plan["run_id"] != binding["blueprint_run_id"]
            or plan["full_book_acceptance"]["revision"] != binding["blueprint_revision"]
            or plan["source_brief_sha256"] != original["brief_sha256"]):
        raise RuntimeError("Changed automatic book planning source.")
    if "review_branch" in scope:
        return "supervisor_branch"
    if "review_recovery" in scope or "first_citation_review" in plan or any(event.get("stage") in {
            "provider_balance_recovery_authorized", "chapter_timeout_recovery_authorized",
    } for event in plan["events"]):
        return "automatic_recovered"
    return "automatic"


def edition_env(root: Path, scope: dict) -> dict:
    check_scope(scope)
    source, output = root / "blueprint.json", root / "edition.json"
    plan = reviewed_blueprint(root, scope)
    env = runtime_env(root, scope)
    key = "r8-auto-" + digest(scope)
    env.update({"R8_BRIEF_TO_EDITION_" + name: value for name, value in {
        "PROVIDER": "deepseek", "MODEL": scope["model"],
        "AUTHORIZATION_CONFIRMED": "1", "AUTHORIZATION_ID": scope["edition_id"],
        "AUTHORIZATION_REVISION": "1", "AUTHORIZATION_EXPIRES_AT": scope["expires_at"],
        "BLUEPRINT_EVIDENCE": str(source), "BLUEPRINT_EVIDENCE_SHA256": digest(source.read_bytes()),
        "NOVEL_ID": plan["novel_id"], "USER_ID": plan["user_id"], "BLUEPRINT_RUN_ID": plan["run_id"],
        "IDEMPOTENCY_KEY": key, "EVIDENCE_OUTPUT": str(output),
        "RESUME_EXISTING": "1" if output.exists() else "0",
        "MAX_CHAPTER_ATTEMPTS": "3", "MAX_ACCEPTED_CHAPTERS": "0",
        "WORKFLOW_TIMEOUT_SECONDS": "1800", "CHAPTER_REASONING_EFFORT": "low",
        "REWRITE_REASONING_EFFORT": "low", "REVIEW_REASONING_EFFORT": "none",
    }.items()})
    binding = load_blueprint_evidence(env)
    if output.exists():
        saved = load_edition_resume_evidence(output)
        if (saved["idempotency_key"] != key
                or saved["blueprint_source"]["evidence_sha256"] != binding["sha256"]):
            raise RuntimeError("Edition checkpoint does not match the authorized source.")
    return env


def _check_stopped_batch(conn: sqlite3.Connection, evidence: dict, model: str) -> None:
    """Bind the original stop to the live run and failed candidate revisions before spending."""
    kind, batch = next(
        (kind, batch) for kind in ("arc", "chapter") for batch in evidence[kind + "_batches"]
        if batch.get("provider_insufficient_balance") is True
    )
    run_id = evidence["run_id"]
    run = conn.execute(
        "SELECT full_book_compilation_revision FROM blueprint_runs WHERE run_id=? AND revision=? "
        "AND status='ready' AND operation_id IS NULL AND accepted_at IS NULL "
        "AND json_extract(request_json, '$.provider')='deepseek' "
        "AND COALESCE(json_extract(request_json, '$.model'), ?) = ?",
        (run_id, batch["revision"], model, model),
    ).fetchone()
    if not run or evidence["model_configuration"]["requested_model"] != model:
        raise RuntimeError("The HTTP 402 planning run or model changed.")
    keys = ("volume_number", "arc_number") if kind == "arc" else ("chapter_number",)
    where = " AND ".join(key + "=?" for key in keys)
    for failure in batch["failed_candidates"]:
        head = conn.execute(
            f"SELECT candidate_revision, status, error FROM blueprint_{kind}_candidates "
            f"WHERE run_id=? AND compilation_revision=? AND {where} ORDER BY candidate_revision DESC LIMIT 1",
            (run_id, run[0], *(failure[key] for key in keys)),
        ).fetchone()
        if not head or head[:2] != (failure["candidate_revision"], "failed") or head[2] != failure["error"]:
            raise RuntimeError("The HTTP 402 candidate history changed.")


def _interrupted_arc_heads(conn: sqlite3.Connection, evidence: dict) -> list[str]:
    """Read only current heads. Superseded and failed arcs are not chapter sources."""
    event = next((e for e in reversed(evidence["events"]) if e.get("stage") == "full_book_compilation"), None)
    if event is None:
        return []
    run_id = evidence["run_id"]
    revision = event.get("compilation_revision")
    if type(revision) is not int or not conn.execute(
        "SELECT 1 FROM blueprint_runs WHERE run_id=? AND full_book_compilation_revision=?",
        (run_id, revision),
    ).fetchone():
        raise RuntimeError("Interrupted planning compilation revision changed.")
    return [row[0] for row in conn.execute(
        "SELECT result_json FROM (SELECT status, result_json, ROW_NUMBER() OVER ("
        "PARTITION BY volume_number, arc_number ORDER BY candidate_revision DESC) AS head "
        "FROM blueprint_arc_candidates WHERE run_id=? AND compilation_revision=?) "
        "WHERE head=1 AND status='ready'", (run_id, revision),
    )]


def _preflight_interrupted_plan(
    source: Path,
    scope: dict,
    *,
    balance_recovery_parent_sha256: str | None = None,
    allow_coverage_validation_stop: bool = False,
) -> bool:
    """Reject an obsolete saved outline before resuming paid scene planning."""
    from app.blueprints.chronology import (
        midpoint_violations, plot_deadline_violations, timeline_day_violations, volume_event_violations,
    )
    from app.planner.constraints import (
        early_arc_dialogue_issue, early_arc_plot_issues, ending_mentor_violations, opening_credit_violations,
    )
    from app.story_bible_generation.grounding_review import (
        StoryBibleGroundingReviewService, named_nickname_violations,
    )

    evidence = load_interrupted_plan(
        source,
        digest(scope),
        balance_recovery_parent_sha256=balance_recovery_parent_sha256,
        allow_coverage_validation_stop=allow_coverage_validation_stop,
    )
    name = scope["blueprint_db_name"]
    db = source.parent / name
    if (not re.fullmatch(r"blueprint_runs_\d{8}T\d{6}\.db", name)
            or evidence["blueprint_db_name"] != name or db.resolve() != db or not db.is_file()):
        raise RuntimeError("Missing or mismatched isolated planning database.")
    conn = sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True, timeout=5)
    try:
        conn.execute("BEGIN")
        row = conn.execute(
            "SELECT book_brief_json, novel_plan_result_json, story_bible_result_json, coverage_json "
            "FROM blueprint_runs "
            "WHERE run_id=? AND novel_id=? AND user_id=?",
            (evidence["run_id"], evidence["novel_id"], evidence["user_id"]),
        ).fetchone()
        if row and balance_recovery_parent_sha256 is not None:
            _check_stopped_batch(conn, evidence, scope["model"])
        arcs = _interrupted_arc_heads(conn, evidence) if row else []
    finally:
        conn.close()
    if not row:
        raise RuntimeError("Interrupted planning checkpoint has no matching run.")
    brief = json.loads(row[0], object_pairs_hook=_unique_fields)
    if digest(brief) != evidence["source_brief_sha256"]:
        raise RuntimeError("Interrupted planning Brief no longer matches its frozen source.")
    bible = None
    coverage = json.loads(row[3], object_pairs_hook=_unique_fields) if row[3] else None
    if row[2]:
        result = json.loads(row[2], object_pairs_hook=_unique_fields)
        bible = result["candidate"]
        if errors := named_nickname_violations(brief, bible):
            raise RuntimeError("Interrupted Story Bible identity conflict: " + " | ".join(errors[:5]))
        try:
            from scripts.r8_author_design import check_binding

            check_binding(scope, evidence, brief, result)
            StoryBibleGroundingReviewService.check_saved_grounding(
                brief, result, required_model=scope["model"], coverage=coverage,
            )
        except ValueError as exc:
            raise RuntimeError(f"Interrupted plan: {exc}") from exc
    if errors := ending_mentor_violations(brief, bible):
        raise RuntimeError("Interrupted Story Bible identity conflict: " + " | ".join(errors[:5]))
    if errors := opening_credit_violations(brief, bible):
        raise RuntimeError("Interrupted Story Bible identity conflict: " + " | ".join(errors[:5]))
    if row[1] is not None:
        candidate = json.loads(row[1], object_pairs_hook=_unique_fields)["candidate"]
        if errors := plot_deadline_violations(brief, candidate, fallback_chapter_word_count=FALLBACK_CHAPTER_WORD_COUNT):
            raise RuntimeError("Interrupted outline conflicts with the author deadline: " + " | ".join(errors[:5]))
        if bible is None:
            raise RuntimeError("Interrupted outline is missing its Story Bible.")
        if errors := timeline_day_violations(bible, candidate):
            raise RuntimeError("Interrupted outline has a date conflict: " + " | ".join(errors[:5]))
        if scope.get("finding_schema_version", 1) >= 16:
            if errors := midpoint_violations(brief, candidate, fallback_chapter_word_count=FALLBACK_CHAPTER_WORD_COUNT):
                raise RuntimeError(f"Interrupted outline has a character midpoint conflict: {errors[0]}")
        if errors := volume_event_violations(
            brief, bible, candidate, fallback_chapter_word_count=FALLBACK_CHAPTER_WORD_COUNT,
        ):
            raise RuntimeError(f"Interrupted outline has a volume conflict: {errors[0]}")
        require_resolved_outline(
            coverage, brief=brief, story_bible=bible, novel_plan=candidate,
        )
        for raw in arcs:
            arc = json.loads(raw, object_pairs_hook=_unique_fields)["candidate"]
            _check_arc_memory(arc, brief)
            if errors := early_arc_plot_issues(arc, candidate):
                raise RuntimeError(f"Interrupted Arc beat conflict: {errors[0]}")
            if issue := early_arc_dialogue_issue(arc, candidate):
                raise RuntimeError(f"Interrupted Arc dialogue conflict: {issue}")
    return any(event.get("stage") == "provider_balance_recovery_authorized" for event in evidence["events"])


def _authorize_coverage_validation_resume(
    source: Path,
    expected_checkpoint: bytes,
) -> None:
    """Reopen only a ready candidate after a successful read-only evidence replay."""
    raw = source.read_bytes()
    if raw != expected_checkpoint:
        raise RuntimeError("Planning checkpoint changed during coverage recovery.")
    evidence = _unseal(raw, source.name)
    if not _is_coverage_validation_stop(evidence):
        raise RuntimeError("Planning checkpoint is not eligible for coverage recovery.")
    prior_error = evidence["error"]["message"]
    prior_digest = digest(raw)
    evidence.pop("error", None)
    evidence.pop("finished_at", None)
    evidence["events"].append({
        "at": datetime.now(timezone.utc).isoformat(),
        "stage": "deterministic_coverage_resume_authorized",
        "prior_error": prior_error,
        "prior_checkpoint_sha256": prior_digest,
        "recovery": "read_only_outline_coverage_replay",
    })
    save_edition_evidence(source, evidence, create_only=False)


def advance(
    root: Path,
    scope: dict,
    *,
    balance_recovery_parent_sha256: str | None = None,
) -> dict:
    if sealed(root / "authorization.json") != scope:
        raise RuntimeError("Authorization changed.")
    check_scope(scope)
    source = root / "blueprint.json"
    accepted = source.exists() and _full_book_accepted(sealed(source))
    if balance_recovery_parent_sha256 is not None and (accepted or not source.exists()):
        raise RuntimeError("HTTP 402 recovery requires a stopped planning checkpoint.")
    if not accepted:
        if source.exists():
            prior_checkpoint = source.read_bytes()
            prior_evidence = _unseal(prior_checkpoint, source.name)
            coverage_validation_stop = _is_coverage_validation_stop(prior_evidence)
            recovering_balance = _preflight_interrupted_plan(
                source, scope,
                balance_recovery_parent_sha256=balance_recovery_parent_sha256,
                allow_coverage_validation_stop=coverage_validation_stop,
            )
            if coverage_validation_stop:
                _authorize_coverage_validation_resume(source, prior_checkpoint)
            if recovering_balance:
                _check_deepseek_balance()
                check_scope(scope)
        env = runtime_env(root, scope)
        if balance_recovery_parent_sha256 is not None:
            env["R8_BALANCE_RECOVERY_PARENT_SHA256"] = balance_recovery_parent_sha256
        env.update({
            "R8_BLUEPRINT_EVIDENCE_OUTPUT": str(source), "R8_BLUEPRINT_REASONING_EFFORT": "medium",
            "R8_BLUEPRINT_ACCEPT_FULL_BOOK": "true",
        })
        subprocess.run([sys.executable, "-B", "/opt/blueprint.py"], env=env, check=True)
    if sealed(root / "authorization.json") != scope:
        raise RuntimeError("Authorization changed.")
    env = edition_env(root, scope)
    subprocess.run([sys.executable, "-B", "/opt/edition.py"], env=env, check=True)
    result = _load_sealed_edition_evidence(root / "edition.json")
    if (result.get("result") != "pass" or result["checkpoint_status"] != "completed"
            or result["idempotency_key"] != env["R8_BRIEF_TO_EDITION_IDEMPOTENCY_KEY"]
            or result["blueprint_source"]["evidence_sha256"] != env["R8_BRIEF_TO_EDITION_BLUEPRINT_EVIDENCE_SHA256"]
            or result["book_review"]["status"] != "pass" or not result["edition"]["edition_id"]
            or set(result["exports"]) != {"zip", "docx", "epub"}
            or result["human_blind_review"]["status"] != "pending_reader"):
        raise RuntimeError("No verified complete Edition checkpoint.")
    from scripts.r8_autobook_status import _verified_delivery

    origin = verify_autobook_origin(root, result)
    delivery = {**_verified_delivery(root, result), "planning_origin": origin}
    return {"status": "edition_frozen", "edition": result["edition"]["edition_id"], **delivery,
            "evidence": str(root / "edition.json"), "human_review": "pending_reader",
            "release_decision": "pending"}


VOLUME_RETRY_POLICY = "first_outline_alignment_v1"


def can_retry_volume(scope: dict, evidence: dict, run) -> bool:
    """Reproduce a single allocation failure against the current, unaccepted Bible."""
    from app.blueprints.compiler import FullBookBlueprintCompiler
    from app.planner.schemas import NovelPlanCandidate
    from scripts.r8_author_design import SUPPORTED_VERSIONS

    version = scope.get("author_design_version")
    if (scope.get("volume_retry_policy") != VOLUME_RETRY_POLICY or scope.get("profile") != "custom"
            or type(version) is not int or version not in SUPPORTED_VERSIONS
            or run.run_id != evidence.get("run_id") or run.status != "pending_novel_plan"
            or run.is_stale or run.authoritative_persisted or run.novel_plan_result
            or not run.story_bible_result or not run.error or len(run.events) < 3):
        return False
    history = [e for e in evidence["events"] if e.get("stage") in {"story_bible", "novel_plan"}]
    success, failure = history[-2:]
    completed, started, rejected = run.events[-3:]
    payload = rejected.payload
    candidate = payload.get("rejected_candidate")
    if (success.get("revision") != run.revision - 2 or success.get("candidate_revision") != run.candidate_revision
            or failure.get("reloaded_revision") != run.revision or failure.get("reloaded_status") != run.status
            or failure.get("error") != run.error or payload.get("error") != run.error
            or completed.event_type != "blueprint_stage_completed" or completed.payload.get("stage") != "story_bible"
            or completed.payload.get("candidate_revision") != run.candidate_revision
            or started.event_type != "blueprint_stage_started" or started.payload.get("stage") != "novel_plan"
            or rejected.event_type != "blueprint_stage_failed" or payload.get("stage") != "novel_plan"
            or not isinstance(candidate, dict) or digest(candidate) != payload.get("rejected_candidate_sha256")):
        return False
    try:
        plan = NovelPlanCandidate.model_validate(candidate)
    except ValueError:
        return False
    return FullBookBlueprintCompiler.volume_alignment_failure(
        run, plan=plan, fallback_chapter_word_count=FALLBACK_CHAPTER_WORD_COUNT,
    ) == run.error


def can_retry_novel_plan(evidence: dict, run) -> bool:
    """Allow one final plan attempt only after repeated, persisted candidate rejection."""
    if (
        run.run_id != evidence.get("run_id")
        or run.status != "pending_novel_plan"
        or run.is_stale
        or run.authoritative_persisted
        or run.novel_plan_result is not None
        or run.story_bible_result is None
        or not run.error
    ):
        return False
    history = [
        event for event in evidence.get("events", [])
        if isinstance(event, dict) and event.get("stage") in {"story_bible", "novel_plan"}
    ]
    plan_history = [event for event in history if event.get("stage") == "novel_plan"]
    failures = [event for event in run.events if event.event_type == "blueprint_stage_failed"
                and event.payload.get("stage") == "novel_plan"]
    if len(plan_history) < 2 or len(plan_history) != len(failures):
        return False
    for attempt, event in zip(plan_history, failures, strict=True):
        payload = event.payload
        candidate = payload.get("rejected_candidate")
        error_type = payload.get("error_type")
        retryable_error = (
            error_type == "BlueprintCandidateValidationError"
            or (
                error_type == "PlannerOutputError"
                and payload.get("failure_class") == "candidate_validation"
            )
        )
        if (
            attempt.get("status") != "error"
            or not isinstance(attempt.get("error"), str)
            or event.event_type != "blueprint_stage_failed"
            or not retryable_error
            or payload.get("error") != attempt["error"]
            or not isinstance(candidate, dict)
            or digest(candidate) != payload.get("rejected_candidate_sha256")
        ):
            return False
    latest = plan_history[-1]
    last_event = run.events[-1] if run.events else None
    previous_event = run.events[-2] if len(run.events) >= 2 else None
    return bool(
        latest.get("error") == run.error
        and latest.get("reloaded_revision") == run.revision
        and latest.get("reloaded_status") == "pending_novel_plan"
        and not latest.get("provider_insufficient_balance")
        and not latest.get("stopped_after_requested_stage")
        and not latest.get("reload_error")
        and last_event is not None
        and last_event.event_type == "blueprint_stage_failed"
        and last_event.payload.get("stage") == "novel_plan"
        and last_event.payload.get("error") == run.error
        and previous_event is not None
        and previous_event.event_type == "blueprint_stage_started"
        and previous_event.payload.get("stage") == "novel_plan"
    )


def resume_scope(root: Path, scope: dict) -> dict:
    saved = sealed(root / "authorization.json")
    if saved.get("policy") in {"all_chapters_grounded_v1", "all_chapters_grounded_v2"}:
        scope = {**scope, "policy": saved["policy"]}
    for key in ("review_branch", "review_recovery"):
        if key in saved:
            scope = {**scope, key: saved[key]}
    if "check_source_attribution" not in saved:
        scope.pop("check_source_attribution", None)
    if "check_arc_alignment" not in saved:
        scope.pop("check_arc_alignment", None)
    if "locate_chapter_quotes" not in saved:
        scope.pop("locate_chapter_quotes", None)
    if "chapter_citation_retry" not in saved:
        scope.pop("chapter_citation_retry", None)
    if "structured_findings" not in saved:
        scope.pop("structured_findings", None)
    if "volume_retry_policy" not in saved:
        scope.pop("volume_retry_policy", None)
    if "author_design_version" not in saved:
        scope.pop("author_design_version", None)
    else:
        from scripts.r8_author_design import SUPPORTED_VERSIONS, VERSION
        version = saved["author_design_version"]
        if (type(version) is not int or version not in SUPPORTED_VERSIONS
                or scope.get("author_design_version") != VERSION):
            raise RuntimeError("Resume requires a supported author design version.")
        scope = {**scope, "author_design_version": version}
    if "finding_schema_version" not in saved:
        scope.pop("finding_schema_version", None)
    elif (type(saved["finding_schema_version"]) is int
          and 1 <= saved["finding_schema_version"] <= CURRENT_FINDING_SCHEMA_VERSION
          and scope.get("finding_schema_version") in range(3, CURRENT_FINDING_SCHEMA_VERSION + 1)):
        scope = {**scope, "finding_schema_version": saved["finding_schema_version"]}
    name = saved["blueprint_db_name"]
    if not re.fullmatch(r"blueprint_runs_\d{8}T\d{6}\.db", name):
        raise RuntimeError("Invalid planning database name.")
    if (saved != {**scope, "blueprint_db_name": name}
            or not (root / "blueprint.json").is_file() or not (root / name).is_file()):
        raise RuntimeError("Resume requires the exact original scope and planning checkpoint.")
    if "review_branch" in saved or "review_recovery" in saved:
        # Branches have no fresh-book preparation step. A revision can never
        # enter ordinary plan generation or restart after a disputed review.
        reviewed_blueprint(root, saved)
    return saved


def execute(args, data_parent=Path("/app/data")) -> dict:
    if not args.authorize_planning or not args.authorize_edition:
        raise RuntimeError("Explicit authorization is required for both planning and Edition.")
    balance_recovery_parent_sha256 = getattr(
        args, "expected_blueprint_sha256", None
    ) if getattr(args, "recover_insufficient_balance", False) else None
    if (getattr(args, "recover_insufficient_balance", False)
            and (not args.resume or not balance_recovery_parent_sha256)):
        raise RuntimeError(
            "HTTP 402 recovery requires --resume and the exact expected Blueprint SHA-256."
        )
    if (not getattr(args, "recover_insufficient_balance", False)
            and getattr(args, "expected_blueprint_sha256", None)):
        raise RuntimeError(
            "--expected-blueprint-sha256 is only valid with --recover-insufficient-balance."
        )
    parent = validate_isolated_workspace(args.workspace, data_parent)
    if parent.parent != data_parent:
        raise ValueError("Expected a direct r8_ workspace.")
    root = parent / "r8_book"
    if args.profile == "custom":
        from scripts.prepare_r8_isolated_book import parse_author_brief
        raw = args.brief_file.read_bytes()
        brief = parse_author_brief(raw).model_dump(mode="json", exclude_unset=True)
        author_digest = digest(raw)
    else:
        if args.brief_file is not None:
            raise ValueError("Fixed profiles do not accept custom input.")
        from app.benchmarks.book_briefs import build_fixed_book_brief
        fixture = build_fixed_book_brief(args.profile)
        brief = fixture.brief.model_dump(mode="json", exclude_unset=True)
        author_digest = fixture.fixture_digest
    scope = {
        "schema_version": 1, "workspace": str(root), "model": os.environ["DEEPSEEK_MODEL"],
        "profile": args.profile, "brief": brief, "input_sha256": author_digest,
        "planning_id": args.planning_id.strip(), "edition_id": args.edition_id.strip(),
        "expires_at": args.expires_at,
        "policy": repair.POLICY if args.profile == "custom" else "all_chapters_grounded_v2",
    }
    if args.profile == "custom":
        from app.story_bible_generation.grounding_review import delegated_author_layer_requirements
        from scripts.r8_author_design import VERSION

        if delegated_author_layer_requirements(brief):
            scope["author_design_version"] = VERSION
            scope["volume_retry_policy"] = VOLUME_RETRY_POLICY
        scope["check_source_attribution"] = True
        scope["check_arc_alignment"] = True
        scope["locate_chapter_quotes"] = True
        scope["chapter_citation_retry"] = True
        scope["structured_findings"] = True
        scope["finding_schema_version"] = CURRENT_FINDING_SCHEMA_VERSION
    elif args.profile == "realism":
        scope.update(
            policy=repair.POLICY,
            check_source_attribution=True,
            check_arc_alignment=True,
            locate_chapter_quotes=True,
            structured_findings=True,
            finding_schema_version=CURRENT_FINDING_SCHEMA_VERSION,
        )
    check_scope(scope)
    if args.resume:
        validate_isolated_workspace(root, data_parent)
        if any(p.is_symlink() for p in parent.rglob("*")):
            raise RuntimeError("Links are forbidden in the isolated book workspace.")
        scope = resume_scope(root, scope)
        if balance_recovery_parent_sha256 is not None and (
                "review_branch" in scope or "review_recovery" in scope
                or _full_book_accepted(sealed(root / "blueprint.json"))):
            raise RuntimeError("HTTP 402 recovery requires a stopped planning checkpoint.")
    if args.preflight_only:
        if args.resume:
            plan = root / "blueprint.json"
            if _full_book_accepted(sealed(plan)):
                edition_env(root, scope)
            else:
                _preflight_interrupted_plan(
                    plan, scope,
                    balance_recovery_parent_sha256=balance_recovery_parent_sha256,
                    allow_coverage_validation_stop=True,
                )
        return {"status": "preflight_passed", "profile": args.profile, "input_sha256": author_digest,
                "model": scope["model"], "model_requests": 0}
    if not os.environ.get("DEEPSEEK_API_KEY", "").strip():
        raise RuntimeError("DeepSeek is not configured.")
    if not args.resume and any(parent.iterdir()):
        raise FileExistsError("Start with an empty isolated workspace or explicitly resume.")
    with edition_evidence_lock(parent / "autobook"):
        if args.resume and ("review_branch" in scope or "review_recovery" in scope):
            reviewed_blueprint(root, scope)
            return advance(root, scope)
        if not args.resume:
            scope["blueprint_db_name"] = datetime.now(timezone.utc).strftime("blueprint_runs_%Y%m%dT%H%M%S.db")
            command = [sys.executable, "-B", "-m", "scripts.prepare_r8_isolated_book",
                       "--root", str(root), "--profile", args.profile]
            if args.brief_file:
                command.extend(["--brief-file", str(args.brief_file)])
            subprocess.run(command, env=runtime_env(root, scope), check=True)
        manifest = json.loads((root / "preparation.json").read_bytes())
        if (manifest["status"] != "prepared_empty" or manifest["profile"] != scope["profile"]
                or manifest["data_root"] != str(root) or manifest["schema_verification"]["ready"] is not True
                or manifest.get("author_brief_sha256", manifest.get("fixture_digest")) != author_digest
                or (args.profile == "custom" and manifest["frozen_author_brief"] != brief)):
            raise RuntimeError("Prepared workspace does not match this Brief.")
        if not args.resume:
            save_edition_evidence(root / "authorization.json", dict(scope), create_only=True)
        return advance(
            root, scope,
            balance_recovery_parent_sha256=balance_recovery_parent_sha256,
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--profile", choices=sorted(BOOK_PROFILES), required=True)
    parser.add_argument("--brief-file", type=Path)
    for arg in ("planning-id", "edition-id", "expires-at"):
        parser.add_argument("--" + arg, required=True)
    for arg in ("authorize-planning", "authorize-edition", "resume", "preflight-only"):
        parser.add_argument("--" + arg, action="store_true")
    parser.add_argument("--recover-insufficient-balance", action="store_true")
    parser.add_argument("--expected-blueprint-sha256")
    args = parser.parse_args()
    if (args.profile == "custom") != bool(args.brief_file):
        parser.error("Only custom books require a Brief file.")
    print(json.dumps(execute(args), ensure_ascii=False))


if __name__ == "__main__":
    main()
