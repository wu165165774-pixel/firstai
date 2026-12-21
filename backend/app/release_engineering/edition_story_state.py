"""Reconstruct the registries for the exact manuscript versions in a frozen book."""
from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from app.blueprints.schemas import BlueprintGlobalStoryDirectorPlan
from app.blueprints.service import BlueprintRunService
from app.novels.schemas import ChapterPlan, NovelPlan, StoryBible
from app.planner.schemas import NovelPlanCandidate
from app.release_engineering.service import ReleaseValidationError
from app.story_state.schemas import ChapterStateDelta, NovelStateSnapshot, StoryStatePlan
from app.story_state.service import StoryStateService
from app.story_state.storage import StoryStateStorage


def _outcomes(entries, states, success):
    total = len(entries)
    fulfilled = sum(states.get(key) == success for key in entries)
    abandoned = sum(states.get(key) == "abandoned" for key in entries)
    return {
        "planned": total, success: fulfilled, "abandoned": abandoned,
        "outstanding": total - fulfilled - abandoned,
        "fulfillment_rate": round(fulfilled / total, 6) if total else None,
    }


def _one(conn, sql, *args):
    rows = conn.execute(sql, args).fetchmany(2)
    if len(rows) != 1:
        raise ValueError("Expected one historical Story State record.")
    return rows[0]


def _reviewed_plan(conn, book, payload, source, revision, unique_keys):
    """Bind names in the reviewed plan to the entity IDs accepted for this Edition."""
    def snapshot(sql, *args):
        row = _one(conn, sql, book.novel_id, *args)
        return json.loads(row["snapshot_json"], object_pairs_hook=unique_keys)

    director = BlueprintGlobalStoryDirectorPlan.model_validate(
        payload["compilation"]["global_director"], strict=True,
    )
    if director.climax_chapter_end != book.chapter_count:
        raise ValueError("Director does not cover the frozen book.")
    chapters = []
    if director.character_arc_milestones:
        formal = NovelPlan.model_validate(snapshot(
            "SELECT snapshot_json FROM novel_plan_revisions WHERE novel_id=? AND revision=?",
            book.novel_plan_revision,
        ), strict=True)
        bible = StoryBible.model_validate(snapshot(
            "SELECT snapshot_json FROM story_bible_revisions WHERE novel_id=? AND revision=?",
            formal.source_story_bible_revision,
        ), strict=True)
        original = NovelPlanCandidate.model_validate(payload["novel_plan_candidate"], strict=True)
        canonical = BlueprintRunService.canonicalize_plan_characters(original, bible)
        marker = formal.metadata.get(BlueprintRunService._ACCEPTANCE_METADATA_KEY)
        if (formal.novel_id != book.novel_id or formal.revision != book.novel_plan_revision or formal.is_stale
                or formal.source_project_revision != book.project_revision
                or formal.source_story_bible_revision != book.story_bible_revision
                or bible.novel_id != book.novel_id or bible.revision != formal.source_story_bible_revision
                or formal.character_arcs != canonical.character_arcs
                or marker != dict(run_id=source.source_id, stage="novel_plan",
                                  candidate_sha256=BlueprintRunService._candidate_digest(canonical))):
            raise ValueError("Character references differ from the accepted Novel Plan.")
        lookup = BlueprintRunService.plan_character_lookup(bible, original, canonical)
        director = BlueprintRunService.canonicalize_director_characters(director, lookup)
        for frozen, item in zip(book.chapters, payload["chapter_candidates"], strict=True):
            chapter = ChapterPlan.model_validate(snapshot(
                "SELECT snapshot_json FROM chapter_plan_revisions "
                "WHERE novel_id=? AND chapter_plan_id=? AND revision=?",
                frozen.chapter_plan_id, frozen.chapter_plan_revision,
            ), strict=True)
            candidate = item["candidate"]
            pov = candidate.get("pov_character_id")
            participants = [[lookup[BlueprintRunService._normalize(ref)] for ref in beat["character_ids"]]
                            for beat in candidate["scene_beats"]]
            if (chapter.novel_id != book.novel_id or chapter.chapter_plan_id != frozen.chapter_plan_id
                    or chapter.revision != frozen.chapter_plan_revision or chapter.chapter_number != frozen.chapter_number
                    or chapter.source_novel_plan_revision != formal.revision
                    or chapter.source_project_revision != book.project_revision
                    or chapter.source_story_bible_revision != bible.revision
                    or chapter.arc_id != frozen.arc_id or chapter.source_story_arc_revision != frozen.arc_revision
                    or candidate["chapter_number"] != chapter.chapter_number
                    or chapter.pov_character_id != (lookup[BlueprintRunService._normalize(pov)] if pov else None)
                    or [beat.character_ids for beat in chapter.scene_beats] != participants
                    or not BlueprintRunService._full_book_entity_matches(
                        chapter, run_id=source.source_id, compilation_revision=source.source_revision,
                        target_type="chapter_plan", coordinate_key=f"chapter:{chapter.chapter_number}",
                        candidate_digest=BlueprintRunService._candidate_digest(candidate),
                    )):
                raise ValueError("First appearances differ from the reviewed Chapter Plans.")
            chapters.append(chapter)
    return StoryStateService.derive_blueprint_plan(
        book.novel_id, run_id=source.source_id, compilation_revision=source.source_revision,
        plan_revision=revision, director=director, chapters=chapters,
    )


