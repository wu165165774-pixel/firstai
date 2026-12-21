"""Diagnose a stopped automatic chapter in a disposable copy. Never submit or accept a run."""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from scripts.r8_blueprint_evidence import (
    _is_deepseek_model, _load_sealed_edition_evidence, validate_isolated_workspace,
)


def failed_chapter(run: dict) -> int:
    accepted = [item["chapter_number"] for item in run["accepted_chapters"]]
    n = len(accepted) + 1
    records = [item for item in run["chapter_runs"] if item["chapter_number"] >= n]
    if (run["checkpoint_status"] != "terminal_blocked"
            or run["terminal_error"] != f"chapter_attempt_limit_reached: chapter={n}"
            or accepted != list(range(1, n)) or run["workflow"]["max_chapter_attempts"] != 3
            or len(records) != 3 or len({r["workflow_run_id"] for r in records}) != 3
            or any(r["chapter_number"] != n or r["workflow_attempt"] != i
                   or r["quality_gate_passed"] is not False for i, r in enumerate(records, 1))):
        raise ValueError("Expected a stopped three-attempt chapter after an accepted prefix.")
    return n


def diagnostic_request(request: dict, run: dict, n: int, model: str) -> dict:
    """Preserve automatic length/review rules without carrying an orchestration or its credentials."""
    meta = request["metadata"]
    allowed = {"fixture_profile", "r8_evidence", "source_blueprint", "workflow_model", "workflow_provider",
               "orchestration_id", "orchestration_sequence_no", "orchestration_revision", "max_chapter_attempts",
               "critic_routing", "critic_routing_selected", "production_authorization"}
    if (not _is_deepseek_model(model) or request["model"] != model or run["workflow"]["effective_model"] != model
            or meta.get("workflow_model") != model or meta.get("workflow_provider") != "deepseek"
            or meta.get("max_chapter_attempts") != 3 or n != failed_chapter(run)
            or not request.get("chapter_plan_id") or not request.get("chapter_plan_revision")
            or request["provider"] != "deepseek" or run["workflow"]["provider"] != "deepseek"
            or request["critic_mode"] != "deterministic" or request["critic_provider"] or request["critic_model"]
            or request["use_memory"] is not False or request["auto_rewrite"] is not True
            or request["require_all_issues_resolved"] is not True or not 80 <= request["minimum_overall_score"] <= 100
            or not 70 <= request["minimum_dimension_score"] <= 100 or request["max_revision_rounds"] != 2
            or request["scene_retry_attempts"] != 1 or request["review_retry_attempts"] != 1
            or request["novel_id"] != run["novel_id"] or request["user_id"] != run["user_id"]
            or meta["orchestration_id"] != run["orchestration_id"] or meta["orchestration_sequence_no"] != n
            or meta["production_authorization"]["production_mode"] != "authorized_auto" or set(meta) - allowed):
        raise ValueError("Unsupported diagnostic source or quality policy.")
    # Keep only the length policy. No old authorization, checkpoint or orchestration ID.
    return {**request, "metadata": {"production_authorization": {"production_mode": "authorized_auto"}}}


