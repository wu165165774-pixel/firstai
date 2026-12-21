from __future__ import annotations

import ast
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from unittest import mock

from pathlib import Path

from app.release_engineering.cli import main as release_main
from app.release_engineering.service import (
    _BACKEND_TOOLS,
    _DRILL_INPUTS,
    _line_ending_stable_sha256,
    ReleaseEngineeringService,
    ReleaseValidationError,
)
from app.schema_version import CURRENT_SCHEMA_VERSION


class ReleaseFixture:
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self._write("backend/app/version.py", 'APP_VERSION = "1.2.3-alpha.4"\n')
        self._write("backend/app/main.py", "VALUE = 1\n")
        self._write(
            "backend/Dockerfile",
            "FROM python:3.12-slim@sha256:" + "a" * 64 + "\n"
            "COPY requirements.lock ./\n"
            "RUN python -m pip install --no-cache-dir "
            "-r requirements.lock && python -m pip check\n",
        )
        self._write("backend/.dockerignore", "__pycache__/\n")
        self._write(
            "backend/pyproject.toml",
            "[project]\nname='fixture'\nversion='1.2.3-alpha.4'\n",
        )
        self._write("backend/requirements.lock", "example-runtime==1.0.0\n")
        self._write(
            "backend/requirements.txt",
            "# Compatibility alias.\n-r requirements.lock\n",
        )
        self._write("frontend/package.json", json.dumps({"version": "1.2.3-alpha.4"}))
        self._write(
            "frontend/package-lock.json",
            json.dumps(
                {
                    "version": "1.2.3-alpha.4",
                    "lockfileVersion": 3,
                    "packages": {"": {"version": "1.2.3-alpha.4"}},
                }
            ),
        )
        self._write(
            "frontend/Dockerfile",
            "ARG NOVELFORGE_NGINX_BASE_IMAGE=nginx:alpine@sha256:" + "c" * 64 + "\n"
            "FROM node:22-alpine@sha256:" + "b" * 64 + " AS build\n"
            "FROM ${NOVELFORGE_NGINX_BASE_IMAGE}\n",
        )
        self._write("frontend/index.html", "<div id='app'></div>\n")
        self._write("frontend/nginx.conf", "server {}\n")
        self._write("frontend/vite.config.js", "export default {}\n")
        self._write("frontend/src/main.js", "console.log('fixture')\n")
        self._write(
            "docker-compose.yml",
            "services:\n"
            "  frontend:\n"
            "    build:\n"
            "      args:\n"
            '        NOVELFORGE_NGINX_BASE_IMAGE: "${NOVELFORGE_NGINX_BASE_IMAGE:-nginx:alpine@sha256:' + "c" * 64 + '}"\n'
            "  backend:\n"
            "    build:\n"
            "      context: ./backend\n"
            "  ollama:\n"
            "    image: ollama/ollama@sha256:" + "d" * 64 + "\n",
        )
        self._write("docker-compose.worker.yml", "services: {}\n")
        self._write(
            ".github/workflows/ci.yml",
            "steps:\n  - uses: actions/checkout@" + "e" * 40 + " # v4.2.2\n",
        )
        self._write(".github/dependabot.yml", "version: 2\nupdates: []\n")
        self._write(".env.example", "AUTH_ENABLED=false\n")
        self._write("README.md", "# Fixture\n")
        self._write("docs/operations/RELEASE.md", "release\n")
        self._write("plugins/.gitkeep", "")
        self._write("scripts/release.ps1", "Write-Output ok\n")
        self._write(
            "release-compatibility.json",
            json.dumps(
                {
                    "format": "novelforge-release-compatibility",
                    "format_version": 1,
                    "release_version": "1.2.3-alpha.4",
                    "schema": {
                        "minimum_runtime_version": 0,
                        "current_version": CURRENT_SCHEMA_VERSION,
                        "maximum_runtime_version": CURRENT_SCHEMA_VERSION,
                    },
                    "upgrade": [
                        {
                            "from_version": "1.2.3-alpha.3",
                            "from_schema_version": 1,
                            "decision": "direct",
                            "backup_required": True,
                        }
                    ],
                    "rollback": [
                        {
                            "to_version": "1.2.3-alpha.3",
                            "maximum_schema_version": 1,
                            "compatible_decision": "direct",
                            "newer_schema_decision": "restore_backup",
                            "backup_required": True,
                        }
                    ],
                    "unknown_path_decision": "blocked",
                }
            ),
        )
        self._write(
            "release-readiness.json",
            json.dumps(
                {
                    "format": "novelforge-release-readiness",
                    "format_version": 1,
                    "release_version": "1.2.3-alpha.4",
                    "baseline_version": "1.2.3-alpha.3",
                    "required_acceptance": [
                        {
                            "sprint": "09D",
                            "capability": "release_engineering",
                        }
                    ],
                    "journey_sprint": "09D",
                    "required_journey_checks": [
                        "project_created",
                        "export_deterministic",
                    ],
                    "hosted_release_required": True,
                }
            ),
        )
        self._write(
            "roadmap-readiness.json",
            json.dumps(
                {
                    "format": "novelforge-roadmap-readiness",
                    "format_version": 2,
                    "roadmap": "2.1",
                    "minimum_book_word_count": 80000,
                    "required_text_provider": "deepseek",
                    "required_exports": ["zip", "docx", "epub"],
                    "human_review": {
                        "required": False,
                        "default_status": "waived_by_user",
                        "waiver_reason": "project_owner_opt_out",
                        "optional_feedback_supported": True,
                        "minimum_readers": 1,
                        "minimum_overall_score": 80,
                        "minimum_dimension_score": 70,
                        "required_dimensions": [
                            "causality",
                            "character_credibility",
                            "continuity",
                            "opening_appeal",
                            "pacing",
                            "prose",
                            "reading_willingness",
                        ],
                        "organizer_verification_required_if_provided": True,
                    },
                    "engineering_evidence": ["migration", "rollback", "recovery"],
                    "hosted_release_required": True,
                }
            ),
        )
        self._write(
            "data/sprint09d_acceptance.json",
            json.dumps(
                {
                    "sprint": "09D",
                    "version": "1.2.3-alpha.4",
                    "product_journey": {
                        "checks": {
                            "project_created": True,
                            "export_deterministic": True,
                        }
                    },
                    "automation": {
                        "hosted_ci_executed": False,
                        "hosted_release_executed": False,
                    },
                    "production_data_modified": True,
                    "secrets_recorded": False,
                    "provider_endpoints_recorded": False,
                    "business_content_recorded": False,
                    "result": "PASS",
                }
            ),
        )
        self._write("scripts/sprint10e_v1_release_drill.ps1", "Write-Output 'drill'\n")
        for dependency in _DRILL_INPUTS["scripts/sprint10e_v1_release_drill.ps1"]:
            if not (self.root / dependency).exists():
                self._write(dependency, "fixture\n")
        self.service = ReleaseEngineeringService(self.root)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def _write(self, relative: str, content: str) -> None:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    def _init_git_repo(self) -> str:
        if shutil.which("git") is None:
            self.skipTest("Git executable is unavailable in this test environment")

        def git(*arguments: str) -> str:
            result = subprocess.run(
                ["git", "-C", str(self.root), *arguments],
                check=True,
                capture_output=True,
                text=True,
            )
            return result.stdout.strip()

        git("init", "--quiet")
        git("config", "user.name", "NovelForge tests")
        git("config", "user.email", "novelforge-tests@example.invalid")
        git("config", "core.autocrlf", "false")
        git("config", "commit.gpgsign", "false")
        git("add", ".")
        git("commit", "--quiet", "-m", "release fixture")
        git("tag", "v1.2.3-alpha.4")
        return git("rev-parse", "HEAD")


