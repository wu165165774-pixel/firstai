from __future__ import annotations

import hashlib
import io
import json
import sqlite3
from sqlite_test_utils import sqlite_connection
import tempfile
import unittest
import zipfile
from argparse import Namespace
from pathlib import Path

from app.book_edition.schemas import BookEdition, BookEditionChapter
from app.novel_exports.edition_blind_review import (
    EditionBlindReviewError,
    create_edition_blind_review_artifacts,
    merge_edition_human_rating,
    publish_edition_blind_review_artifacts,
    publish_verified_edition_blind_review_artifacts,
)
from scripts.r8_edition_human_review import export_command, merge_command


def make_edition(*, reverse_chapters: bool = False) -> BookEdition:
    content_by_number = {
        1: "她推开旧档案室的门，铜铃没有响。",
        2: "雨停时，沈璃把封存表留在桌上。",
    }
    chapters = [
        BookEditionChapter(
            chapter_number=number,
            title=f"第{number}章",
            chapter_plan_id=f"plan-{number}",
            chapter_plan_revision=2,
            arc_id="arc-1",
            arc_revision=3,
            manuscript_chapter_id=f"manuscript-{number}",
            manuscript_revision=4,
            content=content,
            content_hash=hashlib.sha256(content.encode("utf-8")).hexdigest(),
            source_workflow_run_id=f"workflow-{number}",
            source_workflow_version_id=f"workflow-version-{number}",
        )
        for number, content in content_by_number.items()
    ]
    if reverse_chapters:
        chapters.reverse()
    return BookEdition(
        edition_id="edition-private-id",
        novel_id="novel-private-id",
        edition_number=1,
        title="不应出现在盲评包里的书名",
        status="frozen",
        review_status="pass",
        snapshot_token="frozen-snapshot-token",
        project_revision=4,
        story_bible_revision=3,
        novel_plan_revision=5,
        chapter_count=2,
        chapters=chapters,
        review={"model": "deepseek-flash", "machine_score": 99},
        created_at="2026-11-30T00:00:00Z",
        updated_at="2026-11-30T00:00:00Z",
    )


def make_rating(sample_id: str, **overrides) -> dict:
    value = {
        "schema_version": "r8_full_book_human_rating_v1",
        "protocol_version": "r8_full_book_quality_acceptance_v1",
        "sample_id": sample_id,
        "reviewer_id": "reader-opaque-01",
        "read_complete": True,
        "independent_reader_attested": True,
        "overall_score": 84,
        "dimensions": {
            "opening_appeal": 82,
            "character_credibility": 83,
            "causality": 81,
            "pacing": 78,
            "prose": 85,
            "continuity": 80,
            "reading_willingness": 88,
        },
        "blocking_findings": [],
        "notes": "人物线读起来连贯。",
    }
    value.update(overrides)
    return value


