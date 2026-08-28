from __future__ import annotations

import json
from typing import Any

from app.agents.manager import AgentManager
from app.agents.schemas import AgentContext
from app.novels.schemas import (
    ChapterPlan,
    ChapterPlanCreate,
    NovelPlan,
    NovelPlanUpdate,
    NovelProject,
    StoryArc,
    StoryArcCreate,
    StoryBible,
    normalize_entity_name,
)
from app.novels.service import NovelProjectService
from app.novels.storage import NovelEntityReferenceError

from .parser import (
    PlannerOutputError,
    candidate_model,
    parse_candidate,
)
from .schemas import (
    ChapterPlanCandidate,
    PlannerAcceptRequest,
    PlannerAcceptResult,
    PlannerGenerateRequest,
    PlannerGenerateResult,
    PlannerSourceRevisions,
    NovelPlanCandidate,
    StoryArcCandidate,
)


class PlannerSourceStaleError(RuntimeError):
    pass


class PlannerCoordinateError(ValueError):
    pass


class PlannerAcceptanceConflictError(RuntimeError):
    pass


class PlannerService:
    CONTEXT_CHAR_BUDGET = 3600
    OUTPUT_ERROR_CHAR_BUDGET = 1800
    RETRY_MAX_TOKENS = {
        "novel_plan": 5000,
        "story_arc": 3600,
        "chapter_plan": 3200,
    }
    STORY_ARC_INDEX_LIMIT = 24
    NEARBY_CHAPTER_LIMIT = 12

    _CONTEXT_DROP_KEYS = {
        "metadata",
        "created_at",
        "updated_at",
        "is_stale",
    }

    _CONTEXT_PRIORITY_KEYS = (
        "novel_id",
        "arc_id",
        "chapter_plan_id",
        "beat_id",
        "turning_point_id",
        "character_id",
        "entity_id",
        "canonical_name",
        "aliases",
        "canonical_entities",
        "volume_number",
        "arc_number",
        "chapter_number",
        "order",
        "revision",
        "story_bible_revision",
        "source_project_revision",
        "source_story_bible_revision",
        "source_novel_plan_revision",
        "source_story_arc_revision",
        "title",
    )

    _SCHEMA_DROP_KEYS = {
        "title",
        "description",
        "default",
        "examples",
        "minLength",
        "maxLength",
        "minimum",
        "maximum",
        "exclusiveMinimum",
        "exclusiveMaximum",
    }

    def __init__(
        self,
        novel_service: NovelProjectService | None = None,
        agent_manager: AgentManager | None = None,
    ) -> None:
        self.novel_service = novel_service or NovelProjectService()

        if agent_manager is None:
            from .bootstrap import planner_agent_manager

            agent_manager = planner_agent_manager

        self.agent_manager = agent_manager

    @staticmethod
    def _dump_model(value: Any) -> Any:
        if hasattr(value, "model_dump"):
            return value.model_dump(mode="json")
        return value

    @classmethod
    def _compact_value(
        cls,
        value: Any,
        *,
        text_limit: int,
        list_limit: int,
        dict_limit: int,
    ) -> Any:
        value = cls._dump_model(value)

        if isinstance(value, str):
            if len(value) <= text_limit:
                return value
            return value[:text_limit].rstrip() + "…"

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
            result: dict[str, Any] = {}
            items = [
                (key, item)
                for key, item in value.items()
                if key not in cls._CONTEXT_DROP_KEYS
            ]
            priority = {
                key
                for key, _ in items
                if key in cls._CONTEXT_PRIORITY_KEYS
            }
            regular_slots = max(
                0,
                dict_limit - len(priority),
            )
            regular = [
                key
                for key, _ in items
                if key not in priority
            ]
            selected = priority | set(
                regular[:regular_slots]
            )

            for key, item in items:
                if key not in selected:
                    continue

                result[key] = cls._compact_value(
                    item,
                    text_limit=text_limit,
                    list_limit=list_limit,
                    dict_limit=dict_limit,
                )

            return result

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
    def _fit_value_to_budget(
        cls,
        value: Any,
        budget: int,
    ) -> Any:
        if cls._json_chars(value) <= budget:
            return value

        if isinstance(value, str):
            if budget < 2:
                return ""

            low = 0
            high = len(value)
            fitted = ""

            while low <= high:
                middle = (low + high) // 2
                candidate = value[:middle].rstrip()

                if middle < len(value):
                    candidate += "…"

                if cls._json_chars(candidate) <= budget:
                    fitted = candidate
                    low = middle + 1
                else:
                    high = middle - 1

            return fitted

        if isinstance(value, list):
            result: list[Any] = []

            for item in value:
                separator_chars = 1 if result else 0
                available = (
                    budget
                    - cls._json_chars(result)
                    - separator_chars
                )

                if available <= 0:
                    break

                fitted = cls._fit_value_to_budget(
                    item,
                    available,
                )

                if cls._json_chars(fitted) > available:
                    break

                result.append(fitted)

            return result

        if isinstance(value, dict):
            result: dict[str, Any] = {}
            priority_order = {
                key: index
                for index, key in enumerate(
                    cls._CONTEXT_PRIORITY_KEYS
                )
            }
            items = list(value.items())
            items.sort(
                key=lambda item: priority_order.get(
                    item[0],
                    len(priority_order),
                )
            )

            for key, item in items:
                separator_chars = 1 if result else 0
                key_chars = cls._json_chars(key)
                available = (
                    budget
                    - cls._json_chars(result)
                    - separator_chars
                    - key_chars
                    - 1
                )

                if available <= 0:
                    continue

                fitted = cls._fit_value_to_budget(
                    item,
                    available,
                )

                if cls._json_chars(fitted) > available:
                    continue

                result[key] = fitted

            return result

        return value

    @classmethod
    def _hard_fit_context(
        cls,
        context: dict[str, Any],
    ) -> dict[str, Any]:
        if not context:
            return {}

        shell = {
            key: {}
            for key in context
        }
        shell_value_chars = 2 * len(shell)
        structural_chars = (
            cls._json_chars(shell)
            - shell_value_chars
        )
        available = (
            cls.CONTEXT_CHAR_BUDGET
            - structural_chars
        )

        if available < shell_value_chars:
            return {}

        per_section, remainder = divmod(
            available,
            len(context),
        )
        result: dict[str, Any] = {}

        for index, (key, value) in enumerate(
            context.items()
        ):
            section_budget = per_section + (
                1 if index < remainder else 0
            )
            result[key] = cls._fit_value_to_budget(
                value,
                section_budget,
            )

        if cls._json_chars(result) > cls.CONTEXT_CHAR_BUDGET:
            return {}

        return result

    @classmethod
    def _fit_context(
        cls,
        context: dict[str, Any],
    ) -> dict[str, Any]:
        passes = (
            (900, 12, 24),
            (650, 10, 20),
            (450, 8, 16),
            (300, 6, 14),
            (220, 5, 12),
            (160, 4, 10),
            (100, 3, 8),
            (64, 2, 6),
        )

        compacted: dict[str, Any] = {}

        for text_limit, list_limit, dict_limit in passes:
            compacted = cls._compact_value(
                context,
                text_limit=text_limit,
                list_limit=list_limit,
                dict_limit=dict_limit,
            )

            if (
                cls._json_chars(compacted)
                <= cls.CONTEXT_CHAR_BUDGET
            ):
                return compacted

        return cls._hard_fit_context(compacted)

    @classmethod
    def _compact_schema(
        cls,
        value: Any,
        *,
        parent_key: str | None = None,
    ) -> Any:
        if isinstance(value, list):
            return [
                cls._compact_schema(
                    item,
                    parent_key=parent_key,
                )
                for item in value
            ]

        if isinstance(value, dict):
            result: dict[str, Any] = {}

            for key, item in value.items():
                if (
                    parent_key != "properties"
                    and key in cls._SCHEMA_DROP_KEYS
                ):
                    continue

                result[key] = cls._compact_schema(
                    item,
                    parent_key=key,
                )

            return result

        return value

    @staticmethod
    def _story_arc_index_item(
        arc: StoryArc,
    ) -> dict[str, Any]:
        return {
            "arc_id": arc.arc_id,
            "volume_number": arc.volume_number,
            "arc_number": arc.arc_number,
            "title": arc.title,
            "objective": arc.objective,
            "summary": arc.summary,
            "target_chapter_start": arc.target_chapter_start,
            "target_chapter_end": arc.target_chapter_end,
        }

    @staticmethod
    def _chapter_index_item(
        chapter: ChapterPlan,
    ) -> dict[str, Any]:
        return {
            "chapter_plan_id": chapter.chapter_plan_id,
            "arc_id": chapter.arc_id,
            "volume_number": chapter.volume_number,
            "arc_number": chapter.arc_number,
            "chapter_number": chapter.chapter_number,
            "title": chapter.title,
            "objective": chapter.objective,
            "summary": chapter.summary,
            "pov_character_id": chapter.pov_character_id,
            "pov_character_name": chapter.pov_character_name,
            "hook": chapter.hook,
        }

    @classmethod
    def _nearby_chapters(
        cls,
        chapters: list[ChapterPlan],
        chapter_number: int,
    ) -> list[dict[str, Any]]:
        nearest = sorted(
            chapters,
            key=lambda item: (
                abs(item.chapter_number - chapter_number),
                item.chapter_number,
            ),
        )[: cls.NEARBY_CHAPTER_LIMIT]

        nearest.sort(
            key=lambda item: item.chapter_number
        )

        return [
            cls._chapter_index_item(item)
            for item in nearest
        ]

    def _story_bible_context(
        self,
        novel_id: str,
        bible: StoryBible,
    ) -> dict[str, Any]:
        context = self._dump_model(bible)
        entities = self.novel_service.list_entities(
            novel_id,
            limit=64,
        )
        if entities:
            context["canonical_entities"] = [
                {
                    "entity_id": entity.entity_id,
                    "entity_type": entity.entity_type,
                    "canonical_name": entity.canonical_name,
                    "aliases": entity.aliases,
                    "description": entity.description,
                }
                for entity in entities
            ]
        return context

    def _build_context(
        self,
        novel_id: str,
        request: PlannerGenerateRequest,
        *,
        story_bible_candidate: Any | None = None,
        novel_plan_candidate: NovelPlanCandidate | None = None,
        existing_story_arc_candidates: list[Any] | None = None,
        story_arc_candidate: StoryArcCandidate | None = None,
        nearby_chapter_plan_candidates: list[Any] | None = None,
    ) -> tuple[
        NovelProject,
        StoryBible,
        NovelPlan,
        StoryArc | None,
        dict[str, Any],
    ]:
        project = self.novel_service.get_project(novel_id)
        bible = self.novel_service.get_story_bible(novel_id)
        plan = self.novel_service.get_novel_plan(novel_id)
        candidate_story_arc_context = (
            request.target == "story_arc"
            and story_bible_candidate is not None
            and novel_plan_candidate is not None
        )
        candidate_chapter_context = (
            request.target == "chapter_plan"
            and story_bible_candidate is not None
            and novel_plan_candidate is not None
            and story_arc_candidate is not None
        )
        if story_bible_candidate is not None and (
            request.target != "novel_plan"
            and not candidate_story_arc_context
            and not candidate_chapter_context
        ):
            raise PlannerCoordinateError(
                "Story Bible candidate context requires novel_plan "
                "generation or paired Story Arc candidate context."
            )
        if novel_plan_candidate is not None and not (
            candidate_story_arc_context or candidate_chapter_context
        ):
            raise PlannerCoordinateError(
                "Novel Plan candidate context is only supported for "
                "Story Arc generation with Story Bible candidate context."
            )
        if existing_story_arc_candidates and not candidate_story_arc_context:
            raise PlannerCoordinateError(
                "Story Arc candidate index requires paired Blueprint "
                "candidate context."
            )
        if story_arc_candidate is not None and not candidate_chapter_context:
            raise PlannerCoordinateError(
                "Story Arc candidate context is only supported for "
                "Chapter Plan generation with paired Blueprint context."
            )
        if nearby_chapter_plan_candidates and not candidate_chapter_context:
            raise PlannerCoordinateError(
                "Chapter candidate index requires paired Blueprint "
                "candidate context."
            )
        bible_context = (
            self._dump_model(story_bible_candidate)
            if story_bible_candidate is not None
            else self._story_bible_context(
                novel_id,
                bible,
            )
        )

        selected_arc: StoryArc | None = None

        if (
            request.target in {"story_arc", "chapter_plan"}
            and not candidate_story_arc_context
            and not candidate_chapter_context
        ):
            if plan.is_stale:
                raise PlannerSourceStaleError(
                    "Novel Plan is stale; refresh Novel Plan before "
                    f"generating {request.target}."
                )

        if request.target == "novel_plan":
            context = {
                "project": self._dump_model(project),
                (
                    "story_bible_candidate"
                    if story_bible_candidate is not None
                    else "story_bible"
                ): bible_context,
                "current_novel_plan": self._dump_model(plan),
            }

        elif request.target == "story_arc":
            arcs = (
                list(existing_story_arc_candidates or [])
                if candidate_story_arc_context
                else self.novel_service.list_story_arcs(
                    novel_id,
                    limit=self.STORY_ARC_INDEX_LIMIT,
                )
            )

            context = {
                "project": self._dump_model(project),
                (
                    "story_bible_candidate"
                    if candidate_story_arc_context
                    else "story_bible"
                ): bible_context,
                (
                    "novel_plan_candidate"
                    if candidate_story_arc_context
                    else "novel_plan"
                ): self._dump_model(
                    novel_plan_candidate
                    if candidate_story_arc_context
                    else plan
                ),
                (
                    "existing_story_arc_candidates"
                    if candidate_story_arc_context
                    else "existing_story_arcs"
                ): (
                    [self._dump_model(item) for item in arcs]
                    if candidate_story_arc_context
                    else [
                        self._story_arc_index_item(item)
                        for item in arcs
                    ]
                ),
            }

        else:
            assert request.target == "chapter_plan"
            assert request.arc_id is not None
            assert request.chapter_number is not None

            if candidate_chapter_context:
                context = {
                    "project": self._dump_model(project),
                    "story_bible_candidate": bible_context,
                    "novel_plan_candidate": self._dump_model(
                        novel_plan_candidate
                    ),
                    "selected_story_arc_candidate": self._dump_model(
                        story_arc_candidate
                    ),
                    "nearby_chapter_plan_candidates": [
                        self._dump_model(item)
                        for item in list(
                            nearby_chapter_plan_candidates or []
                        )[-self.NEARBY_CHAPTER_LIMIT :]
                    ],
                }
            else:
                selected_arc = self.novel_service.get_story_arc(
                    novel_id,
                    request.arc_id,
                )

                if selected_arc.is_stale:
                    raise PlannerSourceStaleError(
                        "Story Arc is stale; refresh Story Arc before "
                        "generating chapter_plan."
                    )

                chapters = self.novel_service.list_chapter_plans(
                    novel_id,
                    limit=500,
                )

                context = {
                    "project": self._dump_model(project),
                    "story_bible": bible_context,
                    "novel_plan": self._dump_model(plan),
                    "selected_story_arc": self._dump_model(
                        selected_arc
                    ),
                    "nearby_chapter_plans": self._nearby_chapters(
                        chapters,
                        request.chapter_number,
                    ),
                }

        context = self._fit_context(context)

        return (
            project,
            bible,
            plan,
            selected_arc,
            context,
        )

    @staticmethod
    def _validate_candidate_story_arc_references(
        candidate: StoryArcCandidate,
        story_bible_candidate: Any,
        novel_plan_candidate: NovelPlanCandidate,
    ) -> None:
        lookup: dict[str, str] = {}
        for character in story_bible_candidate.characters:
            canonical = normalize_entity_name(character.canonical_name)
            for reference in (
                character.canonical_name,
                *character.aliases,
            ):
                normalized = normalize_entity_name(reference)
                if normalized:
                    lookup[normalized] = canonical
        for arc in novel_plan_candidate.character_arcs:
            canonical = (
                lookup.get(normalize_entity_name(arc.character_name))
                or lookup.get(normalize_entity_name(arc.character_id))
            )
            if canonical is None:
                raise PlannerOutputError(
                    "Novel Plan candidate character cannot be resolved "
                    f"against Story Bible candidate: {arc.character_id}"
                )
            lookup[normalize_entity_name(arc.character_id)] = canonical
            if arc.character_name:
                lookup[normalize_entity_name(arc.character_name)] = canonical

        def resolve(reference: str, source: str) -> str:
            canonical = lookup.get(normalize_entity_name(reference))
            if canonical is None:
                raise PlannerOutputError(
                    "Story Arc candidate contains an invalid Blueprint "
                    f"character reference: source={source}, "
                    f"reference={reference}"
                )
            return canonical

        for index, progression in enumerate(
            candidate.character_progression
        ):
            canonical = resolve(
                progression.character_id,
                f"character_progression[{index}].character_id",
            )
            if progression.character_name:
                named = resolve(
                    progression.character_name,
                    f"character_progression[{index}].character_name",
                )
                if named != canonical:
                    raise PlannerOutputError(
                        "Story Arc candidate character ID/name conflict: "
                        f"character_progression[{index}]"
                    )
        for beat_index, turning_point in enumerate(
            candidate.turning_points
        ):
            for entity_index, character_id in enumerate(
                turning_point.character_ids
            ):
                resolve(
                    character_id,
                    "turning_points"
                    f"[{beat_index}].character_ids[{entity_index}]",
                )

    @staticmethod
    def _validate_candidate_chapter_references(
        candidate: ChapterPlanCandidate,
        story_bible_candidate: Any,
        novel_plan_candidate: NovelPlanCandidate,
    ) -> None:
        characters: dict[str, str] = {}
        locations: set[str] = set()
        for character in story_bible_candidate.characters:
            canonical = normalize_entity_name(character.canonical_name)
            for reference in (
                character.canonical_name,
                *character.aliases,
            ):
                normalized = normalize_entity_name(reference)
                if normalized:
                    characters[normalized] = canonical
        for location in story_bible_candidate.locations:
            for reference in (location.name,):
                normalized = normalize_entity_name(reference)
                if normalized:
                    locations.add(normalized)
        for arc in novel_plan_candidate.character_arcs:
            canonical = (
                characters.get(normalize_entity_name(arc.character_name))
                or characters.get(normalize_entity_name(arc.character_id))
            )
            if canonical is None:
                raise PlannerOutputError(
                    "Novel Plan candidate character cannot be resolved "
                    f"against Story Bible candidate: {arc.character_id}"
                )
            characters[normalize_entity_name(arc.character_id)] = canonical
            if arc.character_name:
                characters[
                    normalize_entity_name(arc.character_name)
                ] = canonical

        def require_character(reference: str, source: str) -> None:
            if normalize_entity_name(reference) not in characters:
                raise PlannerOutputError(
                    "Chapter Plan candidate contains an invalid Blueprint "
                    f"character reference: source={source}, "
                    f"reference={reference}"
                )

        if candidate.pov_character_id:
            require_character(
                candidate.pov_character_id,
                "pov_character_id",
            )
            if candidate.pov_character_name:
                require_character(
                    candidate.pov_character_name,
                    "pov_character_name",
                )
        for beat_index, beat in enumerate(candidate.scene_beats):
            for entity_index, character_id in enumerate(
                beat.character_ids
            ):
                require_character(
                    character_id,
                    "scene_beats"
                    f"[{beat_index}].character_ids[{entity_index}]",
                )
            if (
                beat.location_id
                and normalize_entity_name(beat.location_id) not in locations
            ):
                raise PlannerOutputError(
                    "Chapter Plan candidate contains an invalid Blueprint "
                    f"location reference: scene_beats[{beat_index}]."
                    f"location_id={beat.location_id}"
                )

    @staticmethod
    def _source_revisions(
        project: NovelProject,
        bible: StoryBible,
        plan: NovelPlan,
        selected_arc: StoryArc | None,
    ) -> PlannerSourceRevisions:
        return PlannerSourceRevisions(
            project_revision=project.revision,
            story_bible_revision=bible.revision,
            novel_plan_revision=plan.revision,
            story_arc_revision=(
                selected_arc.revision
                if selected_arc is not None
                else None
            ),
        )

    @staticmethod
    def _assert_acceptance_sources(
        expected: PlannerSourceRevisions,
        actual: PlannerSourceRevisions,
    ) -> None:
        if expected == actual:
            return

        mismatches = []
        for field in (
            "project_revision",
            "story_bible_revision",
            "novel_plan_revision",
            "story_arc_revision",
        ):
            expected_value = getattr(expected, field)
            actual_value = getattr(actual, field)
            if expected_value != actual_value:
                mismatches.append(
                    f"{field}: expected={expected_value}, "
                    f"actual={actual_value}"
                )

        raise PlannerAcceptanceConflictError(
            "Planner candidate source revisions changed; "
            + "; ".join(mismatches)
        )

    def _acceptance_sources(
        self,
        novel_id: str,
        request: PlannerAcceptRequest,
    ) -> tuple[
        NovelProject,
        StoryBible,
        NovelPlan,
        StoryArc | None,
        PlannerSourceRevisions,
    ]:
        project = self.novel_service.get_project(novel_id)
        bible = self.novel_service.get_story_bible(novel_id)
        plan = self.novel_service.get_novel_plan(novel_id)
        selected_arc: StoryArc | None = None

        if request.target in {"story_arc", "chapter_plan"}:
            if plan.is_stale:
                raise PlannerSourceStaleError(
                    "Novel Plan is stale; refresh Novel Plan before "
                    f"accepting {request.target}."
                )

        if request.target == "chapter_plan":
            assert request.arc_id is not None
            selected_arc = self.novel_service.get_story_arc(
                novel_id,
                request.arc_id,
            )
            if selected_arc.is_stale:
                raise PlannerSourceStaleError(
                    "Story Arc is stale; refresh Story Arc before "
                    "accepting chapter_plan."
                )

        actual = self._source_revisions(
            project,
            bible,
            plan,
            selected_arc,
        )
        self._assert_acceptance_sources(
            request.source_revisions,
            actual,
        )

        return project, bible, plan, selected_arc, actual

    @staticmethod
    def _fixed_coordinates(
        request: PlannerGenerateRequest,
    ) -> dict[str, Any]:
        if request.target == "story_arc":
            return {
                "volume_number": request.volume_number,
                "arc_number": request.arc_number,
            }

        if request.target == "chapter_plan":
            return {
                "arc_id": request.arc_id,
                "chapter_number": request.chapter_number,
            }

        return {}

    def _instruction(
        self,
        request: PlannerGenerateRequest,
        context: dict[str, Any],
    ) -> str:
        model = candidate_model(request.target)
        schema = self._compact_schema(
            model.model_json_schema()
        )

        payload = {
            "target": request.target,
            "author_instruction": request.instruction,
            "fixed_coordinates": self._fixed_coordinates(request),
            "output_limits": {
                "novel_plan": (
                    "8-12 main plot beats, 3-6 character arcs, "
                    "2-5 volume plans"
                ),
                "story_arc": (
                    "at most 6 turning points and 6 character "
                    "progression entries"
                ),
                "chapter_plan": (
                    "at most 8 scene beats and 6 continuity "
                    "dependencies"
                ),
            }[request.target]
            + "; at most two concise sentences per prose field and five "
            "items per string list; prefer complete JSON over extra detail",
            "candidate_json_schema": schema,
            "authoritative_context": context,
        }
        if (
            request.target == "novel_plan"
            and "story_bible_candidate" in context
        ):
            payload["character_reference_policy"] = (
                "Use each Story Bible candidate canonical_name exactly as "
                "character_id and character_name; use the same exact names "
                "in main_plot.character_ids. The acceptance boundary will "
                "replace them with registered entity IDs."
            )
        if (
            request.target == "story_arc"
            and "novel_plan_candidate" in context
        ):
            payload["character_reference_policy"] = (
                "Use character_id values exactly as provided by "
                "novel_plan_candidate.character_arcs and matching Story "
                "Bible candidate names. Do not invent entity IDs."
            )
        if (
            request.target == "chapter_plan"
            and "selected_story_arc_candidate" in context
        ):
            payload["candidate_reference_policy"] = (
                "Preserve fixed arc_id and chapter_number. Use character "
                "references from novel_plan_candidate and location names "
                "from story_bible_candidate exactly; do not invent entity "
                "IDs."
            )

        return (
            "Generate one planning candidate from the following "
            "request. Return exactly one complete JSON object only.\n\n"
            + json.dumps(
                payload,
                ensure_ascii=False,
                separators=(",", ":"),
            )
        )

    @classmethod
    def _retry_instruction(
        cls,
        request: PlannerGenerateRequest,
        context: dict[str, Any],
        error: PlannerOutputError,
        *,
        truncated: bool,
    ) -> str:
        model = candidate_model(request.target)
        schema = cls._compact_schema(model.model_json_schema())
        payload = {
            "target": request.target,
            "author_instruction": request.instruction,
            "fixed_coordinates": cls._fixed_coordinates(request),
            "candidate_json_schema": schema,
            "authoritative_context": context,
            "previous_output_error": str(error)[
                : cls.OUTPUT_ERROR_CHAR_BUDGET
            ],
        }
        if (
            request.target == "novel_plan"
            and "story_bible_candidate" in context
        ):
            payload["character_reference_policy"] = (
                "Use each Story Bible candidate canonical_name exactly as "
                "character_id and character_name; use the same exact names "
                "in main_plot.character_ids. The acceptance boundary will "
                "replace them with registered entity IDs."
            )
        if (
            request.target == "story_arc"
            and "novel_plan_candidate" in context
        ):
            payload["character_reference_policy"] = (
                "Use character_id values exactly as provided by "
                "novel_plan_candidate.character_arcs and matching Story "
                "Bible candidate names. Do not invent entity IDs."
            )
        if (
            request.target == "chapter_plan"
            and "selected_story_arc_candidate" in context
        ):
            payload["candidate_reference_policy"] = (
                "Preserve fixed arc_id and chapter_number. Use character "
                "references from novel_plan_candidate and location names "
                "from story_bible_candidate exactly; do not invent entity "
                "IDs."
            )
        target_limits = {
            "novel_plan": (
                "Use 8-12 main plot beats, 3-6 character arcs, and "
                "2-5 volume plans."
            ),
            "story_arc": (
                "Use no more than 6 turning points and 6 character "
                "progression entries."
            ),
            "chapter_plan": (
                "Use no more than 8 scene beats and 6 continuity "
                "dependencies."
            ),
        }
        return (
            "The previous Planner output was "
            + ("truncated before completion. " if truncated else "invalid. ")
            + "Regenerate this candidate from scratch; do not explain, "
            "repair, or continue the previous output. Return exactly one "
            "complete JSON object matching candidate_json_schema. Output "
            "JSON only, with valid commas, double-quoted strings, escaped "
            "line breaks, and every quote, bracket, and brace closed. "
            + target_limits[request.target]
            + " Limit every prose field to two concise sentences and every "
            "string list to five items. Prefer a shorter complete object "
            "over extra detail. Preserve all fixed coordinates exactly.\n\n"
            + json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        )

    @classmethod
    def _retry_max_tokens(
        cls,
        request: PlannerGenerateRequest,
    ) -> int:
        return max(
            request.max_tokens or 0,
            cls.RETRY_MAX_TOKENS[request.target],
        )

    @staticmethod
    def _agent_context(
        *,
        project: NovelProject,
        novel_id: str,
        request: PlannerGenerateRequest,
        instruction: str,
        source_revisions: PlannerSourceRevisions,
        authoritative_context: dict[str, Any],
        attempt: int,
        story_bible_context: str = "authoritative",
        max_tokens: int | None = None,
    ) -> AgentContext:
        retry = attempt > 1
        context_chars = len(
            json.dumps(
                authoritative_context,
                ensure_ascii=False,
                separators=(",", ":"),
            )
        )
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
            max_tokens=(
                request.max_tokens
                if max_tokens is None
                else max_tokens
            ),
            metadata={
                "planner_target": request.target,
                "planner_generation_attempt": attempt,
                "planner_structured_output_retry": retry,
                "planner_source_revisions": source_revisions.model_dump(),
                "planner_persisted": False,
                "planner_context_mode": "target_aware_compact",
                "planner_context_chars": context_chars,
                "planner_prompt_chars": len(instruction),
                "planner_story_bible_context": story_bible_context,
            },
        )

    @staticmethod
    def _validate_fixed_coordinates(
        request: PlannerGenerateRequest,
        candidate: Any,
    ) -> None:
        if request.target == "story_arc":
            if not isinstance(candidate, StoryArcCandidate):
                raise PlannerCoordinateError(
                    "Unexpected story_arc candidate type."
                )

            if (
                candidate.volume_number != request.volume_number
                or candidate.arc_number != request.arc_number
            ):
                raise PlannerCoordinateError(
                    "Planner changed fixed Story Arc coordinates."
                )

        if request.target == "chapter_plan":
            if not isinstance(candidate, ChapterPlanCandidate):
                raise PlannerCoordinateError(
                    "Unexpected chapter_plan candidate type."
                )

            if (
                candidate.arc_id != request.arc_id
                or candidate.chapter_number != request.chapter_number
            ):
                raise PlannerCoordinateError(
                    "Planner changed fixed Chapter Plan coordinates."
                )

    async def generate(
        self,
        novel_id: str,
        request: PlannerGenerateRequest,
        *,
        story_bible_candidate: Any | None = None,
        novel_plan_candidate: NovelPlanCandidate | None = None,
        existing_story_arc_candidates: list[Any] | None = None,
        story_arc_candidate: StoryArcCandidate | None = None,
        nearby_chapter_plan_candidates: list[Any] | None = None,
    ) -> PlannerGenerateResult:
        (
            project,
            bible,
            plan,
            selected_arc,
            authoritative_context,
        ) = self._build_context(
            novel_id,
            request,
            story_bible_candidate=story_bible_candidate,
            novel_plan_candidate=novel_plan_candidate,
            existing_story_arc_candidates=(
                existing_story_arc_candidates
            ),
            story_arc_candidate=story_arc_candidate,
            nearby_chapter_plan_candidates=(
                nearby_chapter_plan_candidates
            ),
        )

        source_revisions = self._source_revisions(
            project,
            bible,
            plan,
            selected_arc,
        )

        instruction = self._instruction(
            request,
            authoritative_context,
        )

        result = await self.agent_manager.execute(
            agent_name="planner",
            context=self._agent_context(
                project=project,
                novel_id=novel_id,
                request=request,
                instruction=instruction,
                source_revisions=source_revisions,
                authoritative_context=authoritative_context,
                attempt=1,
                story_bible_context=(
                    "candidate"
                    if story_bible_candidate is not None
                    else "authoritative"
                ),
            ),
        )

        first_output_error: str | None = None
        first_finish_reason = result.finish_reason
        final_instruction = instruction
        try:
            candidate = parse_candidate(request.target, result.content)
        except PlannerOutputError as exc:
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
                    authoritative_context=authoritative_context,
                    attempt=2,
                    story_bible_context=(
                        "candidate"
                        if story_bible_candidate is not None
                        else "authoritative"
                    ),
                    max_tokens=self._retry_max_tokens(request),
                ),
            )
            try:
                candidate = parse_candidate(request.target, result.content)
            except PlannerOutputError as retry_exc:
                raise PlannerOutputError(
                    "Planner structured output remained invalid after "
                    "one automatic retry "
                    f"(first_finish_reason={first_finish_reason or 'unknown'}, "
                    f"retry_finish_reason={result.finish_reason or 'unknown'}): "
                    f"{retry_exc}"
                ) from retry_exc

        self._validate_fixed_coordinates(
            request,
            candidate,
        )

        if (
            request.target == "story_arc"
            and story_bible_candidate is not None
            and novel_plan_candidate is not None
        ):
            assert isinstance(candidate, StoryArcCandidate)
            self._validate_candidate_story_arc_references(
                candidate,
                story_bible_candidate,
                novel_plan_candidate,
            )
        elif (
            request.target == "chapter_plan"
            and story_bible_candidate is not None
            and novel_plan_candidate is not None
            and story_arc_candidate is not None
        ):
            assert isinstance(candidate, ChapterPlanCandidate)
            self._validate_candidate_chapter_references(
                candidate,
                story_bible_candidate,
                novel_plan_candidate,
            )
        else:
            try:
                self.novel_service.validate_planning_entity_references(
                    novel_id,
                    request.target,
                    candidate,
                )
            except NovelEntityReferenceError as exc:
                raise PlannerOutputError(
                    "Planner candidate contains an invalid canonical "
                    f"entity reference: {exc}"
                ) from exc

        metadata = dict(result.metadata or {})
        metadata.update(
            {
                "planner_target": request.target,
                "candidate_validated": True,
                "canonical_references_validated": True,
                "persisted": False,
                "planner_context_mode": "target_aware_compact",
                "planner_context_chars": len(
                    json.dumps(
                        authoritative_context,
                        ensure_ascii=False,
                        separators=(",", ":"),
                    )
                ),
                "planner_prompt_chars": len(final_instruction),
                "planner_generation_attempts": (
                    2 if first_output_error else 1
                ),
                "planner_structured_output_retried": bool(
                    first_output_error
                ),
                "planner_first_finish_reason": first_finish_reason,
                "planner_story_bible_context": (
                    "candidate"
                    if story_bible_candidate is not None
                    else "authoritative"
                ),
                "planner_novel_plan_context": (
                    "candidate"
                    if novel_plan_candidate is not None
                    else "authoritative"
                ),
                "planner_story_arc_context": (
                    "candidate"
                    if story_arc_candidate is not None
                    else "authoritative"
                ),
            }
        )
        if first_output_error:
            metadata["planner_first_output_error"] = first_output_error[
                : self.OUTPUT_ERROR_CHAR_BUDGET
            ]

        return PlannerGenerateResult(
            target=request.target,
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
        request: PlannerAcceptRequest,
    ) -> PlannerAcceptResult:
        _, _, plan, _, source_revisions = self._acceptance_sources(
            novel_id,
            request,
        )

        if request.target == "novel_plan":
            assert isinstance(request.candidate, NovelPlanCandidate)
            accepted = self.novel_service.update_novel_plan(
                novel_id,
                NovelPlanUpdate(
                    expected_revision=plan.revision,
                    **request.candidate.model_dump(),
                ),
                expected_project_revision=(
                    source_revisions.project_revision
                ),
                expected_story_bible_revision=(
                    source_revisions.story_bible_revision
                ),
            )
            return PlannerAcceptResult(
                target=request.target,
                source_revisions=source_revisions,
                novel_plan=accepted,
                persisted=True,
            )

        if request.target == "story_arc":
            assert isinstance(request.candidate, StoryArcCandidate)
            accepted = self.novel_service.create_story_arc(
                novel_id,
                StoryArcCreate.model_validate(
                    request.candidate.model_dump()
                ),
                expected_project_revision=(
                    source_revisions.project_revision
                ),
                expected_story_bible_revision=(
                    source_revisions.story_bible_revision
                ),
                expected_novel_plan_revision=(
                    source_revisions.novel_plan_revision
                ),
            )
            return PlannerAcceptResult(
                target=request.target,
                source_revisions=source_revisions,
                story_arc=accepted,
                persisted=True,
            )

        assert request.target == "chapter_plan"
        assert isinstance(request.candidate, ChapterPlanCandidate)
        assert source_revisions.story_arc_revision is not None
        accepted = self.novel_service.create_chapter_plan(
            novel_id,
            ChapterPlanCreate.model_validate(
                request.candidate.model_dump()
            ),
            expected_project_revision=(
                source_revisions.project_revision
            ),
            expected_story_bible_revision=(
                source_revisions.story_bible_revision
            ),
            expected_novel_plan_revision=(
                source_revisions.novel_plan_revision
            ),
            expected_story_arc_revision=(
                source_revisions.story_arc_revision
            ),
        )
        return PlannerAcceptResult(
            target=request.target,
            source_revisions=source_revisions,
            chapter_plan=accepted,
            persisted=True,
        )
