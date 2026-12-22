"""Recheck accepted local edits on an isolated copy of a frozen R8 edition.

The original orchestration stays terminal. Only the explicit freeze command
creates another Edition. Neither mode generates, imports or accepts prose.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
from contextlib import closing
from pathlib import Path

from app.release_engineering.edition_quality import verify_steps
from app.release_engineering.roadmap_readiness import RoadmapReadinessService
from scripts.r8_blueprint_evidence import (
    _load_sealed_edition_evidence, edition_evidence_lock, save_edition_evidence,
    validate_isolated_workspace,
)
from scripts.r8_book_revision import FILES, candidate_record, freeze, sha


def _hash(text):
    return hashlib.sha256(text.encode()).hexdigest()


def _digest(value):
    return _hash(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")))


def _file(root, name):
    path = root / name
    if path.parent != root or path.resolve() != path or not path.is_file():
        raise RuntimeError("Expected a regular file in the isolated revision workspace.")
    return path


def preflight(root, parent_name, digest):
    validate_isolated_workspace(root, Path("/app/data"))
    parent = _file(root, parent_name)
    if sha(parent) != digest:
        raise RuntimeError("Parent checkpoint digest changed.")
    source = _load_sealed_edition_evidence(parent)
    if (source["result"] != "pass" or source["checkpoint_status"] != "completed"
            or source["edition"]["status"] != "frozen" or source["book_review"]["status"] != "pass"
            or source["orchestration_terminal"]["status"] != "completed"
            or source["workflow"]["provider"] != "deepseek"
            or source["workflow"]["effective_model"] != os.environ.get("DEEPSEEK_MODEL")
            or source["brief"]["target_word_count"] < 80000):
        raise RuntimeError("Expected a complete DeepSeek long-form parent Edition.")
    origin = json.loads(_file(root, "revision_origin.json").read_bytes())
    if origin != {"parent_sha256": digest, "purpose": "isolated_book_revision"}:
        raise RuntimeError("Missing isolated revision origin.")
    # Branch tasks bind to the parent edition file digest. Keep it separate
    # from the sealed evidence checkpoint digest, which identifies the JSON
    # payload and is intentionally a different value.
    source["_parent_edition_sha256"] = digest
    for key, name in FILES.items():
        path = Path(source["run_binding"]["storage_paths"][key])
        if (path.parent != root or path.resolve() != path or os.environ.get(key) != str(path)
                or (not path.is_dir() if key == "FAISS_INDEX_DIR" else not path.is_file())
                or (not re.fullmatch(r"blueprint_runs(?:_[0-9]{8}T[0-9]{6})?\.db", path.name)
                    if key == "NOVELFORGE_BLUEPRINT_DB_PATH" else path.name != name)):
            raise RuntimeError(f"Unexpected storage binding: {key}")
    blueprint = Path(source["blueprint_source"]["evidence_path"])
    if blueprint == root / "blueprint.json":
        from scripts.r8_autobook import verify_autobook_origin

        verify_autobook_origin(root, source)
    elif (blueprint.parent != root / "evidence" or blueprint.resolve() != blueprint
            or sha(blueprint) != source["blueprint_source"]["evidence_sha256"]
            or sha(blueprint) != source["run_binding"]["blueprint_evidence_sha256"]):
        raise RuntimeError("Accepted Blueprint evidence changed.")
    return source


def decisions(root, slugs, source):
    """Read the accepted decision chain, never infer approval from a model score."""
    records = {}
    for slug in slugs:
        if not re.fullmatch("[a-z0-9_]+", slug):
            raise RuntimeError("Unsafe decision name.")
        decision_file = _file(root, slug + "_decision.json")
        record_file = _file(root, slug + "_record.json")
        accepted_file = _file(root, slug + "_accepted.json")
        d, raw_candidate_record, a = [
            json.loads(path.read_bytes(), object_pairs_hook=RoadmapReadinessService._reject_duplicate_keys)
            for path in (decision_file, record_file, accepted_file)
        ]
        # Current revision records wrap the reproducible workflow proof in a
        # ``candidate`` member.  A few pre-wrapper evidence fixtures used the
        # proof itself as the record.  Normalize that legacy shape only when
        # its identity fields are present, so the checks below remain exactly
        # the same and malformed/ambiguous records still fail closed.
        if isinstance(raw_candidate_record, dict) and isinstance(
                raw_candidate_record.get("candidate"), dict):
            candidate = raw_candidate_record["candidate"]
        elif (isinstance(raw_candidate_record, dict)
              and "candidate" not in raw_candidate_record
              and {"run_id", "approved", "content_sha256", "result_sha256"}
              <= raw_candidate_record.keys()):
            candidate = raw_candidate_record
        else:
            raise RuntimeError("Revision candidate record has no canonical candidate proof.")
        n = d["chapter_number"]
        if type(n) is not int or not 1 <= n <= len(source["accepted_chapters"]) or n in records:
            raise RuntimeError("Invalid or repeated revision chapter.")
        old = source["accepted_chapters"][n-1]
        if (d["novel_id"] != source["novel_id"] or d["scope"] != "isolated_revision_review"
                or d["independent_reader"] is not False or not d["decision"].strip()
                or d["sha256"] != sha(record_file) or sha(decision_file) != a["decision_sha256"]
                or d["source_revision"] != old["accepted_revision"]
                or d["source_content_sha256"] != old["content_sha256"]
                or a["chapter"] != n or a["manuscript_id"] != old["manuscript_chapter_id"]
                or a["revision"] <= old["accepted_revision"]
                or a["candidate"] != candidate
                or candidate["approved"] is not True
                or candidate["result_sha256"] != d["result_sha256"]
                or candidate["content_sha256"] != d["candidate_sha256"]
                or candidate["run_id"] != d["workflow_run_id"]):
            raise RuntimeError("Revision decision does not match its original or accepted candidate.")
        records[n] = dict(decision=d, accepted=a, acceptance_sha256=sha(accepted_file), slug=slug)
    if not records:
        raise RuntimeError("No accepted revisions supplied.")
    return records


def validate_continuity(check, token, number, count):
    if (check.status != "pass" or check.blockers or check.findings
            or check.current_review_snapshot_token != token
            or check.checked_chapter_numbers != list(range(number, count + 1))):
        raise RuntimeError(f"Incomplete downstream recheck for chapter {number}.")


def _replay_change(branches, source, old, current, run, record, history, token):
    from app.workflows.book_passages import BookPassages, PASSAGES
    from app.workflows.grounding import ChapterWorkflowGroundingService
    from app.workflows.schemas import ChapterWorkflowRequest

    novel = source["novel_id"]
    d, a = record["decision"], record["accepted"]
    n, branch = d["chapter_number"], d["branch_id"]
    task, = branches.execution_plan(novel, branch).tasks
    req = ChapterWorkflowRequest.model_validate(run["request"])
    meta = run["result"]["metadata"]
    queue = branches.workflow_queue
    proof = candidate_record(run, queue.get_control(run["run_id"])["queue_status"], req)
    if (not proof["approved"] or any(a["candidate"][k] != v for k, v in proof.items())
            or a["revision"] != current.revision or d["workflow_run_id"] != current.source_workflow_run_id
            or d["candidate_sha256"] != current.content_hash or task.task_id != d["task_id"]
            or task.chapter_number != n or task.manuscript_chapter_id != old.manuscript_chapter_id
            or task.source_content_hash != old.content_hash or task.instruction != req.instruction
            or req.user_id != source["user_id"] or req.model != source["workflow"]["effective_model"]
            or req.metadata.get("book_revision_parent_sha256") != source["_parent_edition_sha256"]
            or not task.matches_editorial_scope(req.metadata)
            or req.metadata[PASSAGES] != meta[PASSAGES]
            or not meta["book_revision_source_validated"]
            or any(req.metadata.get(k) != v for k, v in task.workflow_metadata.items())):
        raise RuntimeError(f"Changed branch, task or acceptance for chapter {n}.")
    plan = branches.novel_service.get_chapter_plan(novel, old.chapter_plan_id)
    if plan.is_stale or plan.revision != old.chapter_plan_revision or plan.chapter_number != n:
        raise RuntimeError("Chapter plan changed after the parent Edition.")
    if "chapter_boundary_contract" in plan.metadata:
        req.metadata["chapter_boundary_contract"] = plan.metadata["chapter_boundary_contract"]
    limit = ChapterWorkflowGroundingService.ADJACENT_PREVIOUS_LIMIT
    prior = tuple((i, history[i]) for i in range(max(1, n-limit), n))
    edit = BookPassages.bind(req, old.content, plan.target_word_count, prior, get_run=queue.run_storage.get_run)
    edit.replay(run)
    check = branches.continuity_recheck_report(novel, branch)
    validate_continuity(check, token, n, len(history))
    return check.model_dump(mode="json", exclude={"generated_at"})


def verify(source, branches, records, frozen):
    """Replay in acceptance order, then require a common current snapshot for every branch."""
    path = Path(branches.manuscript_service.workflow_storage.db_path).resolve(strict=True)
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("BEGIN")
        return _verify_snapshot(source, branches, records, frozen, conn)


def _verify_snapshot(source, branches, records, frozen, conn):
    from app.orchestrator.projections import inspect_projections
    from app.workflows.book_scene_source import accepted_length_floor
    from app.workflows.length_edit import result_digest

    novel, count = source["novel_id"], source["blueprint"]["chapter_count"]
    ms = branches.manuscript_service
    reviews = branches.review_service
    report = reviews.review(novel, expected_project_revision=source["source_project_revision"])
    summary = report.summary
    if (frozen.novel_id != novel or frozen.edition_id != source["edition"]["edition_id"]
            or frozen.snapshot_token != source["edition"]["snapshot_token"]
            or frozen.snapshot_token != source["book_review"]["snapshot_token"]
            or frozen.edition_number != source["edition"]["edition_number"]
            or len(frozen.chapters) != count or len(source["accepted_chapters"]) != count
            or report.status != "pass" or report.findings or summary.duplicate_chapter_pairs
            or summary.accepted_word_count < 80000 or summary.accepted_chapters != count
            or summary.planned_chapters != count or not records):
        raise RuntimeError("Frozen parent or current full-book review is incomplete.")
    accepted, history, changes, checks = [], {}, {}, {}
    frozen_chapters = {
        chapter.chapter_number: chapter.content
        for chapter in frozen.chapters
    }
    for n, old in enumerate(frozen.chapters, 1):
        entry = source["accepted_chapters"][n-1]
        chapter_id = old.manuscript_chapter_id
        current = ms.get_chapter(novel, chapter_id).accepted
        if (old.chapter_number != n or entry["chapter_number"] != n
                or old.content_hash != _hash(old.content) or old.content_hash != entry["content_sha256"]
                or old.manuscript_revision != entry["accepted_revision"]
                or old.source_workflow_run_id != entry["workflow_run_id"]
                or chapter_id != entry["manuscript_chapter_id"] or not current
                or current.source_chapter_plan_id != old.chapter_plan_id
                or current.source_chapter_plan_revision != old.chapter_plan_revision):
            raise RuntimeError(f"Chapter {n} is not bound to the parent Edition.")
        history[n] = old.content
        run = ms.workflow_storage.get_run(current.source_workflow_run_id)
        verify_steps(
            run,
            source["workflow"]["effective_model"],
            conn=conn,
            frozen_chapters=frozen_chapters,
            unique_keys=RoadmapReadinessService._reject_duplicate_keys,
        )
        ms.verify_revision_review(run, current, get_run=ms.workflow_storage.get_run)
        floor = accepted_length_floor(run, current)
        projection = inspect_projections(ms, reviews.story_state_service.storage, novel, chapter_id, current.revision)
        if not floor.committee or projection.blockers:
            raise RuntimeError(f"Missing committee or pending projections for chapter {n}.")
        if n in records:
            changes[n] = old, current, run
            d = records[n]["decision"]
            entry = dict(sequence_no=entry["sequence_no"], chapter_number=n, manuscript_chapter_id=chapter_id,
                         accepted_revision=current.revision, candidate_revision=current.revision,
                         content_sha256=current.content_hash, content_characters=len(current.content),
                         workflow_run_id=current.source_workflow_run_id, revision_branch_id=d["branch_id"],
                         revision_task_id=d["task_id"], decision_sha256=records[n]["accepted"]["decision_sha256"])
        elif (old.manuscript_revision != current.revision or old.content_hash != current.content_hash
              or old.source_workflow_run_id != current.source_workflow_run_id):
            raise RuntimeError(f"Undeclared change to chapter {n}.")
        accepted.append(dict(entry, fact_projection_status=projection.fact_status,
                             story_state_projection_status=projection.state_status,
                             result_sha256=result_digest(run["result"]), committee=floor.committee))
    for n, record in records.items():
        old, current, run = changes[n]
        checks[str(n)] = _replay_change(branches, source, old, current, run, record, history, report.snapshot_token)
        history[n] = current.content
    review = dict(status=report.status, snapshot_token=report.snapshot_token, planned_chapters=count,
                  accepted_chapters=count, accepted_word_count=summary.accepted_word_count,
                  quality_vector=summary.quality_vector, finding_count=0, blocking_findings=0,
                  duplicate_chapter_pairs=summary.duplicate_chapter_pairs)
    return report, dict(accepted_chapters=accepted, book_review=review, revision_continuity=checks,
                        revision_decisions=list(records.values()),
                        approved_candidates_sha256=_digest(list(records.values())))


def run(args):
    root = Path(os.environ["R8_ISOLATED_DATA_ROOT"])
    source = preflight(root, args.parent, args.sha256)
    records = decisions(root, args.accepted, source)
    from app.book_edition.service import BookEditionService
    from app.book_review.branch_service import BookRevisionBranchService
    from app.config.settings import get_settings
    from app.llm.policy import is_deepseek_model
    from app.orchestrator.service import NovelOrchestrationService

    settings = get_settings()
    if not settings.deepseek_only or settings.qwen_chat_enabled or not is_deepseek_model(settings.deepseek_model):
        raise RuntimeError("DeepSeek-only configuration required.")
    service = NovelOrchestrationService()
    novel = source["novel_id"]
    detail = service.get(novel, source["orchestration_id"])
    if (detail.user_id != source["user_id"] or detail.status != "completed" or detail.error
            or detail.revision != source["orchestration_terminal"]["revision"]
            or detail.accepted_chapters != detail.total_chapters
            or detail.total_chapters != source["blueprint"]["chapter_count"]):
        raise RuntimeError("Parent orchestration drifted.")
    branches = BookRevisionBranchService(manuscript_service=service.manuscript_service,
                                         workflow_queue=service.workflow_queue)
    editions = BookEditionService(novel_service=branches.novel_service, manuscript_service=branches.manuscript_service,
                                  review_service=branches.review_service)
    frozen = editions.get(novel, source["edition"]["edition_id"])
    report, verified = verify(source, branches, records, frozen)
    verified["revision_origin"] = dict(path=args.parent, sha256=args.sha256, edition=source["edition"])
    digest = _digest(verified)
    print(json.dumps(dict(verified_sha256=digest, revisions=list(records), book_review=verified["book_review"])))
    if args.mode == "check":
        return
    if args.verified_sha256 != digest:
        raise RuntimeError("The reviewed snapshot or accepted revision chain changed.")
    output = root / f"revised_edition_{digest}.json"
    lock = output.with_suffix(".json.lock")
    if output.resolve() != output or lock.resolve() != lock:
        raise RuntimeError("Unsafe output path.")
    with edition_evidence_lock(output):
        if output.exists():
            raise RuntimeError("This revision already has a sealed Edition record.")
        journal = {
            **{key: value for key, value in source.items() if not key.startswith("_")},
            **verified,
            "exports": {},
            "edition": None,
            "human_blind_review": None,
        }
        freeze(journal, branches, report, output)
        save_edition_evidence(output, journal, create_only=True)
        print(json.dumps(dict(path=output.name, sha256=sha(output), edition=journal["edition"])))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("check", "freeze"))
    parser.add_argument("--parent", required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--accepted", nargs="+", required=True, help="Decision prefixes in acceptance order.")
    parser.add_argument("--verified-sha256")
    run(parser.parse_args())
