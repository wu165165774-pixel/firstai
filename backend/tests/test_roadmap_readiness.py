from __future__ import annotations

import hashlib
import io
import json
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
import zipfile
from contextlib import closing, redirect_stdout
from io import StringIO
from pathlib import Path, PurePosixPath
from typing import Any
from unittest.mock import Mock, patch

from app.book_edition.schemas import BookEdition, BookEditionChapter
from app.novel_exports.edition_blind_review import (
    create_edition_blind_review_artifacts, merge_edition_human_rating,
)
from app.novel_exports.service import NovelExportService

from app.release_engineering.roadmap_readiness import RoadmapReadinessService
from app.release_engineering.drill_source import drill_source
from app.release_engineering.cli import main as release_main
from app.release_engineering.service import ReleaseValidationError
from app.schema_migrations.contracts import AUTHORITIES
from app.schema_version import CURRENT_SCHEMA_VERSION
from app.workflows.quality_evidence import QUALITY_DIMENSIONS
from roadmap_autobook_fixture import bind_automatic_run
from scripts.r8_autobook import digest, review_prompt_hash, sealed, verify_autobook_origin


class RoadmapReadinessTests(unittest.TestCase):
    def setUp(self) -> None:
        if shutil.which("git") is None:
            self.skipTest("Git executable is unavailable in this test environment")
        self.temp = tempfile.TemporaryDirectory()
        base = Path(self.temp.name)
        self.repo = base / "repo"
        self.evidence = base / "isolated-evidence"
        self.repo.mkdir()
        self.evidence.mkdir()
        self.version = "1.1.0"
        self._write_repo("roadmap-readiness.json", json.dumps(self._contract()))
        self._write_repo("backend/app/version.py", f'APP_VERSION = "{self.version}"\n')
        self._write_repo(
            "backend/pyproject.toml",
            f"[project]\nname='fixture'\nversion='{self.version}'\n",
        )
        self._write_repo(
            "frontend/package.json",
            json.dumps({"version": self.version}),
        )
        self._write_repo(
            "frontend/package-lock.json",
            json.dumps(
                {
                    "version": self.version,
                    "lockfileVersion": 3,
                    "packages": {"": {"version": self.version}},
                }
            ),
        )
        self.commit = self._init_git()
        self._build_evidence()

    def tearDown(self) -> None:
        self.temp.cleanup()

    @staticmethod
    def _contract() -> dict[str, Any]:
        return {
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
                "required_dimensions": sorted(
                    [
                        "opening_appeal",
                        "character_credibility",
                        "causality",
                        "pacing",
                        "prose",
                        "continuity",
                        "reading_willingness",
                    ]
                ),
                "organizer_verification_required_if_provided": True,
            },
            "engineering_evidence": ["migration", "rollback", "recovery"],
            "hosted_release_required": True,
        }

    def _write_repo(self, relative: str, content: str) -> None:
        path = self.repo / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    def _init_git(self) -> str:
        def git(*arguments: str) -> str:
            result = subprocess.run(
                ["git", "-C", str(self.repo), *arguments],
                check=True,
                capture_output=True,
                text=True,
            )
            return result.stdout.strip()

        git("init", "--quiet")
        git("config", "user.name", "NovelForge readiness tests")
        git("config", "user.email", "readiness-tests@example.invalid")
        git("config", "core.autocrlf", "false")
        git("add", ".")
        git("commit", "--quiet", "-m", "readiness fixture")
        git("tag", f"v{self.version}")
        git(
            "remote",
            "add",
            "origin",
            "https://github.com/novelforge-readiness/fixture.git",
        )
        return git("rev-parse", "HEAD")

    def _put_bytes(self, relative: str, content: bytes) -> dict[str, str]:
        path = self.evidence / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return {
            "path": relative,
            "sha256": hashlib.sha256(content).hexdigest(),
        }

    def _put_json(self, relative: str, value: dict[str, Any]) -> dict[str, str]:
        content = (json.dumps(value, ensure_ascii=False, sort_keys=True) + "\n").encode()
        return self._put_bytes(relative, content)

    def _workflows(self, chapters):
        self.workflow_path = self.evidence / "workflow_runs.db"
        scores = dict.fromkeys(QUALITY_DIMENSIONS, 85.0)
        primary = {k: v for k, v in scores.items() if k not in {"emotion", "originality"}}
        review = dict(approved=True, summary="逐章通过", scores=primary, issues=[])
        panel = dict(decision="pass", quality_vector=scores, hard_gate_failures=[])
        with closing(sqlite3.connect(self.workflow_path)) as db, db:
            db.execute("""CREATE TABLE workflow_runs(run_id, novel_id, user_id, execution_status,
                       workflow_status, quality_gate_passed, result_json, latest_content,
                       parent_run_id, root_run_id, request_json, workflow_type, error)""")
            db.execute("CREATE TABLE workflow_chapter_versions(version_id, run_id, content, content_hash)")
            for c in chapters:
                reply = json.dumps(review, ensure_ascii=False)
                raw = dict(status="completed", quality_gate_passed=True, final_content=c.content,
                           review_report=review, review_history=[review], quality_scores=primary,
                           review_raw=reply, review_raw_history=[reply], quality_score_history=[primary],
                           committee_report=panel, committee_history=[panel],
                           metadata=dict(chapter_plan_id=c.chapter_plan_id, chapter_plan_revision=1),
                           draft=c.content, workflow_steps=[
                               dict(stage="draft", agent="chapter", content=c.content, success=True,
                                    provider="deepseek", model="deepseek-test"),
                               dict(stage="review", agent="reviewer", content=reply, success=True,
                                    provider="deepseek", model="deepseek-test", finish_reason="stop",
                                    metadata={"review_evidence_audit": {
                                        "content_sha256": c.content_hash, "issues": [], "gate_reasons": [],
                                    }}),
                           ])
                db.execute("INSERT INTO workflow_runs VALUES(?,?,?,?,?,?,?,?,NULL,NULL,NULL,'chapter_production',NULL)",
                           (c.source_workflow_run_id, "novel-1", "owner", "succeeded",
                            "completed", 1, json.dumps(raw), c.content))
                db.execute("INSERT INTO workflow_chapter_versions VALUES(?,?,?,?)",
                           (c.source_workflow_version_id, c.source_workflow_run_id, c.content, c.content_hash))
        return scores

    def _build_evidence(self) -> None:
        chapters = []
        for number in range(1, 21):
            content = f"第{number:02d}章" + "文" * 3996
            chapters.append(BookEditionChapter(
                chapter_number=number, title=f"题目{number}", chapter_plan_id=f"plan-{number}",
                chapter_plan_revision=1, arc_id="arc-1", arc_revision=1,
                manuscript_chapter_id=f"chapter-{number}", manuscript_revision=2,
                content=content, content_hash=hashlib.sha256(content.encode()).hexdigest(),
                source_workflow_run_id=f"run-{number}", source_workflow_version_id=f"version-{number}",
            ))
        vector = self._workflows(chapters)
        review = dict(
            status="pass", novel_id="novel-1", project_revision=1, story_bible_revision=1,
            novel_plan_revision=1, snapshot_token="snapshot-1", generated_at="2026-01-01T00:00:00Z",
            story_state=dict(status="available", plan_revision=1, snapshot_revision=20,
                             through_chapter=20, as_of_chapter=20),
            summary=dict(planned_chapters=20, accepted_chapters=20, completion_ratio=1,
                         planned_word_count=80000, accepted_word_count=80000, quality_vector=vector,
                         quality_evaluated_chapters=20),
            chapters=[dict(
                chapter_number=c.chapter_number, title=c.title, chapter_plan_id=c.chapter_plan_id,
                chapter_plan_revision=1, arc_id=c.arc_id, volume_number=1, arc_number=1,
                manuscript_chapter_id=c.manuscript_chapter_id, accepted_revision=c.manuscript_revision,
                accepted=True, target_word_count=4000, actual_word_count=4000, quality_vector=vector,
                workflow_status="completed", committee_decision="pass",
            ) for c in chapters],
        )
        book = BookEdition(
            novel_id="novel-1", edition_id="edition-1", edition_number=1, title="试读本",
            status="frozen", review_status="pass", snapshot_token="snapshot-1", project_revision=1,
            story_bible_revision=1, novel_plan_revision=1, chapter_count=len(chapters), chapters=chapters, review=review,
            created_at="2026-01-01T00:00:00Z", updated_at="2026-01-01T00:00:00Z",
        )
        book._payload_digest_version = 11
        exporter = NovelExportService(novel_service=Mock(), manuscript_service=Mock(), edition_storage=Mock())
        exporter.edition_storage.get.return_value = book
        exports = {}
        for kind in ("zip", "docx", "epub"):
            bundle = (exporter.export_edition(book.novel_id, book.edition_id) if kind == "zip"
                      else exporter.export_edition_format(book.novel_id, book.edition_id, kind))
            exports[kind] = {
                **self._put_bytes(f"edition/book.{kind}", bundle.content), "filename": bundle.filename,
                "byte_length": len(bundle.content), "file_count": bundle.file_count,
                "manifest_sha256": bundle.manifest_sha256, "accepted_chapter_count": len(chapters),
            }
        sample_id = "a" * 32
        packet, mapping = create_edition_blind_review_artifacts(book, sample_id=sample_id)
        packet_ref = self._put_bytes("blind-review/reader_packet.zip", packet)
        identity = mapping["edition"]
        snapshot_hash = mapping["edition_snapshot_sha256"]
        mapping_ref = self._put_json("blind-review/organizer_mapping.json", mapping)
        run = {
            "result": "pass",
            "user_id": "owner",
            "run_binding": {"storage_paths": {"NOVELFORGE_WORKFLOW_DB_PATH": str(self.workflow_path)}},
            "workflow": {
                "provider": "deepseek",
                "model": "deepseek-test",
                "effective_model": "deepseek-test",
            },
            "brief": {"ready_for_outline": True, "target_word_count": 80000},
            "blueprint_source": {
                "story_bible_model": "deepseek-test",
                "novel_plan_model": "deepseek-test",
            },
            "blueprint": {"chapter_count": 20},
            "novel_id": book.novel_id,
            "accepted_chapters": [{
                "chapter_number": item.chapter_number, "accepted_revision": item.manuscript_revision,
                "manuscript_chapter_id": item.manuscript_chapter_id, "content_sha256": item.content_hash,
                "workflow_run_id": item.source_workflow_run_id, "story_state_projection_status": "no_change",
                "fact_projection_status": "completed",
            } for item in chapters],
            "book_review": {
                "snapshot_token": book.snapshot_token,
                "status": "pass",
                "planned_chapters": 20,
                "accepted_chapters": 20,
                "accepted_word_count": 80000,
                "blocking_findings": 0,
                "quality_vector": vector,
                "duplicate_chapter_pairs": [],
            },
            "edition": {
                "edition_id": "edition-1",
                "edition_number": book.edition_number,
                "snapshot_token": book.snapshot_token,
                "status": "frozen",
                "chapter_count": 20,
            },
            "exports": exports,
            "human_blind_review": {
                "status": "pending_reader",
                "blind_sample_id": sample_id,
                "edition_snapshot_sha256": snapshot_hash,
                "reader_packet_path": str(self.evidence / "blind-review/reader_packet.zip"),
                "reader_packet_sha256": packet_ref["sha256"],
                "organizer_mapping_path": str(
                    self.evidence / "blind-review/organizer_mapping.json"
                ),
                "organizer_mapping_sha256": mapping_ref["sha256"],
            },
        }
        bind_automatic_run(self.evidence, run, chapters, vector)
        self.refs: dict[str, dict[str, str]] = {
            "book_run": self._put_json("book-run.json", run),
        }

        dimensions = {
            name: 82.0
            for name in self._contract()["human_review"]["required_dimensions"]
        }
        rating = {
            "schema_version": "r8_full_book_human_rating_v1",
            "protocol_version": "r8_full_book_quality_acceptance_v1",
            "sample_id": sample_id,
            "reviewer_id": "reader-opaque-id",
            "read_complete": True,
            "independent_reader_attested": True,
            "overall_score": 84.0,
            "dimensions": dimensions,
            "blocking_findings": [],
            "notes": "",
        }
        merged = merge_edition_human_rating(packet_bytes=packet, mapping=mapping, rating_payload=rating)
        rating_hash = merged["human_rating_sha256"]
        self.refs["merged_review"] = self._put_json("human/merged-review.json", merged)
        organizer = {
            "format": "novelforge-roadmap-human-review-verification",
            "format_version": 1,
            "roadmap": "2.1",
            "source_commit": self.commit,
            "edition_id": "edition-1",
            "edition_snapshot_sha256": snapshot_hash,
            "reader_packet_sha256": packet_ref["sha256"],
            "human_rating_sha256": rating_hash,
            "independent_reader_confirmed": True,
            "full_book_read_confirmed": True,
            "blocking_findings_adjudicated_clear": True,
            "result": "PASS",
        }
        self.refs["organizer_verification"] = self._put_json(
            "human/organizer-verification.json", organizer
        )

        names = [a.key for a in AUTHORITIES]
        current = [
            dict(authority=a.key, database=a.filename, current_version=CURRENT_SCHEMA_VERSION,
                 target_version=CURRENT_SCHEMA_VERSION, state="current", contract_valid=True,
                 ledger_valid=True, detail=None) for a in AUTHORITIES
        ]
        before = {
            "target_version": CURRENT_SCHEMA_VERSION, "ready": False,
            "authorities": [
                dict(row, current_version=0, state="upgrade_required") if i < 2 else row
                for i, row in enumerate(current)
            ],
        }
        backup_id = "before-migration"
        migration = {
            "before": before,
            "source_commit": self.commit,
            "production_written": False,
            "source_files_unchanged": True,
            "upgrade": {
                "target_version": CURRENT_SCHEMA_VERSION,
                "backup_id": backup_id, "upgraded": names[:2],
                "already_current": names[2:], "authorities": current,
            },
            "idempotent_repeat": {
                "target_version": CURRENT_SCHEMA_VERSION, "backup_id": backup_id,
                "upgraded": [], "already_current": names, "authorities": current,
            },
            "existing_rows_preserved": True,
        }
        rollback = {
            "source_commit": self.commit,
            "production_written": False,
            "source_files_unchanged": True,
            "dry_run": False,
            "restored_files": 9,
            "manifest_hashes_equal": True,
            "rebuild_required": [],
            "backup_id": backup_id, "original_versions": before,
            "backup_reverified": {"valid": True, "backup_id": backup_id,
                                  "checked_files": 9, "rebuild_required": []},
        }
        recovery = {
            "source_commit": self.commit,
            "result": "PASS",
            "production_written": False,
            "source_files_unchanged": True,
            "text_model_calls": 0,
            "restored_runtime_stopped": True,
            "schema_target": CURRENT_SCHEMA_VERSION, "restored_blueprint_run_id": "run-1",
            "source_files": 10, "current_backup_files": 10, "legacy_backup_files": 9,
        }
        source = drill_source(self.repo / "backend")
        self.assertEqual(source["source_commit"], self.commit)
        for record in (migration, rollback, recovery):
            record.update(source, source_snapshot_sha256="e"*64)
        self.refs["migration"] = self._put_json("engineering/migration.json", migration)
        self.refs["rollback"] = self._put_json("engineering/rollback.json", rollback)
        self.refs["recovery"] = self._put_json("engineering/recovery.json", recovery)
        hosted_repository = "novelforge-readiness/fixture"
        release_tag = f"v{self.version}"
        release_url = (
            f"https://github.com/{hosted_repository}/releases/tag/{release_tag}"
        )
        source_asset = f"novelforge-{release_tag}-source.zip"
        image_asset = f"novelforge-{release_tag}-images.tar.gz"
        source_digest = hashlib.sha256(b"hosted-source-zip").hexdigest()
        image_digest = hashlib.sha256(b"hosted-images-tarball").hexdigest()
        checksum_bytes = (
            f"{source_digest}  {source_asset}\n"
            f"{image_digest}  {image_asset}\n"
        ).encode("ascii")
        checksum_digest = hashlib.sha256(checksum_bytes).hexdigest()
        hosted_assets = [
            {
                "name": source_asset,
                "bytes": 100,
                "sha256": source_digest,
                "download_url": (
                    f"https://github.com/{hosted_repository}/releases/download/"
                    f"{release_tag}/{source_asset}"
                ),
            },
            {
                "name": image_asset,
                "bytes": 200,
                "sha256": image_digest,
                "download_url": (
                    f"https://github.com/{hosted_repository}/releases/download/"
                    f"{release_tag}/{image_asset}"
                ),
            },
            {
                "name": "SHA256SUMS",
                "bytes": len(checksum_bytes),
                "sha256": checksum_digest,
                "download_url": (
                    f"https://github.com/{hosted_repository}/releases/download/"
                    f"{release_tag}/SHA256SUMS"
                ),
            },
        ]
        self.github_run_records = {
            123: {
                "id": 123,
                "path": ".github/workflows/ci.yml",
                "head_sha": self.commit,
                "head_branch": "master",
                "status": "completed",
                "conclusion": "success",
                "event": "push",
                "repository": {"full_name": hosted_repository},
            },
            124: {
                "id": 124,
                "path": ".github/workflows/release.yml",
                "head_sha": self.commit,
                "head_branch": release_tag,
                "status": "completed",
                "conclusion": "success",
                "event": "push",
                "repository": {"full_name": hosted_repository},
            },
        }
        self.github_release_record = {
            "id": 700,
            "tag_name": release_tag,
            "html_url": release_url,
            "draft": False,
            "prerelease": False,
            "assets": [
                {
                    "name": asset["name"],
                    "state": "uploaded",
                    "size": asset["bytes"],
                    "digest": f"sha256:{asset['sha256']}",
                    "browser_download_url": asset["download_url"],
                }
                for asset in hosted_assets
            ],
        }
        self.github_checksum_bytes = checksum_bytes
        release = {
            "version": self.version,
            "result": "PASS",
            "automation": {
                "hosted_ci_executed": True,
                "hosted_release_executed": True,
                "hosted_ci_run_id": 123,
                "hosted_release_run_id": 124,
                "hosted_ci_commit": self.commit,
                "hosted_release_tag_commit": self.commit,
                "hosted_release_url": release_url,
            },
            "hosted_assets": hosted_assets,
        }
        self.refs["release"] = self._put_json("release/acceptance.json", release)
        self._write_manifest()

    def _write_manifest(self) -> None:
        manifest = {
            "format": "novelforge-roadmap-completion-evidence",
            "format_version": 2,
            "roadmap": "2.1",
            "source_commit": self.commit,
            "book_run": self.refs["book_run"],
            "human_review": {
                "status": "provided",
                "merged_review": self.refs["merged_review"],
                "organizer_verification": self.refs["organizer_verification"],
            },
            "engineering": {
                "migration": self.refs["migration"],
                "rollback": self.refs["rollback"],
                "recovery": self.refs["recovery"],
            },
            "release": self.refs["release"],
        }
        path = self.evidence / "roadmap-2.1-acceptance.json"
        path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    def _service(self) -> RoadmapReadinessService:
        return RoadmapReadinessService(self.repo, self.evidence)

    def _github_json(self, url: str) -> dict[str, Any]:
        if "/git/ref/tags/" in url:
            return {"object": {"type": "commit", "sha": self.commit}}
        if "/actions/runs/" in url:
            run_id = int(url.rsplit("/", 1)[1])
            return self.github_run_records[run_id]
        if "/releases/tags/" in url:
            return self.github_release_record
        raise AssertionError(f"Unexpected GitHub API URL: {url}")

    def _github_asset(self, _url: str) -> bytes:
        return self.github_checksum_bytes

    @staticmethod
    def _github_api_unavailable(_url: str) -> dict[str, Any]:
        raise ReleaseValidationError("Hosted release API lookup failed.")

    def _mock_github(self):
        return (
            patch.object(
                RoadmapReadinessService,
                "_fetch_github_json",
                new=staticmethod(self._github_json),
            ),
            patch.object(
                RoadmapReadinessService,
                "_fetch_github_asset",
                new=staticmethod(self._github_asset),
            ),
        )

    def _assemble_fixture(self):
        path = self.evidence / "roadmap-2.1-acceptance.json"
        path.unlink()
        shutil.copyfile(self.evidence / self.refs["recovery"]["path"], self.evidence / "engineering/result.json")
        args = ["roadmap-assemble", "--repo-root", str(self.repo), "--commit", self.commit,
                "--evidence-root", str(self.evidence), "--book-run", "book-run.json",
                "--drill-dir", "engineering"]
        return path, args

    def test_user_waiver_skips_only_human_rating_and_remains_explicit(self):
        manifest_path = self.evidence / "roadmap-2.1-acceptance.json"
        manifest = json.loads(manifest_path.read_bytes())
        manifest["human_review"] = {
            "status": "waived_by_user",
            "waiver": "project_owner_opt_out",
        }
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False) + "\n", encoding="utf-8")
        json_patch, asset_patch = self._mock_github()
        with json_patch, asset_patch:
            result = self._service().go_no_go()
        self.assertEqual(result["decision"], "go")
        self.assertEqual(result["human_review"], {
            "status": "waived_by_user",
            "evaluated": False,
            "waiver": "project_owner_opt_out",
        })
        self.assertTrue(result["automation"]["verified"])
        self.assertEqual(result["machine_review"]["verified_chapters"], 20)
        self.assertEqual(result["machine_review"]["minimum_chapter_overall"], 85)

    def test_manifest_waiver_cannot_omit_other_required_evidence(self):
        manifest_path = self.evidence / "roadmap-2.1-acceptance.json"
        manifest = json.loads(manifest_path.read_bytes())
        manifest["human_review"] = {
            "status": "waived_by_user",
            "waiver": "project_owner_opt_out",
        }
        manifest["engineering"].pop("rollback")
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False) + "\n", encoding="utf-8")
        with self.assertRaisesRegex(ReleaseValidationError, "Migration/rollback/recovery"):
            self._service().go_no_go()

    def test_assemble_replays_all_checks_then_atomically_publishes_only_the_manifest(self):
        path, args = self._assemble_fixture()
        before = {p: p.read_bytes() for p in self.evidence.rglob("*") if p.is_file()}
        json_patch, asset_patch = self._mock_github()
        out = StringIO()
        with json_patch, asset_patch, redirect_stdout(out):
            self.assertEqual(release_main(args), 0, out.getvalue())
            self.assertEqual(self._service().go_no_go()["decision"], "go")
        record = json.loads(out.getvalue())
        self.assertEqual(record["result"], "assembled")
        self.assertEqual(record["sha256"], hashlib.sha256(path.read_bytes()).hexdigest())
        manifest = json.loads(path.read_bytes())
        self.assertEqual(manifest["engineering"]["recovery"],
                         {**self.refs["recovery"], "path": "engineering/result.json"})
        self.assertEqual(manifest["human_review"], {
            "status": "waived_by_user",
            "waiver": "project_owner_opt_out",
        })
        self.assertEqual(manifest["source_commit"], self.commit)
        before[path] = path.read_bytes()
        with redirect_stdout(StringIO()), patch("urllib.request.urlopen", side_effect=AssertionError):
            self.assertEqual(release_main(args), 1)
        self.assertEqual(before, {p: p.read_bytes() for p in self.evidence.rglob("*") if p.is_file()})

    def test_assemble_lists_missing_inputs_and_rejects_rehearsal_or_outside_files(self):
        path, args = self._assemble_fixture()
        out = StringIO()
        with redirect_stdout(out), patch("urllib.request.urlopen", side_effect=AssertionError):
            self.assertEqual(release_main(args + [
                "--merged-review", "missing",
                "--organizer-verification", self.refs["organizer_verification"]["path"],
                "--release", str(self.repo / "roadmap-readiness.json"),
            ]), 1)
        error = json.loads(out.getvalue())["error"]
        self.assertIn("merged_review", error)
        self.assertIn("release", error)
        self.assertFalse(path.exists())
        result = self.evidence / "engineering/result.json"
        doc = json.loads(result.read_bytes())
        result.write_text(json.dumps(dict(doc, rehearsal_only=True)), encoding="utf-8")
        with redirect_stdout(StringIO()), patch("urllib.request.urlopen", side_effect=AssertionError):
            self.assertEqual(release_main(args), 1)
        self.assertFalse(path.exists())

    def test_assemble_refuses_changed_input_during_remote_validation(self):
        path, args = self._assemble_fixture()
        args += ["--merged-review", self.refs["merged_review"]["path"],
                 "--organizer-verification", self.refs["organizer_verification"]["path"]]
        original = self.evidence / self.refs["merged_review"]["path"]

        def change_file(url):
            original.write_bytes(original.read_bytes() + b" ")
            return self._github_asset(url)

        json_patch, _ = self._mock_github()
        out = StringIO()
        with json_patch, redirect_stdout(out), patch.object(
            RoadmapReadinessService, "_fetch_github_asset", new=staticmethod(change_file),
        ):
            self.assertEqual(release_main(args), 1)
        self.assertIn("SHA-256 does not match", json.loads(out.getvalue())["error"])
        self.assertFalse(path.exists())

    def test_assemble_refuses_a_racing_manifest_and_does_not_write_on_github_failure(self):
        path, args = self._assemble_fixture()
        with redirect_stdout(StringIO()), patch.object(
            RoadmapReadinessService, "_fetch_github_json", new=staticmethod(self._github_api_unavailable),
        ):
            self.assertEqual(release_main(args), 1)
        self.assertFalse(path.exists())

        def create_racing_file(url):
            path.write_bytes(b"prior record")
            return self._github_asset(url)

        json_patch, _ = self._mock_github()
        with json_patch, redirect_stdout(StringIO()), patch.object(
            RoadmapReadinessService, "_fetch_github_asset", new=staticmethod(create_racing_file),
        ):
            self.assertEqual(release_main(args), 1)
        self.assertEqual(path.read_bytes(), b"prior record")

    def test_complete_roadmap_evidence_passes_only_for_exact_tagged_commit(self) -> None:
        json_patch, asset_patch = self._mock_github()
        with json_patch, asset_patch:
            result = self._service().go_no_go()
            self.assertEqual(result["decision"], "go")
            self.assertEqual(result["brief_to_edition"]["word_count"], 80000)
            self.assertEqual(result["brief_to_edition"]["provider"], "deepseek")
            self.assertTrue(result["automation"]["verified"])
            self.assertEqual(result["machine_review"]["verified_auto_acceptances"], 20)
            self.assertEqual(result["human_review"]["blocking_findings"], 0)
            self.assertEqual(
                result["hosted_release"]["repository"],
                "novelforge-readiness/fixture",
            )
            with redirect_stdout(StringIO()):
                self.assertEqual(
                    release_main(
                        [
                            "roadmap-go-no-go",
                            "--repo-root",
                            str(self.repo),
                            "--evidence-root",
                            str(self.evidence),
                        ]
                    ),
                    0,
                )

    def test_release_evidence_collector_writes_only_github_verified_facts(self) -> None:
        collection_root = self.repo.parent / "collected-evidence"
        collection_root.mkdir()
        json_patch, asset_patch = self._mock_github()
        output = StringIO()
        with json_patch, asset_patch, redirect_stdout(output):
            result = release_main(
                [
                    "roadmap-collect-release",
                    "--repo-root",
                    str(self.repo),
                    "--evidence-root",
                    str(collection_root),
                    "--commit",
                    self.commit,
                    "--ci-run-id",
                    "123",
                    "--release-run-id",
                    "124",
                ]
            )
        self.assertEqual(result, 0)
        collected = json.loads(
            (collection_root / "release" / "acceptance.json").read_text(
                encoding="utf-8"
            )
        )
        expected = json.loads(
            (self.evidence / self.refs["release"]["path"]).read_text(
                encoding="utf-8"
            )
        )
        collected["hosted_assets"] = sorted(
            collected["hosted_assets"], key=lambda item: item["name"]
        )
        expected["hosted_assets"] = sorted(
            expected["hosted_assets"], key=lambda item: item["name"]
        )
        self.assertEqual(collected, expected)
        command_result = json.loads(output.getvalue())
        self.assertEqual(command_result["result"], "collected")
        self.assertEqual(command_result["path"], "release/acceptance.json")
        self.assertEqual(
            command_result["sha256"],
            hashlib.sha256(
                (collection_root / "release" / "acceptance.json").read_bytes()
            ).hexdigest(),
        )

    def test_release_evidence_collector_refuses_overwrite(self) -> None:
        collection_root = self.repo.parent / "collected-evidence"
        output_path = collection_root / "release" / "acceptance.json"
        output_path.parent.mkdir(parents=True)
        output_path.write_text("keep me\n", encoding="utf-8")
        with redirect_stdout(StringIO()):
            result = release_main(
                [
                    "roadmap-collect-release",
                    "--repo-root",
                    str(self.repo),
                    "--evidence-root",
                    str(collection_root),
                    "--commit",
                    self.commit,
                    "--ci-run-id",
                    "123",
                    "--release-run-id",
                    "124",
                ]
            )
        self.assertEqual(result, 1)
        self.assertEqual(output_path.read_text(encoding="utf-8"), "keep me\n")

    def test_release_evidence_collector_requires_clean_tagged_checkout(self) -> None:
        (self.repo / "untracked-evidence.txt").write_text("preserve\n")
        collection_root = self.repo.parent / "collected-evidence"
        collection_root.mkdir()
        with redirect_stdout(StringIO()):
            result = release_main(
                [
                    "roadmap-collect-release",
                    "--repo-root",
                    str(self.repo),
                    "--evidence-root",
                    str(collection_root),
                    "--commit",
                    self.commit,
                    "--ci-run-id",
                    "123",
                    "--release-run-id",
                    "124",
                ]
            )
        self.assertEqual(result, 1)
        self.assertFalse((collection_root / "release" / "acceptance.json").exists())

    def test_release_evidence_collector_fails_closed_on_github_outage(self) -> None:
        collection_root = self.repo.parent / "collected-evidence"
        collection_root.mkdir()
        with patch.object(
            RoadmapReadinessService,
            "_fetch_github_json",
            new=staticmethod(self._github_api_unavailable),
        ), redirect_stdout(StringIO()):
            result = release_main(
                [
                    "roadmap-collect-release",
                    "--repo-root",
                    str(self.repo),
                    "--evidence-root",
                    str(collection_root),
                    "--commit",
                    self.commit,
                    "--ci-run-id",
                    "123",
                    "--release-run-id",
                    "124",
                ]
            )
        self.assertEqual(result, 1)
        self.assertFalse((collection_root / "release" / "acceptance.json").exists())

    def test_hosted_ci_must_be_the_successful_workflow_for_source_commit(self) -> None:
        self.github_run_records[123]["head_sha"] = "0" * 40
        json_patch, asset_patch = self._mock_github()
        with json_patch, asset_patch:
            with self.assertRaisesRegex(ReleaseValidationError, "workflow run"):
                self._service().go_no_go()

    def test_hosted_release_asset_digest_must_match_github(self) -> None:
        self.github_release_record["assets"][0]["digest"] = "sha256:" + "0" * 64
        json_patch, asset_patch = self._mock_github()
        with json_patch, asset_patch:
            with self.assertRaisesRegex(ReleaseValidationError, "asset metadata or SHA-256"):
                self._service().go_no_go()

    def test_hosted_checksums_must_match_published_source_and_images(self) -> None:
        self.github_checksum_bytes = b"0" * 64 + b"  novelforge-v1.1.0-source.zip\n"
        json_patch, asset_patch = self._mock_github()
        with json_patch, asset_patch:
            with self.assertRaisesRegex(ReleaseValidationError, "SHA256SUMS"):
                self._service().go_no_go()

    def test_downloaded_checksum_asset_must_match_github_digest(self) -> None:
        self.github_checksum_bytes = b"tampered checksum bytes\n"
        json_patch, asset_patch = self._mock_github()
        with json_patch, asset_patch:
            with self.assertRaisesRegex(ReleaseValidationError, "GitHub's asset digest"):
                self._service().go_no_go()

    def test_hosted_release_url_must_match_origin_repository_and_tag(self) -> None:
        release_ref = self.refs["release"]
        release = json.loads(
            (self.evidence / release_ref["path"]).read_text(encoding="utf-8")
        )
        release["automation"]["hosted_release_url"] = (
            "https://example.invalid/releases/v1.1.0"
        )
        self.refs["release"] = self._put_json(release_ref["path"], release)
        self._write_manifest()
        json_patch, asset_patch = self._mock_github()
        with json_patch, asset_patch:
            with self.assertRaisesRegex(ReleaseValidationError, "does not identify"):
                self._service().go_no_go()

    def test_hosted_tag_must_resolve_to_release_commit(self) -> None:
        json_patch, asset_patch = self._mock_github()
        with json_patch, asset_patch:
            with patch.object(
                RoadmapReadinessService,
                "_fetch_github_json",
                new=staticmethod(
                    lambda url: (
                        {"object": {"type": "commit", "sha": "0" * 40}}
                        if "/git/ref/tags/" in url
                        else self._github_json(url)
                    )
                ),
            ):
                with self.assertRaisesRegex(ReleaseValidationError, "Git tag"):
                    self._service().go_no_go()

    def test_github_api_outage_fails_closed(self) -> None:
        with patch.object(
            RoadmapReadinessService,
            "_fetch_github_json",
            new=staticmethod(self._github_api_unavailable),
        ):
            with self.assertRaisesRegex(ReleaseValidationError, "API lookup failed"):
                self._service().go_no_go()

    def test_book_only_check_is_offline_and_does_not_replace_release(self) -> None:
        (self.evidence / "roadmap-2.1-acceptance.json").unlink()
        self._write_repo("new-work.md", "local work")
        initial = {p.relative_to(self.evidence): p.read_bytes()
                   for p in self.evidence.rglob("*") if p.is_file()}
        out = StringIO()
        with redirect_stdout(out), patch("urllib.request.urlopen", side_effect=AssertionError):
            code = release_main([
                "roadmap-check-book", "--repo-root", str(self.repo),
                "--evidence-root", str(self.evidence), "--book-run", "book-run.json",
            ])
        self.assertEqual(code, 0, out.getvalue())
        check = json.loads(out.getvalue())
        self.assertEqual(check["scope"], "book_only")
        self.assertEqual(check["book_run"], self.refs["book_run"])
        self.assertEqual(check["word_count"], 80000)
        self.assertEqual(check["machine_review"]["verified_chapters"], 20)
        breakdown = check["machine_review"]["chapter_scores"]
        self.assertEqual(check["machine_review"]["word_count_delta"], 0)
        self.assertEqual(check["machine_review"]["story_state"]["through_chapter"], 20)
        self.assertEqual(check["machine_review"]["planning_coverage"],
                         {"covered": 0, "requirements": 0, "coverage_rate": None})
        self.assertEqual(check["machine_review"]["compared_chapter_pairs"], 190)
        self.assertEqual(check["machine_review"]["duplicate_chapter_pair_rate"], 0.0)
        closure = check["machine_review"]["narrative_closure"]
        self.assertTrue(closure["plan_reconstructed"])
        self.assertEqual(closure["verified_deltas"], 2)
        self.assertEqual(closure["threads"], dict(planned=1, resolved=1, outstanding=0,
                                                  abandoned=0, fulfillment_rate=1.0))
        self.assertIsNone(closure["foreshadows"]["fulfillment_rate"])
        self.assertEqual(check["machine_review"]["automatic_attempts"]["workflows"], 20)
        self.assertEqual(check["machine_review"]["planning_origin"], "automatic")
        self.assertEqual(check["automation"], dict(verified=True, recovery_recorded=False, blockers=[]))
        self.assertEqual([s["chapter_number"] for s in breakdown], list(range(1, 21)))
        self.assertTrue(all(s["quality_vector"]["overall"] == 85 for s in breakdown))
        self.assertEqual(check["machine_review"]["minimum_chapter_overall"], 85)
        self.assertEqual(check["human_review"], "not_evaluated")
        self.assertEqual(check["release_decision"], "pending")
        self.assertNotIn("decision", check)
        self.assertEqual(initial, {p.relative_to(self.evidence): p.read_bytes()
                                  for p in self.evidence.rglob("*") if p.is_file()})
        with self.assertRaisesRegex(ReleaseValidationError, "acceptance manifest"):
            self._service().go_no_go()

    def test_offline_rating_check_replays_before_organizer_without_certifying_readers(self):
        (self.evidence / "roadmap-2.1-acceptance.json").unlink()
        (self.evidence / self.refs["organizer_verification"]["path"]).unlink()
        self._write_repo("local.md", "before release")
        initial = {p: p.read_bytes() for p in self.evidence.rglob("*") if p.is_file()}
        out = StringIO()
        with redirect_stdout(out), patch("urllib.request.urlopen", side_effect=AssertionError):
            code = release_main([
                "roadmap-check-book", "--repo-root", str(self.repo), "--evidence-root", str(self.evidence),
                "--book-run", "book-run.json", "--merged-review", self.refs["merged_review"]["path"],
            ])
        self.assertEqual(code, 0, out.getvalue())
        result = json.loads(out.getvalue())
        self.assertEqual(result["scope"], "book_and_rating")
        self.assertEqual(result["merged_review"], self.refs["merged_review"])
        self.assertEqual(result["human_review"]["minimum_dimension_score"], 82.0)
        self.assertFalse(result["human_review"]["organizer_verified"])
        self.assertIn("pending_organizer", result["human_review"]["status"])
        self.assertNotIn("reader-opaque-id", out.getvalue())
        self.assertEqual(result["release_decision"], "pending")
        self.assertNotIn("decision", result)
        self.assertEqual(initial, {p: p.read_bytes() for p in self.evidence.rglob("*") if p.is_file()})
        for missing in ("human/not-received.json", "../repo/local.md", ""):
            with self.subTest(missing), self.assertRaises(ReleaseValidationError):
                self._service().check_book("book-run.json", merged_review=missing)

    def test_book_check_rejects_incomplete_or_outside_runs(self) -> None:
        self._put_json("running.json", {"checkpoint_status": "running"})
        for name in ("running.json", str(self.repo / "roadmap-readiness.json")):
            with self.subTest(name=name), self.assertRaises(ReleaseValidationError):
                self._service().check_book(name)

    def test_valid_quoted_concern_still_needs_organizer_adjudication(self):
        path = self.refs["merged_review"]["path"]
        rating = json.loads((self.evidence / path).read_bytes())["human_rating"]
        rating["blocking_findings"] = [dict(
            chapter_number=1, excerpt="第01章" + "文" * 16, reader_reason="此处有待组织者裁定的连续性疑问。",
        )]
        merged = merge_edition_human_rating(
            packet_bytes=(self.evidence / "blind-review/reader_packet.zip").read_bytes(),
            mapping=json.loads((self.evidence / "blind-review/organizer_mapping.json").read_bytes()),
            rating_payload=rating,
        )
        self._put_json(path, merged)
        result = self._service().check_book("book-run.json", merged_review=path)
        self.assertEqual(result["human_review"]["blocking_findings"], 1)
        self.assertFalse(result["human_review"]["organizer_verified"])
        self.assertEqual(result["release_decision"], "pending")

    def test_model_review_uses_only_verified_reader_chapters(self):
        from scripts.audit_edition_continuity_deepseek import verified_text
        checked, chapters = verified_text(self._service(), "book-run.json")
        self.assertEqual(checked["book_run"], self.refs["book_run"])
        self.assertEqual(chapters, [f"第{i:02d}章" + "文" * 3996 for i in range(1, 21)])
        (self.evidence / "blind-review/reader_packet.zip").write_bytes(b"changed")
        with self.assertRaises(ReleaseValidationError):
            verified_text(self._service(), "book-run.json")

    def test_advisory_review_replays_offline_without_changing_acceptance(self):
        from app.llm.schemas import ChatResponse
        from scripts.audit_edition_continuity_deepseek import PROMPT, assess, indexed_text, verified_text

        service = self._service()
        checked, chapters = verified_text(service, "book-run.json")
        text, index = indexed_text(chapters)
        raw = json.dumps({"coverage": list(index), "findings": []})
        model = "deepseek-test"
        reply = ChatResponse(model=model, provider="deepseek", finish_reason="stop", content=raw)
        record = {
            "schema_version": 2, "scope": "model_advisory_only", "book": checked,
            "system_prompt": PROMPT, "input_sha256": hashlib.sha256(text.encode()).hexdigest(),
            "requested_model": model, "reasoning_effort": "none", "max_tokens": 12000,
            "human_review": False, "authoritative_persisted": False,
            **assess(reply, chapters, model, index),
        }
        ref = self._put_json("audits/review.json", record)
        out = StringIO()
        with redirect_stdout(out), patch("urllib.request.urlopen", side_effect=AssertionError):
            code = release_main([
                "roadmap-check-book", "--repo-root", str(self.repo),
                "--evidence-root", str(self.evidence), "--book-run", "book-run.json",
                "--continuity-audit", ref["path"],
            ])
        self.assertEqual(code, 0, out.getvalue())
        result = json.loads(out.getvalue())
        summary, = result.pop("continuity_audits")
        self.assertEqual(result, checked)
        self.assertEqual(summary["record"], ref)
        self.assertEqual(summary["chapters_verified"], 20)
        self.assertEqual(summary["findings"], 0)
        self.assertEqual(summary["model_calls_during_replay"], 0)
        self.assertNotIn("文" * 8, out.getvalue())
        with self.assertRaisesRegex(ReleaseValidationError, "Repeated continuity"):
            service.check_book("book-run.json", continuity_audits=[ref["path"], ref["path"]])
        self._put_json(ref["path"], {**record, "raw_content": "invalid"})
        with self.assertRaisesRegex(ReleaseValidationError, "Continuity audit"):
            service.check_book("book-run.json", continuity_audits=[ref["path"]])

    def test_rehashed_reader_packet_cannot_add_internal_notes_or_prefill_ratings(self) -> None:
        from app.novel_exports.edition_blind_review import _json_bytes, _zip_bytes

        run = json.loads((self.evidence / "book-run.json").read_bytes())
        blind = run["human_blind_review"]
        mapping = json.loads(Path(blind["organizer_mapping_path"]).read_bytes())
        with zipfile.ZipFile(blind["reader_packet_path"]) as packet:
            original = {name: packet.read(name) for name in packet.namelist()}
        for name in ("internal-notes.txt", "rating_template.json"):
            files = original.copy()
            manifest = json.loads(files.pop("packet_manifest.json"))
            files[name] = (b"model scores" if name.endswith(".txt") else
                           _json_bytes({**json.loads(files[name]), "overall_score": 94}))
            manifest["files"][name] = hashlib.sha256(files[name]).hexdigest()
            files["packet_manifest.json"] = _json_bytes(manifest)
            packet_ref = self._put_bytes("blind-review/reader_packet.zip", _zip_bytes(files))
            mapping["reader_packet_sha256"] = blind["reader_packet_sha256"] = packet_ref["sha256"]
            mapping_ref = self._put_json("blind-review/organizer_mapping.json", mapping)
            blind["organizer_mapping_sha256"] = mapping_ref["sha256"]
            self.refs["book_run"] = self._put_json("book-run.json", run)
            self._write_manifest()
            with self.subTest(name=name), self.assertRaisesRegex(ReleaseValidationError, "reader copy"):
                self._service().check_book("book-run.json")
            with self.assertRaisesRegex(ReleaseValidationError, "reader copy"):
                self._service().go_no_go()

    def test_autobook_requires_bound_authorization_review_and_source_even_with_new_hashes(self) -> None:
        run = json.loads((self.evidence / "book-run.json").read_bytes())
        source = run["blueprint_source"]
        original = json.loads(Path(source["evidence_path"]).read_bytes())
        for marker in ("contract", "key", "review"):
            with self.subTest(marker=marker):
                run.pop("idempotency_key", None)
                plan = dict(original)
                plan.pop("planning_review")
                plan.pop("autobook_contract_sha256")
                if marker == "key":
                    run["idempotency_key"] = "r8-auto-" + "a" * 64
                elif marker == "contract":
                    plan["autobook_contract_sha256"] = "a" * 64
                else:
                    plan["planning_review"] = {"status": "pass"}
                source["evidence_sha256"] = self._put_json("blueprint.json", plan)["sha256"]
                self.refs["book_run"] = self._put_json("book-run.json", run)
                self._write_manifest()
                with self.assertRaisesRegex(ReleaseValidationError, "automatic planning"):
                    self._service().check_book("book-run.json")
                with self.assertRaisesRegex(ReleaseValidationError, "automatic planning"):
                    self._service().go_no_go()

    def test_removing_all_automation_markers_cannot_turn_legacy_evidence_into_a_go(self):
        run = json.loads((self.evidence / "book-run.json").read_bytes())
        plan = json.loads((self.evidence / "blueprint.json").read_bytes())
        for key in ("planning_review", "autobook_contract_sha256", "checkpoint_sha256"):
            plan.pop(key)
        for key in ("production_authorization", "idempotency_key", "checkpoint_sha256"):
            run.pop(key)
        run["workflow"].pop("production_mode")
        run["blueprint_source"]["evidence_sha256"] = self._put_json("blueprint.json", plan)["sha256"]
        self.refs["book_run"] = self._put_json("book-run.json", run)
        self._write_manifest()
        checked = self._service().check_book("book-run.json")
        self.assertEqual(checked["machine_review"]["verified_chapters"], 20)
        self.assertFalse(checked["machine_review"]["narrative_closure"]["plan_reconstructed"])
        self.assertFalse(checked["automation"]["verified"])
        self.assertIn("planning_not_verified", checked["automation"]["blockers"])
        with patch("urllib.request.urlopen", side_effect=AssertionError):
            with self.assertRaisesRegex(ReleaseValidationError, "automatic Brief-to-Edition"):
                self._service().go_no_go()
            path, args = self._assemble_fixture()
            out = StringIO()
            with redirect_stdout(out):
                self.assertEqual(release_main(args), 1)
            self.assertIn("automatic Brief-to-Edition", out.getvalue())
            self.assertFalse(path.exists())

    def test_delivery_rechecks_opening_credit_even_when_the_planning_review_passed(self):
        brief = dict(target_word_count=80000, pov_strategy="第三人称限知，跟随陆沙。",
                     premise="陆沙在幕后，台下只记得她师父的名字。")
        story = dict(characters=[dict(canonical_name="陆沙", initial_state="尚未署名。")],
                     timeline=[dict(event="旧作展出。", consequence="落款只有陆沙，外界只记得陆沙。")])
        source = dict(book_brief=brief, story_bible_candidate=story, arc_candidates=[{}], chapter_candidates=[{}])
        blueprint = dict(planning_review=dict(input_payload=source),
                         full_book_acceptance=dict(accepted_chapter_plan_count=1, accepted_story_arc_count=1))
        with self.assertRaisesRegex(ReleaseValidationError, "Planning credit conflict.*陆沙"):
            RoadmapReadinessService.verify_production_scope(Path("unused"), dict(brief=brief), blueprint, Mock(chapter_count=1))

    def test_delivery_rechecks_timed_dialogue_even_when_the_planning_review_passed(self):
        line = "“最后一班船到了，把绳子解开”"
        cast = ["船夫", "阿平"]
        event = dict(event=f"船夫对阿平喊{line}。", participants=cast, hidden_truth=f"船夫当晚喊{line}。")
        chapter = dict(chapter_number=1, summary=f"次日清早，船夫高声喊{line}。",
                       scene_beats=[dict(character_ids=cast, summary=f"船夫高声喊{line}。")])
        run = dict(brief=dict(target_word_count=80000))
        source = dict(book_brief=run["brief"], story_bible_candidate=dict(timeline=[event]),
                      arc_candidates=[{}], chapter_candidates=[dict(candidate=chapter)])
        blueprint = dict(planning_review=dict(input_payload=source),
                         full_book_acceptance=dict(accepted_chapter_plan_count=1, accepted_story_arc_count=1))
        with self.assertRaisesRegex(ReleaseValidationError, "Planning dialogue time conflict.*当晚"):
            RoadmapReadinessService.verify_production_scope(Path("unused"), run, blueprint, Mock(chapter_count=1))

    def test_automatic_release_replays_the_plan_scope_and_event_log(self):
        original = (self.evidence / "book-run.json").read_bytes()
        for key, reason in (("scope", "authorization scope"), ("target", "Brief target"),
                            ("seal", "checkpoint"), ("redraft", "reviewed_redraft")):
            run = json.loads(original)
            if key == "scope":
                run["production_authorization"]["scope"]["minimum_dimension_score"] = 0
            elif key == "target":
                run["brief"]["target_word_count"] += 10000
            elif key == "redraft":
                run["reviewed_redrafts"] = [{"action": "supervisor"}]
            if key == "seal":
                run["checkpoint_sha256"] = "0" * 64
            else:
                run.pop("checkpoint_sha256")
                run["checkpoint_sha256"] = digest(run)
            self.refs["book_run"] = self._put_json("book-run.json", run)
            self._write_manifest()
            with self.subTest(key=key), self.assertRaisesRegex(ReleaseValidationError, reason):
                self._service().go_no_go()
        self.refs["book_run"] = self._put_bytes("book-run.json", original)
        self._write_manifest()
        with closing(sqlite3.connect(self.workflow_path)) as db, db:
            event = dict(workflow_run_id="run-17", reviewed_redraft={"action": "supervisor"})
            db.execute("UPDATE novel_orchestration_events SET payload_json=? "
                       "WHERE event_type='chapter_workflow_queued' AND chapter_sequence_no=17", (json.dumps(event),))
        with self.assertRaisesRegex(ReleaseValidationError, "reviewed_redraft"):
            self._service().go_no_go()
        with closing(sqlite3.connect(self.workflow_path)) as db, db:
            db.execute("DELETE FROM novel_orchestration_events WHERE event_type='chapter_auto_accepted' "
                       "AND chapter_sequence_no=17")
        with self.assertRaisesRegex(ReleaseValidationError, "automatic acceptance history"):
            self._service().go_no_go()

    def test_technical_recovery_remains_distinct_from_supervised_rewriting(self):
        run = json.loads((self.evidence / "book-run.json").read_bytes())
        machine = self._service().check_book("book-run.json")["machine_review"]
        machine["planning_origin"] = "automatic_recovered"
        self.assertEqual(self._service()._automation(run, machine),
                         dict(verified=True, recovery_recorded=True, blockers=[]))
        machine["planning_origin"] = "supervisor_branch"
        self.assertFalse(self._service()._automation(run, machine)["verified"])

    def test_frozen_review_requires_complete_current_chapters_and_settled_obligations(self):
        from app.release_engineering.edition_quality import _frozen_review

        with zipfile.ZipFile(self.evidence / "edition/book.zip") as archive:
            book = BookEdition.model_validate_json(archive.read("edition.json"))
        run = json.loads((self.evidence / "book-run.json").read_bytes())
        vector = run["book_review"]["quality_vector"]
        run["brief"]["target_word_count"] += 100
        self.assertEqual(_frozen_review(book, run, [vector] * 20, vector)["word_count_delta"], -100)
        unchanged = book.model_copy(deep=True)
        unchanged.review["story_state"].update(through_chapter=19)
        run["accepted_chapters"][-1]["story_state_projection_status"] = "no_change"
        self.assertEqual(_frozen_review(unchanged, run, [vector] * 20, vector)["story_state"]["as_of_chapter"], 20)
        run["accepted_chapters"][-1]["story_state_projection_status"] = "completed"
        for label, change in (
            ("due", lambda r: r["story_state"].update(due_count=1)),
            ("overdue", lambda r: r["summary"].update(story_state_overdue_count=1)),
            ("past", lambda r: r["story_state"].update(through_chapter=19)),
            ("stale", lambda r: r["chapters"][1].update(plan_is_stale=True)),
            ("revision", lambda r: r["chapters"][2].update(accepted_revision=1)),
            ("scores", lambda r: r["chapters"][3]["quality_vector"].update(overall=98)),
            ("absent", lambda r: r.clear()),
        ):
            changed = book.model_copy(deep=True)
            change(changed.review)
            with self.subTest(label=label), self.assertRaisesRegex(ReleaseValidationError, "frozen|Frozen"):
                _frozen_review(changed, run, [vector] * 20, vector)

    def test_closure_does_not_count_abandonment_or_omit_unstarted_threads(self):
        from app.release_engineering.edition_story_state import _outcomes
        from app.release_engineering.edition_quality import _planning_coverage

        result = _outcomes(["a", "b", "c"], {"a": "paid_off", "b": "abandoned"}, "paid_off")
        self.assertEqual(result, dict(planned=3, abandoned=1, paid_off=1, outstanding=1, fulfillment_rate=0.333333))
        report = dict(requirements=[{"status": "covered"}], covered_count=1, unresolved_count=0, conflict_count=0)
        plan = dict(planning_review=dict(input_payload=dict(coverage_report=report)))
        self.assertEqual(_planning_coverage(plan)["coverage_rate"], 1.0)
        self.assertIsNone(_planning_coverage({}))
        report["covered_count"] = 2
        with self.assertRaisesRegex(ReleaseValidationError, "planning coverage"):
            _planning_coverage(plan)

    def test_frozen_registry_replay_rejects_changed_plan_projection_quote_or_snapshot(self):
        path = self.evidence / "novels.db"
        original = path.read_bytes()
        for sql, message in (
            ("UPDATE story_state_plans SET source_id='wrong'", "Story State"),
            ("UPDATE story_state_plans SET plan_digest='changed'", "Story State"),
            ("UPDATE manuscript_revisions SET revision=3 WHERE manuscript_chapter_id='chapter-11'",
             "Cannot verify frozen chapter 11 workflow and machine review"),
            ("UPDATE manuscript_story_state_projections SET status='no_change' WHERE chapter_number=1",
             "Story State"),
            ("UPDATE manuscript_story_state_projections SET delta_id='delta-1' WHERE chapter_number=20",
             "Story State"),
            ("UPDATE chapter_state_deltas SET delta_digest='wrong' WHERE chapter_number=20", "Story State"),
            ("UPDATE chapter_state_deltas SET status='needs_revalidation' WHERE chapter_number=1", "Story State"),
            ("UPDATE novel_state_snapshots SET snapshot_json=json_set(snapshot_json, "
             "'$.thread_states.THREAD-MAINLINE','abandoned')", "Story State"),
        ):
            with self.subTest(sql=sql):
                with closing(sqlite3.connect(path)) as db, db:
                    db.execute(sql)
                with self.assertRaisesRegex(ReleaseValidationError, message):
                    self._service().check_book("book-run.json")
            path.write_bytes(original)
        with closing(sqlite3.connect(path)) as db, db:
            raw, = db.execute("SELECT delta_json FROM chapter_state_deltas WHERE chapter_number=20").fetchone()
            bad = json.loads(raw)
            bad["thread_changes"][0]["evidence"]["excerpt"] = "正文中没有的引文"
            db.execute("UPDATE chapter_state_deltas SET delta_json=?,delta_digest=? WHERE chapter_number=20",
                       (json.dumps(bad), digest(bad)))
        with self.assertRaisesRegex(ReleaseValidationError, "Story State") as caught:
            self._service().check_book("book-run.json")
        self.assertIn("chapter evidence", str(caught.exception.__cause__))

    def test_rebuild_character_promises_from_historical_names_and_scene_participants(self):
        from app.planner.schemas import NovelPlanCandidate
        from app.release_engineering.edition_story_state import _reviewed_plan, _read_plan
        from app.story_state.schemas import StoryStateSource

        with zipfile.ZipFile(self.evidence / "edition/book.zip") as archive:
            book = BookEdition.model_validate_json(archive.read("edition.json"))
        blueprint = json.loads((self.evidence / "blueprint.json").read_bytes())
        source = StoryStateSource(source_type="full_book_blueprint", source_id="test", source_revision=1)
        payload = blueprint["planning_review"]["input_payload"]
        payload["compilation"]["global_director"]["character_arc_milestones"] = [
            dict(character_id="witness", character_name="阿雨", midpoint_chapter=8,
                 resolution_chapter_start=17, resolution_chapter_end=20, end_state="作证"),
        ]
        payload["novel_plan_candidate"] = dict(character_arcs=[dict(character_id="witness", character_name="阿雨")])
        canonical = NovelPlanCandidate(character_arcs=[dict(character_id="char-1", character_name="阿雨")])
        marker = dict(run_id="test", stage="novel_plan", candidate_sha256=digest(canonical.model_dump(mode="json")))
        plan = dict(novel_id=book.novel_id, revision=1, source_project_revision=1, source_story_bible_revision=1,
                    created_at="now", updated_at="now", metadata={"novelforge_blueprint_acceptance": marker},
                    character_arcs=canonical.model_dump(mode="json")["character_arcs"])
        bible = dict(novel_id=book.novel_id, revision=1, updated_at="now",
                     characters=[dict(name="阿雨", aliases=["小雨"], entity_id="char-1")])
        with closing(sqlite3.connect(self.evidence / "novels.db")) as db:
            db.row_factory = sqlite3.Row
            db.execute("CREATE TABLE novel_plan_revisions(novel_id, revision, snapshot_json)")
            db.execute("CREATE TABLE story_bible_revisions(novel_id, revision, snapshot_json)")
            db.execute("CREATE TABLE chapter_plan_revisions(novel_id, chapter_plan_id, revision, snapshot_json)")
            db.execute("INSERT INTO novel_plan_revisions VALUES('novel-1',1,?)", (json.dumps(plan),))
            db.execute("INSERT INTO story_bible_revisions VALUES('novel-1',1,?)", (json.dumps(bible),))
            db.execute("INSERT INTO story_bible_revisions VALUES('novel-1',2,'{}')")
            for c, item in zip(book.chapters, payload["chapter_candidates"], strict=True):
                n = c.chapter_number
                candidate = item["candidate"]
                candidate["scene_beats"] = [dict(beat_id="b", order=1, title="登记",
                                                character_ids=["小雨"] if n == 3 else [])]
                candidate["pov_character_id"] = "witness" if n == 5 else None
                chapter_marker = dict(run_id="test", compilation_revision=1, target_type="chapter_plan",
                                      coordinate_key=f"chapter:{n}", candidate_sha256=digest(candidate))
                chapter = dict(plan, chapter_plan_id=c.chapter_plan_id, chapter_number=n, arc_id=c.arc_id,
                               volume_number=1, arc_number=1, title=c.title, source_novel_plan_revision=1,
                               source_story_arc_revision=1, pov_character_id="char-1" if n == 5 else None,
                               scene_beats=[dict(candidate["scene_beats"][0], character_ids=["char-1"] if n == 3 else [])],
                               metadata={"novelforge_blueprint_full_book_acceptance": chapter_marker})
                db.execute("INSERT INTO chapter_plan_revisions VALUES('novel-1',?,1,?)",
                           (c.chapter_plan_id, json.dumps(chapter)))
            rebuilt = _reviewed_plan(db, book, payload, source, 1, dict)
            self.assertEqual(rebuilt.threads[1].thread_id, "THREAD-CHAR-char-1")
            self.assertEqual(rebuilt.threads[1].open_chapter, 3)
            with self.assertRaisesRegex(ValueError, "obligations"):
                _read_plan(db, book, blueprint, 1, dict)
            db.execute("UPDATE chapter_plan_revisions SET snapshot_json=json_set(snapshot_json,"
                       "'$.scene_beats[0].character_ids[0]','char-2') WHERE chapter_plan_id='plan-3'")
            with self.assertRaisesRegex(ValueError, "appearances"):
                _reviewed_plan(db, book, payload, source, 1, dict)
            db.execute("UPDATE story_bible_revisions SET snapshot_json=json_set(snapshot_json,"
                       "'$.characters[0].entity_id','char-2') WHERE revision=1")
            with self.assertRaisesRegex(ValueError, "Character references"):
                _reviewed_plan(db, book, payload, source, 1, dict)

    def test_frozen_registry_replay_rechecks_deadlines_and_uses_historical_snapshot(self):
        path = self.evidence / "novels.db"
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("UPDATE novel_state_snapshots SET is_current=0")
            db.execute("UPDATE chapter_state_deltas SET status='retracted' WHERE chapter_number=20")
            db.execute("INSERT INTO novel_state_snapshots VALUES('later','novel-1',21,0,'other','{}',1,'later')")
        before = path.read_bytes()
        report = self._service().check_book("book-run.json")["machine_review"]
        self.assertEqual(report["narrative_closure"]["threads"]["resolved"], 1)
        self.assertEqual(before, path.read_bytes())
        with closing(sqlite3.connect(path)) as db, db:
            plan = json.loads(db.execute("SELECT plan_json FROM story_state_plans").fetchone()[0])
            plan["threads"].append(dict(plan["threads"][0], thread_id="open", thread_type="subplot"))
            db.execute("UPDATE story_state_plans SET plan_json=?,plan_digest=?", (json.dumps(plan), digest(plan)))
        with self.assertRaisesRegex(ReleaseValidationError, "Story State") as caught:
            self._service().check_book("book-run.json")
        self.assertIn("obligations", str(caught.exception.__cause__))

    def test_edition_does_not_create_a_missing_novel_database(self):
        path = self.evidence / "novels.db"
        path.rename(self.evidence / "other.db")
        with self.assertRaisesRegex(ReleaseValidationError, "Story State database"):
            self._service().check_book("book-run.json")
        self.assertFalse(path.exists())

    def test_attempt_statistics_separate_provider_stops_workflow_retries_and_committee_failures(self):
        from app.release_engineering.edition_quality import _automatic_attempts

        run = {"orchestration_id": "o", "novel_id": "n", "user_id": "u",
               "accepted_chapters": [{"sequence_no": 1, "workflow_run_id": "1"},
                                     {"sequence_no": 2, "workflow_run_id": "3"}]}
        with closing(sqlite3.connect(":memory:")) as db:
            db.execute("CREATE TABLE novel_orchestration_events(orchestration_id, sequence_no, "
                       "event_type, chapter_sequence_no, payload_json)")
            db.execute("CREATE TABLE workflow_runs(run_id, novel_id, user_id, result_json, error)")
            for i, (chapter, event, gates, error) in enumerate((
                (1, "queued", [["continuity"]], None), (1, "retried", [[]], None),
                (2, "queued", [], "HTTP 402"), (2, "retried", [["length"], []], None),
            )):
                db.execute("INSERT INTO novel_orchestration_events VALUES ('o',?,?,?,?)",
                           (i, "chapter_workflow_" + event, chapter, json.dumps({"workflow_run_id": str(i)})))
                result = {"committee_history": [{"hard_gate_failures": reasons} for reasons in gates]}
                db.execute("INSERT INTO workflow_runs VALUES (?,'n','u',?,?)", (str(i), json.dumps(result), error))
            report = _automatic_attempts(db, run, dict)
            self.assertEqual(report, dict(workflows=3, balance_stops=1, reviewed_redrafts=0,
                                          retried_chapters=1, chapter_retry_rate=0.5,
                                          committee_rounds=4, hard_gate_failed_rounds=2, hard_gate_failure_rate=0.5))
            run["accepted_chapters"][0]["workflow_run_id"] = "0"
            with self.assertRaisesRegex(ValueError, "Incomplete automatic"):
                _automatic_attempts(db, run, dict)
            run["accepted_chapters"][0]["workflow_run_id"] = "1"
            db.execute("UPDATE workflow_runs SET novel_id='other' WHERE run_id='0'")
            with self.assertRaisesRegex(ValueError, "Missing workflow"):
                _automatic_attempts(db, run, dict)

    def test_machine_review_rejects_rehashed_claims_and_missing_workflow_snapshot(self):
        run = json.loads((self.evidence / "book-run.json").read_bytes())
        for key, value in (("quality_vector", {**run["book_review"]["quality_vector"], "overall": 95}),
                           ("duplicate_chapter_pairs", ["1:2:80"])):
            copy = {**run, "book_review": {**run["book_review"], key: value}}
            self.refs["book_run"] = self._put_json("book-run.json", copy)
            self._write_manifest()
            with self.subTest(key=key), self.assertRaisesRegex(ReleaseValidationError, "Machine review"):
                self._service().go_no_go()
        self._put_json("book-run.json", run)
        self.workflow_path.unlink()
        with self.assertRaisesRegex(ReleaseValidationError, "workflow database"):
            self._service().check_book("book-run.json")
        self.assertFalse(self.workflow_path.exists())

    def test_delivery_replays_negative_checkpoint_even_when_current_review_passed(self):
        with closing(sqlite3.connect(self.workflow_path)) as db, db:
            raw, body = db.execute("SELECT result_json, latest_content FROM workflow_runs "
                                   "WHERE run_id='run-5'").fetchone()
            child = json.loads(raw)
            auth = {"production_mode": "authorized_auto"}
            request = dict(novel_id="novel-1", user_id="owner", chapter_plan_id="plan-5",
                           chapter_plan_revision=1, instruction="写作", metadata=dict(production_authorization=auth))
            finding = dict(issue_id="I-1", category="pacing", severity="moderate",
                           issue="重复", evidence=body[:12], impact="拖沓", recommendation="精简")
            review = dict(approved=False, issues=[finding])
            reply = json.dumps(review)
            prior = dict(final_content=body, review_report=review, review_history=[review],
                         review_raw=reply, review_raw_history=[reply],
                         workflow_steps=[dict(stage="review", provider="deepseek", success=True,
                                              content=reply, metadata={"review_evidence_audit": {
                                                  "content_sha256": hashlib.sha256(body.encode()).hexdigest()}})])
            db.execute("INSERT INTO workflow_runs VALUES(?,?,?,?,?,?,?,?,NULL,?,?,?,NULL)",
                       ("prior", "novel-1", "owner", "resumable", "max_revisions_reached", 0,
                        json.dumps(prior), body, "prior", json.dumps(request), "chapter_production"))
            request["metadata"]["resumed_from_run_id"] = "prior"
            child["metadata"].update(request["metadata"])
            child["draft"] = body
            child["workflow_steps"][0] = dict(stage="draft", agent="checkpoint", content=body,
                success=True, provider="workflow_checkpoint", model="stored-content",
                metadata=dict(source_run_id="prior"))
            db.execute("UPDATE workflow_runs SET result_json=?, request_json=?, parent_run_id='prior', "
                       "root_run_id='prior' WHERE run_id='run-5'", (json.dumps(child), json.dumps(request)))
        with self.assertRaisesRegex(ReleaseValidationError, "frozen chapter 5") as error:
            self._service().check_book("book-run.json")
        self.assertIn("without revision", str(error.exception.__cause__))
        with closing(sqlite3.connect(self.workflow_path)) as db, db:
            db.execute("UPDATE workflow_runs SET workflow_status='review_failed' WHERE run_id='prior'")
        self.assertEqual(self._service().check_book("book-run.json")["result"], "ok")

    def test_primary_review_replays_frozen_text_reply_and_scores_before_delivery(self):
        with closing(sqlite3.connect(self.workflow_path)) as db:
            raw = db.execute("SELECT result_json FROM workflow_runs WHERE run_id='run-5'").fetchone()[0]
            for key in ("wrong_text", "stale_reply", "missing_draft", "later_edit", "failed",
                        "truncated", "rejected", "new_scores", "issue", "ambiguous", "newer_review"):
                result = json.loads(raw)
                steps = result["workflow_steps"]
                step = steps[-1]
                if key == "wrong_text":
                    step["metadata"]["review_evidence_audit"]["content_sha256"] = "1" * 64
                elif key == "stale_reply":
                    result["review_raw_history"] = ["unrelated"]
                elif key == "missing_draft":
                    steps.pop(0)
                elif key == "later_edit":
                    steps.append(dict(steps[0], stage="rewrite"))
                elif key == "newer_review":
                    steps.append(dict(step, metadata={}, content='{"approved":false}'))
                elif key == "failed":
                    step["success"] = False
                elif key == "truncated":
                    step["finish_reason"] = "length"
                else:
                    original = json.loads(step["content"])
                    if key == "rejected":
                        original["approved"] = False
                    elif key == "new_scores":
                        original["scores"]["pacing"] = 60
                    elif key == "issue":
                        original["issues"] = [dict(category="pacing", severity="major", issue="重复",
                                                   evidence="第05章", impact="拖沓", recommendation="精简")]
                    reply = json.dumps(original)
                    if key == "ambiguous":
                        reply = '{"approved":false,' + reply[1:]
                    result["review_raw"] = step["content"] = reply
                    result["review_raw_history"] = [reply]
                db.execute("UPDATE workflow_runs SET result_json=? WHERE run_id='run-5'", (json.dumps(result),))
                db.commit()
                with self.subTest(key=key), self.assertRaisesRegex(ReleaseValidationError, "chapter 5 workflow"):
                    self._service().check_book("book-run.json")

    def test_primary_review_replays_optional_fact_salvage_after_truncated_retry(self):
        with closing(sqlite3.connect(self.workflow_path)) as db, db:
            raw = db.execute("SELECT result_json FROM workflow_runs WHERE run_id='run-5'").fetchone()[0]
            result = json.loads(raw)
            step = result["workflow_steps"][-1]
            original = json.loads(step["content"])
            original["candidate_facts"] = [{"obsolete_field": "discard"}]
            reply = json.dumps(original)
            result["review_raw"] = step["content"] = reply
            result["review_raw_history"] = [reply]
            step["metadata"]["review_optional_payload_salvage_used"] = True
            result["workflow_steps"].append(dict(step, metadata={}, content="{", finish_reason="length"))
            db.execute("UPDATE workflow_runs SET result_json=? WHERE run_id='run-5'", (json.dumps(result),))
        self.assertEqual(self._service().check_book("book-run.json")["result"], "ok")

    def test_machine_review_checks_final_version_committee_and_model_per_chapter(self):
        with closing(sqlite3.connect(self.workflow_path)) as db:
            raw = db.execute("SELECT result_json FROM workflow_runs WHERE run_id='run-5'").fetchone()[0]
            for key in ("version", "gate", "model", "history", "plan", "content", "primary", "floor"):
                result = json.loads(raw)
                if key == "version":
                    db.execute("UPDATE workflow_chapter_versions SET version_id='prior' WHERE run_id='run-5'")
                elif key == "gate":
                    db.execute("UPDATE workflow_runs SET quality_gate_passed=0 WHERE run_id='run-5'")
                elif key == "model":
                    result["workflow_steps"][0]["model"] = "unbound"
                elif key == "history":
                    result["committee_history"] = []
                elif key == "plan":
                    result["metadata"]["chapter_plan_revision"] = 2
                elif key == "content":
                    result["final_content"] += "变动"
                elif key == "primary":
                    result["review_report"]["approved"] = False
                else:
                    result["committee_report"]["quality_vector"]["overall"] = 79.99999
                    result["committee_history"] = [result["committee_report"]]
                db.execute("UPDATE workflow_runs SET result_json=? WHERE run_id='run-5'", (json.dumps(result),))
                db.commit()
                with self.subTest(key=key), self.assertRaisesRegex(ReleaseValidationError, "chapter 5 workflow"):
                    self._service().check_book("book-run.json")
                db.execute("UPDATE workflow_chapter_versions SET version_id='version-5' WHERE run_id='run-5'")
                db.execute("UPDATE workflow_runs SET quality_gate_passed=1 WHERE run_id='run-5'")

    def test_reader_revision_requires_a_reproducible_original_and_exact_decisions(self):
        from scripts.r8_revised_edition import decisions

        parent_ref = self.refs["book_run"]
        child = json.loads((self.evidence / parent_ref["path"]).read_bytes())
        child["revision_origin"] = dict(parent_ref, edition=dict(child["edition"]))
        child["edition"].update(edition_id="edition-2", edition_number=2, snapshot_token="new")
        chapter = child["accepted_chapters"][-1]
        candidate = dict(run_id="replacement", approved=True, content_sha256="3"*64, result_sha256="4"*64)
        record = self._put_json("edit_record.json", candidate)
        decision = dict(scope="isolated_revision_review", independent_reader=False, decision="test",
                        novel_id=child["novel_id"], chapter_number=20, source_revision=2,
                        branch_id="branch", task_id="task", source_content_sha256=chapter["content_sha256"],
                        sha256=record["sha256"], workflow_run_id=candidate["run_id"],
                        candidate_sha256=candidate["content_sha256"], result_sha256=candidate["result_sha256"])
        approval = self._put_json("edit_decision.json", decision)
        self._put_json("edit_accepted.json", dict(chapter=20, manuscript_id=chapter["manuscript_chapter_id"],
                                               revision=3, decision_sha256=approval["sha256"], candidate=candidate))
        child["revision_decisions"] = list(decisions(self.evidence, ["edit"], child).values())
        child["approved_candidates_sha256"] = digest(child["revision_decisions"])
        child["revision_continuity"] = {"20": dict(branch_id="branch", novel_id=child["novel_id"],
            status="pass", blockers=[], findings=[], current_review_snapshot_token="new", checked_chapter_numbers=[20])}
        chapter.update(accepted_revision=3, content_sha256=candidate["content_sha256"],
                       result_sha256=candidate["result_sha256"], decision_sha256=approval["sha256"],
                       revision_task_id="task", revision_branch_id="branch", workflow_run_id=candidate["run_id"])

        def baseline():
            return self._service()._automatic_baseline(
                self.evidence / "reader.json", child, self._contract(), {"planning_origin": "automatic"},
            )

        proof = baseline()
        self.assertTrue(proof["verified"])
        self.assertEqual(proof["edition_id"], "edition-1")
        self.assertEqual(proof["verified_auto_acceptances"], 20)
        for source, key, value in (
            (child["revision_origin"], "sha256", "0"*64),
            (child["revision_origin"], "path", "../book-run.json"),
            (child["revision_origin"], "path", "reader.json"),
            (child, "idempotency_key", "other"),
            (child["accepted_chapters"][0], "accepted_revision", 3),
            (child["revision_continuity"]["20"], "checked_chapter_numbers", []),
            (chapter, "revision_task_id", "other"),
        ):
            old, source[key] = source[key], value
            with self.subTest(key=key), self.assertRaisesRegex(ReleaseValidationError, "revised_edition"):
                baseline()
            source[key] = old
        with closing(sqlite3.connect(self.workflow_path)) as db, db:
            db.execute("UPDATE workflow_runs SET quality_gate_passed=0 WHERE run_id='run-20'")
        with self.assertRaisesRegex(ReleaseValidationError, "revised_edition"):
            baseline()

    def test_revised_book_replays_local_final_workflows_instead_of_original_attempts(self):
        from app.workflows.length_edit import result_digest

        run = json.loads((self.evidence / "book-run.json").read_bytes())
        run.update(revision_origin={"path": "parent.json"}, chapter_runs=[{"workflow_run_id": "old"}])
        run["run_binding"]["storage_paths"]["NOVELFORGE_WORKFLOW_DB_PATH"] = "parent/workflow_runs.db"
        run["run_binding_sha256"] = digest(run["run_binding"])
        with closing(sqlite3.connect(self.workflow_path)) as db:
            for item in run["accepted_chapters"]:
                raw = db.execute("SELECT result_json FROM workflow_runs WHERE run_id=?",
                                 (item["workflow_run_id"],)).fetchone()[0]
                result = json.loads(raw)
                item.update(committee=result["committee_report"]["quality_vector"],
                            result_sha256=result_digest(result))
        run.pop("checkpoint_sha256")
        run["checkpoint_sha256"] = digest(run)
        self.refs["book_run"] = self._put_json("book-run.json", run)
        self._write_manifest()
        checked = self._service().check_book("book-run.json")
        self.assertEqual(checked["machine_review"]["quality_vector"]["overall"], 85)
        self.assertIsNone(checked["machine_review"]["automatic_attempts"])
        self.assertEqual(checked["machine_review"]["verified_auto_acceptances"], 0)
        self.assertIn("revised_edition", checked["automation"]["blockers"])
        with self.assertRaisesRegex(ReleaseValidationError, "revised_edition"):
            self._service().go_no_go()
        for key, value in (("result_sha256", "0" * 64), ("committee", {})):
            item = run["accepted_chapters"][12]
            saved, item[key] = item[key], value
            self._put_json("book-run.json", run)
            with self.subTest(key=key), self.assertRaisesRegex(ReleaseValidationError, "chapter 13 workflow"):
                self._service().check_book("book-run.json")
            item[key] = saved

    def test_missing_roadmap_manifest_fails_closed(self) -> None:
        (self.evidence / "roadmap-2.1-acceptance.json").unlink()
        with self.assertRaisesRegex(ReleaseValidationError, "acceptance manifest"):
            self._service().go_no_go()

    def test_tampered_export_fails_closed(self) -> None:
        (self.evidence / "edition/book.docx").write_bytes(b"tampered")
        with self.assertRaisesRegex(ReleaseValidationError, "docx export SHA-256"):
            self._service().go_no_go()

    def test_historical_edition_export_reproduces_its_recorded_application_version(self) -> None:
        run_ref = self.refs["book_run"]
        run = json.loads((self.evidence / run_ref["path"]).read_bytes())
        record = run["exports"]["zip"]
        with zipfile.ZipFile(self.evidence / record["path"]) as archive:
            files = {path: archive.read(path) for path in archive.namelist()}
        manifest = json.loads(files["manifest.json"])
        manifest["application_version"] = "1.0.0"
        files["manifest.json"] = (
            json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        ).encode("utf-8")
        legacy_zip = NovelExportService._zip(files)
        legacy_path = self.evidence / "edition/book-legacy-v1.zip"
        legacy_path.write_bytes(legacy_zip)
        record.update(
            sha256=hashlib.sha256(legacy_zip).hexdigest(),
            byte_length=len(legacy_zip),
            manifest_sha256=hashlib.sha256(files["manifest.json"]).hexdigest(),
        )
        mapping = json.loads(
            (self.evidence / "blind-review/organizer_mapping.json").read_bytes()
        )
        paths = {
            kind: self.evidence / run["exports"][kind]["path"]
            for kind in ("zip", "docx", "epub")
        }
        paths["zip"] = legacy_path

        from app.release_engineering.edition_exports import validate_edition_exports

        book = validate_edition_exports(paths, run, mapping["edition"])

        self.assertEqual(book.edition_id, "edition-1")
        self.assertEqual(record["file_count"], 46)

    def test_rehashed_export_must_reproduce_the_frozen_edition(self):
        ref = self.refs["book_run"]
        initial = (self.evidence / ref["path"]).read_bytes()
        for kind, member in (("zip", "manuscript/content/000004.txt"),
                             ("docx", "word/document.xml"),
                             ("epub", "OEBPS/chapter-000004.xhtml")):
            run = json.loads(initial)
            record = run["exports"][kind]
            original = (self.evidence / record["path"]).read_bytes()
            with zipfile.ZipFile(io.BytesIO(original)) as archive:
                files = {path: archive.read(path) for path in archive.namelist()}
            files[member] = files[member].replace("文".encode(), "错".encode(), 1)
            pack = NovelExportService._zip_epub if kind == "epub" else NovelExportService._zip
            for content in (b"plain text", pack(files), pack({k: v for k, v in files.items() if k != member})):
                with self.subTest(kind=kind, size=len(content)):
                    record.update(self._put_bytes(record["path"], content), byte_length=len(content))
                    self.refs["book_run"] = self._put_json(ref["path"], run)
                    self._write_manifest()
                    with self.assertRaisesRegex(ReleaseValidationError, kind + " export"):
                        self._service().go_no_go()
            self._put_bytes(record["path"], original)

    def test_accepted_chapter_sources_and_snapshot_are_bound(self):
        ref = self.refs["book_run"]
        initial = (self.evidence / ref["path"]).read_bytes()
        for key, value in (("accepted_revision", 3), ("workflow_run_id", "different"),
                           ("content_sha256", "f"*64), ("fact_projection_status", "pending"),
                           ("story_state_projection_status", "pending"), ("snapshot_token", "other")):
            run = json.loads(initial)
            target = run["edition"] if key == "snapshot_token" else run["accepted_chapters"][1]
            target[key] = value
            self.refs["book_run"] = self._put_json(ref["path"], run)
            self._write_manifest()
            with self.subTest(key=key), self.assertRaisesRegex(ReleaseValidationError, "Edition"):
                self._service().go_no_go()

    def test_word_count_is_recounted_from_frozen_reader_packet(self) -> None:
        run_ref = self.refs["book_run"]
        run = json.loads(
            (self.evidence / run_ref["path"]).read_text(encoding="utf-8")
        )
        run["book_review"]["accepted_word_count"] = 80001
        self.refs["book_run"] = self._put_json(run_ref["path"], run)
        self._write_manifest()
        with self.assertRaisesRegex(ReleaseValidationError, "content word count"):
            self._service().go_no_go()

    def test_short_brief_target_fails_closed(self) -> None:
        run_ref = self.refs["book_run"]
        run = json.loads(
            (self.evidence / run_ref["path"]).read_text(encoding="utf-8")
        )
        run["brief"]["target_word_count"] = 79999
        self.refs["book_run"] = self._put_json(run_ref["path"], run)
        self._write_manifest()
        with self.assertRaisesRegex(ReleaseValidationError, "target word count"):
            self._service().go_no_go()

    def test_non_deepseek_run_fails_closed(self) -> None:
        run_ref = self.refs["book_run"]
        run = json.loads(
            (self.evidence / run_ref["path"]).read_text(encoding="utf-8")
        )
        run["workflow"]["provider"] = "qwen"
        self.refs["book_run"] = self._put_json(run_ref["path"], run)
        self._write_manifest()
        with self.assertRaisesRegex(ReleaseValidationError, "does not use DeepSeek"):
            self._service().go_no_go()

    def test_non_deepseek_blueprint_stage_fails_closed(self) -> None:
        run_ref = self.refs["book_run"]
        run = json.loads(
            (self.evidence / run_ref["path"]).read_text(encoding="utf-8")
        )
        run["blueprint_source"]["novel_plan_model"] = "qwen-test"
        self.refs["book_run"] = self._put_json(run_ref["path"], run)
        self._write_manifest()
        with self.assertRaisesRegex(ReleaseValidationError, "novel_plan_model"):
            self._service().go_no_go()

    def test_human_threshold_fails_closed_even_when_artifact_hash_is_updated(self) -> None:
        merged_ref = self.refs["merged_review"]
        merged_path = self.evidence / merged_ref["path"]
        merged = json.loads(merged_path.read_text(encoding="utf-8"))
        merged["human_rating"]["overall_score"] = 79
        merged["numeric_threshold_met"] = False
        self.refs["merged_review"] = self._put_json(
            merged_ref["path"], merged
        )
        self._write_manifest()
        with self.assertRaisesRegex(ReleaseValidationError, "did not meet"):
            self._service().check_book("book-run.json", merged_review=merged_ref["path"])
        with self.assertRaisesRegex(ReleaseValidationError, "did not meet"):
            self._service().go_no_go()

    def test_rehashed_review_must_replay_real_chapter_quotes_and_edition_binding(self) -> None:
        path = self.refs["merged_review"]["path"]
        organizer_path = self.refs["organizer_verification"]["path"]
        original = (self.evidence / path).read_bytes()
        organizer = json.loads((self.evidence / organizer_path).read_bytes())
        for field in ("unknown_chapter", "wrong_quote", "novel_id", "edition_number", "status"):
            merged = json.loads(original)
            if field in ("novel_id", "edition_number"):
                merged["edition_binding"][field] = "unrelated"
            elif field == "status":
                merged["independence_status"] = "self_certified"
            else:
                merged["human_rating"]["blocking_findings"] = [{
                    "chapter_number": 21 if field == "unknown_chapter" else 1,
                    "excerpt": "这句话在整部书中都不存在", "reader_reason": "与前文不符",
                }]
                merged["blocking_finding_count"] = 1
                merged["blocking_finding_status"] = "reported_pending_organizer_adjudication"
            rating_hash = hashlib.sha256(json.dumps(
                merged["human_rating"], ensure_ascii=False, sort_keys=True, separators=(",", ":"),
            ).encode()).hexdigest()
            merged["human_rating_sha256"] = organizer["human_rating_sha256"] = rating_hash
            self.refs["merged_review"] = self._put_json(path, merged)
            self.refs["organizer_verification"] = self._put_json(organizer_path, organizer)
            self._write_manifest()
            with self.subTest(field=field), self.assertRaisesRegex(ReleaseValidationError, "replay"):
                self._service().check_book("book-run.json", merged_review=path)
            with self.subTest(field=field), self.assertRaisesRegex(ReleaseValidationError, "replay"):
                self._service().go_no_go()

    def test_evidence_flags_require_actual_json_booleans(self):
        for mocked in self._mock_github():
            self.enterContext(mocked)
        for key, field, value, message in (
            ("organizer_verification", "full_book_read_confirmed", 1, "Organizer"),
            ("organizer_verification", "blocking_findings_adjudicated_clear", 1, "Organizer"),
            ("recovery", "text_model_calls", False, "recovery"),
        ):
            path = self.refs[key]["path"]
            original = json.loads((self.evidence / path).read_bytes())
            self.refs[key] = self._put_json(path, {**original, field: value})
            self._write_manifest()
            with self.subTest(field=field), self.assertRaisesRegex(ReleaseValidationError, message):
                self._service().go_no_go()
            self.refs[key] = self._put_json(path, original)

    def test_mixed_backup_or_contradictory_schema_cannot_pass_by_rehashing(self):
        for mocked in self._mock_github():
            self.enterContext(mocked)
        for key, section, field, value in (
            ("migration", "upgrade", "upgraded", ["novels"]),
            ("migration", "upgrade", "authorities", []),
            ("migration", "idempotent_repeat", "target_version", CURRENT_SCHEMA_VERSION - 1),
            ("migration", "idempotent_repeat", "backup_id", "another"),
            ("rollback", "original_versions", "ready", True),
            ("rollback", "backup_reverified", "backup_id", "different"),
            ("rollback", "backup_reverified", "checked_files", 1),
            ("rollback", "backup_reverified", "valid", None),
            ("rollback", "backup_reverified", "rebuild_required", None),
            ("recovery", "", "schema_target", CURRENT_SCHEMA_VERSION - 1),
            ("recovery", "", "current_backup_files", 1),
            ("recovery", "", "restored_blueprint_run_id", " "),
        ):
            path = self.refs[key]["path"]
            original = (self.evidence / path).read_bytes()
            record = json.loads(original)
            if value is None:
                del record[section][field]
            else:
                (record[section] if section else record)[field] = value
            self.refs[key] = self._put_json(path, record)
            self._write_manifest()
            with self.subTest(field=field, section=section), self.assertRaisesRegex(
                ReleaseValidationError, f"{key} evidence"
            ):
                self._service().go_no_go()
            self.refs[key] = self._put_json(path, json.loads(original))

    def test_migration_and_rollback_are_independent_required_gates(self) -> None:
        migration_ref = self.refs["migration"]
        migration = json.loads(
            (self.evidence / migration_ref["path"]).read_text(encoding="utf-8")
        )
        migration["idempotent_repeat"]["upgraded"] = ["novels"]
        self.refs["migration"] = self._put_json(migration_ref["path"], migration)
        self._write_manifest()
        with self.assertRaisesRegex(ReleaseValidationError, "migration evidence"):
            self._service().go_no_go()

    def test_mixed_or_rehearsal_drills_cannot_satisfy_current_release(self):
        ref = self.refs["rollback"]
        original = (self.evidence / ref["path"]).read_bytes()
        for key, value in (("backend_source_sha256", "f"*64), ("release_backend_sha256", "f"*64),
                           ("source_snapshot_sha256", "f"*64),
                           ("rehearsal_only", True), ("source_commit", None)):
            record = {**json.loads(original), key: value}
            self.refs["rollback"] = self._put_json(ref["path"], record)
            self._write_manifest()
            with self.subTest(key=key), self.assertRaisesRegex(ReleaseValidationError, "release commit"):
                self._service().go_no_go()
        self._write_repo("backend/app/extra.py", "modified = True")
        changed = drill_source(self.repo / "backend")
        self.assertTrue(changed["rehearsal_only"])
        self.assertIsNone(changed["source_commit"])

    def test_previous_schema_migration_evidence_cannot_satisfy_current_release(self) -> None:
        migration_ref = self.refs["migration"]
        migration = json.loads((self.evidence / migration_ref["path"]).read_text(encoding="utf-8"))
        migration["upgrade"]["target_version"] = CURRENT_SCHEMA_VERSION - 1
        self.refs["migration"] = self._put_json(migration_ref["path"], migration)
        self._write_manifest()
        with self.assertRaisesRegex(ReleaseValidationError, "schema migration evidence did not pass"):
            self._service().go_no_go()

    def test_production_write_in_rollback_fails_closed(self) -> None:
        rollback_ref = self.refs["rollback"]
        rollback = json.loads(
            (self.evidence / rollback_ref["path"]).read_text(encoding="utf-8")
        )
        rollback["production_written"] = True
        self.refs["rollback"] = self._put_json(rollback_ref["path"], rollback)
        self._write_manifest()
        with self.assertRaisesRegex(ReleaseValidationError, "rollback evidence"):
            self._service().go_no_go()

    def test_historical_hosted_release_cannot_satisfy_current_commit_gate(self) -> None:
        release_ref = self.refs["release"]
        release = json.loads(
            (self.evidence / release_ref["path"]).read_text(encoding="utf-8")
        )
        release["automation"]["hosted_release_tag_commit"] = "0" * 40
        self.refs["release"] = self._put_json(release_ref["path"], release)
        self._write_manifest()
        with self.assertRaisesRegex(ReleaseValidationError, "Hosted CI and release"):
            self._service().go_no_go()

    def test_evidence_reference_cannot_escape_isolated_root(self) -> None:
        outside = self.evidence.parent / "outside.json"
        outside.write_text("{}", encoding="utf-8")
        self.refs["book_run"] = {
            "path": "../outside.json",
            "sha256": hashlib.sha256(outside.read_bytes()).hexdigest(),
        }
        self._write_manifest()
        with self.assertRaisesRegex(ReleaseValidationError, "under the isolated evidence root"):
            self._service().go_no_go()

    def test_container_data_mount_path_maps_only_inside_isolated_root(self) -> None:
        expected = self.evidence / "blueprint.json"
        expected.write_text("{}", encoding="utf-8")
        actual = self._service()._evidence_path(
            "/app/data/blueprint.json", label="Blueprint evidence"
        )
        self.assertEqual(actual, expected.resolve())

    def test_nested_book_mount_preserves_its_absolute_paths_and_rejects_siblings(self) -> None:
        root = self.evidence / "r8_example" / "r8_book"
        root.mkdir(parents=True)
        source = root / "blueprint.json"
        source.write_text("{}", encoding="utf-8")
        # A sibling path must not resolve against a same-named nested copy.
        sibling = self.evidence / "sibling.json"
        sibling.write_text("{}", encoding="utf-8")
        (root / sibling.name).write_text("{}", encoding="utf-8")
        service = RoadmapReadinessService(self.repo, root)
        with patch("app.release_engineering.roadmap_readiness._CONTAINER_DATA_ROOT",
                   PurePosixPath(self.evidence.resolve().as_posix())):
            for name in (source.resolve().as_posix(), "blueprint.json"):
                self.assertEqual(service._evidence_path(name, label="Blueprint"), source.resolve())
            with self.assertRaisesRegex(ReleaseValidationError, "under the isolated evidence root"):
                service._evidence_path(sibling.resolve().as_posix(), label="Blueprint")

    def test_book_check_replays_container_mounted_evidence_paths(self) -> None:
        run_path = self.evidence / self.refs["book_run"]["path"]
        run = json.loads(run_path.read_text(encoding="utf-8"))

        def container_path(value: str) -> str:
            if value.startswith("/app/"):
                relative = Path(*value.removeprefix("/app/").split("/"))
            elif Path(value).is_absolute():
                relative = Path(value).resolve().relative_to(self.evidence.resolve())
            else:
                relative = Path(value)
            return "/app/data/" + relative.as_posix()

        run["blueprint_source"]["evidence_path"] = container_path(
            run["blueprint_source"]["evidence_path"]
        )
        run["run_binding"]["storage_paths"] = {
            key: container_path(value)
            for key, value in run["run_binding"]["storage_paths"].items()
        }
        for record in run["exports"].values():
            record["path"] = container_path(record["path"])
        blind = run["human_blind_review"]
        blind["reader_packet_path"] = container_path(blind["reader_packet_path"])
        blind["organizer_mapping_path"] = container_path(
            blind["organizer_mapping_path"]
        )
        run["run_binding_sha256"] = digest(run["run_binding"])
        run.pop("checkpoint_sha256", None)
        run["checkpoint_sha256"] = digest(run)
        self.refs["book_run"] = self._put_json("container-book-run.json", run)

        result = self._service().check_book("container-book-run.json")

        self.assertEqual(result["result"], "ok")
        self.assertTrue(result["automation"]["verified"])

    def test_container_autobook_database_binding_must_match_blueprint_root(self) -> None:
        run_path = self.evidence / self.refs["book_run"]["path"]
        run = json.loads(run_path.read_text(encoding="utf-8"))
        run["blueprint_source"]["evidence_path"] = "/app/data/blueprint.json"
        run["run_binding"]["storage_paths"]["NOVELFORGE_BLUEPRINT_DB_PATH"] = (
            "/app/data/other/blueprint_runs_20251230T000000.db"
        )

        with self.assertRaisesRegex(RuntimeError, "Unbound automatic book origin"):
            verify_autobook_origin(self.evidence, run)

    def test_autobook_origin_accepts_matching_container_workspace_coordinates(self) -> None:
        from scripts.r8_blueprint_evidence import save_edition_evidence

        run_path = self.evidence / self.refs["book_run"]["path"]
        run = json.loads(run_path.read_text(encoding="utf-8"))
        authorization_path = self.evidence / "authorization.json"
        scope = sealed(authorization_path)
        scope["workspace"] = "/app/data"
        save_edition_evidence(authorization_path, scope, create_only=False)
        scope = sealed(authorization_path)

        blueprint_path = self.evidence / "blueprint.json"
        blueprint = sealed(blueprint_path)
        blueprint["autobook_contract_sha256"] = digest(scope)
        blueprint["planning_review"]["system_prompt_sha256"] = review_prompt_hash(scope)
        save_edition_evidence(blueprint_path, blueprint, create_only=False)
        blueprint_sha256 = digest(blueprint_path.read_bytes())

        run["blueprint_source"].update(
            evidence_path="/app/data/blueprint.json", evidence_sha256=blueprint_sha256
        )
        database_name = scope["blueprint_db_name"]
        run["run_binding"]["storage_paths"]["NOVELFORGE_BLUEPRINT_DB_PATH"] = (
            f"/app/data/{database_name}"
        )
        run["run_binding"]["blueprint_evidence_sha256"] = blueprint_sha256
        run["production_authorization"]["scope"]["blueprint_evidence_sha256"] = blueprint_sha256
        run["idempotency_key"] = "r8-auto-" + digest(scope)
        run["production_authorization"]["scope"]["idempotency_key"] = run["idempotency_key"]
        run["run_binding_sha256"] = digest(run["run_binding"])

        container_workspace = str(Path("/app/data"))
        self.assertEqual(scope["workspace"], container_workspace)
        self.assertEqual(run["blueprint_source"]["evidence_path"], f"{container_workspace}/blueprint.json")
        self.assertEqual(
            run["run_binding"]["storage_paths"]["NOVELFORGE_BLUEPRINT_DB_PATH"],
            f"{container_workspace}/{database_name}",
        )
        self.assertEqual(run["blueprint_source"]["evidence_sha256"], run["run_binding"]["blueprint_evidence_sha256"])
        self.assertEqual(run["idempotency_key"], "r8-auto-" + digest(scope))
        self.assertEqual(verify_autobook_origin(self.evidence, run), "automatic")

    def test_container_data_mount_path_rejects_parent_traversal(self) -> None:
        outside = self.evidence.parent / "outside.json"
        outside.write_text("{}", encoding="utf-8")
        with self.assertRaisesRegex(ReleaseValidationError, "under the isolated evidence root"):
            self._service()._evidence_path(
                "/app/data/../outside.json", label="Blueprint evidence"
            )

    def test_dirty_release_source_fails_closed(self) -> None:
        self._write_repo("backend/app/uncommitted.py", "VALUE = 1\n")
        with self.assertRaisesRegex(ReleaseValidationError, "uncommitted changes"):
            self._service().go_no_go()

    def test_final_check_rejects_untracked_files_outside_package_like_collector(self):
        self._write_repo("untracked-evidence.txt", "preserve\n")
        json_patch, asset_patch = self._mock_github()
        with json_patch, asset_patch, self.assertRaisesRegex(ReleaseValidationError, "clean tagged"):
            self._service().go_no_go()

    def test_roadmap_checks_each_package_version_before_collecting_or_verifying(self):
        service = self._service()
        with patch("app.release_engineering.service.ReleaseEngineeringService.versions",
                   return_value={"backend": self.version, "frontend": "1.0.0"}), patch(
            "urllib.request.urlopen", side_effect=AssertionError,
        ):
            with self.assertRaisesRegex(ReleaseValidationError, "versions do not match"):
                service.collect_release_acceptance(source_commit=self.commit, ci_run_id=123, release_run_id=124)
            with self.assertRaisesRegex(ReleaseValidationError, "versions do not match"):
                service.go_no_go()

    def test_checkout_changed_during_hosted_lookup_invalidates_manifest_assembly(self):
        path, args = self._assemble_fixture()

        def concurrent_write(url):
            self._write_repo("untracked-evidence.txt", "preserve\n")
            return self._github_asset(url)

        json_patch, _ = self._mock_github()
        out = StringIO()
        with json_patch, redirect_stdout(out), patch.object(
            RoadmapReadinessService, "_fetch_github_asset", new=staticmethod(concurrent_write),
        ):
            self.assertEqual(release_main(args), 1)
        self.assertIn("clean tagged", json.loads(out.getvalue())["error"])
        self.assertFalse(path.exists())


if __name__ == "__main__":
    unittest.main()
