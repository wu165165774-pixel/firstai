from __future__ import annotations

import base64
import hashlib
import io
import json
import unittest
import zipfile
from unittest.mock import patch
from xml.etree import ElementTree

from app.api.v1 import book_editions as book_editions_api
from app.api.v1 import exports as exports_api
from app.book_edition.schemas import (
    BookEditionChapter,
    BookEditionCoverInput,
    BookEditionCreateRequest,
    BookEditionLayout,
    BookEditionPublicationMetadata,
)
from app.book_edition.service import BookEditionReviewRequiredError, BookEditionService
from app.book_edition.storage import (
    BookEditionConflictError,
    book_edition_layout_v3_payload,
    book_edition_layout_v4_payload,
    book_edition_layout_v5_payload,
    book_edition_layout_v6_payload,
    book_edition_layout_v7_payload,
    book_edition_layout_v8_payload,
    book_edition_layout_v9_payload,
    book_edition_layout_v10_payload,
    book_edition_layout_v11_payload,
)
from app.manuscripts.schemas import ManuscriptAcceptRequest
from app.novel_exports.service import (
    NovelExportIntegrityError,
    NovelExportService,
)
from sqlite_test_utils import sqlite_connection
from test_manuscripts import ManuscriptFixture


class BookEditionTests(ManuscriptFixture, unittest.TestCase):
    COVER_PNG = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
    )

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

    def _service(self) -> BookEditionService:
        return BookEditionService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
            review_service=None,
        )

    def test_freeze_is_append_only_and_deduplicated_by_snapshot(self) -> None:
        self._accept(self.chapter_one, "第一章推进")
        self._accept(self.chapter_two, "第二章推进")
        service = self._service()
        review = service.review_service.review(self.project.novel_id)
        self.assertEqual(review.status, "pass")

        edition, deduplicated = service.create(
            self.project.novel_id,
            BookEditionCreateRequest(
                snapshot_token=review.snapshot_token,
                expected_project_revision=review.project_revision,
                title="潮汐档案·定稿",
            ),
        )
        self.assertFalse(deduplicated)
        self.assertEqual(edition.status, "frozen")
        self.assertEqual(edition.chapter_count, 2)
        self.assertEqual(
            edition.chapters[0].content_hash,
            hashlib.sha256(edition.chapters[0].content.encode()).hexdigest(),
        )
        self.assertEqual(edition.chapters[0].content, self._content("第一章推进"))

        same, deduplicated = service.create(
            self.project.novel_id,
            BookEditionCreateRequest(
                snapshot_token=review.snapshot_token,
                expected_project_revision=review.project_revision,
                title="潮汐档案·定稿",
            ),
        )
        self.assertTrue(deduplicated)
        self.assertEqual(same.edition_id, edition.edition_id)
        self.assertEqual(service.list(self.project.novel_id)[0].edition_id, edition.edition_id)

    def test_title_change_for_same_snapshot_is_conflict(self) -> None:
        self._accept(self.chapter_one, "第一章推进")
        self._accept(self.chapter_two, "第二章推进")
        service = self._service()
        review = service.review_service.review(self.project.novel_id)
        service.create(
            self.project.novel_id,
            BookEditionCreateRequest(
                snapshot_token=review.snapshot_token,
                expected_project_revision=review.project_revision,
                title="原始标题",
            ),
        )
        with self.assertRaises(BookEditionConflictError):
            service.create(
                self.project.novel_id,
                BookEditionCreateRequest(
                    snapshot_token=review.snapshot_token,
                    expected_project_revision=review.project_revision,
                    title="另一标题",
                ),
            )

    def test_publication_metadata_is_frozen_and_exported(self) -> None:
        self._accept(self.chapter_one, "第一章正文")
        self._accept(self.chapter_two, "第二章正文")
        service = self._service()
        review = service.review_service.review(self.project.novel_id)
        publication = BookEditionPublicationMetadata(
            author="林墨",
            subtitle="潮汐档案",
            description="一部关于灯塔与回声的小说。",
            publisher="镜港出版社",
            language="zh-CN",
            copyright_notice="Copyright 2026 林墨",
        )
        edition, _ = service.create(
            self.project.novel_id,
            BookEditionCreateRequest(
                snapshot_token=review.snapshot_token,
                expected_project_revision=review.project_revision,
                publication=publication,
            ),
        )
        self.assertEqual(edition.publication, publication)
        reloaded = service.get(self.project.novel_id, edition.edition_id)
        self.assertEqual(reloaded.publication, publication)
        exporter = NovelExportService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
        )
        zip_bundle = exporter.export_edition(
            self.project.novel_id,
            edition.edition_id,
        )
        with zipfile.ZipFile(io.BytesIO(zip_bundle.content)) as archive:
            book = json.loads(archive.read("book.json"))
            self.assertEqual(book["publication"], publication.model_dump())
            manifest = json.loads(archive.read("manifest.json"))
            self.assertEqual(
                manifest["edition"]["publication"],
                publication.model_dump(),
            )
            accepted_markdown = archive.read("manuscript/accepted.md").decode()
            self.assertIn("## 潮汐档案", accepted_markdown)
            self.assertIn("作者：林墨", accepted_markdown)
            self.assertIn("## 版权信息", accepted_markdown)
            self.assertIn("出版社：镜港出版社", accepted_markdown)
            self.assertIn("Copyright 2026 林墨", accepted_markdown)

        docx = exporter.export_edition_format(
            self.project.novel_id,
            edition.edition_id,
            "docx",
        )
        with zipfile.ZipFile(io.BytesIO(docx.content)) as archive:
            core_xml = archive.read("docProps/core.xml").decode()
            self.assertIn("林墨", core_xml)
            self.assertIn("一部关于灯塔与回声的小说。", core_xml)
            document_xml = archive.read("word/document.xml")
            document_root = ElementTree.fromstring(document_xml)
            document_text = "".join(document_root.itertext())
            self.assertIn("潮汐档案", document_text)
            self.assertIn("版权信息", document_text)
            self.assertIn("镜港出版社", document_text)
            self.assertIn("Copyright 2026 林墨", document_text)
            page_breaks = [
                item
                for item in document_root.iter()
                if item.tag.endswith("}br") and item.attrib
            ]
            self.assertGreaterEqual(len(page_breaks), 2)
            docx_manifest = json.loads(
                archive.read("docProps/edition-manifest.json")
            )
            self.assertEqual(
                docx_manifest["layout"],
                {"title_page": True, "copyright_page": True},
            )

        epub = exporter.export_edition_format(
            self.project.novel_id,
            edition.edition_id,
            "epub",
        )
        with zipfile.ZipFile(io.BytesIO(epub.content)) as archive:
            package_xml = archive.read("OEBPS/package.opf").decode()
            self.assertIn("镜港出版社", package_xml)
            self.assertIn("Copyright 2026 林墨", package_xml)
            self.assertIn("OEBPS/title.xhtml", archive.namelist())
            self.assertIn("OEBPS/copyright.xhtml", archive.namelist())
            title_page = archive.read("OEBPS/title.xhtml").decode()
            copyright_page = archive.read("OEBPS/copyright.xhtml").decode()
            self.assertIn("潮汐档案", title_page)
            self.assertIn("林墨", title_page)
            self.assertIn("镜港出版社", copyright_page)
            self.assertIn("Copyright 2026 林墨", copyright_page)
            epub_manifest = json.loads(
                archive.read("OEBPS/edition-manifest.json")
            )
            self.assertEqual(
                epub_manifest["layout"],
                {"title_page": True, "copyright_page": True},
            )
        with self.assertRaisesRegex(
            BookEditionConflictError,
            "different publication metadata",
        ):
            service.create(
                self.project.novel_id,
                BookEditionCreateRequest(
                    snapshot_token=review.snapshot_token,
                    expected_project_revision=review.project_revision,
                    publication=publication.model_copy(update={"author": "另一位作者"}),
                ),
            )

    def test_configurable_layout_is_frozen_and_rendered(self) -> None:
        self._accept(self.chapter_one, "第一章正文")
        self._accept(self.chapter_two, "第二章正文")
        service = self._service()
        review = service.review_service.review(self.project.novel_id)
        layout = BookEditionLayout(
            page_size="a5",
            font_family="Noto Serif CJK SC",
            margin_mm=12,
            font_size_pt=14,
            line_spacing=2,
            paragraph_indent_em=2,
            text_align="justify",
            chapter_page_break=True,
            include_toc=True,
        )
        edition, deduplicated = service.create(
            self.project.novel_id,
            BookEditionCreateRequest(
                snapshot_token=review.snapshot_token,
                expected_project_revision=review.project_revision,
                layout=layout,
            ),
        )
        self.assertFalse(deduplicated)
        self.assertEqual(edition.layout, layout)
        self.assertEqual(edition._payload_digest_version, 3)
        expected_layout = book_edition_layout_v3_payload(layout)
        self.assertEqual(
            service.get(self.project.novel_id, edition.edition_id).layout,
            layout,
        )

        exporter = NovelExportService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
        )
        zip_bundle = exporter.export_edition(
            self.project.novel_id, edition.edition_id
        )
        with zipfile.ZipFile(io.BytesIO(zip_bundle.content)) as archive:
            book = json.loads(archive.read("book.json"))
            self.assertEqual(book["layout"], expected_layout)
            manifest = json.loads(archive.read("manifest.json"))
            self.assertEqual(
                manifest["edition"]["formatting"],
                expected_layout,
            )

        docx = exporter.export_edition_format(
            self.project.novel_id, edition.edition_id, "docx"
        )
        with zipfile.ZipFile(io.BytesIO(docx.content)) as archive:
            document = archive.read("word/document.xml").decode()
            styles = archive.read("word/styles.xml").decode()
            self.assertIn('w:w="8391" w:h="11906"', document)
            self.assertIn('w:top="680" w:right="680"', document)
            self.assertIn('w:jc w:val="both"', document)
            self.assertIn('w:spacing w:line="480"', document)
            self.assertIn('w:firstLineChars="200"', document)
            self.assertIn('w:rFonts w:ascii="Noto Serif CJK SC"', styles)
            self.assertIn('w:sz w:val="28"', styles)
            self.assertIn("目录", document)
            self.assertGreaterEqual(document.count('w:type="page"'), 3)
            manifest = json.loads(
                archive.read("docProps/edition-manifest.json")
            )
            self.assertEqual(manifest["formatting"], expected_layout)

        epub = exporter.export_edition_format(
            self.project.novel_id, edition.edition_id, "epub"
        )
        with zipfile.ZipFile(io.BytesIO(epub.content)) as archive:
            stylesheet = archive.read("OEBPS/styles/edition.css").decode()
            self.assertIn("size: a5", stylesheet)
            self.assertIn("font-size: 14pt", stylesheet)
            self.assertIn("line-height: 2.0", stylesheet)
            self.assertIn("text-indent: 2.0em", stylesheet)
            self.assertIn("text-align: justify", stylesheet)
            self.assertIn("break-before: page", stylesheet)
            self.assertIn("OEBPS/contents.xhtml", archive.namelist())
            self.assertIn("contents-page", archive.read("OEBPS/package.opf").decode())
            self.assertIn(
                'class="chapter"',
                archive.read("OEBPS/chapter-000002.xhtml").decode(),
            )
            manifest = json.loads(
                archive.read("OEBPS/edition-manifest.json")
            )
            self.assertEqual(manifest["formatting"], expected_layout)

        with self.assertRaisesRegex(BookEditionConflictError, "different layout"):
            service.create(
                self.project.novel_id,
                BookEditionCreateRequest(
                    snapshot_token=review.snapshot_token,
                    expected_project_revision=review.project_revision,
                    layout=layout.model_copy(update={"font_size_pt": 13}),
                ),
            )

    def test_running_matter_is_v4_frozen_and_rendered(self) -> None:
        self._accept(self.chapter_one, "第一章正文")
        self._accept(self.chapter_two, "第二章正文")
        service = self._service()
        review = service.review_service.review(self.project.novel_id)
        layout = BookEditionLayout(
            page_size="a5",
            running_header="book_title",
            running_footer="book_title",
            page_numbers=True,
        )
        request = BookEditionCreateRequest(
            snapshot_token=review.snapshot_token,
            expected_project_revision=review.project_revision,
            title='潮汐"档案',
            layout=layout,
        )
        edition, deduplicated = service.create(
            self.project.novel_id,
            request,
        )
        self.assertFalse(deduplicated)
        self.assertEqual(edition._payload_digest_version, 4)
        self.assertEqual(edition.layout, layout)
        expected_layout = book_edition_layout_v4_payload(layout)
        self.assertEqual(
            service.get(self.project.novel_id, edition.edition_id).layout,
            layout,
        )
        with sqlite_connection(self.novel_db) as conn:
            stored_review = json.loads(
                conn.execute(
                    "SELECT review_json FROM book_editions WHERE edition_id = ?",
                    (edition.edition_id,),
                ).fetchone()[0]
            )
        self.assertIn("_edition_layout_v2", stored_review)
        self.assertIn("_edition_payload_digest_v4", stored_review)
        self.assertEqual(stored_review["_edition_layout_v2"], expected_layout)
        self.assertNotIn("_edition_layout_v1", stored_review)
        self.assertNotIn("_edition_payload_digest_v3", stored_review)

        same, deduplicated = service.create(self.project.novel_id, request)
        self.assertTrue(deduplicated)
        self.assertEqual(same.edition_id, edition.edition_id)
        with self.assertRaisesRegex(BookEditionConflictError, "different layout"):
            service.create(
                self.project.novel_id,
                request.model_copy(
                    update={
                        "layout": layout.model_copy(
                            update={"page_numbers": False}
                        )
                    }
                ),
            )

        exporter = NovelExportService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
        )
        zip_bundle = exporter.export_edition(
            self.project.novel_id, edition.edition_id
        )
        with zipfile.ZipFile(io.BytesIO(zip_bundle.content)) as archive:
            book = json.loads(archive.read("book.json"))
            manifest = json.loads(archive.read("manifest.json"))
            self.assertEqual(book["layout"], expected_layout)
            self.assertEqual(
                manifest["edition"]["formatting"], expected_layout
            )

        docx = exporter.export_edition_format(
            self.project.novel_id, edition.edition_id, "docx"
        )
        self.assertEqual(
            docx.content,
            exporter.export_edition_format(
                self.project.novel_id, edition.edition_id, "docx"
            ).content,
        )
        with zipfile.ZipFile(io.BytesIO(docx.content)) as archive:
            self.assertIn("word/header1.xml", archive.namelist())
            self.assertIn("word/footer1.xml", archive.namelist())
            document = archive.read("word/document.xml")
            relationships = archive.read(
                "word/_rels/document.xml.rels"
            ).decode()
            header = archive.read("word/header1.xml")
            footer = archive.read("word/footer1.xml")
            ElementTree.fromstring(document)
            ElementTree.fromstring(header)
            ElementTree.fromstring(footer)
            self.assertIn(b'r:id="rIdHeader"', document)
            self.assertIn(b'r:id="rIdFooter"', document)
            self.assertIn("relationships/header", relationships)
            self.assertIn("relationships/footer", relationships)
            self.assertIn('潮汐"档案'.encode(), header)
            self.assertIn('潮汐"档案'.encode(), footer)
            self.assertIn(b'w:instr=" PAGE "', footer)

        epub = exporter.export_edition_format(
            self.project.novel_id, edition.edition_id, "epub"
        )
        self.assertEqual(
            epub.content,
            exporter.export_edition_format(
                self.project.novel_id, edition.edition_id, "epub"
            ).content,
        )
        with zipfile.ZipFile(io.BytesIO(epub.content)) as archive:
            stylesheet = archive.read("OEBPS/styles/edition.css").decode()
            self.assertNotIn("@top-center", stylesheet)
            self.assertNotIn("@bottom-center", stylesheet)
            self.assertNotIn("counter(page)", stylesheet)

        with sqlite_connection(self.novel_db) as conn:
            stored_review["_edition_layout_v2"]["page_numbers"] = False
            conn.execute(
                "UPDATE book_editions SET review_json = ? WHERE edition_id = ?",
                (
                    json.dumps(stored_review, ensure_ascii=False),
                    edition.edition_id,
                ),
            )
            conn.commit()
        with self.assertRaisesRegex(
            NovelExportIntegrityError,
            "payload digest mismatch",
        ):
            exporter.export_edition(self.project.novel_id, edition.edition_id)

    def test_advanced_pagination_is_v5_frozen_and_rendered(self) -> None:
        self._accept(self.chapter_one, "第一章正文")
        self._accept(self.chapter_two, "第二章正文")
        service = self._service()
        review = service.review_service.review(self.project.novel_id)
        layout = BookEditionLayout(
            running_header="book_title",
            running_footer="book_title",
            page_numbers=True,
            suppress_first_page_running_matter=True,
            page_number_start=7,
        )
        request = BookEditionCreateRequest(
            snapshot_token=review.snapshot_token,
            expected_project_revision=review.project_revision,
            layout=layout,
        )
        edition, deduplicated = service.create(
            self.project.novel_id,
            request,
        )
        self.assertFalse(deduplicated)
        self.assertEqual(edition._payload_digest_version, 5)
        self.assertEqual(edition.layout, layout)
        with sqlite_connection(self.novel_db) as conn:
            stored_review = json.loads(
                conn.execute(
                    "SELECT review_json FROM book_editions WHERE edition_id = ?",
                    (edition.edition_id,),
                ).fetchone()[0]
            )
        self.assertEqual(
            stored_review["_edition_layout_v3"],
            book_edition_layout_v5_payload(layout),
        )
        self.assertNotIn(
            "widow_orphan_control",
            stored_review["_edition_layout_v3"],
        )
        self.assertIn("_edition_payload_digest_v5", stored_review)
        self.assertNotIn("_edition_layout_v2", stored_review)
        self.assertNotIn("_edition_payload_digest_v4", stored_review)

        same, deduplicated = service.create(self.project.novel_id, request)
        self.assertTrue(deduplicated)
        self.assertEqual(same.edition_id, edition.edition_id)
        exporter = NovelExportService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
        )
        zip_bundle = exporter.export_edition(
            self.project.novel_id,
            edition.edition_id,
        )
        with zipfile.ZipFile(io.BytesIO(zip_bundle.content)) as archive:
            book = json.loads(archive.read("book.json"))
            manifest = json.loads(archive.read("manifest.json"))
            self.assertEqual(
                book["layout"],
                book_edition_layout_v5_payload(layout),
            )
            self.assertEqual(
                manifest["edition"]["formatting"],
                book_edition_layout_v5_payload(layout),
            )

        docx = exporter.export_edition_format(
            self.project.novel_id,
            edition.edition_id,
            "docx",
        )
        with zipfile.ZipFile(io.BytesIO(docx.content)) as archive:
            document = archive.read("word/document.xml")
            ElementTree.fromstring(document)
            self.assertIn(b'<w:pgNumType w:start="7"/>', document)
            self.assertIn(b"<w:titlePg/>", document)
            self.assertIn("word/header1.xml", archive.namelist())
            self.assertIn("word/footer1.xml", archive.namelist())

        epub = exporter.export_edition_format(
            self.project.novel_id,
            edition.edition_id,
            "epub",
        )
        with zipfile.ZipFile(io.BytesIO(epub.content)) as archive:
            stylesheet = archive.read("OEBPS/styles/edition.css").decode()
            self.assertNotIn("counter-reset", stylesheet)
            self.assertNotIn("@page:first", stylesheet)

        with sqlite_connection(self.novel_db) as conn:
            stored_review["_edition_layout_v3"]["page_number_start"] = 8
            conn.execute(
                "UPDATE book_editions SET review_json = ? WHERE edition_id = ?",
                (
                    json.dumps(stored_review, ensure_ascii=False),
                    edition.edition_id,
                ),
            )
            conn.commit()
        with self.assertRaisesRegex(
            NovelExportIntegrityError,
            "payload digest mismatch",
        ):
            exporter.export_edition(self.project.novel_id, edition.edition_id)

    def test_widow_orphan_control_is_v6_frozen_and_rendered(self) -> None:
        self._accept(self.chapter_one, "第一章正文")
        self._accept(self.chapter_two, "第二章正文")
        service = self._service()
        review = service.review_service.review(self.project.novel_id)
        layout = BookEditionLayout(widow_orphan_control=True)
        request = BookEditionCreateRequest(
            snapshot_token=review.snapshot_token,
            expected_project_revision=review.project_revision,
            layout=layout,
        )
        edition, deduplicated = service.create(
            self.project.novel_id,
            request,
        )
        self.assertFalse(deduplicated)
        self.assertEqual(edition._payload_digest_version, 6)
        expected_layout = book_edition_layout_v6_payload(layout)
        with sqlite_connection(self.novel_db) as conn:
            stored_review = json.loads(
                conn.execute(
                    "SELECT review_json FROM book_editions WHERE edition_id = ?",
                    (edition.edition_id,),
                ).fetchone()[0]
            )
        self.assertEqual(stored_review["_edition_layout_v4"], expected_layout)
        self.assertNotIn("chapter_start_on_right_page", expected_layout)
        self.assertIn("_edition_payload_digest_v6", stored_review)
        self.assertNotIn("_edition_layout_v3", stored_review)
        self.assertNotIn("_edition_payload_digest_v5", stored_review)

        same, deduplicated = service.create(self.project.novel_id, request)
        self.assertTrue(deduplicated)
        self.assertEqual(same.edition_id, edition.edition_id)
        exporter = NovelExportService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
        )
        zip_bundle = exporter.export_edition(
            self.project.novel_id,
            edition.edition_id,
        )
        with zipfile.ZipFile(io.BytesIO(zip_bundle.content)) as archive:
            book = json.loads(archive.read("book.json"))
            manifest = json.loads(archive.read("manifest.json"))
            self.assertEqual(book["layout"], expected_layout)
            self.assertEqual(
                manifest["edition"]["formatting"],
                expected_layout,
            )

        docx = exporter.export_edition_format(
            self.project.novel_id,
            edition.edition_id,
            "docx",
        )
        self.assertEqual(
            docx.content,
            exporter.export_edition_format(
                self.project.novel_id,
                edition.edition_id,
                "docx",
            ).content,
        )
        with zipfile.ZipFile(io.BytesIO(docx.content)) as archive:
            document = archive.read("word/document.xml")
            ElementTree.fromstring(document)
            self.assertEqual(document.count(b"<w:widowControl/>"), 2)
            self.assertEqual(document.count(b"<w:keepNext/>"), 2)

        epub = exporter.export_edition_format(
            self.project.novel_id,
            edition.edition_id,
            "epub",
        )
        with zipfile.ZipFile(io.BytesIO(epub.content)) as archive:
            stylesheet = archive.read("OEBPS/styles/edition.css").decode()
            chapter = archive.read("OEBPS/chapter-000001.xhtml").decode()
            self.assertIn(
                ".chapter p { widows: 2; orphans: 2; }",
                stylesheet,
            )
            self.assertIn(
                ".chapter h1 { break-after: avoid; page-break-after: avoid; }",
                stylesheet,
            )
            self.assertIn('<body class="chapter">', chapter)

        with sqlite_connection(self.novel_db) as conn:
            stored_review["_edition_layout_v4"]["widow_orphan_control"] = False
            conn.execute(
                "UPDATE book_editions SET review_json = ? WHERE edition_id = ?",
                (
                    json.dumps(stored_review, ensure_ascii=False),
                    edition.edition_id,
                ),
            )
            conn.commit()
        with self.assertRaisesRegex(
            NovelExportIntegrityError,
            "payload digest mismatch",
        ):
            exporter.export_edition(self.project.novel_id, edition.edition_id)

    def test_chapter_right_page_is_v7_frozen_and_rendered(self) -> None:
        self._accept(self.chapter_one, "第一章正文")
        self._accept(self.chapter_two, "第二章正文")
        service = self._service()
        review = service.review_service.review(self.project.novel_id)
        layout = BookEditionLayout(
            chapter_page_break=True,
            running_header="book_title",
            running_footer="book_title",
            page_numbers=True,
            suppress_first_page_running_matter=True,
            page_number_start=7,
            widow_orphan_control=True,
            chapter_start_on_right_page=True,
        )
        request = BookEditionCreateRequest(
            snapshot_token=review.snapshot_token,
            expected_project_revision=review.project_revision,
            layout=layout,
        )
        edition, deduplicated = service.create(
            self.project.novel_id,
            request,
        )
        self.assertFalse(deduplicated)
        self.assertEqual(edition._payload_digest_version, 7)
        expected_layout = book_edition_layout_v7_payload(layout)
        self.assertNotIn("mirrored_running_headers", expected_layout)
        with sqlite_connection(self.novel_db) as conn:
            stored_review = json.loads(
                conn.execute(
                    "SELECT review_json FROM book_editions WHERE edition_id = ?",
                    (edition.edition_id,),
                ).fetchone()[0]
            )
        self.assertEqual(stored_review["_edition_layout_v5"], expected_layout)
        self.assertIn("_edition_payload_digest_v7", stored_review)
        self.assertNotIn("_edition_layout_v4", stored_review)
        self.assertNotIn("_edition_payload_digest_v6", stored_review)

        same, deduplicated = service.create(self.project.novel_id, request)
        self.assertTrue(deduplicated)
        self.assertEqual(same.edition_id, edition.edition_id)
        exporter = NovelExportService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
        )
        zip_bundle = exporter.export_edition(
            self.project.novel_id,
            edition.edition_id,
        )
        with zipfile.ZipFile(io.BytesIO(zip_bundle.content)) as archive:
            book = json.loads(archive.read("book.json"))
            manifest = json.loads(archive.read("manifest.json"))
            self.assertEqual(book["layout"], expected_layout)
            self.assertEqual(
                manifest["edition"]["formatting"],
                expected_layout,
            )

        docx = exporter.export_edition_format(
            self.project.novel_id,
            edition.edition_id,
            "docx",
        )
        self.assertEqual(
            docx.content,
            exporter.export_edition_format(
                self.project.novel_id,
                edition.edition_id,
                "docx",
            ).content,
        )
        with zipfile.ZipFile(io.BytesIO(docx.content)) as archive:
            document = archive.read("word/document.xml")
            core_manifest = json.loads(
                archive.read("docProps/edition-manifest.json")
            )
            ElementTree.fromstring(document)
            self.assertEqual(document.count(b"<w:sectPr>"), 3)
            self.assertEqual(
                document.count(b'<w:type w:val="oddPage"/>'),
                2,
            )
            self.assertEqual(
                document.count(b'r:id="rIdHeader"'),
                3,
            )
            self.assertEqual(
                document.count(b'r:id="rIdFooter"'),
                3,
            )
            self.assertEqual(
                document.count(b'<w:pgNumType w:start="7"/>'),
                1,
            )
            self.assertEqual(document.count(b"<w:titlePg/>"), 1)
            self.assertEqual(document.count(b'<w:br w:type="page"/>'), 0)
            self.assertEqual(document.count(b"<w:widowControl/>"), 2)
            self.assertEqual(document.count(b"<w:keepNext/>"), 2)
            self.assertEqual(core_manifest["formatting"], expected_layout)

        epub = exporter.export_edition_format(
            self.project.novel_id,
            edition.edition_id,
            "epub",
        )
        self.assertEqual(
            epub.content,
            exporter.export_edition_format(
                self.project.novel_id,
                edition.edition_id,
                "epub",
            ).content,
        )
        with zipfile.ZipFile(io.BytesIO(epub.content)) as archive:
            stylesheet = archive.read("OEBPS/styles/edition.css").decode()
            chapter = archive.read("OEBPS/chapter-000001.xhtml").decode()
            core_manifest = json.loads(
                archive.read("OEBPS/edition-manifest.json")
            )
            self.assertIn(
                "break-before: right; page-break-before: right;",
                stylesheet,
            )
            self.assertIn('<body class="chapter">', chapter)
            self.assertEqual(core_manifest["formatting"], expected_layout)

        with sqlite_connection(self.novel_db) as conn:
            stored_review["_edition_layout_v5"][
                "chapter_start_on_right_page"
            ] = False
            conn.execute(
                "UPDATE book_editions SET review_json = ? WHERE edition_id = ?",
                (
                    json.dumps(stored_review, ensure_ascii=False),
                    edition.edition_id,
                ),
            )
            conn.commit()
        with self.assertRaisesRegex(
            NovelExportIntegrityError,
            "payload digest mismatch",
        ):
            exporter.export_edition(self.project.novel_id, edition.edition_id)

    def test_mirrored_running_headers_are_v8_frozen_and_rendered(self) -> None:
        with self.assertRaisesRegex(
            ValueError,
            "mirrored_running_headers requires chapter_start_on_right_page",
        ):
            BookEditionLayout(mirrored_running_headers=True)

        self._accept(self.chapter_one, "第一章正文")
        self._accept(self.chapter_two, "第二章正文")
        service = self._service()
        review = service.review_service.review(self.project.novel_id)
        layout = BookEditionLayout(
            chapter_page_break=True,
            running_footer="book_title",
            page_numbers=True,
            suppress_first_page_running_matter=True,
            page_number_start=9,
            widow_orphan_control=True,
            chapter_start_on_right_page=True,
            mirrored_running_headers=True,
        )
        request = BookEditionCreateRequest(
            snapshot_token=review.snapshot_token,
            expected_project_revision=review.project_revision,
            layout=layout,
        )
        edition, deduplicated = service.create(
            self.project.novel_id,
            request,
        )
        self.assertFalse(deduplicated)
        self.assertEqual(edition._payload_digest_version, 8)
        expected_layout = book_edition_layout_v8_payload(layout)
        self.assertNotIn("binding_gutter_mm", expected_layout)
        with sqlite_connection(self.novel_db) as conn:
            stored_review = json.loads(
                conn.execute(
                    "SELECT review_json FROM book_editions WHERE edition_id = ?",
                    (edition.edition_id,),
                ).fetchone()[0]
            )
        self.assertEqual(stored_review["_edition_layout_v6"], expected_layout)
        self.assertIn("_edition_payload_digest_v8", stored_review)
        self.assertNotIn("_edition_layout_v5", stored_review)
        self.assertNotIn("_edition_payload_digest_v7", stored_review)

        same, deduplicated = service.create(self.project.novel_id, request)
        self.assertTrue(deduplicated)
        self.assertEqual(same.edition_id, edition.edition_id)
        exporter = NovelExportService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
        )
        zip_bundle = exporter.export_edition(
            self.project.novel_id,
            edition.edition_id,
        )
        with zipfile.ZipFile(io.BytesIO(zip_bundle.content)) as archive:
            book = json.loads(archive.read("book.json"))
            manifest = json.loads(archive.read("manifest.json"))
            self.assertEqual(book["layout"], expected_layout)
            self.assertEqual(
                manifest["edition"]["formatting"],
                expected_layout,
            )

        docx = exporter.export_edition_format(
            self.project.novel_id,
            edition.edition_id,
            "docx",
        )
        self.assertEqual(
            docx.content,
            exporter.export_edition_format(
                self.project.novel_id,
                edition.edition_id,
                "docx",
            ).content,
        )
        with zipfile.ZipFile(io.BytesIO(docx.content)) as archive:
            document = archive.read("word/document.xml")
            relationships = archive.read(
                "word/_rels/document.xml.rels"
            )
            content_types = archive.read("[Content_Types].xml")
            settings = archive.read("word/settings.xml")
            book_header = archive.read("word/header1.xml")
            first_header = archive.read("word/header-chapter-000001.xml")
            second_header = archive.read("word/header-chapter-000002.xml")
            core_manifest = json.loads(
                archive.read("docProps/edition-manifest.json")
            )
            for xml_payload in (
                document,
                relationships,
                content_types,
                settings,
                book_header,
                first_header,
                second_header,
            ):
                ElementTree.fromstring(xml_payload)
            self.assertEqual(document.count(b"<w:sectPr>"), 3)
            self.assertEqual(
                document.count(b'<w:type w:val="oddPage"/>'),
                2,
            )
            self.assertEqual(
                document.count(b'<w:headerReference w:type="default"'),
                3,
            )
            self.assertEqual(
                document.count(b'<w:headerReference w:type="even"'),
                3,
            )
            self.assertEqual(document.count(b'r:id="rIdHeader"'), 4)
            self.assertEqual(
                document.count(b'<w:footerReference w:type="default"'),
                3,
            )
            self.assertEqual(
                document.count(b'<w:footerReference w:type="even"'),
                3,
            )
            self.assertEqual(
                relationships.count(b"2006/relationships/header\""),
                3,
            )
            self.assertIn(b"2006/relationships/settings\"", relationships)
            self.assertEqual(
                content_types.count(b"wordprocessingml.header+xml"),
                3,
            )
            self.assertIn(b"wordprocessingml.settings+xml", content_types)
            self.assertIn(b"<w:evenAndOddHeaders/>", settings)
            self.assertNotIn(b"<w:mirrorMargins/>", settings)
            self.assertIn(edition.title.encode(), book_header)
            self.assertIn(b'<w:jc w:val="left"/>', book_header)
            self.assertIn("第 1 章".encode(), first_header)
            self.assertIn(edition.chapters[0].title.encode(), first_header)
            self.assertIn("第 2 章".encode(), second_header)
            self.assertIn(edition.chapters[1].title.encode(), second_header)
            self.assertIn(b'<w:jc w:val="right"/>', first_header)
            self.assertEqual(core_manifest["formatting"], expected_layout)

        epub = exporter.export_edition_format(
            self.project.novel_id,
            edition.edition_id,
            "epub",
        )
        self.assertEqual(
            epub.content,
            exporter.export_edition_format(
                self.project.novel_id,
                edition.edition_id,
                "epub",
            ).content,
        )
        with zipfile.ZipFile(io.BytesIO(epub.content)) as archive:
            stylesheet = archive.read("OEBPS/styles/edition.css").decode()
            core_manifest = json.loads(
                archive.read("OEBPS/edition-manifest.json")
            )
            self.assertNotIn("@top-left", stylesheet)
            self.assertNotIn("@top-right", stylesheet)
            self.assertNotIn("string-set", stylesheet)
            self.assertIn(
                "break-before: right; page-break-before: right;",
                stylesheet,
            )
            self.assertEqual(core_manifest["formatting"], expected_layout)

        with sqlite_connection(self.novel_db) as conn:
            stored_review["_edition_layout_v6"][
                "mirrored_running_headers"
            ] = False
            conn.execute(
                "UPDATE book_editions SET review_json = ? WHERE edition_id = ?",
                (
                    json.dumps(stored_review, ensure_ascii=False),
                    edition.edition_id,
                ),
            )
            conn.commit()
        with self.assertRaisesRegex(
            NovelExportIntegrityError,
            "payload digest mismatch",
        ):
            exporter.export_edition(self.project.novel_id, edition.edition_id)

    def test_binding_gutter_is_v9_frozen_and_rendered(self) -> None:
        standalone_layout = BookEditionLayout(binding_gutter_mm=8)
        self.assertFalse(standalone_layout.chapter_start_on_right_page)
        self.assertFalse(standalone_layout.mirrored_running_headers)

        self._accept(self.chapter_one, "第一章正文")
        self._accept(self.chapter_two, "第二章正文")
        service = self._service()
        review = service.review_service.review(self.project.novel_id)
        layout = BookEditionLayout(
            margin_mm=18,
            chapter_page_break=True,
            chapter_start_on_right_page=True,
            mirrored_running_headers=True,
            binding_gutter_mm=8,
        )
        request = BookEditionCreateRequest(
            snapshot_token=review.snapshot_token,
            expected_project_revision=review.project_revision,
            layout=layout,
        )
        edition, deduplicated = service.create(
            self.project.novel_id,
            request,
        )
        self.assertFalse(deduplicated)
        self.assertEqual(edition._payload_digest_version, 9)
        expected_layout = book_edition_layout_v9_payload(layout)
        self.assertEqual(expected_layout["binding_gutter_mm"], 8)
        self.assertNotIn("outside_page_numbers", expected_layout)
        with sqlite_connection(self.novel_db) as conn:
            stored_review = json.loads(
                conn.execute(
                    "SELECT review_json FROM book_editions WHERE edition_id = ?",
                    (edition.edition_id,),
                ).fetchone()[0]
            )
        self.assertEqual(stored_review["_edition_layout_v7"], expected_layout)
        self.assertIn("_edition_payload_digest_v9", stored_review)
        self.assertNotIn("_edition_layout_v6", stored_review)
        self.assertNotIn("_edition_payload_digest_v8", stored_review)

        same, deduplicated = service.create(self.project.novel_id, request)
        self.assertTrue(deduplicated)
        self.assertEqual(same.edition_id, edition.edition_id)
        exporter = NovelExportService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
        )
        zip_bundle = exporter.export_edition(
            self.project.novel_id,
            edition.edition_id,
        )
        with zipfile.ZipFile(io.BytesIO(zip_bundle.content)) as archive:
            book = json.loads(archive.read("book.json"))
            manifest = json.loads(archive.read("manifest.json"))
            self.assertEqual(book["layout"], expected_layout)
            self.assertEqual(
                manifest["edition"]["formatting"],
                expected_layout,
            )

        docx = exporter.export_edition_format(
            self.project.novel_id,
            edition.edition_id,
            "docx",
        )
        self.assertEqual(
            docx.content,
            exporter.export_edition_format(
                self.project.novel_id,
                edition.edition_id,
                "docx",
            ).content,
        )
        with zipfile.ZipFile(io.BytesIO(docx.content)) as archive:
            document = archive.read("word/document.xml")
            relationships = archive.read(
                "word/_rels/document.xml.rels"
            )
            content_types = archive.read("[Content_Types].xml")
            settings = archive.read("word/settings.xml")
            core_manifest = json.loads(
                archive.read("docProps/edition-manifest.json")
            )
            for xml_payload in (
                document,
                relationships,
                content_types,
                settings,
            ):
                ElementTree.fromstring(xml_payload)
            self.assertEqual(document.count(b'<w:pgMar '), 3)
            self.assertEqual(document.count(b'w:gutter="454"'), 3)
            self.assertEqual(settings.count(b"<w:mirrorMargins/>"), 1)
            self.assertEqual(settings.count(b"<w:evenAndOddHeaders/>"), 1)
            self.assertIn(b"2006/relationships/settings\"", relationships)
            self.assertIn(b"wordprocessingml.settings+xml", content_types)
            self.assertEqual(core_manifest["formatting"], expected_layout)

        epub = exporter.export_edition_format(
            self.project.novel_id,
            edition.edition_id,
            "epub",
        )
        self.assertEqual(
            epub.content,
            exporter.export_edition_format(
                self.project.novel_id,
                edition.edition_id,
                "epub",
            ).content,
        )
        with zipfile.ZipFile(io.BytesIO(epub.content)) as archive:
            stylesheet = archive.read("OEBPS/styles/edition.css").decode()
            core_manifest = json.loads(
                archive.read("OEBPS/edition-manifest.json")
            )
            self.assertIn(
                "@page:left { margin-left: 18mm; margin-right: 26mm; }",
                stylesheet,
            )
            self.assertIn(
                "@page:right { margin-left: 26mm; margin-right: 18mm; }",
                stylesheet,
            )
            self.assertNotIn("@top-left", stylesheet)
            self.assertNotIn("@top-right", stylesheet)
            self.assertNotIn("string-set", stylesheet)
            self.assertEqual(core_manifest["formatting"], expected_layout)

        with sqlite_connection(self.novel_db) as conn:
            stored_review["_edition_layout_v7"]["binding_gutter_mm"] = 7
            conn.execute(
                "UPDATE book_editions SET review_json = ? WHERE edition_id = ?",
                (
                    json.dumps(stored_review, ensure_ascii=False),
                    edition.edition_id,
                ),
            )
            conn.commit()
        with self.assertRaisesRegex(
            NovelExportIntegrityError,
            "payload digest mismatch",
        ):
            exporter.export_edition(self.project.novel_id, edition.edition_id)

    def test_outside_page_numbers_are_v10_frozen_and_rendered(self) -> None:
        with self.assertRaisesRegex(
            ValueError,
            "outside_page_numbers requires page_numbers",
        ):
            BookEditionLayout(outside_page_numbers=True)

        self._accept(self.chapter_one, "第一章正文")
        self._accept(self.chapter_two, "第二章正文")
        service = self._service()
        review = service.review_service.review(self.project.novel_id)
        layout = BookEditionLayout(
            margin_mm=17,
            running_footer="book_title",
            page_numbers=True,
            page_number_start=5,
            suppress_first_page_running_matter=True,
            binding_gutter_mm=5,
            outside_page_numbers=True,
        )
        request = BookEditionCreateRequest(
            snapshot_token=review.snapshot_token,
            expected_project_revision=review.project_revision,
            layout=layout,
        )
        edition, deduplicated = service.create(
            self.project.novel_id,
            request,
        )
        self.assertFalse(deduplicated)
        self.assertEqual(edition._payload_digest_version, 10)
        expected_layout = book_edition_layout_v10_payload(layout)
        self.assertTrue(expected_layout["outside_page_numbers"])
        self.assertNotIn("suppress_chapter_opening_headers", expected_layout)
        with sqlite_connection(self.novel_db) as conn:
            stored_review = json.loads(
                conn.execute(
                    "SELECT review_json FROM book_editions WHERE edition_id = ?",
                    (edition.edition_id,),
                ).fetchone()[0]
            )
        self.assertEqual(stored_review["_edition_layout_v8"], expected_layout)
        self.assertIn("_edition_payload_digest_v10", stored_review)
        self.assertNotIn("_edition_layout_v7", stored_review)
        self.assertNotIn("_edition_payload_digest_v9", stored_review)

        same, deduplicated = service.create(self.project.novel_id, request)
        self.assertTrue(deduplicated)
        self.assertEqual(same.edition_id, edition.edition_id)
        exporter = NovelExportService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
        )
        zip_bundle = exporter.export_edition(
            self.project.novel_id,
            edition.edition_id,
        )
        with zipfile.ZipFile(io.BytesIO(zip_bundle.content)) as archive:
            book = json.loads(archive.read("book.json"))
            manifest = json.loads(archive.read("manifest.json"))
            self.assertEqual(book["layout"], expected_layout)
            self.assertEqual(
                manifest["edition"]["formatting"],
                expected_layout,
            )

        docx = exporter.export_edition_format(
            self.project.novel_id,
            edition.edition_id,
            "docx",
        )
        self.assertEqual(
            docx.content,
            exporter.export_edition_format(
                self.project.novel_id,
                edition.edition_id,
                "docx",
            ).content,
        )
        with zipfile.ZipFile(io.BytesIO(docx.content)) as archive:
            document = archive.read("word/document.xml")
            relationships = archive.read(
                "word/_rels/document.xml.rels"
            )
            content_types = archive.read("[Content_Types].xml")
            settings = archive.read("word/settings.xml")
            odd_footer = archive.read("word/footer1.xml")
            even_footer = archive.read("word/footer-even.xml")
            core_manifest = json.loads(
                archive.read("docProps/edition-manifest.json")
            )
            for xml_payload in (
                document,
                relationships,
                content_types,
                settings,
                odd_footer,
                even_footer,
            ):
                ElementTree.fromstring(xml_payload)
            self.assertEqual(
                document.count(b'<w:footerReference w:type="default"'),
                1,
            )
            self.assertEqual(
                document.count(b'<w:footerReference w:type="even"'),
                1,
            )
            self.assertIn(b'r:id="rIdFooterEven"', document)
            self.assertEqual(
                relationships.count(b"2006/relationships/footer\""),
                2,
            )
            self.assertEqual(
                content_types.count(b"wordprocessingml.footer+xml"),
                2,
            )
            self.assertEqual(settings.count(b"<w:evenAndOddHeaders/>"), 1)
            self.assertEqual(settings.count(b"<w:mirrorMargins/>"), 1)
            self.assertIn(edition.title.encode(), odd_footer)
            self.assertIn(edition.title.encode(), even_footer)
            self.assertIn(b'<w:jc w:val="right"/>', odd_footer)
            self.assertIn(b'<w:jc w:val="left"/>', even_footer)
            self.assertIn(b'<w:jc w:val="center"/>', odd_footer)
            self.assertIn(b'<w:fldSimple w:instr=" PAGE ">', odd_footer)
            self.assertEqual(core_manifest["formatting"], expected_layout)

        epub = exporter.export_edition_format(
            self.project.novel_id,
            edition.edition_id,
            "epub",
        )
        self.assertEqual(
            epub.content,
            exporter.export_edition_format(
                self.project.novel_id,
                edition.edition_id,
                "epub",
            ).content,
        )
        with zipfile.ZipFile(io.BytesIO(epub.content)) as archive:
            stylesheet = archive.read("OEBPS/styles/edition.css").decode()
            core_manifest = json.loads(
                archive.read("OEBPS/edition-manifest.json")
            )
            self.assertNotIn("counter-reset", stylesheet)
            self.assertIn(
                "@page:left { margin-left: 17mm; margin-right: 22mm; }",
                stylesheet,
            )
            self.assertIn(
                "@page:right { margin-left: 22mm; margin-right: 17mm; }",
                stylesheet,
            )
            self.assertNotIn("@bottom-left", stylesheet)
            self.assertNotIn("@bottom-right", stylesheet)
            self.assertNotIn("counter(page)", stylesheet)
            self.assertNotIn(
                f'{exporter._css_string(edition.title)} " · " counter(page)',
                stylesheet,
            )
            self.assertEqual(core_manifest["formatting"], expected_layout)

        with sqlite_connection(self.novel_db) as conn:
            stored_review["_edition_layout_v8"]["outside_page_numbers"] = False
            conn.execute(
                "UPDATE book_editions SET review_json = ? WHERE edition_id = ?",
                (
                    json.dumps(stored_review, ensure_ascii=False),
                    edition.edition_id,
                ),
            )
            conn.commit()
        with self.assertRaisesRegex(
            NovelExportIntegrityError,
            "payload digest mismatch",
        ):
            exporter.export_edition(self.project.novel_id, edition.edition_id)

    def test_chapter_opening_headers_are_v11_frozen_and_rendered(self) -> None:
        with self.assertRaisesRegex(
            ValueError,
            "suppress_chapter_opening_headers requires "
            "chapter_start_on_right_page",
        ):
            BookEditionLayout(suppress_chapter_opening_headers=True)
        with self.assertRaisesRegex(
            ValueError,
            "suppress_chapter_opening_headers requires a running header",
        ):
            BookEditionLayout(
                chapter_start_on_right_page=True,
                suppress_chapter_opening_headers=True,
            )

        self._accept(self.chapter_one, "第一章正文")
        self._accept(self.chapter_two, "第二章正文")
        service = self._service()
        review = service.review_service.review(self.project.novel_id)
        layout = BookEditionLayout(
            margin_mm=16,
            running_header="book_title",
            running_footer="book_title",
            page_numbers=True,
            chapter_start_on_right_page=True,
            mirrored_running_headers=True,
            binding_gutter_mm=4,
            outside_page_numbers=True,
            suppress_chapter_opening_headers=True,
        )
        request = BookEditionCreateRequest(
            snapshot_token=review.snapshot_token,
            expected_project_revision=review.project_revision,
            layout=layout,
        )
        edition, deduplicated = service.create(
            self.project.novel_id,
            request,
        )
        self.assertFalse(deduplicated)
        self.assertEqual(edition._payload_digest_version, 11)
        expected_layout = book_edition_layout_v11_payload(layout)
        self.assertTrue(expected_layout["suppress_chapter_opening_headers"])
        self.assertEqual(len(expected_layout), 20)
        with sqlite_connection(self.novel_db) as conn:
            stored_review = json.loads(
                conn.execute(
                    "SELECT review_json FROM book_editions WHERE edition_id = ?",
                    (edition.edition_id,),
                ).fetchone()[0]
            )
        self.assertEqual(stored_review["_edition_layout_v9"], expected_layout)
        self.assertIn("_edition_payload_digest_v11", stored_review)
        self.assertNotIn("_edition_layout_v8", stored_review)
        self.assertNotIn("_edition_payload_digest_v10", stored_review)

        same, deduplicated = service.create(self.project.novel_id, request)
        self.assertTrue(deduplicated)
        self.assertEqual(same.edition_id, edition.edition_id)
        exporter = NovelExportService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
        )
        zip_bundle = exporter.export_edition(
            self.project.novel_id,
            edition.edition_id,
        )
        with zipfile.ZipFile(io.BytesIO(zip_bundle.content)) as archive:
            book = json.loads(archive.read("book.json"))
            manifest = json.loads(archive.read("manifest.json"))
            self.assertEqual(book["layout"], expected_layout)
            self.assertEqual(
                manifest["edition"]["formatting"],
                expected_layout,
            )

        docx = exporter.export_edition_format(
            self.project.novel_id,
            edition.edition_id,
            "docx",
        )
        self.assertEqual(
            docx.content,
            exporter.export_edition_format(
                self.project.novel_id,
                edition.edition_id,
                "docx",
            ).content,
        )
        with zipfile.ZipFile(io.BytesIO(docx.content)) as archive:
            document = archive.read("word/document.xml")
            relationships = archive.read(
                "word/_rels/document.xml.rels"
            )
            content_types = archive.read("[Content_Types].xml")
            settings = archive.read("word/settings.xml")
            blank_first_header = archive.read(
                "word/header-chapter-first.xml"
            )
            odd_footer = archive.read("word/footer1.xml")
            even_footer = archive.read("word/footer-even.xml")
            core_manifest = json.loads(
                archive.read("docProps/edition-manifest.json")
            )
            for xml_payload in (
                document,
                relationships,
                content_types,
                settings,
                blank_first_header,
                odd_footer,
                even_footer,
            ):
                ElementTree.fromstring(xml_payload)
            self.assertEqual(document.count(b"<w:titlePg/>"), 2)
            self.assertEqual(
                document.count(b'<w:headerReference w:type="first"'),
                2,
            )
            self.assertEqual(
                document.count(b'<w:footerReference w:type="first"'),
                2,
            )
            self.assertEqual(
                document.count(b'r:id="rIdHeaderChapterFirst"'),
                2,
            )
            self.assertEqual(
                document.count(
                    b'<w:footerReference w:type="first" r:id="rIdFooter"/>'
                ),
                2,
            )
            self.assertEqual(
                relationships.count(b'2006/relationships/header"'),
                4,
            )
            self.assertIn(b'Target="header-chapter-first.xml"', relationships)
            self.assertEqual(
                content_types.count(b"wordprocessingml.header+xml"),
                4,
            )
            self.assertNotIn(edition.title.encode(), blank_first_header)
            self.assertIn(edition.title.encode(), odd_footer)
            self.assertIn(b'<w:fldSimple w:instr=" PAGE ">', odd_footer)
            self.assertIn(b'<w:fldSimple w:instr=" PAGE ">', even_footer)
            self.assertEqual(settings.count(b"<w:evenAndOddHeaders/>"), 1)
            self.assertEqual(settings.count(b"<w:mirrorMargins/>"), 1)
            self.assertEqual(core_manifest["formatting"], expected_layout)

        epub = exporter.export_edition_format(
            self.project.novel_id,
            edition.edition_id,
            "epub",
        )
        self.assertEqual(
            epub.content,
            exporter.export_edition_format(
                self.project.novel_id,
                edition.edition_id,
                "epub",
            ).content,
        )
        with zipfile.ZipFile(io.BytesIO(epub.content)) as archive:
            stylesheet = archive.read("OEBPS/styles/edition.css").decode()
            core_manifest = json.loads(
                archive.read("OEBPS/edition-manifest.json")
            )
            self.assertIn(
                ".chapter { break-before: right; "
                "page-break-before: right; }",
                stylesheet,
            )
            self.assertNotIn("chapter-opening", stylesheet)
            self.assertNotIn("@top-", stylesheet)
            self.assertNotIn("@bottom-", stylesheet)
            self.assertNotIn("counter(page)", stylesheet)
            for chapter_number in (1, 2):
                chapter = archive.read(
                    f"OEBPS/chapter-{chapter_number:06d}.xhtml"
                )
                ElementTree.fromstring(chapter)
                self.assertIn(b'<body class="chapter">', chapter)
            self.assertEqual(core_manifest["formatting"], expected_layout)

        with sqlite_connection(self.novel_db) as conn:
            stored_review["_edition_layout_v9"][
                "suppress_chapter_opening_headers"
            ] = False
            conn.execute(
                "UPDATE book_editions SET review_json = ? WHERE edition_id = ?",
                (
                    json.dumps(stored_review, ensure_ascii=False),
                    edition.edition_id,
                ),
            )
            conn.commit()
        with self.assertRaisesRegex(
            NovelExportIntegrityError,
            "payload digest mismatch",
        ):
            exporter.export_edition(self.project.novel_id, edition.edition_id)

    def test_cover_is_frozen_private_and_exported_in_all_formats(self) -> None:
        self._accept(self.chapter_one, "第一章正文")
        self._accept(self.chapter_two, "第二章正文")
        service = self._service()
        review = service.review_service.review(self.project.novel_id)
        cover_input = BookEditionCoverInput(
            media_type="image/png",
            data_base64=base64.b64encode(self.COVER_PNG).decode("ascii"),
            alt_text='潮汐档案“封面”',
        )
        edition, deduplicated = service.create(
            self.project.novel_id,
            BookEditionCreateRequest(
                snapshot_token=review.snapshot_token,
                expected_project_revision=review.project_revision,
                title="潮汐档案",
                cover=cover_input,
            ),
        )
        self.assertFalse(deduplicated)
        self.assertEqual(edition.cover.media_type, "image/png")
        self.assertEqual(edition.cover.file_extension, "png")
        self.assertEqual(edition.cover.byte_length, len(self.COVER_PNG))
        self.assertEqual(
            edition.cover.content_hash,
            hashlib.sha256(self.COVER_PNG).hexdigest(),
        )
        self.assertEqual(edition._cover_data, self.COVER_PNG)
        self.assertEqual(edition._payload_digest_version, 2)
        public_payload = edition.model_dump(mode="json")
        self.assertNotIn("data_base64", json.dumps(public_payload))
        self.assertNotIn("_cover_data", public_payload)

        same, deduplicated = service.create(
            self.project.novel_id,
            BookEditionCreateRequest(
                snapshot_token=review.snapshot_token,
                expected_project_revision=review.project_revision,
                title="潮汐档案",
                cover=cover_input,
            ),
        )
        self.assertTrue(deduplicated)
        self.assertEqual(same.edition_id, edition.edition_id)
        with self.assertRaisesRegex(BookEditionConflictError, "different cover"):
            service.create(
                self.project.novel_id,
                BookEditionCreateRequest(
                    snapshot_token=review.snapshot_token,
                    expected_project_revision=review.project_revision,
                    title="潮汐档案",
                ),
            )

        exporter = NovelExportService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
        )
        zip_bundle = exporter.export_edition(
            self.project.novel_id,
            edition.edition_id,
        )
        with zipfile.ZipFile(io.BytesIO(zip_bundle.content)) as archive:
            self.assertEqual(archive.read("assets/cover.png"), self.COVER_PNG)
            book = json.loads(archive.read("book.json"))
            self.assertEqual(book["cover"]["path"], "assets/cover.png")
            self.assertEqual(
                book["cover"]["content_hash"], edition.cover.content_hash
            )
            manifest = json.loads(archive.read("manifest.json"))
            self.assertEqual(
                manifest["edition"]["cover"]["path"], "assets/cover.png"
            )
            self.assertIn(
                "![潮汐档案“封面”](../assets/cover.png)",
                archive.read("manuscript/accepted.md").decode(),
            )

        docx = exporter.export_edition_format(
            self.project.novel_id,
            edition.edition_id,
            "docx",
        )
        with zipfile.ZipFile(io.BytesIO(docx.content)) as archive:
            self.assertEqual(
                archive.read("word/media/cover.png"), self.COVER_PNG
            )
            self.assertIn(
                'Extension="png" ContentType="image/png"',
                archive.read("[Content_Types].xml").decode(),
            )
            self.assertIn(
                'Id="rIdCover"',
                archive.read("word/_rels/document.xml.rels").decode(),
            )
            document = archive.read("word/document.xml")
            ElementTree.fromstring(document)
            self.assertIn(b'r:embed="rIdCover"', document)
            docx_manifest = json.loads(
                archive.read("docProps/edition-manifest.json")
            )
            self.assertTrue(docx_manifest["layout"]["cover"])
            self.assertEqual(docx_manifest["cover"]["filename"], "cover.png")

        epub = exporter.export_edition_format(
            self.project.novel_id,
            edition.edition_id,
            "epub",
        )
        with zipfile.ZipFile(io.BytesIO(epub.content)) as archive:
            self.assertEqual(
                archive.read("OEBPS/images/cover.png"), self.COVER_PNG
            )
            package = archive.read("OEBPS/package.opf").decode()
            self.assertIn('properties="cover-image"', package)
            self.assertIn('<meta name="cover" content="cover-image"/>', package)
            title_page = archive.read("OEBPS/title.xhtml")
            ElementTree.fromstring(title_page)
            self.assertIn(b'images/cover.png', title_page)

    def test_cover_validation_and_tamper_detection_fail_closed(self) -> None:
        invalid_values = (
            BookEditionCoverInput(
                media_type="image/png",
                data_base64="not-base64!",
            ),
            BookEditionCoverInput(
                media_type="image/png",
                data_base64=base64.b64encode(b"not-a-png").decode("ascii"),
            ),
            BookEditionCoverInput(
                media_type="image/jpeg",
                data_base64=base64.b64encode(self.COVER_PNG).decode("ascii"),
            ),
        )
        for value in invalid_values:
            with self.subTest(media_type=value.media_type, data=value.data_base64[:8]):
                with self.assertRaises(BookEditionConflictError):
                    self._service()._freeze_cover(value)

        self._accept(self.chapter_one, "第一章正文")
        self._accept(self.chapter_two, "第二章正文")
        service = self._service()
        review = service.review_service.review(self.project.novel_id)
        edition, _ = service.create(
            self.project.novel_id,
            BookEditionCreateRequest(
                snapshot_token=review.snapshot_token,
                expected_project_revision=review.project_revision,
                cover=BookEditionCoverInput(
                    media_type="image/png",
                    data_base64=base64.b64encode(self.COVER_PNG).decode("ascii"),
                ),
            ),
        )
        with sqlite_connection(self.novel_db) as conn:
            stored_review = json.loads(
                conn.execute(
                    "SELECT review_json FROM book_editions WHERE edition_id = ?",
                    (edition.edition_id,),
                ).fetchone()[0]
            )
            stored_review["_edition_cover_asset_v1"]["data_base64"] = (
                base64.b64encode(self.COVER_PNG + b"tampered").decode("ascii")
            )
            conn.execute(
                "UPDATE book_editions SET review_json = ? WHERE edition_id = ?",
                (
                    json.dumps(stored_review, ensure_ascii=False),
                    edition.edition_id,
                ),
            )
            conn.commit()
        exporter = NovelExportService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
        )
        for export_format in ("zip", "docx", "epub"):
            with self.subTest(export_format=export_format):
                with self.assertRaisesRegex(
                    NovelExportIntegrityError,
                    "cannot be decoded",
                ):
                    if export_format == "zip":
                        exporter.export_edition(
                            self.project.novel_id, edition.edition_id
                        )
                    else:
                        exporter.export_edition_format(
                            self.project.novel_id,
                            edition.edition_id,
                            export_format,
                        )

        with sqlite_connection(self.novel_db) as conn:
            stored_review["_edition_cover_asset_v1"]["data_base64"] = (
                base64.b64encode(self.COVER_PNG).decode("ascii")
            )
            stored_review.pop("_edition_payload_digest_v2")
            conn.execute(
                "UPDATE book_editions SET review_json = ? WHERE edition_id = ?",
                (
                    json.dumps(stored_review, ensure_ascii=False),
                    edition.edition_id,
                ),
            )
            conn.commit()
        with self.assertRaisesRegex(
            NovelExportIntegrityError,
            "cannot be decoded",
        ):
            exporter.export_edition(self.project.novel_id, edition.edition_id)

    def test_non_passing_book_review_cannot_freeze(self) -> None:
        self._accept(self.chapter_one, "第一章推进")
        service = self._service()
        review = service.review_service.review(self.project.novel_id)
        self.assertEqual(review.status, "not_ready")
        with self.assertRaises(BookEditionReviewRequiredError):
            service.create(
                self.project.novel_id,
                BookEditionCreateRequest(
                    snapshot_token=review.snapshot_token,
                    expected_project_revision=review.project_revision,
                ),
            )

    def test_revision_guard_and_api_handlers(self) -> None:
        service = self._service()
        review = service.review_service.review(self.project.novel_id)
        with self.assertRaisesRegex(RuntimeError, "revision changed"):
            service.review_service.review(
                self.project.novel_id,
                expected_project_revision=review.project_revision + 1,
            )

        previous = book_editions_api.service
        book_editions_api.service = service
        try:
            response = __import__("asyncio").run(
                book_editions_api.list_book_editions(
                    self.project.novel_id,
                    limit=100,
                    offset=0,
                )
            )
            self.assertEqual(response.data, [])
            paths = {route.path for route in book_editions_api.router.routes}
            self.assertIn("/novels/{novel_id}/editions", paths)
            self.assertIn("/novels/{novel_id}/editions/{edition_id}", paths)
        finally:
            book_editions_api.service = previous

    def test_edition_export_is_frozen_and_deterministic(self) -> None:
        self._accept(self.chapter_one, "第一章正文")
        self._accept(self.chapter_two, "第二章正文")
        service = self._service()
        review = service.review_service.review(self.project.novel_id)
        edition, _ = service.create(
            self.project.novel_id,
            BookEditionCreateRequest(
                snapshot_token=review.snapshot_token,
                expected_project_revision=review.project_revision,
                title="冻结成书",
            ),
        )
        exporter = NovelExportService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
        )

        first = exporter.export_edition(self.project.novel_id, edition.edition_id)
        second = exporter.export_edition(self.project.novel_id, edition.edition_id)
        self.assertEqual(first.content, second.content)
        self.assertEqual(first.filename, f"novelforge-{self.project.novel_id}-edition-1.zip")
        self.assertEqual(first.edition_id, edition.edition_id)

        with zipfile.ZipFile(io.BytesIO(first.content)) as archive:
            names = set(archive.namelist())
            self.assertIn("edition.json", names)
            self.assertIn("book.json", names)
            self.assertIn("planning/edition_chapters.json", names)
            self.assertNotIn("cover", json.loads(archive.read("edition.json")))
            self.assertIn("manuscript/chapters/000001.md", names)
            self.assertIn("manuscript/chapters/000002.md", names)
            self.assertIn("manuscript/content/000001.txt", names)
            self.assertNotIn("planning/chapter_plans.json", names)
            manifest = json.loads(archive.read("manifest.json"))
            self.assertEqual(manifest["selection"]["source"], "book_edition")
            self.assertEqual(manifest["edition"]["edition_id"], edition.edition_id)
            self.assertEqual(
                manifest["counts"]["accepted_manuscript_chapters"],
                edition.chapter_count,
            )
            self.assertIn("第一章正文", archive.read("manuscript/accepted.md").decode())
            chapters = json.loads(
                archive.read("planning/edition_chapters.json")
            )
            self.assertEqual(
                archive.read(chapters[0]["raw_content_path"]).decode(),
                self._content("第一章正文"),
            )
            self.assertEqual(
                hashlib.sha256(
                    archive.read(chapters[0]["raw_content_path"])
                ).hexdigest(),
                chapters[0]["content_sha256"],
            )

    def test_edition_export_rejects_tampered_frozen_content(self) -> None:
        self._accept(self.chapter_one, "第一章正文")
        self._accept(self.chapter_two, "第二章正文")
        service = self._service()
        review = service.review_service.review(self.project.novel_id)
        edition, _ = service.create(
            self.project.novel_id,
            BookEditionCreateRequest(
                snapshot_token=review.snapshot_token,
                expected_project_revision=review.project_revision,
            ),
        )
        with sqlite_connection(self.novel_db) as conn:
            conn.execute(
                "UPDATE book_editions SET chapters_json = ? WHERE edition_id = ?",
                (
                    json.dumps(
                        [
                            {
                                **edition.chapters[0].model_dump(mode="json"),
                                "content": "被篡改",
                            },
                            *[
                                item.model_dump(mode="json")
                                for item in edition.chapters[1:]
                            ],
                        ],
                        ensure_ascii=False,
                    ),
                    edition.edition_id,
                ),
            )
            conn.commit()
        with self.assertRaisesRegex(
            NovelExportIntegrityError,
            "content hash mismatch",
        ):
            NovelExportService(
                novel_service=self.novel_service,
                manuscript_service=self.service,
            ).export_edition(self.project.novel_id, edition.edition_id)

    def test_edition_exports_reject_missing_chapter_and_malformed_payload(self) -> None:
        self._accept(self.chapter_one, "第一章正文")
        self._accept(self.chapter_two, "第二章正文")
        service = self._service()
        review = service.review_service.review(self.project.novel_id)
        edition, _ = service.create(
            self.project.novel_id,
            BookEditionCreateRequest(
                snapshot_token=review.snapshot_token,
                expected_project_revision=review.project_revision,
            ),
        )
        self.assertTrue(edition._payload_digest)
        self.assertNotIn("_edition_payload_digest_v1", edition.review)
        exporter = NovelExportService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
        )

        # Existing Edition rows predate the hidden payload seal.  They must
        # remain exportable, while their frozen Book Review still detects a
        # removed chapter without requiring a schema migration.
        with sqlite_connection(self.novel_db) as conn:
            stored_review = json.loads(
                conn.execute(
                    "SELECT review_json FROM book_editions WHERE edition_id = ?",
                    (edition.edition_id,),
                ).fetchone()[0]
            )
            stored_review.pop("_edition_payload_digest_v1")
            conn.execute(
                "UPDATE book_editions SET review_json = ? WHERE edition_id = ?",
                (
                    json.dumps(stored_review, ensure_ascii=False),
                    edition.edition_id,
                ),
            )
            conn.commit()
        legacy = service.get(self.project.novel_id, edition.edition_id)
        self.assertIsNone(legacy._payload_digest)
        self.assertEqual(
            exporter.export_edition(
                self.project.novel_id, edition.edition_id
            ).accepted_chapter_count,
            2,
        )

        with sqlite_connection(self.novel_db) as conn:
            conn.execute(
                "UPDATE book_editions SET chapters_json = ? WHERE edition_id = ?",
                (
                    json.dumps(
                        [edition.chapters[0].model_dump(mode="json")],
                        ensure_ascii=False,
                    ),
                    edition.edition_id,
                ),
            )
            conn.commit()
        for export_format in ("zip", "docx", "epub"):
            with self.subTest(damage="missing_chapter", export_format=export_format):
                with self.assertRaisesRegex(
                    NovelExportIntegrityError,
                    "frozen Book Review",
                ):
                    if export_format == "zip":
                        exporter.export_edition(
                            self.project.novel_id, edition.edition_id
                        )
                    else:
                        exporter.export_edition_format(
                            self.project.novel_id,
                            edition.edition_id,
                            export_format,
                        )

        with sqlite_connection(self.novel_db) as conn:
            conn.execute(
                "UPDATE book_editions SET chapters_json = ? WHERE edition_id = ?",
                ("{malformed", edition.edition_id),
            )
            conn.commit()
        for export_format in ("zip", "docx", "epub"):
            with self.subTest(damage="malformed_json", export_format=export_format):
                with self.assertRaisesRegex(
                    NovelExportIntegrityError,
                    "cannot be decoded",
                ):
                    if export_format == "zip":
                        exporter.export_edition(
                            self.project.novel_id, edition.edition_id
                        )
                    else:
                        exporter.export_edition_format(
                            self.project.novel_id,
                            edition.edition_id,
                            export_format,
                        )
        previous = exports_api.service
        exports_api.service = exporter
        try:
            from fastapi import FastAPI
            from fastapi.testclient import TestClient

            api = FastAPI()
            api.include_router(exports_api.router, prefix="/api/v1")
            for path in (
                f"/api/v1/novels/{self.project.novel_id}/editions/"
                f"{edition.edition_id}/export",
                f"/api/v1/novels/{self.project.novel_id}/editions/"
                f"{edition.edition_id}/export/docx",
            ):
                response = TestClient(api).get(path)
                self.assertEqual(response.status_code, 500)
                self.assertEqual(
                    response.json()["detail"],
                    "Book Edition export integrity validation failed.",
                )
                self.assertNotIn("malformed", response.text)
        finally:
            exports_api.service = previous

    def test_large_multichapter_edition_reconciles_all_export_formats(self) -> None:
        project = self.novel_service.get_project(self.project.novel_id)
        bible = self.novel_service.get_story_bible(self.project.novel_id)
        plan = self.novel_service.get_novel_plan(self.project.novel_id)
        chapters: list[BookEditionChapter] = []
        review_chapters: list[dict] = []
        for chapter_number in range(1, 25):
            content = (
                f"第 {chapter_number:02d} 章大型正文段落；潮汐符号 & <回声>。\n"
                * 800
            )
            content_hash = hashlib.sha256(content.encode("utf-8")).hexdigest()
            chapter = BookEditionChapter(
                chapter_number=chapter_number,
                title=f"大型章节 {chapter_number:02d}",
                chapter_plan_id=f"large-plan-{chapter_number:02d}",
                chapter_plan_revision=1,
                arc_id=self.arc.arc_id,
                arc_revision=self.arc.revision,
                manuscript_chapter_id=f"large-manuscript-{chapter_number:02d}",
                manuscript_revision=1,
                content=content,
                content_hash=content_hash,
                source_workflow_run_id=f"large-run-{chapter_number:02d}",
                source_workflow_version_id=f"large-version-{chapter_number:02d}",
            )
            chapters.append(chapter)
            review_chapters.append(
                {
                    "chapter_number": chapter_number,
                    "chapter_plan_id": chapter.chapter_plan_id,
                    "chapter_plan_revision": chapter.chapter_plan_revision,
                    "arc_id": chapter.arc_id,
                    "manuscript_chapter_id": chapter.manuscript_chapter_id,
                    "accepted_revision": chapter.manuscript_revision,
                    "accepted": True,
                }
            )
        service = self._service()
        edition, deduplicated = service.storage.create(
            novel_id=self.project.novel_id,
            title="大型冻结成书",
            snapshot_token="large-multichapter-export-snapshot",
            project_revision=project.revision,
            story_bible_revision=bible.revision,
            novel_plan_revision=plan.revision,
            expected_project_revision=project.revision,
            chapters=chapters,
            review={
                "novel_id": self.project.novel_id,
                "status": "pass",
                "snapshot_token": "large-multichapter-export-snapshot",
                "chapters": review_chapters,
            },
        )
        self.assertFalse(deduplicated)
        self.assertEqual(edition.chapter_count, 24)
        self.assertTrue(edition._payload_digest)
        exporter = NovelExportService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
        )

        zip_bundle = exporter.export_edition(
            self.project.novel_id, edition.edition_id
        )
        self.assertEqual(zip_bundle.accepted_chapter_count, 24)
        self.assertEqual(
            zip_bundle.content,
            exporter.export_edition(
                self.project.novel_id, edition.edition_id
            ).content,
        )
        with zipfile.ZipFile(io.BytesIO(zip_bundle.content)) as archive:
            index = json.loads(archive.read("manuscript/index.json"))
            self.assertEqual(len(index), 24)
            for item in (index[0], index[-1]):
                raw = archive.read(item["raw_content_path"])
                self.assertEqual(
                    hashlib.sha256(raw).hexdigest(),
                    item["content_sha256"],
                )

        docx = exporter.export_edition_format(
            self.project.novel_id, edition.edition_id, "docx"
        )
        with zipfile.ZipFile(io.BytesIO(docx.content)) as archive:
            manifest = json.loads(
                archive.read("docProps/edition-manifest.json")
            )
            self.assertEqual(manifest["chapter_count"], 24)
            ElementTree.fromstring(archive.read("word/document.xml"))

        epub = exporter.export_edition_format(
            self.project.novel_id, edition.edition_id, "epub"
        )
        with zipfile.ZipFile(io.BytesIO(epub.content)) as archive:
            manifest = json.loads(
                archive.read("OEBPS/edition-manifest.json")
            )
            self.assertEqual(manifest["chapter_count"], 24)
            chapter_entries = [
                name
                for name in archive.namelist()
                if name.startswith("OEBPS/chapter-")
            ]
            self.assertEqual(len(chapter_entries), 24)
            ElementTree.fromstring(archive.read(chapter_entries[-1]))

    def test_edition_export_api_returns_frozen_archive_headers(self) -> None:
        self._accept(self.chapter_one, "第一章正文")
        self._accept(self.chapter_two, "第二章正文")
        service = self._service()
        review = service.review_service.review(self.project.novel_id)
        edition, _ = service.create(
            self.project.novel_id,
            BookEditionCreateRequest(
                snapshot_token=review.snapshot_token,
                expected_project_revision=review.project_revision,
            ),
        )
        previous = exports_api.service
        exports_api.service = NovelExportService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
        )
        try:
            from fastapi import FastAPI
            from fastapi.testclient import TestClient

            api = FastAPI()
            api.include_router(exports_api.router, prefix="/api/v1")
            response = TestClient(api).get(
                f"/api/v1/novels/{self.project.novel_id}/"
                f"editions/{edition.edition_id}/export"
            )
            self.assertEqual(response.status_code, 200)
            self.assertEqual(
                response.headers["x-novelforge-edition-id"],
                edition.edition_id,
            )
            self.assertEqual(
                response.headers["x-novelforge-edition-number"],
                "1",
            )
            operation = api.openapi()["paths"][
                "/api/v1/novels/{novel_id}/editions/{edition_id}/export"
            ]["get"]
            self.assertIn(
                "application/zip",
                operation["responses"]["200"]["content"],
            )
            document_response = TestClient(api).get(
                f"/api/v1/novels/{self.project.novel_id}/"
                f"editions/{edition.edition_id}/export/docx"
            )
            self.assertEqual(document_response.status_code, 200)
            self.assertEqual(
                document_response.headers["content-type"],
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
            format_operation = api.openapi()["paths"][
                "/api/v1/novels/{novel_id}/editions/{edition_id}/export/{export_format}"
            ]["get"]
            self.assertIn("application/epub+zip", format_operation["responses"]["200"]["content"])
        finally:
            exports_api.service = previous

    def test_edition_docx_and_epub_exports_are_deterministic(self) -> None:
        self._accept(self.chapter_one, "第一章正文")
        self._accept(self.chapter_two, "第二章正文")
        service = self._service()
        review = service.review_service.review(self.project.novel_id)
        edition, _ = service.create(
            self.project.novel_id,
            BookEditionCreateRequest(
                snapshot_token=review.snapshot_token,
                expected_project_revision=review.project_revision,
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
        self.assertEqual(docx.media_type, "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
        self.assertEqual(
            docx.content,
            exporter.export_edition_format(
                self.project.novel_id,
                edition.edition_id,
                "docx",
            ).content,
        )
        with zipfile.ZipFile(io.BytesIO(docx.content)) as archive:
            self.assertIn("word/document.xml", archive.namelist())
            self.assertIn("docProps/edition-manifest.json", archive.namelist())
            self.assertIn("第一章正文", archive.read("word/document.xml").decode())
            manifest = json.loads(
                archive.read("docProps/edition-manifest.json")
            )
            self.assertEqual(manifest["edition_id"], edition.edition_id)
            self.assertEqual(
                manifest["layout"],
                {"title_page": True, "copyright_page": False},
            )
            self.assertNotIn(
                "版权信息",
                archive.read("word/document.xml").decode(),
            )

        epub = exporter.export_edition_format(
            self.project.novel_id,
            edition.edition_id,
            "epub",
        )
        self.assertEqual(epub.media_type, "application/epub+zip")
        with zipfile.ZipFile(io.BytesIO(epub.content)) as archive:
            self.assertEqual(archive.namelist()[0], "mimetype")
            self.assertEqual(archive.read("mimetype"), b"application/epub+zip")
            self.assertIn("OEBPS/package.opf", archive.namelist())
            self.assertIn("OEBPS/nav.xhtml", archive.namelist())
            self.assertIn("OEBPS/edition-manifest.json", archive.namelist())
            self.assertIn("OEBPS/title.xhtml", archive.namelist())
            self.assertNotIn("OEBPS/copyright.xhtml", archive.namelist())
            self.assertIn("第一章正文", archive.read("OEBPS/chapter-000001.xhtml").decode())

    def test_edition_exports_reconcile_chapter_manifest_across_formats(self) -> None:
        self._accept(self.chapter_one, "第一章正文")
        self._accept(self.chapter_two, "第二章正文")
        service = self._service()
        review = service.review_service.review(self.project.novel_id)
        edition, _ = service.create(
            self.project.novel_id,
            BookEditionCreateRequest(
                snapshot_token=review.snapshot_token,
                expected_project_revision=review.project_revision,
            ),
        )
        exporter = NovelExportService(
            novel_service=self.novel_service,
            manuscript_service=self.service,
        )

        zip_bundle = exporter.export_edition(
            self.project.novel_id,
            edition.edition_id,
        )
        docx_bundle = exporter.export_edition_format(
            self.project.novel_id,
            edition.edition_id,
            "docx",
        )
        epub_bundle = exporter.export_edition_format(
            self.project.novel_id,
            edition.edition_id,
            "epub",
        )

        with zipfile.ZipFile(io.BytesIO(zip_bundle.content)) as archive:
            zip_index = json.loads(
                archive.read("planning/edition_chapters.json")
            )
            zip_manifest = json.loads(archive.read("manifest.json"))
            zip_chapters = [
                {
                    key: item[key]
                    for key in ("chapter_number", "title", "content_sha256")
                }
                for item in zip_index
            ]
            for item in zip_index:
                raw = archive.read(item["raw_content_path"])
                self.assertEqual(
                    hashlib.sha256(raw).hexdigest(),
                    item["content_sha256"],
                )

        with zipfile.ZipFile(io.BytesIO(docx_bundle.content)) as archive:
            docx_manifest = json.loads(
                archive.read("docProps/edition-manifest.json")
            )
            docx_chapters = [
                {
                    key: item[key]
                    for key in ("chapter_number", "title", "content_sha256")
                }
                for item in docx_manifest["chapters"]
            ]
            document_root = ElementTree.fromstring(
                archive.read("word/document.xml")
            )
            docx_text = "".join(
                element.text or ""
                for element in document_root.iter()
                if element.tag.endswith("}t")
            )

        with zipfile.ZipFile(io.BytesIO(epub_bundle.content)) as archive:
            epub_manifest = json.loads(
                archive.read("OEBPS/edition-manifest.json")
            )
            epub_chapters = [
                {
                    key: item[key]
                    for key in ("chapter_number", "title", "content_sha256")
                }
                for item in epub_manifest["chapters"]
            ]
            epub_text = ""
            for item in zip_chapters:
                chapter_number = item["chapter_number"]
                root = ElementTree.fromstring(
                    archive.read(
                        f"OEBPS/chapter-{chapter_number:06d}.xhtml"
                    )
                )
                epub_text += "".join(root.itertext())

        self.assertEqual(zip_manifest["edition"]["edition_id"], edition.edition_id)
        self.assertEqual(docx_manifest["edition_id"], edition.edition_id)
        self.assertEqual(epub_manifest["edition_id"], edition.edition_id)
        self.assertEqual(docx_chapters, zip_chapters)
        self.assertEqual(epub_chapters, zip_chapters)
        self.assertEqual(docx_manifest["chapter_count"], edition.chapter_count)
        self.assertEqual(epub_manifest["chapter_count"], edition.chapter_count)
        for chapter in edition.chapters:
            self.assertIn(chapter.title, docx_text)
            self.assertIn(chapter.content, docx_text)
            self.assertIn(chapter.title, epub_text)
            self.assertIn(chapter.content, epub_text)

    def test_reader_package_validation_fails_closed_on_tampering(self) -> None:
        self._accept(self.chapter_one, "第一章正文")
        self._accept(self.chapter_two, "第二章正文")
        service = self._service()
        review = service.review_service.review(self.project.novel_id)
        edition, _ = service.create(
            self.project.novel_id,
            BookEditionCreateRequest(
                snapshot_token=review.snapshot_token,
                expected_project_revision=review.project_revision,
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

        def repack(
            content: bytes,
            *,
            omit: set[str] | None = None,
            replacements: dict[str, bytes] | None = None,
            compress_mimetype: bool = False,
        ) -> bytes:
            output = io.BytesIO()
            with zipfile.ZipFile(io.BytesIO(content)) as source:
                members = [
                    (info, source.read(info.filename))
                    for info in source.infolist()
                    if info.filename not in (omit or set())
                ]
            with zipfile.ZipFile(output, "w") as target:
                for original, payload in members:
                    info = zipfile.ZipInfo(
                        original.filename,
                        date_time=original.date_time,
                    )
                    info.compress_type = (
                        zipfile.ZIP_DEFLATED
                        if compress_mimetype
                        and original.filename == "mimetype"
                        else original.compress_type
                    )
                    info.external_attr = original.external_attr
                    target.writestr(
                        info,
                        (replacements or {}).get(
                            original.filename,
                            payload,
                        ),
                    )
            return output.getvalue()

        missing_styles = repack(
            docx.content,
            omit={"word/styles.xml"},
        )
        with patch.object(exporter, "_zip", return_value=missing_styles):
            with self.assertRaisesRegex(
                NovelExportIntegrityError,
                "Book Edition DOCX package validation failed",
            ):
                exporter.export_edition_format(
                    self.project.novel_id,
                    edition.edition_id,
                    "docx",
                )

        with zipfile.ZipFile(io.BytesIO(epub.content)) as archive:
            original_opf = archive.read("OEBPS/package.opf")
        broken_opf = original_opf.replace(
            b'href="chapter-000001.xhtml"',
            b'href="missing.xhtml"',
            1,
        )
        self.assertNotEqual(broken_opf, original_opf)
        missing_epub_resource = repack(
            epub.content,
            replacements={"OEBPS/package.opf": broken_opf},
        )
        with patch.object(
            exporter,
            "_zip_epub",
            return_value=missing_epub_resource,
        ):
            with self.assertRaisesRegex(
                NovelExportIntegrityError,
                "Book Edition EPUB package validation failed",
            ):
                exporter.export_edition_format(
                    self.project.novel_id,
                    edition.edition_id,
                    "epub",
                )

        compressed_mimetype = repack(
            epub.content,
            compress_mimetype=True,
        )
        with patch.object(
            exporter,
            "_zip_epub",
            return_value=compressed_mimetype,
        ):
            with self.assertRaisesRegex(
                NovelExportIntegrityError,
                "Book Edition EPUB package validation failed",
            ):
                exporter.export_edition_format(
                    self.project.novel_id,
                    edition.edition_id,
                    "epub",
                )


if __name__ == "__main__":
    unittest.main()