class ReleaseEngineeringTests(ReleaseFixture, unittest.TestCase):
    def _prepare_10e_registration(
        self, *, existing_version: str = "1.0.0"
    ) -> tuple[str, Path, dict[str, object]]:
        self._write(".gitignore", "data/isolated_acceptance_runs/\n")
        self._write(
            "data/sprint10e_acceptance.json",
            json.dumps(
                {"sprint": "10E", "version": existing_version, "result": "PASS"}
            )
            + "\n",
        )
        self._write(
            "release-readiness.json",
            json.dumps(
                {
                    "format": "novelforge-release-readiness",
                    "format_version": 1,
                    "release_version": "1.2.3-alpha.4",
                    "baseline_version": "1.2.3-alpha.3",
                    "required_acceptance": [
                        {"sprint": "10E", "capability": "product_journey"}
                    ],
                    "journey_sprint": "10E",
                    "required_journey_checks": [
                        "project_created",
                        "export_deterministic",
                    ],
                    "hosted_release_required": True,
                }
            ),
        )
        source_commit = self._init_git_repo()
        script_hash = _line_ending_stable_sha256(
            (self.root / "scripts/sprint10e_v1_release_drill.ps1").read_bytes()
        )
        digest = "d" * 64
        evidence: dict[str, object] = {
            "sprint": "10E",
            "version": "1.2.3-alpha.4",
            "result": "PASS",
            "rehearsal_only": False,
            "source_worktree_clean": True,
            "source_commit": source_commit,
            "drill_script_sha256": script_hash,
            "product_journey": {
                "result": "OK",
                "checks": {
                    "project_created": True,
                    "export_deterministic": True,
                },
                "planning": {
                    "targets": 3,
                    "generations": 3,
                    "candidate_only": True,
                    "explicitly_accepted": True,
                    "chapter_length_policy": {
                        "minimum_non_whitespace_characters": 3300,
                        "absolute_maximum_non_whitespace_characters": 8000,
                    },
                },
                "manuscript": {"explicitly_accepted": True},
                "workflow": {
                    "execution_status": "succeeded",
                    "workflow_status": "completed",
                    "quality_gate_passed": True,
                    "review_approved": True,
                    "terminal_action_verified": True,
                    "unresolved_issue_ids": [],
                    "final_non_whitespace_characters": 3800,
                    "quality_scores": {
                        "overall": 88,
                        "continuity": 92,
                        "character_consistency": 90,
                        "world_consistency": 94,
                        "plot_logic": 90,
                        "prose_quality": 82,
                        "pacing": 84,
                    },
                },
                "fact_projection": {
                    "status": "completed",
                    "failed": 0,
                    "total": 2,
                    "completed": 2,
                },
                "export": {"deterministic": True},
                "schema_migration": {
                    "result": "verified",
                    "backup_id": "fixture-10e-backup",
                    "target_version": CURRENT_SCHEMA_VERSION,
                },
                "runtime": {
                    "text_provider": "deepseek",
                    "text_model": "deepseek-test",
                    "worker_text_model": "deepseek-test",
                    "worker_running": True,
                    "restart_durable": True,
                    "user_scope_isolated": True,
                    "backend_status": 200,
                    "frontend_status": 200,
                    "ollama_status": 200,
                },
            },
            "production_data": {
                "modified": False,
                "novels_db_sha256_before": digest,
                "novels_db_sha256_after": digest,
            },
            "production_data_modified": False,
            "secrets_recorded": False,
            "provider_endpoints_recorded": False,
            "business_content_recorded": False,
            "automation": {
                "hosted_ci_executed": False,
                "hosted_release_executed": False,
                "local_equivalent_gates_passed": True,
            },
        }
        source_path = self.root / "data/isolated_acceptance_runs/10e-test.json"
        source_path.parent.mkdir(parents=True, exist_ok=True)
        source_path.write_text(
            json.dumps(evidence, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        return source_commit, source_path, evidence

    def test_promote_10e_acceptance_registers_only_verified_clean_source_run(self) -> None:
        source_commit, source_path, evidence = self._prepare_10e_registration()

        command_result = release_main(
            [
                "promote-10e-acceptance",
                "--repo-root",
                str(self.root),
                "--source",
                str(source_path),
            ]
        )

        target = self.root / "data/sprint10e_acceptance.json"
        self.assertEqual(command_result, 0)
        self.assertEqual(target.read_bytes(), source_path.read_bytes())

        def git(*arguments: str) -> str:
            completed = subprocess.run(
                ["git", "-C", str(self.root), *arguments],
                check=True,
                capture_output=True,
                text=True,
            )
            return completed.stdout.strip()

        git("add", "data/sprint10e_acceptance.json")
        git("commit", "--quiet", "-m", "record verified 10E journey")
        release_commit = git("rev-parse", "HEAD")
        self.service._validate_stable_10e_source(
            {"path": "data/sprint10e_acceptance.json", "value": evidence},
            commit=release_commit,
        )
        with self.assertRaisesRegex(ReleaseValidationError, "older 10E version"):
            self.service.promote_10e_acceptance(source_path)

    def test_promote_10e_acceptance_rejects_rehearsal_or_tampered_evidence(self) -> None:
        _, source_path, evidence = self._prepare_10e_registration()
        target = self.root / "data/sprint10e_acceptance.json"
        original_acceptance = target.read_bytes()

        for mutate in (
            lambda item: item.update(rehearsal_only=True),
            lambda item: item.update(drill_script_sha256="0" * 64),
            lambda item: item.update(production_data_modified=True),
            lambda item: item["product_journey"]["checks"].update(
                export_deterministic=False
            ),
            lambda item: item["product_journey"]["workflow"][
                "quality_scores"
            ].update(overall=79),
            lambda item: item["product_journey"]["workflow"].update(
                final_non_whitespace_characters=3299
            ),
            lambda item: item["product_journey"]["runtime"].update(
                text_provider="qwen"
            ),
            lambda item: item["product_journey"]["schema_migration"].update(
                target_version=CURRENT_SCHEMA_VERSION - 1
            ),
        ):
            current = json.loads(json.dumps(evidence))
            mutate(current)
            source_path.write_text(json.dumps(current), encoding="utf-8")
            with self.assertRaises(ReleaseValidationError):
                self.service.promote_10e_acceptance(source_path)
            self.assertEqual(target.read_bytes(), original_acceptance)

        source_path.write_text(
            '{"sprint":"10E","sprint":"09D"}', encoding="utf-8"
        )
        with self.assertRaisesRegex(ReleaseValidationError, "JSON is invalid"):
            self.service.promote_10e_acceptance(source_path)
        self.assertEqual(target.read_bytes(), original_acceptance)

    def test_promote_10e_acceptance_refuses_current_version_record(self) -> None:
        _, source_path, _ = self._prepare_10e_registration(
            existing_version="1.2.3-alpha.4"
        )
        target = self.root / "data/sprint10e_acceptance.json"
        original_acceptance = target.read_bytes()

        with self.assertRaisesRegex(ReleaseValidationError, "older 10E version"):
            self.service.promote_10e_acceptance(source_path)
        self.assertEqual(target.read_bytes(), original_acceptance)

    def test_promote_10e_acceptance_requires_unified_release_versions(self) -> None:
        _, source_path, _ = self._prepare_10e_registration()
        target = self.root / "data/sprint10e_acceptance.json"
        original_acceptance = target.read_bytes()

        with mock.patch.object(
            self.service,
            "versions",
            return_value={"backend": "1.2.3-alpha.3"},
        ):
            with self.assertRaisesRegex(ReleaseValidationError, "versions must match"):
                self.service.promote_10e_acceptance(source_path)
        self.assertEqual(target.read_bytes(), original_acceptance)

    def test_promote_10e_acceptance_rejects_source_outside_isolated_evidence(self) -> None:
        _, source_path, _ = self._prepare_10e_registration()
        target = self.root / "data/sprint10e_acceptance.json"
        original_acceptance = target.read_bytes()
        outside = self.root.parent / f"{self.root.name}-outside.json"

        with self.assertRaisesRegex(
            ReleaseValidationError,
            "under data/isolated_acceptance_runs",
        ):
            self.service.promote_10e_acceptance(outside)
        self.assertTrue(source_path.is_file())
        self.assertEqual(target.read_bytes(), original_acceptance)

    def test_promote_10e_acceptance_rejects_dirty_source_checkout(self) -> None:
        _, source_path, _ = self._prepare_10e_registration()
        tracked_change = self.root / "backend/app/main.py"
        tracked_change.write_text("VALUE = 2\n", encoding="utf-8")

        with self.assertRaisesRegex(ReleaseValidationError, "clean source checkout"):
            self.service.promote_10e_acceptance(source_path)
        self.assertEqual(
            (self.root / "data/sprint10e_acceptance.json").read_text(
                encoding="utf-8"
            ),
            '{"sprint": "10E", "version": "1.0.0", "result": "PASS"}\n',
        )

    def test_line_ending_stable_hash_matches_lf_and_crlf(self) -> None:
        self.assertEqual(
            _line_ending_stable_sha256(b"first\nsecond\n"),
            _line_ending_stable_sha256(b"first\r\nsecond\r\n"),
        )
        self.assertEqual(
            _line_ending_stable_sha256(b"first\nsecond\n"),
            _line_ending_stable_sha256(b"\xef\xbb\xbffirst\r\nsecond\r\n"),
        )

    def test_stable_10e_acceptance_requires_clean_parent_source_and_single_file_promotion(self) -> None:
        source_commit = self._init_git_repo()
        script_hash = _line_ending_stable_sha256(
            (self.root / "scripts/sprint10e_v1_release_drill.ps1").read_bytes()
        )
        journey = {
            "path": "data/sprint10e_acceptance.json",
            "value": {
                "rehearsal_only": False,
                "source_worktree_clean": True,
                "source_commit": source_commit,
                "drill_script_sha256": script_hash,
            },
        }
        self._write(journey["path"], json.dumps(journey["value"]))

        def git(*arguments: str) -> str:
            result = subprocess.run(
                ["git", "-C", str(self.root), *arguments],
                check=True,
                capture_output=True,
                text=True,
            )
            return result.stdout.strip()

        git("add", "data/sprint10e_acceptance.json")
        git("commit", "--quiet", "-m", "record stable 10E journey")
        release_commit = git("rev-parse", "HEAD")
        self.service._validate_stable_10e_source(
            journey, commit=release_commit
        )

        self._write("backend/app/main.py", "VALUE = 2\n")
        git("add", "backend/app/main.py")
        git("commit", "--quiet", "-m", "change source after journey")
        changed_source_commit = git("rev-parse", "HEAD")
        with self.assertRaisesRegex(ReleaseValidationError, "only the verified 10E"):
            self.service._validate_stable_10e_source(
                journey, commit=changed_source_commit
            )

    def test_stable_10e_acceptance_rejects_rehearsal_record(self) -> None:
        journey = {
            "path": "data/sprint10e_acceptance.json",
            "value": {
                "rehearsal_only": True,
                "source_worktree_clean": False,
                "source_commit": "a" * 40,
            },
        }
        with self.assertRaisesRegex(ReleaseValidationError, "non-rehearsal"):
            self.service._validate_stable_10e_source(
                journey, commit="b" * 40
            )

    def test_hosted_workflows_include_test_helper_import_path(self) -> None:
        repo_root = Path(__file__).resolve().parents[2]
        configured_workflows = os.environ.get(
            "NOVELFORGE_TEST_GITHUB_WORKFLOWS"
        )
        workflow_root = (
            Path(configured_workflows)
            if configured_workflows
            else repo_root / ".github/workflows"
        )
        for workflow in ("ci.yml", "release.yml"):
            with self.subTest(workflow=workflow):
                source = (workflow_root / workflow).read_text(
                    encoding="utf-8"
                )
                self.assertRegex(
                    source,
                    r"(?m)^\s*PYTHONPATH:\s*backend:backend/tests\s*$",
                )

    def test_logger_creates_file_directory_in_clean_checkout(self) -> None:
        backend_root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as directory:
            env = dict(os.environ)
            env["PYTHONPATH"] = str(backend_root)
            result = subprocess.run(
                [sys.executable, "-c", "import app.core.logger"],
                cwd=directory,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue(
                (Path(directory) / "logs/novelforge.log").is_file()
            )

    def test_source_inventory_skips_unreadable_excluded_paths(self) -> None:
        self._write("backend/app/included.py", "VALUE = 1\n")
        excluded = self.root / "backend" / ".tmp" / "unreadable.py"
        self._write("backend/.tmp/unreadable.py", "LOCAL_ONLY = True\n")
        original_is_file = Path.is_file

        def fail_for_excluded(path: Path) -> bool:
            if path == excluded:
                raise OSError("simulated inaccessible local temp file")
            return original_is_file(path)

        with mock.patch.object(Path, "is_file", fail_for_excluded):
            files = self.service._source_files()

        self.assertIn("backend/app/included.py", files)
        self.assertNotIn("backend/.tmp/unreadable.py", files)

    def test_matching_versions_tag_acceptance_and_portable_compose_pass(self) -> None:
        result = self.service.validate(
            expected_version="1.2.3-alpha.4",
            tag="v1.2.3-alpha.4",
        )
        self.assertEqual(result["version"], "1.2.3-alpha.4")
        self.assertTrue(result["compose_portable"])
        self.assertEqual(result["acceptance"][0]["result"], "PASS")
        self.assertEqual(result["dependencies"]["backend_locked_packages"], 1)
        self.assertEqual(result["dependencies"]["pinned_github_actions"], 1)
        self.assertEqual(result["compatibility"]["rollback_paths"], 1)

    def test_mismatched_frontend_or_lock_version_fails_closed(self) -> None:
        self._write("frontend/package.json", json.dumps({"version": "1.2.3"}))
        with self.assertRaisesRegex(ReleaseValidationError, "do not match"):
            self.service.validate()

    def test_mismatched_backend_package_version_fails_closed(self) -> None:
        self._write(
            "backend/pyproject.toml",
            "[project]\nname='fixture'\nversion='1.2.3-alpha.3'\n",
        )
        with self.assertRaisesRegex(ReleaseValidationError, "do not match"):
            self.service.validate()

    def test_tag_and_expected_version_must_match(self) -> None:
        with self.assertRaisesRegex(ReleaseValidationError, "Expected version"):
            self.service.validate(expected_version="9.9.9")
        with self.assertRaisesRegex(ReleaseValidationError, "does not match"):
            self.service.validate(tag="v1.2.3")

    def test_git_checkout_requires_commit_bound_validation_and_package(self) -> None:
        commit = self._init_git_repo()
        with self.assertRaisesRegex(ReleaseValidationError, "full commit SHA"):
            self.service.validate()

        result = self.service.validate(
            expected_version="1.2.3-alpha.4",
            tag="v1.2.3-alpha.4",
            commit=commit,
        )
        self.assertEqual(result["version"], "1.2.3-alpha.4")

        artifact = self.service.package(
            self.root / "git-dist",
            expected_version="1.2.3-alpha.4",
            tag="v1.2.3-alpha.4",
            commit=commit,
        )
        with zipfile.ZipFile(artifact["artifact"]) as archive:
            manifest = json.loads(archive.read("release-manifest.json"))
        self.assertEqual(manifest["commit"], commit)

    def test_git_checkout_rejects_mismatched_commit_and_tag(self) -> None:
        commit = self._init_git_repo()
        with self.assertRaisesRegex(ReleaseValidationError, "does not match"):
            self.service.validate(commit="0" * 40)
        subprocess.run(
            ["git", "-C", str(self.root), "commit", "--allow-empty", "-m", "untagged commit"],
            check=True,
            capture_output=True,
            text=True,
        )
        current_commit = subprocess.run(
            ["git", "-C", str(self.root), "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        self.assertNotEqual(commit, current_commit)
        with self.assertRaisesRegex(ReleaseValidationError, "tag does not point"):
            self.service.validate(
                commit=current_commit,
                tag="v1.2.3-alpha.4",
            )

    def test_git_checkout_rejects_dirty_release_source(self) -> None:
        commit = self._init_git_repo()
        self._write("README.md", "changed after commit\n")
        with self.assertRaisesRegex(ReleaseValidationError, "uncommitted changes"):
            self.service.validate(commit=commit)

    def test_git_checkout_rejects_dirty_acceptance(self) -> None:
        commit = self._init_git_repo()
        acceptance_path = self.root / "data/sprint09d_acceptance.json"
        acceptance = json.loads(acceptance_path.read_text(encoding="utf-8"))
        acceptance["result"] = "FAIL"
        acceptance_path.write_text(json.dumps(acceptance), encoding="utf-8")
        with self.assertRaisesRegex(ReleaseValidationError, "uncommitted changes"):
            self.service.validate(commit=commit)

    def test_git_checkout_rejects_untracked_release_source(self) -> None:
        commit = self._init_git_repo()
        self._write("backend/app/untracked_release_module.py", "VALUE = 2\n")
        with self.assertRaisesRegex(ReleaseValidationError, "uncommitted changes"):
            self.service.validate(commit=commit)

    def test_git_checkout_rejects_ignored_release_source(self) -> None:
        commit = self._init_git_repo()
        exclude_path = self.root / ".git/info/exclude"
        exclude_path.write_text("backend/app/ignored_release_module.py\n")
        self._write("backend/app/ignored_release_module.py", "VALUE = 3\n")
        with self.assertRaisesRegex(ReleaseValidationError, "uncommitted changes"):
            self.service.validate(commit=commit)

    def test_git_checkout_ignores_unrelated_historical_acceptance_artifacts(self) -> None:
        commit = self._init_git_repo()
        exclude_path = self.root / ".git/info/exclude"
        exclude_path.write_text("data/sprint08a1_acceptance.json\n")
        self._write(
            "data/sprint08a1_acceptance.json",
            json.dumps(
                {
                    "sprint": "08A.1",
                    "version": "0.1.0-alpha.1",
                    "result": "PASS",
                }
            ),
        )

        result = self.service.validate(commit=commit)

        self.assertEqual(result["version"], "1.2.3-alpha.4")

    def test_git_checkout_rejects_ignored_required_acceptance_evidence(self) -> None:
        commit = self._init_git_repo()
        exclude_path = self.root / ".git/info/exclude"
        exclude_path.write_text("data/sprint09d_extra_acceptance.json\n")
        self._write(
            "data/sprint09d_extra_acceptance.json",
            json.dumps(
                {
                    "sprint": "09D",
                    "version": "1.2.3-alpha.3",
                    "result": "PASS",
                }
            ),
        )
        with self.assertRaisesRegex(ReleaseValidationError, "uncommitted changes"):
            self.service.validate(commit=commit)

    def test_git_checkout_ignores_python_cache_excluded_from_package(self) -> None:
        commit = self._init_git_repo()
        exclude_path = self.root / ".git/info/exclude"
        exclude_path.write_text("backend/app/__pycache__/\n")
        self._write("backend/app/__pycache__/ignored.pyc", "cache data")
        result = self.service.validate(commit=commit)
        self.assertEqual(result["version"], "1.2.3-alpha.4")

    def test_missing_or_failed_acceptance_is_rejected(self) -> None:
        acceptance = self.root / "data/sprint09d_acceptance.json"
        acceptance.unlink()
        with self.assertRaisesRegex(ReleaseValidationError, "No acceptance"):
            self.service.validate()
        self._write(
            "data/sprint09d_acceptance.json",
            json.dumps(
                {
                    "version": "1.2.3-alpha.4",
                    "result": "FAIL",
                }
            ),
        )
        with self.assertRaisesRegex(ReleaseValidationError, "not PASS"):
            self.service.validate()

    def test_absolute_windows_compose_context_is_rejected(self) -> None:
        self._write(
            "docker-compose.yml",
            "services:\n  backend:\n    build:\n      context: D:\\AI\\novel-ai\\backend\n",
        )
        with self.assertRaisesRegex(ReleaseValidationError, "repository-relative"):
            self.service.validate()

    def test_dependency_lock_and_compatibility_alias_fail_closed(self) -> None:
        self._write("backend/requirements.lock", "example-runtime>=1.0.0\n")
        with self.assertRaisesRegex(ReleaseValidationError, "exact name==version"):
            self.service.validate()
        self._write("backend/requirements.lock", "example-runtime==1.0.0\n")
        self._write(
            "backend/pyproject.toml",
            "[project]\nname='fixture'\nversion='1.2.3-alpha.4'\n"
            "dependencies=['example-runtime==2.0.0']\n",
        )
        with self.assertRaisesRegex(ReleaseValidationError, "exact direct pin"):
            self.service.validate()
        self._write(
            "backend/pyproject.toml",
            "[project]\nname='fixture'\nversion='1.2.3-alpha.4'\n",
        )
        self._write("backend/requirements.txt", "example-runtime==1.0.0\n")
        with self.assertRaisesRegex(ReleaseValidationError, "delegate only"):
            self.service.validate()

    def test_mutable_container_or_action_reference_fails_closed(self) -> None:
        self._write("frontend/Dockerfile", "FROM nginx:alpine\n")
        with self.assertRaisesRegex(ReleaseValidationError, "digest-pinned"):
            self.service.validate()
        self._write(
            "frontend/Dockerfile",
            "FROM nginx:alpine@sha256:" + "c" * 64 + "\n",
        )
        self._write(
            ".github/workflows/ci.yml",
            "steps:\n  - uses: actions/checkout@v4\n",
        )
        with self.assertRaisesRegex(ReleaseValidationError, "commit-pinned"):
            self.service.validate()

    def test_frontend_build_argument_defaults_and_compose_are_digest_bound(self) -> None:
        self.assertEqual(
            self.service._pinned_image_refs()["docker-compose.yml:frontend_base_default"],
            "nginx:alpine@sha256:" + "c" * 64,
        )
        self._write(
            "frontend/Dockerfile",
            "ARG NOVELFORGE_NGINX_BASE_IMAGE=nginx:alpine\n"
            "FROM ${NOVELFORGE_NGINX_BASE_IMAGE}\n",
        )
        with self.assertRaisesRegex(ReleaseValidationError, "digest-pinned"):
            self.service._pinned_image_refs()

        self._write(
            "frontend/Dockerfile",
            "ARG NOVELFORGE_NGINX_BASE_IMAGE=nginx:alpine@sha256:" + "c" * 64 + "\n"
            "FROM ${NOVELFORGE_NGINX_BASE_IMAGE}\n",
        )
        self._write(
            "docker-compose.yml",
            (self.root / "docker-compose.yml")
            .read_text(encoding="utf-8")
            .replace("nginx:alpine@sha256:" + "c" * 64, "nginx:alpine@sha256:" + "e" * 64),
        )
        with self.assertRaisesRegex(ReleaseValidationError, "match its digest-pinned Dockerfile"):
            self.service._pinned_image_refs()

    def test_runner_context_in_job_environment_fails_closed(self) -> None:
        self._write(
            ".github/workflows/ci.yml",
            "jobs:\n"
            "  backend:\n"
            "    env:\n"
            "      DB_PATH: ${{ runner.temp }}/novels.db\n"
            "    steps:\n"
            "      - uses: actions/checkout@" + "e" * 40 + " # v4.2.2\n",
        )
        with self.assertRaisesRegex(ReleaseValidationError, "runner.temp"):
            self.service.validate()

    def test_upgrade_and_rollback_matrix_is_fail_closed(self) -> None:
        upgraded = self.service.assess_compatibility(
            operation="upgrade",
            other_version="1.2.3-alpha.3",
            schema_version=1,
        )
        self.assertEqual(upgraded["decision"], "direct")
        unknown = self.service.assess_compatibility(
            operation="upgrade",
            other_version="1.2.3-alpha.2",
            schema_version=1,
        )
        self.assertEqual(unknown["decision"], "blocked")
        rollback = self.service.assess_compatibility(
            operation="rollback",
            other_version="1.2.3-alpha.3",
            schema_version=2,
        )
        self.assertEqual(rollback["decision"], "restore_backup")

    def test_go_no_go_aggregates_required_acceptance_and_remote_boundary(
        self,
    ) -> None:
        result = self.service.go_no_go(expected_version="1.2.3-alpha.4")
        self.assertEqual(result["local_decision"], "go")
        self.assertEqual(
            result["distribution_decision"],
            "pending_hosted_release",
        )
        self.assertEqual(result["required_acceptance"][0]["sprint"], "09D")
        self.assertTrue(result["journey_checks"]["export_deterministic"])
        self.assertIs(result["production_data_modified"], True)

        acceptance = json.loads(
            (self.root / "data/sprint09d_acceptance.json").read_text(
                encoding="utf-8"
            )
        )
        acceptance["automation"]["hosted_ci_executed"] = True
        acceptance["automation"]["hosted_release_executed"] = True
        self._write(
            "data/sprint09d_acceptance.json",
            json.dumps(acceptance),
        )
        self.assertEqual(
            self.service.go_no_go()["distribution_decision"],
            "go",
        )

    def test_go_no_go_accepts_isolated_product_journey_without_production_writes(
        self,
    ) -> None:
        acceptance = json.loads(
            (self.root / "data/sprint09d_acceptance.json").read_text(
                encoding="utf-8"
            )
        )
        acceptance["production_data_modified"] = False
        self._write(
            "data/sprint09d_acceptance.json",
            json.dumps(acceptance),
        )

        result = self.service.go_no_go(expected_version="1.2.3-alpha.4")

        self.assertEqual(result["local_decision"], "go")
        self.assertIs(result["production_data_modified"], False)

    def test_go_no_go_rejects_non_boolean_production_write_evidence(self) -> None:
        acceptance = json.loads(
            (self.root / "data/sprint09d_acceptance.json").read_text(
                encoding="utf-8"
            )
        )
        acceptance["production_data_modified"] = "false"
        self._write(
            "data/sprint09d_acceptance.json",
            json.dumps(acceptance),
        )

        with self.assertRaisesRegex(
            ReleaseValidationError,
            "Product journey data-handling evidence is invalid",
        ):
            self.service.go_no_go(expected_version="1.2.3-alpha.4")

    def test_go_no_go_fails_closed_on_missing_or_failed_evidence(self) -> None:
        acceptance = json.loads(
            (self.root / "data/sprint09d_acceptance.json").read_text(
                encoding="utf-8"
            )
        )
        acceptance["product_journey"]["checks"][
            "export_deterministic"
        ] = False
        self._write(
            "data/sprint09d_acceptance.json",
            json.dumps(acceptance),
        )
        with self.assertRaisesRegex(
            ReleaseValidationError,
            "Product journey checks are not PASS",
        ):
            self.service.go_no_go()

        acceptance["product_journey"]["checks"][
            "export_deterministic"
        ] = True
        acceptance["result"] = "FAIL"
        self._write(
            "data/sprint09d_acceptance.json",
            json.dumps(acceptance),
        )
        with self.assertRaisesRegex(
            ReleaseValidationError,
            "Release acceptance is not PASS",
        ):
            self.service.go_no_go()

    def test_distributed_backend_tools_match_image_and_include_imports(self):
        backend = Path(__file__).resolve().parents[1]
        ignore = (backend / ".dockerignore").read_text(encoding="utf-8").splitlines()
        self.assertIn("/*.py", ignore)
        self.assertIn("scripts/*", ignore)
        included = {line.removeprefix("!scripts/") for line in ignore[ignore.index("scripts/*") + 1:]
                    if line.startswith("!scripts/")}
        self.assertEqual(included, _BACKEND_TOOLS)
        for name in sorted(included):
            module = backend / "scripts" / name
            for node in ast.walk(ast.parse(module.read_bytes())):
                if not isinstance(node, ast.ImportFrom) or not node.module:
                    continue
                if node.module == "scripts":
                    for alias in node.names:
                        self.assertIn(alias.name + ".py", included, name)
                elif node.module.startswith("scripts."):
                    self.assertIn(node.module.split(".")[1] + ".py", included, name)

    def test_published_operational_docs_reference_distributed_scripts(self):
        self._write(
            "docs/operations/ISOLATED_RUN.md",
            "Use `backend/scripts/r8_autobook.py`, `scripts/run_r8_autobook.ps1`, "
            "and `scripts/run_r8_chapter_replay.ps1`.\n",
        )
        self._write("backend/scripts/r8_autobook.py", "raise SystemExit(0)\n")
        self._write("scripts/run_r8_autobook.ps1", "Write-Output ok\n")
        self._write("scripts/run_r8_chapter_replay.ps1", "Write-Output diagnostic\n")
        files = self.service._source_files()
        packaged = set(files)
        documents = ["docs/operations/ISOLATED_RUN.md"]
        script_reference = re.compile(
            r"(?:(backend/)?scripts/)([A-Za-z0-9_.-]+\.(?:py|ps1))"
        )

        for document in documents:
            self.assertIn(document, packaged)
            content = files[document].decode("utf-8")
            for backend_prefix, name in script_reference.findall(content):
                candidates = (
                    [f"backend/scripts/{name}"]
                    if backend_prefix
                    else [f"scripts/{name}", f"backend/scripts/{name}"]
                )
                self.assertTrue(
                    any(candidate in packaged for candidate in candidates),
                    f"{document} references a script absent from the release package: {name}",
                )
        self.service._validate_documented_script_references(files)

    def test_package_rejects_missing_documented_script(self):
        self._write(
            "docs/operations/ISOLATED_RUN.md",
            "Run `scripts/run_r8_chapter_replay.ps1`.\n",
        )
        with self.assertRaisesRegex(
            ReleaseValidationError,
            "script absent from the release package",
        ):
            self.service.package(self.root / "dist")
        self.assertFalse((self.root / "dist").exists())

    def test_drill_distribution_includes_regression_sources_only(self) -> None:
        self._write("scripts/sprint11h_book_revision_multicontainer_drill.ps1", "drill\n")
        shipped = (
            "docker-compose.book-revision-drill.yml", "backend/tests/__init__.py",
            "backend/tests/book_revision_multi_container_probe.py",
            "backend/tests/llm/test_llm_core.py", "backend/tests/test_r8_autobook.py",
            "frontend/tests/briefHistory.test.js", "frontend/tests/auto-planning.test.js",
        )
        excluded = (
            "backend/tests/.tmp/test_private.py", "backend/tests/private.db",
            "backend/tests/notes.py", "backend/tests/.env", "backend/tests/llm/notes.txt",
            "frontend/tests/.tmp/demo.test.js", "frontend/tests/results.json",
        )
        for name in shipped + excluded:
            self._write(name, "fixture\n")
        result = self.service.package(self.root / "dist")
        with zipfile.ZipFile(result["artifact"]) as archive:
            names = set(archive.namelist())
        self.assertTrue(set(shipped) <= names)
        self.assertFalse(set(excluded) & names)
        for required in (
            "backend/pytest.ini", "backend/Dockerfile.test", "backend/requirements-test.lock",
            "backend/scripts/recheck_benchmark_review.py",
            "docker-compose.test-isolated.yml", "backend/tests/test_release_engineering.py",
        ):
            self.assertIn(required, names)

    def test_package_rejects_missing_drill_dependencies(self) -> None:
        for script, inputs in _DRILL_INPUTS.items():
            self._write(script, "drill\n")
            for name in inputs:
                if not (self.root / name).exists():
                    self._write(name, "fixture\n")
        for inputs in _DRILL_INPUTS.values():
            for name in inputs:
                with self.subTest(missing=name):
                    target = self.root / name
                    content = target.read_bytes()
                    target.unlink()
                    try:
                        with self.assertRaisesRegex(ReleaseValidationError, re.escape(name)):
                            self.service.package(self.root / "dist")
                        self.assertFalse((self.root / "dist").exists())
                    finally:
                        target.write_bytes(content)

    def test_package_rejects_missing_published_operation_tool(self) -> None:
        self._write(
            "docs/operations/R8_QUALITY_ACCEPTANCE.md",
            "Run `python -m scripts/missing_operational_tool.py`.\n",
        )
        with self.assertRaisesRegex(
            ReleaseValidationError, "missing_operational_tool.py"
        ):
            self.service.package(self.root / "dist")
        self.assertFalse((self.root / "dist").exists())

    def test_package_rejects_missing_module_operation_tool(self) -> None:
        self._write(
            "docs/operations/EDITION_BOOK_REVISION.md",
            "Run `python -m scripts.missing_module_tool check`.\n",
        )
        with self.assertRaisesRegex(
            ReleaseValidationError, "missing_module_tool.py"
        ):
            self.service.package(self.root / "dist")
        self.assertFalse((self.root / "dist").exists())

    def test_package_is_deterministic_scoped_and_self_verifying(self) -> None:
        self._write("data/private.db", "must-not-ship")
        shipped = (
            "backend/.env.example", "backend/scripts/r8_autobook.py",
            "backend/scripts/r8_chapter_plan_repair.py", "backend/scripts/audit_blueprint_plan_deepseek.py",
            "backend/scripts/prepare_r8_isolated_book.py", "scripts/run_r8_autobook.ps1",
            "scripts/run_r8_chapter_replay.ps1",
            "scripts/r8_brief_to_blueprint_mystery_run.py", "scripts/r8_brief_to_edition_mystery_run.py",
        )
        private = (
            "backend/.env", "backend/run_clean_book.py", "backend/scripts/revise_r8_single_book.py",
            "backend/scripts/r8_autobook.py.bak", "scripts/run_clean_book.ps1", "scripts/private.psw",
        )
        for path in shipped + private:
            self._write(path, "fixture")
        first = self.service.package(self.root / "dist-one")
        second = self.service.package(self.root / "dist-two")
        self.assertEqual(first["sha256"], second["sha256"])
        first_path = Path(first["artifact"])
        self.assertEqual(first_path.read_bytes(), Path(second["artifact"]).read_bytes())
        verified = self.service.verify(first_path)
        self.assertEqual(verified["version"], "1.2.3-alpha.4")
        with zipfile.ZipFile(first_path) as archive:
            names = set(archive.namelist())
            self.assertIn("release-manifest.json", names)
            self.assertIn("backend/app/main.py", names)
            self.assertIn("backend/.dockerignore", names)
            self.assertIn("backend/requirements.lock", names)
            self.assertIn("backend/requirements.txt", names)
            self.assertIn("frontend/index.html", names)
            self.assertIn("frontend/vite.config.js", names)
            self.assertIn("plugins/.gitkeep", names)
            self.assertIn("release-compatibility.json", names)
            self.assertIn("release-readiness.json", names)
            self.assertIn("roadmap-readiness.json", names)
            self.assertIn(".github/dependabot.yml", names)
            self.assertNotIn("data/sprint09d_acceptance.json", names)
            self.assertNotIn("data/private.db", names)
            self.assertTrue(set(shipped) <= names)
            self.assertFalse(set(private) & names)
            for folder in ("data", "backend/data", "backend/logs"):
                self.assertEqual(archive.read(folder + "/.gitkeep"), b"")
            manifest = json.loads(archive.read("release-manifest.json"))
            self.assertEqual(
                manifest["acceptance"][0]["path"],
                "data/sprint09d_acceptance.json",
            )

    def test_tampered_artifact_is_rejected(self) -> None:
        result = self.service.package(self.root / "dist")
        source = Path(result["artifact"])
        target = self.root / "tampered.zip"
        with zipfile.ZipFile(source) as original, zipfile.ZipFile(target, "w") as changed:
            for name in original.namelist():
                content = original.read(name)
                if name == "README.md":
                    content = b"tampered"
                changed.writestr(name, content)
        with self.assertRaisesRegex(ReleaseValidationError, "verification failed"):
            self.service.verify(target)

    def test_cli_validate_package_and_verify(self) -> None:
        self.assertEqual(
            release_main(
                [
                    "validate",
                    "--repo-root",
                    str(self.root),
                    "--tag",
                    "v1.2.3-alpha.4",
                ]
            ),
            0,
        )
        self.assertEqual(
            release_main(
                [
                    "go-no-go",
                    "--repo-root",
                    str(self.root),
                    "--expected-version",
                    "1.2.3-alpha.4",
                ]
            ),
            0,
        )
        output = self.root / "cli-dist"
        self.assertEqual(
            release_main(
                [
                    "package",
                    "--repo-root",
                    str(self.root),
                    "--output-dir",
                    str(output),
                ]
            ),
            0,
        )
        artifact = output / "novelforge-v1.2.3-alpha.4-source.zip"
        self.assertEqual(release_main(["verify", str(artifact)]), 0)
        self.assertEqual(
            release_main(
                [
                    "assess",
                    "--repo-root",
                    str(self.root),
                    "--operation",
                    "rollback",
                    "--other-version",
                    "1.2.3-alpha.3",
                    "--schema-version",
                    "2",
                ]
            ),
            0,
        )


if __name__ == "__main__":
    unittest.main()
