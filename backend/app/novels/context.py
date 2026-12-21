from __future__ import annotations

import json

from typing import Any

from .schemas import NovelEntity
from .service import NovelProjectService
from .storage import NovelProjectNotFoundError


class CanonContextBuilder:
    """Builds a bounded P0 Canon block for LLM agents."""

    CONTEXT_CHAR_BUDGET = 3600
    # Only if a bound chapter's mandatory records alone overflow the normal
    # block. Optional profiles and setting descriptions never use this space.
    CHAPTER_CORE_CHAR_BUDGET = 16000
    ENTITY_LIMIT = 32
    _CHARACTER_CANON_KEYS = (
        "gender",
        "role",
        "identity",
        "background",
        "description",
        "relationships",
        "abilities",
        "faction",
    )

    def __init__(
        self,
        service: NovelProjectService | None = None,
    ) -> None:
        self.service = service or NovelProjectService()

    @staticmethod
    def _compact(
        value: Any,
        *,
        text_limit: int,
        list_limit: int,
        dict_limit: int,
    ) -> Any:
        if isinstance(value, str):
            if len(value) <= text_limit:
                return value
            return value[:text_limit].rstrip() + "…"
        if isinstance(value, list):
            return [
                CanonContextBuilder._compact(
                    item,
                    text_limit=text_limit,
                    list_limit=list_limit,
                    dict_limit=dict_limit,
                )
                for item in value[:list_limit]
            ]
        if isinstance(value, dict):
            return {
                str(key): CanonContextBuilder._compact(
                    item,
                    text_limit=text_limit,
                    list_limit=list_limit,
                    dict_limit=dict_limit,
                )
                for key, item in list(value.items())[:dict_limit]
            }
        return value

    @staticmethod
    def _entity_item(
        entity: NovelEntity,
        story_bible_character: dict[str, Any] | None,
    ) -> dict[str, Any]:
        item: dict[str, Any] = {
            "entity_id": entity.entity_id,
            "entity_type": entity.entity_type,
            "canonical_name": entity.canonical_name,
            "aliases": entity.aliases,
        }
        if entity.description:
            item["description"] = entity.description

        if story_bible_character:
            facts = {
                key: story_bible_character[key]
                for key in CanonContextBuilder._CHARACTER_CANON_KEYS
                if key in story_bible_character
                and story_bible_character[key] not in (None, "", [], {})
            }
            if facts:
                item["canon_profile"] = facts
        return item

    @staticmethod
    def _active_ids(
        values: list[str] | None,
    ) -> list[str]:
        result: list[str] = []
        seen: set[str] = set()
        for value in values or []:
            entity_id = str(value or "").strip()
            if not entity_id or entity_id in seen:
                continue
            seen.add(entity_id)
            result.append(entity_id)
        return result

    def _load_entities(
        self,
        novel_id: str,
        active_entity_ids: list[str],
    ) -> tuple[list[NovelEntity], list[str]]:
        if not active_entity_ids:
            return (
                self.service.list_entities(
                    novel_id,
                    limit=self.ENTITY_LIMIT,
                ),
                [],
            )

        entities: list[NovelEntity] = []
        unresolved: list[str] = []
        for entity_id in active_entity_ids[: self.ENTITY_LIMIT]:
            try:
                entities.append(
                    self.service.get_entity(
                        novel_id,
                        entity_id,
                    )
                )
            except NovelProjectNotFoundError:
                unresolved.append(entity_id)
        return entities, unresolved

    @classmethod
    def _render(cls, payload: dict[str, Any], *, grounded_chapter: bool = False) -> str:
        prefix = (
            "[CANON FACTS - MUST NOT VIOLATE]\n"
            "This is P0 authoritative novel identity and hard-setting context.\n"
            "Canonical entity_id determines identity; names are display values.\n"
            "Lower-priority Memory/RAG evidence must not override this block.\n"
            "Do not treat world truth as POV knowledge unless explicitly supplied.\n"
        )

        def render(value: dict[str, Any]) -> str:
            return prefix + json.dumps(value, ensure_ascii=False, separators=(",", ":"))

        # Shrink descriptions, never the list of active identities or the
        # restrictions and exceptions that give a rule its meaning.
        identities = [
            {key: entity[key] for key in ("entity_id", "entity_type", "canonical_name", "aliases")}
            for entity in payload["entities"]
        ]
        core = {
            key: payload[key] for key in (
                "priority", "source_revisions", "rules", "hard_constraints", "unresolved_entity_ids",
            )
        }
        core["entities"] = identities
        passes = (
            (480, 16, 20),
            (320, 12, 16),
            (220, 8, 12),
            (140, 6, 10),
            (96, 4, 8),
        )

        for text_limit, list_limit, dict_limit in passes:
            def compact(value: Any) -> Any:
                return cls._compact(value, text_limit=text_limit, list_limit=list_limit, dict_limit=dict_limit)

            enriched = []
            for identity, entity in zip(identities, payload["entities"], strict=True):
                details = compact({k: v for k, v in entity.items() if k not in identity})
                profile = details.get("canon_profile", {})
                if profile.get("description") == details.get("description"):
                    profile.pop("description", None)
                enriched.append({**identity, **details})
            rendered = render({
                **core, "entities": enriched, "style_guide": payload["style_guide"],
                "world": compact(payload["world"]), "themes": compact(payload["themes"]),
            })
            if len(rendered) <= cls.CONTEXT_CHAR_BUDGET:
                return rendered

        # Keep character roles and style before spending space on biographies.
        roles = [
            {**identity, "canon_profile": {"role": role}} if (role := entity.get("canon_profile", {}).get("role"))
            else identity for identity, entity in zip(identities, payload["entities"], strict=True)
        ]
        for candidate in (
            {**core, "style_guide": payload["style_guide"], "entities": roles},
            {**core, "style_guide": payload["style_guide"]},
            {**core, "entities": roles}, core,
        ):
            rendered = render(candidate)
            if len(rendered) <= cls.CONTEXT_CHAR_BUDGET:
                return rendered

        if grounded_chapter:
            if len(rendered) <= cls.CHAPTER_CORE_CHAR_BUDGET:
                return rendered
            raise ValueError("Complete chapter identities and rules exceed the Canon context budget.")

        # Unscoped lookups may list the whole book. Keep complete records and
        # make omissions explicit instead of presenting partial rules as facts.
        result = {"priority": core["priority"], "source_revisions": core["source_revisions"],
                  "omitted_records": sum(len(core[k]) for k in (
                      "rules", "hard_constraints", "entities", "unresolved_entity_ids",
                  ))}
        for key in ("hard_constraints", "rules", "entities", "unresolved_entity_ids"):
            for record in core[key]:
                candidate = {**result, key: [*result.get(key, []), record],
                             "omitted_records": result["omitted_records"] - 1}
                if len(render(candidate)) <= cls.CONTEXT_CHAR_BUDGET:
                    result = candidate
        return render(result)

    async def build(
        self,
        novel_id: str,
        *,
        active_entity_ids: list[str] | None = None,
        grounded_chapter: bool = False,
    ) -> str:
        novel_id = str(novel_id or "").strip()
        if not novel_id:
            return ""

        try:
            project = self.service.get_project(novel_id)
            bible = self.service.get_story_bible(novel_id)
            active_ids = self._active_ids(active_entity_ids)
            entities, unresolved = self._load_entities(
                novel_id,
                active_ids,
            )
        except NovelProjectNotFoundError:
            return ""

        bible_characters = {
            str(character.get("entity_id")): character
            for character in bible.characters
            if isinstance(character, dict)
            and character.get("entity_id")
        }
        payload = {
            "priority": "P0_CANON",
            "source_revisions": {
                "project_revision": project.revision,
                "story_bible_revision": bible.revision,
            },
            "hard_constraints": project.constraints,
            "style_guide": project.style_guide,
            "world": bible.world,
            "rules": bible.rules,
            "themes": bible.themes,
            "entities": [
                self._entity_item(
                    entity,
                    bible_characters.get(entity.entity_id),
                )
                for entity in entities
            ],
            "unresolved_entity_ids": unresolved,
        }

        if not any(
            payload[key]
            for key in (
                "hard_constraints",
                "style_guide",
                "world",
                "rules",
                "themes",
                "entities",
                "unresolved_entity_ids",
            )
        ):
            return ""
        return self._render(payload, grounded_chapter=grounded_chapter)


canon_context_builder = CanonContextBuilder()
