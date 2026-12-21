"""Exercise real backup, restart, legacy migration and rollback in new paths."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import socket
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def save(path: Path, value: dict) -> None:
    with path.open("x", encoding="utf-8") as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2)


def quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def table_snapshot(path: Path, template: dict | None = None) -> dict:
    result = {}
    with sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True) as conn:
        if conn.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise RuntimeError("SQLite integrity check failed")
        if conn.execute("PRAGMA foreign_key_check").fetchall():
            raise RuntimeError("SQLite foreign key check failed")
        names = template or {
            row[0]: None for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name NOT LIKE 'sqlite_%' AND name != 'novelforge_schema_migrations'"
            )
        }
        for table in sorted(names):
            columns = (template[table]["columns"] if template is not None else
                       [row[1] for row in conn.execute(f"PRAGMA table_info({quote(table)})")])
            rows = conn.execute(
                f"SELECT {','.join(quote(column) for column in columns)} FROM {quote(table)}"
            ).fetchall()
            serialized_rows = sorted(json.dumps(
                row, ensure_ascii=False, separators=(",", ":"),
                default=lambda value: {"bytes_hex": value.hex()},
            ) for row in rows)
            result[table] = {
                "columns": columns, "rows": len(rows),
                "rows_sha256": hashlib.sha256("\n".join(serialized_rows).encode("utf-8")).hexdigest(),
            }
    return result


def runtime_smoke(root: Path, output: Path, run) -> dict:
    env = dict(os.environ)
    paths = {
        "NOVELFORGE_NOVEL_DB_PATH": "novels.db",
        "NOVELFORGE_WORKFLOW_DB_PATH": "workflow_runs.db",
        "NOVELFORGE_BLUEPRINT_DB_PATH": "blueprint_runs.db",
        "MEMORY_DB_PATH": "memory.db",
        "EXTERNAL_KNOWLEDGE_DB_PATH": "external_knowledge.db",
        "NOVELFORGE_TEMPORAL_GRAPH_DB_PATH": "temporal_graph.db",
        "FAISS_INDEX_DIR": "vector_db",
    }
    env.update({key: str(root / filename) for key, filename in paths.items()})
    env.update({
        "DEEPSEEK_ONLY": "true", "QWEN_CHAT_ENABLED": "false",
        "OPENAI_API_KEY": "", "DEEPSEEK_API_KEY": "offline-drill",
        "AUTH_ENABLED": "false", "AUTH_TOKENS_JSON": "{}", "DEBUG": "false",
        "NOVELFORGE_BIND_HOST": "127.0.0.1", "ALLOW_INSECURE_NETWORK_EXPOSURE": "false",
        "NOVELFORGE_WORKFLOW_EXECUTION_MODE": "external",
        "PLUGIN_ENABLED_JSON": "[]", "PLUGIN_EXECUTION_ENABLED": "false",
    })
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    base = f"http://127.0.0.1:{port}/api/v1"
    with (output / "isolated_uvicorn.log").open("x", encoding="utf-8") as log:
        process = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port)],
            cwd=Path(__file__).resolve().parents[1], env=env, stdout=log, stderr=log,
        )
        def request(path: str):
            with urlopen(base + path, timeout=4) as response:
                return json.load(response)
        try:
            deadline = time.monotonic() + 45
            while True:
                if process.poll() is not None:
                    raise RuntimeError("isolated Uvicorn exited during startup; inspect its log")
                try:
                    health = request("/health")
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise RuntimeError("isolated runtime startup timed out")
                    time.sleep(0.5)
            catalog = request("/providers?probe=false")["data"]["catalog"]
            by_name = {item["name"]: item for item in catalog}
            if not by_name.get("deepseek", {}).get("configured") or any(
                item["configured"] for name, item in by_name.items() if name != "deepseek"
            ):
                raise RuntimeError("isolated runtime did not apply DeepSeek-only policy")
            query = urlencode({"user_id": run.user_id})
            restored_run = request(f"/novels/{run.novel_id}/blueprints/runs/{run.run_id}?{query}")["data"]
            if (restored_run["run_id"] != run.run_id
                    or restored_run["candidate_revision"] != run.candidate_revision
                    or restored_run["accepted_story_bible_revision"] != run.accepted_story_bible_revision):
                raise RuntimeError("restored Blueprint checkpoint changed during restart")
            return {
                "health": health, "loopback_port": port, "pid": process.pid,
                "catalog": [{"name": item["name"], "configured": item["configured"]} for item in catalog],
                "restored_run_id": run.run_id,
                "restored_run_status": restored_run["status"],
                "restored_run_stale": restored_run["is_stale"],
                "candidate_revision": restored_run["candidate_revision"],
                "events": len(restored_run["events"]), "text_model_calls": 0,
            }
        finally:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)


def drill_paths(args: argparse.Namespace):
    from scripts.r8_blueprint_evidence import validate_isolated_workspace

    root = validate_isolated_workspace(args.root, args.data_parent or args.root.parent)
    output, candidate_path, legacy_backup = args.output, args.blueprint_db, args.legacy_backup
    for path in (output, candidate_path, legacy_backup):
        path.relative_to(root)
        if path.resolve() != path or path == root:
            raise ValueError("Drill paths must stay inside the workspace without links.")
    if (output.exists() or not candidate_path.is_file() or not legacy_backup.is_dir()
            or output.is_relative_to(legacy_backup)):
        raise ValueError("choose a new drill directory and an existing isolated candidate database")
    return root, output, candidate_path, legacy_backup


def drill(args: argparse.Namespace) -> None:
    root, output, candidate_path, legacy_backup = drill_paths(args)

    from app.backup.service import BackupError, BackupService
    from app.blueprints.storage import BlueprintRunStorage
    from app.release_engineering.drill_source import drill_source
    from app.release_engineering.roadmap_readiness import RoadmapReadinessService
    from app.schema_migrations.service import SchemaMigrationService

    backend = Path(__file__).resolve().parents[1]
    provenance = drill_source(backend)
    backup = BackupService()
    migrations = SchemaMigrationService()
    source_files = [root / name for name in backup.SQLITE_FILES + backup.FAISS_FILES] + [candidate_path]
    if any(path.resolve() != path or not path.is_file() for path in source_files):
        raise ValueError("Missing or linked recovery source.")
    source_hashes = {str(path.relative_to(root)): sha256(path) for path in source_files}
    original = {path.name: table_snapshot(path) for path in source_files if path.suffix == ".db"}
    output.mkdir(parents=True, exist_ok=False)
    save(output / "source_before.json", {"files": source_hashes, "tables": original})
    try:
        created = backup.create(
            data_root=root, output_root=output / "backups", backup_id="candidate-and-authorities",
            offline_confirmed=True, blueprint_db_path=candidate_path,
        )
        save(output / "backup.json", created.verification.model_dump(mode="json"))
        restored_root = output / "restored"
        restored = backup.restore(backup_dir=created.backup_dir, target_root=restored_root, execute=True)
        for path in source_files:
            if path.suffix != ".db":
                continue
            filename = "blueprint_runs.db" if path == candidate_path else path.name
            if table_snapshot(restored_root / filename) != original[path.name]:
                raise RuntimeError("backup/restore changed source rows")
        try:
            backup.restore(backup_dir=created.backup_dir, target_root=restored_root, execute=True)
        except BackupError:
            overwrite_blocked = True
        else:
            raise RuntimeError("restore unexpectedly overwrote an existing directory")
        storage = BlueprintRunStorage(db_path=str(restored_root / "blueprint_runs.db"))
        run = storage.get(args.novel_id, args.run_id, args.user_id)
        with sqlite3.connect(f"file:{candidate_path.as_posix()}?mode=ro", uri=True) as conn:
            key = conn.execute("SELECT idempotency_key FROM blueprint_runs WHERE run_id = ?", (run.run_id,)).fetchone()[0]
        if not key:
            raise RuntimeError("selected checkpoint lacks an original idempotency key")
        replay, reused = storage.create(
            novel_id=run.novel_id, user_id=run.user_id, source_revisions=run.source_revisions,
            book_brief=run.book_brief, request=run.request, idempotency_key=key,
        )
        if not reused or replay.run_id != run.run_id:
            raise RuntimeError("restored idempotency key created a duplicate run")
        save(output / "restore.json", {
            **restored.model_dump(mode="json"), "source_rows_equal": True,
            "overwrite_blocked": overwrite_blocked, "idempotency_reused": reused,
            "run_id": run.run_id, "candidate_revision": run.candidate_revision,
        })
        save(output / "runtime.json", runtime_smoke(restored_root, output, run))
        save(output / "restored_schema.json", migrations.verify(data_root=restored_root).model_dump(mode="json"))

        # Exercise a genuine v0/v1 archived snapshot, never downgrade the
        # rehearsal's existing v8 databases or mutate the original backup.
        verified_legacy = backup.verify(legacy_backup)
        legacy_root = output / "legacy_upgrade"
        backup.restore(backup_dir=legacy_backup, target_root=legacy_root, execute=True)
        legacy_tables = {name: table_snapshot(legacy_root / name) for name in backup.SQLITE_FILES}
        before_status = migrations.status(data_root=legacy_root)
        if not any(item.current_version < migrations.CURRENT_VERSION for item in before_status.authorities):
            raise RuntimeError("legacy rehearsal source is already current")
        upgraded = migrations.upgrade(data_root=legacy_root, backup_dir=legacy_backup, offline_confirmed=True)
        for name in backup.SQLITE_FILES:
            if table_snapshot(legacy_root / name, legacy_tables[name]) != legacy_tables[name]:
                raise RuntimeError("legacy migration changed existing application rows")
        repeated = migrations.upgrade(data_root=legacy_root, backup_dir=legacy_backup, offline_confirmed=True)
        if repeated.upgraded:
            raise RuntimeError("repeated migration is not idempotent")
        migration = {
            "before": before_status.model_dump(mode="json"),
            "upgrade": upgraded.model_dump(mode="json"), "existing_rows_preserved": True,
            "idempotent_repeat": repeated.model_dump(mode="json"),
        }
        rollback_root = output / "rollback_restored"
        rollback = backup.restore(backup_dir=legacy_backup, target_root=rollback_root, execute=True)
        manifest = backup._load_manifest(legacy_backup)
        if any(sha256(rollback_root / entry.relative_path) != entry.sha256 for entry in manifest.files):
            raise RuntimeError("rollback differs from original archived snapshot")
        rollback_evidence = {
            **rollback.model_dump(mode="json"), "manifest_hashes_equal": True,
            "original_versions": migrations.status(data_root=rollback_root).model_dump(mode="json"),
            "backup_reverified": backup.verify(legacy_backup).model_dump(mode="json"),
        }
        after_hashes = {str(path.relative_to(root)): sha256(path) for path in source_files}
        if after_hashes != source_hashes:
            raise RuntimeError("isolated source files changed during the drill")
        if drill_source(backend) != provenance:
            raise RuntimeError("backend changed during the drill")
        common = {**provenance, "production_written": False, "source_files_unchanged": True,
                  "source_snapshot_sha256": sha256(output / "source_before.json")}
        migration.update(common)
        rollback_evidence.update(common)
        result = {
            "result": "PASS", **common,
            "source_files": len(source_files), "restored_blueprint_run_id": run.run_id,
            "current_backup_files": created.verification.checked_files,
            "legacy_backup_files": verified_legacy.checked_files,
            "schema_target": migrations.CURRENT_VERSION, "text_model_calls": 0,
            "restored_runtime_stopped": True,
            "scope": "isolated migration/recovery/restart/rollback; not complete book or release acceptance",
        }
        RoadmapReadinessService.validate_drill_results(migration, rollback_evidence, result)
        save(output / "migration.json", migration)
        save(output / "rollback.json", rollback_evidence)
        save(output / "result.json", result)
        print(json.dumps({**result, "output": str(output)}, ensure_ascii=False))
    except Exception as exc:
        save(output / "failure.json", {"error_type": type(exc).__name__, "error": str(exc)[:800], "production_written": False})
        raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-parent", type=Path)
    for name in ("root", "output", "blueprint-db", "legacy-backup"):
        parser.add_argument("--" + name, required=True, type=Path)
    for name in ("novel-id", "run-id", "user-id"):
        parser.add_argument("--" + name, required=True)
    drill(parser.parse_args())
