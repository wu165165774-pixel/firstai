from __future__ import annotations

import io
import json
import unittest

from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from app.book_edition.schemas import BookEditionCreateRequest
from app.book_edition.service import BookEditionService
from app.manuscripts.schemas import ManuscriptAcceptRequest
from app.novel_exports import reader_compatibility
from app.novel_exports.reader_compatibility import (
    ReaderCompatibilityProbeError,
    probe_reader_compatibility,
)
from app.novel_exports.service import NovelExportService
from tests.test_manuscripts import ManuscriptFixture


class ReaderCompatibilityProbeTests(ManuscriptFixture, unittest.TestCase):
    @staticmethod
    def _content(label: str) -> str:
        return f"{label}。" * 200

    def _accept(self, chapter, label: str) -> None:
        run_id = self.create_workflow(
            chapter=chapter,
            contents=[self._content(label)],
        )
        imported = self.import_run(run_id)
        self.service.accept_revision(
            self.project.novel_id,
            imported.chapter.manuscript_chapter_id,
            imported.imported_revisions[-1].revision,
            ManuscriptAcceptRequest(
                expected_manuscript_revision=imported.chapter.revision,
            ),
        )

    def _reader_packages(self) -> tuple[Path, Path]:
        self._accept(self.chapter_one, "第一章正文")
        self._accept(self.chapter_two, "第二章正文")
        edition_service = BookEditionService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
            review_service=None,
        )
        review = edition_service.review_service.review(self.project.novel_id)
        edition, _ = edition_service.create(
            self.project.novel_id,
            BookEditionCreateRequest(
                snapshot_token=review.snapshot_token,
                expected_project_revision=review.project_revision,
                title="潮汐档案·兼容性验收",
            ),
        )
        exporter = NovelExportService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
        )
        docx = exporter.export_edition_format(
            self.project.novel_id,
            edition.edition_id,
            "docx",
        )
        epub = exporter.export_edition_format(
            self.project.novel_id,
            edition.edition_id,
            "epub",
        )
        root = Path(self.temp.name)
        docx_path = root / docx.filename
        epub_path = root / epub.filename
        docx_path.write_bytes(docx.content)
        epub_path.write_bytes(epub.content)
        return docx_path, epub_path

    def test_missing_external_tools_are_pending_and_never_pass(self) -> None:
        docx_path, epub_path = self._reader_packages()
        with (
            patch.object(
                reader_compatibility,
                "_resolve_executable",
                return_value=None,
            ),
            patch.object(
                reader_compatibility,
                "_resolve_libreoffice",
                return_value=None,
            ),
        ):
            report = probe_reader_compatibility(
                docx_path=docx_path,
                epub_path=epub_path,
            )
            output = io.StringIO()
            with redirect_stdout(output):
                exit_code = reader_compatibility.main(
                    ["--docx", str(docx_path), "--epub", str(epub_path)]
                )

        self.assertEqual(report["decision"], "pending_external")
        self.assertEqual(report["result"], "pending")
        self.assertEqual(report["packages"]["docx"]["internal"], "pass")
        self.assertEqual(
            report["external"]["epubcheck"]["status"], "unavailable"
        )
        self.assertEqual(
            report["external"]["libreoffice"]["status"], "unavailable"
        )
        self.assertEqual(exit_code, 2)
        self.assertEqual(
            json.loads(output.getvalue())["decision"], "pending_external"
        )

    def test_required_missing_external_tool_is_blocked(self) -> None:
        docx_path, epub_path = self._reader_packages()
        with (
            patch.object(
                reader_compatibility,
                "_resolve_executable",
                return_value=None,
            ),
            patch.object(
                reader_compatibility,
                "_resolve_libreoffice",
                return_value=None,
            ),
        ):
            report = probe_reader_compatibility(
                docx_path=docx_path,
                epub_path=epub_path,
                require_external=True,
            )

        self.assertEqual(report["decision"], "blocked")
        self.assertEqual(report["result"], "error")
        self.assertTrue(report["require_external"])

    def test_internal_preflight_blocks_before_external_processes(self) -> None:
        docx_path, epub_path = self._reader_packages()
        docx_path.write_bytes(b"not a DOCX package")
        with patch.object(reader_compatibility, "_run_command") as run:
            with self.assertRaisesRegex(
                ReaderCompatibilityProbeError,
                "internal package preflight failed",
            ):
                probe_reader_compatibility(
                    docx_path=docx_path,
                    epub_path=epub_path,
                    require_external=True,
                )
        run.assert_not_called()

    def test_external_probes_pass_with_versioned_audit_results(self) -> None:
        docx_path, epub_path = self._reader_packages()
        root = Path(self.temp.name)
        epubcheck_path = root / "epubcheck"
        libreoffice_path = root / "soffice"
        epubcheck_path.touch()
        libreoffice_path.touch()

        def run(command, *, timeout_seconds):
            self.assertEqual(timeout_seconds, 30)
            if "--help" in command:
                return reader_compatibility._CommandOutcome(
                    return_code=0,
                    stdout="EPUBCheck v5.3.0\n",
                )
            if "--version" in command:
                return reader_compatibility._CommandOutcome(
                    return_code=0,
                    stdout="LibreOffice 25.2.0.0\n",
                )
            if "--convert-to" in command:
                output_path = Path(command[command.index("--outdir") + 1])
                (output_path / f"{docx_path.stem}.pdf").write_bytes(
                    b"%PDF-1.7\nreader smoke\n%%EOF\n"
                )
                return reader_compatibility._CommandOutcome(
                    return_code=0,
                    stdout=f"convert {docx_path} -> output.pdf\n",
                )
            self.assertEqual(command[-1], "--failonwarnings")
            return reader_compatibility._CommandOutcome(
                return_code=0,
                stdout="No errors or warnings detected.\n",
            )

        with (
            patch.object(
                reader_compatibility,
                "_resolve_executable",
                return_value=str(epubcheck_path),
            ),
            patch.object(
                reader_compatibility,
                "_resolve_libreoffice",
                return_value=str(libreoffice_path),
            ),
            patch.object(
                reader_compatibility,
                "_run_command",
                side_effect=run,
            ),
        ):
            report = probe_reader_compatibility(
                docx_path=docx_path,
                epub_path=epub_path,
                require_external=True,
                timeout_seconds=30,
            )

        self.assertEqual(report["decision"], "pass")
        self.assertEqual(report["result"], "ok")
        self.assertEqual(report["external"]["epubcheck"]["status"], "pass")
        self.assertEqual(
            report["external"]["epubcheck"]["version"],
            "EPUBCheck v5.3.0",
        )
        self.assertEqual(
            report["external"]["libreoffice"]["status"], "pass"
        )
        self.assertNotIn(
            str(Path(self.temp.name).resolve()),
            report["external"]["libreoffice"]["diagnostic"],
        )

    def test_external_failure_is_blocking_and_diagnostics_are_bounded(self) -> None:
        docx_path, epub_path = self._reader_packages()
        root = Path(self.temp.name)
        epubcheck_path = root / "epubcheck"
        libreoffice_path = root / "soffice"
        epubcheck_path.touch()
        libreoffice_path.touch()

        def run(command, *, timeout_seconds):
            del timeout_seconds
            if "--help" in command:
                return reader_compatibility._CommandOutcome(
                    return_code=0,
                    stdout="EPUBCheck v5.3.0\n",
                )
            if "--version" in command:
                return reader_compatibility._CommandOutcome(
                    return_code=0,
                    stdout="LibreOffice 25.2.0.0\n",
                )
            if "--convert-to" in command:
                output_path = Path(command[command.index("--outdir") + 1])
                (output_path / f"{docx_path.stem}.pdf").write_bytes(
                    b"%PDF-1.7\nreader smoke\n%%EOF\n"
                )
                return reader_compatibility._CommandOutcome(return_code=0)
            return reader_compatibility._CommandOutcome(
                return_code=1,
                stderr=f"{epub_path.resolve()}: ERROR " + "x" * 5000,
            )

        with (
            patch.object(
                reader_compatibility,
                "_resolve_executable",
                return_value=str(epubcheck_path),
            ),
            patch.object(
                reader_compatibility,
                "_resolve_libreoffice",
                return_value=str(libreoffice_path),
            ),
            patch.object(
                reader_compatibility,
                "_run_command",
                side_effect=run,
            ),
        ):
            report = probe_reader_compatibility(
                docx_path=docx_path,
                epub_path=epub_path,
            )

        epubcheck = report["external"]["epubcheck"]
        self.assertEqual(report["decision"], "blocked")
        self.assertEqual(epubcheck["status"], "failed")
        self.assertNotIn(str(epub_path.resolve()), epubcheck["diagnostic"])
        self.assertIn(epub_path.name, epubcheck["diagnostic"])
        self.assertTrue(epubcheck["diagnostic"].endswith("...[truncated]"))


if __name__ == "__main__":
    unittest.main()
