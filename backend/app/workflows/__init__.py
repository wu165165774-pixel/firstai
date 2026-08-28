"""Workflow domain exports without eagerly bootstrapping every Agent."""

from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING, Any


_CHAPTER_EXPORTS = {"ChapterWorkflow", "ReviewOutputParseError"}
_COMMITTEE_EXPORTS = {
    "CommitteeCriticScore",
    "CommitteeFinding",
    "CommitteeQualityVector",
    "CommitteeRewriteScope",
    "CommitteeCriticUsage",
    "ReviewCommittee",
    "ReviewCommitteeReport",
}
_GROUNDING_EXPORTS = {
    "ChapterWorkflowGrounding",
    "ChapterWorkflowGroundingConflictError",
    "ChapterWorkflowGroundingNotFoundError",
    "ChapterWorkflowGroundingService",
}
_SCHEMA_EXPORTS = {
    "ChapterWorkflowRequest",
    "ChapterWorkflowResponse",
    "ChapterWorkflowResult",
    "ReviewIssue",
    "ReviewReport",
    "WorkflowStep",
    "WorkflowUsage",
}

if TYPE_CHECKING:
    from app.workflows.chapter_workflow import (
        ChapterWorkflow,
        ReviewOutputParseError,
    )
    from app.workflows.grounding import (
        ChapterWorkflowGrounding,
        ChapterWorkflowGroundingConflictError,
        ChapterWorkflowGroundingNotFoundError,
        ChapterWorkflowGroundingService,
    )
    from app.workflows.committee import (
        CommitteeCriticScore,
        CommitteeFinding,
        CommitteeQualityVector,
        CommitteeRewriteScope,
        CommitteeCriticUsage,
        ReviewCommittee,
        ReviewCommitteeReport,
    )
    from app.workflows.schemas import (
        ChapterWorkflowRequest,
        ChapterWorkflowResponse,
        ChapterWorkflowResult,
        ReviewIssue,
        ReviewReport,
        WorkflowStep,
        WorkflowUsage,
    )


def __getattr__(name: str) -> Any:
    if name in _CHAPTER_EXPORTS:
        return getattr(import_module(".chapter_workflow", __name__), name)
    if name in _GROUNDING_EXPORTS:
        return getattr(import_module(".grounding", __name__), name)
    if name in _COMMITTEE_EXPORTS:
        return getattr(import_module(".committee", __name__), name)
    if name in _SCHEMA_EXPORTS:
        return getattr(import_module(".schemas", __name__), name)
    if name == "chapter_workflow":
        from app.agents.bootstrap import agent_manager

        workflow_class = getattr(
            import_module(".chapter_workflow", __name__),
            "ChapterWorkflow",
        )
        instance = workflow_class(agent_manager)
        globals()[name] = instance
        return instance
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "ChapterWorkflow",
    "CommitteeFinding",
    "CommitteeCriticScore",
    "CommitteeQualityVector",
    "CommitteeRewriteScope",
    "CommitteeCriticUsage",
    "ChapterWorkflowGrounding",
    "ChapterWorkflowGroundingConflictError",
    "ChapterWorkflowGroundingNotFoundError",
    "ChapterWorkflowGroundingService",
    "ChapterWorkflowRequest",
    "ChapterWorkflowResponse",
    "ChapterWorkflowResult",
    "ReviewIssue",
    "ReviewOutputParseError",
    "ReviewCommittee",
    "ReviewCommitteeReport",
    "ReviewReport",
    "WorkflowStep",
    "WorkflowUsage",
    "chapter_workflow",
]
