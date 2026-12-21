"""Read-only progress and delivery checks. Never authorizes work or releases a book."""
from __future__ import annotations

import argparse
import json
import math
import re
import sqlite3
from pathlib import Path

from scripts.r8_autobook import (
    _unique_fields, arc_check_matches, chapter_check_matches, digest, parse_planning_report, sealed, verify_autobook_origin,
)
from scripts.r8_blueprint_evidence import _load_sealed_edition_evidence, validate_isolated_workspace


def _latency_ms(attempts: list[dict]) -> int | None:
    latency = [a.get("latency_ms") for a in attempts]
    if not all(type(ms) in (int, float) and math.isfinite(ms) and ms >= 0 for ms in latency):
        return None
    total = sum(latency)
    return round(total) if math.isfinite(total) else None


def _generation_counts(attempts: list[dict]) -> dict:
    """Summarize saved calls without exposing model output or treating it as acceptance."""
    if not isinstance(attempts, list) or any(not isinstance(a, dict) for a in attempts):
        raise RuntimeError("Invalid planner generation history.")
    truncated = [a for a in attempts if a.get("finish_reason") == "length"]
    result = {
        "recorded_attempts": len(attempts), "truncated_attempts": len(truncated),
        "truncated_latency_ms": _latency_ms(truncated),
    }
    empty_hash = digest(b"")
    empty = [a for a in attempts if a.get("finish_reason") == "stop" and a.get("output_sha256") == empty_hash]
    if empty:
        tokens = [
            usage.get("completion_tokens") if isinstance(usage, dict) else None
            for usage in (a.get("usage") for a in empty)
        ]
        result.update(
            empty_stop_attempts=len(empty),
            empty_stop_latency_ms=_latency_ms(empty),
            empty_stop_completion_tokens=sum(tokens) if all(type(n) is int and n >= 0 for n in tokens) else None,
        )
    return result


def _planning_counts(db: Path, run_id: str) -> dict:
    if db.resolve() != db or not db.is_file():
        raise RuntimeError("Missing isolated planning database.")
    connection = sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True, timeout=5)
    try:
        connection.execute("PRAGMA query_only=ON")
        connection.execute("BEGIN")
        row = connection.execute(
            "SELECT status, revision, full_book_compilation_revision, updated_at, "
            "json_extract(novel_plan_result_json, '$.metadata.planner_generation_history'), "
            "json_extract(story_bible_result_json, '$.metadata.generation_attempts'), "
            "json_extract(story_bible_result_json, '$.metadata.first_finish_reason'), "
            "json_array_length(story_bible_result_json, '$.metadata.brief_grounding_review.attempts') "
            "FROM blueprint_runs WHERE run_id=?", (run_id,),
        ).fetchone()
        if row is None:
            raise RuntimeError("Unknown isolated Blueprint run.")
        result = {"blueprint_status": row[0], "blueprint_revision": row[1], "last_change": row[3]}
        if row[4] is not None:
            result["novel_plan_generation"] = _generation_counts(json.loads(row[4]))
        if row[5] is not None:
            if type(row[5]) is not int or row[5] < 1:
                raise RuntimeError("Invalid Story Bible generation count.")
            result["story_bible_generation"] = {
                "recorded_attempts": row[5], "first_truncated": row[6] == "length" if row[6] else None,
                "grounding_review_attempts": row[7],
            }
        for kind, coordinates in (("arc", "volume_number, arc_number"), ("chapter", "chapter_number")):
            rows = connection.execute(
                "SELECT status, updated_at, json_extract(result_json, '$.metadata.planner_generation_history') FROM ("
                f"SELECT status, updated_at, result_json, ROW_NUMBER() OVER (PARTITION BY {coordinates} "
                f"ORDER BY candidate_revision DESC) AS current_head FROM blueprint_{kind}_candidates "
                "WHERE run_id=? AND compilation_revision=?) WHERE current_head=1",
                (run_id, row[2]),
            )
            counts = {}
            attempts = []
            for status, changed, raw in rows:
                counts[status] = counts.get(status, 0) + 1
                result["last_change"] = max(result["last_change"], changed)
                if raw is not None:
                    history = json.loads(raw)
                    if not isinstance(history, list) or any(not isinstance(a, dict) for a in history):
                        raise RuntimeError("Invalid planner generation history.")
                    attempts.extend(history)
            result[kind + "_candidates"] = counts
            # Historical revisions can inherit an identical generation history.
            # Summarize only the current heads, never billable or wall-clock time.
            result[kind + "_generation"] = _generation_counts(attempts)
        return result
    finally:
        connection.close()


