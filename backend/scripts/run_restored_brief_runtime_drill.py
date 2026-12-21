"""Start a new isolated v9 restore; verify Brief HTTP reads and frozen Blueprint compatibility."""
from __future__ import annotations

import argparse
import json
import os
import socket
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import ProxyHandler, Request, build_opener

from scripts.r8_isolated_recovery_drill import save, sha256, table_snapshot


def runtime_environment(root: Path) -> dict[str, str]:
    env = dict(os.environ)
    paths = {
        "NOVELFORGE_NOVEL_DB_PATH": "novels.db",
        "NOVELFORGE_WORKFLOW_DB_PATH": "workflow_runs.db",
        "NOVELFORGE_BLUEPRINT_DB_PATH": "blueprint_runs.db",
        "NOVELFORGE_TEMPORAL_GRAPH_DB_PATH": "temporal_graph.db",
        "MEMORY_DB_PATH": "memory.db", "EXTERNAL_KNOWLEDGE_DB_PATH": "external_knowledge.db",
        "FAISS_INDEX_DIR": "vector_db",
    }
    env.update({key: str(root / name) for key, name in paths.items()})
    env.update({
        "DEEPSEEK_ONLY": "true", "QWEN_CHAT_ENABLED": "false",
        "DEEPSEEK_API_KEY": "offline-runtime-drill-placeholder",
        "OPENAI_API_KEY": "", "CLAUDE_API_KEY": "", "DASHSCOPE_API_KEY": "",
        "AUTH_ENABLED": "false", "AUTH_TOKENS_JSON": "{}", "DEBUG": "false",
        "NOVELFORGE_BIND_HOST": "127.0.0.1", "ALLOW_INSECURE_NETWORK_EXPOSURE": "false",
        "NOVELFORGE_WORKFLOW_EXECUTION_MODE": "external",
        "PLUGIN_ENABLED_JSON": "[]", "PLUGIN_EXECUTION_ENABLED": "false",
    })
    return env


