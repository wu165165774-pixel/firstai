from __future__ import annotations

import hashlib
import io
import json
import re
import zipfile

from dataclasses import dataclass
from typing import Any, Callable, TypeVar
from xml.sax.saxutils import escape as xml_escape

from app.manuscripts.service import ManuscriptService
from app.manuscripts.storage import ManuscriptNotFoundError
from app.book_edition.schemas import BookEdition
from app.book_edition.storage import (
    BookEditionNotFoundError,
    BookEditionStorage,
    book_edition_layout_v3_payload,
    book_edition_layout_v4_payload,
    book_edition_layout_v5_payload,
    book_edition_layout_v6_payload,
    book_edition_layout_v7_payload,
    book_edition_layout_v8_payload,
    book_edition_layout_v9_payload,
    book_edition_layout_v10_payload,
    book_edition_layout_v11_payload,
    book_edition_payload_digest,
    book_edition_payload_digest_v2,
    book_edition_payload_digest_v3,
    book_edition_payload_digest_v4,
    book_edition_payload_digest_v5,
    book_edition_payload_digest_v6,
    book_edition_payload_digest_v7,
    book_edition_payload_digest_v8,
    book_edition_payload_digest_v9,
    book_edition_payload_digest_v10,
    book_edition_payload_digest_v11,
    validate_book_edition_cover_data,
)
from app.novels.service import NovelProjectService
from app.novels.storage import NovelProjectNotFoundError
from app.novel_exports.package_validation import (
    ExportPackageValidationError,
    validate_docx_package,
    validate_epub_package,
)
from app.version import APP_VERSION


EXPORT_FORMAT = "novelforge-novel-export"
EXPORT_FORMAT_VERSION = 1
PAGE_SIZE = 500
_ZIP_TIMESTAMP = (1980, 1, 1, 0, 0, 0)
_SAFE_FILENAME = re.compile(r"[^A-Za-z0-9._-]+")
_DOCX_PAGE_TWIPS = {
    "a4": (11906, 16838),
    "a5": (8391, 11906),
    "letter": (12240, 15840),
}
_DOCX_FONT_NAMES = {
    "serif": "Times New Roman",
    "sans-serif": "Arial",
    "Noto Serif CJK SC": "Noto Serif CJK SC",
    "Noto Sans CJK SC": "Noto Sans CJK SC",
}
T = TypeVar("T")


class NovelExportNotFoundError(LookupError):
    pass


class NovelExportConflictError(RuntimeError):
    pass


class NovelExportIntegrityError(RuntimeError):
    pass


@dataclass(frozen=True)
class NovelExportBundle:
    content: bytes
    filename: str
    manifest_sha256: str
    file_count: int
    accepted_chapter_count: int
    edition_id: str | None = None
    edition_number: int | None = None
    media_type: str = "application/zip"


