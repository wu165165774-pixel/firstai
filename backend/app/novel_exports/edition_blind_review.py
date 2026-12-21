"""Create and validate blind human-review evidence for frozen Book Editions."""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import sqlite3
import tempfile
import uuid
import zipfile
from contextlib import closing
from pathlib import Path
from typing import Any, Literal, Mapping

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from app.book_edition.schemas import BookEdition
from app.book_edition.storage import BookEditionNotFoundError, BookEditionStorage


EDITION_BLIND_PACKET_VERSION = "r8_full_book_blind_packet_v1"
EDITION_HUMAN_RATING_VERSION = "r8_full_book_human_rating_v1"
R8_QUALITY_PROTOCOL_VERSION = "r8_full_book_quality_acceptance_v1"
_SAMPLE_ID = re.compile(r"^[a-f0-9]{32}$")
_ZIP_TIMESTAMP = (1980, 1, 1, 0, 0, 0)
_RATING_DIMENSIONS = (
    "opening_appeal",
    "character_credibility",
    "causality",
    "pacing",
    "prose",
    "continuity",
    "reading_willingness",
)


class EditionHumanRatingDimensions(BaseModel):
    model_config = ConfigDict(
        extra="forbid", strict=True, allow_inf_nan=False,
    )

    opening_appeal: float = Field(ge=0, le=100)
    character_credibility: float = Field(ge=0, le=100)
    causality: float = Field(ge=0, le=100)
    pacing: float = Field(ge=0, le=100)
    prose: float = Field(ge=0, le=100)
    continuity: float = Field(ge=0, le=100)
    reading_willingness: float = Field(ge=0, le=100)


