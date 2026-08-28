from __future__ import annotations

import json

from dataclasses import dataclass, field
from threading import Lock
from typing import Any

from app.manuscripts.storage import ManuscriptStorage
from app.novels.schemas import ChapterPlan
from app.novels.service import NovelProjectService
from app.novels.storage import NovelProjectNotFoundError
from app.story_state.service import StoryStateService
from app.story_state.schemas import NovelStateSnapshot
from app.story_state.storage import (
    StoryStateConflictError,
    StoryStateNotFoundError,
    StoryStateStorage,
)
from app.scene_engine import SceneEngineConflictError, ScenePlanner

from .schemas import ChapterWorkflowRequest


class ChapterWorkflowGroundingNotFoundError(LookupError):
    """The workflow's explicit planning binding does not exist."""


class ChapterWorkflowGroundingConflictError(RuntimeError):
    """The planning binding is stale or no longer current."""


@dataclass(frozen=True)
class ChapterWorkflowGrounding:
    message: str
    metadata: dict[str, Any]
    target_word_count: int = 0
    scene_beats: tuple[str, ...] = field(default_factory=tuple)
    segment_messages: tuple[str, ...] = field(default_factory=tuple)
    segment_contracts: tuple[dict[str, Any], ...] = field(
        default_factory=tuple
    )
    opening_state: str = ""
    closing_state: str = ""
    accepted_manuscript_continuity: tuple[
        tuple[int, str],
        ...,
    ] = field(default_factory=tuple)
    story_state_obligations: tuple[dict[str, Any], ...] = field(
        default_factory=tuple
    )
    book_revision_source_content: str = ""