def _review_progress(plan: dict, version: int = 1) -> dict:
    """Describe the model's report only. Never infer acceptance from its verdict."""
    from scripts.audit_blueprint_plan_deepseek import _validate_quotes, review_source_paths

    def summary(record: dict) -> dict:
        call = record["model_call"]
        raw = call["raw_content"]
        if (digest(raw.encode()) != call["raw_content_sha256"]
                or digest(record["input_payload"]) != record["input_sha256"]):
            raise RuntimeError("Planning review checkpoint has changed.")
        try:
            review, errors = parse_planning_report(record, version)
        except (RuntimeError, ValueError, TypeError):
            return {"reported_status": "invalid"}
        if errors or not review:
            return {"reported_status": "invalid"}
        findings = review["findings"]
        paths = review_source_paths(record["input_payload"]) if findings else {}
        from scripts.r8_chapter_plan_repair import action_chapters, empty_dependencies

        empty = empty_dependencies(record["input_payload"])
        mismatches, missing, cited = [], [], set()
        targets = set()
        valid_scope = True
        for index, finding in enumerate(findings):
            try:
                numbers = (action_chapters(finding) if "chapter_actions" in finding
                           else finding.get("repair_chapters"))
                if not isinstance(numbers, list) or not numbers or any(type(n) is not int or n < 1 for n in numbers):
                    valid_scope = False
                else:
                    targets.update(numbers)
            except RuntimeError:
                valid_scope = False
            for position, ref in enumerate(finding["evidence"]):
                if (isinstance(ref, dict) and ref.get("excerpt") == "" and isinstance(ref.get("path"), str)
                        and ref["path"] in empty):
                    missing.append(ref["path"])
                    continue
                if _validate_quotes({"findings": [{"evidence": [ref]}]}, paths):
                    mismatches.append({"finding_index": index, "evidence_index": position})
                    continue
                match = re.match(r"chapters\.([1-9]\d{0,6})\.candidate\.", ref["path"])
                if match:
                    cited.add(int(match[1]))
        pass_evidence = {}
        if review["overall_status"] == "pass":
            chapters = record["input_payload"]["chapter_candidates"]
            checks = review.get("chapter_checks")
            if not isinstance(checks, list):
                checks = []
            pass_evidence = {
                "chapter_check_count": len(checks),
                "unmatched_chapter_checks": [
                    n for n, item in enumerate(chapters, 1)
                    if n > len(checks) or not chapter_check_matches(n, item, checks[n - 1])
                ],
            }
            if version >= 2 or "arc_checks" in review:
                arcs = record["input_payload"]["arc_candidates"]
                arc_checks = review.get("arc_checks")
                if not isinstance(arc_checks, list):
                    arc_checks = []
                pass_evidence["arc_check_count"] = len(arc_checks)
                pass_evidence["unmatched_arc_checks"] = [
                    arc.get("path") for i, arc in enumerate(arcs)
                    if i >= len(arc_checks) or not arc_check_matches(arc, arc_checks[i])
                ]
        return {
            "reported_status": review["overall_status"],
            **pass_evidence,
            "findings": {level: sum(f["severity"] == level for f in findings)
                         for level in ("blocking", "major", "minor")},
            "unresolved_count": len(review.get("unresolved_requirements", [])),
            "cited_chapters": sorted(cited),
            "reported_repair_chapters": sorted(targets) if valid_scope else None,
            "unmatched_citations": mismatches,
            **({"empty_dependency_paths": sorted(set(missing))} if missing else {}),
        }

    current = plan.get("planning_review")
    origin = plan.get("citation_review_origin")
    first = origin["checkpoint"]["planning_review"] if origin else plan.get("first_citation_review")
    if first:
        result = {"first_citation_review": summary(first)}
        if current and current != first:
            result["planning_review"] = summary(current)
        return result
    if not current:
        return {}
    history = plan.get("chapter_repair")
    if not history:
        return {"planning_review": summary(current)}
    first = history["initial_review"]
    result = {"planning_review": summary(first), "repair_response_received": "model_call" in history}
    if current["input_sha256"] != first["input_sha256"]:
        result["revised_planning_review"] = summary(current)
    return result


