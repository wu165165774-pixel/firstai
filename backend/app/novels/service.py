from __future__ import annotations

from typing import Any

from .schemas import (
    BookBrief,
    BookBriefUpdate,
    ChapterPlan,
    ChapterPlanCreate,
    ChapterPlanRevision,
    ChapterPlanUpdate,
    EntityResolution,
    EntityResolveRequest,
    NovelPlan,
    NovelPlanRevision,
    NovelPlanUpdate,
    NovelEntity,
    NovelEntityCreate,
    NovelEntityUpdate,
    NovelProject,
    NovelProjectCreate,
    NovelProjectUpdate,
    StoryArc,
    StoryArcCreate,
    StoryArcRevision,
    StoryArcUpdate,
    StoryBible,
    StoryBibleEntityAlignRequest,
    StoryBibleEntityAlignment,
    StoryBibleRevision,
    StoryBibleUpdate,
    normalize_entity_name,
)
from .storage import (
    NovelEntityReferenceError,
    NovelProjectNotFoundError,
    NovelProjectStorage,
)


class NovelProjectService:

    def __init__(
        self,
        storage: NovelProjectStorage | None = None,
    ) -> None:
        self.storage = storage or NovelProjectStorage()

    def create_project(
        self,
        payload: NovelProjectCreate,
    ) -> NovelProject:
        return self.storage.create_project(payload)

    def get_project(
        self,
        novel_id: str,
    ) -> NovelProject:
        return self.storage.get_project(novel_id)

    def list_projects(
        self,
        *,
        user_id: str | None = None,
        status: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[NovelProject]:
        return self.storage.list_projects(
            user_id=user_id,
            status=status,
            limit=limit,
            offset=offset,
        )

    def update_project(
        self,
        novel_id: str,
        payload: NovelProjectUpdate,
    ) -> NovelProject:
        return self.storage.update_project(
            novel_id,
            payload,
        )

    def get_book_brief(
        self,
        novel_id: str,
    ) -> BookBrief:
        return self._book_brief_from_project(
            self.storage.get_project(novel_id)
        )

    def update_book_brief(
        self,
        novel_id: str,
        payload: BookBriefUpdate,
    ) -> BookBrief:
        project = self.storage.get_project(novel_id)
        values = payload.model_dump(exclude_unset=True)
        expected_revision = values.pop(
            "expected_project_revision"
        )

        project_fields = {
            "title",
            "genre",
            "premise",
            "language",
            "target_word_count",
            "style_guide",
            "constraints",
        }
        extension_fields = {
            "audience",
            "tones",
            "pov_strategy",
            "chapter_target_word_count",
            "ending_constraint",
            "additional_requirements",
        }
        project_updates = {
            key: value
            for key, value in values.items()
            if key in project_fields
        }

        extension_updates = {
            key: value
            for key, value in values.items()
            if key in extension_fields
        }
        if extension_updates:
            metadata = dict(project.metadata)
            current_extension = metadata.get("book_brief")
            extension = (
                dict(current_extension)
                if isinstance(current_extension, dict)
                else {}
            )
            extension.update(extension_updates)
            extension["schema_version"] = 1
            metadata["book_brief"] = extension
            project_updates["metadata"] = metadata

        updated = self.storage.update_project(
            novel_id,
            NovelProjectUpdate(
                expected_revision=expected_revision,
                **project_updates,
            ),
        )
        return self._book_brief_from_project(updated)

    @staticmethod
    def _book_brief_from_project(
        project: NovelProject,
    ) -> BookBrief:
        raw_extension = project.metadata.get("book_brief")
        extension = (
            raw_extension
            if isinstance(raw_extension, dict)
            else {}
        )

        def string_list(value: Any) -> list[str]:
            if not isinstance(value, list):
                return []
            return [
                str(item).strip()
                for item in value
                if str(item).strip()
            ]

        try:
            chapter_target_word_count = int(
                extension.get("chapter_target_word_count") or 0
            )
        except (TypeError, ValueError):
            chapter_target_word_count = 0
        chapter_target_word_count = max(
            chapter_target_word_count,
            0,
        )

        blocking_fields: list[str] = []
        if not project.premise.strip():
            blocking_fields.append("premise")
        if project.target_word_count <= 0:
            blocking_fields.append("target_word_count")

        audience = str(extension.get("audience") or "").strip()
        tones = string_list(extension.get("tones"))
        pov_strategy = str(
            extension.get("pov_strategy") or ""
        ).strip()
        ending_constraint = str(
            extension.get("ending_constraint") or ""
        ).strip()
        advisory_fields = [
            field
            for field, missing in (
                ("genre", not project.genre.strip()),
                ("audience", not audience),
                ("tones", not tones),
                ("pov_strategy", not pov_strategy),
                (
                    "chapter_target_word_count",
                    chapter_target_word_count <= 0,
                ),
                (
                    "ending_constraint",
                    not ending_constraint,
                ),
            )
            if missing
        ]

        estimated_chapter_count = None
        if (
            project.target_word_count > 0
            and chapter_target_word_count > 0
        ):
            estimated_chapter_count = (
                project.target_word_count
                + chapter_target_word_count
                - 1
            ) // chapter_target_word_count

        return BookBrief(
            novel_id=project.novel_id,
            project_revision=project.revision,
            title=project.title,
            genre=project.genre,
            premise=project.premise,
            language=project.language,
            target_word_count=project.target_word_count,
            style_guide=project.style_guide,
            constraints=project.constraints,
            audience=audience,
            tones=tones,
            pov_strategy=pov_strategy,
            chapter_target_word_count=chapter_target_word_count,
            ending_constraint=ending_constraint,
            additional_requirements=string_list(
                extension.get("additional_requirements")
            ),
            estimated_chapter_count=estimated_chapter_count,
            is_ready_for_outline=not blocking_fields,
            blocking_fields=blocking_fields,
            advisory_fields=advisory_fields,
            updated_at=project.updated_at,
        )

    def get_story_bible(
        self,
        novel_id: str,
    ) -> StoryBible:
        return self.storage.get_story_bible(novel_id)

    def update_story_bible(
        self,
        novel_id: str,
        payload: StoryBibleUpdate,
        *,
        expected_project_revision: int | None = None,
    ) -> StoryBible:
        references: list[tuple[str, str, str, str]] = []
        if payload.characters is not None:
            references.extend(
                (
                    str(character.get("entity_id") or "").strip(),
                    "character",
                    str(
                        character.get("canonical_name")
                        or character.get("name")
                        or ""
                    ).strip(),
                    f"story_bible.characters[{index}]",
                )
                for index, character in enumerate(payload.characters)
                if isinstance(character, dict)
                and character.get("entity_id")
            )
        if payload.locations is not None:
            references.extend(
                (
                    str(location.get("entity_id") or "").strip(),
                    "location",
                    str(
                        location.get("canonical_name")
                        or location.get("name")
                        or ""
                    ).strip(),
                    f"story_bible.locations[{index}]",
                )
                for index, location in enumerate(payload.locations)
                if isinstance(location, dict)
                and location.get("entity_id")
            )
        if references:
            self._validate_entity_references(
                novel_id,
                references,
                only_when_registry_exists=False,
            )
        return self.storage.update_story_bible(
            novel_id,
            payload,
            expected_project_revision=expected_project_revision,
        )

    def align_story_bible_entities(
        self,
        novel_id: str,
        payload: StoryBibleEntityAlignRequest,
    ) -> StoryBibleEntityAlignment:
        return self.storage.align_story_bible_entities(
            novel_id,
            payload,
        )

    def list_story_bible_revisions(
        self,
        novel_id: str,
        *,
        limit: int = 100,
    ) -> list[StoryBibleRevision]:
        return self.storage.list_story_bible_revisions(
            novel_id,
            limit=limit,
        )

    def get_story_bible_revision(
        self,
        novel_id: str,
        revision: int,
    ) -> StoryBibleRevision:
        return self.storage.get_story_bible_revision(
            novel_id,
            revision,
        )

    def create_entity(
        self,
        novel_id: str,
        payload: NovelEntityCreate,
    ) -> NovelEntity:
        return self.storage.create_entity(
            novel_id,
            payload,
        )

    def list_entities(
        self,
        novel_id: str,
        *,
        entity_type: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[NovelEntity]:
        return self.storage.list_entities(
            novel_id,
            entity_type=entity_type,
            limit=limit,
            offset=offset,
        )

    def get_entity(
        self,
        novel_id: str,
        entity_id: str,
    ) -> NovelEntity:
        return self.storage.get_entity(
            novel_id,
            entity_id,
        )

    def update_entity(
        self,
        novel_id: str,
        entity_id: str,
        payload: NovelEntityUpdate,
    ) -> NovelEntity:
        return self.storage.update_entity(
            novel_id,
            entity_id,
            payload,
        )

    def resolve_entity(
        self,
        novel_id: str,
        payload: EntityResolveRequest,
    ) -> EntityResolution:
        return self.storage.resolve_entity(
            novel_id,
            payload,
        )

    def _validate_entity_references(
        self,
        novel_id: str,
        references: list[tuple[str, str, str, str]],
        *,
        only_when_registry_exists: bool = True,
    ) -> None:
        if not references:
            return

        loaded: dict[str, NovelEntity] = {}
        if only_when_registry_exists:
            enabled_types = {
                entity_type
                for _, entity_type, _, _ in references
                if self.storage.list_entities(
                    novel_id,
                    entity_type=entity_type,
                    limit=1,
                )
            }
            selected: list[tuple[str, str, str, str]] = []
            for reference in references:
                entity_id, entity_type, _, _ = reference
                try:
                    loaded[entity_id] = self.storage.get_entity(
                        novel_id,
                        entity_id,
                    )
                except NovelProjectNotFoundError:
                    if entity_type not in enabled_types:
                        continue
                selected.append(reference)
            references = selected
            if not references:
                return

        for entity_id, entity_type, display_name, source in references:
            if not entity_id:
                continue

            entity = loaded.get(entity_id)
            if entity is None:
                try:
                    entity = self.storage.get_entity(
                        novel_id,
                        entity_id,
                    )
                except NovelProjectNotFoundError as exc:
                    raise NovelEntityReferenceError(
                        "Unknown canonical entity reference: "
                        f"source={source}, entity_id={entity_id}"
                    ) from exc
                loaded[entity_id] = entity

            if entity.entity_type != entity_type:
                raise NovelEntityReferenceError(
                    "Canonical entity type mismatch: "
                    f"source={source}, entity_id={entity_id}, "
                    f"expected={entity_type}, actual={entity.entity_type}"
                )

            if display_name:
                valid_names = {
                    normalize_entity_name(entity.canonical_name),
                    *(
                        normalize_entity_name(alias)
                        for alias in entity.aliases
                    ),
                }
                if normalize_entity_name(display_name) not in valid_names:
                    raise NovelEntityReferenceError(
                        "Canonical entity ID/name conflict: "
                        f"source={source}, entity_id={entity_id}, "
                        f"name={display_name}, "
                        f"canonical_name={entity.canonical_name}"
                    )

    @staticmethod
    def _planning_entity_references(
        target: str,
        value: Any,
    ) -> list[tuple[str, str, str, str]]:
        references: list[tuple[str, str, str, str]] = []

        if target == "novel_plan":
            for beat_index, plot_beat in enumerate(
                getattr(value, "main_plot", None) or []
            ):
                for entity_index, entity_id in enumerate(
                    plot_beat.character_ids
                ):
                    references.append(
                        (
                            entity_id,
                            "character",
                            "",
                            "main_plot"
                            f"[{beat_index}].character_ids[{entity_index}]",
                        )
                    )
            for index, arc in enumerate(
                getattr(value, "character_arcs", None) or []
            ):
                references.append(
                    (
                        arc.character_id,
                        "character",
                        getattr(arc, "character_name", ""),
                        f"character_arcs[{index}]",
                    )
                )

        elif target == "story_arc":
            for index, progression in enumerate(
                getattr(value, "character_progression", None) or []
            ):
                references.append(
                    (
                        progression.character_id,
                        "character",
                        progression.character_name,
                        f"character_progression[{index}]",
                    )
                )
            for beat_index, turning_point in enumerate(
                getattr(value, "turning_points", None) or []
            ):
                for entity_index, entity_id in enumerate(
                    turning_point.character_ids
                ):
                    references.append(
                        (
                            entity_id,
                            "character",
                            "",
                            "turning_points"
                            f"[{beat_index}].character_ids[{entity_index}]",
                        )
                    )

        elif target == "chapter_plan":
            pov_character_id = getattr(
                value,
                "pov_character_id",
                None,
            )
            if pov_character_id:
                references.append(
                    (
                        pov_character_id,
                        "character",
                        getattr(value, "pov_character_name", ""),
                        "pov_character_id",
                    )
                )
            for beat_index, beat in enumerate(
                getattr(value, "scene_beats", None) or []
            ):
                for entity_index, entity_id in enumerate(
                    beat.character_ids
                ):
                    references.append(
                        (
                            entity_id,
                            "character",
                            "",
                            "scene_beats"
                            f"[{beat_index}].character_ids[{entity_index}]",
                        )
                    )
                if beat.location_id:
                    references.append(
                        (
                            beat.location_id,
                            "location",
                            "",
                            f"scene_beats[{beat_index}].location_id",
                        )
                    )

        return references

    def validate_planning_entity_references(
        self,
        novel_id: str,
        target: str,
        value: Any,
    ) -> None:
        self._validate_entity_references(
            novel_id,
            self._planning_entity_references(target, value),
        )

    def get_novel_plan(
        self,
        novel_id: str,
    ) -> NovelPlan:
        return self.storage.get_novel_plan(novel_id)

    def update_novel_plan(
        self,
        novel_id: str,
        payload: NovelPlanUpdate,
        *,
        expected_project_revision: int | None = None,
        expected_story_bible_revision: int | None = None,
    ) -> NovelPlan:
        self.validate_planning_entity_references(
            novel_id,
            "novel_plan",
            payload,
        )
        return self.storage.update_novel_plan(
            novel_id,
            payload,
            expected_project_revision=expected_project_revision,
            expected_story_bible_revision=expected_story_bible_revision,
        )

    def list_novel_plan_revisions(
        self,
        novel_id: str,
        *,
        limit: int = 100,
    ) -> list[NovelPlanRevision]:
        return self.storage.list_novel_plan_revisions(
            novel_id,
            limit=limit,
        )

    def get_novel_plan_revision(
        self,
        novel_id: str,
        revision: int,
    ) -> NovelPlanRevision:
        return self.storage.get_novel_plan_revision(
            novel_id,
            revision,
        )

    def create_story_arc(
        self,
        novel_id: str,
        payload: StoryArcCreate,
        *,
        expected_project_revision: int | None = None,
        expected_story_bible_revision: int | None = None,
        expected_novel_plan_revision: int | None = None,
    ) -> StoryArc:
        self.validate_planning_entity_references(
            novel_id,
            "story_arc",
            payload,
        )
        return self.storage.create_story_arc(
            novel_id,
            payload,
            expected_project_revision=expected_project_revision,
            expected_story_bible_revision=expected_story_bible_revision,
            expected_novel_plan_revision=expected_novel_plan_revision,
        )

    def list_story_arcs(
        self,
        novel_id: str,
        *,
        volume_number: int | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[StoryArc]:
        return self.storage.list_story_arcs(
            novel_id,
            volume_number=volume_number,
            limit=limit,
            offset=offset,
        )

    def get_story_arc(
        self,
        novel_id: str,
        arc_id: str,
    ) -> StoryArc:
        return self.storage.get_story_arc(
            novel_id,
            arc_id,
        )

    def update_story_arc(
        self,
        novel_id: str,
        arc_id: str,
        payload: StoryArcUpdate,
    ) -> StoryArc:
        self.validate_planning_entity_references(
            novel_id,
            "story_arc",
            payload,
        )
        return self.storage.update_story_arc(
            novel_id,
            arc_id,
            payload,
        )

    def list_story_arc_revisions(
        self,
        novel_id: str,
        arc_id: str,
        *,
        limit: int = 100,
    ) -> list[StoryArcRevision]:
        return self.storage.list_story_arc_revisions(
            novel_id,
            arc_id,
            limit=limit,
        )

    def get_story_arc_revision(
        self,
        novel_id: str,
        arc_id: str,
        revision: int,
    ) -> StoryArcRevision:
        return self.storage.get_story_arc_revision(
            novel_id,
            arc_id,
            revision,
        )

    def create_chapter_plan(
        self,
        novel_id: str,
        payload: ChapterPlanCreate,
        *,
        expected_project_revision: int | None = None,
        expected_story_bible_revision: int | None = None,
        expected_novel_plan_revision: int | None = None,
        expected_story_arc_revision: int | None = None,
    ) -> ChapterPlan:
        self.validate_planning_entity_references(
            novel_id,
            "chapter_plan",
            payload,
        )
        return self.storage.create_chapter_plan(
            novel_id,
            payload,
            expected_project_revision=expected_project_revision,
            expected_story_bible_revision=expected_story_bible_revision,
            expected_novel_plan_revision=expected_novel_plan_revision,
            expected_story_arc_revision=expected_story_arc_revision,
        )

    def list_chapter_plans(
        self,
        novel_id: str,
        *,
        arc_id: str | None = None,
        volume_number: int | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[ChapterPlan]:
        return self.storage.list_chapter_plans(
            novel_id,
            arc_id=arc_id,
            volume_number=volume_number,
            limit=limit,
            offset=offset,
        )

    def get_chapter_plan(
        self,
        novel_id: str,
        chapter_plan_id: str,
    ) -> ChapterPlan:
        return self.storage.get_chapter_plan(
            novel_id,
            chapter_plan_id,
        )

    def update_chapter_plan(
        self,
        novel_id: str,
        chapter_plan_id: str,
        payload: ChapterPlanUpdate,
    ) -> ChapterPlan:
        self.validate_planning_entity_references(
            novel_id,
            "chapter_plan",
            payload,
        )
        return self.storage.update_chapter_plan(
            novel_id,
            chapter_plan_id,
            payload,
        )

    def list_chapter_plan_revisions(
        self,
        novel_id: str,
        chapter_plan_id: str,
        *,
        limit: int = 100,
    ) -> list[ChapterPlanRevision]:
        return self.storage.list_chapter_plan_revisions(
            novel_id,
            chapter_plan_id,
            limit=limit,
        )

    def get_chapter_plan_revision(
        self,
        novel_id: str,
        chapter_plan_id: str,
        revision: int,
    ) -> ChapterPlanRevision:
        return self.storage.get_chapter_plan_revision(
            novel_id,
            chapter_plan_id,
            revision,
        )
