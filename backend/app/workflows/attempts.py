"""Attempt accounting shared by orchestration, state reassessment and recovery."""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from typing import Any, Iterable


DEFAULT_CHAPTER_ATTEMPTS = 3


def nonretryable_workflow_blocker(summary: dict[str, Any]) -> str | None:
    reason = summary.get("termination_reason")
    return reason if reason in ("specialist_review_scope_requires_human_review",
                                "length_edit_quality_regression",
                                "continuity_edit_quality_regression") else None


def chapter_generation_attempt_count(
    chapter_runs: list[dict[str, Any]], chapter_number: int,
) -> int:
    """A provider balance stop consumes no generation attempt."""
    return sum(
        max(1, int(item.get("budget_attempts", 1)))
        for item in chapter_runs
        if item.get("chapter_number") == chapter_number
        and item.get("provider_insufficient_balance") is not True
    )


@dataclass(frozen=True)
class LineageAttempts:
    total: int
    charged: int
    active: bool


def job_ledger_sql(conn: sqlite3.Connection) -> tuple[str, str]:
    """Read both standalone workflow stores and queue-backed stores.

    The job counter may have been reset in an older release. Immutable claim
    events supply a lower bound when present. Both queries use r and j aliases.
    """
    columns = {row[1] for row in conn.execute("PRAGMA table_info(workflow_run_jobs)")}
    if not columns:
        jobs = ("(SELECT NULL run_id, NULL attempt_count, NULL queue_status, "
                "NULL idempotency_key, NULL last_error WHERE 0)")
    else:
        optional = ", ".join(name if name in columns else f"NULL AS {name}"
                             for name in ("queue_status", "idempotency_key", "last_error"))
        jobs = f"(SELECT run_id, attempt_count, {optional} FROM workflow_run_jobs)"
    attempts = "MAX(1, COALESCE(j.attempt_count, 0))"
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='workflow_run_events'").fetchone():
        attempts = f"""MAX({attempts}, (SELECT COUNT(*) FROM workflow_run_events e
                       WHERE e.run_id=r.run_id AND e.event_type='run_claimed'))"""
    return jobs, attempts


def balance_stop(reason: str | None, error: str | None) -> bool:
    from app.llm.retry_policy import is_insufficient_balance_error

    return reason == "provider_insufficient_balance" or is_insufficient_balance_error(str(error or ""))


def verify_attempt_lineage(rows: Iterable[sqlite3.Row]) -> None:
    """Every parent chain must terminate at its declared, parentless root."""
    links = {}
    for row in rows:
        key = row["run_id"]
        if not key or key in links:
            raise ValueError("Duplicate or missing workflow attempt ID.")
        links[key] = (row["root_run_id"], row["parent_run_id"])
    verified = set()
    for start, (root, _) in links.items():
        if links.get(root) != (root, None):
            raise ValueError("Chapter workflow attempt root is missing or invalid.")
        key = start
        path = set()
        while key != root:
            if key in path or key not in links or links[key][0] != root:
                raise ValueError("Chapter workflow attempt lineage is broken or cyclic.")
            if key in verified:
                break
            path.add(key)
            key = links[key][1]
        verified.update(path)


def lineage_attempts(
    conn: sqlite3.Connection, run_ids: set[str], *, pending_key: str | None = None,
) -> LineageAttempts:
    """Include every child of the bound roots, counting each physical run once.

    A crash between enqueue and attach can leave the next idempotent job in
    the ledger. Reattaching that exact job does not schedule another attempt.
    """
    if not run_ids:
        return LineageAttempts(0, 0, False)
    jobs, attempts = job_ledger_sql(conn)
    rows = conn.execute(f"""
        SELECT r.run_id, r.root_run_id, r.parent_run_id, r.execution_status, j.queue_status, j.idempotency_key,
               {attempts} AS attempts,
               json_extract(r.result_json, '$.metadata.termination_reason') AS reason,
               COALESCE(NULLIF(json_extract(r.result_json, '$.metadata.error'), ''),
                        NULLIF(r.error, ''), j.last_error, '') AS error
        FROM workflow_runs r LEFT JOIN {jobs} j ON j.run_id=r.run_id
        WHERE r.root_run_id IN (
            SELECT root_run_id FROM workflow_runs WHERE run_id IN (SELECT value FROM json_each(?))
        )
    """, (json.dumps(sorted(run_ids)),)).fetchall()
    found = {row["run_id"] for row in rows}
    if not run_ids.issubset(found):
        raise ValueError("Chapter workflow attempt lineage is missing.")
    verify_attempt_lineage(rows)
    active = False
    total = charged = 0
    for row in rows:
        if pending_key and row["idempotency_key"] == pending_key and row["run_id"] not in run_ids:
            continue
        active |= (row["execution_status"] in {"queued", "running", "retrying", "cancelling"}
                   or row["queue_status"] in {"queued", "running", "retry_wait", "cancelling"})
        total += row["attempts"]
        if not balance_stop(row["reason"], row["error"]):
            charged += row["attempts"]
    return LineageAttempts(total, charged, active)