def _accepted_word_count(root: Path, run: dict) -> int:
    """Count only checkpointed revisions. Raw content_characters includes whitespace."""
    accepted = run["accepted_chapters"]
    if not accepted:
        return 0
    path = root / "novels.db"
    if (run["run_binding"]["storage_paths"]["NOVELFORGE_NOVEL_DB_PATH"] != str(path)
            or path.resolve() != path or not path.is_file()):
        raise RuntimeError("Expected the original isolated novel database.")
    conn = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=5)
    try:
        conn.execute("PRAGMA query_only=ON")
        rows = conn.execute(
            "SELECT c.chapter_number, c.manuscript_chapter_id, c.accepted_revision, "
            "r.source_workflow_run_id, r.content_hash, r.content FROM manuscript_chapters c "
            "JOIN manuscript_revisions r ON r.manuscript_chapter_id=c.manuscript_chapter_id "
            "AND r.novel_id=c.novel_id AND r.revision=c.accepted_revision "
            "WHERE c.novel_id=? AND c.chapter_number BETWEEN 1 AND ? ORDER BY c.chapter_number",
            (run["novel_id"], len(accepted)),
        ).fetchall()
    finally:
        conn.close()
    if len(rows) != len(accepted):
        raise RuntimeError("Missing checkpointed manuscript revision.")
    total = 0
    for n, (row, item) in enumerate(zip(rows, accepted), 1):
        content = row[-1]
        expected = (n, item["manuscript_chapter_id"], item["accepted_revision"],
                    item["workflow_run_id"], item["content_sha256"])
        if (item["chapter_number"] != n or row[:-1] != expected
                or not isinstance(content, str) or not content.strip()
                or len(content) != item["content_characters"] or digest(content.encode()) != item["content_sha256"]):
            raise RuntimeError("Checkpointed manuscript source or content changed.")
        total += len(re.sub(r"\s+", "", content))
    return total


