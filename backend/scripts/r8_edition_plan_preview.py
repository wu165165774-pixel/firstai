"""Replay a proposed unaccepted suffix against an isolated Edition snapshot.

Use a disposable, offline copy of the domain stores. This command has no
apply or resume mode. It never issues a workflow or an acceptance decision.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from copy import deepcopy
from pathlib import Path

from app.blueprints.service import BlueprintRunService
from app.orchestrator.service import NovelOrchestrationService
from app.planner.schemas import ChapterPlanCandidate
from app.story_state.service import StoryStateService
from app.workflows.attempts import chapter_generation_attempt_count
from app.workflows.continuity_sources import paragraph_references, references
from app.workflows.length_edit import result_digest
from scripts.r8_edition_state_recovery import _attempt_ledger, validate_recorded_acceptances


def _unique(pairs):
    values = dict(pairs)
    if len(values) != len(pairs):
        raise ValueError("Duplicate proposal or evidence key.")
    return values


def _load(path: Path, digest: str) -> dict:
    if path.is_symlink() or not path.is_file():
        raise ValueError("Expected a regular evidence file.")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("Evidence SHA-256 mismatch.")
    value = json.loads(raw, object_pairs_hook=_unique)
    if not isinstance(value, dict):
        raise ValueError("Expected a JSON object.")
    return value


def _check_prefix(detail, verified: list[dict], changes: list[ChapterPlanCandidate]) -> None:
    prefix = len(verified)
    if (not changes or detail.current_sequence_no != prefix + 1
            or [item["sequence_no"] for item in verified] != list(range(1, prefix + 1))
            or [step.sequence_no for step in detail.steps] != list(range(1, len(detail.steps) + 1))
            or any(step.accepted_revision is None for step in detail.steps[:prefix])
            or any(step.accepted_revision is not None for step in detail.steps[prefix:])
            or [item.chapter_number for item in changes] != [
                step.chapter_number for step in detail.steps[prefix:]
            ]):
        raise ValueError("Proposal must cover exactly the remaining unaccepted chapters in order.")


def _check_excerpts(excerpts: list[dict], accepted: list[dict], storage) -> None:
    chapters = {item["chapter_number"]: item for item in accepted}
    texts = {}
    for excerpt in excerpts:
        n, position = excerpt["chapter"], excerpt["paragraph"]
        if type(n) is not int or n not in chapters or type(position) is not int or position < 1:
            raise ValueError("Invalid accepted paragraph coordinate.")
        if n not in texts:
            record = chapters[n]
            content = storage.get_run(record["workflow_run_id"])["latest_content"]
            if hashlib.sha256(content.encode()).hexdigest() != record["content_sha256"]:
                raise ValueError("Accepted source hash changed.")
            texts[n] = [line for line in content.splitlines() if line.strip()]
        if position > len(texts[n]) or texts[n][position - 1] != excerpt["text"]:
            raise ValueError("Accepted paragraph text changed.")


def _check_citations(changes, excerpts):
    verified = {(item["chapter"], item["paragraph"]) for item in excerpts}
    for plan in changes:
        allowed = references(plan.continuity_dependencies, plan.chapter_number)
        texts = [*plan.continuity_dependencies, *(beat.summary for beat in plan.scene_beats)]
        for text in texts:
            for chapter, position in paragraph_references(text):
                if chapter not in allowed or (chapter, position) not in verified:
                    raise ValueError(f"Missing accepted paragraph evidence for {chapter}.{position}.")


def _check_sources(package: dict, sources: dict[str, dict]) -> None:
    """Replay named model fields, including explicitly recorded prompt echoes."""
    chapters, replies, prompts = {}, {}, {}
    for name, source in sources.items():
        result = source.get("result") or source["reply"]
        if (source["persisted"] is not False or source["accepted"] is not False
                or result["provider"] != package["provider"] or result["model"] != package["model"]
                or result["finish_reason"] != "stop"):
            raise ValueError("Invalid model provenance for proposed plan.")
        if "result" in source:
            candidate = result["candidate"]
            key = str(candidate["chapter_number"])
            if (result["target"] != "chapter_plan" or result["persisted"] is not False or key in chapters
                    or source["source_terminal_sha256"] != package["terminal_sha256"]
                    or source["source_accepted_sha256"] != [x["content_sha256"] for x in package["accepted_prefix"]]
                    or any(source[k] != package[k] for k in ("novel_id", "blueprint_id", "compilation_revision"))):
                raise ValueError("Original planning source binding changed.")
            chapters[key] = deepcopy(candidate)
        else:
            replies[name] = json.loads(result["content"], object_pairs_hook=_unique)
            request = source.get("request") or {}
            messages = request.get("messages")
            if (not isinstance(messages, list) or not messages
                    or any(not isinstance(m, dict) or not isinstance(m.get("content"), str)
                           or not m["content"].strip() for m in messages)):
                raise ValueError("Missing original revision prompt.")
            prompts[name] = [m["content"] for m in messages]
    keys = package.get("source_keys", {})
    echoes = package.get("excluded_prompt_suffixes", {})
    if (keys.keys() | echoes.keys()) - package["field_sources"].keys():
        raise ValueError("Unbound model field.")
    for path, name in sorted(package["field_sources"].items(), key=lambda item: (len(item[0]), item[0])):
        if not re.fullmatch(
            r"[1-9]\d*\.(?:title|summary|objective|opening_state|closing_state|conflict|reveal|hook"
            r"|continuity_dependencies\.(?:0|[1-9]\d*)|scene_beats\.(?:0|[1-9]\d*)\.(?:title|summary|purpose))",
            path,
        ):
            raise ValueError("Invalid plan field path.")
        value = replies[name][keys.get(path, path)]
        if not isinstance(value, str) or not value.strip():
            raise ValueError("Expected a model text field.")
        if path in echoes:
            suffix = echoes[path]
            if (not suffix or not value.endswith(suffix)
                    or not any(suffix in prompt for prompt in prompts[name])):
                raise ValueError("Prompt echo does not match the recorded request.")
            value = value.removesuffix(suffix)
            if not value.endswith(("。", "！", "？")):
                raise ValueError("Prompt echo removal must preserve a complete sentence.")
        # A copied instruction is not independent model output. Check what
        # will actually be used, including after removing a recorded suffix.
        spellings = {value.strip(), *(json.dumps(value.strip(), ensure_ascii=ascii_only)[1:-1]
                                      for ascii_only in (True, False))}
        if any(text in prompt for text in spellings for prompt in prompts[name]):
            raise ValueError(f"Proposed field copies the revision prompt: {path}")
        chapter, *parts = path.split(".")
        node = chapters[chapter]
        for part in parts[:-1]:
            node = node[int(part)] if isinstance(node, list) else node[part]
        if isinstance(node, list) and int(parts[-1]) == len(node) and parts[0] == "continuity_dependencies":
            node.append(value)
        else:
            field = int(parts[-1]) if isinstance(node, list) else parts[-1]
            if not isinstance(node[field], str):
                raise ValueError("Only textual plan fields can be replaced.")
            node[field] = value
    if [chapters[k] for k in sorted(chapters, key=int)] != package["candidates"]:
        raise ValueError("Proposal differs from recorded model fields.")


def _plan_binding(step, plan) -> dict:
    if (plan.is_stale or step.chapter_plan_id != plan.chapter_plan_id
            or step.chapter_plan_revision != plan.revision or step.arc_id != plan.arc_id
            or step.arc_revision != plan.source_story_arc_revision or step.chapter_number != plan.chapter_number):
        raise ValueError("Orchestration no longer matches the Chapter Plan.")
    return dict(
        sequence_no=step.sequence_no, chapter_number=step.chapter_number,
        chapter_plan_id=step.chapter_plan_id, chapter_plan_revision=step.chapter_plan_revision,
        arc_id=step.arc_id, arc_revision=step.arc_revision,
        snapshot_digest=result_digest(plan.model_dump(mode="json")),
    )


def _impact(plan, proposed, ledger, limit):
    number = plan.chapter_number
    old = references(plan.continuity_dependencies, number)
    new = references(proposed.continuity_dependencies, number)
    spent = chapter_generation_attempt_count(ledger, number)
    return dict(
        chapter_number=number, source_revision=plan.revision,
        proposal_sha256=result_digest(proposed.model_dump(mode="json")),
        previous_sources=list(old), proposed_sources=list(new),
        omitted_sources=sorted(old.keys() - new.keys()), added_sources=sorted(new.keys() - old.keys()),
        charged_attempts=spent, ordinary_limit=limit, ordinary_remaining=max(0, limit - spent),
        prior_workflows=[row["workflow_run_id"] for row in ledger if row["chapter_number"] == number],
    )


def preview(*, terminal: Path, terminal_sha256: str, proposal: Path, proposal_sha256: str) -> dict:
    parent = _load(terminal, terminal_sha256)
    package = _load(proposal, proposal_sha256)
    if (parent["checkpoint_status"] != "terminal_blocked" or package["terminal_sha256"] != terminal_sha256
            or package["terminal_file"] != terminal.name or package["scope"] != "isolated_plan_proposal_only"
            or package["accepted"] is not False or package["persisted"] is not False
            or any(package[key] != parent[key] for key in ("novel_id", "user_id", "orchestration_id"))):
        raise ValueError("Expected an unaccepted proposal for this exact blocked Edition.")
    sources = {}
    for name, digest in package["sources"].items():
        source = proposal.parent / name
        if source.name != name or source.resolve().parent != proposal.parent.resolve():
            raise ValueError("Proposal source must be a sibling file.")
        sources[name] = _load(source, digest)
    _check_sources(package, sources)
    service = NovelOrchestrationService()
    storage = service.workflow_queue.run_storage
    novels = service.novel_service
    novel_id, owner = parent["novel_id"], parent["user_id"]
    detail = service.get(novel_id, parent["orchestration_id"])
    if (detail.user_id != owner or detail.revision != package["revision"]
            or package["provider"] != "deepseek" or detail.workflow.provider != package["provider"]
            or detail.workflow.model != package["model"] or parent["workflow"]["effective_model"] != package["model"]):
        raise ValueError("Orchestration owner, revision or text model changed.")
    accepted = validate_recorded_acceptances(parent, detail, service.manuscript_service, StoryStateService())
    ledger = _attempt_ledger(parent, detail, storage, novels=novels)
    if package["accepted_prefix"] != accepted or package["attempts_sha256"] != result_digest(ledger):
        raise ValueError("Accepted chapters or cumulative attempts changed.")
    changes = [ChapterPlanCandidate.model_validate(x, strict=True) for x in package["candidates"]]
    _check_prefix(detail, accepted, changes)
    _check_excerpts(package["accepted_excerpts"], accepted, storage)
    _check_citations(changes, package["accepted_excerpts"])
    ref = (novel_id, package["blueprint_id"], owner)
    book = BlueprintRunService()
    run = book.get(*ref)
    compilation = package["compilation_revision"]
    if (not run.full_book_acceptance_complete or run.is_stale or not run.full_book_compilation_artifact
            or run.full_book_compilation_artifact.compilation_revision != compilation):
        raise ValueError("Expected the original accepted Blueprint compilation.")
    original = book.list_chapter_candidates(*ref, compilation_revision=compilation)
    bible = novels.get_story_bible(novel_id)
    changes_by_number = {item.chapter_number: item for item in changes}
    bindings, impacts = [], []
    for step, item in zip(detail.steps, original, strict=True):
        plan = novels.get_chapter_plan(novel_id, step.chapter_plan_id)
        snapshot = novels.get_chapter_plan_revision(novel_id, step.chapter_plan_id, step.chapter_plan_revision)
        arc = novels.get_story_arc(novel_id, step.arc_id)
        canonical, _, _ = book._canonical_chapter_candidate(run, item, bible, arc)
        if (arc.is_stale or arc.revision != step.arc_revision or snapshot.snapshot != plan
                or not book._entity_matches_candidate(plan, canonical)):
            raise ValueError("Historical plan, accepted Blueprint or Story Arc changed.")
        bindings.append(_plan_binding(step, plan))
        replacement = changes_by_number.get(step.chapter_number)
        if replacement is not None:
            # Resolve aliases and locations without persisting or exporting the
            # acceptance metadata returned by the canonicalization helper.
            temporary = item.model_copy(update={"result": item.result.model_copy(update={"candidate": replacement})})
            book._canonical_chapter_candidate(run, temporary, bible, arc)
            impacts.append(_impact(plan, replacement, ledger, parent["workflow"]["max_chapter_attempts"]))
    if bindings != package["plan_bindings"]:
        raise ValueError("Proposal does not match the original planning snapshots.")
    report = book.preview_chapter_replacements(*ref, compilation_revision=compilation, candidates=changes)
    assessment = service.assess_recovery(novel_id, detail.orchestration_id, user_id=owner)
    if service.get(novel_id, detail.orchestration_id).revision != detail.revision:
        raise ValueError("Orchestration changed during preview.")
    return dict(
        scope="offline_plan_preview_only", terminal_sha256=terminal_sha256, proposal_sha256=proposal_sha256,
        persisted=False, authorized_for_generation=False, orchestration_revision=detail.revision,
        accepted_prefix_count=len(accepted), verified_excerpts=len(package["accepted_excerpts"]),
        attempt_count=len(ledger), attempts_sha256=result_digest(ledger), impact=impacts,
        current_blockers=assessment.reasons, validation=report.model_dump(mode="json"),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("terminal", "proposal"):
        parser.add_argument("--" + key, type=Path, required=True)
        parser.add_argument("--" + key + "-sha256", required=True)
    print(json.dumps(preview(**vars(parser.parse_args())), ensure_ascii=False, indent=2))
