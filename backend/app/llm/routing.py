"""Task-aware routing for the local Qwen model pair.

The application keeps one logical ``qwen_local`` provider while selecting a
model by task.  Fast, high-volume work stays on the 8B model; strategic work
uses the configured larger Q4 model.  Routing metadata is deliberately kept
on the request so the selected model is auditable without exposing prompts.
"""

from __future__ import annotations

from typing import Any, Literal

from app.config.settings import get_settings
from app.llm.schemas import ChatRequest


QwenModelRole = Literal["fast", "strategic"]

_STRATEGIC_STAGES = frozenset({"review", "rewrite", "critic"})
_FAST_STAGES = frozenset({"draft"})
_STRATEGIC_TARGETS = frozenset(
    {
        "story_bible",
        "novel_plan",
        "story_arc",
        "chapter_plan",
        "critic_review",
        "book_revision",
        "key_reversal",
        "turning_point",
        "outline",
        "consistency_check",
    }
)
_FAST_TASKS = frozenset(
    {"memory_extraction", "memory_update", "information_extraction"}
)


def infer_qwen_model_role(metadata: dict[str, Any]) -> QwenModelRole | None:
    """Infer a role from explicit task metadata, without guessing for generic calls."""

    explicit = str(metadata.get("llm_role") or "").strip().lower()
    if explicit in {"fast", "strategic"}:
        return explicit  # type: ignore[return-value]

    consistency_stage = str(metadata.get("consistency_stage") or "").strip()
    if consistency_stage:
        return "strategic"

    planner_target = str(metadata.get("planner_target") or "").strip().lower()
    generation_target = str(
        metadata.get("generation_target") or ""
    ).strip().lower()
    if planner_target in _STRATEGIC_TARGETS or generation_target in _STRATEGIC_TARGETS:
        return "strategic"

    agent = str(
        metadata.get("agent") or metadata.get("agent_name") or ""
    ).strip().lower()
    if agent in {"planner", "review", "rewrite"} or agent.startswith("critic_"):
        return "strategic"

    workflow_stage = str(metadata.get("workflow_stage") or "").strip().lower()
    if workflow_stage in _STRATEGIC_STAGES:
        return "strategic"
    if workflow_stage in _FAST_STAGES:
        return "fast"

    task = str(metadata.get("task") or "").strip().lower()
    if task in _FAST_TASKS:
        return "fast"

    if agent in {"chapter", "novel", "character", "plot", "world"}:
        return "fast"

    return None


def route_qwen_request(
    request: ChatRequest,
    *,
    provider: str | None = None,
) -> tuple[ChatRequest, dict[str, Any]]:
    """Return a model-routed request and auditable routing metadata.

    Explicit role metadata is authoritative for internal task calls.  Generic
    direct provider requests retain their caller-supplied model, preserving
    the existing API behavior for integrations and tests.
    """

    # The manager's selected provider is authoritative.  ``ChatRequest``
    # defaults to DeepSeek, so looking only at the
    # request field could accidentally rewrite a DeepSeek/OpenAI call.
    selected_provider = provider or request.provider
    if selected_provider != "qwen_local":
        return request, {}

    role = infer_qwen_model_role(request.metadata)
    if role is None:
        return request, {}

    settings = get_settings()
    resolved_model = (
        settings.qwen_strategic_model
        if role == "strategic"
        else settings.qwen_model
    )
    routing_metadata = {
        "model_role": role,
        "model_router": "qwen_task_router_v1",
        "requested_model": request.model,
        "resolved_model": resolved_model,
    }
    metadata = dict(request.metadata)
    metadata.update(routing_metadata)
    return request.model_copy(
        update={
            "model": resolved_model,
            "metadata": metadata,
        }
    ), routing_metadata
