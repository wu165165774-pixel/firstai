"""Create a separate, supervised chapter-plan revision from one stopped custom run."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
from datetime import datetime, timezone
from pathlib import Path
import re
import shutil

from scripts import r8_autobook as auto
from scripts import r8_chapter_plan_repair as repair
from scripts.audit_blueprint_plan_deepseek import _load_candidate, _validate_quotes
from scripts.r8_blueprint_evidence import (
    edition_evidence_lock, save_edition_evidence, validate_isolated_workspace,
)


def fixed_profile_v2(scope):
    """Recognize the released fixed-profile review contract without upgrading its history."""
    return (
        scope.get("profile") in {"mystery", "realism", "fantasy"}
        and scope.get("policy") == "all_chapters_grounded_v2"
        and scope.get("structured_findings") is not True
        and scope.get("finding_schema_version", 1) == 1
        and scope.get("locate_chapter_quotes") is not True
    )


def fixed_profile_structured_repair(scope):
    """Recognize the new realism review contract without changing older fixed runs."""
    return scope.get("profile") == "realism" and repair.supports_automatic_review(scope)


def fixed_profile_revision(scope):
    return fixed_profile_v2(scope) or fixed_profile_structured_repair(scope)


def branch_review(record, scope, evidence, *, allow_unresolved=False):
    """Validate the original review while keeping its unresolved verdict intact."""
    auto.check_review_source(record, scope, evidence)
    legacy_fixed = fixed_profile_v2(scope)
    structured_fixed = fixed_profile_structured_repair(scope)
    if not legacy_fixed and not structured_fixed:
        return auto.checked_review(record, scope, evidence)
    call = record["model_call"]
    if call.get("finish_reason") != "stop":
        raise RuntimeError("Fixed-profile planning review is incomplete.")
    version = scope.get("finding_schema_version", 1) if structured_fixed else 1
    review, errors = auto.parse_planning_report(record, version)
    if (errors or review is None or review.get("overall_status") != "review_required"
            or not isinstance(review.get("summary"), str) or not review["summary"].strip()
            or not review.get("findings")
            or (structured_fixed and review.get("upstream_consistent") is not True)
            or any(finding.get("severity") == "blocking" for finding in review["findings"])):
        raise RuntimeError("Only a complete nonblocking fixed-profile review may enter a revision branch.")
    if structured_fixed:
        for finding in review["findings"]:
            finding["repair_chapters"] = repair.action_chapters(finding)
    if any(
            not isinstance(finding.get("analysis"), str) or not finding["analysis"].strip()
            or not isinstance(finding.get("requirement_ids"), list)
            or any(not isinstance(requirement, str) or not requirement for requirement in finding["requirement_ids"])
            or (legacy_fixed and (not isinstance(finding.get("recommended_action"), str)
                                  or not finding["recommended_action"].strip()))
            for finding in review["findings"]):
        raise RuntimeError("Fixed-profile review findings lack a decision-ready evidence record.")
    unresolved = review.get("unresolved_requirements", [])
    if not allow_unresolved and unresolved:
        raise RuntimeError("Unresolved requirements need an explicit local revision decision.")
    return review


def _legacy_actions(review, edits):
    """Bind each legacy finding to explicitly decided, directly cited chapter edits."""
    actions = {}
    for edit in edits:
        if not isinstance(edit, dict) or not isinstance(edit.get("evidence"), list):
            raise RuntimeError("Invalid fixed-profile chapter decision.")
        actions.setdefault(edit.get("chapter_number"), edit)
    if len(actions) != len(edits):
        raise RuntimeError("Repeated fixed-profile chapter decision.")
    used_actions = set()
    requirement_coverage = {}
    for finding in review["findings"]:
        requirement_ids = finding.get("requirement_ids", [])
        if (not isinstance(requirement_ids, list)
                or any(not isinstance(requirement, str) or not requirement for requirement in requirement_ids)):
            raise RuntimeError("Legacy review has invalid requirement identifiers.")
        refs = {(item.get("path"), item.get("excerpt")) for item in finding.get("evidence", [])}
        targets = sorted(
            number for number, edit in actions.items()
            if any((item.get("path"), item.get("excerpt")) in refs for item in edit["evidence"])
        )
        if not targets:
            raise RuntimeError("Every legacy review finding needs a directly cited chapter decision.")
        finding["repair_chapters"] = targets
        finding["chapter_actions"] = {
            str(number): actions[number]["instruction"] for number in targets
        }
        used_actions.update(targets)
        for requirement in finding.get("requirement_ids", []):
            requirement_coverage.setdefault(requirement, set()).update(targets)
    for requirement in review.get("unresolved_requirements", []):
        if (not isinstance(requirement, dict) or not isinstance(requirement.get("requirement_id"), str)
                or not requirement.get("requirement_id") or not isinstance(requirement.get("reason"), str)
                or not requirement["reason"].strip()
                or not requirement_coverage.get(requirement["requirement_id"])):
            raise RuntimeError("An unresolved requirement has no directly cited local revision decision.")
    if used_actions != set(actions):
        raise RuntimeError("Every fixed-profile chapter decision must resolve a cited review finding.")
    return review


def verify_empty_origin(scope, evidence, initial):
    """Prove the first call exhausted reasoning without returning any review at all."""
    origin = evidence["empty_review_origin"]
    old, parent = origin["scope"], origin["checkpoint"]
    auto._verify_balance_history(parent)
    previous = parent["planning_review"]
    call = previous["model_call"]
    link = scope["review_recovery"]
    if ("review_branch" in scope or "review_branch" in old or "review_recovery" in old
            or "empty_review_origin" in parent or "chapter_repair" in parent or "full_book_acceptance" in parent
            or old.get("profile") != "custom" or old.get("policy") != repair.POLICY
            or old.get("finding_schema_version") != 4 or scope.get("finding_schema_version") != 5
            or old.get("structured_findings") is not True or not parent.get("finished_at") or not parent.get("error")
            or old["workspace"] == scope["workspace"]
            or {old["planning_id"], old["edition_id"]} & {scope["planning_id"], scope["edition_id"]}
            or any(old[k] != scope[k] for k in ("policy", "profile", "model", "brief", "input_sha256",
                                                "blueprint_db_name", "check_source_attribution",
                                                "check_arc_alignment", "locate_chapter_quotes", "structured_findings"))
            or auto.digest(parent) != link["parent_digest"] or auto.digest(old) != parent["autobook_contract_sha256"]
            or any(evidence[k] != parent[k] for k in (
                "run_id", "novel_id", "user_id", "source_brief_sha256", "author_brief_sha256", "blueprint_db_name"))
            or evidence["author_brief_sha256"] != scope["input_sha256"]
            or previous["run_revision"] != initial["run_revision"] or previous["input_payload"] != initial["input_payload"]
            or call.get("finish_reason") != "length" or call.get("raw_content") != ""
            or (call.get("usage") or {}).get("completion_tokens") != 32000):
        raise RuntimeError("Only an unedited, empty, truncated first review can be recovered.")
    auto.check_review_source(previous, old, parent)
    repair.source_paths(previous["input_payload"])


def verify_citation_origin(scope, evidence, current):
    """An old authorization lacking the automatic citation retry may use a new isolated copy."""
    origin = evidence.get("citation_review_origin") or {}
    old, parent = origin.get("scope"), origin.get("checkpoint")
    link = scope.get("review_recovery") or {}
    if (not old or not parent or link.get("kind") != "chapter_citation"
            or set(link) != {"kind", "parent_digest", "parent_sha256"}
            or link["parent_sha256"] != auto.digest(json.dumps(
                {**parent, "checkpoint_sha256": auto.digest(parent)}, ensure_ascii=False, sort_keys=True, indent=2,
            ).encode())
            or "chapter_citation_retry" in old or "review_branch" in scope
            or any(k in evidence for k in ("first_citation_review", "empty_review_origin", "chapter_repair"))
            or scope["workspace"] != str(Path(old["workspace"]).parent.with_name(
                Path(old["workspace"]).parent.name + "_citation_recovery") / "r8_book")
            or {old["planning_id"], old["edition_id"]} & {scope["planning_id"], scope["edition_id"]}
            or {k: v for k, v in scope.items() if k not in ("workspace", "planning_id", "edition_id",
                                                            "expires_at", "review_recovery")}
            != {k: v for k, v in old.items() if k not in ("workspace", "planning_id", "edition_id", "expires_at")}
            or not parent.get("finished_at") or not parent.get("error")
            or auto.digest(old) != parent["autobook_contract_sha256"] or auto.digest(parent) != link["parent_digest"]
            or any(parent.get(k) != evidence.get(k) for k in (
                "novel_id", "run_id", "user_id", "source_brief_sha256", "author_brief_sha256",
                "author_design_calls", "validation", "blueprint_db_name", "events", "arc_batches", "chapter_batches",
            ))
            or parent["author_brief_sha256"] != old["input_sha256"]
            or current["run_revision"] != parent["planning_review"]["run_revision"]
            or current["input_payload"] != parent["planning_review"]["input_payload"]):
        raise RuntimeError("Changed or ineligible chapter citation recovery.")
    auto._verify_balance_history(parent)
    reason = auto.verify_citation_failure(parent["planning_review"], old, parent)
    if parent["error"]["message"] != reason:
        raise RuntimeError("The original stop was not a chapter citation mismatch.")


def branch_data(scope, evidence):
    """Recompute permitted edits and preserve every finding, including those citing upstream."""
    branch = scope["review_branch"]
    history = evidence.get("chapter_repair", evidence.get("supervised_revision"))
    if not isinstance(history, dict):
        raise RuntimeError("Missing original planning review history.")
    parent, old = history["parent_checkpoint"], history["parent_scope"]
    legacy_fixed = fixed_profile_v2(old)
    structured_fixed = fixed_profile_structured_repair(old)
    supported_origin = repair.supports_automatic_review(old) or legacy_fixed
    input_binding = "fixture_digest" if legacy_fixed or structured_fixed else "author_brief_sha256"
    if "review_recovery" not in old:
        auto._verify_balance_history(parent)
    initial = history["initial_review"]
    if legacy_fixed and (set(history) - {
            "parent_checkpoint", "parent_scope", "initial_review", "model_call", "quote_path_corrections",
    }):
        raise RuntimeError("Unexpected fixed-profile revision history fields.")
    if (auto.digest(parent) != branch["parent_digest"] or auto.digest(old) != parent["autobook_contract_sha256"]
            or not supported_origin or "review_branch" in old
            or any(old[k] != scope[k] for k in ("policy", "profile", "model", "brief", "input_sha256", "blueprint_db_name"))
            or old["workspace"] == scope["workspace"]
            or {old["planning_id"], old["edition_id"]} & {scope["planning_id"], scope["edition_id"]}
            or not parent.get("finished_at") or not parent.get("error") or parent.get("full_book_acceptance")
            or initial != parent["planning_review"]
            or any(evidence[k] != parent[k] for k in (
                "run_id", "novel_id", "user_id", "source_brief_sha256", input_binding,
            )) or evidence[input_binding] != scope["input_sha256"]):
        raise RuntimeError("Expected the original stopped unaccepted review and a new matching scope.")
    # Only a separately commissioned, non-recursive branch may build on a
    # completed automatic edit. Never reset the original edit allowance.
    replayed = "chapter_repair" in parent
    if replayed != ("parent_repair_sha256" in branch):
        raise RuntimeError("The decision must explicitly bind the original repair.")
    if replayed:
        previous = parent["chapter_repair"]
        if (not isinstance(previous, dict)
                or set(previous) - {"initial_review", "model_call", "quote_path_corrections"}
                or not {"initial_review", "model_call"} <= set(previous)
                or auto.digest(previous) != branch["parent_repair_sha256"]
                or old.get("structured_findings") is not True
                or scope.get("structured_findings") is not True
                or scope.get("check_arc_alignment") is not True
                or scope.get("check_source_attribution") is not True):
            raise RuntimeError("Missing or changed automatic repair evidence.")
    if replayed or "review_recovery" in old or "empty_review_origin" in parent:
        auto.verify_repair_history(initial, old, parent)
    review = branch_review(initial, old, parent, allow_unresolved=legacy_fixed or structured_fixed)
    if (review["overall_status"] != "review_required" or not review["findings"]
            or any(f["severity"] == "blocking" for f in review["findings"])):
        raise RuntimeError("Only a conclusive nonblocking review may enter a revision branch.")
    payload = initial["input_payload"]
    paths = repair.source_paths(payload, replayed=replayed, legacy_fixed_profile=legacy_fixed)
    corrections = []
    if old.get("locate_chapter_quotes") is True:
        review, corrections = repair.locate_chapter_quotes(payload, review, replayed=replayed)
    try:
        repair.validate_repair_evidence(payload, review, paths)
    except RuntimeError as exc:
        raise RuntimeError("Original review contains unsupported evidence.") from exc
    edits = branch["edits"]
    grouped = "chapter_groups" in branch
    limit = repair.MAX_CHAPTERS * (2 if grouped and replayed else 1)
    if not isinstance(edits, list) or not 1 <= len(edits) <= limit:
        raise RuntimeError("Expected a bounded list of chapter decisions.")
    numbers = set()
    replacements = {}
    for edit in edits:
        n = edit["chapter_number"]
        if (type(n) is not int or n in numbers or not isinstance(edit["instruction"], str)
                or not 1 <= len(edit["instruction"].strip()) <= 1800
                or not isinstance(edit["evidence"], list) or not edit["evidence"]
                or _validate_quotes({"findings": [edit]}, paths)):
            raise RuntimeError("Invalid decision or ungrounded chapter citation.")
        direct = False
        for ref in edit["evidence"]:
            match = repair.CHAPTER.fullmatch(ref["path"])
            if not match or not repair.editable(match[2]) or len(ref["excerpt"].strip()) < 4:
                raise RuntimeError("Each supplemental citation needs a specific chapter field.")
            if "must_replace" in ref:
                path = ref["path"]
                if (ref["must_replace"] is not True or int(match[1]) != n or path in replacements
                        or paths[path].count(ref["excerpt"]) != 1):
                    raise RuntimeError("A required replacement needs a unique local citation.")
                replacements[path] = ref["excerpt"]
            direct |= int(match[1]) == n
        if not direct:
            raise RuntimeError("No direct citation for a requested chapter.")
        numbers.add(n)
    if legacy_fixed or structured_fixed:
        _legacy_actions(review, edits)
    for finding in review["findings"]:
        targets = finding.get("repair_chapters")
        if (not isinstance(targets, list) or not all(type(n) is int for n in targets)
                or not numbers.intersection(targets) or (replayed and not numbers.issuperset(targets))):
            raise RuntimeError("Every original finding needs an explicit local resolution.")
    data = {
        "book": payload, "audit": review, "allowed_chapters": sorted(numbers),
        **({"quote_path_corrections": corrections} if corrections else {}),
        "supervisor_decisions": edits,
        "instruction": "逐项落实主管的局部意见，所有允许章节都要有实质改动。全书上游仅供核对，不得修改。"
                       "在不改变上游的前提下解决全部原始问题和补充问题，不能解决则返回 stop。",
    }
    if grouped:
        if not replayed or repair.empty_dependencies(payload):
            raise RuntimeError("Chapter groups need a complete, previously revised book.")
        data["chapter_groups"] = branch["chapter_groups"]
        repair.verify_groups(data)
    repair.require_dependency_fills(data)
    if replacements:
        if len(replacements) > repair.MAX_CHANGES:
            raise RuntimeError("Too many required replacements for one revision.")
        data["required_replacements"] = replacements
        data["instruction"] += (
            " required_replacements 按路径列出必须纠正的旧表述。逐条输出该路径的完整新字段，"
            "不得遗漏或保留相冲突的原句。再检查相关分场、目的、标题、摘要、首尾和前后章的其他字段，"
            "在同一份 changes 内同步必要修改。没有列入本表的引文仅供核对。"
        )
    return data


def _source(path):
    if path.resolve() != path or not path.is_file():
        raise RuntimeError("Expected a regular isolated source.")
    return path


def prepare(source, root, decision):
    old = auto.sealed(_source(source / "authorization.json"))
    parent = auto.sealed(_source(source / "blueprint.json"))
    if (not re.fullmatch(r"blueprint_runs_\d{8}T\d{6}\.db", old["blueprint_db_name"])
            or (source / "edition.json").exists() or parent["blueprint_db_name"] != old["blueprint_db_name"]
            or decision["parent_sha256"] != auto.digest((source / "blueprint.json").read_bytes())
            or source == root or source.is_relative_to(root) or root.is_relative_to(source)):
        raise RuntimeError("Wrong or changed branch source.")
    scope = {
        **old, "workspace": str(root), "planning_id": decision["planning_id"].strip(),
        **({"finding_schema_version": 5 if decision.get("recover_empty_review") is True
            else max(6, old.get("finding_schema_version", 1))}
           if old.get("structured_findings") is True else {}),
        "edition_id": decision["edition_id"].strip(), "expires_at": decision["expires_at"],
    }
    if old["policy"] == repair.POLICY and old["profile"] == "custom":
        scope["check_source_attribution"] = True
        scope["check_arc_alignment"] = True
    link = {"parent_digest": auto.digest(parent), "parent_sha256": decision["parent_sha256"]}
    if decision.get("recover_chapter_citation") is True:
        if set(decision) != {"recover_chapter_citation", "parent_sha256", "planning_id", "edition_id", "expires_at"}:
            raise RuntimeError("A citation recheck cannot include editing instructions.")
        scope["review_recovery"] = {**link, "kind": "chapter_citation"}
    elif decision.get("recover_empty_review") is True:
        if set(decision) != {"recover_empty_review", "parent_sha256", "planning_id", "edition_id", "expires_at"}:
            raise RuntimeError("An empty review recovery cannot include editing instructions.")
        scope["review_recovery"] = link
    else:
        scope.pop("review_recovery", None)
        scope["review_branch"] = {
            **link, "edits": decision["edits"],
            **({"chapter_groups": decision["chapter_groups"]} if "chapter_groups" in decision else {}),
            **({"parent_repair_sha256": decision["parent_repair_sha256"]}
               if "parent_repair_sha256" in decision else {}),
        }
    auto.check_scope(scope)
    evidence = {k: v for k, v in parent.items() if k not in (
        "finished_at", "error", "review_started_at", "autobook_contract_sha256",
    )}
    evidence["autobook_contract_sha256"] = auto.digest(scope)
    if decision.get("recover_chapter_citation") is True:
        evidence["citation_review_origin"] = {"scope": old, "checkpoint": parent}
        verify_citation_origin(scope, evidence, parent["planning_review"])
        data = {"book": parent["planning_review"]["input_payload"]}
    elif "review_recovery" in scope:
        evidence["empty_review_origin"] = {"scope": old, "checkpoint": parent}
        verify_empty_origin(scope, evidence, parent["planning_review"])
        data = {"book": parent["planning_review"]["input_payload"]}
    else:
        evidence.pop("empty_review_origin", None)
        history_key = "chapter_repair" if not fixed_profile_v2(old) else "supervised_revision"
        history = {
            "parent_checkpoint": parent, "parent_scope": old, "initial_review": parent["planning_review"],
        }
        evidence[history_key] = history
        data = branch_data(scope, evidence)
        if "quote_path_corrections" in data:
            history["quote_path_corrections"] = data["quote_path_corrections"]
    payload, _ = _load_candidate(
        _source(source / old["blueprint_db_name"]), parent["run_id"], include_story_sources=True,
        required_model=old["model"], include_revision_origins=not fixed_profile_v2(old),
        author_design_binding=(old, parent),
    )
    if payload != data["book"]:
        raise RuntimeError("Parent candidate differs from the stopped review.")
    return scope, evidence, data


async def revise(root, scope, evidence, data):
    from app.blueprints.schemas import BlueprintFullBookAcceptRequest
    from app.blueprints.service import BlueprintRunService

    path = root / "blueprint.json"
    def save(state):
        save_edition_evidence(path, state, create_only=False)

    def guard():
        auto.check_scope(scope)
        if auto.sealed(root / "authorization.json") != scope:
            raise RuntimeError("Revision authorization changed.")

    service = BlueprintRunService()
    ids = evidence["novel_id"], evidence["run_id"], evidence["user_id"]
    run = service.get(*ids)
    if (run.status != "ready" or run.revision != evidence["planning_review"]["run_revision"]
            or not service.validate_full_book_blueprint(*ids).acceptance_allowed):
        raise RuntimeError("Parent is no longer a ready blueprint.")
    guard()
    if "citation_review_origin" in evidence:
        verify_citation_origin(scope, evidence, evidence.pop("planning_review"))
        expected = data["book"]
    elif "review_recovery" in scope:
        verify_empty_origin(scope, evidence, evidence.pop("planning_review"))
        expected = data["book"]
    else:
        history_key = "chapter_repair" if not fixed_profile_v2(scope) else "supervised_revision"
        history = evidence[history_key]
        if "chapter_groups" in data:
            calls = []
            history["model_call"] = {"group_calls": calls}
            for group in repair.group_requests(data):
                guard()
                call = await repair.generate(group, scope["model"])
                calls.append(call)
                save(evidence)
                repair.replay(group, call, scope["model"])
        else:
            history["model_call"] = await repair.generate(data, scope["model"])
            save(evidence)
        expected, changes = repair.replay(
            data, history["model_call"], scope["model"],
            include_revision_origins=not fixed_profile_v2(scope),
        )
        run, validation = repair.apply(service, run, changes, data["book"]["compilation_revision"], guard)
        evidence["validation"] = validation.model_dump(mode="json")
    actual, _ = _load_candidate(
        root / scope["blueprint_db_name"], run.run_id, include_story_sources=True,
        required_model=scope["model"], include_revision_origins=not fixed_profile_v2(scope),
        author_design_binding=(scope, evidence),
    )
    if actual != expected:
        raise RuntimeError("Post-revision candidates differ from the validated proposal.")
    run = await auto.review_before_acceptance(
        evidence, service.novel_service.get_book_brief(run.novel_id), run, save,
        root=root, contract_digest=auto.digest(scope), service=service,
    )
    guard()
    accepted = service.accept_full_book(
        run.novel_id, run.run_id, BlueprintFullBookAcceptRequest(
            user_id=run.user_id, expected_revision=run.revision, confirm_unresolved_requirements=False,
        ),
    )
    run = accepted.run
    evidence["full_book_acceptance"] = {
        "at": datetime.now(timezone.utc).isoformat(), "status": run.status, "revision": run.revision,
        "accepted_story_arc_count": accepted.accepted_story_arc_count,
        "accepted_chapter_plan_count": accepted.accepted_chapter_plan_count,
        "authoritative_persisted": run.authoritative_persisted,
        "full_book_acceptance_complete": run.full_book_acceptance_complete,
    }
    evidence["finished_at"] = datetime.now(timezone.utc).isoformat()
    save(evidence)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--authorize-planning", action="store_true", required=True)
    parser.add_argument("--authorize-edition", action="store_true", required=True)
    parser.add_argument("--preflight-only", action="store_true")
    args = parser.parse_args()
    parent = validate_isolated_workspace(args.workspace, Path("/app/data"))
    if parent.parent != Path("/app/data") or any(parent.iterdir()):
        raise ValueError("Use a new empty isolated branch workspace.")
    root = parent / "r8_book"
    source = Path("/source")
    decision = json.loads(Path("/opt/decision.json").read_bytes(), object_pairs_hook=auto._unique_fields)
    database = auto.sealed(_source(source / "authorization.json"))["blueprint_db_name"]
    if not re.fullmatch(r"blueprint_runs_\d{8}T\d{6}\.db", database):
        raise RuntimeError("Invalid source planning database name.")
    files = [database, "novels.db", "workflow_runs.db", "memory.db",
             "external_knowledge.db", "temporal_graph.db"]
    for name in files:
        _source(source / name)
        if list(source.glob(name + "-*")):
            raise RuntimeError("Branch source must be offline with no SQLite sidecars.")
    if args.preflight_only:
        scope, evidence, data = prepare(source, root, decision)
        key = "recover_chapter_citation" if "citation_review_origin" in evidence else "recover_empty_review"
        report = ({key: True, "unchanged_chapters": len(data["book"]["chapter_candidates"])}
                  if "review_recovery" in scope else
                  {"chapters": data["allowed_chapters"], "findings": len(data["audit"]["findings"])})
        print(json.dumps({"status": "preflight_passed", **report, "model_requests": 0}))
        return
    with auto.edition_evidence_lock(parent / "autobook"):
        # Candidate verification loads the story services, which initialize
        # their SQLite stores. They must see the copied databases first.
        root.mkdir()
        for name in files:
            shutil.copyfile(source / name, root / name)
            if auto.digest((root / name).read_bytes()) != auto.digest((source / name).read_bytes()):
                raise RuntimeError("Copied branch source differs from the original.")
        (root / "vector_db").mkdir()
        scope, evidence, data = prepare(source, root, decision)
        if scope["blueprint_db_name"] != database:
            raise RuntimeError("Source planning database changed during copy.")
        os.environ.update(auto.runtime_env(root, scope))
        save_edition_evidence(root / "authorization.json", dict(scope), create_only=True)
        save_edition_evidence(root / "blueprint.json", evidence, create_only=True)
        try:
            asyncio.run(revise(root, scope, evidence, data))
        except Exception as exc:
            evidence["finished_at"] = datetime.now(timezone.utc).isoformat()
            evidence["error"] = {"message": str(exc), "type": type(exc).__name__}
            save_edition_evidence(root / "blueprint.json", evidence, create_only=False)
            raise
        print(json.dumps(auto.advance(root, scope), ensure_ascii=False))


if __name__ == "__main__":
    main()
