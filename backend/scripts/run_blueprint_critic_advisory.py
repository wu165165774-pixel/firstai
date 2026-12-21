"""One bounded, evidence-producing DeepSeek advisory over read-only source DBs."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from app.blueprints.critic_advisory import (
    BlueprintCoverageCriticService,
    BlueprintCriticAdvisoryError,
    BlueprintCriticAdvisoryRequest,
)
from app.blueprints.service import BlueprintRunService
from app.blueprints.storage import BlueprintRunStorage
from app.config.settings import settings
from app.novels.service import NovelProjectService
from app.novels.storage import NovelProjectStorage


@dataclass(frozen=True)
class ReviewOptions:
    novel_db: Path
    blueprint_db: Path
    evidence_dir: Path
    novel_id: str
    run_id: str
    user_id: str
    expected_novel_sha256: str
    expected_blueprint_sha256: str
    expected_run_revision: int
    expected_candidate_revision: int
    expected_compilation_revision: int | None = None
    scope: Literal["foundation", "full_book"] = "full_book"


class ReviewInputError(ValueError):
    """Safe, locally defined preflight or frozen-source validation failure."""


def _assert_no_sidecars(paths: dict[str, Path]) -> None:
    for path in paths.values():
        if any(Path(str(path) + suffix).exists() for suffix in ("-wal", "-shm", "-journal")):
            raise ReviewInputError("Use an offline database copy without SQLite sidecars; do not delete them.")


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _write_new(directory: Path, name: str, value: Any) -> None:
    with (directory / name).open("x", encoding="utf-8", newline="\n") as handle:
        json.dump(value, handle, ensure_ascii=False, sort_keys=True, indent=2)
        handle.write("\n")


class _ReadOnlyStorage:
    def __init__(self, db_path: Path) -> None:
        # Intentionally skip normal Storage constructors and their schema writes.
        self.db_path = str(db_path.resolve())

    @contextmanager
    def _connect(self):
        connection = sqlite3.connect(Path(self.db_path).as_uri() + "?mode=ro", uri=True)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only=ON")
        try:
            yield connection
        finally:
            connection.close()


class ReadOnlyBlueprintStorage(_ReadOnlyStorage, BlueprintRunStorage):
    pass


class ReadOnlyNovelStorage(_ReadOnlyStorage, NovelProjectStorage):
    pass


class _Recorder:
    def __init__(self, directory: Path, manager: Any, source_hashes: dict[str, str]) -> None:
        self.directory = directory
        self.manager = manager
        self.source_hashes = source_hashes
        self.attempts = 0
        self.response_received = False

    async def execute(self, name, context):
        if self.attempts:
            raise RuntimeError("The one-call advisory budget has been exhausted.")
        _write_new(self.directory, "input.json", {
            "agent": name,
            "context": context.model_dump(mode="json"),
            "context_sha256": hashlib.sha256(context.instruction.encode("utf-8")).hexdigest(),
            "source_database_hashes": self.source_hashes,
        })
        manager = self.manager
        if manager is None:
            from app.agents.bootstrap import agent_manager

            manager = agent_manager
        self.attempts += 1
        result = await manager.execute(name, context)
        self.response_received = True
        _write_new(self.directory, "raw_response.json", {
            "content": result.content,
            "content_sha256": hashlib.sha256(result.content.encode("utf-8")).hexdigest(),
            "provider": result.provider,
            "model": result.model,
            "success": result.success,
            "finish_reason": result.finish_reason,
            "usage": result.usage.model_dump(mode="json") if result.usage else None,
            "latency_ms": result.latency_ms,
        })
        return result


async def run_review(options: ReviewOptions, *, agent_manager: Any = None) -> dict[str, Any]:
    """Read frozen sources only; never accept, repair, retry, migrate or initialize a DB."""
    directory = options.evidence_dir.resolve()
    # An existing directory, even empty, belongs to another attempt. Never reuse it.
    directory.mkdir(parents=True, exist_ok=False)
    paths = {
        "novel": options.novel_db.resolve(),
        "blueprint": options.blueprint_db.resolve(),
    }
    before: dict[str, str] = {}
    recorder = _Recorder(directory, agent_manager, before)
    try:
        if not settings.deepseek_only or settings.qwen_chat_enabled:
            raise ReviewInputError("DeepSeek-only text policy is required.")
        if options.scope not in {"foundation", "full_book"}:
            raise ReviewInputError("Unknown advisory scope.")
        if options.expected_run_revision < 1 or options.expected_candidate_revision < 1:
            raise ReviewInputError("Positive frozen source revisions are required.")
        if options.scope == "full_book" and (
            options.expected_compilation_revision is None
            or options.expected_compilation_revision < 1
        ):
            raise ReviewInputError("Full-book review requires a positive frozen compilation revision.")
        if paths["novel"] == paths["blueprint"]:
            raise ReviewInputError("Novel and Blueprint sources must be distinct databases.")
        for path in paths.values():
            if not path.is_file():
                raise ReviewInputError("An explicit source database does not exist.")
        _assert_no_sidecars(paths)
        before.update({key: file_sha256(path) for key, path in paths.items()})
        expected = {
            "novel": options.expected_novel_sha256.lower(),
            "blueprint": options.expected_blueprint_sha256.lower(),
        }
        if before != expected:
            raise ReviewInputError("Frozen database SHA-256 does not match the explicit expected inputs.")
        service = BlueprintRunService(
            storage=ReadOnlyBlueprintStorage(paths["blueprint"]),
            novel_service=NovelProjectService(ReadOnlyNovelStorage(paths["novel"])),
            story_bible_service=object(),
            planner_service=object(),
            blueprint_coverage_critic=BlueprintCoverageCriticService(recorder),
        )
        run = service.get(options.novel_id, options.run_id, options.user_id)
        service._assert_fresh(run)
        if (
            run.revision != options.expected_run_revision
            or run.candidate_revision != options.expected_candidate_revision
            or run.status != "ready"
            or run.authoritative_persisted
            or run.full_book_acceptance_complete
            or run.accepted_story_arc_count
            or run.accepted_chapter_plan_count
        ):
            raise ReviewInputError("Frozen candidate revisions or unaccepted candidate boundary changed.")
        snapshot = service._critic_planning_snapshot(run) if options.scope == "full_book" else None
        if snapshot is not None and snapshot["compilation_revision"] != options.expected_compilation_revision:
            raise ReviewInputError("Frozen compilation revision changed.")
        _write_new(directory, "preflight.json", {
            "novel_id": run.novel_id,
            "run_id": run.run_id,
            "run_revision": run.revision,
            "candidate_revision": run.candidate_revision,
            "scope": options.scope,
            "compilation_revision": snapshot["compilation_revision"] if snapshot else None,
            "arc_count": len(snapshot["arcs"]) if snapshot else 0,
            "chapter_count": len(snapshot["chapters"]) if snapshot else 0,
            "source_database_hashes": before,
            "sqlite_mode": "ro",
            "sqlite_query_only": True,
            "automatic_retry": False,
            "max_model_calls": 1,
            "candidate_only": True,
        })
        report = await service.coverage_critic_advisory(
            options.novel_id, options.run_id,
            BlueprintCriticAdvisoryRequest(user_id=options.user_id, scope=options.scope),
        )
        _assert_no_sidecars(paths)
        after = {key: file_sha256(path) for key, path in paths.items()}
        if before != after:
            raise ReviewInputError("Source database bytes changed during review; report cannot be trusted.")
        _write_new(directory, "report.json", report.model_dump(mode="json"))
        result = {
            "result": "completed",
            "scope": report.review_scope,
            "decision": report.decision,
            "finding_count": len(report.findings),
            "reviewed_arc_count": report.reviewed_arc_count,
            "reviewed_chapter_count": report.reviewed_chapter_count,
            "citation_contract_version": report.citation_contract_version,
            "citations_verified": report.citations_verified,
            "semantic_correctness_verified": report.semantic_correctness_verified,
            "provider": report.provider,
            "model": report.model,
            "model_call_attempts": recorder.attempts,
            "source_database_hashes_before": before,
            "source_database_hashes_after": after,
            "advisory_only": True,
            "acceptance_performed": False,
            "production_written": False,
            "persisted": False,
        }
        _write_new(directory, "result.json", result)
        return result
    except Exception as exc:
        after = {key: file_sha256(path) for key, path in paths.items() if path.is_file()}
        # Provider exception messages can contain credentials; never copy them into evidence/stdout.
        failure = {
            "result": "failed",
            "error_type": type(exc).__name__,
            "validation_reason": str(exc) if isinstance(exc, (BlueprintCriticAdvisoryError, ReviewInputError)) else None,
            "model_call_attempts": recorder.attempts,
            "response_received": recorder.response_received,
            "source_database_hashes_before": before,
            "source_database_hashes_after": after,
            "source_databases_unchanged": before == after if before else None,
            "automatic_retry": False,
            "acceptance_performed": False,
            "production_written": False,
        }
        _write_new(directory, "failure.json", failure)
        return failure


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("novel-db", "blueprint-db", "evidence-dir"):
        parser.add_argument("--" + flag, type=Path, required=True)
    for flag in ("novel-id", "run-id", "user-id", "expected-novel-sha256", "expected-blueprint-sha256"):
        parser.add_argument("--" + flag, required=True)
    for flag in ("expected-run-revision", "expected-candidate-revision"):
        parser.add_argument("--" + flag, type=int, required=True)
    parser.add_argument("--expected-compilation-revision", type=int)
    parser.add_argument("--scope", choices=("foundation", "full_book"), default="full_book")
    args = parser.parse_args()
    try:
        result = asyncio.run(run_review(ReviewOptions(**vars(args))))
    except Exception as exc:
        result = {"result": "rejected_before_run", "error_type": type(exc).__name__}
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0 if result["result"] == "completed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
