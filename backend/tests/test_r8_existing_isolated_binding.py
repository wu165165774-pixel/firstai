from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from scripts.prepare_r8_isolated_book import bind_existing_isolated_root
from scripts.r8_blueprint_evidence import validate_isolated_workspace


def make_workspace(data_parent: Path) -> tuple[Path, Path]:
    root = data_parent / "r8_existing_test" / "integrated_candidate"
    root.mkdir(parents=True)
    for name in ("novels.db", "blueprint_runs.db", "workflow_runs.db",
                 "temporal_graph.db", "memory.db", "external_knowledge.db"):
        (root / name).write_bytes(b"unit-test-fixture-not-a-domain-database")
    (root / "vector_db").mkdir()
    evidence = {
        "profile": "fantasy", "novel_id": "253a2aea-d03c-41cc-ad04-4df698b9811b",
        "run_id": "f2fdf84d-aa82-45b0-8f6a-7fdf42fc1556", "user_id": "unit-test",
        "blueprint_db_name": "blueprint_runs.db", "source_brief_sha256": "a" * 64,
        "model_configuration": {"provider": "deepseek", "requested_model": "deepseek-flash"},
        "validation": {"acceptance_allowed": True},
        "full_book_acceptance": {
            "status": "accepted", "revision": 1, "authoritative_persisted": True,
            "full_book_acceptance_complete": True, "accepted_story_arc_count": 6,
            "accepted_chapter_plan_count": 20,
        },
    }
    path = root / "accepted_blueprint.json"
    path.write_text(json.dumps(evidence), encoding="utf-8")
    return root, path


@unittest.skipUnless(shutil.which("docker-compose"), "Compose configuration is checked on the host")
class WorkerComposeTests(unittest.TestCase):
    def test_isolated_workers_share_only_the_isolated_dataset(self):
        root = Path(__file__).resolve().parents[2]
        paths = {
            "NOVELFORGE_WORKFLOW_DB_PATH": "workflow_runs.db",
            "NOVELFORGE_NOVEL_DB_PATH": "novels.db",
            "NOVELFORGE_BLUEPRINT_DB_PATH": "blueprint_runs.db",
            "NOVELFORGE_TEMPORAL_GRAPH_DB_PATH": "temporal_graph.db",
            "MEMORY_DB_PATH": "memory.db",
            "EXTERNAL_KNOWLEDGE_DB_PATH": "external_knowledge.db",
            "FAISS_INDEX_DIR": "vector_db",
        }
        result = subprocess.run(
            ["docker-compose", "-f", "docker-compose.yml", "-f", "docker-compose.worker.yml",
             "--profile", "r8-isolated", "config", "--format", "json"],
            cwd=root, check=True, capture_output=True, timeout=45,
            env={**os.environ, "COMPOSE_PROFILES": "", **{key: "/app/data/main" for key in paths}},
        )
        services = json.loads(result.stdout)["services"]
        self.assertNotIn("orchestration-worker", set(services))
        for role in ("workflow", "orchestration"):
            worker = services[f"r8-isolated-{role}-worker"]
            self.assertEqual(worker["command"][-1], f"app.workers.{role}_worker")
            for key, name in paths.items():
                self.assertEqual(worker["environment"][key], f"/app/data/r8_isolated/{name}")
            writable = [mount for mount in worker["volumes"] if not mount.get("read_only")]
            self.assertEqual(len(writable), 1)
            self.assertEqual(Path(writable[0]["source"]).resolve(), root / "data" / "r8_isolated")
            self.assertEqual(writable[0]["target"], "/app/data/r8_isolated")
            self.assertNotIn("backend", worker.get("depends_on", {}))
        self.assertEqual(services["worker"]["depends_on"]["backend"]["condition"], "service_healthy")
        self.assertIn("/api/v1/health", " ".join(services["backend"]["healthcheck"]["test"]))


class ExistingIsolatedBindingTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.data_parent = Path(temporary.name).resolve()
        self.root, self.evidence = make_workspace(self.data_parent)

    def bind(self, **overrides) -> dict:
        args = dict(root=self.root, data_root=self.data_parent,
                    blueprint_evidence=self.evidence, isolated_root_confirmed=True)
        args.update(overrides)
        return bind_existing_isolated_root(**args)

    def test_existing_root_binding_is_truthful_create_only_and_database_read_only(self) -> None:
        before = {path.name: path.read_bytes() for path in self.root.glob("*.db")}
        result = self.bind()
        self.assertEqual(result["status"], "bound_existing_isolated")
        self.assertNotEqual(result["status"], "prepared_empty")
        self.assertTrue(result["requires_runtime_domain_validation"])
        self.assertFalse(result["database_writes"])
        self.assertEqual(result["text_model_calls"], 0)
        self.assertEqual(result["blueprint_evidence_sha256"], hashlib.sha256(self.evidence.read_bytes()).hexdigest())
        self.assertEqual(before, {path.name: path.read_bytes() for path in self.root.glob("*.db")})
        original = (self.root / "preparation.json").read_bytes()
        with self.assertRaises(FileExistsError):
            self.bind()
        self.assertEqual((self.root / "preparation.json").read_bytes(), original)

    def test_binding_requires_explicit_confirmation_without_output(self) -> None:
        with self.assertRaisesRegex(ValueError, "confirmation"):
            self.bind(isolated_root_confirmed=False)
        self.assertFalse((self.root / "preparation.json").exists())

    def test_binding_refuses_partial_acceptance_and_non_deepseek(self) -> None:
        original = json.loads(self.evidence.read_text())
        for field, value in (("full_book_acceptance", {}),
                             ("model_configuration", {"provider": "qwen_local"})):
            self.evidence.write_text(json.dumps({**original, field: value}), encoding="utf-8")
            with self.subTest(field=field), self.assertRaises(RuntimeError):
                self.bind()
            self.assertFalse((self.root / "preparation.json").exists())

    def test_binding_refuses_evidence_outside_the_workspace(self) -> None:
        outside = self.data_parent / "outside.json"
        outside.write_bytes(self.evidence.read_bytes())
        with self.assertRaisesRegex(RuntimeError, "inside the isolated root"):
            self.bind(blueprint_evidence=outside)
        self.assertFalse((self.root / "preparation.json").exists())

    def test_workspace_refuses_production_parent_traversal_and_missing_roots(self) -> None:
        for root in (self.data_parent, self.data_parent / "production",
                     self.root / "..", self.root / "missing",
                     self.data_parent.parent / "r8_outside"):
            with self.subTest(root=str(root)), self.assertRaises(ValueError):
                validate_isolated_workspace(root, self.data_parent)

    def test_workspace_accepts_only_explicit_existing_nested_subtree(self) -> None:
        self.assertEqual(validate_isolated_workspace(self.root, self.data_parent), self.root)

    def test_workspace_rejects_linked_components(self) -> None:
        link = self.data_parent / "r8_linked_test"
        link.symlink_to(self.root.parent, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "without symbolic links"):
            validate_isolated_workspace(link / "integrated_candidate", self.data_parent)


