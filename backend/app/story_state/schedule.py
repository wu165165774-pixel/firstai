from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence

from app.novels.schemas import ChapterPlan
from .schemas import (
    StoryStatePlan, StoryStatePlanRecord,
    StoryStateScheduleChapterSource, StoryStateScheduleRepairSource,
)


def _digest(value: object) -> str:
    return hashlib.sha256(json.dumps(
        value, ensure_ascii=False, separators=(",", ":"), sort_keys=True,
    ).encode("utf-8")).hexdigest()


def character_schedule_repair_candidate(
    base: StoryStatePlanRecord, chapters: Sequence[ChapterPlan],
) -> StoryStatePlan:
    """Re-derive only legacy character introductions, never occurred state."""
    plan = base.plan
    if plan.source.source_type != "full_book_blueprint":
        raise ValueError("Schedule repair requires an original full-book Blueprint plan.")
    if _digest(plan.model_dump(mode="json")) != base.plan_digest:
        raise ValueError("Base Story State plan content digest mismatch.")
    book_end = max((item.resolution_chapter_end for item in plan.threads), default=0)
    ordered = sorted(chapters, key=lambda item: (item.chapter_number, item.chapter_plan_id))
    if not book_end or [item.chapter_number for item in ordered] != list(range(1, book_end + 1)):
        raise ValueError("Schedule repair requires complete accepted Chapter Plan coordinates.")
    sources = []
    first: dict[str, int] = {}
    for chapter in ordered:
        if chapter.novel_id != plan.novel_id or chapter.is_stale:
            raise ValueError("Schedule source must be a fresh Chapter Plan of the same novel.")
        sources.append(StoryStateScheduleChapterSource(
            chapter_plan_id=chapter.chapter_plan_id, chapter_number=chapter.chapter_number,
            revision=chapter.revision, content_digest=_digest(chapter.model_dump(mode="json")),
        ))
        participants = [chapter.pov_character_id]
        for beat in chapter.scene_beats:
            participants.extend(beat.character_ids)
        for identifier in participants:
            if identifier:
                first.setdefault(identifier, chapter.chapter_number)
    threads = []
    changed = False
    for thread in plan.threads:
        if thread.thread_type != "character_goal":
            threads.append(thread)
            continue
        if len(thread.entity_ids) != 1 or thread.entity_ids[0] not in first:
            raise ValueError(f"Character schedule source is missing: {thread.thread_id}")
        opening = first[thread.entity_ids[0]]
        if opening != thread.open_chapter:
            if thread.open_chapter != 1 or opening > thread.resolution_chapter_start:
                raise ValueError("Only legacy chapter-one character introductions can be repaired.")
            thread = thread.model_copy(update={"open_chapter": opening})
            changed = True
        threads.append(thread)
    if not changed:
        raise ValueError("Character schedule repair has no changes.")
    source = StoryStateScheduleRepairSource(
        source_id=base.plan_id, source_revision=plan.plan_revision,
        base_plan_digest=base.plan_digest, chapter_sources=sources,
        chapter_source_digest=_digest([item.model_dump(mode="json") for item in sources]),
    )
    return plan.model_copy(update={
        "plan_revision": plan.plan_revision + 1, "source": source, "threads": threads,
    })
