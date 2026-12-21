"""Bounded, source-verified book reductions on a separate R8 working copy."""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path

from scripts.r8_blueprint_evidence import (
    _load_sealed_edition_evidence, edition_evidence_lock, save_edition_evidence,
    validate_isolated_workspace,
)

LENGTH = "chapter_word_count_out_of_range"
FILES = {
    "NOVELFORGE_NOVEL_DB_PATH": "novels.db", "NOVELFORGE_WORKFLOW_DB_PATH": "workflow_runs.db",
    "NOVELFORGE_BLUEPRINT_DB_PATH": "blueprint_runs.db", "MEMORY_DB_PATH": "memory.db",
    "NOVELFORGE_TEMPORAL_GRAPH_DB_PATH": "temporal_graph.db",
    "EXTERNAL_KNOWLEDGE_DB_PATH": "external_knowledge.db", "FAISS_INDEX_DIR": "vector_db",
}
GUIDANCE = (
    "以原稿的视角、动作顺序、章末状态与下章衔接为准。保留人物的声音和决定，"
    "优先收紧反复陈述同一结论的问答，保留有变化的动作。"
    "涉及首次出现的登记人物时，在视角人物能够听见或看见的范围内，"
    "让读者能辨认其姓名、职务和本人做出的关键选择。若规划要求某人留证，"
    "须有本人可观察的留证行动，不能仅提到其职务或借用旁人的动作，不能泄露未到揭示窗口的动机。"
)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check_scope(root, parent_path, expected):
    root = validate_isolated_workspace(root, Path("/app/data"))
    automatic = parent_path == root / "edition.json"
    if ((not automatic and parent_path.parent != root / "evidence") or parent_path.resolve() != parent_path
            or not parent_path.is_file() or sha(parent_path) != expected):
        raise RuntimeError("Invalid terminal book checkpoint path or digest.")
    source = _load_sealed_edition_evidence(parent_path)
    if (source["checkpoint_status"] != "terminal_book_review_not_pass"
            or source["result"] is not None or source["exports"] or source["edition"]
            or source["book_review"]["status"] == "pass" or not source.get("finished_at")
            or source["orchestration_terminal"]["status"] != "completed"):
        raise RuntimeError("Only a complete and unfrozen book stopped at review is eligible.")
    for key, name in FILES.items():
        if automatic and key == "NOVELFORGE_BLUEPRINT_DB_PATH":
            name = Path(source["run_binding"]["storage_paths"][key]).name
        path = root / name
        if (path.resolve() != path or not path.exists() or os.environ.get(key) != str(path)
                or source["run_binding"]["storage_paths"].get(key) != str(path)):
            raise RuntimeError(f"Unbound database or index: {key}")
    blueprint = Path(source["blueprint_source"]["evidence_path"])
    if automatic:
        from scripts.r8_autobook import verify_autobook_origin

        verify_autobook_origin(root, source)
    elif (blueprint.parent != parent_path.parent or blueprint.resolve() != blueprint
            or sha(blueprint) != source["blueprint_source"]["evidence_sha256"]
            or sha(blueprint) != source["run_binding"]["blueprint_evidence_sha256"]):
        raise RuntimeError("Changed accepted Blueprint.")
    return source


def eligible_chapters(source, detail, review):
    words = review.summary.accepted_word_count
    count = review.summary.planned_chapters
    numbers = [item["chapter_number"] for item in source["accepted_chapters"]]
    if (detail.status != "completed" or detail.error or detail.novel_id != source["novel_id"]
            or detail.user_id != source["user_id"] or detail.orchestration_id != source["orchestration_id"]
            or detail.revision != source["orchestration_terminal"]["revision"]
            or not count or count != detail.total_chapters or count != detail.accepted_chapters
            or count != review.summary.accepted_chapters or count != source["blueprint"]["chapter_count"]
            or numbers != list(range(1, count + 1))
            or review.snapshot_token != source["book_review"]["snapshot_token"]
            or review.status != source["book_review"]["status"]
            or words != source["book_review"]["accepted_word_count"]
            or review.summary.quality_vector != source["book_review"]["quality_vector"]
            or not review.findings or any(f.code != LENGTH for f in review.findings)):
        raise RuntimeError("Changed acceptance, book snapshot or non-length finding.")
    return sorted(review.summary.review_required_chapters)


