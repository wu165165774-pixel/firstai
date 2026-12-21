"""Verify the isolated supervisor's decision on unresolved planning requirements."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from scripts.audit_blueprint_plan_deepseek import (
    _canonical, _correct_unique_quote_paths, _load_candidate, _parse_review,
    _review_status, _sha256, _system_prompt_for_profile, _validate_quotes,
)


def _read_bound(root: Path, name: str, digest: str) -> dict[str, Any]:
    if not re.fullmatch("[0-9a-f]{64}", digest) or Path(name).is_absolute():
        raise ValueError("Invalid review reference.")
    path = (root / name).resolve(strict=True)
    if not path.is_relative_to(root) or not path.is_file():
        raise ValueError("Review must remain inside the isolated root.")
    content = path.read_bytes()
    if hashlib.sha256(content).hexdigest() != digest:
        raise ValueError("Review digest mismatch.")
    data = json.loads(content)
    if not isinstance(data, dict):
        raise ValueError("Expected a review object.")
    return data


def _check_notes(notes: Any, expected: set[str], paths: dict[str, str]) -> None:
    if not isinstance(notes, dict) or notes.keys() != expected:
        raise ValueError("Each pending item needs its own assessment.")
    for key, note in notes.items():
        if not isinstance(note, dict) or not isinstance(note.get("reason"), str) or not note["reason"].strip():
            raise ValueError(f"Missing assessment for {key}.")
        citations = note.get("evidence")
        if not isinstance(citations, list) or not citations:
            raise ValueError(f"Missing chapter evidence for {key}.")
        for citation in citations:
            if (
                not isinstance(citation, dict)
                or not isinstance(citation.get("path"), str)
                or not re.fullmatch(
                    r"chapters\.[1-9][0-9]*\.candidate\.(?:summary|objective|reveal|opening_state|closing_state|"
                    r"scene_beats\[[0-9]+\]\.(?:summary|purpose)|continuity_dependencies\[[0-9]+\])",
                    citation["path"],
                )
                or not isinstance(citation.get("excerpt"), str)
                or not citation["excerpt"].strip()
                or citation["excerpt"] not in paths.get(citation["path"], "")
            ):
                raise ValueError(f"Invalid chapter citation for {key}.")


def verify_requirement_review(
    *, root: Path, database: Path, profile: str, model: str, run_id: str,
    revision: int, decision_sha256: str, unresolved_ids: set[str],
) -> dict[str, Any]:
    """No model calls, acceptance or changes to coverage. The caller still checks CAS."""
    root = root.resolve(strict=True)
    database = database.resolve(strict=True)
    if not database.is_relative_to(root) or not unresolved_ids:
        raise ValueError("Expected an isolated database with unresolved requirements.")
    decision = _read_bound(root, f"evidence/requirements_{decision_sha256}.json", decision_sha256)
    if (
        decision.get("decision") != "confirm_unresolved_planning_requirements"
        or decision.get("run_id") != run_id or decision.get("revision") != revision
        or not isinstance(decision.get("reviewer"), str) or not decision["reviewer"].strip()
    ):
        raise ValueError("Expected explicit review of this exact Blueprint revision.")
    audit = _read_bound(root, decision["audit_path"], decision["audit_sha256"])
    payload, paths = _load_candidate(database, run_id, include_story_sources=profile != "mystery")
    source = _sha256(_canonical(payload))
    coverage = payload["coverage_report"]
    if (
        audit.get("fixture_profile") != profile or audit.get("run_id") != run_id
        or audit.get("database_name") != database.name
        or audit.get("input_sha256") != source or audit.get("input_payload") != payload
        or audit.get("system_prompt") != _system_prompt_for_profile(profile)
        or audit.get("validation_errors") != []
        or coverage["conflict_count"] or coverage["unresolved_count"] != len(unresolved_ids)
        or {r["requirement_id"] for r in coverage["requirements"] if r["status"] == "unresolved"} != unresolved_ids
    ):
        raise ValueError("Plan audit does not match the current candidate or coverage.")
    calls = audit.get("model_calls")
    if not isinstance(calls, list) or not calls or any(
        call.get("provider") != "deepseek" or call.get("request_model") != model
        or call.get("model") != model or _sha256(call["raw_content"]) != call.get("raw_content_sha256")
        for call in calls
    ):
        raise ValueError("Invalid DeepSeek review history.")
    review, errors = _parse_review(calls[-1]["raw_content"])
    if errors or not review:
        raise ValueError("Invalid plan review.")
    _correct_unique_quote_paths(review, paths)
    if (
        audit.get("review") != review or audit.get("review_status") != _review_status(review, [])
        or _validate_quotes(review, paths) or review["overall_status"] == "fail"
        or any(f["severity"] == "blocking" for f in review["findings"])
    ):
        raise ValueError("Plan review is inconsistent or contains blocking findings.")
    pending = unresolved_ids | {r["requirement_id"] for r in review.get("unresolved_requirements", [])}
    known = {r["requirement_id"] for r in coverage["requirements"]}
    if not pending <= known:
        raise ValueError("Unknown requirement in plan review.")
    _check_notes(decision.get("requirements"), pending, paths)
    _check_notes(decision.get("findings"), {str(i) for i in range(len(review["findings"]))}, paths)
    return {
        "decision_sha256": decision_sha256, "audit_sha256": decision["audit_sha256"],
        "input_sha256": source, "reviewer": decision["reviewer"], "requirement_ids": sorted(pending),
        "independent_human_review": False,
    }