def _copy_db(path: Path, dest: Path) -> str:
    if path.resolve() != path or not path.is_file() or dest.exists() or dest.is_symlink():
        raise ValueError("Expected a real source and an unused snapshot path.")
    with (closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as source,
          closing(sqlite3.connect(dest)) as copy):
        source.backup(copy)
        if copy.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise ValueError("Unhealthy input database.")
    with dest.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def _snapshot(root: Path, tmp: Path, expected: str) -> tuple[dict, dict]:
    validate_isolated_workspace(root, Path("/app/data"))
    if root.name != "r8_book" or root.parent.parent != Path("/app/data"):
        raise ValueError("Expected a single isolated book.")
    if any(p.is_symlink() for p in root.iterdir()):
        raise ValueError("Linked diagnostic inputs are forbidden.")
    edition = root / "edition.json"
    if hashlib.sha256(edition.read_bytes()).hexdigest() != expected:
        raise ValueError("Different Edition checkpoint.")
    run = _load_sealed_edition_evidence(edition)
    failed_chapter(run)
    bound = run["run_binding"]
    paths = bound["storage_paths"]
    if (any(bound[key] != run[key] for key in ("novel_id", "user_id", "workflow"))
            or paths["FAISS_INDEX_DIR"] != str(root / "vector_db")
            or run["workflow"]["production_mode"] != "authorized_auto"):
        raise ValueError("Different workflow or source binding.")
    snapshots = {}
    for key, name in (
        ("NOVELFORGE_NOVEL_DB_PATH", "novels.db"), ("NOVELFORGE_WORKFLOW_DB_PATH", "workflow_runs.db"),
        ("NOVELFORGE_TEMPORAL_GRAPH_DB_PATH", "temporal_graph.db"), ("MEMORY_DB_PATH", "memory.db"),
        ("EXTERNAL_KNOWLEDGE_DB_PATH", "external_knowledge.db"),
        ("NOVELFORGE_BLUEPRINT_DB_PATH", Path(paths["NOVELFORGE_BLUEPRINT_DB_PATH"]).name),
    ):
        path = root / name
        if (paths[key] != str(path) or not path.is_file()
                or (key == "NOVELFORGE_BLUEPRINT_DB_PATH" and not re.fullmatch(r"blueprint_runs_\d{8}T\d{6}\.db", name))):
            raise ValueError("Unexpected isolated storage binding.")
        snapshots[name] = _copy_db(path, tmp / name)
        os.environ[key] = str(tmp / name)
    os.environ.update(FAISS_INDEX_DIR=str(tmp / "vectors"), DEEPSEEK_ONLY="true", QWEN_CHAT_ENABLED="false")

    # No application imports until every store points at a disposable copy.
    from scripts.r8_autobook import digest, sealed
    from scripts.r8_autobook_status import _accepted_word_count

    plan = sealed(root / "blueprint.json")
    scope = sealed(root / "authorization.json")
    binding = run["blueprint_source"]
    if (scope["workspace"] != str(root) or digest(scope) != plan["autobook_contract_sha256"]
            or plan["run_id"] != binding["accepted_run_id"] or plan["novel_id"] != run["novel_id"]
            or binding["evidence_path"] != str(root / "blueprint.json")
            or bound["blueprint_run_id"] != plan["run_id"]
            or bound["blueprint_evidence_sha256"] != binding["evidence_sha256"]
            or binding["evidence_sha256"] != digest((root / "blueprint.json").read_bytes())
            or digest(edition.read_bytes()) != expected):
        raise ValueError("Different source book.")
    return run, {"edition_sha256": expected, "blueprint_sha256": binding["evidence_sha256"],
                 "snapshots": snapshots,
                 "accepted_characters": _accepted_word_count(root, run)}