def _json_bytes(value: Any) -> bytes:
    return (
        json.dumps(
            value,
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        + "\n"
    ).encode("utf-8")


def _sha256(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _model(value: Any) -> dict[str, Any]:
    return value.model_dump(mode="json")


def _all_pages(loader: Callable[..., list[T]]) -> list[T]:
    result: list[T] = []
    offset = 0
    while True:
        page = loader(limit=PAGE_SIZE, offset=offset)
        result.extend(page)
        if len(page) < PAGE_SIZE:
            return result
        offset += len(page)


class FrozenEditionRenderer:
    """Render a supplied frozen snapshot without opening or initializing a database."""

    @staticmethod
    def _edition_filename(novel_id: str, edition_number: int) -> str:
        safe_id = _SAFE_FILENAME.sub("-", novel_id).strip(".-")
        if not safe_id:
            safe_id = "novel"
        return (
            f"novelforge-{safe_id[:110]}-edition-"
            f"{edition_number}.zip"
        )

    @staticmethod
    def _edition_chapter_index(edition: BookEdition) -> list[dict[str, Any]]:
        chapters = sorted(edition.chapters, key=lambda item: item.chapter_number)
        if len(chapters) != edition.chapter_count:
            raise NovelExportIntegrityError(
                "Book Edition chapter count does not match its frozen payload."
            )
        numbers = [item.chapter_number for item in chapters]
        if len(set(numbers)) != len(numbers):
            raise NovelExportIntegrityError(
                "Book Edition contains duplicate chapter coordinates."
            )
        review_chapters = edition.review.get("chapters")
        if isinstance(review_chapters, list):
            frozen_coordinates = [
                (
                    item.chapter_number,
                    item.chapter_plan_id,
                    item.chapter_plan_revision,
                    item.arc_id,
                    item.manuscript_chapter_id,
                    item.manuscript_revision,
                )
                for item in chapters
            ]
            try:
                review_coordinates = sorted(
                    (
                        int(item.get("chapter_number", 0)),
                        str(item.get("chapter_plan_id") or ""),
                        int(item.get("chapter_plan_revision", 0)),
                        str(item.get("arc_id") or ""),
                        str(item.get("manuscript_chapter_id") or ""),
                        int(item.get("accepted_revision", 0)),
                    )
                    for item in review_chapters
                    if isinstance(item, dict) and item.get("accepted") is True
                )
            except (TypeError, ValueError) as exc:
                raise NovelExportIntegrityError(
                    "Book Edition frozen Book Review coordinates are invalid."
                ) from exc
            if frozen_coordinates != review_coordinates:
                raise NovelExportIntegrityError(
                    "Book Edition chapters do not match its frozen Book Review."
                )
        result: list[dict[str, Any]] = []
        for chapter in chapters:
            content_bytes = chapter.content.encode("utf-8")
            if _sha256(content_bytes) != chapter.content_hash:
                raise NovelExportIntegrityError(
                    "Book Edition content hash mismatch: "
                    f"{edition.edition_id}:{chapter.chapter_number}"
                )
            result.append(
                {
                    "chapter_number": chapter.chapter_number,
                    "title": chapter.title,
                    "chapter_plan_id": chapter.chapter_plan_id,
                    "chapter_plan_revision": chapter.chapter_plan_revision,
                    "arc_id": chapter.arc_id,
                    "arc_revision": chapter.arc_revision,
                    "manuscript_chapter_id": chapter.manuscript_chapter_id,
                    "manuscript_revision": chapter.manuscript_revision,
                    "content_path": (
                        "manuscript/chapters/"
                        f"{chapter.chapter_number:06d}.md"
                    ),
                    "raw_content_path": (
                        "manuscript/content/"
                        f"{chapter.chapter_number:06d}.txt"
                    ),
                    "content_sha256": chapter.content_hash,
                    "source_workflow_run_id": chapter.source_workflow_run_id,
                    "source_workflow_version_id": chapter.source_workflow_version_id,
                }
            )
        if edition.cover is not None:
            if edition._cover_data is None:
                raise NovelExportIntegrityError(
                    "Book Edition cover descriptor has no frozen bytes."
                )
            try:
                validate_book_edition_cover_data(
                    edition.cover, edition._cover_data
                )
            except ValueError as exc:
                raise NovelExportIntegrityError(str(exc)) from exc
        elif edition._cover_data is not None:
            raise NovelExportIntegrityError(
                "Book Edition frozen cover bytes have no descriptor."
            )
        if edition._payload_digest is not None:
            digest_args = {
                "novel_id": edition.novel_id,
                "title": edition.title,
                "snapshot_token": edition.snapshot_token,
                "project_revision": edition.project_revision,
                "story_bible_revision": edition.story_bible_revision,
                "novel_plan_revision": edition.novel_plan_revision,
                "chapters": edition.chapters,
                "review": edition.review,
                "publication": edition.publication,
            }
            current_digest = (
                book_edition_payload_digest_v11(
                    **digest_args,
                    layout=edition.layout,
                    cover=edition.cover,
                )
                if edition._payload_digest_version == 11
                else book_edition_payload_digest_v10(
                    **digest_args,
                    layout=edition.layout,
                    cover=edition.cover,
                )
                if edition._payload_digest_version == 10
                else book_edition_payload_digest_v9(
                    **digest_args,
                    layout=edition.layout,
                    cover=edition.cover,
                )
                if edition._payload_digest_version == 9
                else book_edition_payload_digest_v8(
                    **digest_args,
                    layout=edition.layout,
                    cover=edition.cover,
                )
                if edition._payload_digest_version == 8
                else book_edition_payload_digest_v7(
                    **digest_args,
                    layout=edition.layout,
                    cover=edition.cover,
                )
                if edition._payload_digest_version == 7
                else book_edition_payload_digest_v6(
                    **digest_args,
                    layout=edition.layout,
                    cover=edition.cover,
                )
                if edition._payload_digest_version == 6
                else book_edition_payload_digest_v5(
                    **digest_args,
                    layout=edition.layout,
                    cover=edition.cover,
                )
                if edition._payload_digest_version == 5
                else book_edition_payload_digest_v4(
                    **digest_args,
                    layout=edition.layout,
                    cover=edition.cover,
                )
                if edition._payload_digest_version == 4
                else book_edition_payload_digest_v3(
                    **digest_args,
                    layout=edition.layout,
                    cover=edition.cover,
                )
                if edition._payload_digest_version == 3
                else book_edition_payload_digest_v2(
                    **digest_args,
                    cover=edition.cover,
                )
                if edition._payload_digest_version == 2
                else book_edition_payload_digest(**digest_args)
            )
            if current_digest != edition._payload_digest:
                raise NovelExportIntegrityError(
                    "Book Edition frozen payload digest mismatch."
                )
        return result

    @staticmethod
    def _edition_layout_payload(edition: BookEdition) -> dict[str, Any]:
        if edition._payload_digest_version == 11:
            return book_edition_layout_v11_payload(edition.layout)
        if edition._payload_digest_version == 10:
            return book_edition_layout_v10_payload(edition.layout)
        if edition._payload_digest_version == 9:
            return book_edition_layout_v9_payload(edition.layout)
        if edition._payload_digest_version == 8:
            return book_edition_layout_v8_payload(edition.layout)
        if edition._payload_digest_version == 7:
            return book_edition_layout_v7_payload(edition.layout)
        if edition._payload_digest_version == 6:
            return book_edition_layout_v6_payload(edition.layout)
        if edition._payload_digest_version == 5:
            return book_edition_layout_v5_payload(edition.layout)
        if edition._payload_digest_version == 4:
            return book_edition_layout_v4_payload(edition.layout)
        return book_edition_layout_v3_payload(edition.layout)

    def _edition_payload_files(self, edition: BookEdition) -> dict[str, bytes]:
        index = self._edition_chapter_index(edition)
        chapters = sorted(
            edition.chapters,
            key=lambda item: item.chapter_number,
        )
        cover_path = (
            f"assets/cover.{edition.cover.file_extension}"
            if edition.cover is not None
            else None
        )
        cover_metadata = (
            {**_model(edition.cover), "path": cover_path}
            if edition.cover is not None
            else None
        )
        book_metadata = {
            "title": edition.title,
            "novel_id": edition.novel_id,
            "edition_id": edition.edition_id,
            "edition_number": edition.edition_number,
            "status": edition.status,
            "review_status": edition.review_status,
            "snapshot_token": edition.snapshot_token,
            "publication": _model(edition.publication),
            "layout": self._edition_layout_payload(edition),
            "project_revision": edition.project_revision,
            "story_bible_revision": edition.story_bible_revision,
            "novel_plan_revision": edition.novel_plan_revision,
            "chapter_count": edition.chapter_count,
        }
        if cover_metadata is not None:
            book_metadata["cover"] = cover_metadata
        edition_payload = _model(edition)
        edition_payload["layout"] = self._edition_layout_payload(edition)
        if edition.cover is None:
            edition_payload.pop("cover", None)
        files: dict[str, bytes] = {
            "edition.json": _json_bytes(edition_payload),
            "book.json": _json_bytes(book_metadata),
            "planning/edition_chapters.json": _json_bytes(index),
        }
        publication = edition.publication
        layout = edition.layout
        combined = [f"# {edition.title}"]
        if cover_path is not None and edition._cover_data is not None:
            files[cover_path] = edition._cover_data
            combined.append(
                f"![{edition.cover.alt_text or edition.title}](../{cover_path})"
            )
        if publication.subtitle:
            combined.append(f"## {publication.subtitle}")
        if publication.author:
            combined.append(f"作者：{publication.author}")
        copyright_lines = self._publication_copyright_lines(edition)
        if copyright_lines:
            combined.append("## 版权信息\n\n" + "\n\n".join(copyright_lines))
        if layout.include_toc:
            combined.append(
                "## 目录\n\n"
                + "\n".join(
                    f"- 第 {chapter.chapter_number} 章 {chapter.title}"
                    for chapter in chapters
                )
            )
        for chapter in chapters:
            path = (
                "manuscript/chapters/"
                f"{chapter.chapter_number:06d}.md"
            )
            markdown = (
                f"# 第 {chapter.chapter_number} 章 {chapter.title}\n\n"
                f"{chapter.content.strip()}\n"
            )
            files[path] = markdown.encode("utf-8")
            files[
                "manuscript/content/"
                f"{chapter.chapter_number:06d}.txt"
            ] = chapter.content.encode("utf-8")
            combined.append(markdown.rstrip())
        files["manuscript/index.json"] = _json_bytes(index)
        files["manuscript/accepted.md"] = (
            "\n\n".join(combined).rstrip() + "\n"
        ).encode("utf-8")
        return files

    @staticmethod
    def _edition_manifest(
        edition: BookEdition,
        files: dict[str, bytes],
        *,
        application_version: str = APP_VERSION,
    ) -> dict[str, Any]:
        edition_metadata = {
            "edition_id": edition.edition_id,
            "edition_number": edition.edition_number,
            "status": edition.status,
            "review_status": edition.review_status,
            "snapshot_token": edition.snapshot_token,
            "publication": _model(edition.publication),
            "created_at": edition.created_at,
        }
        if edition.cover is not None:
            edition_metadata["cover"] = {
                **_model(edition.cover),
                "path": f"assets/cover.{edition.cover.file_extension}",
            }
        if edition._payload_digest_version in (
            3, 4, 5, 6, 7, 8, 9, 10, 11
        ):
            edition_metadata["formatting"] = (
                FrozenEditionRenderer._edition_layout_payload(edition)
            )
        return {
            "format": EXPORT_FORMAT,
            "format_version": EXPORT_FORMAT_VERSION,
            "application_version": application_version,
            "novel": {
                "novel_id": edition.novel_id,
                "title": edition.title,
                "project_revision": edition.project_revision,
                "story_bible_revision": edition.story_bible_revision,
                "novel_plan_revision": edition.novel_plan_revision,
            },
            "edition": edition_metadata,
            "selection": {
                "source": "book_edition",
                "manuscript": "frozen_accepted_only",
                "planning": "frozen_revision_references",
            },
            "counts": {
                "accepted_manuscript_chapters": edition.chapter_count,
            },
            "files": [
                {
                    "path": path,
                    "bytes": len(content),
                    "sha256": _sha256(content),
                }
                for path, content in sorted(files.items())
            ],
        }

    def _edition_core_manifest(self, edition: BookEdition) -> dict[str, Any]:
        has_copyright_page = bool(
            self._publication_copyright_lines(edition)
        )
        layout = {
            "title_page": True,
            "copyright_page": has_copyright_page,
        }
        result = {
            "format": EXPORT_FORMAT,
            "format_version": EXPORT_FORMAT_VERSION,
            "edition_id": edition.edition_id,
            "edition_number": edition.edition_number,
            "novel_id": edition.novel_id,
            "title": edition.title,
            "publication": _model(edition.publication),
            "snapshot_token": edition.snapshot_token,
            "project_revision": edition.project_revision,
            "story_bible_revision": edition.story_bible_revision,
            "novel_plan_revision": edition.novel_plan_revision,
            "chapter_count": edition.chapter_count,
            "layout": layout,
            "chapters": self._edition_chapter_index(edition),
        }
        if edition.cover is not None:
            result["cover"] = {
                **_model(edition.cover),
                "filename": f"cover.{edition.cover.file_extension}",
            }
            layout["cover"] = True
        if edition._payload_digest_version in (
            3, 4, 5, 6, 7, 8, 9, 10, 11
        ):
            result["formatting"] = self._edition_layout_payload(edition)
        return result

    @staticmethod
    def _publication_copyright_lines(edition: BookEdition) -> list[str]:
        publication = edition.publication
        return [
            line
            for line in (
                f"作者：{publication.author}" if publication.author else "",
                f"出版社：{publication.publisher}" if publication.publisher else "",
                publication.copyright_notice or "",
                publication.description or "",
            )
            if line
        ]

    def _edition_markdown(self, edition: BookEdition) -> bytes:
        self._edition_chapter_index(edition)
        chapters = sorted(
            edition.chapters,
            key=lambda item: item.chapter_number,
        )
        publication = edition.publication
        parts = [f"# {edition.title}", ""]
        if publication.subtitle:
            parts.extend([f"## {publication.subtitle}", ""])
        if publication.author:
            parts.extend([f"作者：{publication.author}", ""])
        copyright_lines = self._publication_copyright_lines(edition)
        if copyright_lines:
            parts.extend(["## 版权信息", "", *copyright_lines, ""])
        if edition.layout.include_toc:
            parts.extend(
                [
                    "## 目录",
                    "",
                    *(
                        f"- 第 {chapter.chapter_number} 章 {chapter.title}"
                        for chapter in chapters
                    ),
                    "",
                ]
            )
        for chapter in chapters:
            parts.extend(
                [
                    f"## 第 {chapter.chapter_number} 章 {chapter.title}",
                    "",
                    chapter.content,
                    "",
                ]
            )
        return "\n".join(parts).rstrip().encode("utf-8") + b"\n"

    @staticmethod
    def _docx_paragraph(
        text: str,
        *,
        style: str | None = None,
        paragraph_properties: str = "",
    ) -> str:
        properties: list[str] = []
        if style:
            properties.append(f'<w:pStyle w:val="{style}"/>')
        if paragraph_properties:
            properties.append(paragraph_properties)
        properties_xml = (
            f"<w:pPr>{''.join(properties)}</w:pPr>" if properties else ""
        )
        escaped = xml_escape(text)
        return (
            "<w:p>"
            f"{properties_xml}<w:r><w:t xml:space=\"preserve\">{escaped}</w:t></w:r>"
            "</w:p>"
        )

    @staticmethod
    def _docx_body_paragraph(text: str, layout: Any) -> str:
        alignment = "both" if layout.text_align == "justify" else "left"
        line = int(round(layout.line_spacing * 240))
        properties = (
            f'<w:jc w:val="{alignment}"/>'
            f'<w:spacing w:line="{line}" w:lineRule="auto"/>'
        )
        if layout.paragraph_indent_em:
            first_line_chars = int(round(layout.paragraph_indent_em * 100))
            properties += f'<w:ind w:firstLineChars="{first_line_chars}"/>'
        if layout.widow_orphan_control:
            properties += "<w:widowControl/>"
        return FrozenEditionRenderer._docx_paragraph(
            text,
            style="BodyText",
            paragraph_properties=properties,
        )

    @staticmethod
    def _docx_page_break() -> str:
        return '<w:p><w:r><w:br w:type="page"/></w:r></w:p>'

    @staticmethod
    def _docx_section_properties(
        *,
        header_reference: str,
        footer_reference: str,
        page_width: int,
        page_height: int,
        margin_twips: int,
        running_margin: str,
        gutter_twips: int = 0,
        section_type: str = "",
        page_number_start: str = "",
        first_page_running_matter: str = "",
    ) -> str:
        section_type_xml = (
            f'<w:type w:val="{section_type}"/>'
            if section_type
            else ""
        )
        gutter_margin = (
            f' w:gutter="{gutter_twips}"' if gutter_twips else ""
        )
        return (
            "<w:sectPr>"
            f"{header_reference}{footer_reference}{section_type_xml}"
            f'<w:pgSz w:w="{page_width}" w:h="{page_height}"/>'
            f'<w:pgMar w:top="{margin_twips}" w:right="{margin_twips}" '
            f'w:bottom="{margin_twips}" w:left="{margin_twips}"'
            f'{running_margin}{gutter_margin}/>'
            f"{page_number_start}{first_page_running_matter}"
            "</w:sectPr>"
        )

    @staticmethod
    def _docx_section_break(section_properties: str) -> str:
        return f"<w:p><w:pPr>{section_properties}</w:pPr></w:p>"

    @staticmethod
    def _docx_running_part(
        *,
        root_tag: str,
        text: str | None = None,
        page_numbers: bool = False,
        alignment: str = "center",
        page_number_alignment: str | None = None,
    ) -> bytes:
        if page_numbers and page_number_alignment is not None:
            text_paragraph = (
                f'<w:p><w:pPr><w:jc w:val="{alignment}"/></w:pPr>'
                f'<w:r><w:t xml:space="preserve">{xml_escape(text)}</w:t>'
                '</w:r></w:p>'
                if text
                else ""
            )
            number_paragraph = (
                f'<w:p><w:pPr><w:jc w:val="{page_number_alignment}"/>'
                '</w:pPr><w:fldSimple w:instr=" PAGE ">'
                '<w:r><w:t>1</w:t></w:r></w:fldSimple></w:p>'
            )
            return (
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                f'<w:{root_tag} xmlns:w="http://schemas.openxmlformats.org/'
                'wordprocessingml/2006/main">'
                f'{text_paragraph}{number_paragraph}</w:{root_tag}>'
            ).encode("utf-8")
        runs = (
            f'<w:r><w:t xml:space="preserve">{xml_escape(text)}</w:t></w:r>'
            if text
            else ""
        )
        if text and page_numbers:
            runs += '<w:r><w:t xml:space="preserve"> · </w:t></w:r>'
        if page_numbers:
            runs += (
                '<w:fldSimple w:instr=" PAGE ">'
                '<w:r><w:t>1</w:t></w:r>'
                '</w:fldSimple>'
            )
        return (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<w:{root_tag} '
            'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            f'<w:p><w:pPr><w:jc w:val="{alignment}"/></w:pPr>'
            f'{runs}</w:p></w:{root_tag}>'
        ).encode("utf-8")

    @staticmethod
    def _css_string(value: str) -> str:
        escaped = (
            value.replace("\\", "\\\\")
            .replace('"', '\\"')
            .replace("\r", " ")
            .replace("\n", " ")
        )
        return f'"{escaped}"'

    @staticmethod
    def _docx_cover_paragraph(alt_text: str) -> str:
        return (
            '<w:p><w:pPr><w:jc w:val="center"/></w:pPr><w:r><w:drawing>'
            '<wp:inline distT="0" distB="0" distL="0" distR="0">'
            '<wp:extent cx="4114800" cy="5486400"/>'
            f'<wp:docPr id="1" name="Cover" descr="{xml_escape(alt_text, {chr(34): "&quot;"})}"/>'
            '<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">'
            '<pic:pic><pic:nvPicPr><pic:cNvPr id="0" name="Cover"/>'
            '<pic:cNvPicPr/></pic:nvPicPr><pic:blipFill>'
            '<a:blip r:embed="rIdCover"/><a:stretch><a:fillRect/></a:stretch>'
            '</pic:blipFill><pic:spPr><a:xfrm><a:off x="0" y="0"/>'
            '<a:ext cx="4114800" cy="5486400"/></a:xfrm>'
            '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr>'
            '</pic:pic></a:graphicData></a:graphic></wp:inline>'
            '</w:drawing></w:r></w:p>'
        )

    def _edition_docx_files(self, edition: BookEdition) -> tuple[dict[str, bytes], bytes]:
        core_manifest = _json_bytes(self._edition_core_manifest(edition))
        publication = edition.publication
        layout = edition.layout
        mirrored_headers = layout.mirrored_running_headers
        binding_gutter = layout.binding_gutter_mm > 0
        outside_page_numbers = layout.outside_page_numbers
        suppress_chapter_opening_headers = (
            layout.suppress_chapter_opening_headers
        )
        even_odd_running_matter = mirrored_headers or outside_page_numbers
        has_document_settings = even_odd_running_matter or binding_gutter
        has_header = (
            layout.running_header == "book_title" or mirrored_headers
        )
        has_footer = (
            layout.running_footer == "book_title" or layout.page_numbers
        )
        copyright_lines = self._publication_copyright_lines(edition)
        chapters = sorted(
            edition.chapters,
            key=lambda item: item.chapter_number,
        )
        page_width, page_height = _DOCX_PAGE_TWIPS[layout.page_size]
        margin_twips = round(layout.margin_mm * 1440 / 25.4)
        gutter_twips = round(layout.binding_gutter_mm * 1440 / 25.4)
        font_name = xml_escape(_DOCX_FONT_NAMES[layout.font_family])
        font_half_points = layout.font_size_pt * 2
        header_reference = (
            '<w:headerReference w:type="default" r:id="rIdHeader"/>'
            if has_header
            else ""
        )
        even_header_reference = (
            '<w:headerReference w:type="even" r:id="rIdHeader"/>'
            if mirrored_headers
            else ""
        )
        chapter_first_header_reference = (
            '<w:headerReference w:type="first" '
            'r:id="rIdHeaderChapterFirst"/>'
            if suppress_chapter_opening_headers
            else ""
        )
        footer_reference = (
            '<w:footerReference w:type="default" r:id="rIdFooter"/>'
            if has_footer
            else ""
        )
        even_footer_reference = (
            '<w:footerReference w:type="even" r:id="rIdFooterEven"/>'
            if outside_page_numbers and has_footer
            else '<w:footerReference w:type="even" r:id="rIdFooter"/>'
            if mirrored_headers and has_footer
            else ""
        )
        chapter_first_footer_reference = (
            '<w:footerReference w:type="first" r:id="rIdFooter"/>'
            if suppress_chapter_opening_headers and has_footer
            else ""
        )
        running_margin = (
            ' w:header="720" w:footer="720"'
            if has_header or has_footer
            else ""
        )
        page_number_start = (
            f'<w:pgNumType w:start="{layout.page_number_start}"/>'
            if layout.page_numbers and layout.page_number_start != 1
            else ""
        )
        first_page_running_matter = (
            "<w:titlePg/>"
            if layout.suppress_first_page_running_matter
            else ""
        )
        front_section_properties = self._docx_section_properties(
            header_reference=header_reference + even_header_reference,
            footer_reference=footer_reference + even_footer_reference,
            page_width=page_width,
            page_height=page_height,
            margin_twips=margin_twips,
            running_margin=running_margin,
            gutter_twips=gutter_twips,
            page_number_start=page_number_start,
            first_page_running_matter=first_page_running_matter,
        )
        chapter_section_properties = [
            self._docx_section_properties(
                header_reference=(
                    '<w:headerReference w:type="default" '
                    f'r:id="rIdHeaderChapter{chapter.chapter_number:06d}"/>'
                    + even_header_reference
                    if mirrored_headers
                    else header_reference
                )
                + chapter_first_header_reference,
                footer_reference=(
                    footer_reference
                    + even_footer_reference
                    + chapter_first_footer_reference
                ),
                page_width=page_width,
                page_height=page_height,
                margin_twips=margin_twips,
                running_margin=running_margin,
                gutter_twips=gutter_twips,
                section_type="oddPage",
                first_page_running_matter=(
                    "<w:titlePg/>"
                    if suppress_chapter_opening_headers
                    else ""
                ),
            )
            for chapter in chapters
        ]
        body = []
        if edition.cover is not None:
            body.append(
                self._docx_cover_paragraph(
                    edition.cover.alt_text or edition.title
                )
            )
            body.append(self._docx_page_break())
        body.append(self._docx_paragraph(edition.title, style="Title"))
        if publication.subtitle:
            body.append(self._docx_paragraph(publication.subtitle, style="Subtitle"))
        if publication.author:
            body.append(self._docx_paragraph(publication.author))
        body.append(self._docx_page_break())
        if copyright_lines:
            body.append(self._docx_paragraph("版权信息", style="Heading1"))
            body.extend(self._docx_paragraph(line) for line in copyright_lines)
            body.append(self._docx_page_break())
        if layout.include_toc:
            body.append(self._docx_paragraph("目录", style="Heading1"))
            body.extend(
                self._docx_paragraph(
                    f"第 {chapter.chapter_number} 章 {chapter.title}"
                )
                for chapter in chapters
            )
            body.append(self._docx_page_break())
        if layout.chapter_start_on_right_page:
            body.pop()
            body.append(
                self._docx_section_break(front_section_properties)
            )
        for chapter_index, chapter in enumerate(chapters):
            if (
                chapter_index
                and layout.chapter_page_break
                and not layout.chapter_start_on_right_page
            ):
                body.append(self._docx_page_break())
            body.append(
                self._docx_paragraph(
                    f"第 {chapter.chapter_number} 章 {chapter.title}",
                    style="Heading1",
                    paragraph_properties=(
                        "<w:keepNext/>"
                        if layout.widow_orphan_control
                        else ""
                    ),
                )
            )
            for paragraph in chapter.content.splitlines() or [chapter.content]:
                body.append(self._docx_body_paragraph(paragraph, layout))
            if (
                layout.chapter_start_on_right_page
                and chapter_index < len(chapters) - 1
            ):
                body.append(
                    self._docx_section_break(
                        chapter_section_properties[chapter_index]
                    )
                )
        body_style = (
            '<w:style w:type="paragraph" w:styleId="BodyText">'
            '<w:name w:val="Body Text"/><w:basedOn w:val="Normal"/>'
            f'<w:rPr><w:rFonts w:ascii="{font_name}" w:hAnsi="{font_name}" '
            f'w:eastAsia="{font_name}"/><w:sz w:val="{font_half_points}"/>'
            f'<w:szCs w:val="{font_half_points}"/></w:rPr>'
            '</w:style>'
        )
        document = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
            'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" '
            'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
            'xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture">'
            f"<w:body>{''.join(body)}"
            f"{chapter_section_properties[-1] if layout.chapter_start_on_right_page else front_section_properties}"
            "</w:body></w:document>"
        ).encode("utf-8")
        creator = (
            f"<dc:creator>{xml_escape(publication.author)}</dc:creator>"
            if publication.author
            else ""
        )
        description = (
            f"<dc:description>{xml_escape(publication.description)}</dc:description>"
            if publication.description
            else ""
        )
        cover_content_type = (
            f'<Default Extension="{edition.cover.file_extension}" '
            f'ContentType="{edition.cover.media_type}"/>'
            if edition.cover is not None
            else ""
        )
        running_content_types = (
            (
                '<Override PartName="/word/header1.xml" '
                'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.header+xml"/>'
                if has_header
                else ""
            )
            + (
                '<Override PartName="/word/footer1.xml" '
                'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.footer+xml"/>'
                if has_footer
                else ""
            )
        )
        even_footer_content_type = (
            '<Override PartName="/word/footer-even.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.'
            'wordprocessingml.footer+xml"/>'
            if outside_page_numbers
            else ""
        )
        chapter_header_content_types = (
            "".join(
                '<Override PartName="/word/'
                f'header-chapter-{chapter.chapter_number:06d}.xml" '
                'ContentType="application/vnd.openxmlformats-officedocument.'
                'wordprocessingml.header+xml"/>'
                for chapter in chapters
            )
            if mirrored_headers
            else ""
        )
        chapter_first_header_content_type = (
            '<Override PartName="/word/header-chapter-first.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.'
            'wordprocessingml.header+xml"/>'
            if suppress_chapter_opening_headers
            else ""
        )
        settings_content_type = (
            '<Override PartName="/word/settings.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.'
            'wordprocessingml.settings+xml"/>'
            if has_document_settings
            else ""
        )
        content_types = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Default Extension="json" ContentType="application/json"/>'
            f"{cover_content_type}"
            '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
            '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
            f"{running_content_types}"
            f"{even_footer_content_type}"
            f"{chapter_header_content_types}"
            f"{chapter_first_header_content_type}"
            f"{settings_content_type}"
            '<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>'
            '<Override PartName="/docProps/app.xml" ContentType="application/vnd.openxmlformats-officedocument.extended-properties+xml"/>'
            "</Types>"
        ).encode("utf-8")
        cover_relationship = (
            '<Relationship Id="rIdCover" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" '
            f'Target="media/cover.{edition.cover.file_extension}"/>'
            if edition.cover is not None
            else ""
        )
        running_relationships = (
            (
                '<Relationship Id="rIdHeader" '
                'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/header" '
                'Target="header1.xml"/>'
                if has_header
                else ""
            )
            + (
                '<Relationship Id="rIdFooter" '
                'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/footer" '
                'Target="footer1.xml"/>'
                if has_footer
                else ""
            )
        )
        even_footer_relationship = (
            '<Relationship Id="rIdFooterEven" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/'
            'relationships/footer" Target="footer-even.xml"/>'
            if outside_page_numbers
            else ""
        )
        chapter_header_relationships = (
            "".join(
                '<Relationship '
                f'Id="rIdHeaderChapter{chapter.chapter_number:06d}" '
                'Type="http://schemas.openxmlformats.org/officeDocument/'
                '2006/relationships/header" '
                f'Target="header-chapter-{chapter.chapter_number:06d}.xml"/>'
                for chapter in chapters
            )
            if mirrored_headers
            else ""
        )
        chapter_first_header_relationship = (
            '<Relationship Id="rIdHeaderChapterFirst" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/'
            'relationships/header" Target="header-chapter-first.xml"/>'
            if suppress_chapter_opening_headers
            else ""
        )
        settings_relationship = (
            '<Relationship Id="rIdSettings" '
            'Type="http://schemas.openxmlformats.org/officeDocument/'
            '2006/relationships/settings" Target="settings.xml"/>'
            if has_document_settings
            else ""
        )
        files = {
            "[Content_Types].xml": content_types,
            "_rels/.rels": (
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
                '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/>'
                '<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/extended-properties" Target="docProps/app.xml"/>'
                "</Relationships>"
            ).encode("utf-8"),
            "word/document.xml": document,
            "word/_rels/document.xml.rels": (
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
                f"{cover_relationship}"
                f"{running_relationships}"
                f"{even_footer_relationship}"
                f"{chapter_header_relationships}"
                f"{chapter_first_header_relationship}"
                f"{settings_relationship}"
                "</Relationships>"
            ).encode("utf-8"),
            "word/styles.xml": (
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/></w:style>'
                '<w:style w:type="paragraph" w:styleId="Title"><w:name w:val="Title"/><w:basedOn w:val="Normal"/><w:uiPriority w:val="1"/></w:style>'
                '<w:style w:type="paragraph" w:styleId="Subtitle"><w:name w:val="Subtitle"/><w:basedOn w:val="Normal"/><w:uiPriority w:val="2"/></w:style>'
                '<w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/><w:basedOn w:val="Normal"/><w:uiPriority w:val="9"/></w:style>'
                f"{body_style}"
                "</w:styles>"
            ).encode("utf-8"),
            "docProps/core.xml": (
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" xmlns:dc="http://purl.org/dc/elements/1.1/">'
                f"<dc:title>{xml_escape(edition.title)}</dc:title>"
                f"{creator}"
                f"{description}"
                f"<dc:identifier>{xml_escape(edition.edition_id)}</dc:identifier>"
                "<dcterms:created xmlns:dcterms=\"http://purl.org/dc/terms/\" xmlns:xsi=\"http://www.w3.org/2001/XMLSchema-instance\" xsi:type=\"dcterms:W3CDTF\">2000-01-01T00:00:00Z</dcterms:created>"
                "</cp:coreProperties>"
            ).encode("utf-8"),
            "docProps/app.xml": (
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties">'
                "<Application>NovelForge</Application>"
                f"<Pages>{max(1, edition.chapter_count + 1 + int(bool(copyright_lines)) + int(edition.cover is not None))}</Pages>"
                "</Properties>"
            ).encode("utf-8"),
            "docProps/edition-manifest.json": core_manifest,
        }
        if edition.cover is not None and edition._cover_data is not None:
            files[
                f"word/media/cover.{edition.cover.file_extension}"
            ] = edition._cover_data
        if has_header:
            files["word/header1.xml"] = self._docx_running_part(
                root_tag="hdr",
                text=edition.title,
                alignment="left" if mirrored_headers else "center",
            )
        if has_document_settings:
            settings_controls = (
                ("<w:evenAndOddHeaders/>" if even_odd_running_matter else "")
                + ("<w:mirrorMargins/>" if binding_gutter else "")
            )
            files["word/settings.xml"] = (
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<w:settings xmlns:w="http://schemas.openxmlformats.org/'
                f'wordprocessingml/2006/main">{settings_controls}'
                '</w:settings>'
            ).encode("utf-8")
        if mirrored_headers:
            for chapter in chapters:
                files[
                    f"word/header-chapter-{chapter.chapter_number:06d}.xml"
                ] = self._docx_running_part(
                    root_tag="hdr",
                    text=(
                        f"第 {chapter.chapter_number} 章 {chapter.title}"
                    ),
                    alignment="right",
                )
        if suppress_chapter_opening_headers:
            files["word/header-chapter-first.xml"] = (
                self._docx_running_part(root_tag="hdr")
            )
        if has_footer:
            files["word/footer1.xml"] = self._docx_running_part(
                root_tag="ftr",
                text=(
                    edition.title
                    if layout.running_footer == "book_title"
                    else None
                ),
                page_numbers=layout.page_numbers,
                page_number_alignment=(
                    "right" if outside_page_numbers else None
                ),
            )
        if outside_page_numbers:
            files["word/footer-even.xml"] = self._docx_running_part(
                root_tag="ftr",
                text=(
                    edition.title
                    if layout.running_footer == "book_title"
                    else None
                ),
                page_numbers=True,
                page_number_alignment="left",
            )
        return files, core_manifest

    def _edition_epub_files(self, edition: BookEdition) -> tuple[dict[str, bytes], bytes]:
        core_manifest = _json_bytes(self._edition_core_manifest(edition))
        publication = edition.publication
        layout = edition.layout
        copyright_lines = self._publication_copyright_lines(edition)
        epub_metadata = "".join(
            item
            for item in (
                (
                    f"<dc:creator>{xml_escape(publication.author)}</dc:creator>"
                    if publication.author
                    else ""
                ),
                (
                    f"<dc:publisher>{xml_escape(publication.publisher)}</dc:publisher>"
                    if publication.publisher
                    else ""
                ),
                (
                    f"<dc:description>{xml_escape(publication.description)}</dc:description>"
                    if publication.description
                    else ""
                ),
                (
                    f"<dc:rights>{xml_escape(publication.copyright_notice)}</dc:rights>"
                    if publication.copyright_notice
                    else ""
                ),
            )
        )
        chapters = sorted(
            edition.chapters,
            key=lambda item: item.chapter_number,
        )
        css_font = {
            "serif": "serif",
            "sans-serif": "sans-serif",
            "Noto Serif CJK SC": "'Noto Serif CJK SC', serif",
            "Noto Sans CJK SC": "'Noto Sans CJK SC', sans-serif",
        }[layout.font_family]
        css_align = "justify" if layout.text_align == "justify" else "left"
        chapter_break = (
            "break-before: right; page-break-before: right;"
            if layout.chapter_start_on_right_page
            else "break-before: page;"
            if layout.chapter_page_break
            else ""
        )
        widow_orphan_rules = (
            ".chapter p { widows: 2; orphans: 2; }"
            ".chapter h1 { break-after: avoid; page-break-after: avoid; }"
            if layout.widow_orphan_control
            else ""
        )
        # Reflowable EPUB readers do not consistently implement CSS Paged Media
        # margin boxes. EPUBCheck 5.3 rejects nested @top-*/@bottom-* rules, so
        # running headers, footers and page numbers remain frozen metadata and
        # DOCX rendering concerns instead of making the EPUB package invalid.
        binding_page_rules = (
            "@page:left { "
            f"margin-left: {layout.margin_mm}mm; "
            f"margin-right: {layout.margin_mm + layout.binding_gutter_mm}mm; "
            "}"
            "@page:right { "
            f"margin-left: {layout.margin_mm + layout.binding_gutter_mm}mm; "
            f"margin-right: {layout.margin_mm}mm; "
            "}"
            if layout.binding_gutter_mm > 0
            else ""
        )
        stylesheet = (
            "@page { "
            f"size: {layout.page_size}; margin: {layout.margin_mm}mm; "
            "}"
            f"{binding_page_rules}"
            "body { "
            f"font-family: {css_font}; font-size: {layout.font_size_pt}pt; "
            f"line-height: {layout.line_spacing}; text-align: {css_align}; "
            "}"
            "p { "
            f"text-indent: {layout.paragraph_indent_em}em; "
            "margin: 0 0 0.75em; "
            "}"
            f".chapter {{ {chapter_break} }}"
            f"{widow_orphan_rules}"
            "h1, h2 { text-align: center; }"
        ).encode("utf-8")
        chapter_items: list[str] = []
        chapter_refs: list[str] = []
        cover_markup = (
            f'<img src="images/cover.{edition.cover.file_extension}" '
            f'alt="{xml_escape(edition.cover.alt_text or edition.title, {chr(34): "&quot;"})}"/>'
            if edition.cover is not None
            else ""
        )
        files: dict[str, bytes] = {
            "mimetype": b"application/epub+zip",
            "META-INF/container.xml": (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
                '<rootfiles><rootfile full-path="OEBPS/package.opf" media-type="application/oebps-package+xml"/></rootfiles>'
                "</container>"
            ).encode("utf-8"),
            "OEBPS/edition-manifest.json": core_manifest,
            "OEBPS/styles/edition.css": stylesheet,
            "OEBPS/title.xhtml": (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<html xmlns="http://www.w3.org/1999/xhtml"><head>'
                f"<title>{xml_escape(edition.title)}</title>"
                '<link rel="stylesheet" type="text/css" href="styles/edition.css"/>'
                "</head><body>"
                f"{cover_markup}"
                f"<h1>{xml_escape(edition.title)}</h1>"
                + (
                    f"<h2>{xml_escape(publication.subtitle)}</h2>"
                    if publication.subtitle
                    else ""
                )
                + (
                    f"<p>{xml_escape(publication.author)}</p>"
                    if publication.author
                    else ""
                )
                + "</body></html>"
            ).encode("utf-8"),
        }
        front_items = [
            '<item id="title-page" href="title.xhtml" media-type="application/xhtml+xml"/>'
        ]
        if edition.cover is not None and edition._cover_data is not None:
            files[
                f"OEBPS/images/cover.{edition.cover.file_extension}"
            ] = edition._cover_data
            front_items.append(
                '<item id="cover-image" '
                f'href="images/cover.{edition.cover.file_extension}" '
                f'media-type="{edition.cover.media_type}" properties="cover-image"/>'
            )
        front_refs = ['<itemref idref="title-page"/>']
        nav_items = ['<li><a href="title.xhtml">书名页</a></li>']
        if layout.include_toc:
            files["OEBPS/contents.xhtml"] = (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<html xmlns="http://www.w3.org/1999/xhtml"><head>'
                '<title>目录</title>'
                '<link rel="stylesheet" type="text/css" href="styles/edition.css"/>'
                '</head><body><h1>目录</h1><ol>'
                + "".join(
                    f'<li><a href="chapter-{chapter.chapter_number:06d}.xhtml">'
                    f"第 {chapter.chapter_number} 章 {xml_escape(chapter.title)}</a></li>"
                    for chapter in chapters
                )
                + "</ol></body></html>"
            ).encode("utf-8")
            front_items.append(
                '<item id="contents-page" href="contents.xhtml" media-type="application/xhtml+xml"/>'
            )
            front_refs.append('<itemref idref="contents-page"/>')
            nav_items.append('<li><a href="contents.xhtml">目录</a></li>')
        if copyright_lines:
            files["OEBPS/copyright.xhtml"] = (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<html xmlns="http://www.w3.org/1999/xhtml"><head>'
                '<title>版权信息</title>'
                '<link rel="stylesheet" type="text/css" href="styles/edition.css"/>'
                '</head><body><h1>版权信息</h1>'
                + "".join(
                    f"<p>{xml_escape(line)}</p>" for line in copyright_lines
                )
                + "</body></html>"
            ).encode("utf-8")
            front_items.append(
                '<item id="copyright-page" href="copyright.xhtml" media-type="application/xhtml+xml"/>'
            )
            front_refs.append('<itemref idref="copyright-page"/>')
            nav_items.append(
                '<li><a href="copyright.xhtml">版权信息</a></li>'
            )
        for chapter in chapters:
            item_id = f"chapter-{chapter.chapter_number:06d}"
            href = f"{item_id}.xhtml"
            chapter_items.append(
                f'<item id="{item_id}" href="{href}" media-type="application/xhtml+xml"/>'
            )
            chapter_refs.append(f'<itemref idref="{item_id}"/>')
            paragraphs = "".join(
                f"<p>{xml_escape(line)}</p>"
                for line in (chapter.content.splitlines() or [chapter.content])
            )
            body_tag = (
                '<body class="chapter">'
                if (
                    layout.chapter_page_break
                    or layout.widow_orphan_control
                    or layout.chapter_start_on_right_page
                )
                else "<body>"
            )
            files[f"OEBPS/{href}"] = (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<html xmlns="http://www.w3.org/1999/xhtml"><head>'
                f"<title>{xml_escape(chapter.title)}</title>"
                '<link rel="stylesheet" type="text/css" href="styles/edition.css"/>'
                f"</head>{body_tag}"
                f"<h1>第 {chapter.chapter_number} 章 {xml_escape(chapter.title)}</h1>"
                f"{paragraphs}</body></html>"
            ).encode("utf-8")
        files["OEBPS/nav.xhtml"] = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops"><head>'
            f"<title>{xml_escape(edition.title)}</title></head><body><nav epub:type=\"toc\"><ol>"
            + "".join(nav_items)
            + "".join(
                f'<li><a href="chapter-{chapter.chapter_number:06d}.xhtml">第 {chapter.chapter_number} 章 {xml_escape(chapter.title)}</a></li>'
                for chapter in chapters
            )
            + "</ol></nav></body></html>"
        ).encode("utf-8")
        cover_metadata = (
            '<meta name="cover" content="cover-image"/>'
            if edition.cover is not None
            else ""
        )
        files["OEBPS/package.opf"] = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="bookid">'
            f'<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:identifier id="bookid">{xml_escape(edition.edition_id)}</dc:identifier><dc:title>{xml_escape(edition.title)}</dc:title><dc:language>{xml_escape(publication.language)}</dc:language>{epub_metadata}{cover_metadata}<meta property="dcterms:modified">2000-01-01T00:00:00Z</meta></metadata>'
            '<manifest><item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>'
            '<item id="edition-manifest" href="edition-manifest.json" media-type="application/json"/>'
            '<item id="edition-style" href="styles/edition.css" media-type="text/css"/>'
            + "".join(front_items)
            + "".join(chapter_items)
            + "</manifest><spine>"
            + "".join(front_refs)
            + "".join(chapter_refs)
            + "</spine></package>"
        ).encode("utf-8")
        return files, core_manifest

    def edition_files(
        self,
        edition: BookEdition,
        export_format: str,
        *,
        application_version: str = APP_VERSION,
    ) -> tuple[dict[str, bytes], bytes]:
        if export_format == "zip":
            payload = self._edition_payload_files(edition)
            manifest = _json_bytes(
                self._edition_manifest(
                    edition,
                    payload,
                    application_version=application_version,
                )
            )
            return {"manifest.json": manifest, **payload}, manifest
        if export_format == "docx":
            return self._edition_docx_files(edition)
        if export_format == "epub":
            return self._edition_epub_files(edition)
        raise NovelExportIntegrityError(f"Unsupported Edition export format: {export_format}")


