from __future__ import annotations

import json
import re

from dataclasses import dataclass, field
from threading import Lock
from typing import Any

from app.chapter_length import SEGMENTED_DRAFT_MIN_TARGET, book_revision_window, character_count
from app.manuscripts.storage import ManuscriptStorage
from app.novels.briefs import brief_from_project
from app.novels.schemas import ChapterPlan
from app.novels.service import NovelProjectService
from app.novels.storage import NovelProjectNotFoundError
from app.story_state.service import (
    StoryStateService,
    late_book_foreshadow_policy,
)
from app.story_state.schemas import NovelStateSnapshot
from app.story_state.storage import (
    StoryStateConflictError,
    StoryStateNotFoundError,
    StoryStateStorage,
)
from app.scene_engine import ChapterBoundaryContract, SceneEngineConflictError, ScenePlanner

from .schemas import ChapterWorkflowRequest
from .book_passages import PASSAGES, BookPassages
from .book_scene_source import BookSceneSource, accepted_length_floor
from .continuity_sources import (
    ContinuitySource, adjacent_schedules, custody_excerpts, needs_legible_record, references,
    item_description_excerpts, plan_item_names, required_item_names, resolution_excerpts,
)
from .paragraph_revision import LengthQualityFloor
from .storage import WorkflowRunStorage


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
    actionable_story_state_obligations: tuple[dict[str, Any], ...] | None = None
    book_revision_source_content: str = ""
    book_revision_source_excerpts: tuple[tuple[str, str], ...] = ()
    book_scene_source: BookSceneSource | None = None
    book_length_floor: LengthQualityFloor | None = None
    continuity_sources: tuple[ContinuitySource, ...] = ()
    schedule_context: str = ""
    custody_evidence: tuple[dict, ...] = ()
    resolution_evidence: tuple[dict, ...] = ()
    book_passage_run: dict[str, Any] | None = field(default=None, repr=False)
    continuity_dependencies: tuple[str, ...] = ()
    previous_dependencies: tuple[str, ...] = ()
    protect_record_legibility: bool = False
    narration: str = ""
    scene_details: str = ""


