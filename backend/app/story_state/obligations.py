from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def registry_proposal_required(obligation: Mapping[str, Any]) -> bool:
    """Require evidence at a legal deadline, never outside its window.

    Legacy callers may supply actionable overdue entries. New grounding keeps
    those historical debts non-actionable and marks the last legal due chapter
    explicitly, so an early-window advisory does not force a premature payoff.
    """
    if obligation.get("current_chapter_actionable", True) is False:
        return False
    issue_type = str(obligation.get("issue_type") or "")
    return issue_type.endswith("_overdue") or (
        issue_type.endswith("_due")
        and obligation.get("proposal_required") is True
    )


def registry_transition_satisfies(
    obligation: Mapping[str, Any], after: str | None,
) -> bool:
    """A deadline must meet its promised transition, not just mention its ID."""
    if not after:
        return False
    issue_type = str(obligation.get("issue_type") or "")
    if issue_type in {
        "thread_resolution_due", "question_resolution_due",
        "thread_resolution_overdue", "question_resolution_overdue",
    }:
        return after in {"resolved", "abandoned"}
    if issue_type in {"foreshadow_payoff_due", "foreshadow_payoff_overdue"}:
        return after in {"paid_off", "abandoned"}
    return True