class EditionBlockingFinding(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    chapter_number: int = Field(ge=1)
    excerpt: str = Field(min_length=1, max_length=2000)
    reader_reason: str = Field(min_length=1, max_length=4000)

    @model_validator(mode="after")
    def nonblank_evidence(self) -> "EditionBlockingFinding":
        # Preserve exact excerpts, including spaces at paragraph boundaries.
        if not self.excerpt.strip() or not self.reader_reason.strip():
            raise ValueError("blocking findings require nonblank excerpts and reasons")
        return self


class EditionHumanRating(BaseModel):
    model_config = ConfigDict(
        extra="forbid", strict=True, str_strip_whitespace=True,
        allow_inf_nan=False,
    )

    schema_version: Literal["r8_full_book_human_rating_v1"] = (
        EDITION_HUMAN_RATING_VERSION
    )
    protocol_version: Literal["r8_full_book_quality_acceptance_v1"] = (
        R8_QUALITY_PROTOCOL_VERSION
    )
    sample_id: str = Field(min_length=32, max_length=32)
    reviewer_id: str = Field(min_length=1, max_length=160)
    read_complete: bool
    independent_reader_attested: bool
    overall_score: float = Field(ge=0, le=100)
    dimensions: EditionHumanRatingDimensions
    blocking_findings: list[EditionBlockingFinding] = Field(
        default_factory=list, max_length=100,
    )
    notes: str = Field(default="", max_length=8000)

    @model_validator(mode="after")
    def require_complete_independent_read(self) -> "EditionHumanRating":
        if not self.read_complete:
            raise ValueError("full-book review must attest complete reading")
        if not self.independent_reader_attested:
            raise ValueError("reader must attest independence from generation and review")
        if not _SAMPLE_ID.fullmatch(self.sample_id):
            raise ValueError("sample_id must be an opaque 32-character hex id")
        return self


class EditionBlindReviewError(ValueError):
    """Raised when a frozen edition or blind-review artifact is invalid."""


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


def _canonical_json_bytes(value: Any) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def _reject_duplicate_json_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    value: dict[str, Any] = {}
    for key, item in pairs:
        if key in value:
            raise ValueError(f"duplicate JSON object key: {key}")
        value[key] = item
    return value


def _loads_json_without_duplicate_keys(payload: bytes | str) -> Any:
    return json.loads(payload, object_pairs_hook=_reject_duplicate_json_keys)


def _sha256(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _edition_identity(edition: BookEdition) -> dict[str, Any]:
    if edition.status != "frozen" or edition.review_status != "pass":
        raise EditionBlindReviewError(
            "blind review requires a frozen Edition from a passing Book Review"
        )
    chapters = sorted(edition.chapters, key=lambda chapter: chapter.chapter_number)
    if edition.chapter_count != len(chapters) or not chapters:
        raise EditionBlindReviewError(
            "frozen Edition chapter count does not match its payload"
        )
    numbers = [chapter.chapter_number for chapter in chapters]
    if numbers != list(range(1, len(chapters) + 1)):
        raise EditionBlindReviewError(
            "frozen Edition chapters must be unique and contiguous from chapter 1"
        )

    chapter_sources: list[dict[str, Any]] = []
    for chapter in chapters:
        content_hash = _sha256(chapter.content.encode("utf-8"))
        if content_hash != chapter.content_hash:
            raise EditionBlindReviewError(
                f"accepted chapter {chapter.chapter_number} content hash mismatch"
            )
        chapter_sources.append({
            "chapter_number": chapter.chapter_number,
            "title": chapter.title,
            "chapter_plan_id": chapter.chapter_plan_id,
            "chapter_plan_revision": chapter.chapter_plan_revision,
            "arc_id": chapter.arc_id,
            "arc_revision": chapter.arc_revision,
            "manuscript_chapter_id": chapter.manuscript_chapter_id,
            "manuscript_revision": chapter.manuscript_revision,
            "content_sha256": content_hash,
            "source_workflow_run_id": chapter.source_workflow_run_id,
            "source_workflow_version_id": chapter.source_workflow_version_id,
        })
    return {
        "edition_id": edition.edition_id,
        "novel_id": edition.novel_id,
        "edition_number": edition.edition_number,
        "snapshot_token": edition.snapshot_token,
        "project_revision": edition.project_revision,
        "story_bible_revision": edition.story_bible_revision,
        "novel_plan_revision": edition.novel_plan_revision,
        "chapter_count": edition.chapter_count,
        "chapters": chapter_sources,
    }


def _zip_bytes(files: dict[str, bytes]) -> bytes:
    output = io.BytesIO()
    with zipfile.ZipFile(
        output, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9,
    ) as archive:
        for name, content in sorted(files.items()):
            item = zipfile.ZipInfo(name, date_time=_ZIP_TIMESTAMP)
            item.compress_type = zipfile.ZIP_DEFLATED
            item.create_system = 3
            item.external_attr = 0o600 << 16
            archive.writestr(item, content)
    return output.getvalue()


def create_edition_blind_review_artifacts(
    edition: BookEdition,
    *,
    sample_id: str | None = None,
) -> tuple[bytes, dict[str, Any]]:
    """Return a reader-only ZIP and a separate organizer mapping."""

    sample_id = sample_id or uuid.uuid4().hex
    if not _SAMPLE_ID.fullmatch(sample_id):
        raise EditionBlindReviewError(
            "sample_id must be an opaque 32-character hex id"
        )
    identity = _edition_identity(edition)
    chapters_by_number = {
        chapter.chapter_number: chapter for chapter in edition.chapters
    }
    chapter_files: dict[str, bytes] = {}
    index_lines = ["# 全书盲读稿", "", f"盲评编号：{sample_id}", ""]
    template_dimensions = {name: None for name in _RATING_DIMENSIONS}
    for source in identity["chapters"]:
        number = source["chapter_number"]
        chapter = chapters_by_number[number]
        name = f"chapters/{number:06d}.txt"
        chapter_bytes = chapter.content.encode("utf-8")
        chapter_files[name] = chapter_bytes
        index_lines.append(f"{number}. {chapter.title}  （文件：{name}）")

    instructions = f"""# 独立全书盲读说明

盲评编号：{sample_id}

请先完整阅读本包中的全部章节，再填写 `rating_template.json`。此稿刻意不附书名、作者、模型信息、机器分数、项目主管意见、大纲、答案或其他读者评分。

只有未参与本书生成、规划批准或模型评审的读者，才能将 `independent_reader_attested` 设为 `true`；只有完整读完所有章节后，才能将 `read_complete` 设为 `true`。如果未能完成阅读，请不要提交为有效全书评分。

请独立评 0–100 分：全书总分至少 80；开篇吸引力、人物可信度、因果、节奏、文笔、连续性、阅读意愿七项各至少 70。低于阈值仍如实提交，不要为通过门槛调整分数。

若认为存在可能阻断阅读的连续性/因果问题，请列出章节、该章原文中的精确片段和读者实际遇到的冲突。组织者会对照被冻结正文核验；本工具不会自行删除、裁定或升级问题，也不会自动判定发布通过。
"""
    template = {
        "schema_version": EDITION_HUMAN_RATING_VERSION,
        "protocol_version": R8_QUALITY_PROTOCOL_VERSION,
        "sample_id": sample_id,
        "reviewer_id": "",
        "read_complete": False,
        "independent_reader_attested": False,
        "overall_score": None,
        "dimensions": template_dimensions,
        "blocking_findings": [],
        "notes": "",
    }
    packet_files: dict[str, bytes] = {
        "instructions.md": instructions.encode("utf-8"),
        "chapter_index.md": ("\n".join(index_lines) + "\n").encode("utf-8"),
        "rating_template.json": _json_bytes(template),
        **chapter_files,
    }
    packet_manifest = {
        "packet_version": EDITION_BLIND_PACKET_VERSION,
        "protocol_version": R8_QUALITY_PROTOCOL_VERSION,
        "sample_id": sample_id,
        "chapter_count": identity["chapter_count"],
        "files": {
            name: _sha256(content)
            for name, content in sorted(packet_files.items())
        },
    }
    packet_files["packet_manifest.json"] = _json_bytes(packet_manifest)
    reader_packet = _zip_bytes(packet_files)
    mapping = {
        "schema_version": 1,
        "protocol_version": R8_QUALITY_PROTOCOL_VERSION,
        "blind_sample_id": sample_id,
        "edition": identity,
        "edition_snapshot_sha256": _sha256(_canonical_json_bytes(identity)),
        "reader_packet_sha256": _sha256(reader_packet),
    }
    return reader_packet, mapping


def publish_edition_blind_review_artifacts(
    edition: BookEdition,
    output_dir: Path,
    *,
    sample_id: str | None = None,
) -> tuple[dict[str, Any], Path, Path]:
    """Create reader and organizer files once, or verify/reuse them on resume."""

    output_dir = output_dir.resolve()
    packet_path = output_dir / "reader" / "reader_packet.zip"
    mapping_path = output_dir / "organizer" / "organizer_mapping.json"
    if output_dir.exists():
        if not output_dir.is_dir() or not packet_path.is_file() or not mapping_path.is_file():
            raise EditionBlindReviewError(
                "existing blind-review output is incomplete; refusing to replace it"
            )
        try:
            existing_mapping = json.loads(mapping_path.read_text(encoding="utf-8"))
            existing_packet = packet_path.read_bytes()
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise EditionBlindReviewError(
                "existing blind-review output cannot be verified"
            ) from exc
        if not isinstance(existing_mapping, dict):
            raise EditionBlindReviewError(
                "existing organizer mapping must be a JSON object"
            )
        existing_sample_id = existing_mapping.get("blind_sample_id")
        if sample_id is not None and sample_id != existing_sample_id:
            raise EditionBlindReviewError(
                "existing blind-review output uses a different sample id"
            )
        expected_packet, expected_mapping = create_edition_blind_review_artifacts(
            edition,
            sample_id=existing_sample_id,
        )
        if existing_packet != expected_packet or existing_mapping != expected_mapping:
            raise EditionBlindReviewError(
                "existing blind-review output conflicts with the frozen Edition"
            )
        return existing_mapping, packet_path, mapping_path

    packet, mapping = create_edition_blind_review_artifacts(
        edition,
        sample_id=sample_id,
    )
    output_dir.parent.mkdir(parents=True, exist_ok=True)
    try:
        with tempfile.TemporaryDirectory(
            prefix=f".{output_dir.name}.", dir=output_dir.parent,
        ) as temporary:
            staging = Path(temporary)
            reader_dir = staging / "reader"
            organizer_dir = staging / "organizer"
            reader_dir.mkdir()
            organizer_dir.mkdir()
            staged_packet = reader_dir / "reader_packet.zip"
            staged_mapping = organizer_dir / "organizer_mapping.json"
            for path, content in (
                (staged_packet, packet),
                (staged_mapping, _json_bytes(mapping)),
            ):
                with path.open("xb") as handle:
                    handle.write(content)
                    handle.flush()
                    os.fsync(handle.fileno())
            if os.name != "nt":
                os.chmod(reader_dir, 0o755)
                os.chmod(organizer_dir, 0o700)
                os.chmod(staged_mapping, 0o600)
            if output_dir.exists():
                raise FileExistsError(
                    f"refusing to overwrite blind-review output: {output_dir}"
                )
            staging.rename(output_dir)
    except (OSError, FileExistsError) as exc:
        raise EditionBlindReviewError(
            f"could not publish blind-review artifacts: {exc}"
        ) from exc
    return mapping, packet_path, mapping_path


def publish_verified_edition_blind_review_artifacts(
    edition: BookEdition,
    output_dir: Path,
    export_artifacts: Mapping[str, Mapping[str, Any]],
) -> tuple[dict[str, Any], Path, Path]:
    """Publish blind review only after all frozen-Edition exports verify.

    The R8 runner records each exported file's path and SHA-256 in its
    checkpoint. Rechecking those records here makes the export-to-review
    boundary fail closed on missing, replaced, or tampered ZIP/DOCX/EPUB files.
    """

    expected_formats = {"zip", "docx", "epub"}
    if not isinstance(export_artifacts, Mapping) or set(export_artifacts) != expected_formats:
        raise EditionBlindReviewError(
            "blind review requires verified ZIP, DOCX, and EPUB export checkpoints"
        )

    def verify_exports() -> None:
        for export_format in sorted(expected_formats):
            record = export_artifacts.get(export_format)
            if not isinstance(record, Mapping):
                raise EditionBlindReviewError(
                    f"Edition {export_format} export checkpoint is invalid"
                )
            raw_path = record.get("path")
            expected_digest = record.get("sha256")
            if (
                not isinstance(raw_path, str)
                or not raw_path.strip()
                or not isinstance(expected_digest, str)
                or not re.fullmatch(r"[0-9a-f]{64}", expected_digest)
            ):
                raise EditionBlindReviewError(
                    f"Edition {export_format} export checkpoint lacks a valid path or SHA-256"
                )
            path = Path(raw_path)
            try:
                if not path.is_file():
                    raise EditionBlindReviewError(
                        f"Edition {export_format} export cannot be verified"
                    )
                if _sha256(path.read_bytes()) != expected_digest:
                    raise EditionBlindReviewError(
                        f"Edition {export_format} export does not match its checkpoint SHA-256"
                    )
            except OSError as exc:
                raise EditionBlindReviewError(
                    f"Edition {export_format} export cannot be verified"
                ) from exc

    verify_exports()
    mapping, packet_path, mapping_path = publish_edition_blind_review_artifacts(
        edition,
        output_dir,
    )
    verify_exports()
    try:
        on_disk_mapping = json.loads(mapping_path.read_text(encoding="utf-8"))
        packet_digest = _sha256(packet_path.read_bytes())
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise EditionBlindReviewError(
            "published blind-review artifacts cannot be verified"
        ) from exc
    if (
        on_disk_mapping != mapping
        or packet_digest != mapping.get("reader_packet_sha256")
    ):
        raise EditionBlindReviewError(
            "published blind-review artifacts do not match their verified checkpoint"
        )
    return mapping, packet_path, mapping_path


def read_frozen_edition_read_only(
    database_path: Path,
    *,
    novel_id: str,
    edition_id: str,
) -> BookEdition:
    """Load an Edition without schema initialization or any SQLite writes."""

    database_path = database_path.resolve(strict=True)
    if not database_path.is_file():
        raise EditionBlindReviewError("Edition database path is not a file")
    uri = f"{database_path.as_uri()}?mode=ro"
    try:
        with closing(sqlite3.connect(uri, uri=True)) as connection:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA query_only = ON")
            row = connection.execute(
                "SELECT * FROM book_editions WHERE novel_id = ? AND edition_id = ?",
                (novel_id, edition_id),
            ).fetchone()
    except sqlite3.Error as exc:
        raise EditionBlindReviewError(
            f"could not read frozen Edition database: {exc}"
        ) from exc
    if row is None:
        raise BookEditionNotFoundError(
            f"frozen Book Edition not found: {edition_id}"
        )
    try:
        return BookEditionStorage._from_row(row)
    except (KeyError, TypeError, ValueError) as exc:
        raise EditionBlindReviewError(
            f"frozen Book Edition payload is invalid: {exc}"
        ) from exc


def _validated_packet_files(
    packet_bytes: bytes,
    mapping: dict[str, Any],
) -> dict[str, bytes]:
    if not isinstance(mapping, dict):
        raise EditionBlindReviewError("organizer mapping must be a JSON object")
    if _sha256(packet_bytes) != mapping.get("reader_packet_sha256"):
        raise EditionBlindReviewError("reader packet SHA-256 does not match organizer mapping")
    try:
        with zipfile.ZipFile(io.BytesIO(packet_bytes), "r") as archive:
            names = archive.namelist()
            if len(names) != len(set(names)):
                raise EditionBlindReviewError("reader packet contains duplicate file names")
            files = {name: archive.read(name) for name in names}
    except (zipfile.BadZipFile, KeyError, OSError, RuntimeError, ValueError) as exc:
        raise EditionBlindReviewError("reader packet ZIP is invalid") from exc

    manifest_raw = files.pop("packet_manifest.json", None)
    if manifest_raw is None:
        raise EditionBlindReviewError("reader packet has no manifest")
    try:
        manifest = _loads_json_without_duplicate_keys(manifest_raw)
    except (UnicodeDecodeError, ValueError) as exc:
        raise EditionBlindReviewError("reader packet manifest is invalid JSON") from exc
    if not isinstance(manifest, dict):
        raise EditionBlindReviewError("reader packet manifest must be a JSON object")
    expected_files = manifest.get("files")
    if (
        not isinstance(expected_files, dict)
        or set(expected_files) != set(files)
        or any(
            not isinstance(name, str)
            or not isinstance(digest, str)
            or re.fullmatch(r"[0-9a-f]{64}", digest) is None
            for name, digest in expected_files.items()
        )
    ):
        raise EditionBlindReviewError("reader packet file list does not match its manifest")
    for name, content in files.items():
        if _sha256(content) != expected_files[name]:
            raise EditionBlindReviewError(f"reader packet file hash mismatch: {name}")
    if (
        manifest.get("packet_version") != EDITION_BLIND_PACKET_VERSION
        or manifest.get("protocol_version") != R8_QUALITY_PROTOCOL_VERSION
        or manifest.get("sample_id") != mapping.get("blind_sample_id")
        or mapping.get("protocol_version") != R8_QUALITY_PROTOCOL_VERSION
    ):
        raise EditionBlindReviewError("reader packet and organizer protocol binding mismatch")

    identity = mapping.get("edition")
    if not isinstance(identity, dict):
        raise EditionBlindReviewError("organizer mapping has no frozen Edition identity")
    try:
        identity_digest = _sha256(_canonical_json_bytes(identity))
    except (TypeError, ValueError, UnicodeError) as exc:
        raise EditionBlindReviewError("frozen Edition identity is not valid JSON") from exc
    if identity_digest != mapping.get("edition_snapshot_sha256"):
        raise EditionBlindReviewError("frozen Edition identity digest mismatch")
    chapters = identity.get("chapters")
    chapter_count = identity.get("chapter_count")
    if (
        type(chapter_count) is not int
        or chapter_count < 1
        or not isinstance(chapters, list)
        or len(chapters) != chapter_count
    ):
        raise EditionBlindReviewError("organizer chapter map is malformed")
    for expected_number, source in enumerate(chapters, start=1):
        if not isinstance(source, dict):
            raise EditionBlindReviewError("organizer chapter map is malformed")
        number = source.get("chapter_number")
        content_digest = source.get("content_sha256")
        if (
            type(number) is not int
            or number != expected_number
            or not isinstance(content_digest, str)
            or re.fullmatch(r"[0-9a-f]{64}", content_digest) is None
        ):
            raise EditionBlindReviewError("organizer chapter map is malformed")
        name = f"chapters/{number:06d}.txt"
        content = files.get(name)
        if content is None or _sha256(content) != content_digest:
            raise EditionBlindReviewError(
                f"reader packet chapter does not match frozen Edition: {number}"
            )
    manifest_chapter_count = manifest.get("chapter_count")
    if type(manifest_chapter_count) is not int or chapter_count != manifest_chapter_count:
        raise EditionBlindReviewError("reader packet chapter count does not match mapping")
    return files


def merge_edition_human_rating(
    *,
    packet_bytes: bytes,
    mapping: dict[str, Any],
    rating_payload: dict[str, Any],
) -> dict[str, Any]:
    """Validate a reader submission and bind it to immutable Edition hashes.

    The result intentionally never declares a release PASS: reviewer identity,
    independence, and any blocking finding still require organizer verification.
    """

    files = _validated_packet_files(packet_bytes, mapping)
    try:
        rating = EditionHumanRating.model_validate(rating_payload)
    except ValidationError as exc:
        raise EditionBlindReviewError(f"human rating is invalid: {exc}") from exc
    if rating.sample_id != mapping.get("blind_sample_id"):
        raise EditionBlindReviewError("human rating sample id does not match the blind packet")

    identity = mapping["edition"]
    source_chapters = {
        item["chapter_number"]: item for item in identity["chapters"]
    }
    for finding in rating.blocking_findings:
        content = files.get(f"chapters/{finding.chapter_number:06d}.txt")
        if finding.chapter_number not in source_chapters or content is None:
            raise EditionBlindReviewError(
                f"blocking finding references unknown chapter {finding.chapter_number}"
            )
        if finding.excerpt.encode("utf-8") not in content:
            raise EditionBlindReviewError(
                f"blocking finding excerpt is not present in chapter {finding.chapter_number}"
            )

    dimensions = rating.dimensions.model_dump(mode="json")
    numeric_threshold_met = (
        rating.overall_score >= 80
        and all(value >= 70 for value in dimensions.values())
    )
    normalized_rating = rating.model_dump(mode="json")
    return {
        "schema_version": 1,
        "protocol_version": R8_QUALITY_PROTOCOL_VERSION,
        "blind_sample_id": rating.sample_id,
        "edition_binding": {
            "edition_id": identity["edition_id"],
            "novel_id": identity["novel_id"],
            "edition_number": identity["edition_number"],
            "edition_snapshot_sha256": mapping["edition_snapshot_sha256"],
            "reader_packet_sha256": mapping["reader_packet_sha256"],
            "chapter_count": identity["chapter_count"],
        },
        "human_rating": normalized_rating,
        "human_rating_sha256": _sha256(_canonical_json_bytes(normalized_rating)),
        "numeric_threshold_met": numeric_threshold_met,
        "blocking_finding_count": len(rating.blocking_findings),
        "independence_status": "reader_attested_pending_organizer_verification",
        "blocking_finding_status": (
            "reported_pending_organizer_adjudication"
            if rating.blocking_findings
            else "none_reported_pending_organizer_verification"
        ),
        "human_quality_status": (
            "below_protocol_threshold"
            if not numeric_threshold_met
            else "numeric_threshold_met_pending_organizer_adjudication"
        ),
        "release_decision": "pending",
    }