def frozen_request(task, source):
    from app.config.settings import get_settings
    from app.llm.policy import is_deepseek_model
    from app.workflows.schemas import ChapterWorkflowRequest

    model = get_settings().deepseek_model
    if (source["workflow"]["provider"] != "deepseek" or not is_deepseek_model(model)
            or source["workflow"]["effective_model"] != model
            or task.status != "ready" or set(task.finding_codes) != {LENGTH}
            or task.workflow_metadata.get("book_revision_compact_output_contract") is not True):
        raise RuntimeError("Book revision requires an approved DeepSeek source and a length-only reduction.")
    return ChapterWorkflowRequest(
        user_id=source["user_id"], novel_id=source["novel_id"], instruction=task.instruction,
        chapter_plan_id=task.chapter_plan_id, chapter_plan_revision=task.chapter_plan_revision,
        provider="deepseek", model=model, use_memory=False, auto_rewrite=True, max_revision_rounds=2,
        minimum_overall_score=80, minimum_dimension_score=70, require_all_issues_resolved=True,
        review_retry_attempts=1, review_retry_reasoning_effort="none", review_reasoning_effort="none",
        chapter_reasoning_effort="low", rewrite_reasoning_effort="low",
        chapter_temperature=0.65, review_temperature=0, rewrite_temperature=0.45,
        chapter_max_tokens=6000, review_max_tokens=8000, rewrite_max_tokens=6000,
        metadata={"book_revision_parent_sha256": source["checkpoint_sha256"]},
    )


def prepare(source, detail, branches, digest):
    from app.book_review.schemas import BookRevisionBranchCreateRequest
    from app.workflows.grounding import ChapterWorkflowGroundingService
    from scripts.r8_edition_state_recovery import _attempt_ledger, validate_recorded_acceptances

    novel = source["novel_id"]
    reviews = branches.review_service
    manuscripts = branches.manuscript_service
    report = reviews.review(novel, expected_project_revision=source["source_project_revision"])
    chapters = eligible_chapters(source, detail, report)
    original = validate_recorded_acceptances(source, detail, manuscripts, reviews.story_state_service)
    ledger = _attempt_ledger(source, detail, manuscripts.workflow_storage, novels=reviews.novel_service)
    branch, _ = branches.create(novel, BookRevisionBranchCreateRequest(
        snapshot_token=report.snapshot_token, expected_project_revision=report.project_revision,
        finding_ids=[f.finding_id for f in report.findings], instruction=GUIDANCE,
        idempotency_key="r8-book-reduction-" + digest,
    ))
    tasks = branches.execution_plan(novel, branch.branch_id).tasks
    if not tasks or [t.chapter_number for t in tasks] != chapters:
        raise RuntimeError("Unexpected chapter scope.")
    grounding = ChapterWorkflowGroundingService(
        branches.novel_service, manuscript_storage=manuscripts.storage, workflow_storage=manuscripts.workflow_storage,
    )
    work = []
    for task in tasks:
        req = branches.prepare_workflow_request(novel, branch.branch_id, task.task_id, frozen_request(task, source))
        proof = grounding.resolve(req)
        baseline = original[task.chapter_number-1]
        floor = proof.book_length_floor
        if (not floor or not floor.committee
                or proof.metadata["book_revision_baseline_run_id"] != baseline["workflow_run_id"]):
            raise RuntimeError("Missing primary or committee evidence.")
        work.append(dict(chapter_number=task.chapter_number, task_id=task.task_id, original=baseline,
                         protected_quotes=len(floor.quotes), primary=floor.primary, committee=floor.committee))
    return dict(parent_sha256=digest, branch_id=branch.branch_id, tasks=work,
                original_acceptances=original, original_attempts=ledger)


async def execute_run(run_id):
    from app.agents.bootstrap import agent_manager
    from app.workflows.async_executor import AsyncWorkflowExecutor
    from app.workflows.grounding import chapter_workflow_grounding_service

    worker = AsyncWorkflowExecutor(
        agent_manager, only_run_id=run_id, db_path=os.environ["NOVELFORGE_WORKFLOW_DB_PATH"],
        execution_mode="embedded", max_concurrency=1, max_active_per_user=1,
        default_timeout_seconds=1800, grounding_service=chapter_workflow_grounding_service,
    )
    worker.ensure_started(force=True)
    try:
        while True:
            state = worker.get_submission(run_id).job.queue_status
            if state in {"completed", "failed", "cancelled", "dead_letter"}:
                return state
            await asyncio.sleep(2)
    finally:
        await worker.shutdown()