def _live_orchestration(root: Path, run: dict) -> dict:
    """A pause can be newer than the last sealed Edition checkpoint."""
    if run.get("checkpoint_status") != "running" or not run.get("orchestration_id"):
        return {}
    path = root / "workflow_runs.db"
    if (run["run_binding"]["storage_paths"]["NOVELFORGE_WORKFLOW_DB_PATH"] != str(path)
            or path.resolve() != path or not path.is_file()):
        raise RuntimeError("Expected the original isolated workflow database.")
    conn = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=5)
    try:
        row = conn.execute(
            "SELECT status, revision, current_sequence_no, updated_at FROM novel_orchestrations "
            "WHERE orchestration_id=? AND novel_id=? AND user_id=? AND idempotency_key=?",
            (run["orchestration_id"], run["novel_id"], run["user_id"], run["idempotency_key"]),
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        raise RuntimeError("Missing or mismatched isolated orchestration.")
    status, revision, current, updated = row
    result = {"orchestration_status": status, "orchestration_revision": revision,
              "current_sequence_no": current, "orchestration_updated_at": updated}
    if status == "paused":
        result.update(stage="paused", checkpoint_status=run["checkpoint_status"])
    return result


def _edition_progress(root: Path, path: Path) -> tuple[Path, dict, int]:
    """Follow only the content-addressed descendants of this terminal checkpoint."""
    run = _load_sealed_edition_evidence(path)
    depth = 0
    while run.get("checkpoint_status") == "terminal_blocked":
        raw = path.read_bytes()
        if json.loads(raw, object_pairs_hook=_unique_fields) != run:
            raise RuntimeError("Edition recovery parent changed during inspection.")
        sha = digest(raw)
        target = root / "evidence" / f"edition_recovered_{sha}.json"
        if target.resolve() != target or target.is_symlink():
            raise RuntimeError("Linked Edition recovery checkpoints are not supported.")
        if not target.exists():
            break
        child = _load_sealed_edition_evidence(target)
        rec = child.get("state_recovery")
        old, new = run["run_binding"], child["run_binding"]
        if (run.get("result") != "blocked" or not run.get("finished_at") or not run.get("orchestration_id")
                or run.get("edition") is not None or run["exports"]
                or not isinstance(rec, dict) or type(rec.get("expected_orchestration_revision")) is not int):
            raise RuntimeError("Edition recovery has no valid blocked parent.")
        if (not new.get("runner_sources") or not old.get("runner_sources")
                or new != {**old, "runner_sources": new["runner_sources"]}
                or any(child.get(k) != run.get(k) for k in (
                    "idempotency_key", "orchestration_id", "novel_id", "user_id", "workflow",
                    "production_authorization", "blueprint_source",
                ))):
            raise RuntimeError("Edition recovery changed the original run or authorization.")
        expected = {
            "parent_path": str(path), "parent_sha256": sha, "model_calls": 0,
            "parent_terminal": {k: run.get(k) for k in (
                "result", "finished_at", "terminal_error", "checkpoint_status", "orchestration_terminal",
            )},
            "parent_accepted_chapters": run["accepted_chapters"], "parent_chapter_runs": run["chapter_runs"],
            "previous_recovery": run.get("state_recovery"), "runner_sources_before": old["runner_sources"],
            "runner_sources_after": new["runner_sources"],
        }
        if digest({k: rec[k] for k in expected if k in rec}) != digest(expected):
            raise RuntimeError("Edition recovery does not reproduce its parent records.")
        events = run["events"]
        event = child["events"][len(events)] if len(child["events"]) > len(events) else None
        if (child["events"][:len(events)] != events or not isinstance(event, dict)
                or event.get("stage") != "terminal_state_recovery_prepared"
                or event.get("parent_sha256") != sha or event.get("model_calls") != 0
                or event.get("orchestration_revision") != rec["expected_orchestration_revision"]
                or type(event.get("accepted_chapters")) is not int
                or not len(run["accepted_chapters"]) <= event["accepted_chapters"] <= len(child["accepted_chapters"])
                or len(child["chapter_runs"]) < len(run["chapter_runs"])):
            raise RuntimeError("Edition recovery has inconsistent history.")
        path, run = target, child
        depth += 1
    return path, run, depth


def _verified_delivery(root: Path, run: dict, *, checkpoint: Path | None = None) -> dict:
    from app.novel_exports.edition_blind_review import create_edition_blind_review_artifacts
    from app.release_engineering.edition_exports import validate_edition_exports
    from app.release_engineering.edition_quality import verify_machine_review
    from app.release_engineering.roadmap_readiness import RoadmapReadinessService

    def local(name):
        path = Path(name)
        if not path.is_relative_to(root) or path.resolve() != path or not path.is_file():
            raise RuntimeError("Delivery path has left the isolated workspace.")
        return path

    blind = run["human_blind_review"]
    mapping_path = local(blind["organizer_mapping_path"])
    mapping_raw = mapping_path.read_bytes()
    if digest(mapping_raw) != blind["organizer_mapping_sha256"]:
        raise RuntimeError("Organizer mapping digest mismatch.")
    mapping = json.loads(mapping_raw)
    paths = {kind: local(record["path"]) for kind, record in run["exports"].items()}
    if set(paths) != {"zip", "docx", "epub"}:
        raise RuntimeError("Incomplete Edition export set.")
    book = validate_edition_exports(paths, run, mapping["edition"])
    database = local(run["run_binding"]["storage_paths"]["NOVELFORGE_WORKFLOW_DB_PATH"])
    if database != root / "workflow_runs.db":
        raise RuntimeError("Expected the original isolated workflow database.")
    novel_path = local(run["run_binding"]["storage_paths"]["NOVELFORGE_NOVEL_DB_PATH"])
    if novel_path != root / "novels.db":
        raise RuntimeError("Expected the original isolated novel database.")
    blueprint = sealed(local(root / "blueprint.json"))
    machine = verify_machine_review(database, book, run, _unique_fields,
                                    blueprint=blueprint, novel_path=novel_path)
    RoadmapReadinessService.verify_production_scope(
        local(checkpoint or root / "edition.json"), run, blueprint, book,
    )
    packet, expected = create_edition_blind_review_artifacts(book, sample_id=blind["blind_sample_id"])
    words = sum(len(re.sub(r"\s+", "", chapter.content)) for chapter in book.chapters)
    review = run["book_review"]
    if (run["result"] != "pass" or book.edition_id != run["edition"]["edition_id"]
            or book.status != "frozen" or run["edition"]["status"] != "frozen"
            or review["status"] != "pass" or review["blocking_findings"] != 0
            or run["orchestration_terminal"]["status"] != "completed"
            or words != review["accepted_word_count"]
            or book.chapter_count != review["planned_chapters"] or book.chapter_count != review["accepted_chapters"]
            or mapping != expected or packet != local(blind["reader_packet_path"]).read_bytes()
            or digest(packet) != blind["reader_packet_sha256"]):
        raise RuntimeError("Edition, review, or reader packet does not reproduce the frozen book.")
    return {
        "delivery_verified": True, "word_count": words, "edition_id": book.edition_id,
        "machine_overall": machine["quality_vector"]["overall"], "machine_review": machine,
        "reader_packet_sha256": digest(packet),
    }


def inspect_book(root: Path, *, data_parent=Path("/app/data")) -> dict:
    validate_isolated_workspace(root, data_parent)
    if root.parent.parent != data_parent or root.name != "r8_book":
        raise ValueError("Expected an isolated automatic book workspace.")
    for name in ("authorization.json", "blueprint.json", "edition.json"):
        if (root / name).resolve() != root / name:
            raise RuntimeError("Linked checkpoints are not supported.")
    scope = sealed(root / "authorization.json")
    if (scope["workspace"] != str(root)
            or not re.fullmatch(r"blueprint_runs_\d{8}T\d{6}\.db", scope["blueprint_db_name"])):
        raise RuntimeError("Unexpected automatic book authorization.")
    result = {
        "title": scope["brief"].get("title"), "target_word_count": scope["brief"]["target_word_count"],
        "profile": scope["profile"], "model": scope["model"], "model_requests": 0,
        "stage": "initializing", "accepted_chapters": 0, "accepted_word_count": 0, "delivery_verified": False,
        "human_review": "not_evaluated", "release_decision": "pending",
    }
    if "review_branch" in scope:
        result["supervised_revision"] = True
        result["parent_sha256"] = scope["review_branch"]["parent_sha256"]
    source = root / "blueprint.json"
    if not source.exists():
        return result
    plan = sealed(source)
    if plan["autobook_contract_sha256"] != digest(scope):
        raise RuntimeError("Different planning authorization.")
    if "author_design_version" in scope:
        result["author_design_generation"] = _generation_counts(plan.get("author_design_calls", []))
    if plan.get("run_id"):
        result.update(_planning_counts(root / scope["blueprint_db_name"], plan["run_id"]))
    result["stage"] = "planning_review" if plan.get("review_started_at") else "planning"
    if plan.get("planning_review"):
        result.update(_review_progress(plan, scope.get("finding_schema_version", 1)))
    for event in plan["events"]:
        if event["stage"] == "full_book_compilation":
            result.update(planned_chapters=event["chapter_count"], planned_arcs=event["arc_count"])
    if plan.get("error"):
        result.update(stage="planning_stopped", error=plan["error"]["message"])
        return result
    if not plan.get("finished_at"):
        return result
    result["stage"] = "planning_finished"
    output = root / "edition.json"
    if not output.exists():
        return result
    output, run, depth = _edition_progress(root, output)
    if depth:
        result.update(recovery_depth=depth, edition_checkpoint=output.relative_to(root).as_posix())
    result["planning_origin"] = verify_autobook_origin(root, run)
    result.update(
        stage=run["checkpoint_status"], accepted_chapters=len(run["accepted_chapters"]),
        last_change=(run["events"][-1]["at"] if run["events"] else run["started_at"]),
        workflow_count=len(run["chapter_runs"]),
    )
    if run.get("terminal_error"):
        result["error"] = run["terminal_error"]
    if run["checkpoint_status"] == "completed":
        result.update(_verified_delivery(root, run, checkpoint=output))
        result["accepted_word_count"] = result["word_count"]
    else:
        result["accepted_word_count"] = _accepted_word_count(root, run)
        result.update(_live_orchestration(root, run))
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    print(json.dumps(inspect_book(parser.parse_args().root), ensure_ascii=False))