class ChapterWorkflowGroundingService:
    """Resolve a fresh Chapter Plan into bounded Agent grounding."""

    CONTEXT_CHAR_BUDGET = 3600
    ADJACENT_PREVIOUS_LIMIT = 2
    ADJACENT_NEXT_LIMIT = 1
    CHAPTER_SCAN_LIMIT = 1000
    ACTIVE_ENTITY_LIMIT = 32

    _PREFIX = (
        "[GROUNDED CHAPTER PLAN - MUST FOLLOW]\n"
        "This is P0.3 authoritative planning context for the current "
        "chapter workflow.\n"
        "Follow the selected Chapter Plan coordinates, POV, objective, "
        "scene beats, continuity dependencies, and target word count.\n"
        "Accepted prior Manuscript revisions are authoritative continuity; "
        "unaccepted candidates are excluded.\n"
        "Novel State contains validated occurred-state deltas before this "
        "chapter; never treat planned state as already occurred.\n"
        "story_state_obligations are planned narrative debt only; use them "
        "to prioritize or verify this chapter, but never claim a setup, "
        "reveal, or payoff occurred without exact prose evidence.\n"
        "Canon remains P0 and overrides conflicts. Memory/RAG is supporting "
        "evidence and must not override this plan or Canon.\n"
    )

    _DROP_KEYS = {
        "metadata",
        "created_at",
        "updated_at",
        "is_stale",
    }

    _PRIORITY_KEYS = (
        "priority",
        "binding",
        "source_revisions",
        "active_entities",
        "project",
        "story_bible",
        "novel_plan",
        "story_arc",
        "chapter_plan",
        "accepted_manuscript_continuity",
        "novel_state",
        "story_state_obligations",
        "adjacent_chapter_plans",
        "novel_id",
        "chapter_plan_id",
        "chapter_plan_revision",
        "arc_id",
        "volume_number",
        "arc_number",
        "chapter_number",
        "revision",
        "source_project_revision",
        "source_story_bible_revision",
        "source_novel_plan_revision",
        "source_story_arc_revision",
        "pov_character_id",
        "pov_character_name",
        "scene_beats",
        "scene_contracts",
        "continuity_dependencies",
        "target_word_count",
        "manuscript_chapter_id",
        "accepted_revision",
        "content_hash",
        "ending_excerpt",
        "title",
        "objective",
        "summary",
        "premise",
        "constraints",
        "style_guide",
        "world",
        "rules",
        "themes",
        "selected_volume_plan",
        "opening_state",
        "closing_state",
        "conflict",
        "reveal",
        "hook",
        "core_conflict",
        "stakes",
        "turning_points",
        "character_progression",
        "plot_threads",
        "dependencies",
    )

    def __init__(
        self,
        novel_service: NovelProjectService | None = None,
        manuscript_storage: ManuscriptStorage | None = None,
        story_state_storage: StoryStateStorage | None = None,
        story_state_service: StoryStateService | None = None,
    ) -> None:
        self.novel_service = novel_service or NovelProjectService()
        self.manuscript_storage = (
            manuscript_storage
            or ManuscriptStorage(self.novel_service.storage.db_path)
        )
        self.story_state_storage = (
            story_state_storage
            or StoryStateStorage(self.novel_service.storage.db_path)
        )
        self.story_state_service = story_state_service or StoryStateService(
            self.story_state_storage,
            self.manuscript_storage,
            self.novel_service,
        )

    @staticmethod
    def has_binding(request: ChapterWorkflowRequest) -> bool:
        return (
            request.chapter_plan_id is not None
            and request.chapter_plan_revision is not None
        )

    @staticmethod
    def _dump(value: Any) -> Any:
        if hasattr(value, "model_dump"):
            return value.model_dump(mode="json")
        return value

    @classmethod
    def _compact(
        cls,
        value: Any,
        *,
        text_limit: int,
        list_limit: int,
        dict_limit: int,
    ) -> Any:
        value = cls._dump(value)

        if isinstance(value, str):
            if len(value) <= text_limit:
                return value
            return value[:text_limit].rstrip() + "…"

        if isinstance(value, list):
            return [
                cls._compact(
                    item,
                    text_limit=text_limit,
                    list_limit=list_limit,
                    dict_limit=dict_limit,
                )
                for item in value[:list_limit]
            ]

        if isinstance(value, dict):
            items = [
                (str(key), item)
                for key, item in value.items()
                if key not in cls._DROP_KEYS
            ]
            priority = {
                key
                for key, _ in items
                if key in cls._PRIORITY_KEYS
            }
            remaining = [
                key
                for key, _ in items
                if key not in priority
            ]
            selected = priority | set(
                remaining[: max(0, dict_limit - len(priority))]
            )
            return {
                key: (
                    item[-text_limit:]
                    if key == "ending_excerpt"
                    and isinstance(item, str)
                    and len(item) > text_limit
                    else [
                        cls._compact(
                            nested,
                            text_limit=text_limit,
                            list_limit=list_limit,
                            dict_limit=dict_limit,
                        )
                        for nested in item[:12]
                    ]
                    if key in {
                        "scene_beats",
                        "scene_contracts",
                        "continuity_dependencies",
                    }
                    and isinstance(item, list)
                    else cls._compact(
                        item,
                        text_limit=text_limit,
                        list_limit=list_limit,
                        dict_limit=dict_limit,
                    )
                )
                for key, item in items
                if key in selected
            }

        return value

    @staticmethod
    def _json(value: Any) -> str:
        return json.dumps(
            value,
            ensure_ascii=False,
            separators=(",", ":"),
        )

    @classmethod
    def _minimal_context(
        cls,
        context: dict[str, Any],
    ) -> dict[str, Any]:
        chapter = context["chapter_plan"]
        arc = context["story_arc"]
        plan = context["novel_plan"]
        project = context["project"]
        bible = context["story_bible"]

        scene_beats = []
        for beat in chapter.get("scene_beats", [])[:12]:
            scene_beats.append(
                {
                    "beat_id": beat.get("beat_id", ""),
                    "order": beat.get("order"),
                    "title": str(beat.get("title", ""))[:96],
                    "summary": str(beat.get("summary", ""))[:160],
                    "purpose": str(beat.get("purpose", ""))[:120],
                    "character_ids": beat.get("character_ids", [])[:8],
                    "location_id": beat.get("location_id"),
                }
            )

        scene_contracts = [
            {
                "scene_id": item.get("scene_id", ""),
                "order": item.get("order"),
                "title": str(item.get("title", ""))[:96],
                "opening_state": str(item.get("opening_state", ""))[:120],
                "exit_state": str(item.get("exit_state", ""))[:120],
                "turning_point": str(item.get("turning_point", ""))[:120],
                "rhythm": item.get("rhythm", "build"),
            }
            for item in context.get("chapter_plan", {}).get(
                "scene_contracts", []
            )[:12]
        ]

        return {
            "priority": context["priority"],
            "binding": context["binding"],
            "source_revisions": context["source_revisions"],
            "active_entities": context["active_entities"],
            "project": {
                "revision": project["revision"],
                "title": str(project.get("title", ""))[:128],
                "genre": str(project.get("genre", ""))[:64],
                "constraints": project.get("constraints", [])[:6],
            },
            "story_bible": {
                "revision": bible["revision"],
                "rules": bible.get("rules", [])[:4],
                "themes": bible.get("themes", [])[:6],
            },
            "novel_plan": {
                "revision": plan["revision"],
                "story_premise": str(
                    plan.get("story_premise", "")
                )[:240],
                "core_conflict": str(
                    plan.get("core_conflict", "")
                )[:240],
                "central_question": str(
                    plan.get("central_question", "")
                )[:160],
            },
            "story_arc": {
                "arc_id": arc["arc_id"],
                "volume_number": arc["volume_number"],
                "arc_number": arc["arc_number"],
                "revision": arc["revision"],
                "title": str(arc.get("title", ""))[:128],
                "objective": str(arc.get("objective", ""))[:240],
                "summary": str(arc.get("summary", ""))[:240],
                "core_conflict": str(
                    arc.get("core_conflict", "")
                )[:240],
                "stakes": str(arc.get("stakes", ""))[:160],
                "turning_points": arc.get("turning_points", [])[:3],
                "character_progression": arc.get(
                    "character_progression", []
                )[:4],
            },
            "chapter_plan": {
                "chapter_plan_id": chapter["chapter_plan_id"],
                "arc_id": chapter["arc_id"],
                "chapter_number": chapter["chapter_number"],
                "revision": chapter["revision"],
                "title": str(chapter.get("title", ""))[:128],
                "objective": str(chapter.get("objective", ""))[:260],
                "summary": str(chapter.get("summary", ""))[:260],
                "pov_character_id": chapter.get("pov_character_id"),
                "pov_character_name": str(
                    chapter.get("pov_character_name", "")
                )[:96],
                "opening_state": str(
                    chapter.get("opening_state", "")
                )[:180],
                "closing_state": str(
                    chapter.get("closing_state", "")
                )[:180],
                "conflict": str(chapter.get("conflict", ""))[:220],
                "reveal": str(chapter.get("reveal", ""))[:180],
                "hook": str(chapter.get("hook", ""))[:180],
                "scene_beats": scene_beats,
                "scene_contracts": scene_contracts,
                "continuity_dependencies": chapter.get(
                    "continuity_dependencies", []
                )[:12],
                "target_word_count": chapter.get("target_word_count", 0),
            },
            "accepted_manuscript_continuity": [
                {
                    "manuscript_chapter_id": item.get(
                        "manuscript_chapter_id"
                    ),
                    "chapter_number": item.get("chapter_number"),
                    "accepted_revision": item.get("accepted_revision"),
                    "content_hash": item.get("content_hash"),
                    "ending_excerpt": str(
                        item.get("ending_excerpt", "")
                    )[-520:],
                }
                for item in context[
                    "accepted_manuscript_continuity"
                ][:2]
            ],
            "novel_state": context["novel_state"],
            "story_state_obligations": context.get(
                "story_state_obligations",
                {},
            ),
            "adjacent_chapter_plans": context[
                "adjacent_chapter_plans"
            ][:3],
        }

    @classmethod
    def _essential_context(
        cls,
        context: dict[str, Any],
    ) -> dict[str, Any]:
        """Keep the selected Chapter Plan when broader context cannot fit."""
        chapter = context["chapter_plan"]
        return {
            "priority": context["priority"],
            "binding": context["binding"],
            "source_revisions": context["source_revisions"],
            "active_entities": context["active_entities"],
            "novel_state": context["novel_state"],
            "story_state_obligations": context.get(
                "story_state_obligations",
                {},
            ),
            "story_arc": {
                "arc_id": context["story_arc"].get("arc_id"),
                "volume_number": context["story_arc"].get("volume_number"),
                "arc_number": context["story_arc"].get("arc_number"),
                "revision": context["story_arc"].get("revision"),
                "title": context["story_arc"].get("title", ""),
                "objective": context["story_arc"].get("objective", ""),
                "character_progression": context["story_arc"].get(
                    "character_progression", []
                )[:4],
            },
            "chapter_plan": {
                "chapter_plan_id": chapter["chapter_plan_id"],
                "arc_id": chapter["arc_id"],
                "chapter_number": chapter["chapter_number"],
                "revision": chapter["revision"],
                "title": chapter.get("title", ""),
                "objective": chapter.get("objective", ""),
                "summary": chapter.get("summary", ""),
                "pov_character_id": chapter.get("pov_character_id"),
                "pov_character_name": chapter.get("pov_character_name", ""),
                "opening_state": chapter.get("opening_state", ""),
                "closing_state": chapter.get("closing_state", ""),
                "conflict": chapter.get("conflict", ""),
                "reveal": chapter.get("reveal", ""),
                "hook": chapter.get("hook", ""),
                "scene_beats": [
                    {
                        "beat_id": beat.get("beat_id", ""),
                        "order": beat.get("order"),
                        "title": beat.get("title", ""),
                        "summary": beat.get("summary", ""),
                        "purpose": beat.get("purpose", ""),
                        "location_id": beat.get("location_id"),
                    }
                    for beat in chapter.get("scene_beats", [])[:12]
                ],
                "scene_contracts": [
                    {
                        "scene_id": item.get("scene_id", ""),
                        "order": item.get("order"),
                        "title": item.get("title", ""),
                        "opening_state": item.get("opening_state", ""),
                        "exit_state": item.get("exit_state", ""),
                        "turning_point": item.get("turning_point", ""),
                        "rhythm": item.get("rhythm", "build"),
                    }
                    for item in chapter.get("scene_contracts", [])[:12]
                ],
                "continuity_dependencies": chapter.get(
                    "continuity_dependencies", []
                )[:12],
                "target_word_count": chapter.get("target_word_count", 0),
            },
            "accepted_manuscript_continuity": [
                {
                    "manuscript_chapter_id": item.get("manuscript_chapter_id"),
                    "chapter_number": item.get("chapter_number"),
                    "accepted_revision": item.get("accepted_revision"),
                    "content_hash": item.get("content_hash"),
                    "ending_excerpt": str(item.get("ending_excerpt", ""))[-520:],
                }
                for item in context.get("accepted_manuscript_continuity", [])[:2]
            ],
        }

    @classmethod
    def _render_context(
        cls,
        context: dict[str, Any],
    ) -> str:
        json_budget = cls.CONTEXT_CHAR_BUDGET - len(cls._PREFIX)
        passes = (
            (520, 12, 22),
            (360, 10, 18),
            (240, 8, 16),
            (160, 6, 14),
            (96, 4, 12),
            (64, 3, 10),
        )

        for text_limit, list_limit, dict_limit in passes:
            compacted = cls._compact(
                context,
                text_limit=text_limit,
                list_limit=list_limit,
                dict_limit=dict_limit,
            )
            encoded = cls._json(compacted)
            if len(encoded) <= json_budget:
                return cls._PREFIX + encoded

        minimal = cls._minimal_context(context)
        for text_limit, list_limit, dict_limit in (
            (96, 4, 14),
            (64, 3, 12),
            (40, 2, 10),
        ):
            compacted = cls._compact(
                minimal,
                text_limit=text_limit,
                list_limit=list_limit,
                dict_limit=dict_limit,
            )
            encoded = cls._json(compacted)
            if len(encoded) <= json_budget:
                return cls._PREFIX + encoded

        essential = cls._essential_context(context)
        for text_limit in (180, 140, 100, 72, 48):
            compacted = cls._compact(
                essential,
                text_limit=text_limit,
                list_limit=12,
                dict_limit=24,
            )
            encoded = cls._json(compacted)
            if len(encoded) <= json_budget:
                return cls._PREFIX + encoded

        chapter = essential["chapter_plan"]
        arc = essential["story_arc"]
        state = essential["novel_state"]
        lean = {
            "priority": essential["priority"],
            "binding": essential["binding"],
            "source_revisions": essential["source_revisions"],
            "novel_state": {
                "snapshot_revision": state.get("snapshot_revision"),
                "through_chapter": state.get("through_chapter"),
                "source_digest": state.get("source_digest"),
            },
            "story_state_obligations": context.get(
                "story_state_obligations",
                {},
            ),
            "story_arc": {
                "arc_id": arc.get("arc_id"),
                "volume_number": arc.get("volume_number"),
                "arc_number": arc.get("arc_number"),
                "revision": arc.get("revision"),
                "title": str(arc.get("title", ""))[:80],
                "objective": str(arc.get("objective", ""))[:120],
                "character_progression": [
                    {
                        "character_id": item.get("character_id"),
                        "character_name": str(item.get("character_name", ""))[:64],
                        "change": str(item.get("change", ""))[:120],
                    }
                    for item in arc.get("character_progression", [])[:2]
                    if isinstance(item, dict)
                ],
            },
            "chapter_plan": {
                "chapter_plan_id": chapter["chapter_plan_id"],
                "arc_id": chapter["arc_id"],
                "chapter_number": chapter["chapter_number"],
                "revision": chapter["revision"],
                "title": str(chapter.get("title", ""))[:80],
                "objective": str(chapter.get("objective", ""))[:120],
                "summary": str(chapter.get("summary", ""))[:160],
                "pov_character_id": chapter.get("pov_character_id"),
                "opening_state": str(chapter.get("opening_state", ""))[:120],
                "closing_state": str(chapter.get("closing_state", ""))[:120],
                "scene_beats": [
                    {
                        "beat_id": beat.get("beat_id", ""),
                        "order": beat.get("order"),
                        "summary": str(beat.get("summary", ""))[:96],
                        "location_id": beat.get("location_id"),
                    }
                    for beat in chapter.get("scene_beats", [])[:12]
                ],
                "continuity_dependencies": [
                    str(item)[:80]
                    for item in chapter.get("continuity_dependencies", [])[:12]
                ],
                "target_word_count": chapter.get("target_word_count", 0),
            },
            "accepted_manuscript_continuity": [
                {
                    "manuscript_chapter_id": item.get("manuscript_chapter_id"),
                    "chapter_number": item.get("chapter_number"),
                    "accepted_revision": item.get("accepted_revision"),
                    "content_hash": item.get("content_hash"),
                    "ending_excerpt": str(item.get("ending_excerpt", ""))[-160:],
                }
                for item in context.get("accepted_manuscript_continuity", [])[:2]
            ],
        }
        return cls._PREFIX + cls._json(lean)

    @staticmethod
    def _chapter_summary(chapter: ChapterPlan) -> dict[str, Any]:
        return {
            "chapter_plan_id": chapter.chapter_plan_id,
            "arc_id": chapter.arc_id,
            "chapter_number": chapter.chapter_number,
            "revision": chapter.revision,
            "title": chapter.title,
            "objective": chapter.objective,
            "summary": chapter.summary,
            "closing_state": chapter.closing_state,
            "hook": chapter.hook,
            "pov_character_id": chapter.pov_character_id,
        }

    @classmethod
    def _adjacent_chapters(
        cls,
        chapters: list[ChapterPlan],
        selected: ChapterPlan,
    ) -> list[dict[str, Any]]:
        fresh = [
            item
            for item in chapters
            if item.chapter_plan_id != selected.chapter_plan_id
            and not item.is_stale
        ]
        previous = [
            item
            for item in fresh
            if item.chapter_number < selected.chapter_number
        ][-cls.ADJACENT_PREVIOUS_LIMIT :]
        following = [
            item
            for item in fresh
            if item.chapter_number > selected.chapter_number
        ][: cls.ADJACENT_NEXT_LIMIT]
        return [
            cls._chapter_summary(item)
            for item in previous + following
        ]

    @staticmethod
    def _active_entities(
        chapter: ChapterPlan,
    ) -> tuple[list[str], list[str], list[str]]:
        character_ids: list[str] = []
        location_ids: list[str] = []

        def add(target: list[str], value: Any) -> None:
            cleaned = str(value or "").strip()
            if (
                cleaned
                and cleaned not in target
                and len(target)
                < ChapterWorkflowGroundingService.ACTIVE_ENTITY_LIMIT
            ):
                target.append(cleaned)

        add(character_ids, chapter.pov_character_id)
        for beat in chapter.scene_beats:
            for character_id in beat.character_ids:
                add(character_ids, character_id)
            add(location_ids, beat.location_id)

        entity_ids = character_ids + [
            value
            for value in location_ids
            if value not in character_ids
        ]
        entity_ids = entity_ids[
            : ChapterWorkflowGroundingService.ACTIVE_ENTITY_LIMIT
        ]
        return entity_ids, character_ids, location_ids

    @staticmethod
    def _novel_state_context(
        snapshot: NovelStateSnapshot,
        active_entity_ids: list[str],
    ) -> dict[str, Any]:
        active = set(active_entity_ids)
        characters = {
            key: value
            for key, value in snapshot.character_states.items()
            if key in active
        }
        relationships = {
            key: value
            for key, value in snapshot.relationship_states.items()
            if any(entity_id in active for entity_id in key.split("->", 1))
        }
        knowledge = {}
        for key, value in snapshot.knowledge_states.items():
            parts = key.split(":", 2)
            holder = parts[1] if len(parts) > 1 else ""
            if holder == "reader" or holder in active:
                knowledge[key] = value
            if len(knowledge) >= 24:
                break
        world = {}
        for key, value in snapshot.world_states.items():
            parts = key.split(":", 2)
            subject = parts[1] if len(parts) > 1 else ""
            if subject in active:
                world[key] = value
            if len(world) >= 32:
                break
        return {
            "basis": "validated_accepted_manuscript_deltas",
            "through_chapter": snapshot.through_chapter,
            "source_digest": snapshot.source_digest,
            "applied_delta_ids": snapshot.applied_delta_ids[-12:],
            "character_states": characters,
            "relationship_states": relationships,
            "knowledge_states": knowledge,
            "world_states": world,
            "foreshadow_states": dict(
                list(snapshot.foreshadow_states.items())[:24]
            ),
            "question_states": dict(
                list(snapshot.question_states.items())[:24]
            ),
            "thread_states": dict(
                list(snapshot.thread_states.items())[:24]
            ),
        }

    def _story_state_obligation_context(
        self,
        novel_id: str,
        chapter_number: int,
    ) -> dict[str, Any]:
        """Expose planned narrative debt without treating it as occurred state."""

        try:
            report = self.story_state_service.obligation_report(
                novel_id,
                as_of_chapter=chapter_number,
            )
        except StoryStateNotFoundError:
            return {
                "mode": "no_plan",
                "as_of_chapter": chapter_number,
                "plan_revision": None,
                "snapshot_revision": None,
                "through_chapter": 0,
                "overdue_count": 0,
                "due_count": 0,
                "issues": [],
            }

        payload = report.model_dump(mode="json")
        payload["mode"] = "planned_obligations"
        return payload

    def resolve(
        self,
        request: ChapterWorkflowRequest,
    ) -> ChapterWorkflowGrounding:
        if not self.has_binding(request):
            raise ChapterWorkflowGroundingConflictError(
                "Chapter Workflow requires chapter_plan_id and "
                "chapter_plan_revision."
            )

        assert request.chapter_plan_id is not None
        assert request.chapter_plan_revision is not None

        try:
            project = self.novel_service.get_project(request.novel_id)
            bible = self.novel_service.get_story_bible(request.novel_id)
            plan = self.novel_service.get_novel_plan(request.novel_id)
            chapter = self.novel_service.get_chapter_plan(
                request.novel_id,
                request.chapter_plan_id,
            )
            arc = self.novel_service.get_story_arc(
                request.novel_id,
                chapter.arc_id,
            )
            chapters = self.novel_service.list_chapter_plans(
                request.novel_id,
                limit=self.CHAPTER_SCAN_LIMIT,
            )
        except NovelProjectNotFoundError as exc:
            raise ChapterWorkflowGroundingNotFoundError(str(exc)) from exc

        if project.user_id != request.user_id:
            raise ChapterWorkflowGroundingConflictError(
                "Workflow user_id does not own the selected Novel Project."
            )

        if chapter.revision != request.chapter_plan_revision:
            raise ChapterWorkflowGroundingConflictError(
                "Chapter Plan revision conflict: "
                f"expected={request.chapter_plan_revision}, "
                f"current={chapter.revision}."
            )

        if plan.is_stale:
            raise ChapterWorkflowGroundingConflictError(
                "Novel Plan is stale; refresh it before starting the "
                "Chapter Workflow."
            )
        if arc.is_stale:
            raise ChapterWorkflowGroundingConflictError(
                "Selected Story Arc is stale; refresh it before starting "
                "the Chapter Workflow."
            )
        if chapter.is_stale:
            raise ChapterWorkflowGroundingConflictError(
                "Selected Chapter Plan is stale; refresh it before starting "
                "the Chapter Workflow."
            )

        book_revision_source_content = ""
        book_revision_metadata: dict[str, Any] = {}
        if request.metadata.get("generation_target") == "book_revision":
            from app.book_review.branch_service import BookRevisionBranchService
            from app.book_review.branch_storage import (
                BookRevisionBranchNotFoundError,
                BookRevisionBranchStorage,
            )
            from app.manuscripts.service import ManuscriptService

            required = (
                "book_revision_branch_id",
                "book_revision_task_id",
                "book_review_snapshot_token",
                "book_revision_source_project_revision",
                "book_revision_source_story_bible_revision",
                "book_revision_source_novel_plan_revision",
                "book_revision_source_story_arc_id",
                "book_revision_source_story_arc_revision",
                "book_revision_source_chapter_plan_id",
                "book_revision_source_chapter_plan_revision",
                "source_manuscript_chapter_id",
                "source_accepted_revision",
                "source_content_hash",
            )
            missing = [key for key in required if request.metadata.get(key) is None]
            if missing:
                raise ChapterWorkflowGroundingConflictError(
                    "Book revision grounding is missing source metadata: "
                    + ", ".join(missing)
                )
            try:
                revision_service = BookRevisionBranchService(
                    novel_service=self.novel_service,
                    manuscript_service=ManuscriptService(
                        self.manuscript_storage,
                        novel_service=self.novel_service,
                    ),
                    storage=BookRevisionBranchStorage(
                        self.novel_service.storage.db_path
                    ),
                )
                execution = revision_service.execution_plan(
                    request.novel_id,
                    str(request.metadata["book_revision_branch_id"]),
                )
            except BookRevisionBranchNotFoundError as exc:
                raise ChapterWorkflowGroundingConflictError(str(exc)) from exc
            task = next(
                (
                    item
                    for item in execution.tasks
                    if item.task_id
                    == str(request.metadata["book_revision_task_id"])
                ),
                None,
            )
            if task is None or task.status != "ready":
                raise ChapterWorkflowGroundingConflictError(
                    "Book revision task is missing or blocked before Grounding."
                )
            mismatched_binding = [
                key
                for key, value in task.workflow_metadata.items()
                if request.metadata.get(key) != value
            ]
            if (
                request.chapter_plan_id != task.chapter_plan_id
                or request.chapter_plan_revision != task.chapter_plan_revision
                or request.instruction != task.instruction
                or mismatched_binding
            ):
                raise ChapterWorkflowGroundingConflictError(
                    "Workflow request no longer matches the frozen book revision task."
                )
            expected_sources = {
                "book_revision_source_project_revision": project.revision,
                "book_revision_source_story_bible_revision": bible.revision,
                "book_revision_source_novel_plan_revision": plan.revision,
                "book_revision_source_story_arc_id": arc.arc_id,
                "book_revision_source_story_arc_revision": arc.revision,
                "book_revision_source_chapter_plan_id": chapter.chapter_plan_id,
                "book_revision_source_chapter_plan_revision": chapter.revision,
            }
            changed = [
                key
                for key, value in expected_sources.items()
                if request.metadata.get(key) != value
            ]
            if changed:
                raise ChapterWorkflowGroundingConflictError(
                    "Book revision source revisions changed before Grounding: "
                    + ", ".join(changed)
                )
            manuscript_chapter_id = str(request.metadata["source_manuscript_chapter_id"])
            try:
                manuscript = self.manuscript_storage.get_chapter(
                    request.novel_id,
                    manuscript_chapter_id,
                )
            except Exception as exc:
                raise ChapterWorkflowGroundingConflictError(
                    "Book revision accepted Manuscript source is unavailable."
                ) from exc
            accepted = manuscript.accepted
            if (
                accepted is None
                or not accepted.is_accepted
                or accepted.revision != int(request.metadata["source_accepted_revision"])
                or accepted.content_hash != str(request.metadata["source_content_hash"])
                or manuscript.chapter.chapter_plan_id != chapter.chapter_plan_id
            ):
                raise ChapterWorkflowGroundingConflictError(
                    "Book revision accepted Manuscript revision/hash changed before Grounding."
                )
            book_revision_source_content = accepted.content
            book_revision_metadata = {
                key: request.metadata[key]
                for key in required
            }
            book_revision_metadata["generation_target"] = "book_revision"
            book_revision_metadata["book_revision_source_validated"] = True
            book_revision_metadata["book_revision_source_content_chars"] = len(accepted.content)

        try:
            scene_plan = ScenePlanner().compile(chapter)
        except SceneEngineConflictError as exc:
            raise ChapterWorkflowGroundingConflictError(str(exc)) from exc

        active_ids, character_ids, location_ids = self._active_entities(
            chapter
        )
        try:
            novel_state = self.story_state_storage.build_grounding_snapshot_before(
                request.novel_id,
                chapter.chapter_number,
            )
        except StoryStateConflictError as exc:
            raise ChapterWorkflowGroundingConflictError(str(exc)) from exc
        obligations = self._story_state_obligation_context(
            request.novel_id,
            chapter.chapter_number,
        )
        selected_volume = [
            item.model_dump(mode="json")
            for item in plan.volume_plans
            if item.volume_number == arc.volume_number
        ][:1]
        accepted_continuity = (
            self.manuscript_storage.list_accepted_before(
                request.novel_id,
                chapter.chapter_number,
                limit=self.ADJACENT_PREVIOUS_LIMIT,
            )
        )
        accepted_context = [
            {
                key: value
                for key, value in item.items()
                if key != "content"
            }
            | {
                "ending_excerpt": str(
                    item.get("content", "")
                )[-520:]
            }
            for item in accepted_continuity
        ]

        context = {
            "priority": "P0.3_CHAPTER_WORKFLOW_GROUNDING",
            "binding": {
                "novel_id": request.novel_id,
                "chapter_plan_id": chapter.chapter_plan_id,
                "chapter_plan_revision": chapter.revision,
                "arc_id": chapter.arc_id,
                "chapter_number": chapter.chapter_number,
            },
            "source_revisions": {
                "project_revision": project.revision,
                "story_bible_revision": bible.revision,
                "novel_plan_revision": plan.revision,
                "story_arc_revision": arc.revision,
                "chapter_plan_revision": chapter.revision,
            },
            "active_entities": {
                "pov_character_id": chapter.pov_character_id,
                "active_entity_ids": active_ids,
                "active_character_ids": character_ids,
                "active_location_ids": location_ids,
            },
            "novel_state": self._novel_state_context(
                novel_state,
                active_ids,
            ),
            "story_state_obligations": obligations,
            "project": {
                "novel_id": project.novel_id,
                "revision": project.revision,
                "title": project.title,
                "genre": project.genre,
                "premise": project.premise,
                "language": project.language,
                "target_word_count": project.target_word_count,
                "constraints": project.constraints,
                "style_guide": project.style_guide,
            },
            "story_bible": {
                "novel_id": bible.novel_id,
                "revision": bible.revision,
                "world": bible.world,
                "rules": bible.rules,
                "themes": bible.themes,
            },
            "novel_plan": {
                "novel_id": plan.novel_id,
                "revision": plan.revision,
                "source_project_revision": plan.source_project_revision,
                "source_story_bible_revision": (
                    plan.source_story_bible_revision
                ),
                "story_premise": plan.story_premise,
                "core_conflict": plan.core_conflict,
                "central_question": plan.central_question,
                "ending_direction": plan.ending_direction,
                "themes": plan.themes,
                "selected_volume_plan": selected_volume,
            },
            "story_arc": self._dump(arc),
            "chapter_plan": self._dump(chapter),
            "accepted_manuscript_continuity": accepted_context,
            "adjacent_chapter_plans": self._adjacent_chapters(
                chapters,
                chapter,
            ),
        }
        context["chapter_plan"]["scene_contracts"] = [
            item.model_dump(mode="json") for item in scene_plan.scenes
        ]
        message = self._render_context(context)
        segment_messages: list[str] = []
        dumped_chapter = self._dump(chapter)
        for segment_index, beat in enumerate(chapter.scene_beats):
            segment_context = dict(context)
            segment_chapter = dict(dumped_chapter)
            segment_chapter["scene_beats"] = [self._dump(beat)]
            segment_chapter["scene_contracts"] = [
                scene_plan.scenes[segment_index].model_dump(mode="json")
            ]
            segment_chapter["summary"] = ""
            segment_chapter["continuity_dependencies"] = []
            if segment_index > 0:
                segment_chapter["opening_state"] = ""
            if segment_index < len(chapter.scene_beats) - 1:
                segment_chapter["closing_state"] = ""
                segment_chapter["reveal"] = ""
                segment_chapter["hook"] = ""
            segment_context["chapter_plan"] = segment_chapter
            segment_context["adjacent_chapter_plans"] = []
            segment_messages.append(self._render_context(segment_context))
        memory_query = " | ".join(
            value
            for value in (
                f"Chapter {chapter.chapter_number}: {chapter.title}",
                chapter.objective,
                chapter.summary,
                "POV: " + (
                    chapter.pov_character_name
                    or str(chapter.pov_character_id or "")
                ),
                "Continuity: "
                + ", ".join(chapter.continuity_dependencies[:12]),
            )
            if value.strip(" |:")
        )[:1200]

        metadata = {
            "grounding_mode": "chapter_plan",
            "grounding_context_chars": len(message),
            "chapter_plan_id": chapter.chapter_plan_id,
            "chapter_plan_revision": chapter.revision,
            "scene_plan_source_digest": scene_plan.source_digest,
            "scene_contract_count": len(scene_plan.scenes),
            "chapter_number": chapter.chapter_number,
            "story_arc_id": arc.arc_id,
            "story_arc_revision": arc.revision,
            "novel_plan_revision": plan.revision,
            "source_project_revision": project.revision,
            "source_story_bible_revision": bible.revision,
            "pov_character_id": chapter.pov_character_id,
            "active_entity_ids": active_ids,
            "active_character_ids": character_ids,
            "active_location_ids": location_ids,
            "adjacent_chapter_plan_ids": [
                item["chapter_plan_id"]
                for item in context["adjacent_chapter_plans"]
            ],
            "accepted_manuscript_chapter_ids": [
                item["manuscript_chapter_id"]
                for item in accepted_continuity
            ],
            "accepted_manuscript_revisions": [
                item["accepted_revision"]
                for item in accepted_continuity
            ],
            "manuscript_continuity_mode": "accepted_only",
            "story_state_mode": "validated_accepted_only",
            "story_state_through_chapter": novel_state.through_chapter,
            "story_state_source_digest": novel_state.source_digest,
            "story_state_obligation_mode": obligations["mode"],
            "story_state_obligation_plan_revision": obligations[
                "plan_revision"
            ],
            "story_state_obligation_overdue_count": obligations[
                "overdue_count"
            ],
            "story_state_obligation_due_count": obligations["due_count"],
            "memory_query": memory_query,
            "planning_freshness_validated": True,
        }
        metadata.update(book_revision_metadata)
        return ChapterWorkflowGrounding(
            message=message,
            metadata=metadata,
            target_word_count=chapter.target_word_count,
            scene_beats=tuple(
                json.dumps(
                    {
                        "order": beat.order,
                        "title": beat.title,
                        "summary": beat.summary,
                        "purpose": beat.purpose,
                        "character_ids": beat.character_ids,
                        "location_id": beat.location_id,
                    },
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
                for beat in chapter.scene_beats[:12]
            ),
            segment_messages=tuple(segment_messages[:12]),
            segment_contracts=tuple(
                {
                    **dict(beat.metadata.get("quality_contract", {})),
                    "scene_contract": scene_plan.scenes[index].model_dump(
                        mode="json"
                    ),
                }
                for index, beat in enumerate(chapter.scene_beats[:12])
            ),
            opening_state=chapter.opening_state,
            closing_state=chapter.closing_state,
            accepted_manuscript_continuity=tuple(
                (
                    int(item["chapter_number"]),
                    str(item.get("content", "")),
                )
                for item in accepted_continuity
            ),
            story_state_obligations=tuple(
                obligations.get("issues", [])[:64]
            ),
            book_revision_source_content=book_revision_source_content,
        )


class _LazyChapterWorkflowGroundingService:
    def __init__(self) -> None:
        self._instance: ChapterWorkflowGroundingService | None = None
        self._lock = Lock()

    def _get(self) -> ChapterWorkflowGroundingService:
        if self._instance is None:
            with self._lock:
                if self._instance is None:
                    self._instance = ChapterWorkflowGroundingService()
        return self._instance

    def __getattr__(self, name: str) -> Any:
        return getattr(self._get(), name)


chapter_workflow_grounding_service = _LazyChapterWorkflowGroundingService()