def candidate_record(run, queue_status, req):
    from app.chapter_length import character_count
    from app.workflows.length_edit import result_digest
    from app.workflows.schemas import ChapterWorkflowRequest

    if (ChapterWorkflowRequest.model_validate(run["request"]) != req
            or run["workflow_type"] != "chapter_production" or run["parent_run_id"]
            or run["root_run_id"] != run["run_id"] or run["novel_id"] != req.novel_id):
        raise RuntimeError("Revision candidate source or policy changed.")
    result = run.get("result") or {}
    text = result.get("final_content") or ""
    quality = (result.get("committee_report") or {})
    return dict(
        run_id=run["run_id"], queue_status=queue_status, execution_status=run["execution_status"],
        workflow_status=run["workflow_status"], characters=character_count(text),
        content_sha256=hashlib.sha256(text.encode()).hexdigest(), result_sha256=result_digest(result),
        approved=bool(queue_status == "completed" and run["execution_status"] == "succeeded"
                      and run["workflow_status"] == "completed" and run["quality_gate_passed"]
                      and result.get("quality_gate_passed") and quality.get("decision") == "pass"),
        reasons=result.get("quality_gate_reasons"), termination=(result.get("metadata") or {}).get("termination_reason"),
        primary=result.get("quality_scores"), committee=quality.get("quality_vector"),
    )


async def generate(source, journal, branches, save):
    novel = source["novel_id"]
    revision = journal["book_revision"]
    branch_id = revision["branch_id"]
    queue = branches.workflow_queue
    tasks = branches.execution_plan(novel, branch_id).tasks
    if [item["task_id"] for item in revision["tasks"]] != [task.task_id for task in tasks]:
        raise RuntimeError("Changed branch or chapter list.")
    for item, task in zip(revision["tasks"], tasks, strict=True):
        request = frozen_request(task, source)
        prepared = branches.prepare_workflow_request(novel, branch_id, task.task_id, request)
        key = "r8-book-reduction:" + revision["parent_sha256"] + ":" + task.task_id
        queued = branches.enqueue_task(novel, branch_id, task.task_id, request, idempotency_key=key,
                                       max_attempts=1, timeout_seconds=1800)
        run_id = queued.workflow_run_id
        if item.setdefault("run_id", run_id) != run_id:
            raise RuntimeError("Changed revision attempt.")
        save()
        print("book revision", task.chapter_number, run_id, queued.queue_status, flush=True)
        state = await execute_run(run_id)
        run = queue.run_storage.get_run(run_id)
        proof = candidate_record(run, state, prepared)
        if item.setdefault("candidate", proof) != proof:
            raise RuntimeError("Book revision result changed after review.")
        save()
        print("book revision result", task.chapter_number, json.dumps(proof, ensure_ascii=False), flush=True)
        if proof["approved"]:
            branches.manuscript_service._workflow_candidate(novel, run)
        elif state != "completed":
            raise RuntimeError("Revision worker did not finish. No additional attempt authorized.")
    journal["checkpoint_status"] = (
        "revision_candidates_ready" if all(i["candidate"]["approved"] for i in revision["tasks"])
        else "revision_review_required"
    )
    save()


def approved_snapshot(source, journal, output, digest):
    """Confirm one sealed set of reviewed candidates, independently from the chapter authorization."""
    from scripts.r8_edition_resume import write_export_once

    if not digest or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
        raise RuntimeError("Explicit candidate snapshot SHA-256 required.")
    sealed = output.with_name("revision_candidates_" + digest + ".json")
    if sealed.resolve() != sealed:
        raise RuntimeError("Invalid approval snapshot path.")
    if journal["checkpoint_status"] == "revision_candidates_ready":
        if sha(output) != digest:
            raise RuntimeError("Reviewed candidate snapshot changed.")
        write_export_once(sealed, output.read_bytes())
    if sha(sealed) != digest:
        raise RuntimeError("Approval snapshot changed.")
    approved = _load_sealed_edition_evidence(sealed, expected_binding=source["run_binding"])
    if (approved["checkpoint_status"] != "revision_candidates_ready"
            or approved["book_revision"] != journal["book_revision"]
            or approved["accepted_chapters"] != source["accepted_chapters"]
            or not approved["book_revision"]["tasks"]
            or any(not item["candidate"]["approved"] for item in approved["book_revision"]["tasks"])):
        raise RuntimeError("Unapproved task, missing baseline or changed candidate.")
    return approved["book_revision"]


