from __future__ import annotations

import json
from typing import Any

from app.agents.manager import AgentManager
from app.agents.schemas import AgentContext
from app.novels.schemas import StoryBibleUpdate
from app.novels.service import NovelProjectService

from .parser import StoryBibleOutputError, parse_story_bible_candidate
from .schemas import (
    StoryBibleAcceptRequest,
    StoryBibleAcceptResult,
    StoryBibleGenerateRequest,
    StoryBibleGenerateResult,
    StoryBibleSourceRevisions,
)


class StoryBibleAcceptanceConflictError(RuntimeError):
    pass


class StoryBibleGenerationService:
    CONTEXT_CHAR_BUDGET = 5000
    OUTPUT_ERROR_CHAR_BUDGET = 1800
    RETRY_MAX_TOKENS = 6500
    _DROP_KEYS = {"created_at", "updated_at"}
    _SCHEMA_DROP_KEYS = {
        "title",
        "description",
        "default",
        "examples",
        "minLength",
        "maxLength",
        "minimum",
        "maximum",
    }

    def __init__(
        self,
        novel_service: NovelProjectService | None = None,
        agent_manager: AgentManager | None = None,
    ) -> None:
        self.novel_service = novel_service or NovelProjectService()
        if agent_manager is None:
            from app.planner.bootstrap import planner_agent_manager

            agent_manager = planner_agent_manager
        self.agent_manager = agent_manager

    @classmethod
    def _compact_value(
        cls,
        value: Any,
        *,
        text_limit: int,
        list_limit: int,
        dict_limit: int,
    ) -> Any:
        if hasattr(value, "model_dump"):
            value = value.model_dump(mode="json")
        if isinstance(value, str):
            return value if len(value) <= text_limit else value[:text_limit] + "..."
        if isinstance(value, list):
            return [
                cls._compact_value(
                    item,
                    text_limit=text_limit,
                    list_limit=list_limit,
                    dict_limit=dict_limit,
                )
                for item in value[:list_limit]
            ]
        if isinstance(value, dict):
            items = [
                (key, item)
                for key, item in value.items()
                if key not in cls._DROP_KEYS
            ][:dict_limit]
            return {
                key: cls._compact_value(
                    item,
                    text_limit=text_limit,
                    list_limit=list_limit,
                    dict_limit=dict_limit,
                )
                for key, item in items
            }
        return value

    @staticmethod
    def _json_chars(value: Any) -> int:
        return len(
            json.dumps(
                value,
                ensure_ascii=False,
                separators=(",", ":"),
            )
        )

    @classmethod
    def _context(cls, project: Any, story_bible: Any) -> dict[str, Any]:
        raw = {
            "project": project,
            "current_story_bible": story_bible,
        }
        for limits in (
            (1200, 24, 32),
            (800, 16, 24),
            (500, 10, 18),
            (300, 6, 14),
            (180, 4, 10),
            (100, 2, 8),
        ):
            compacted = cls._compact_value(
                raw,
                text_limit=limits[0],
                list_limit=limits[1],
                dict_limit=limits[2],
            )
            if cls._json_chars(compacted) <= cls.CONTEXT_CHAR_BUDGET:
                return compacted
        return {"project": {"novel_id": project.novel_id}}

    @classmethod
    def _compact_schema(
        cls,
        value: Any,
        *,
        parent_key: str | None = None,
    ) -> Any:
        if isinstance(value, list):
            return [
                cls._compact_schema(item, parent_key=parent_key)
                for item in value
            ]
        if isinstance(value, dict):
            result = {}
            for key, item in value.items():
                if (
                    parent_key != "properties"
                    and key in cls._SCHEMA_DROP_KEYS
                ):
                    continue
                result[key] = cls._compact_schema(item, parent_key=key)
            return result
        return value

    @classmethod
    def _instruction(
        cls,
        request: StoryBibleGenerateRequest,
        context: dict[str, Any],
    ) -> str:
        payload = {
            "author_instruction": request.instruction,
            "exact_candidate_format": cls._candidate_format(),
            "authoritative_context": context,
        }
        requirements = (
            "Generate one complete Story Bible candidate. Return JSON only. "
            "Use exactly the field names and value shapes shown in "
            "exact_candidate_format; especially timeline items must use "
            "order and event, never epoch and events. "
            "Use concrete Chinese content suitable for long-form fiction. "
            "Keep the candidate complete but bounded: normally 4-6 characters, "
            "2-4 factions, 4-6 locations, 3-5 rules, and 6-10 timeline events. "
            "Keep each prose field to at most two concise sentences and each "
            "string list to at most five items so the closing JSON braces are "
            "always emitted. "
            "Include a coherent world, layered main and supporting characters, "
            "factions, inspectable locations, hard narrative rules, themes, and "
            "a causal timeline. Character objects should use canonical_name, "
            "aliases, role, goal, motivation, fear, flaw, strengths, secret, "
            "relationships, initial_state, arc_direction, and voice when useful. "
            "Do not invent entity_id fields; entity registration happens only "
            "after the author accepts the Story Bible. Preserve confirmed input "
            "and do not claim the candidate was persisted.\n\n"
        )
        return requirements + json.dumps(
            payload,
            ensure_ascii=False,
            separators=(",", ":"),
        )

    @staticmethod
    def _candidate_format() -> dict[str, Any]:
        """A compact, model-facing contract; Pydantic remains authoritative."""
        return {
            "world": {
                "name": "",
                "era": "",
                "premise": "",
                "geography": [],
                "society": [],
                "technology_or_magic": [],
                "history": [],
                "current_tensions": [],
                "atmosphere": "",
                "metadata": {},
            },
            "characters": [
                {
                    "canonical_name": "",
                    "aliases": [],
                    "role": "",
                    "description": "",
                    "goal": "",
                    "motivation": "",
                    "fear": "",
                    "flaw": "",
                    "strengths": [],
                    "secret": "",
                    "relationships": [],
                    "initial_state": "",
                    "arc_direction": "",
                    "voice": "",
                    "metadata": {},
                }
            ],
            "factions": [
                {
                    "name": "",
                    "purpose": "",
                    "agenda": "",
                    "resources": [],
                    "methods": [],
                    "internal_conflict": "",
                    "relationships": [],
                    "metadata": {},
                }
            ],
            "locations": [
                {
                    "name": "",
                    "description": "",
                    "narrative_function": "",
                    "sensory_details": [],
                    "dangers": [],
                    "local_rules": [],
                    "metadata": {},
                }
            ],
            "rules": [
                {
                    "name": "",
                    "description": "",
                    "constraint": "",
                    "consequence": "",
                    "exceptions": [],
                    "metadata": {},
                }
            ],
            "themes": [""],
            "timeline": [
                {
                    "order": 1,
                    "event": "",
                    "location": "",
                    "cause": "",
                    "consequence": "",
                    "participants": [],
                    "public_knowledge": "",
                    "hidden_truth": "",
                    "metadata": {},
                }
            ],
            "metadata": {},
        }

    @classmethod
    def _retry_instruction(
        cls,
        request: StoryBibleGenerateRequest,
        context: dict[str, Any],
        error: StoryBibleOutputError,
        *,
        truncated: bool,
    ) -> str:
        payload = {
            "previous_output_error": str(error)[: cls.OUTPUT_ERROR_CHAR_BUDGET],
            "author_instruction": request.instruction,
            "exact_candidate_format": cls._candidate_format(),
            "authoritative_context": context,
        }
        return (
            "The previous Story Bible output was "
            + ("truncated before completion. " if truncated else "invalid. ")
            + "Regenerate the "
            "candidate from scratch; do not explain or patch the old text. "
            "Return exactly one complete JSON object with valid commas, "
            "double-quoted strings, escaped line breaks, no Markdown, and "
            "exactly the field names/value shapes in exact_candidate_format. "
            "All core sections must be concrete and non-empty. Use no more "
            "than 6 characters, 4 factions, 6 locations, 5 rules, and 10 "
            "timeline events. Limit every prose field to two concise sentences "
            "and every string list to five items. Prefer a shorter complete "
            "object over extra detail, and always emit every closing quote, "
            "bracket, and brace.\n\n"
            + json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        )

    @classmethod
    def _retry_max_tokens(cls, request: StoryBibleGenerateRequest) -> int:
        return max(request.max_tokens or 0, cls.RETRY_MAX_TOKENS)

    def _agent_context(
        self,
        *,
        project: Any,
        novel_id: str,
        request: StoryBibleGenerateRequest,
        instruction: str,
        source_revisions: StoryBibleSourceRevisions,
        attempt: int,
        max_tokens: int | None = None,
    ) -> AgentContext:
        retry = attempt > 1
        return AgentContext(
            user_id=project.user_id,
            novel_id=novel_id,
            instruction=instruction,
            provider=request.provider,
            model=request.model,
            use_memory=request.use_memory,
            use_canon=False,
            task_mode="creative",
            reasoning_effort=("none" if retry else request.reasoning_effort),
            temperature=(0.0 if retry else request.temperature),
            max_tokens=(request.max_tokens if max_tokens is None else max_tokens),
            metadata={
                "generation_target": "story_bible",
                "generation_attempt": attempt,
                "structured_output_retry": retry,
                "source_revisions": source_revisions.model_dump(),
                "persisted": False,
            },
        )

    @staticmethod
    def _source_revisions(project: Any, story_bible: Any) -> StoryBibleSourceRevisions:
        return StoryBibleSourceRevisions(
            project_revision=project.revision,
            story_bible_revision=story_bible.revision,
        )

    async def generate(
        self,
        novel_id: str,
        request: StoryBibleGenerateRequest,
    ) -> StoryBibleGenerateResult:
        project = self.novel_service.get_project(novel_id)
        story_bible = self.novel_service.get_story_bible(novel_id)
        source_revisions = self._source_revisions(project, story_bible)
        authoritative_context = self._context(project, story_bible)
        instruction = self._instruction(request, authoritative_context)
        final_instruction = instruction

        result = await self.agent_manager.execute(
            agent_name="planner",
            context=self._agent_context(
                project=project,
                novel_id=novel_id,
                request=request,
                instruction=instruction,
                source_revisions=source_revisions,
                attempt=1,
            ),
        )
        first_output_error: str | None = None
        first_finish_reason = result.finish_reason
        try:
            candidate = parse_story_bible_candidate(result.content)
        except StoryBibleOutputError as exc:
            first_output_error = str(exc)
            retry_instruction = self._retry_instruction(
                request,
                authoritative_context,
                exc,
                truncated=(
                    result.finish_reason == "length"
                    or "Unterminated string" in str(exc)
                    or "does not contain a JSON object" in str(exc)
                ),
            )
            final_instruction = retry_instruction
            result = await self.agent_manager.execute(
                agent_name="planner",
                context=self._agent_context(
                    project=project,
                    novel_id=novel_id,
                    request=request,
                    instruction=retry_instruction,
                    source_revisions=source_revisions,
                    attempt=2,
                    max_tokens=self._retry_max_tokens(request),
                ),
            )
            try:
                candidate = parse_story_bible_candidate(result.content)
            except StoryBibleOutputError as retry_exc:
                raise StoryBibleOutputError(
                    "Story Bible structured output remained invalid after "
                    "one automatic retry "
                    f"(first_finish_reason={first_finish_reason or 'unknown'}, "
                    f"retry_finish_reason={result.finish_reason or 'unknown'}): "
                    f"{retry_exc}"
                ) from retry_exc
        metadata = dict(result.metadata or {})
        metadata.update(
            {
                "generation_target": "story_bible",
                "generation_attempts": 2 if first_output_error else 1,
                "structured_output_retried": bool(first_output_error),
                "first_finish_reason": first_finish_reason,
                "candidate_validated": True,
                "persisted": False,
                "context_chars": self._json_chars(authoritative_context),
                "prompt_chars": len(final_instruction),
            }
        )
        if first_output_error:
            metadata["first_output_error"] = first_output_error[
                : self.OUTPUT_ERROR_CHAR_BUDGET
            ]
        return StoryBibleGenerateResult(
            candidate=candidate,
            source_revisions=source_revisions,
            provider=result.provider,
            model=result.model,
            finish_reason=result.finish_reason,
            usage=result.usage,
            latency_ms=result.latency_ms,
            metadata=metadata,
            persisted=False,
        )

    def accept(
        self,
        novel_id: str,
        request: StoryBibleAcceptRequest,
    ) -> StoryBibleAcceptResult:
        project = self.novel_service.get_project(novel_id)
        story_bible = self.novel_service.get_story_bible(novel_id)
        actual = self._source_revisions(project, story_bible)
        if actual != request.source_revisions:
            raise StoryBibleAcceptanceConflictError(
                "Story Bible candidate source revisions changed: "
                f"expected={request.source_revisions.model_dump()}, "
                f"actual={actual.model_dump()}"
            )

        accepted = self.novel_service.update_story_bible(
            novel_id,
            StoryBibleUpdate(
                expected_revision=actual.story_bible_revision,
                **request.candidate.model_dump(),
            ),
            expected_project_revision=actual.project_revision,
        )
        return StoryBibleAcceptResult(
            story_bible=accepted,
            source_revisions=actual,
            persisted=True,
        )
