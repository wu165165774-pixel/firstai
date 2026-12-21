"""Check actual delivery files against the reviewed book, without database access."""
from __future__ import annotations

import hashlib
import io
import json
import zipfile
import zlib
from pathlib import Path

from app.book_edition.schemas import BookEdition
from app.novel_exports.edition_blind_review import _edition_identity, EditionBlindReviewError
from app.novel_exports.package_validation import validate_docx_package, validate_epub_package
from app.novel_exports.service import FrozenEditionRenderer, NovelExportIntegrityError
from app.orchestrator.projections import accepted_projection_blockers
from app.release_engineering.service import ReleaseValidationError


def _frozen_book(archive: zipfile.ZipFile, renderer: FrozenEditionRenderer) -> BookEdition:
    payload = json.loads(archive.read("edition.json"))
    book = BookEdition.model_validate(payload)
    if book.cover is not None:
        book._cover_data = archive.read(f"assets/cover.{book.cover.file_extension}")
    # The digest version is private. Recover the writer's layout from the
    # serialized fields, then compare the complete regenerated package.
    formatting = "formatting" in json.loads(archive.read("manifest.json"))["edition"]
    for version in (range(11, 2, -1) if formatting else (None,)):
        book._payload_digest_version = version
        if renderer._edition_layout_payload(book) == payload.get("layout"):
            return book
    raise ReleaseValidationError("Edition ZIP has an unrecognized frozen layout.")


def _check_sources(book: BookEdition, identity: dict, run: dict) -> None:
    if (_edition_identity(book) != identity or book.novel_id != run.get("novel_id")
            or book.edition_number != run["edition"].get("edition_number")
            or book.snapshot_token != run["edition"].get("snapshot_token")
            or book.snapshot_token != run["book_review"].get("snapshot_token")):
        raise ReleaseValidationError("Edition exports do not match the frozen blind-review snapshot.")
    for item, chapter in zip(run["accepted_chapters"], identity["chapters"], strict=True):
        revision = item.get("accepted_revision")
        if (type(revision) is not int or revision != chapter["manuscript_revision"]
                or item.get("chapter_number") != chapter["chapter_number"]
                or item.get("manuscript_chapter_id") != chapter["manuscript_chapter_id"]
                or not item.get("workflow_run_id")
                or item.get("workflow_run_id") != chapter["source_workflow_run_id"]
                or item.get("content_sha256") != chapter["content_sha256"]
                or accepted_projection_blockers(item.get("story_state_projection_status"),
                                                item.get("fact_projection_status"))):
            raise ReleaseValidationError("Edition chapter source differs from its accepted revision or projections.")


def validate_edition_exports(paths: dict[str, Path], run: dict, identity: dict) -> BookEdition:
    """Regenerate all members. Container timestamps and compression can differ."""
    renderer = FrozenEditionRenderer()
    frozen_application_version: str | None = None
    for kind in ("zip", "docx", "epub"):
        try:
            raw = paths[kind].read_bytes()
            record = run["exports"][kind]
            if hashlib.sha256(raw).hexdigest() != record["sha256"] or len(raw) != record.get("byte_length"):
                raise ReleaseValidationError(f"Edition {kind} export size or digest differs.")
            with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                infos = archive.infolist()
                if (len(infos) != len({info.filename for info in infos})
                        or sum(info.file_size for info in infos) > 256 * 1024 * 1024):
                    raise ReleaseValidationError(f"Edition {kind} export is oversized or contains duplicate files.")
                if kind == "zip":
                    try:
                        zip_manifest = json.loads(archive.read("manifest.json"))
                    except (KeyError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                        raise ReleaseValidationError(
                            "Edition ZIP manifest is invalid."
                        ) from exc
                    if not isinstance(zip_manifest, dict):
                        raise ReleaseValidationError(
                            "Edition ZIP manifest is invalid."
                        )
                    frozen_application_version = zip_manifest.get(
                        "application_version"
                    )
                    if (not isinstance(frozen_application_version, str)
                            or not frozen_application_version.strip()):
                        raise ReleaseValidationError(
                            "Edition ZIP application version is missing."
                        )
                    book = _frozen_book(archive, renderer)
                    _check_sources(book, identity, run)
                elif kind == "docx":
                    validate_docx_package(raw)
                else:
                    validate_epub_package(raw)
                if kind == "zip":
                    expected, manifest = renderer.edition_files(
                        book,
                        kind,
                        application_version=frozen_application_version,
                    )
                else:
                    expected, manifest = renderer.edition_files(book, kind)
                if (set(archive.namelist()) != set(expected)
                        or record.get("file_count") != len(expected)
                        or record.get("accepted_chapter_count") != book.chapter_count
                        or record.get("manifest_sha256") != hashlib.sha256(manifest).hexdigest()
                        or any(archive.read(name) != data for name, data in expected.items())):
                    raise ReleaseValidationError(f"Edition {kind} export does not reproduce the frozen book.")
        except ReleaseValidationError:
            raise
        except (OSError, KeyError, ValueError, TypeError, RuntimeError, zipfile.BadZipFile,
                NovelExportIntegrityError, EditionBlindReviewError, zlib.error) as exc:
            raise ReleaseValidationError(f"Edition {kind} export is invalid.") from exc
    return book
