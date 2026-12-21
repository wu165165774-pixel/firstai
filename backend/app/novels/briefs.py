"""Stable author-intent projection and immutable Book Brief history primitives."""

from __future__ import annotations

import hashlib
import json
from typing import Any

from .schemas import BookBrief, NovelProject


BRIEF_CONTENT_FIELDS = (
    "title", "genre", "premise", "language", "target_word_count", "style_guide",
    "constraints", "audience", "tones", "pov_strategy", "chapter_target_word_count",
    "ending_constraint", "additional_requirements",
)


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def brief_content_hash(brief: BookBrief) -> str:
    values = brief.model_dump(mode="json")
    content = {key: values[key] for key in BRIEF_CONTENT_FIELDS}
    return hashlib.sha256(canonical_json(content).encode("utf-8")).hexdigest()


def brief_from_project(project: NovelProject) -> BookBrief:
    raw = project.metadata.get("book_brief")
    extension = raw if isinstance(raw, dict) else {}

    def string_list(value: Any) -> list[str]:
        if not isinstance(value, list):
            return []
        return [str(item).strip() for item in value if str(item).strip()]

    try:
        chapter_target = max(int(extension.get("chapter_target_word_count") or 0), 0)
    except (TypeError, ValueError):
        chapter_target = 0
    blocking = []
    if not project.premise.strip():
        blocking.append("premise")
    if project.target_word_count <= 0:
        blocking.append("target_word_count")
    audience = str(extension.get("audience") or "").strip()
    tones = string_list(extension.get("tones"))
    pov = str(extension.get("pov_strategy") or "").strip()
    ending = str(extension.get("ending_constraint") or "").strip()
    advisory = [key for key, missing in (
        ("genre", not project.genre.strip()), ("audience", not audience),
        ("tones", not tones), ("pov_strategy", not pov),
        ("chapter_target_word_count", chapter_target <= 0), ("ending_constraint", not ending),
    ) if missing]
    estimated = None
    if project.target_word_count > 0 and chapter_target > 0:
        estimated = (project.target_word_count + chapter_target - 1) // chapter_target
    return BookBrief(
        novel_id=project.novel_id, project_revision=project.revision,
        title=project.title, genre=project.genre, premise=project.premise,
        language=project.language, target_word_count=project.target_word_count,
        style_guide=project.style_guide, constraints=project.constraints,
        audience=audience, tones=tones, pov_strategy=pov,
        chapter_target_word_count=chapter_target, ending_constraint=ending,
        additional_requirements=string_list(extension.get("additional_requirements")),
        estimated_chapter_count=estimated, is_ready_for_outline=not blocking,
        blocking_fields=blocking, advisory_fields=advisory, updated_at=project.updated_at,
    )


BRIEF_HISTORY_STATEMENTS = (
    """CREATE TABLE IF NOT EXISTS book_brief_revisions (
        novel_id TEXT NOT NULL,
        revision INTEGER NOT NULL CHECK(revision >= 1),
        source_project_revision INTEGER NOT NULL CHECK(source_project_revision >= 1),
        content_hash TEXT NOT NULL,
        snapshot_hash TEXT NOT NULL,
        snapshot_json TEXT NOT NULL,
        origin TEXT NOT NULL CHECK(origin IN ('project_create','project_update','legacy_baseline')),
        created_at TEXT NOT NULL,
        PRIMARY KEY(novel_id, revision),
        UNIQUE(novel_id, source_project_revision),
        FOREIGN KEY(novel_id) REFERENCES novel_projects(novel_id) ON DELETE CASCADE
    )""",
    """CREATE TABLE IF NOT EXISTS book_brief_project_sources (
        novel_id TEXT NOT NULL,
        project_revision INTEGER NOT NULL CHECK(project_revision >= 1),
        brief_revision INTEGER NOT NULL CHECK(brief_revision >= 1),
        captured_at TEXT NOT NULL,
        PRIMARY KEY(novel_id, project_revision),
        FOREIGN KEY(novel_id, brief_revision)
            REFERENCES book_brief_revisions(novel_id, revision) ON DELETE CASCADE
    )""",
    """CREATE INDEX IF NOT EXISTS idx_book_brief_revisions_time
        ON book_brief_revisions(novel_id, revision DESC)""",
    """CREATE INDEX IF NOT EXISTS idx_book_brief_sources_revision
        ON book_brief_project_sources(novel_id, brief_revision, project_revision)""",
    """CREATE TRIGGER IF NOT EXISTS trg_book_brief_revisions_immutable_update
        BEFORE UPDATE ON book_brief_revisions BEGIN
        SELECT RAISE(ABORT, 'Book Brief revisions are immutable'); END""",
    """CREATE TRIGGER IF NOT EXISTS trg_book_brief_revisions_immutable_delete
        BEFORE DELETE ON book_brief_revisions
        WHEN EXISTS (SELECT 1 FROM novel_projects WHERE novel_id = OLD.novel_id)
        BEGIN SELECT RAISE(ABORT, 'Book Brief revisions are immutable'); END""",
    """CREATE TRIGGER IF NOT EXISTS trg_book_brief_sources_immutable_update
        BEFORE UPDATE ON book_brief_project_sources BEGIN
        SELECT RAISE(ABORT, 'Book Brief sources are immutable'); END""",
    """CREATE TRIGGER IF NOT EXISTS trg_book_brief_sources_immutable_delete
        BEFORE DELETE ON book_brief_project_sources
        WHEN EXISTS (SELECT 1 FROM novel_projects WHERE novel_id = OLD.novel_id)
        BEGIN SELECT RAISE(ABORT, 'Book Brief sources are immutable'); END""",
)

BRIEF_HISTORY_TRIGGERS = frozenset({
    "trg_book_brief_revisions_immutable_update", "trg_book_brief_revisions_immutable_delete",
    "trg_book_brief_sources_immutable_update", "trg_book_brief_sources_immutable_delete",
})
