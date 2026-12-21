from __future__ import annotations

import json
from json import JSONDecoder
from typing import Any

from pydantic import ValidationError

from .schemas import StoryBibleCandidate


class StoryBibleOutputError(ValueError):
    def __init__(
        self,
        message: str,
        *,
        rejected_candidates: list[dict[str, Any]] | None = None,
        allow_final_retry: bool = False,
    ) -> None:
        super().__init__(message)
        self.rejected_candidates = list(rejected_candidates or [])
        self.allow_final_retry = allow_final_retry


def extract_json_object(content: str) -> dict:
    text = (content or "").strip()
    if not text:
        raise StoryBibleOutputError(
            "Story Bible generator returned empty content."
        )

    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].strip().startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()

    start = text.find("{")
    if start < 0:
        raise StoryBibleOutputError(
            "Story Bible output does not contain a JSON object."
        )

    decoder = JSONDecoder()
    last_error: json.JSONDecodeError | None = None
    required_root_keys = {"world", "characters", "locations", "rules", "themes"}
    flattened_root_keys = {"characters", "locations", "rules", "themes"}
    world_keys = {
        "name",
        "era",
        "premise",
        "geography",
        "society",
        "technology_or_magic",
        "history",
        "current_tensions",
        "atmosphere",
    }
    for index in range(start, len(text)):
        if text[index] != "{":
            continue
        try:
            value, _ = decoder.raw_decode(text[index:])
        except json.JSONDecodeError as exc:
            last_error = exc
            continue
        if (
            isinstance(value, dict)
            and (
                required_root_keys.issubset(value)
                or (
                    flattened_root_keys.issubset(value)
                    and bool(world_keys.intersection(value))
                )
            )
        ):
            return value

    if last_error is not None:
        raise StoryBibleOutputError(
            f"Story Bible output is not valid JSON: {last_error.msg}"
        ) from last_error

    raise StoryBibleOutputError(
        "Story Bible JSON root must be one complete candidate object."
    )


def normalize_story_bible_payload(payload: dict) -> dict:
    """Normalize narrow, unambiguous model aliases before strict validation."""
    normalized = dict(payload)
    world_keys = {
        "name",
        "era",
        "premise",
        "geography",
        "society",
        "technology_or_magic",
        "history",
        "current_tensions",
        "atmosphere",
    }
    flattened_world = {
        key: normalized.pop(key)
        for key in list(normalized)
        if key in world_keys
    }
    if flattened_world:
        existing_world = normalized.get("world")
        world = dict(existing_world) if isinstance(existing_world, dict) else {}
        for key, value in flattened_world.items():
            if world.get(key) in (None, "", [], {}):
                world[key] = value
        normalized["world"] = world

    for section in ("characters", "factions"):
        items = normalized.get(section)
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            relationships = item.get("relationships")
            if isinstance(relationships, list):
                item["relationships"] = [
                    value
                    if isinstance(value, dict)
                    else {"description": str(value)}
                    for value in relationships
                ]
    timeline = normalized.get("timeline")
    if not isinstance(timeline, list):
        return normalized

    events: list[dict] = []
    next_order = 1
    for item in timeline:
        if not isinstance(item, dict):
            events.append(item)
            continue
        if "order" in item and "event" in item:
            events.append(item)
            try:
                next_order = max(next_order, int(item["order"]) + 1)
            except (TypeError, ValueError):
                pass
            continue
        epoch = item.get("epoch")
        epoch_events = item.get("events")
        if isinstance(epoch_events, list) and epoch_events:
            for event in epoch_events:
                if not isinstance(event, str) or not event.strip():
                    continue
                normalized_event = {
                    "order": next_order,
                    "event": event.strip(),
                }
                if isinstance(epoch, str) and epoch.strip():
                    normalized_event["public_knowledge"] = epoch.strip()
                events.append(normalized_event)
                next_order += 1
            continue
        events.append(item)
    normalized["timeline"] = events
    return normalized


def parse_story_bible_candidate(content: str) -> StoryBibleCandidate:
    try:
        return StoryBibleCandidate.model_validate(
            normalize_story_bible_payload(extract_json_object(content))
        )
    except ValidationError as exc:
        raise StoryBibleOutputError(
            "Story Bible JSON failed candidate validation: " + str(exc)
        ) from exc
