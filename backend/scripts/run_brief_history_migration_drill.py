"""Rehearse v8->v9 Brief history, backup restore and rollback on new isolated copies only."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from scripts.r8_isolated_recovery_drill import save, sha256, table_snapshot


def run_drill(
    source_root: Path, output: Path, *, isolated_source_confirmed: bool = False,
    blueprint_db: Path | None = None,
) -> dict:
    if not isolated_source_confirmed:
        raise ValueError("Explicit isolated source confirmation is required.")
    if not source_root.is_absolute() or not output.is_absolute():
        raise ValueError("Use absolute source and output paths.")
    if source_root.is_symlink() or output.is_symlink():
        raise ValueError("Symlink source/output paths are not allowed.")
    source_root, output = source_root.resolve(), output.resolve()
    if not source_root.is_dir() or output.exists():
        raise ValueError("Use an existing isolated source and a new output directory.")
    if output == source_root or output in source_root.parents or source_root in output.parents:
        raise ValueError("Source and output must be separate directory trees.")

    from app.backup.service import BackupError, BackupService
    from app.novels.briefs import brief_from_project
    from app.novels.storage import NovelProjectStorage
    from app.schema_migrations.service import SchemaMigrationService

    backup, migrations = BackupService(), SchemaMigrationService()
    relative_files = list(backup.SQLITE_FILES + backup.FAISS_FILES)
    if blueprint_db is not None:
        if not blueprint_db.is_absolute() or blueprint_db.is_symlink():
            raise ValueError("Use an absolute regular Blueprint DB inside the isolated source.")
        blueprint_db = blueprint_db.resolve()
        if not blueprint_db.is_relative_to(source_root):
            raise ValueError("Blueprint DB must stay inside the isolated source root.")
        name = blueprint_db.relative_to(source_root).as_posix()
        if name in relative_files:
            raise ValueError("Blueprint DB must not point to another authority or vector file.")
        relative_files.append(name)
    elif (source_root / "blueprint_runs.db").is_file():
        relative_files.append("blueprint_runs.db")
    restored_names = {name: ("blueprint_runs.db" if name not in backup.SQLITE_FILES + backup.FAISS_FILES else name)
                      for name in relative_files}
    for name in relative_files:
        path = source_root / name
        if not path.is_file() or path.is_symlink():
            raise ValueError(f"Missing or unsafe isolated source: {name}")
        if path.suffix == ".db" and any(path.with_name(path.name + suffix).exists() for suffix in ("-wal", "-shm", "-journal")):
            raise ValueError("SQLite sidecars must be resolved in a separate offline recovery step.")
    hashes = {name: sha256(source_root / name) for name in relative_files}
    before = migrations.status(data_root=source_root)
    if not all(item.current_version == 8 and item.state == "upgrade_required" for item in before.authorities):
        raise ValueError("This rehearsal requires intact schema v8 authorities.")
    tables = {name: table_snapshot(source_root / name) for name in relative_files if name.endswith(".db")}
    if {"book_brief_revisions", "book_brief_project_sources"} & tables["novels.db"].keys():
        raise ValueError("The v8 source must not already contain Brief history.")
    output.mkdir(parents=True, exist_ok=False)
    save(output / "source_before.json", {"hashes": hashes, "schema": before.model_dump(mode="json"), "tables": tables})
    try:
        source_backup = backup.create(
            data_root=source_root, output_root=output / "backups", backup_id="before-v9",
            offline_confirmed=True, blueprint_db_path=blueprint_db,
        )
        upgraded_root = output / "upgraded"
        backup.restore(backup_dir=source_backup.backup_dir, target_root=upgraded_root, execute=True)
        upgrade = migrations.upgrade(data_root=upgraded_root, backup_dir=source_backup.backup_dir, offline_confirmed=True)
        for name, original in tables.items():
            if table_snapshot(upgraded_root / restored_names[name], original) != original:
                raise RuntimeError("Migration changed existing application rows.")
        repeated = migrations.upgrade(data_root=upgraded_root, backup_dir=source_backup.backup_dir, offline_confirmed=True)
        if repeated.upgraded:
            raise RuntimeError("Repeated migration is not idempotent.")
        # Skip runtime Storage bootstrap: inspect only what the migration actually created.
        storage = NovelProjectStorage.__new__(NovelProjectStorage)
        storage.db_path = str(upgraded_root / "novels.db")
        baselines = []
        projects = []
        while batch := storage.list_projects(limit=500, offset=len(projects)):
            projects.extend(batch)
        if not projects:
            raise RuntimeError("An empty DB is not a real Brief baseline rehearsal.")
        for project in projects:
            history = storage.list_book_brief_revisions(project.novel_id)
            source = storage.get_book_brief_project_source(project.novel_id, project.revision)
            if (len(history) != 1 or history[0].revision != 1 or history[0].origin != "legacy_baseline"
                    or history[0].source_project_revision != project.revision or source.brief_revision != 1):
                raise RuntimeError("Legacy baseline/source mapping is incorrect.")
            if history[0].snapshot != brief_from_project(project):
                raise RuntimeError("Legacy baseline does not match the provable current Project.")
            baselines.append({"novel_id": project.novel_id, "project_revision": project.revision,
                              "brief_revision": 1, "content_hash": history[0].content_hash})
        save(output / "migration.json", {"upgrade": upgrade.model_dump(mode="json"),
             "idempotent_repeat": repeated.model_dump(mode="json"), "existing_rows_preserved": True,
             "baselines": baselines, "production_written": False})
        current_backup = backup.create(
            data_root=upgraded_root, output_root=output / "backups", backup_id="after-v9",
            offline_confirmed=True,
        )
        restored_root = output / "restored-v9"
        backup.restore(backup_dir=current_backup.backup_dir, target_root=restored_root, execute=True)
        migrations.verify(data_root=restored_root)
        for name in tables:
            restored_name = restored_names[name]
            if table_snapshot(restored_root / restored_name) != table_snapshot(upgraded_root / restored_name):
                raise RuntimeError("Restore changed the v9 data, including Brief history.")
        try:
            backup.restore(backup_dir=current_backup.backup_dir, target_root=restored_root, execute=True)
        except BackupError:
            pass
        else:
            raise RuntimeError("Restore overwrote an existing directory.")
        save(output / "restore.json", {"schema_verified": 9, "history_rows_equal": True,
             "overwrite_blocked": True, "checked_files": current_backup.verification.checked_files})
        rollback_root = output / "rollback-v8"
        backup.restore(backup_dir=source_backup.backup_dir, target_root=rollback_root, execute=True)
        manifest = backup._load_manifest(source_backup.backup_dir)
        if any(sha256(rollback_root / entry.relative_path) != entry.sha256 for entry in manifest.files):
            raise RuntimeError("Rollback does not match the archived v8 backup.")
        rollback_status = migrations.status(data_root=rollback_root)
        if any(item.current_version != 8 for item in rollback_status.authorities):
            raise RuntimeError("Rollback did not restore schema v8.")
        save(output / "rollback.json", {"manifest_hashes_equal": True,
             "schema": rollback_status.model_dump(mode="json"), "production_written": False})
        if {name: sha256(source_root / name) for name in relative_files} != hashes:
            raise RuntimeError("Read-only source files changed during rehearsal.")
        result = {"result": "PASS", "schema_target": 9, "baseline_count": len(baselines),
                  "source_files_unchanged": True, "source_file_count": len(hashes),
                  "production_written": False, "text_model_calls": 0,
                  "release_acceptance": False,
                  "scope": "Isolated Brief v9 migration/restore/rollback; not a final tagged release or novel quality acceptance."}
        save(output / "result.json", result)
        return result
    except Exception as exc:
        save(output / "failure.json", {"error_type": type(exc).__name__, "production_written": False})
        raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--confirm-isolated-source", action="store_true")
    parser.add_argument("--blueprint-db", type=Path)
    args = parser.parse_args()
    print(json.dumps(run_drill(args.source_root, args.output,
        isolated_source_confirmed=args.confirm_isolated_source, blueprint_db=args.blueprint_db), ensure_ascii=False))