def verify_preparation(source, detail, branches, digest, journal):
    """Rebuild the original plan, ledger and floors before generation or any acceptance."""
    prepared = prepare(source, detail, branches, digest)
    stored = journal["book_revision"]
    expected = {**stored, "tasks": [
        {k: v for k, v in row.items() if k not in {"run_id", "candidate"}} for row in stored["tasks"]
    ]}
    if prepared != expected:
        raise RuntimeError("Revision preparation or accepted source changed.")


def accept_candidates(source, journal, branches, save, digest):
    from app.manuscripts.schemas import ManuscriptImportRequest, ManuscriptAcceptRequest
    from app.workflows.schemas import ChapterWorkflowRequest

    revision = journal["book_revision"]
    novel, branch_id = source["novel_id"], revision["branch_id"]
    manuscripts, queue = branches.manuscript_service, branches.workflow_queue
    if datetime.fromisoformat(source["workflow"]["authorization_expires_at"]) <= datetime.now(timezone.utc):
        raise RuntimeError("The original book run authorization has expired.")
    tasks = branches.execution_plan(novel, branch_id).tasks
    if [t.task_id for t in tasks] != [i["task_id"] for i in revision["tasks"]]:
        raise RuntimeError("Changed approval scope.")
    # Reverify every candidate before the first import. A replay may see a
    # completed write from just before a crash, but no unrelated replacement.
    for item, task in zip(revision["tasks"], tasks, strict=True):
        before = item["original"]
        run_id = item["run_id"]
        run = queue.run_storage.get_run(run_id)
        state = queue.get_control(run_id)["queue_status"]
        request = ChapterWorkflowRequest.model_validate(run["request"])
        proof = candidate_record(run, state, request)
        if (not proof["approved"] or proof != item["candidate"]
                or before != revision["original_acceptances"][task.chapter_number-1]
                or task.manuscript_chapter_id != before["manuscript_chapter_id"]
                or request.metadata.get("book_revision_task_id") != task.task_id
                or request.metadata.get("book_revision_branch_id") != branch_id):
            raise RuntimeError("Book revision candidate no longer matches the decision.")
        chapter = manuscripts.get_chapter(novel, task.manuscript_chapter_id)
        current = chapter.accepted
        if current is None:
            raise RuntimeError("Missing revision baseline.")
        if current.source_workflow_run_id == run_id and current.content_hash == proof["content_sha256"]:
            continue
        expected = branches.prepare_workflow_request(novel, branch_id, task.task_id, frozen_request(task, source))
        if (request != expected or current.revision != before["accepted_revision"]
                or current.content_hash != before["content_sha256"]
                or current.source_workflow_run_id != before["workflow_run_id"]):
            raise RuntimeError("Current revision or policy differs from the approved baseline.")
        manuscripts._workflow_candidate(novel, run)

    journal["checkpoint_status"] = "revision_accepting"
    journal["approved_candidates_sha256"] = digest
    save()
    for item in revision["tasks"]:
        chapter_id, run_id = item["original"]["manuscript_chapter_id"], item["run_id"]
        chapter = manuscripts.get_chapter(novel, chapter_id)
        if chapter.accepted.source_workflow_run_id != run_id:
            imported = manuscripts.import_workflow_candidate(novel, ManuscriptImportRequest(
                workflow_run_id=run_id, expected_manuscript_revision=chapter.chapter.revision,
            ))
            candidate = imported.imported_revisions[-1]
            if (candidate.review_status != "approved" or candidate.source_workflow_run_id != run_id
                    or candidate.content_hash != item["candidate"]["content_sha256"]):
                raise RuntimeError("Wrong candidate imported.")
            manuscripts.accept_revision(novel, chapter_id, candidate.revision, ManuscriptAcceptRequest(
                expected_manuscript_revision=imported.chapter.revision,
            ))
        actual = manuscripts.get_chapter(novel, chapter_id).accepted
        if actual.source_workflow_run_id != run_id or actual.content_hash != item["candidate"]["content_sha256"]:
            raise RuntimeError("Revision acceptance did not match its approved content.")
        journal.setdefault("revision_acceptances", {})[chapter_id] = dict(
            chapter_number=item["chapter_number"], accepted_revision=actual.revision, workflow_run_id=run_id,
            content_sha256=actual.content_hash, approved_candidates_sha256=digest,
        )
        save()
    journal["checkpoint_status"] = "revision_recheck"
    save()