def http_checks(base: str, root: Path) -> dict:
    # Never forward credentials or proxy local HTTP via inherited proxy configuration.
    opener = build_opener(ProxyHandler({}))

    def get(path):
        with opener.open(Request(base + path), timeout=8) as response:
            return json.load(response)

    health = get("/health")
    catalog = get("/providers?probe=false")["data"]["catalog"]
    from app.llm.policy import require_deepseek_text_model
    from app.novels.briefs import brief_content_hash
    from app.novels.schemas import BookBrief
    for item in catalog:
        if item["configured"]:
            # The OpenAI-compatible transport is permitted when its model is DeepSeek.
            require_deepseek_text_model(item["name"], item["default_model"])
    with closing(sqlite3.connect(root.joinpath("novels.db").as_uri() + "?mode=ro", uri=True)) as conn:
        projects = conn.execute("SELECT novel_id, revision FROM novel_projects ORDER BY novel_id").fetchall()
    if not projects:
        raise RuntimeError("An empty restore cannot verify real Brief history.")
    checked = []
    for novel_id, project_revision in projects:
        route = f"/novels/{novel_id}/book-brief"
        current = get(route)["data"]
        source = get(f"{route}/sources/{project_revision}")["data"]
        history = get(f"{route}/revisions?limit=1&offset=0")["data"]
        frozen = get(f"{route}/revisions/{source['brief_revision']}")["data"]
        if (current["project_revision"] != project_revision or not history
                or source["novel_id"] != novel_id or frozen["novel_id"] != novel_id
                or frozen["snapshot"]["novel_id"] != novel_id or history[0]["novel_id"] != novel_id
                or history[0]["revision"] != source["brief_revision"]
                or frozen["content_hash"] != source["content_hash"]
                or brief_content_hash(BookBrief.model_validate(current)) != source["content_hash"]
                or brief_content_hash(BookBrief.model_validate(frozen["snapshot"])) != source["content_hash"]
                or source["project_revision"] != project_revision
                or frozen["revision"] != source["brief_revision"]):
            raise RuntimeError("Brief HTTP source/history mismatch.")
        checked.append({"novel_id": novel_id, "project_revision": project_revision,
                        "brief_revision": source["brief_revision"], "content_hash": source["content_hash"]})
    blueprint_checks = []
    with closing(sqlite3.connect(root.joinpath("blueprint_runs.db").as_uri() + "?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        runs = conn.execute("SELECT * FROM blueprint_runs ORDER BY run_id").fetchall()
    for row in runs:
        path = f"/novels/{row['novel_id']}/blueprints/runs/{row['run_id']}?{urlencode({'user_id': row['user_id']})}"
        restored = get(path)["data"]
        expected_brief = json.loads(row["book_brief_json"])
        if restored["book_brief"] != expected_brief:
            raise RuntimeError("Restored frozen Blueprint Brief changed its serialized shape or values.")
        for key in ("revision", "candidate_revision", "accepted_story_bible_revision",
                    "accepted_novel_plan_revision", "accepted_at"):
            if restored[key] != row[key]:
                raise RuntimeError("Restored Blueprint checkpoint changed.")
        if restored["full_book_compilation_revision"] != int(row["full_book_compilation_revision"] or 0):
            raise RuntimeError("Restored Blueprint compilation revision changed.")
        if restored["source_revisions"] != {
            "project_revision": row["source_project_revision"],
            "story_bible_revision": row["source_story_bible_revision"],
            "novel_plan_revision": row["source_novel_plan_revision"],
        }:
            raise RuntimeError("Restored Blueprint source revisions changed.")
        blueprint_checks.append({"run_id": row["run_id"], "frozen_brief_equal": True,
                                 "revision": row["revision"], "candidate_revision": row["candidate_revision"],
                                 "is_stale": restored["is_stale"],
                                 "compilation_revision": restored["full_book_compilation_revision"]})
    if not blueprint_checks:
        raise RuntimeError("No frozen Blueprint checkpoint exists to verify compatibility.")
    return {"health": health, "brief_checks": checked, "blueprint_checks": blueprint_checks,
            "text_model_calls": 0}


def run_drill(backup_dir: Path, output: Path, *, isolated_backup_confirmed: bool = False) -> dict:
    if not isolated_backup_confirmed:
        raise ValueError("Explicit isolated backup confirmation is required.")
    if not backup_dir.is_absolute() or not output.is_absolute():
        raise ValueError("Use absolute backup/output paths.")
    if backup_dir.is_symlink() or output.is_symlink():
        raise ValueError("Symlink backup/output paths are not allowed.")
    backup_dir, output = backup_dir.resolve(), output.resolve()
    if not backup_dir.is_dir() or output.exists():
        raise ValueError("Use an existing isolated backup and a new output directory.")
    if backup_dir == output or backup_dir in output.parents or output in backup_dir.parents:
        raise ValueError("Backup and output must be separate directory trees.")
    from app.backup.service import BackupService
    from app.schema_migrations.service import SchemaMigrationService

    backup = BackupService()
    backup.verify(backup_dir)
    manifest = backup._load_manifest(backup_dir)
    if not any(entry.relative_path == "blueprint_runs.db" for entry in manifest.files):
        raise ValueError("A frozen Blueprint backup is required for compatibility verification.")
    source_paths = [backup_dir / "manifest.json"] + [backup_dir / "files" / entry.relative_path for entry in manifest.files]
    source_hashes = {str(path.relative_to(backup_dir)): sha256(path) for path in source_paths}
    output.mkdir(parents=True, exist_ok=False)
    process = None
    try:
        save(output / "source_before.json", {"backup_hashes": source_hashes})
        root = output / "runtime-copy"
        backup.restore(backup_dir=backup_dir, target_root=root, execute=True)
        SchemaMigrationService().verify(data_root=root)
        before = {name: table_snapshot(root / name) for name in ("novels.db", "blueprint_runs.db")}
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        base = f"http://127.0.0.1:{port}/api/v1"
        with (output / "isolated_uvicorn.log").open("x", encoding="utf-8") as log:
            process = subprocess.Popen(
                [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port)],
                cwd=str(Path(__file__).resolve().parents[1]), env=runtime_environment(root),
                stdout=log, stderr=log,
            )
            deadline = time.monotonic() + 45
            opener = build_opener(ProxyHandler({}))
            while True:
                if process.poll() is not None:
                    raise RuntimeError("Isolated runtime exited; inspect its local log.")
                try:
                    with opener.open(base + "/health", timeout=2):
                        break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise RuntimeError("Isolated runtime startup timed out.")
                    time.sleep(0.25)
            report = http_checks(base, root)
        process.terminate()
        process.wait(timeout=10)
        for name, snapshot in before.items():
            if table_snapshot(root / name) != snapshot:
                raise RuntimeError("Read-only runtime checks changed authoritative novel or frozen Blueprint rows.")
        if {str(path.relative_to(backup_dir)): sha256(path) for path in source_paths} != source_hashes:
            raise RuntimeError("Read-only source backup changed.")
        save(output / "runtime.json", report)
        result = {"result": "PASS", "schema_target": 9, "project_count": len(report["brief_checks"]),
                  "blueprint_count": len(report["blueprint_checks"]), "source_backup_unchanged": True,
                  "novel_and_blueprint_rows_unchanged": True, "isolated_runtime_stopped": True,
                  "production_written": False, "text_model_calls": 0, "release_acceptance": False}
        save(output / "result.json", result)
        return result
    except Exception as exc:
        save(output / "failure.json", {"error_type": type(exc).__name__, "production_written": False})
        raise
    finally:
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backup-dir", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--confirm-isolated-backup", action="store_true")
    args = parser.parse_args()
    print(json.dumps(run_drill(args.backup_dir, args.output,
        isolated_backup_confirmed=args.confirm_isolated_backup), ensure_ascii=False))
