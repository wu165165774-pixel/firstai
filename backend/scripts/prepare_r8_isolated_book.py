"""Create an empty R8 workspace; never copy accepted content or reopen a root."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

from scripts.r8_blueprint_evidence import load_blueprint_evidence, validate_isolated_workspace
from scripts.r8_fixed_brief_policy import BOOK_PROFILES


def bind_existing_isolated_root(
    root: Path, *, data_root: Path, blueprint_evidence: Path,
    isolated_root_confirmed: bool = False,
) -> dict:
    """Declare an existing isolated root, never claim it was prepared empty.

    This only binds the workspace to complete acceptance evidence.  The
    Edition runner must still validate real domain revisions and authority.
    No application imports, storage initialization or database writes occur.
    """
    if not isolated_root_confirmed:
        raise ValueError("Explicit existing isolated root confirmation is required.")
    if not all(path.is_absolute() for path in (root, data_root, blueprint_evidence)):
        raise ValueError("Use absolute data, workspace and evidence paths.")
    validate_isolated_workspace(root, data_root)
    manifest_path = root / "preparation.json"
    if manifest_path.exists() or manifest_path.is_symlink():
        raise FileExistsError("Refusing to replace existing workspace preparation.")
    if blueprint_evidence.resolve() != blueprint_evidence:
        raise ValueError("Blueprint evidence must not use symbolic links.")
    value = json.loads(blueprint_evidence.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("Blueprint evidence must be an object.")
    bindings = {
        "R8_ISOLATED_DATA_ROOT": str(root),
        "R8_BRIEF_TO_EDITION_BLUEPRINT_EVIDENCE": str(blueprint_evidence),
        "R8_BRIEF_TO_EDITION_BLUEPRINT_EVIDENCE_SHA256": hashlib.sha256(
            blueprint_evidence.read_bytes()
        ).hexdigest(),
        "R8_BRIEF_TO_EDITION_NOVEL_ID": value.get("novel_id", ""),
        "R8_BRIEF_TO_EDITION_USER_ID": value.get("user_id", ""),
        "R8_BRIEF_TO_EDITION_BLUEPRINT_RUN_ID": value.get("run_id", ""),
        "R8_BRIEF_TO_EDITION_PROVIDER": "deepseek",
        "DEEPSEEK_ONLY": "true", "QWEN_CHAT_ENABLED": "false",
        "R8_BRIEF_TO_EDITION_EVIDENCE_OUTPUT": str(manifest_path),
        "NOVELFORGE_NOVEL_DB_PATH": str(root / "novels.db"),
        "NOVELFORGE_BLUEPRINT_DB_PATH": str(root / str(value.get("blueprint_db_name", ""))),
        "NOVELFORGE_WORKFLOW_DB_PATH": str(root / "workflow_runs.db"),
        "NOVELFORGE_TEMPORAL_GRAPH_DB_PATH": str(root / "temporal_graph.db"),
        "MEMORY_DB_PATH": str(root / "memory.db"),
        "EXTERNAL_KNOWLEDGE_DB_PATH": str(root / "external_knowledge.db"),
        "FAISS_INDEX_DIR": str(root / "vector_db"),
    }
    for name, path in bindings.items():
        if name.endswith("DB_PATH") or name == "FAISS_INDEX_DIR":
            candidate = Path(path)
            if candidate.resolve() != candidate or not candidate.is_relative_to(root):
                raise ValueError("Runtime paths must stay inside the workspace without links.")
    source = load_blueprint_evidence(bindings)
    result = {
        "schema_version": 1, "status": "bound_existing_isolated",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "data_root": str(root), "profile": value["profile"],
        "novel_id": value["novel_id"], "run_id": value["run_id"],
        "user_id": value["user_id"],
        "blueprint_evidence_sha256": source["sha256"],
        "blueprint_db_name": value["blueprint_db_name"],
        "isolated_root_confirmed": True,
        "requires_runtime_domain_validation": True,
        "database_writes": False, "text_model_calls": 0,
    }
    with manifest_path.open("x", encoding="utf-8") as handle:
        json.dump(result, handle, ensure_ascii=False, indent=2)
    return result


def parse_author_brief(raw: bytes):
    from app.novels.schemas import BookBriefUpdate

    fields = json.loads(raw.decode("utf-8-sig"))
    if not isinstance(fields, dict) or fields.get("expected_project_revision", 1) != 1:
        raise ValueError("Provide a new Book Brief object.")
    brief = BookBriefUpdate.model_validate({**fields, "expected_project_revision": 1})
    if not (brief.premise or "").strip() or not brief.target_word_count:
        raise ValueError("An outline-ready premise and target_word_count are required.")
    return brief


def prepare_isolated_root(root: Path, *, profile: str, author_brief: bytes | None = None) -> dict:
    if profile not in BOOK_PROFILES:
        raise ValueError("unsupported fixed Book Brief profile")
    if (profile == "custom") != (author_brief is not None):
        raise ValueError("Only the custom profile requires an author Brief.")
    custom = parse_author_brief(author_brief) if author_brief is not None else None
    if not root.is_absolute() or not re.fullmatch(r"r8_[a-z0-9_]+", root.name):
        raise ValueError("use an absolute path with a dedicated r8_ directory name")
    if root.parent.resolve() != root.parent or not root.parent.is_dir():
        raise ValueError("isolated root parent must exist and contain no symbolic links")
    # mkdir is exclusive, including for an existing empty root or a dangling link.
    root.mkdir(exist_ok=False)
    bindings = {
        "NOVELFORGE_NOVEL_DB_PATH": str(root / "novels.db"),
        "NOVELFORGE_WORKFLOW_DB_PATH": str(root / "workflow_runs.db"),
        "NOVELFORGE_BLUEPRINT_DB_PATH": str(root / "preparation_candidates.db"),
        "NOVELFORGE_TEMPORAL_GRAPH_DB_PATH": str(root / "temporal_graph.db"),
        "MEMORY_DB_PATH": str(root / "memory.db"),
        "EXTERNAL_KNOWLEDGE_DB_PATH": str(root / "external_knowledge.db"),
        "FAISS_INDEX_DIR": str(root / "vector_db"),
        "DEEPSEEK_ONLY": "true",
        "QWEN_CHAT_ENABLED": "false",
    }
    # Bind paths before importing services with module-level storage instances.
    os.environ.update(bindings)
    from app.backup.service import BackupService
    from app.benchmarks.book_briefs import build_fixed_book_brief
    from app.knowledge.storage import SQLiteExternalKnowledgeStorage
    from app.manuscripts.storage import ManuscriptStorage
    from app.memory.storage.sqlite import SQLiteMemoryStorage
    from app.novels.storage import NovelProjectStorage
    from app.orchestrator.storage import NovelOrchestrationStorage
    from app.schema_migrations.service import SchemaMigrationService
    from app.temporal_graph.storage import TemporalGraphStorage
    from app.workflows.async_queue import WorkflowAsyncQueue
    import faiss

    NovelProjectStorage(bindings["NOVELFORGE_NOVEL_DB_PATH"])
    ManuscriptStorage(bindings["NOVELFORGE_NOVEL_DB_PATH"])
    WorkflowAsyncQueue(bindings["NOVELFORGE_WORKFLOW_DB_PATH"])
    NovelOrchestrationStorage(bindings["NOVELFORGE_WORKFLOW_DB_PATH"])
    SQLiteMemoryStorage(bindings["MEMORY_DB_PATH"])
    SQLiteExternalKnowledgeStorage(bindings["EXTERNAL_KNOWLEDGE_DB_PATH"])
    TemporalGraphStorage(bindings["NOVELFORGE_TEMPORAL_GRAPH_DB_PATH"])
    dimension = int(os.getenv("OLLAMA_EMBEDDING_DIMENSION", "1024"))
    if dimension < 1:
        raise ValueError("embedding dimension must be positive")
    vector_root = root / "vector_db"
    vector_root.mkdir(exist_ok=True)
    for name in ("memory", "external_knowledge"):
        index = faiss.IndexIDMap2(faiss.IndexFlatIP(dimension))
        faiss.write_index(index, str(vector_root / f"{name}.index"))
        (vector_root / f"{name}_ids.json").write_text("{}", encoding="utf-8")
    backup = BackupService().create(
        data_root=root,
        output_root=root / "preparation_backups",
        backup_id="empty-baseline",
        offline_confirmed=True,
    )
    migrations = SchemaMigrationService()
    migration = migrations.upgrade(
        data_root=root, backup_dir=backup.backup_dir, offline_confirmed=True,
    )
    fixture = None if custom else build_fixed_book_brief(profile)
    result = {
        "schema_version": 1,
        "status": "prepared_empty",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "data_root": str(root),
        "profile": profile,
        **({
            "author_brief_sha256": hashlib.sha256(author_brief).hexdigest(),
            "frozen_author_brief": custom.model_dump(mode="json", exclude_unset=True),
        } if custom else {
            "fixture_digest": fixture.fixture_digest,
            "frozen_fixture_brief": fixture.brief.model_dump(mode="json"),
        }),
        "model_policy": "deepseek_only",
        "embedding_dimension": dimension,
        "migration": migration.model_dump(mode="json"),
        "schema_verification": migrations.verify(data_root=root).model_dump(mode="json"),
        "copied_accepted_content": False,
        "text_model_calls": 0,
    }
    with (root / "preparation.json").open("x", encoding="utf-8") as handle:
        json.dump(result, handle, ensure_ascii=False, indent=2)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--profile", choices=sorted(BOOK_PROFILES))
    parser.add_argument("--brief-file", type=Path)
    parser.add_argument("--bind-existing-blueprint", type=Path)
    parser.add_argument("--data-parent", type=Path)
    parser.add_argument("--confirm-existing-isolated-root", action="store_true")
    args = parser.parse_args()
    if args.bind_existing_blueprint is not None:
        if args.data_parent is None or args.profile is not None or args.brief_file is not None:
            parser.error("Existing binding requires --data-parent and no --profile.")
        result = bind_existing_isolated_root(
            args.root, data_root=args.data_parent,
            blueprint_evidence=args.bind_existing_blueprint,
            isolated_root_confirmed=args.confirm_existing_isolated_root,
        )
        print(json.dumps(result, ensure_ascii=False))
        return
    if args.profile is None or args.data_parent is not None or args.confirm_existing_isolated_root:
        parser.error("Empty preparation requires --profile and no existing-root options.")
    result = prepare_isolated_root(
        args.root, profile=args.profile,
        author_brief=args.brief_file.read_bytes() if args.brief_file else None,
    )
    print(json.dumps({
        "status": result["status"], "profile": result["profile"],
        "data_root": result["data_root"],
        "schema_ready": result["schema_verification"]["ready"],
        "text_model_calls": 0,
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
