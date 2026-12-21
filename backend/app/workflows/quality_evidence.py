"""Read the same immutable chapter evidence for Arc Review and Book Review."""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from app.workflows.storage import WorkflowRunStorage


QUALITY_DIMENSIONS = (
    "continuity", "character_consistency", "world_consistency", "plot_logic",
    "prose_quality", "pacing", "emotion", "originality", "overall",
)
MINIMUM_OVERALL = 80.0
MINIMUM_DIMENSION = 70.0


@dataclass(frozen=True)
class ChapterQualityEvidence:
    workflow_status: str | None
    decision: str | None
    vector: dict[str, float]
    failures: list[str]
    finding_count: int
    complete: bool
    review_required: bool


def _scores(raw: Any) -> dict[str, float]:
    vector = {}
    if not isinstance(raw, dict):
        return vector
    for key in QUALITY_DIMENSIONS:
        value = raw.get(key)
        if value is None or isinstance(value, bool):
            continue
        try:
            score = float(value)
        except (TypeError, ValueError, OverflowError):
            continue
        if math.isfinite(score) and 0 <= score <= 100:
            # Thresholds apply to the original score, before display rounding.
            vector[key] = score
    return vector


def chapter_quality_evidence(
    storage: WorkflowRunStorage,
    workflow_id: str | None,
    revision_quality: dict[str, Any],
    *,
    allow_archived_arc_scores: bool = False,
) -> ChapterQualityEvidence:
    try:
        run = storage.get_run(workflow_id) if workflow_id else None
    except KeyError:
        run = None
    status = str(run.get("workflow_status") or "") if run else None
    result = (run or {}).get("result")
    valid_run = bool(
        run and status == "completed" and isinstance(result, dict)
        and run.get("execution_status", "succeeded") == "succeeded"
        and run.get("quality_gate_passed", True) is True
    )
    result = result if isinstance(result, dict) else {}
    raw = result.get("committee_report")
    metadata = result.get("metadata") or {}
    requires_committee = (
        raw is not None or bool(result.get("committee_history"))
        or (isinstance(metadata, dict) and bool(metadata.get("production_authorization")))
    )
    if not requires_committee:
        # Archived arc reports may only have a partial revision vector. Book
        # freezing always needs the source Workflow and all seven legacy scores.
        vector = _scores(revision_quality)
        if allow_archived_arc_scores:
            complete = bool(vector) and (run is None or valid_run)
        else:
            required = set(QUALITY_DIMENSIONS) - {"emotion", "originality"}
            complete = valid_run and required.issubset(vector)
        return ChapterQualityEvidence(status, None, vector, [], 0, complete, False)

    report = raw if isinstance(raw, dict) else {}
    vector = _scores(report.get("quality_vector"))
    decision = report.get("decision")
    failures = report.get("critic_failures", [])
    findings = report.get("findings", [])
    hard_failures = report.get("hard_gate_failures", [])
    complete = (
        valid_run and set(QUALITY_DIMENSIONS).issubset(vector)
        and decision in ("pass", "targeted_rewrite", "review_required")
        and all(isinstance(items, list) for items in (failures, findings, hard_failures))
    )
    return ChapterQualityEvidence(
        status, decision if isinstance(decision, str) else None, vector,
        [str(item) for item in failures] if isinstance(failures, list) else [],
        len(findings) if isinstance(findings, list) else 0,
        complete, bool(not complete or decision != "pass" or failures or findings or hard_failures),
    )