class NovelExportService(FrozenEditionRenderer):
    """Build a read-only, deterministic ZIP from one Novel authority scope."""

    def __init__(
        self,
        novel_service: NovelProjectService | None = None,
        manuscript_service: ManuscriptService | None = None,
        edition_storage: BookEditionStorage | None = None,
    ) -> None:
        self.novel_service = novel_service or NovelProjectService()
        self.manuscript_service = manuscript_service or ManuscriptService()
        self.edition_storage = edition_storage or BookEditionStorage(
            self.novel_service.storage.db_path
        )

    def _load_edition(self, novel_id: str, edition_id: str) -> BookEdition:
        try:
            return self.edition_storage.get(novel_id, edition_id)
        except BookEditionNotFoundError as exc:
            raise NovelExportNotFoundError(
                f"Book Edition not found: {edition_id}"
            ) from exc
        except (KeyError, TypeError, ValueError) as exc:
            raise NovelExportIntegrityError(
                "Book Edition frozen payload cannot be decoded."
            ) from exc

    def _load_snapshot(self, novel_id: str) -> dict[str, Any]:
        try:
            project = self.novel_service.get_project(novel_id)
            story_bible = self.novel_service.get_story_bible(novel_id)
            novel_plan = self.novel_service.get_novel_plan(novel_id)
            entities = _all_pages(
                lambda **page: self.novel_service.list_entities(
                    novel_id,
                    **page,
                )
            )
            story_arcs = _all_pages(
                lambda **page: self.novel_service.list_story_arcs(
                    novel_id,
                    **page,
                )
            )
            chapter_plans = _all_pages(
                lambda **page: self.novel_service.list_chapter_plans(
                    novel_id,
                    **page,
                )
            )
            manuscript_chapters = _all_pages(
                lambda **page: self.manuscript_service.list_chapters(
                    novel_id,
                    **page,
                )
            )
        except (NovelProjectNotFoundError, ManuscriptNotFoundError) as exc:
            raise NovelExportNotFoundError(
                f"Novel Project not found: {novel_id}"
            ) from exc

        accepted = []
        for chapter in manuscript_chapters:
            if chapter.accepted_revision is None:
                continue
            detail = self.manuscript_service.get_chapter(
                novel_id,
                chapter.manuscript_chapter_id,
            )
            if detail.accepted is None:
                raise NovelExportIntegrityError(
                    "Accepted Manuscript pointer has no revision: "
                    f"{chapter.manuscript_chapter_id}"
                )
            accepted.append((chapter, detail.accepted))

        return {
            "project": project,
            "story_bible": story_bible,
            "novel_plan": novel_plan,
            "entities": entities,
            "story_arcs": story_arcs,
            "chapter_plans": chapter_plans,
            "manuscript_chapters": manuscript_chapters,
            "accepted": accepted,
        }

    @staticmethod
    def _snapshot_token(snapshot: dict[str, Any]) -> str:
        value = {
            "project": [
                snapshot["project"].novel_id,
                snapshot["project"].revision,
                snapshot["project"].story_bible_revision,
            ],
            "story_bible": snapshot["story_bible"].revision,
            "novel_plan": snapshot["novel_plan"].revision,
            "entities": [
                [item.entity_id, item.revision]
                for item in snapshot["entities"]
            ],
            "story_arcs": [
                [item.arc_id, item.revision]
                for item in snapshot["story_arcs"]
            ],
            "chapter_plans": [
                [item.chapter_plan_id, item.revision]
                for item in snapshot["chapter_plans"]
            ],
            "manuscript_chapters": [
                [
                    item.manuscript_chapter_id,
                    item.revision,
                    item.latest_revision,
                    item.accepted_revision,
                ]
                for item in snapshot["manuscript_chapters"]
            ],
        }
        return _sha256(_json_bytes(value))

    @staticmethod
    def _chapter_title(chapter_plan: Any | None, number: int) -> str:
        title = str(getattr(chapter_plan, "title", "") or "").strip()
        return title or f"第 {number} 章"

    def _payload_files(self, snapshot: dict[str, Any]) -> dict[str, bytes]:
        project = snapshot["project"]
        chapter_plan_by_id = {
            item.chapter_plan_id: item
            for item in snapshot["chapter_plans"]
        }
        files: dict[str, bytes] = {
            "project.json": _json_bytes(_model(project)),
            "planning/story_bible.json": _json_bytes(
                _model(snapshot["story_bible"])
            ),
            "planning/novel_plan.json": _json_bytes(
                _model(snapshot["novel_plan"])
            ),
            "planning/entities.json": _json_bytes(
                [_model(item) for item in snapshot["entities"]]
            ),
            "planning/story_arcs.json": _json_bytes(
                [_model(item) for item in snapshot["story_arcs"]]
            ),
            "planning/chapter_plans.json": _json_bytes(
                [_model(item) for item in snapshot["chapter_plans"]]
            ),
        }

        index: list[dict[str, Any]] = []
        combined: list[str] = [f"# {project.title}"]
        for chapter, revision in snapshot["accepted"]:
            raw_content = revision.content.encode("utf-8")
            if _sha256(raw_content) != revision.content_hash:
                raise NovelExportIntegrityError(
                    "Accepted Manuscript content hash mismatch: "
                    f"{chapter.manuscript_chapter_id}:{revision.revision}"
                )
            plan = chapter_plan_by_id.get(chapter.chapter_plan_id)
            title = self._chapter_title(plan, chapter.chapter_number)
            path = (
                "manuscript/chapters/"
                f"{chapter.chapter_number:06d}.md"
            )
            markdown = (
                f"# 第 {chapter.chapter_number} 章 {title}\n\n"
                f"{revision.content.strip()}\n"
            )
            files[path] = markdown.encode("utf-8")
            combined.append(markdown.rstrip())
            index.append(
                {
                    "manuscript_chapter_id": chapter.manuscript_chapter_id,
                    "chapter_number": chapter.chapter_number,
                    "title": title,
                    "accepted_revision": revision.revision,
                    "accepted_at": chapter.accepted_at,
                    "content_path": path,
                    "content_sha256": revision.content_hash,
                    "source_workflow_run_id": revision.source_workflow_run_id,
                    "source_workflow_version_id": (
                        revision.source_workflow_version_id
                    ),
                    "source_project_revision": (
                        revision.source_project_revision
                    ),
                    "source_story_bible_revision": (
                        revision.source_story_bible_revision
                    ),
                    "source_novel_plan_revision": (
                        revision.source_novel_plan_revision
                    ),
                    "source_story_arc_id": revision.source_story_arc_id,
                    "source_story_arc_revision": (
                        revision.source_story_arc_revision
                    ),
                    "source_chapter_plan_id": (
                        revision.source_chapter_plan_id
                    ),
                    "source_chapter_plan_revision": (
                        revision.source_chapter_plan_revision
                    ),
                }
            )

        files["manuscript/index.json"] = _json_bytes(index)
        files["manuscript/accepted.md"] = (
            "\n\n".join(combined).rstrip() + "\n"
        ).encode("utf-8")
        return files

    @staticmethod
    def _manifest(
        snapshot: dict[str, Any],
        files: dict[str, bytes],
    ) -> dict[str, Any]:
        project = snapshot["project"]
        return {
            "format": EXPORT_FORMAT,
            "format_version": EXPORT_FORMAT_VERSION,
            "application_version": APP_VERSION,
            "novel": {
                "novel_id": project.novel_id,
                "user_id": project.user_id,
                "title": project.title,
                "project_revision": project.revision,
                "story_bible_revision": project.story_bible_revision,
                "novel_plan_revision": snapshot["novel_plan"].revision,
            },
            "selection": {
                "manuscript": "accepted_only",
                "planning": "current_revisions",
            },
            "counts": {
                "entities": len(snapshot["entities"]),
                "story_arcs": len(snapshot["story_arcs"]),
                "chapter_plans": len(snapshot["chapter_plans"]),
                "accepted_manuscript_chapters": len(snapshot["accepted"]),
            },
            "files": [
                {
                    "path": path,
                    "bytes": len(content),
                    "sha256": _sha256(content),
                }
                for path, content in sorted(files.items())
            ],
        }

    @staticmethod
    def _zip(files: dict[str, bytes]) -> bytes:
        buffer = io.BytesIO()
        with zipfile.ZipFile(
            buffer,
            mode="w",
            compression=zipfile.ZIP_DEFLATED,
            compresslevel=9,
        ) as archive:
            for path, content in sorted(files.items()):
                info = zipfile.ZipInfo(path, date_time=_ZIP_TIMESTAMP)
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = 0o100644 << 16
                archive.writestr(info, content, compresslevel=9)
        return buffer.getvalue()

    @staticmethod
    def _zip_epub(files: dict[str, bytes]) -> bytes:
        buffer = io.BytesIO()
        with zipfile.ZipFile(
            buffer,
            mode="w",
            compression=zipfile.ZIP_DEFLATED,
            compresslevel=9,
        ) as archive:
            mimetype = zipfile.ZipInfo(
                "mimetype",
                date_time=_ZIP_TIMESTAMP,
            )
            mimetype.compress_type = zipfile.ZIP_STORED
            mimetype.external_attr = 0o100644 << 16
            archive.writestr(mimetype, files["mimetype"])
            for path, content in sorted(files.items()):
                if path == "mimetype":
                    continue
                info = zipfile.ZipInfo(path, date_time=_ZIP_TIMESTAMP)
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = 0o100644 << 16
                archive.writestr(info, content, compresslevel=9)
        return buffer.getvalue()

    @staticmethod
    def _filename(novel_id: str) -> str:
        safe_id = _SAFE_FILENAME.sub("-", novel_id).strip(".-")
        if not safe_id:
            safe_id = "novel"
        return f"novelforge-{safe_id[:128]}.zip"

    def export(self, novel_id: str) -> NovelExportBundle:
        snapshot = self._load_snapshot(novel_id)
        token = self._snapshot_token(snapshot)
        payload_files = self._payload_files(snapshot)
        manifest_bytes = _json_bytes(self._manifest(snapshot, payload_files))

        verification = self._load_snapshot(novel_id)
        if self._snapshot_token(verification) != token:
            raise NovelExportConflictError(
                "Novel changed while the export snapshot was being built."
            )

        archive_files = {"manifest.json": manifest_bytes, **payload_files}
        return NovelExportBundle(
            content=self._zip(archive_files),
            filename=self._filename(novel_id),
            manifest_sha256=_sha256(manifest_bytes),
            file_count=len(archive_files),
            accepted_chapter_count=len(snapshot["accepted"]),
        )

    def export_edition(
        self,
        novel_id: str,
        edition_id: str,
    ) -> NovelExportBundle:
        edition = self._load_edition(novel_id, edition_id)

        archive_files, manifest_bytes = self.edition_files(edition, "zip")
        return NovelExportBundle(
            content=self._zip(archive_files),
            filename=self._edition_filename(
                novel_id,
                edition.edition_number,
            ),
            manifest_sha256=_sha256(manifest_bytes),
            file_count=len(archive_files),
            accepted_chapter_count=edition.chapter_count,
            edition_id=edition.edition_id,
            edition_number=edition.edition_number,
        )

    def export_edition_format(
        self,
        novel_id: str,
        edition_id: str,
        export_format: str,
    ) -> NovelExportBundle:
        edition = self._load_edition(novel_id, edition_id)

        normalized = export_format.casefold()
        if normalized == "docx":
            files, manifest_bytes = self.edition_files(edition, normalized)
            content = self._zip(files)
            try:
                validate_docx_package(content)
            except ExportPackageValidationError as exc:
                raise NovelExportIntegrityError(
                    "Book Edition DOCX package validation failed."
                ) from exc
            media_type = (
                "application/vnd.openxmlformats-officedocument."
                "wordprocessingml.document"
            )
            filename = self._edition_filename(
                novel_id,
                edition.edition_number,
            ).removesuffix(".zip") + ".docx"
        elif normalized == "epub":
            files, manifest_bytes = self.edition_files(edition, normalized)
            content = self._zip_epub(files)
            try:
                validate_epub_package(content)
            except ExportPackageValidationError as exc:
                raise NovelExportIntegrityError(
                    "Book Edition EPUB package validation failed."
                ) from exc
            media_type = "application/epub+zip"
            filename = self._edition_filename(
                novel_id,
                edition.edition_number,
            ).removesuffix(".zip") + ".epub"
        else:
            raise NovelExportIntegrityError(
                f"Unsupported Edition export format: {export_format}"
            )

        return NovelExportBundle(
            content=content,
            filename=filename,
            manifest_sha256=_sha256(manifest_bytes),
            file_count=len(files),
            accepted_chapter_count=edition.chapter_count,
            edition_id=edition.edition_id,
            edition_number=edition.edition_number,
            media_type=media_type,
        )