async def recheck(journal, branches, save):
    from datetime import timedelta
    from app.book_review.schemas import BookRevisionActionAuthorizationCreateRequest, BookRevisionAuthorizedBatchRequest

    novel, branch = journal["novel_id"], journal["book_revision"]["branch_id"]
    actions = journal.setdefault("revision_batches", [])
    # A projection can change the assessment digest. Bind the next batch
    # only to the freshly computed plan, never to the old chapter approvals.
    for _ in range(6):
        plan = branches.assessment_action_plan(novel, branch)
        ready = [s.action for s in plan.steps if s.status == "ready"]
        if not ready:
            if any(s.status not in {"completed", "not_required"} for s in plan.steps):
                raise RuntimeError(f"Book revision plan is blocked: {plan.blockers}")
            return
        key = "r8-action:" + plan.plan_digest
        scope = dict(assessment_digest=plan.assessment_digest, plan_digest=plan.plan_digest, actions=ready)
        expiry = (datetime.now(timezone.utc) + timedelta(minutes=60)).isoformat()
        auth, _ = branches.create_action_authorization(novel, branch, BookRevisionActionAuthorizationCreateRequest(
            **scope, expires_at=expiry, idempotency_key=key,
        ))
        batch = await branches.execute_authorized_assessment_action_batch(
            novel, branch, BookRevisionAuthorizedBatchRequest(
                **scope, authorization_id=auth.authorization_id, authorization_revision=auth.revision,
                idempotency_key="r8-execute:" + plan.plan_digest,
            ),
        )
        actions.append(batch.model_dump(mode="json"))
        save()
        if (batch.status != "completed" or batch.blockers or batch.manuscript_acceptance_performed
                or any(s.status != "completed" for s in batch.steps)):
            raise RuntimeError(f"Book revision batch is not complete: {batch.blockers}")
    raise RuntimeError("Book revision assessment did not converge.")


def final_sources(journal, branches):
    from app.orchestrator.projections import inspect_projections
    from app.workflows.book_scene_source import accepted_length_floor
    from app.workflows.length_edit import result_digest

    manuscripts = branches.manuscript_service
    revision = journal["book_revision"]
    novel = journal["novel_id"]
    revised = {i["chapter_number"]: i for i in revision["tasks"]}
    records = []
    for old in revision["original_acceptances"]:
        chapter_id = old["manuscript_chapter_id"]
        current = manuscripts.get_chapter(novel, chapter_id).accepted
        task = revised.get(old["chapter_number"])
        decision = journal["revision_acceptances"][chapter_id] if task else old
        if (not current or current.revision != decision["accepted_revision"]
                or current.content_hash != decision["content_sha256"]
                or current.source_workflow_run_id != decision["workflow_run_id"]
                or hashlib.sha256(current.content.encode()).hexdigest() != current.content_hash):
            raise RuntimeError("Accepted text or chapter revision drifted before freezing.")
        projection = inspect_projections(manuscripts, branches.review_service.story_state_service.storage,
                                         novel, chapter_id, current.revision)
        if projection.blockers:
            raise RuntimeError(f"Unsettled projections: {projection.blockers}")
        record = dict(old)
        if task:
            run = manuscripts.workflow_storage.get_run(current.source_workflow_run_id)
            if (decision["approved_candidates_sha256"] != journal["approved_candidates_sha256"]
                    or task["run_id"] != current.source_workflow_run_id
                    or result_digest(run["result"]) != task["candidate"]["result_sha256"]
                    or task["candidate"]["content_sha256"] != current.content_hash
                    or not accepted_length_floor(run, current).committee):
                raise RuntimeError("Approved reduction evidence changed.")
            record = dict(decision, sequence_no=old["sequence_no"], manuscript_chapter_id=chapter_id,
                          candidate_revision=current.revision, content_characters=len(current.content),
                          revision_branch_id=revision["branch_id"], revision_task_id=task["task_id"])
        record.update(fact_projection_status=projection.fact_status, story_state_projection_status=projection.state_status)
        records.append(record)
    return records