class ChapterWorkflowGroundingService:
    """Resolve a fresh Chapter Plan into bounded Agent grounding."""

    CONTEXT_CHAR_BUDGET = 3600
    ADJACENT_PREVIOUS_LIMIT = 2
    ADJACENT_NEXT_LIMIT = 1
    CHAPTER_SCAN_LIMIT = 1000
    ACTIVE_ENTITY_LIMIT = 32

    _PREFIX = (
        "[GROUNDED CHAPTER PLAN - MUST FOLLOW]\n"
        "P0.3 Chapter Plan binds coordinates, POV, objective, beats, "
        "continuity and word count. Canon is P0. Memory/RAG is secondary.\n"
        "Only accepted prior Manuscript and validated Novel State establish "
        "past events. Plans and story_state_obligations are not evidence. "
        "For each registry ID follow its planned_target across the chapter, "
        "without substituting a nearby mystery or revealing later answers. "
        "Require exact prose evidence for setup, reveal and payoff.\n"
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
        "actionable_issues",
        "overdue_outside_window",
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
        workflow_storage: WorkflowRunStorage | None = None,
        *,
        experimental_scene_revision: bool = False,
    ) -> None:
        self.workflow_storage = workflow_storage
        # Only isolated experiments construct this explicitly. A client flag
        # cannot change the strategy for a queued or resumed revision.
        self._experimental_scene_revision = experimental_scene_revision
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
    def _scene_introductions(plan, scenes, obligations) -> list[list[dict[str, str]]]:
        """Assign only this chapter's due introductions to the first matching beat."""
        due = {
            item["registry_id"].removeprefix("THREAD-CHAR-")
            for item in obligations.get("actionable_issues", [])
            if item.get("issue_type") == "thread_introduction_due"
            and str(item.get("registry_id", "")).startswith("THREAD-CHAR-")
        }
        arcs = {arc.character_id: arc for arc in plan.character_arcs if arc.character_id in due}
        result = []
        for scene in scenes:
            current = []
            for character_id in scene.participant_ids:
                arc = arcs.pop(character_id, None)
                if arc is not None and arc.character_name:
                    current.append({
                        "name": arc.character_name, "role": arc.role,
                        "start_state": arc.start_state, "desire": arc.desire,
                    })
            result.append(current)
        return result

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
    def _scene_details(cls, chapter: ChapterPlan, message: str) -> str:
        """Restore whole omitted directions from this chapter for whole-chapter calls."""
        rendered = json.loads(message.removeprefix(cls._PREFIX))["chapter_plan"]
        scenes = {item.get("order"): item for item in rendered.get("scene_beats", [])}
        missing = []
        for beat in chapter.scene_beats:
            shown = scenes.get(beat.order, {})
            for field in ("summary", "purpose"):
                value = getattr(beat, field)
                if value and shown.get(field) != value:
                    missing.append({"order": beat.order, field: value})
        missing.extend(
            {"continuity_dependency": text} for text in chapter.continuity_dependencies
            if text and text not in rendered.get("continuity_dependencies", [])
        )
        if not missing:
            return ""
        # A long manual plan may contain more than a chapter of directions.
        # Never split a quote or remove a negation at the end of a direction.
        kept = []
        remaining = cls.CONTEXT_CHAR_BUDGET - 64
        for item in missing:
            size = len(cls._json(item)) + 1
            if size <= remaining:
                kept.append(item)
                remaining -= size
        return cls._json({"details": kept, "omitted": len(missing) - len(kept)})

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
        encoded = cls._json(lean)
        if len(encoded) <= json_budget:
            return cls._PREFIX + encoded
        # Real multi-scene chapters can overflow even the lean rendering.
        # Keep identity in binding, and send each active promise only once.
        # Complete state, prior hashes and all audit issues remain on grounding.
        obligations = lean["story_state_obligations"]
        lean["story_state_obligations"] = {
            "plan_revision": obligations.get("plan_revision"),
            "actionable_issues": [
                {k: item[k] for k in ("registry_id", "issue_type", "status", "proposal_required",
                                      "planned_target") if k in item}
                for item in obligations.get("actionable_issues", [])
            ],
        }
        lean["story_arc"] = {"title": arc.get("title"), "objective": str(arc.get("objective", ""))[:120]}
        lean["accepted_manuscript_continuity"] = [
            {k: item[k] for k in ("chapter_number", "accepted_revision", "ending_excerpt")}
            for item in lean["accepted_manuscript_continuity"]
        ]
        selected = lean["chapter_plan"]
        for key in ("chapter_plan_id", "arc_id", "revision", "summary"):
            selected.pop(key)
        for beat in selected["scene_beats"]:
            beat.pop("location_id")
        for limit in (160, 96, 64, 48, 32):
            if limit == 96:
                # Dense resolution chapters receive the complete targets in
                # a separate system message. Never truncate a registry ID.
                lean["story_state_obligations"] = {
                    "plan_revision": obligations.get("plan_revision"),
                    "separate_actionable_targets": len(obligations.get("actionable_issues", [])),
                }
            shortened = {
                **selected,
                "scene_beats": [
                    {**beat, "summary": beat["summary"][:limit]} for beat in selected["scene_beats"]
                ],
                "continuity_dependencies": [item[:limit] for item in selected["continuity_dependencies"]],
            }
            lean["chapter_plan"] = shortened
            encoded = cls._json(lean)
            if len(encoded) <= json_budget:
                return cls._PREFIX + encoded
            if limit == 96:
                lean["accepted_manuscript_continuity"] = lean["accepted_manuscript_continuity"][-1:]
                lean["story_arc"].pop("objective")
            if limit == 64:
                for beat in selected["scene_beats"]:
                    beat.pop("beat_id")
        raise ChapterWorkflowGroundingConflictError(
            "Chapter context cannot fit the grounded scene and obligation targets."
        )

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

    @staticmethod
    def _setup_target(registry_id: str, planned: str, dependencies: list[str]) -> str:
        """Retain an explicitly scheduled seed even in a single-scene prompt."""
        marker = re.compile(rf"(?<![A-Za-z0-9_-]){re.escape(registry_id)}(?![A-Za-z0-9_-])")
        anchors = list(dict.fromkeys(text for text in dependencies if marker.search(text)))
        if not anchors:
            return planned
        return (
            "本章只铺设线索，按章纲给出的具体方式留下可回查的正文证据。"
            "不得为提前兑现而另加事件。章纲原文：" + " ".join(anchors)
            + "\n长期关联：" + planned
        )

    def _story_state_obligation_context(
        self,
        novel_id: str,
        chapter_number: int,
        prior_snapshot: NovelStateSnapshot | None = None,
        *,
        chapter: ChapterPlan | None = None,
    ) -> dict[str, Any]:
        """Expose planned narrative debt without treating it as occurred state."""

        if prior_snapshot is None:
            prior_snapshot = self.story_state_storage.build_grounding_snapshot_before(
                novel_id, chapter_number,
            )
        try:
            report = self.story_state_service.obligation_report(
                novel_id,
                as_of_chapter=chapter_number,
                prior_snapshot=prior_snapshot,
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
                "actionable_issues": [],
                "overdue_outside_window": [],
            }

        payload = report.model_dump(mode="json")
        # An overdue registry item is still important audit/planning debt, but
        # its original window is no longer an authorized transition window for
        # this chapter.  Keep the complete report for counts and diagnostics;
        # expose only currently actionable entries to Writer/Review contracts.
        all_issues = payload.get("issues", [])
        if not isinstance(all_issues, list):
            all_issues = []
        annotated: list[dict[str, Any]] = []
        actionable: list[dict[str, Any]] = []
        outside_window: list[dict[str, Any]] = []
        for raw_issue in all_issues:
            if not isinstance(raw_issue, dict):
                continue
            issue = dict(raw_issue)
            issue_type = str(issue.get("issue_type") or "")
            start = int(issue.get("due_chapter_start") or 0)
            end = int(issue.get("due_chapter_end") or 0)
            in_window = start <= chapter_number <= end if start and end else False
            is_overdue = "overdue" in issue_type
            current_chapter_actionable = bool(in_window and not is_overdue)
            issue["current_chapter_actionable"] = current_chapter_actionable
            issue["proposal_required"] = bool(
                current_chapter_actionable and chapter_number == end
            )
            annotated.append(issue)
            if current_chapter_actionable:
                actionable.append(issue)
            else:
                outside_window.append(issue)
        if actionable:
            # Registry IDs and generic deadline messages carry no story meaning.
            # Read the exact promise for the current stage, excluding future payoffs.
            record = self.story_state_service.get_current_plan(novel_id)
            plan = record.plan
            if plan.plan_revision != payload["plan_revision"] or plan.novel_id != novel_id:
                raise ChapterWorkflowGroundingConflictError(
                    "Story State plan changed while resolving obligation targets."
                )
            targets = {}
            for thread in plan.threads:
                target = thread.objective
                if thread.thread_type == "character_goal":
                    target = f"{thread.title}。{thread.objective}"
                for stage in ("thread_introduction_due", "thread_resolution_due"):
                    targets[stage, thread.thread_id] = target
                if thread.thread_type == "character_goal":
                    targets["thread_introduction_due", thread.thread_id] = (
                        f"{thread.title}。本章引入该人物，须能从具体行为及身份辨认本人。"
                        f"不得借用他人行动，后续发展留待后文。全程目标：{thread.objective}"
                    )
            for question in plan.questions:
                for stage in ("question_open_due", "question_resolution_due"):
                    targets[stage, question.question_id] = question.question
            for clue in plan.foreshadows:
                targets["foreshadow_setup_due", clue.foreshadow_id] = clue.setup
                targets["foreshadow_payoff_due", clue.foreshadow_id] = clue.intended_payoff
            for issue in actionable:
                target = targets.get((issue["issue_type"], issue["registry_id"]))
                if not target:
                    raise ChapterWorkflowGroundingConflictError(
                        "Story State obligation lacks its planned target."
                    )
                if chapter is not None and issue["issue_type"] == "foreshadow_setup_due":
                    target = self._setup_target(
                        issue["registry_id"], target, chapter.continuity_dependencies,
                    )
                    # Preserve the original target for recovery comparison. A
                    # director-derived setup may quote the *future* outcome.
                    clue = next(c for c in plan.foreshadows if c.foreshadow_id == issue["registry_id"])
                    issue["payoff_window"] = [clue.earliest_payoff_chapter, clue.latest_payoff_chapter]
                issue["planned_target"] = target
        payload["issues"] = annotated
        payload["actionable_issues"] = actionable
        payload["overdue_outside_window"] = outside_window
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

        if chapter.metadata.get("archived") is True:
            raise ChapterWorkflowGroundingConflictError(
                "Selected Chapter Plan is archived; it cannot generate a chapter."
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

        plan_boundary = chapter.metadata.get("chapter_boundary_contract")
        request_boundary = request.metadata.get("chapter_boundary_contract")
        if plan_boundary is not None:
            try:
                plan_boundary = ChapterBoundaryContract.model_validate(plan_boundary).model_dump(
                    mode="json", exclude_defaults=True,
                )
                if request_boundary is not None:
                    request_boundary = ChapterBoundaryContract.model_validate(request_boundary).model_dump(
                        mode="json", exclude_defaults=True,
                    )
                    if request_boundary != plan_boundary:
                        raise ValueError("request boundary conflicts with accepted Chapter Plan")
            except (TypeError, ValueError) as exc:
                raise ChapterWorkflowGroundingConflictError(
                    f"Chapter Plan boundary contract is invalid or conflicting: {exc}"
                ) from exc
        elif request_boundary is not None:
            try:
                plan_boundary = ChapterBoundaryContract.model_validate(request_boundary).model_dump(
                    mode="json", exclude_defaults=True,
                )
            except (TypeError, ValueError) as exc:
                raise ChapterWorkflowGroundingConflictError(
                    f"Workflow boundary contract is invalid: {exc}"
                ) from exc

        book_revision_source_content = ""
        passage_run = None
        book_revision_source_excerpts: list[tuple[str, str]] = []
        book_revision_metadata: dict[str, Any] = {}
        scene_revision = False
        book_floor = None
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
                        workflow_storage=self.workflow_storage,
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
                or not task.matches_editorial_scope(request.metadata)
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
            if "chapter_word_count_out_of_range" in task.finding_codes:
                # Intersect the proven task's review window with the accepted
                # plan only after checking the original, unmodified contract.
                target = int(chapter.target_word_count or 0)
                bounds = dict(plan_boundary or {})
                try:
                    minimum, maximum = book_revision_window(target, bounds)
                except ValueError as exc:
                    raise ChapterWorkflowGroundingConflictError(str(exc)) from exc
                plan_boundary = {
                    **bounds, "minimum_non_whitespace_characters": minimum,
                    "maximum_non_whitespace_characters": maximum,
                }
            book_revision_source_content = accepted.content
            if PASSAGES in request.metadata:
                spec = BookPassages.model_validate(request.metadata[PASSAGES])
                if spec.retain:
                    passage_run = revision_service.manuscript_service.workflow_storage.get_run(spec.retain.run_id)
                    if passage_run["novel_id"] != request.novel_id:
                        raise ChapterWorkflowGroundingConflictError("Book edit run belongs to another novel.")
            # Only locate actual quotes in the accepted version. Old reasons,
            # scores and proposed transitions are never proof for a new draft.
            proposal = accepted.story_state_proposal
            compact = bool(task.workflow_metadata.get("book_revision_compact_output_contract"))
            if proposal and compact:
                for changes, field_name in (
                    (proposal.thread_changes, "thread_id"),
                    (proposal.question_changes, "question_id"),
                    (proposal.foreshadow_changes, "foreshadow_id"),
                ):
                    for change in changes:
                        excerpt = change.evidence.excerpt
                        if excerpt and len(excerpt) <= 240 and excerpt in accepted.content:
                            book_revision_source_excerpts.append((getattr(change, field_name), excerpt))
            book_revision_metadata = {
                key: request.metadata[key]
                for key in required
            }
            book_revision_metadata["generation_target"] = "book_revision"
            if compact:
                book_revision_metadata["book_revision_compact_output_contract"] = True
                if set(task.finding_codes) == {"chapter_word_count_out_of_range"}:
                    try:
                        source = revision_service.manuscript_service.workflow_storage.get_run(
                            accepted.source_workflow_run_id
                        )
                        book_floor = accepted_length_floor(source, accepted)
                    except (KeyError, TypeError, ValueError) as exc:
                        raise ChapterWorkflowGroundingConflictError(
                            "Cannot verify the accepted review before book reduction."
                        ) from exc
                    book_revision_metadata["book_revision_protected_quotes"] = len(book_floor.quotes)
                    book_revision_metadata["book_revision_baseline_run_id"] = source["run_id"]
                scene_revision = (
                    self._experimental_scene_revision
                    and book_floor is not None
                    and character_count(accepted.content) > plan_boundary["maximum_non_whitespace_characters"]
                    and chapter.target_word_count >= SEGMENTED_DRAFT_MIN_TARGET
                    and 2 <= len(chapter.scene_beats) <= 12
                    and not request.metadata.get("book_revision_terminal_contract")
                    and not request.metadata.get("disable_segmented_draft")
                )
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
            novel_state,
            chapter=chapter,
        )
        redraft = request.metadata.get("reviewed_redraft")
        if isinstance(redraft, dict) and redraft.get("action") in {
            "edit_before_rejected_extension", "recover_empty_completion_once",
        }:
            if (not chapter.closing_state or chapter.closing_state != redraft.get("closing_state")
                    or request.auto_rewrite or request.max_revision_rounds != 0
                    or request.metadata.get("disable_segmented_draft") is not True):
                raise ChapterWorkflowGroundingConflictError(
                    "Extension edit requires the original closing state and a single full edit."
                )
        if isinstance(redraft, dict) and redraft.get("action") in {
            "reject_misgrounded_draft_once", "continue_rejected_review_once", "reject_misreported_transition_once",
        }:
            if (redraft["action"] == "reject_misreported_transition_once"
                    and chapter.closing_state != redraft.get("closing_state")):
                raise ChapterWorkflowGroundingConflictError("Reviewed transition closing state changed.")
            if obligations["plan_revision"] != redraft.get("plan_revision") or not any(
                item["issue_type"] == "foreshadow_payoff_due"
                and item["registry_id"] == redraft.get("registry_id")
                and item["planned_target"] == redraft.get("planned_target")
                and item["proposal_required"]
                for item in obligations["actionable_issues"]
            ):
                raise ChapterWorkflowGroundingConflictError(
                    "Reviewed redraft no longer matches the planned payoff deadline."
                )
        late_book_policy = late_book_foreshadow_policy(
            chapter_number=chapter.chapter_number,
            total_chapters=self.novel_service.planned_chapter_count(request.novel_id),
        )
        selected_volume = [
            item.model_dump(mode="json")
            for item in plan.volume_plans
            if item.volume_number == arc.volume_number
        ][:1]
        current_plan_text = "\n".join([chapter.summary, *chapter.continuity_dependencies,
                                       *(beat.summary for beat in chapter.scene_beats)])
        excluded = {
            name for entity in (*bible.locations, *bible.characters, *bible.factions)
            for name in (entity.get("name"), entity.get("canonical_name")) if isinstance(name, str) and name
        }
        item_names = required_item_names(project.constraints, current_plan_text, excluded)
        described_items = plan_item_names(chapter.continuity_dependencies, excluded)
        lookback = 24 if described_items else (12 if item_names else self.ADJACENT_PREVIOUS_LIMIT)
        accepted_rows = self.manuscript_storage.list_accepted_before(
            request.novel_id, chapter.chapter_number, limit=lookback,
        )
        accepted_continuity = accepted_rows[-self.ADJACENT_PREVIOUS_LIMIT:]
        try:
            custody = custody_excerpts(accepted_rows[-12:], chapter.chapter_number, item_names)
            descriptions = item_description_excerpts(accepted_rows, chapter.chapter_number, described_items)
            custody = tuple(record for record in descriptions if record not in custody) + custody
        except (KeyError, TypeError, ValueError) as exc:
            raise ChapterWorkflowGroundingConflictError("Cannot verify accepted custody sources.") from exc
        dependencies = references(chapter.continuity_dependencies, chapter.chapter_number)
        try:
            schedule_context = adjacent_schedules(accepted_continuity, chapter.chapter_number, current_plan_text)
        except (KeyError, TypeError, ValueError) as exc:
            raise ChapterWorkflowGroundingConflictError("Cannot verify accepted schedule sources.") from exc
        continuity_sources = ()
        if dependencies:
            rows = self.manuscript_storage.list_accepted_before(
                request.novel_id, chapter.chapter_number, limit=len(dependencies), chapter_numbers=tuple(dependencies),
            )
            try:
                continuity_sources = tuple(ContinuitySource.load(row, dependencies) for row in rows)
            except (KeyError, TypeError, ValueError) as exc:
                raise ChapterWorkflowGroundingConflictError("Cannot verify accepted chapter references.") from exc
        resolution_evidence = ()
        targets = [item["planned_target"] for item in obligations["actionable_issues"]
                   if item["issue_type"] in {"thread_resolution_due", "question_resolution_due"}]
        if targets and novel_state.applied_delta_ids and not book_revision_source_content:
            try:
                sources = self.story_state_storage.recent_grounding_sources(novel_state)
                resolution_evidence = resolution_excerpts(sources, chapter.chapter_number, targets)
            except (KeyError, TypeError, ValueError, StoryStateConflictError) as exc:
                raise ChapterWorkflowGroundingConflictError("Cannot verify accepted resolution sources.") from exc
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
        brief = brief_from_project(project)
        narration = {
            key: value for key in ("genre", "language", "audience", "tones", "pov_strategy")
            if (value := getattr(brief, key))
        }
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
            # The workflow may use the same read-only Story State service to
            # discard model proposals that cannot be accepted for this
            # chapter.  This is a capability marker so synthetic test
            # groundings and legacy callers do not silently query storage.
            "story_state_validation_enabled": True,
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
            "story_state_obligation_targets": {
                item["registry_id"]: item["planned_target"]
                for item in obligations["actionable_issues"]
            },
            "planned_total_chapters": late_book_policy["total_chapters"],
            "late_book_foreshadow_policy": late_book_policy,
            "late_book_foreshadow_cutoff_chapter": late_book_policy[
                "cutoff_chapter"
            ],
            "late_book_foreshadow_closed": late_book_policy["is_late_book"],
            "occurred_foreshadow_ids": [
                key for key, value in novel_state.foreshadow_states.items()
                if value != "planned"
            ],
            "memory_query": memory_query,
            "planning_freshness_validated": True,
        }
        if plan_boundary is not None:
            metadata["chapter_boundary_contract"] = plan_boundary
        metadata.update(book_revision_metadata)
        if dependencies:
            metadata["accepted_dependency_sources"] = [
                dict(chapter_number=s.chapter, revision=s.revision,
                     manuscript_chapter_id=s.manuscript_id, content_sha256=s.content_hash)
                for s in continuity_sources
            ]
        scene_source = None
        if scene_revision:
            try:
                scene_source = BookSceneSource.verified(source, accepted, scene_plan, request.novel_id)
            except (KeyError, ValueError, TypeError) as exc:
                raise ChapterWorkflowGroundingConflictError(
                    "Cannot verify the accepted source for book scene revision."
                ) from exc
            if scene_source:
                metadata["book_revision_scene_source_run_id"] = scene_source.run_id
                # Name windows are experimental too. Only the verified source
                # activates them, never a field supplied in request metadata.
                owners = {f"THREAD-CHAR-{arc.character_id}": arc.character_name for arc in plan.character_arcs}
                for obligation in obligations["actionable_issues"]:
                    if obligation["issue_type"] == "thread_introduction_due":
                        name = owners.get(obligation["registry_id"])
                        if name:
                            obligation["owner_name"] = name
        introductions = self._scene_introductions(plan, scene_plan.scenes, obligations)
        return ChapterWorkflowGrounding(
            message=message,
            metadata=metadata,
            narration=self._json(narration),
            scene_details=self._scene_details(chapter, message),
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
                    "character_introductions": introductions[index],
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
            actionable_story_state_obligations=tuple(
                obligations.get("actionable_issues", obligations.get("issues", []))[:64]
            ),
            book_revision_source_content=book_revision_source_content,
            book_passage_run=passage_run,
            book_revision_source_excerpts=tuple(book_revision_source_excerpts[:12]),
            book_scene_source=scene_source,
            book_length_floor=book_floor,
            continuity_sources=continuity_sources,
            schedule_context=schedule_context,
            custody_evidence=custody,
            resolution_evidence=resolution_evidence,
            continuity_dependencies=tuple(chapter.continuity_dependencies),
            protect_record_legibility=any(
                needs_legible_record(chapter.chapter_number, item.chapter_number, item.continuity_dependencies)
                for item in chapters if item.chapter_number > chapter.chapter_number
                and not item.is_stale and item.metadata.get("archived") is not True
            ),
            previous_dependencies=next((
                tuple(item.continuity_dependencies) for item in chapters
                if item.chapter_number == chapter.chapter_number - 1 and not item.is_stale
            ), ()),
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