def _read_plan(conn, book, blueprint, revision, unique_keys):
    row = _one(conn, "SELECT * FROM story_state_plans WHERE novel_id=? AND plan_revision=?",
               book.novel_id, revision)
    raw = json.loads(row["plan_json"], object_pairs_hook=unique_keys)
    plan = StoryStatePlan.model_validate(raw, strict=True)
    digest = hashlib.sha256(json.dumps(
        raw, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode()).hexdigest()
    source = plan.source
    if (plan.novel_id != book.novel_id or plan.plan_revision != revision or digest != row["plan_digest"]
            or (source.source_type, source.source_id, source.source_revision) != (
                row["source_type"], row["source_id"], row["source_revision"])
            or source.source_type != "full_book_blueprint" or source.source_id != blueprint["run_id"]
            or source.source_revision != blueprint["validation"]["compilation_revision"]):
        raise ValueError("Story State plan differs from the accepted compilation.")
    if "planning_review" in blueprint:
        payload = blueprint["planning_review"]["input_payload"]
        expected = _reviewed_plan(conn, book, payload, source, revision, unique_keys)
        if plan != expected:
            raise ValueError("Story obligations differ from the reviewed director and chapter plans.")
    return plan


def _chapter_delta(conn, book, chapter, item, registries, unique_keys):
    """Use the Edition coordinates, never the latest revision of a chapter."""
    args = (book.novel_id, chapter.manuscript_chapter_id, chapter.manuscript_revision)
    row = _one(conn, """
        SELECT p.status AS projection, p.chapter_number, p.delta_id AS projected_id,
               m.content, m.content_hash, m.source_workflow_run_id, m.source_workflow_version_id,
               d.delta_id, d.delta_digest, d.delta_json, d.chapter_number AS delta_chapter,
               d.status AS delta_status
          FROM manuscript_revisions m
          JOIN manuscript_story_state_projections p
            ON (p.novel_id,p.manuscript_chapter_id,p.manuscript_revision) =
               (m.novel_id,m.manuscript_chapter_id,m.revision)
          LEFT JOIN chapter_state_deltas d
            ON (d.novel_id,d.manuscript_chapter_id,d.manuscript_revision) =
               (m.novel_id,m.manuscript_chapter_id,m.revision)
         WHERE m.novel_id=? AND m.manuscript_chapter_id=? AND m.revision=?
    """, *args)
    if (row["projection"] != item["story_state_projection_status"]
            or row["chapter_number"] != chapter.chapter_number or row["projected_id"] != row["delta_id"]
            or row["content"] != chapter.content or row["content_hash"] != chapter.content_hash
            or row["source_workflow_run_id"] != chapter.source_workflow_run_id
            or row["source_workflow_version_id"] != chapter.source_workflow_version_id):
        raise ValueError("Projection does not match the frozen chapter.")
    if row["projection"] == "no_change" and row["delta_id"] is None:
        return None
    delta = ChapterStateDelta.model_validate(json.loads(row["delta_json"], object_pairs_hook=unique_keys), strict=True)
    if (row["projection"] != "completed" or row["delta_id"] != delta.delta_id
            or (delta.novel_id, delta.manuscript_chapter_id, delta.manuscript_revision) != args
            or delta.chapter_number != chapter.chapter_number or row["delta_chapter"] != chapter.chapter_number
            or StoryStateStorage._delta_digest(delta) != row["delta_digest"]):
        raise ValueError("Unbound Story State delta.")
    for kind, entries in registries.items():
        for change in getattr(delta, kind + "_changes"):
            key = getattr(change, kind + "_id")
            proof = change.evidence
            if (key not in entries or proof.start_offset is None or proof.end_offset > len(chapter.content)
                    or chapter.content[proof.start_offset:proof.end_offset] != proof.excerpt):
                raise ValueError("Missing registry entry or incorrect chapter evidence.")
            StoryStateService._assert_registry_window(
                registry_type=kind, registry_id=key, after=change.after,
                chapter_number=chapter.chapter_number, planned=entries[key],
            )
    return row


def verify_story_state(path: Path, book, run, blueprint, unique_keys) -> dict:
    """Read the pinned plan and replay its deltas without initializing writable storage."""
    try:
        state = book.review["story_state"]
        revision = state["snapshot_revision"]
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA query_only=ON")
            conn.execute("BEGIN")
            plan = _read_plan(conn, book, blueprint, state["plan_revision"], unique_keys)
            registries = {
                "thread": {obj.thread_id: obj for obj in plan.threads},
                "question": {obj.question_id: obj for obj in plan.questions},
                "foreshadow": {obj.foreshadow_id: obj for obj in plan.foreshadows},
            }
            mainline = registries["thread"].get("THREAD-MAINLINE")
            if not mainline or mainline.thread_type != "mainline" or mainline.resolution_chapter_end > book.chapter_count:
                raise ValueError("Missing or incomplete mainline.")
            rows = []
            for chapter, item in zip(book.chapters, run["accepted_chapters"], strict=True):
                row = _chapter_delta(conn, book, chapter, item, registries, unique_keys)
                if row is not None:
                    rows.append(row)
            record = _one(conn, "SELECT * FROM novel_state_snapshots WHERE novel_id=? AND snapshot_revision=?",
                          book.novel_id, revision)
            persisted = NovelStateSnapshot.model_validate(
                json.loads(record["snapshot_json"], object_pairs_hook=unique_keys), strict=True,
            )
            snapshot = StoryStateStorage._build_snapshot(book.novel_id, revision, rows)
            # A later accepted manuscript can retract an earlier delta. The
            # pinned historical snapshot still has to reproduce byte for byte.
            if (snapshot != persisted or record["source_digest"] != snapshot.source_digest
                    or record["through_chapter"] != snapshot.through_chapter
                    or (record["is_current"] and any(row["delta_status"] != "validated" for row in rows))
                    or snapshot.through_chapter != state["through_chapter"]):
                raise ValueError("Snapshot differs from frozen chapters.")
            obligations = StoryStateService.evaluate_obligations(
                plan, snapshot, as_of_chapter=book.chapter_count, persisted_snapshot_revision=revision,
            )
            if obligations.issues:
                raise ValueError("Replayed obligations contradict the frozen Book Review.")
            return {
                "verified_deltas": len(rows),
                "plan_reconstructed": "planning_review" in blueprint,
                "threads": _outcomes(registries["thread"], snapshot.thread_states, "resolved"),
                "questions": _outcomes(registries["question"], snapshot.question_states, "resolved"),
                "foreshadows": _outcomes(registries["foreshadow"], snapshot.foreshadow_states, "paid_off"),
            }
    except (sqlite3.Error, TypeError, ValueError, LookupError, RuntimeError, OSError, AttributeError) as exc:
        raise ReleaseValidationError("Cannot replay frozen Story State plan, projections and evidence.") from exc