def verify_recheck(journal, branches):
    novel, branch = journal["novel_id"], journal["book_revision"]["branch_id"]
    report = branches.review_service.review(novel, expected_project_revision=journal["source_project_revision"])
    continuity = branches.continuity_recheck_report(novel, branch)
    count = journal["blueprint"]["chapter_count"]
    first = min(t["chapter_number"] for t in journal["book_revision"]["tasks"])
    if (report.status != "pass" or any(f.blocking for f in report.findings)
            or report.summary.accepted_word_count < 80000 or report.summary.accepted_chapters != count
            or report.summary.planned_chapters != count or continuity.status != "pass"
            or continuity.blockers or continuity.findings
            or continuity.current_review_snapshot_token != report.snapshot_token
            or continuity.checked_chapter_numbers != list(range(first, count + 1))):
        raise RuntimeError(f"Book quality or downstream continuity failed: {report.status}, {continuity.status}.")
    journal["accepted_chapters"] = final_sources(journal, branches)
    journal["revision_continuity"] = continuity.model_dump(mode="json")
    journal["book_review"] = dict(
        status=report.status, snapshot_token=report.snapshot_token, planned_chapters=count, accepted_chapters=count,
        accepted_word_count=report.summary.accepted_word_count, quality_vector=report.summary.quality_vector,
        finding_count=len(report.findings), blocking_findings=sum(f.blocking for f in report.findings),
        duplicate_chapter_pairs=report.summary.duplicate_chapter_pairs,
    )
    return report



def freeze(journal, branches, report, output):
    from app.book_edition.schemas import BookEditionCreateRequest, BookEditionPublicationMetadata
    from app.book_edition.service import BookEditionService
    from app.novel_exports.edition_blind_review import (
        _edition_identity, publish_verified_edition_blind_review_artifacts,
    )
    from app.novel_exports.service import NovelExportService
    from app.release_engineering.edition_exports import validate_edition_exports
    from scripts.r8_edition_resume import write_export_once

    novel = journal["novel_id"]
    services = dict(novel_service=branches.novel_service, manuscript_service=branches.manuscript_service)
    editions = BookEditionService(**services, review_service=branches.review_service)
    edition, replay = editions.create(novel, BookEditionCreateRequest(
        snapshot_token=report.snapshot_token, expected_project_revision=report.project_revision,
        publication=BookEditionPublicationMetadata(author="NovelForge R8 evidence", language="zh-CN"),
    ))
    journal["edition"] = dict(edition_id=edition.edition_id, edition_number=edition.edition_number,
                              status=edition.status, chapter_count=edition.chapter_count,
                              snapshot_token=edition.snapshot_token, deduplicated=replay)
    exporter = NovelExportService(**services, edition_storage=editions.storage)
    folder = output.with_name(output.stem + "_exports")
    blind = output.with_name(output.stem + "_human_review")
    if folder.resolve() != folder or blind.resolve() != blind:
        raise RuntimeError("Unsafe revision export directory.")
    folder.mkdir(exist_ok=True)
    paths = {}
    for fmt in ("zip", "docx", "epub"):
        bundle = (exporter.export_edition(novel, edition.edition_id) if fmt == "zip" else
                  exporter.export_edition_format(novel, edition.edition_id, fmt))
        path = folder / bundle.filename
        if path.resolve() != path or path.parent != folder:
            raise RuntimeError("Unsafe export path.")
        write_export_once(path, bundle.content)
        paths[fmt] = path
        journal["exports"][fmt] = dict(
            filename=bundle.filename, path=str(path), byte_length=len(bundle.content), sha256=sha(path),
            manifest_sha256=bundle.manifest_sha256, file_count=bundle.file_count,
            accepted_chapter_count=bundle.accepted_chapter_count, media_type=bundle.media_type,
        )
    validate_edition_exports(paths, journal, _edition_identity(edition))
    mapping, packet, organizer = publish_verified_edition_blind_review_artifacts(edition, blind, journal["exports"])
    journal["human_blind_review"] = dict(
        status="pending_reader", reader_packet_path=str(packet), reader_packet_sha256=sha(packet),
        organizer_mapping_path=str(organizer), organizer_mapping_sha256=sha(organizer),
        protocol_version=mapping["protocol_version"], blind_sample_id=mapping["blind_sample_id"],
        edition_snapshot_sha256=mapping["edition_snapshot_sha256"],
    )
    journal.update(checkpoint_status="completed", result="pass", finished_at=datetime.now(timezone.utc).isoformat())
    journal["events"].append(dict(stage="revised_edition_frozen", at=journal["finished_at"],
                                  edition_id=edition.edition_id, snapshot_token=edition.snapshot_token,
                                  approved_candidates_sha256=journal["approved_candidates_sha256"]))