def _history(db_path: Path, run: dict, n: int) -> tuple[dict, dict, list]:
    history = []
    with closing(sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        for record in run["chapter_runs"]:
            if record["chapter_number"] != n:
                continue
            row = db.execute("SELECT * FROM workflow_runs WHERE run_id=?", (record["workflow_run_id"],)).fetchone()
            if (not row or row["novel_id"] != run["novel_id"] or row["user_id"] != run["user_id"]
                    or row["root_run_id"] != record["root_run_id"] or row["quality_gate_passed"] != 0
                    or row["parent_run_id"] != (history[-1]["run_id"] if history else None)
                    or row["workflow_type"] != "chapter_production"
                    or row["execution_status"] != record["execution_status"]
                    or len(row["latest_content"]) != record["latest_content_length"]
                    or row["workflow_status"] != record["workflow_status"]):
                raise ValueError("Changed failed workflow binding.")
            result = json.loads(row["result_json"])
            stored = json.loads(row["request_json"])
            if (result["quality_gate_passed"] is not False or result["final_content"] != row["latest_content"]
                    or result["status"] != row["workflow_status"] or result["metadata"]["chapter_number"] != n
                    or result["metadata"]["chapter_plan_id"] != stored["chapter_plan_id"]
                    or result["metadata"]["chapter_plan_revision"] != stored["chapter_plan_revision"]
                    or stored["model"] != run["workflow"]["effective_model"] or stored["provider"] != "deepseek"
                    or stored["metadata"]["orchestration_id"] != run["orchestration_id"]
                    or stored["metadata"]["orchestration_sequence_no"] != n
                    or stored["metadata"]["source_blueprint"] != run["blueprint_source"]["evidence_path"]):
                raise ValueError("Changed failed result.")
            if not history:
                if row["parent_run_id"] or row["root_run_id"] != row["run_id"]:
                    raise ValueError("Expected an original draft request.")
                request, meta = stored, result["metadata"]
            elif (row["root_run_id"] != history[0]["run_id"]
                  or stored["chapter_plan_id"] != request["chapter_plan_id"]
                  or stored["chapter_plan_revision"] != request["chapter_plan_revision"]):
                raise ValueError("Changed retry lineage.")
            history.append({"run_id": row["run_id"], "attempt": record["workflow_attempt"],
                            "reviews": [{"overall": item["scores"]["overall"], "approved": item["approved"],
                                         "issues": [issue["category"] for issue in item["issues"]]}
                                        for item in result["review_history"]],
                            "characters": len("".join(row["latest_content"].split())),
                            "reasons": result["quality_gate_reasons"], "usage": result["usage"]})
    return request, meta, history


class _ReplayAgents:
    """Trace actual workflow inputs without copying old content or credentials into logs."""

    def __init__(self, manager, model: str):
        self.manager = manager
        self.model = model
        self.calls = []

    async def execute(self, agent_name, context):
        if (context.provider != "deepseek" or context.model != self.model or context.use_memory
                or context.external_knowledge_base_ids):
            raise ValueError("Unexpected provider or retrieval during replay.")
        self.calls.append({
            "stage": context.metadata["workflow_stage"], "agent": agent_name,
            "instruction_sha256": hashlib.sha256(context.instruction.encode()).hexdigest(),
            "messages": [{"source": m.metadata.get("source"), "characters": len(m.content),
                          "sha256": hashlib.sha256(m.content.encode()).hexdigest()} for m in context.messages],
        })
        return await self.manager.execute(agent_name=agent_name, context=context)


def _grounding_binding(current: dict, original: dict, n: int) -> dict:
    keys = ("chapter_number", "chapter_plan_id", "chapter_plan_revision", "scene_plan_source_digest",
            "story_state_source_digest", "story_state_through_chapter", "accepted_manuscript_revisions",
            "accepted_manuscript_chapter_ids", "source_project_revision", "source_story_bible_revision",
            "story_arc_id", "story_arc_revision", "novel_plan_revision")
    if "accepted_dependency_sources" in original or "accepted_dependency_sources" in current:
        keys += ("accepted_dependency_sources",)
    if (current.get("chapter_number") != n or current.get("story_state_through_chapter") != n - 1
            or any(k not in original or k not in current or current[k] != original[k] for k in keys)):
        raise ValueError("Source planning, manuscript or Story State has changed.")
    return {k: original[k] for k in keys}


def diagnose(root: Path, tmp: Path, expected: str, generate: str | None) -> dict:
    run, report = _snapshot(root, tmp, expected)
    n = failed_chapter(run)
    raw, original, history = _history(tmp / "workflow_runs.db", run, n)
    model = os.environ["DEEPSEEK_MODEL"]
    request = diagnostic_request(raw, run, n, model)
    from app.workflows.grounding import ChapterWorkflowGroundingService
    from app.workflows.continuity_sources import record_limitations
    from app.workflows.schemas import ChapterWorkflowRequest
    from app.release_engineering.drill_source import backend_fingerprints
    from scripts.r8_autobook import digest

    service = ChapterWorkflowGroundingService()
    req = ChapterWorkflowRequest.model_validate(request)
    grounding = service.resolve(req)
    binding = _grounding_binding(grounding.metadata, original, n)
    report.update(diagnostic_only=True, release_eligible=False, model=model, chapter=n, attempts=history,
                  request_sha256=digest(raw), binding=binding,
                  scene_count=len(grounding.scene_beats), schedule_context=bool(grounding.schedule_context),
                  target_word_count=grounding.target_word_count,
                  record_limitations=record_limitations(grounding.continuity_sources),
                  protect_record_legibility=grounding.protect_record_legibility,
                  context_sha256=digest([grounding.message, grounding.segment_messages, grounding.scene_beats]),
                  generated=False)
    report.update(backend_fingerprints(Path(__file__).resolve().parents[1]))
    report["preflight_sha256"] = digest(report)
    if generate is not None:
        if generate != report["preflight_sha256"]:
            raise ValueError("Diagnostic inputs have changed since preflight.")
        from app.agents.bootstrap import agent_manager
        from app.workflows.chapter_workflow import ChapterWorkflow

        agents = _ReplayAgents(agent_manager, model)

        async def once():
            workflow = ChapterWorkflow(agents, grounding_service=service)
            return await asyncio.wait_for(workflow.run(req), timeout=1800)

        result = asyncio.run(once())
        report.update(generated=True, quality_gate_passed=result.quality_gate_passed,
                      status=result.status, usage=result.usage.model_dump(mode="json"), calls=agents.calls,
                      characters=len("".join(result.final_content.split())),
                      reasons=result.quality_gate_reasons, content=result.final_content,
                      reviews=[review.model_dump(mode="json") for review in result.review_history],
                      steps=[{"stage": step.stage, "model": step.model, "provider": step.provider,
                              "success": step.success} for step in result.workflow_steps])
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--edition-sha256", required=True)
    parser.add_argument("--generate-once", metavar="PREFLIGHT_SHA256")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="chapter-replay-") as directory:
        data = diagnose(args.root, Path(directory), args.edition_sha256, args.generate_once)
        print(json.dumps(data, ensure_ascii=False))