class ExistingIsolatedPowerShellTests(unittest.TestCase):
    def test_migration_window_tracks_active_writers_and_reports_verified_version(self):
        shell = shutil.which("pwsh")
        wrapper = Path(__file__).resolve().parents[2] / "scripts" / "sprint09c2_schema_migration.ps1"
        if not shell or not wrapper.is_file():
            self.skipTest("PowerShell maintenance wrapper is tested separately on the host")
        script = r"""
        $ErrorActionPreference = 'Stop'
        $env:PATH = ''
        $global:calls = [Collections.Generic.List[string]]::new()
        $global:inspections = 0
        function Invoke-WebRequest { return @{StatusCode=200} }
        function docker-compose {
            $global:LASTEXITCODE = 0
            $global:calls.Add(($args -join ' '))
            if ('-c' -in $args) {
                if ($env:CASE -eq 'badpath') { $global:LASTEXITCODE = 1; return }
                if ($env:CASE -in @('backup', 'ok')) { return '/app/data/novel/plan.db' }
                return '/app/data/blueprint_runs.db'
            }
            if ('ps' -in $args) {
                $global:inspections++
                if ($global:inspections -eq 1) {
                    'backend'; 'frontend'
                    if ($env:CASE -ne 'solo') { 'worker'; 'orchestration-worker' }
                    if ($env:CASE -eq 'backup') { 'book-revision-worker' }
                }
                elseif ($env:CASE -in @('busy', 'backup_busy')) { 'book-revision-worker' }
                elseif ($env:CASE -eq 'late' -and $global:inspections -eq 4) { 'worker' }
                elseif ($env:CASE -eq 'unknown') { $global:LASTEXITCODE = 1 }
            }
            if ('verify' -in $args) {
                if ($args[-1] -eq '/app/data' -and 'run' -in $args) {
                    if ($env:CASE -eq 'failed') { $global:LASTEXITCODE = 1; return }
                    if ($env:CASE -eq 'unready') {
                        return '{"result":"ok","operation":"verify","ready":false,"target_version":12}'
                    }
                }
                if ($env:CASE -eq 'mismatch' -and 'exec' -in $args) {
                    return '{"result":"ok","operation":"verify","ready":true,"target_version":11}'
                }
                '{"result":"ok","operation":"verify","ready":true,"target_version":12}'
            }
        }
        try { & $env:WRAPPER -BackupId test } finally { $global:calls | ForEach-Object { "called $_" } }
        """
        with tempfile.TemporaryDirectory() as folder:
            stub = Path(folder) / "scripts" / wrapper.name
            stub.parent.mkdir()
            shutil.copyfile(wrapper, stub)
            backup = stub.with_name("sprint09c1_restore_drill.ps1")
            shutil.copyfile(wrapper.with_name(backup.name), backup)
            helper = wrapper.with_name("sprint09c_writer_window.ps1")
            shutil.copyfile(helper, stub.parent / helper.name)
            for case in ("ok", "solo", "busy", "unknown", "late", "failed", "unready", "mismatch",
                         "backup", "backup_busy", "badpath"):
                with self.subTest(case=case):
                    target = backup if case.startswith("backup") else stub
                    result = subprocess.run(
                        [shell, "-NoProfile", "-NonInteractive", "-Command", script],
                        cwd=folder, capture_output=True, text=True, encoding="utf-8", timeout=15,
                        env={**os.environ, "CASE": case, "WRAPPER": str(target)},
                    )
                    calls = [line for line in result.stdout.splitlines() if line.startswith("called ")]
                    self.assertTrue(calls)
                    self.assertFalse(any(" up " in call for call in calls))
                    if case == "badpath":
                        self.assertNotEqual(result.returncode, 0)
                        self.assertNotIn(" stop ", result.stdout)
                        self.assertNotIn("--confirm-offline", result.stdout)
                        continue
                    if case in ("ok", "backup"):
                        self.assertIn("--blueprint-db /app/data/novel/plan.db", result.stdout)
                    else:
                        self.assertNotIn("--blueprint-db", result.stdout)
                    if case == "backup":
                        self.assertEqual(result.returncode, 0, result.stderr)
                        for verb in ("stop", "start"):
                            self.assertIn(f"{verb} worker orchestration-worker book-revision-worker", result.stdout)
                        self.assertIn("RESTORE_DRILL=OK", result.stdout)
                        self.assertNotIn(" upgrade ", result.stdout)
                        continue
                    self.assertFalse(any("book-revision-worker" in call for call in calls))
                    if case == "solo":
                        self.assertNotIn("stop worker", result.stdout)
                        self.assertNotIn("start worker", result.stdout)
                    else:
                        self.assertIn("stop worker orchestration-worker", result.stdout)
                    if case in ("ok", "solo"):
                        self.assertEqual(result.returncode, 0, result.stderr)
                        self.assertIn("SCHEMA_VERSION=12", result.stdout)
                        if case == "ok":
                            self.assertTrue(calls[-1].endswith("start worker orchestration-worker"))
                            self.assertIn("exec -T backend python -m app.schema_migrations.cli verify", calls[-2])
                    else:
                        self.assertNotEqual(result.returncode, 0)
                        self.assertNotIn("SCHEMA_MIGRATION=OK", result.stdout)
                        if case in ("busy", "unknown", "backup_busy"):
                            self.assertNotIn("--confirm-offline", result.stdout)
                        elif case == "late":
                            self.assertIn("upgrade --data-root /app/data/migration-drills/", result.stdout)
                            self.assertNotIn("upgrade --data-root /app/data --backup-dir", result.stdout)
                            self.assertIn("start worker orchestration-worker", result.stdout)
                        elif case == "mismatch":
                            self.assertIn("start backend", result.stdout)
                            self.assertNotIn("start worker", result.stdout)
                        else:
                            self.assertIn("upgrade --data-root /app/data --backup-dir", result.stdout)
                            self.assertNotIn(" start ", result.stdout)

    def test_autobook_freezes_sources_until_container_exits(self) -> None:
        shell = shutil.which("pwsh")
        wrapper = Path(__file__).resolve().parents[2] / "scripts" / "run_r8_autobook.ps1"
        if not shell or not wrapper.is_file():
            self.skipTest("PowerShell host wrapper is tested separately on Windows")
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            for name in ("scripts", "backend/app/workflows", "backend/scripts", "data"):
                (repo / name).mkdir(parents=True)
            shutil.copyfile(wrapper, repo / "scripts" / wrapper.name)
            (repo / "backend/.dockerignore").write_text("scripts/*\n!scripts/r8_autobook.py\n")
            files = ["backend/app/workflows/write.py", "backend/scripts/r8_autobook.py",
                     "scripts/r8_brief_to_blueprint_mystery_run.py", "scripts/r8_brief_to_edition_mystery_run.py"]
            for name in files:
                (repo / name).write_text("before")
            for name in ("backend/.env", "backend/app/state.db", "backend/scripts/unrelated.py"):
                (repo / name).write_text("private")
            script = r"""
            $ErrorActionPreference = 'Stop'
            function docker {
                if ($args[0] -eq 'ps') {
                    if ("label=$global:label" -notin $args) { throw 'missing snapshot filter' }
                    $global:LASTEXITCODE = 0
                    if ($env:TEST_EXIT -eq '8') { 'live-runner' }
                    if ($env:TEST_EXIT -eq '9') { $global:LASTEXITCODE = 1 }
                    return
                }
                $global:label = $args[$args.IndexOf('--label') + 1]
                $mounts = @{}
                foreach ($arg in $args) {
                    if ($arg -match '^type=bind,source=(.+),target=(/app|/opt/(?:blueprint|edition)\.py),readonly$') {
                        $mounts[$matches[2]] = $matches[1]
                    }
                }
                if ($mounts.Count -ne 3) { throw 'missing immutable source mount' }
                $app = $mounts['/app']
                $paths = @((Join-Path $app 'app/workflows/write.py'), (Join-Path $app 'scripts/r8_autobook.py'),
                           $mounts['/opt/blueprint.py'], $mounts['/opt/edition.py'])
                foreach ($name in ($env:TEST_FILES | ConvertFrom-Json)) {
                    [IO.File]::WriteAllText((Join-Path $env:TEST_REPO $name), 'after')
                }
                foreach ($path in $paths) {
                    if ([IO.File]::ReadAllText($path) -ne 'before') { throw 'live source drift' }
                }
                foreach ($name in @('.env','app/state.db','scripts/unrelated.py')) {
                    if (Test-Path -LiteralPath (Join-Path $app $name)) { throw 'copied unrelated file' }
                }
                $global:LASTEXITCODE = [int]$env:TEST_EXIT
                'verified'
            }
            & $env:TEST_WRAPPER -DataDirectoryName r8_frozen -RunnerImage local-test -BriefProfile mystery `
                -AuthorizePlanning -AuthorizeEdition -PlanningAuthorizationId p -EditionAuthorizationId e `
                -ExpiresAt future -PreflightOnly
            """
            for code in (0, 7, 8, 9):
                for name in files:
                    (repo / name).write_text("before")
                result = subprocess.run(
                    [shell, "-NoProfile", "-Command", script], capture_output=True, text=True, encoding="utf-8", timeout=30,
                    env={**os.environ, "TEST_WRAPPER": str(repo / "scripts" / wrapper.name),
                         "TEST_REPO": str(repo), "TEST_FILES": json.dumps(files), "TEST_EXIT": str(code)},
                )
                self.assertIn("verified", result.stdout, result.stderr)
                self.assertEqual(result.returncode == 0, code == 0, result.stderr)
                kept = list((repo / "data").iterdir())
                self.assertEqual(len(kept), max(0, code - 7))
                for snapshot in kept:
                    self.assertTrue(snapshot.name.startswith(".autobook-source-"))
                    self.assertEqual((snapshot / "backend/app/workflows/write.py").read_text(), "before")

    def test_autobook_status_distinguishes_checkpoint_from_live_writer(self) -> None:
        shell = shutil.which("pwsh")
        repo = Path(__file__).resolve().parents[2]
        wrapper = repo / "scripts" / "run_r8_autobook.ps1"
        if not shell or not wrapper.is_file():
            self.skipTest("PowerShell host wrapper is tested separately on Windows")
        with tempfile.TemporaryDirectory(prefix="r8_status_", dir=repo / "data") as directory:
            name = Path(directory).name
            (Path(directory) / "autobook.lock").touch()
            cases = {"active": "running", "paused": "paused", "gone": "not_found",
                     "recovery": "running", "other_recovery": "not_found",
                     "observer": "not_found", "other": "not_found", "preflight": "not_found",
                     "inspect_failed": "unknown", "list_failed": "unknown", "multiple": "multiple"}
            # Exercise the real wrapper with a stubbed Docker CLI, including the
            # race where the short-lived container exits between ps and inspect.
            script = r"""
            $ErrorActionPreference = 'Stop'
            $workspace = '/app/data/' + $env:TEST_WORKSPACE
            function docker {
                $global:LASTEXITCODE = 0
                switch ($args[0]) {
                    'run' {
                        if ('scripts.r8_autobook_status' -notin $args -or '--read-only' -notin $args -or
                            'none' -notin $args -or '--env-file' -in $args) { throw 'unexpected run' }
                        return '{"stage":"planning","model_requests":0,"accepted_chapters":0,"report":[1]}'
                    }
                    'ps' {
                        if ("volume=$workspace" -notin $args) { throw 'missing workspace filter' }
                        if ($case -eq 'list_failed') { $global:LASTEXITCODE = 1; return }
                        if ($case -ne 'gone') { 'a' * 64 }
                        if ($case -eq 'multiple') { 'b' * 64 }
                    }
                    'container' {
                        if ($args[1] -ne 'inspect') { throw 'unexpected action' }
                        if ($case -eq 'inspect_failed') { $global:LASTEXITCODE = 1; return }
                        $module = if ($case -eq 'observer') { 'scripts.r8_autobook_status' } else { 'scripts.r8_autobook' }
                        if ($case -in @('recovery', 'other_recovery')) { $module = 'scripts.r8_plan_revision_branch' }
                        $state = if ($case -eq 'paused') { 'paused' } else { 'running' }
                        $src = Join-Path (Join-Path $env:TEST_REPO data) $env:TEST_WORKSPACE
                        if ($case -in @('other', 'other_recovery')) { $src += '_other' }
                        $mount = @{Source=$src; Destination=$workspace; Type='bind'; RW=($case -ne 'preflight')}
                        ConvertTo-Json -InputObject @($state, 'python', @('-B','-m',$module,'--workspace',$workspace),
                                                       @($mount)) -Depth 8 -Compress
                    }
                    default { throw 'unexpected Docker command' }
                }
            }
            foreach ($case in ($env:TEST_CASES | ConvertFrom-Json)) {
                & $env:TEST_WRAPPER -DataDirectoryName $env:TEST_WORKSPACE -StatusOnly -RunnerImage local-test
            }
            """
            checked = subprocess.run(
                [shell, "-NoProfile", "-Command", script], capture_output=True,
                env={**os.environ, "TEST_WORKSPACE": name, "TEST_REPO": str(repo),
                     "TEST_WRAPPER": str(wrapper), "TEST_CASES": json.dumps(list(cases))},
                text=True, encoding="utf-8", timeout=30,
            )
            self.assertEqual(checked.returncode, 0, checked.stderr)
            reports = [json.loads(line) for line in checked.stdout.splitlines()]
            self.assertEqual(len(reports), len(cases))
            for (case, state), report in zip(cases.items(), reports):
                with self.subTest(case=case):
                    runner = report.pop("runner")
                    self.assertEqual(runner["state"], state)
                    self.assertEqual(len(runner["container_ids"]),
                                     2 if state == "multiple" else int(state in ("running", "paused")))
                    self.assertTrue(datetime.fromisoformat(runner["observed_at"]).tzinfo)
                    self.assertEqual(report, {"stage": "planning", "model_requests": 0,
                                              "accepted_chapters": 0, "report": [1]})
            self.assertEqual([file.name for file in Path(directory).iterdir()], ["autobook.lock"])

    def test_status_copy_keeps_logical_path_and_observes_only_exact_writable_mount(self) -> None:
        shell = shutil.which("pwsh")
        repo = Path(__file__).resolve().parents[2]
        wrapper = repo / "scripts" / "run_r8_autobook.ps1"
        if not shell or not wrapper.is_file():
            self.skipTest("PowerShell host wrapper is tested separately on Windows")
        with tempfile.TemporaryDirectory(prefix="r8_copy_", dir=repo / "data") as directory:
            workspace = Path(directory) / "r8_original"
            (workspace / "r8_book").mkdir(parents=True)
            script = r"""
            $ErrorActionPreference = 'Stop'
            $logical = '/app/data/r8_original'
            function docker {
                $global:LASTEXITCODE = 0
                switch ($args[0]) {
                    'run' {
                        if ("type=bind,source=$env:TEST_COPY,target=$logical,readonly" -notin $args -or
                            "$logical/r8_book" -notin $args -or '--read-only' -notin $args -or
                            'none' -notin $args -or '--env-file' -in $args) { throw 'unsafe copy status' }
                        return '{"stage":"running","recovery_depth":1}'
                    }
                    'ps' {
                        if ("volume=$logical/r8_book" -notin $args) { throw 'wrong filter' }
                        'a' * 64
                    }
                    'container' {
                        $src = Join-Path $env:TEST_COPY r8_book
                        if ($case -eq 'different') { $src += '_other' }
                        $mount = @{Source=$src; Destination="$logical/r8_book"; Type='bind'; RW=($case -ne 'reader')}
                        ConvertTo-Json -InputObject @('running','python',@(),@($mount)) -Depth 8 -Compress
                    }
                    default { throw 'unexpected Docker command' }
                }
            }
            foreach ($case in @('writer', 'reader', 'different')) {
                & $env:TEST_WRAPPER -DataDirectoryName r8_original -StatusOnly -RunnerImage local-test -StatusCopyDirectoryName $env:TEST_DIR
            }
            """
            checked = subprocess.run(
                [shell, "-NoProfile", "-Command", script], capture_output=True, timeout=30,
                env={**os.environ, "TEST_COPY": str(workspace), "TEST_DIR": Path(directory).name,
                     "TEST_WRAPPER": str(wrapper)}, text=True, encoding="utf-8",
            )
            self.assertEqual(checked.returncode, 0, checked.stderr)
            reports = [json.loads(line) for line in checked.stdout.splitlines()]
            self.assertEqual([r["runner"]["state"] for r in reports], ["writable_mount", "not_found", "not_found"])
            self.assertTrue(all(r["status_copy"] == Path(directory).name for r in reports))
            self.assertEqual(list((workspace / "r8_book").iterdir()), [])

    def test_nested_preflight_and_binding_tamper_rejection_without_model_requests(self) -> None:
        shell = shutil.which("pwsh")
        repo = Path(__file__).resolve().parents[2]
        wrapper = repo / "scripts" / "run_r8_isolated_edition.ps1"
        if shell is None or not wrapper.is_file():
            self.skipTest("PowerShell host wrapper is tested separately on Windows")
        with tempfile.TemporaryDirectory(prefix="r8_runner_test_", dir=repo / "data") as directory:
            data_parent = Path(directory).resolve()
            root, evidence = make_workspace(data_parent)
            bind_existing_isolated_root(root, data_root=data_parent,
                blueprint_evidence=evidence, isolated_root_confirmed=True)
            command = [shell, "-NoProfile", "-File", str(wrapper),
                "-DataDirectoryName", data_parent.name,
                "-DataSubdirectory", "r8_existing_test/integrated_candidate",
                "-BlueprintEvidencePath", str(evidence), "-PreflightOnly",
                "-AuthorizeAutomaticAcceptance", "-ProductionAuthorizationId", "unit-test-only",
                "-ProductionAuthorizationExpiresAt",
                (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()]
            before = sorted(path.relative_to(root).as_posix() for path in root.rglob("*"))
            completed = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", timeout=30)
            self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
            report = json.loads(completed.stdout)
            self.assertEqual(report["status"], "preflight_passed")
            self.assertEqual(report["authorization_confirmed"], 1)
            self.assertEqual(report["model_requests"], 0)
            self.assertEqual(report["review_reasoning_effort"], "none")
            self.assertTrue(report["runtime_domain_validation_pending"])
            self.assertEqual(report["blueprint_db_name"], "blueprint_runs.db")
            for args, expected in (
                (["-ReasoningEffort", "low"], "none"),
                (["-ReasoningEffort", "high", "-ReviewReasoningEffort", "medium"], "medium"),
            ):
                with self.subTest(options=args):
                    checked = subprocess.run(command + args, capture_output=True, text=True,
                                             encoding="utf-8", timeout=30)
                    self.assertEqual(checked.returncode, 0, checked.stderr)
                    settings = json.loads(checked.stdout)
                    self.assertEqual(settings["chapter_reasoning_effort"], args[1])
                    self.assertEqual(settings["rewrite_reasoning_effort"], args[1])
                    self.assertEqual(settings["review_reasoning_effort"], expected)
                    self.assertEqual(settings["model_requests"], 0)
            self.assertEqual(before, sorted(path.relative_to(root).as_posix() for path in root.rglob("*")))
            nested = root / "evidence" / "resume.json"
            nested.parent.mkdir()
            nested.write_text(json.dumps({
                "schema_version": 2, "idempotency_key": "test-resume",
                "blueprint_source": {"evidence_sha256": report["blueprint_evidence_sha256"]},
                "production_authorization": {"authorization_id": "unit-test-only", "authorization_revision": 1,
                                             "authorization_expires_at": command[-1]},
                "workflow": {"chapter_reasoning_effort": "low", "review_reasoning_effort": "low"},
            }), encoding="utf-8")
            resumed = subprocess.run(command + ["-ResumeEvidencePath", str(nested)],
                                     capture_output=True, text=True, encoding="utf-8", timeout=30)
            self.assertEqual(resumed.returncode, 0, resumed.stdout + resumed.stderr)
            details = json.loads(resumed.stdout)
            self.assertEqual(details["evidence_output"], report["container_root"] + "/evidence/resume.json")
            self.assertEqual(details["review_reasoning_effort"], "low")
            self.assertTrue(details["resume_existing"])
            self.assertEqual(details["model_requests"], 0)
            self.assertEqual(details["rewrite_reasoning_effort"], "low")
            saved = json.loads(nested.read_bytes())
            saved["workflow"]["rewrite_reasoning_effort"] = "none"
            nested.write_text(json.dumps(saved), encoding="utf-8")
            resume = command + ["-ResumeEvidencePath", str(nested)]
            preserved = subprocess.run(resume, capture_output=True, text=True, encoding="utf-8", timeout=30)
            self.assertEqual(preserved.returncode, 0, preserved.stderr)
            self.assertEqual(json.loads(preserved.stdout)["rewrite_reasoning_effort"], "none")
            for setting in ("-ReviewReasoningEffort", "-ReasoningEffort"):
                drift = subprocess.run(resume + [setting, "high"], capture_output=True,
                                       text=True, encoding="utf-8", timeout=30)
                self.assertNotEqual(drift.returncode, 0)
                self.assertIn("must match the persisted checkpoint", drift.stderr)
            evidence.write_text(evidence.read_text() + " ", encoding="utf-8")
            rejected = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", timeout=30)
            self.assertNotEqual(rejected.returncode, 0)
            self.assertIn("different Blueprint evidence", rejected.stderr)


if __name__ == "__main__":
    unittest.main()