def run(args):
    root = Path(os.environ["R8_ISOLATED_DATA_ROOT"])
    parent = (root if args.autobook else root / "evidence") / args.checkpoint
    if args.autobook and args.checkpoint != "edition.json":
        raise RuntimeError("Autobook revision requires the original edition.json.")
    source = check_scope(root, parent, args.sha256)
    marker = root / "revision_origin.json"
    if (marker.resolve() != marker or json.loads(marker.read_bytes()) !=
            {"parent_sha256": args.sha256, "purpose": "isolated_book_revision"}):
        raise RuntimeError("An explicit isolated book revision copy is required.")
    output = parent.with_name("book_revision_" + args.sha256 + ".json")
    if output.resolve() != output:
        raise RuntimeError("Invalid revision journal path.")
    from app.book_review.branch_service import BookRevisionBranchService
    from app.orchestrator.service import NovelOrchestrationService

    with edition_evidence_lock(output):
        orchestration = NovelOrchestrationService()
        detail = orchestration.get(source["novel_id"], source["orchestration_id"])
        branches = BookRevisionBranchService(manuscript_service=orchestration.manuscript_service,
                                             workflow_queue=orchestration.workflow_queue)
        if output.exists():
            journal = _load_sealed_edition_evidence(output, expected_binding=source["run_binding"])
            if journal["book_revision"]["parent_sha256"] != args.sha256:
                raise RuntimeError("Book revision origin changed.")
        else:
            if args.mode not in ("prepare", "generate"):
                raise RuntimeError("Missing revision journal.")
            revision = prepare(source, detail, branches, args.sha256)
            journal = dict(source, book_revision=revision, result="pending_book_revision",
                           checkpoint_status="revision_prepared", finished_at=None)
            save_edition_evidence(output, journal, create_only=True)

        def save():
            if sha(parent) != args.sha256:
                raise RuntimeError("Terminal parent changed.")
            save_edition_evidence(output, journal, create_only=False)

        status = journal["checkpoint_status"]
        if args.mode == "generate" and status == "revision_prepared":
            verify_preparation(source, detail, branches, args.sha256, journal)
            asyncio.run(generate(source, journal, branches, save))
        if args.mode == "accept":
            if status not in {"revision_candidates_ready", "revision_accepting", "revision_recheck"}:
                raise RuntimeError("Only reviewed book revision candidates may advance.")
            approved_snapshot(source, journal, output, args.approve_candidates_sha256)
            if status == "revision_candidates_ready":
                verify_preparation(source, detail, branches, args.sha256, journal)
            if status != "revision_recheck":
                accept_candidates(source, journal, branches, save, args.approve_candidates_sha256)
            asyncio.run(recheck(journal, branches, save))
            report = verify_recheck(journal, branches)
            freeze(journal, branches, report, output)
            save()
        print(journal["checkpoint_status"], sha(output),
              [i["chapter_number"] for i in journal["book_revision"]["tasks"]], flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("prepare", "generate", "accept"))
    parser.add_argument("--approve-candidates-sha256")
    parser.add_argument("--autobook", action="store_true")
    parser.add_argument("--checkpoint", required=True)
    parser.add_argument("--sha256", required=True)
    run(parser.parse_args())