class EditionBlindReviewTests(unittest.TestCase):
    def artifacts(self):
        return create_edition_blind_review_artifacts(
            make_edition(reverse_chapters=True),
            sample_id="a" * 32,
        )

    def test_reader_packet_is_blind_and_mapping_is_separate(self) -> None:
        packet, mapping = self.artifacts()
        with zipfile.ZipFile(io.BytesIO(packet)) as archive:
            names = set(archive.namelist())
            self.assertIn("instructions.md", names)
            self.assertIn("chapter_index.md", names)
            self.assertIn("rating_template.json", names)
            self.assertIn("chapters/000001.txt", names)
            self.assertIn("chapters/000002.txt", names)
            self.assertNotIn("organizer_mapping.json", names)
            packet_text = b"\n".join(archive.read(name) for name in names)
            self.assertNotIn(b"edition-private-id", packet_text)
            self.assertNotIn(b"novel-private-id", packet_text)
            self.assertNotIn(b"machine_score", packet_text)
            self.assertNotIn(b"deepseek-flash", packet_text)
            self.assertNotIn("不应出现在盲评包里的书名".encode(), packet_text)
            self.assertIn("她推开旧档案室的门，铜铃没有响。".encode(), packet_text)
            template = json.loads(archive.read("rating_template.json"))
            self.assertEqual(template["sample_id"], "a" * 32)
            self.assertIsNone(template["overall_score"])
            self.assertEqual(template["dimensions"]["continuity"], None)

        self.assertEqual(mapping["blind_sample_id"], "a" * 32)
        self.assertEqual(mapping["edition"]["edition_id"], "edition-private-id")
        self.assertEqual(mapping["edition"]["chapters"][0]["chapter_number"], 1)
        self.assertEqual(
            mapping["reader_packet_sha256"], hashlib.sha256(packet).hexdigest(),
        )
        self.assertNotIn("不应出现在盲评包里的书名", json.dumps(mapping))

    def test_packet_is_deterministic_for_a_fixed_blind_id(self) -> None:
        first = create_edition_blind_review_artifacts(
            make_edition(), sample_id="b" * 32,
        )
        second = create_edition_blind_review_artifacts(
            make_edition(), sample_id="b" * 32,
        )
        self.assertEqual(first, second)

    def test_publish_is_idempotent_for_same_edition_and_fails_closed_on_drift(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "blind-review"
            first = publish_edition_blind_review_artifacts(make_edition(), output)
            resumed = publish_edition_blind_review_artifacts(make_edition(), output)
            self.assertEqual(first, resumed)

            changed = make_edition()
            changed.chapters[0].content = "新的已冻结版本文本。"
            changed.chapters[0].content_hash = hashlib.sha256(
                changed.chapters[0].content.encode("utf-8")
            ).hexdigest()
            with self.assertRaisesRegex(EditionBlindReviewError, "conflicts"):
                publish_edition_blind_review_artifacts(changed, output)

            packet_path = output / "reader" / "reader_packet.zip"
            self.assertEqual(packet_path.read_bytes(), first[1].read_bytes())

    def test_runner_blind_review_requires_all_unchanged_export_checkpoints(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            exports = {}
            for export_format in ("zip", "docx", "epub"):
                path = root / f"edition.{export_format}"
                content = f"frozen {export_format} export".encode("utf-8")
                path.write_bytes(content)
                exports[export_format] = {
                    "path": str(path),
                    "sha256": hashlib.sha256(content).hexdigest(),
                }

            output = root / "human-review"
            first = publish_verified_edition_blind_review_artifacts(
                make_edition(), output, exports,
            )
            resumed = publish_verified_edition_blind_review_artifacts(
                make_edition(), output, exports,
            )
            self.assertEqual(first, resumed)
            self.assertEqual(
                hashlib.sha256(first[1].read_bytes()).hexdigest(),
                first[0]["reader_packet_sha256"],
            )

            exports["epub"]["path"] = str(root / "missing.epub")
            with self.assertRaisesRegex(EditionBlindReviewError, "cannot be verified"):
                publish_verified_edition_blind_review_artifacts(
                    make_edition(), root / "incomplete-review", exports,
                )
            self.assertFalse((root / "incomplete-review").exists())

    def test_runner_blind_review_rejects_export_hash_drift_before_publishing(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            exports = {}
            for export_format in ("zip", "docx", "epub"):
                path = root / f"edition.{export_format}"
                path.write_bytes(f"accepted {export_format}".encode("utf-8"))
                exports[export_format] = {
                    "path": str(path),
                    "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                }
            (root / "edition.docx").write_bytes(b"changed after checkpoint")

            output = root / "human-review"
            with self.assertRaisesRegex(EditionBlindReviewError, "checkpoint SHA-256"):
                publish_verified_edition_blind_review_artifacts(
                    make_edition(), output, exports,
                )
            self.assertFalse(output.exists())

            del exports["epub"]
            with self.assertRaisesRegex(EditionBlindReviewError, "ZIP, DOCX, and EPUB"):
                publish_verified_edition_blind_review_artifacts(
                    make_edition(), output, exports,
                )

    def test_frozen_edition_and_each_accepted_body_hash_are_required(self) -> None:
        edition = make_edition()
        edition.chapters[0].content = "改动后的正文。"
        with self.assertRaisesRegex(EditionBlindReviewError, "content hash mismatch"):
            create_edition_blind_review_artifacts(edition)

        edition = make_edition()
        edition.status = "draft"
        with self.assertRaisesRegex(EditionBlindReviewError, "frozen Edition"):
            create_edition_blind_review_artifacts(edition)

    def test_merge_records_human_scores_but_never_auto_passes_release(self) -> None:
        packet, mapping = self.artifacts()
        result = merge_edition_human_rating(
            packet_bytes=packet,
            mapping=mapping,
            rating_payload=make_rating("a" * 32),
        )
        self.assertTrue(result["numeric_threshold_met"])
        self.assertEqual(
            result["human_quality_status"],
            "numeric_threshold_met_pending_organizer_adjudication",
        )
        self.assertEqual(result["independence_status"], "reader_attested_pending_organizer_verification")
        self.assertEqual(result["release_decision"], "pending")
        self.assertIn("edition_snapshot_sha256", result["edition_binding"])

    def test_below_threshold_is_preserved_as_failure(self) -> None:
        packet, mapping = self.artifacts()
        rating = make_rating("a" * 32, overall_score=79)
        result = merge_edition_human_rating(
            packet_bytes=packet, mapping=mapping, rating_payload=rating,
        )
        self.assertFalse(result["numeric_threshold_met"])
        self.assertEqual(result["human_quality_status"], "below_protocol_threshold")
        self.assertEqual(result["release_decision"], "pending")

        rating = make_rating("a" * 32, overall_score=90)
        rating["dimensions"]["pacing"] = 69
        result = merge_edition_human_rating(
            packet_bytes=packet, mapping=mapping, rating_payload=rating,
        )
        self.assertFalse(result["numeric_threshold_met"])

        rating = make_rating("a" * 32, overall_score=90)
        rating["dimensions"]["pacing"] = 69
        result = merge_edition_human_rating(
            packet_bytes=packet, mapping=mapping, rating_payload=rating,
        )
        self.assertFalse(result["numeric_threshold_met"])

    def test_blocking_issue_quote_must_match_the_referenced_chapter(self) -> None:
        packet, mapping = self.artifacts()
        valid = make_rating("a" * 32)
        valid["blocking_findings"] = [{
            "chapter_number": 1,
            "excerpt": "铜铃没有响。",
            "reader_reason": "下一章把铜铃写成已经响过，但没有解释声音来源。",
        }]
        result = merge_edition_human_rating(
            packet_bytes=packet, mapping=mapping, rating_payload=valid,
        )
        self.assertEqual(result["blocking_finding_count"], 1)
        self.assertEqual(result["blocking_finding_status"], "reported_pending_organizer_adjudication")

        invalid = make_rating("a" * 32)
        invalid["blocking_findings"] = [{
            "chapter_number": 1,
            "excerpt": "这句原文并不存在。",
            "reader_reason": "conflict",
        }]
        with self.assertRaisesRegex(EditionBlindReviewError, "excerpt is not present"):
            merge_edition_human_rating(
                packet_bytes=packet, mapping=mapping, rating_payload=invalid,
            )

    def test_finding_requires_meaningful_excerpt_and_reason(self) -> None:
        packet, mapping = self.artifacts()
        for key in ("excerpt", "reader_reason"):
            finding = {"chapter_number": 1, "excerpt": "铜铃没有响。", "reader_reason": "动作矛盾"}
            finding[key] = "　  "
            with self.subTest(field=key), self.assertRaisesRegex(EditionBlindReviewError, "human rating is invalid"):
                merge_edition_human_rating(
                    packet_bytes=packet, mapping=mapping,
                    rating_payload=make_rating("a" * 32, blocking_findings=[finding]),
                )

    def test_tampered_packet_and_mismatched_rating_are_rejected(self) -> None:
        packet, mapping = self.artifacts()
        with self.assertRaisesRegex(EditionBlindReviewError, "SHA-256"):
            merge_edition_human_rating(
                packet_bytes=packet + b"tamper",
                mapping=mapping,
                rating_payload=make_rating("a" * 32),
            )
        with self.assertRaisesRegex(EditionBlindReviewError, "sample id"):
            merge_edition_human_rating(
                packet_bytes=packet,
                mapping=mapping,
                rating_payload=make_rating("c" * 32),
            )
        altered_mapping = json.loads(json.dumps(mapping))
        altered_mapping["edition"]["edition_number"] = 2
        with self.assertRaisesRegex(EditionBlindReviewError, "identity digest"):
            merge_edition_human_rating(
                packet_bytes=packet,
                mapping=altered_mapping,
                rating_payload=make_rating("a" * 32),
            )

    def test_malformed_manifest_and_chapter_map_fail_closed(self) -> None:
        packet, mapping = self.artifacts()

        def replace_manifest(manifest_bytes: bytes) -> bytes:
            output = io.BytesIO()
            with zipfile.ZipFile(io.BytesIO(packet), "r") as original:
                contents = {
                    name: original.read(name)
                    for name in original.namelist()
                }
            contents["packet_manifest.json"] = manifest_bytes
            with zipfile.ZipFile(output, "w") as changed:
                for name, content in contents.items():
                    changed.writestr(name, content)
            return output.getvalue()

        for manifest in (b"[]", b'{"files": {}, "files": {}}'):
            altered_mapping = json.loads(json.dumps(mapping))
            altered_packet = replace_manifest(manifest)
            altered_mapping["reader_packet_sha256"] = hashlib.sha256(
                altered_packet
            ).hexdigest()
            with self.subTest(manifest=manifest), self.assertRaisesRegex(
                EditionBlindReviewError, "manifest"
            ):
                merge_edition_human_rating(
                    packet_bytes=altered_packet,
                    mapping=altered_mapping,
                    rating_payload=make_rating("a" * 32),
                )

        malformed_mapping = json.loads(json.dumps(mapping))
        malformed_mapping["edition"]["chapters"][0] = "not-an-object"
        canonical_identity = json.dumps(
            malformed_mapping["edition"],
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        malformed_mapping["edition_snapshot_sha256"] = hashlib.sha256(
            canonical_identity
        ).hexdigest()
        with self.assertRaisesRegex(EditionBlindReviewError, "chapter map is malformed"):
            merge_edition_human_rating(
                packet_bytes=packet,
                mapping=malformed_mapping,
                rating_payload=make_rating("a" * 32),
            )

    def test_reader_must_attest_complete_and_independent_read(self) -> None:
        packet, mapping = self.artifacts()
        for field, value in (
            ("read_complete", False),
            ("independent_reader_attested", False),
        ):
            rating = make_rating("a" * 32, **{field: value})
            with self.subTest(field=field), self.assertRaises(EditionBlindReviewError):
                merge_edition_human_rating(
                    packet_bytes=packet, mapping=mapping, rating_payload=rating,
                )

    def test_export_cli_uses_read_only_database_and_separate_directories(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            database = root / "novels.db"
            edition = make_edition()
            with sqlite_connection(database) as connection:
                connection.execute(
                    "CREATE TABLE book_editions ("
                    "edition_id TEXT, novel_id TEXT, edition_number INTEGER, "
                    "title TEXT, status TEXT, review_status TEXT, snapshot_token TEXT, "
                    "project_revision INTEGER, story_bible_revision INTEGER, "
                    "novel_plan_revision INTEGER, chapters_json TEXT, review_json TEXT, "
                    "created_at TEXT, updated_at TEXT)"
                )
                connection.execute(
                    "INSERT INTO book_editions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        edition.edition_id, edition.novel_id, edition.edition_number,
                        edition.title, edition.status, edition.review_status,
                        edition.snapshot_token, edition.project_revision,
                        edition.story_bible_revision, edition.novel_plan_revision,
                        json.dumps([item.model_dump(mode="json") for item in edition.chapters]),
                        json.dumps(edition.review), edition.created_at, edition.updated_at,
                    ),
                )
            before = hashlib.sha256(database.read_bytes()).hexdigest()
            result = export_command(Namespace(
                data_root=root,
                database="novels.db",
                novel_id=edition.novel_id,
                edition_id=edition.edition_id,
                output_dir="human-review/run-1",
                sample_id="d" * 32,
            ))
            self.assertFalse(result["database_written"])
            self.assertEqual(result["release_decision"], "pending")
            self.assertEqual(hashlib.sha256(database.read_bytes()).hexdigest(), before)
            self.assertTrue((root / "human-review/run-1/reader/reader_packet.zip").is_file())
            self.assertTrue((root / "human-review/run-1/organizer/organizer_mapping.json").is_file())
            repeated = export_command(Namespace(
                data_root=root,
                database="novels.db",
                novel_id=edition.novel_id,
                edition_id=edition.edition_id,
                output_dir="human-review/run-1",
                sample_id="d" * 32,
            ))
            self.assertEqual(result["blind_sample_id"], repeated["blind_sample_id"])

    def test_cli_merge_binds_packet_mapping_and_rating_without_overwrite(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            export_root = root / "run-1"
            export_root.mkdir()
            packet, mapping = self.artifacts()
            packet_path = export_root / "reader_packet.zip"
            mapping_path = export_root / "organizer_mapping.json"
            rating_path = export_root / "rating.json"
            packet_path.write_bytes(packet)
            mapping_path.write_text(json.dumps(mapping), encoding="utf-8")
            rating_path.write_text(json.dumps(make_rating("a" * 32)), encoding="utf-8")
            output = export_root / "merged.json"
            result = merge_command(Namespace(
                data_root=root,
                packet=packet_path,
                mapping=mapping_path,
                rating=rating_path,
                output=output,
            ))
            self.assertEqual(result["release_decision"], "pending")
            with self.assertRaisesRegex(FileExistsError, "overwrite"):
                merge_command(Namespace(
                    data_root=root,
                    packet=packet_path,
                    mapping=mapping_path,
                    rating=rating_path,
                    output=output,
                ))

    def test_cli_rejects_paths_outside_isolated_root(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            outside = root.parent / f"{root.name}-outside.db"
            outside.write_bytes(b"not a database")
            self.addCleanup(lambda: outside.unlink(missing_ok=True))
            with self.assertRaisesRegex(ValueError, "under --data-root"):
                export_command(Namespace(
                    data_root=root,
                    database=outside,
                    novel_id="novel",
                    edition_id="edition",
                    output_dir="reader-output",
                    sample_id=None,
                ))


if __name__ == "__main__":
    unittest.main()
