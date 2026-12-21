from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import sqlite3
import uuid

from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .schemas import (
    BookEdition,
    BookEditionChapter,
    BookEditionCover,
    BookEditionLayout,
    BookEditionPublicationMetadata,
)


class BookEditionNotFoundError(LookupError):
    pass


class BookEditionConflictError(RuntimeError):
    pass


_PUBLICATION_METADATA_KEY = "_publication_metadata"
_EDITION_PAYLOAD_DIGEST_KEY = "_edition_payload_digest_v1"
_EDITION_PAYLOAD_DIGEST_V2_KEY = "_edition_payload_digest_v2"
_EDITION_PAYLOAD_DIGEST_V3_KEY = "_edition_payload_digest_v3"
_EDITION_PAYLOAD_DIGEST_V4_KEY = "_edition_payload_digest_v4"
_EDITION_PAYLOAD_DIGEST_V5_KEY = "_edition_payload_digest_v5"
_EDITION_PAYLOAD_DIGEST_V6_KEY = "_edition_payload_digest_v6"
_EDITION_PAYLOAD_DIGEST_V7_KEY = "_edition_payload_digest_v7"
_EDITION_PAYLOAD_DIGEST_V8_KEY = "_edition_payload_digest_v8"
_EDITION_PAYLOAD_DIGEST_V9_KEY = "_edition_payload_digest_v9"
_EDITION_PAYLOAD_DIGEST_V10_KEY = "_edition_payload_digest_v10"
_EDITION_PAYLOAD_DIGEST_V11_KEY = "_edition_payload_digest_v11"
_EDITION_COVER_ASSET_KEY = "_edition_cover_asset_v1"
_EDITION_LAYOUT_KEY = "_edition_layout_v1"
_EDITION_LAYOUT_V2_KEY = "_edition_layout_v2"
_EDITION_LAYOUT_V3_KEY = "_edition_layout_v3"
_EDITION_LAYOUT_V4_KEY = "_edition_layout_v4"
_EDITION_LAYOUT_V5_KEY = "_edition_layout_v5"
_EDITION_LAYOUT_V6_KEY = "_edition_layout_v6"
_EDITION_LAYOUT_V7_KEY = "_edition_layout_v7"
_EDITION_LAYOUT_V8_KEY = "_edition_layout_v8"
_EDITION_LAYOUT_V9_KEY = "_edition_layout_v9"
_EDITION_LAYOUT_V3_FIELDS = (
    "page_size",
    "font_family",
    "margin_mm",
    "font_size_pt",
    "line_spacing",
    "paragraph_indent_em",
    "text_align",
    "chapter_page_break",
    "include_toc",
)
_EDITION_LAYOUT_V4_FIELDS = _EDITION_LAYOUT_V3_FIELDS + (
    "running_header",
    "running_footer",
    "page_numbers",
)
_EDITION_LAYOUT_V5_FIELDS = _EDITION_LAYOUT_V4_FIELDS + (
    "suppress_first_page_running_matter",
    "page_number_start",
)
_EDITION_LAYOUT_V6_FIELDS = _EDITION_LAYOUT_V5_FIELDS + (
    "widow_orphan_control",
)
_EDITION_LAYOUT_V7_FIELDS = _EDITION_LAYOUT_V6_FIELDS + (
    "chapter_start_on_right_page",
)
_EDITION_LAYOUT_V8_FIELDS = _EDITION_LAYOUT_V7_FIELDS + (
    "mirrored_running_headers",
)
_EDITION_LAYOUT_V9_FIELDS = _EDITION_LAYOUT_V8_FIELDS + (
    "binding_gutter_mm",
)
_EDITION_LAYOUT_V10_FIELDS = _EDITION_LAYOUT_V9_FIELDS + (
    "outside_page_numbers",
)
_EDITION_LAYOUT_V11_FIELDS = _EDITION_LAYOUT_V10_FIELDS + (
    "suppress_chapter_opening_headers",
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _json_dump(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def _json_load(value: str | None, default: Any) -> Any:
    if not value:
        return default
    return json.loads(value)


def book_edition_payload_digest(
    *,
    novel_id: str,
    title: str,
    snapshot_token: str,
    project_revision: int,
    story_bible_revision: int,
    novel_plan_revision: int,
    chapters: list[BookEditionChapter],
    review: dict[str, Any],
    publication: BookEditionPublicationMetadata,
) -> str:
    """Seal the complete frozen payload without changing the table schema."""
    payload = {
        "novel_id": novel_id,
        "title": title,
        "snapshot_token": snapshot_token,
        "project_revision": project_revision,
        "story_bible_revision": story_bible_revision,
        "novel_plan_revision": novel_plan_revision,
        "chapters": [item.model_dump(mode="json") for item in chapters],
        "review": review,
        "publication": publication.model_dump(mode="json"),
    }
    return hashlib.sha256(_json_dump(payload).encode("utf-8")).hexdigest()


def book_edition_payload_digest_v2(
    *,
    novel_id: str,
    title: str,
    snapshot_token: str,
    project_revision: int,
    story_bible_revision: int,
    novel_plan_revision: int,
    chapters: list[BookEditionChapter],
    review: dict[str, Any],
    publication: BookEditionPublicationMetadata,
    cover: BookEditionCover | None,
) -> str:
    payload = {
        "novel_id": novel_id,
        "title": title,
        "snapshot_token": snapshot_token,
        "project_revision": project_revision,
        "story_bible_revision": story_bible_revision,
        "novel_plan_revision": novel_plan_revision,
        "chapters": [item.model_dump(mode="json") for item in chapters],
        "review": review,
        "publication": publication.model_dump(mode="json"),
        "cover": cover.model_dump(mode="json") if cover is not None else None,
    }
    return hashlib.sha256(_json_dump(payload).encode("utf-8")).hexdigest()


def book_edition_payload_digest_v3(
    *,
    novel_id: str,
    title: str,
    snapshot_token: str,
    project_revision: int,
    story_bible_revision: int,
    novel_plan_revision: int,
    chapters: list[BookEditionChapter],
    review: dict[str, Any],
    publication: BookEditionPublicationMetadata,
    layout: BookEditionLayout,
    cover: BookEditionCover | None,
) -> str:
    """Seal an Edition payload that includes an explicit formatting profile."""
    payload = {
        "novel_id": novel_id,
        "title": title,
        "snapshot_token": snapshot_token,
        "project_revision": project_revision,
        "story_bible_revision": story_bible_revision,
        "novel_plan_revision": novel_plan_revision,
        "chapters": [item.model_dump(mode="json") for item in chapters],
        "review": review,
        "publication": publication.model_dump(mode="json"),
        "layout": book_edition_layout_v3_payload(layout),
        "cover": cover.model_dump(mode="json") if cover is not None else None,
    }
    return hashlib.sha256(_json_dump(payload).encode("utf-8")).hexdigest()


def book_edition_layout_v3_payload(
    layout: BookEditionLayout,
) -> dict[str, Any]:
    """Keep the historical v3 layout payload stable as the model grows."""
    payload = layout.model_dump(mode="json")
    return {key: payload[key] for key in _EDITION_LAYOUT_V3_FIELDS}


def book_edition_payload_digest_v4(
    *,
    novel_id: str,
    title: str,
    snapshot_token: str,
    project_revision: int,
    story_bible_revision: int,
    novel_plan_revision: int,
    chapters: list[BookEditionChapter],
    review: dict[str, Any],
    publication: BookEditionPublicationMetadata,
    layout: BookEditionLayout,
    cover: BookEditionCover | None,
) -> str:
    """Seal an Edition payload with explicit running matter controls."""
    payload = {
        "novel_id": novel_id,
        "title": title,
        "snapshot_token": snapshot_token,
        "project_revision": project_revision,
        "story_bible_revision": story_bible_revision,
        "novel_plan_revision": novel_plan_revision,
        "chapters": [item.model_dump(mode="json") for item in chapters],
        "review": review,
        "publication": publication.model_dump(mode="json"),
        "layout": book_edition_layout_v4_payload(layout),
        "cover": cover.model_dump(mode="json") if cover is not None else None,
    }
    return hashlib.sha256(_json_dump(payload).encode("utf-8")).hexdigest()


def book_edition_layout_v4_payload(
    layout: BookEditionLayout,
) -> dict[str, Any]:
    """Keep the historical v4 running-matter payload stable."""
    payload = layout.model_dump(mode="json")
    return {key: payload[key] for key in _EDITION_LAYOUT_V4_FIELDS}


def book_edition_payload_digest_v5(
    *,
    novel_id: str,
    title: str,
    snapshot_token: str,
    project_revision: int,
    story_bible_revision: int,
    novel_plan_revision: int,
    chapters: list[BookEditionChapter],
    review: dict[str, Any],
    publication: BookEditionPublicationMetadata,
    layout: BookEditionLayout,
    cover: BookEditionCover | None,
) -> str:
    """Seal an Edition payload with explicit pagination controls."""
    payload = {
        "novel_id": novel_id,
        "title": title,
        "snapshot_token": snapshot_token,
        "project_revision": project_revision,
        "story_bible_revision": story_bible_revision,
        "novel_plan_revision": novel_plan_revision,
        "chapters": [item.model_dump(mode="json") for item in chapters],
        "review": review,
        "publication": publication.model_dump(mode="json"),
        "layout": book_edition_layout_v5_payload(layout),
        "cover": cover.model_dump(mode="json") if cover is not None else None,
    }
    return hashlib.sha256(_json_dump(payload).encode("utf-8")).hexdigest()


def book_edition_layout_v5_payload(
    layout: BookEditionLayout,
) -> dict[str, Any]:
    """Keep the historical v5 pagination payload stable."""
    payload = layout.model_dump(mode="json")
    return {key: payload[key] for key in _EDITION_LAYOUT_V5_FIELDS}


def book_edition_payload_digest_v6(
    *,
    novel_id: str,
    title: str,
    snapshot_token: str,
    project_revision: int,
    story_bible_revision: int,
    novel_plan_revision: int,
    chapters: list[BookEditionChapter],
    review: dict[str, Any],
    publication: BookEditionPublicationMetadata,
    layout: BookEditionLayout,
    cover: BookEditionCover | None,
) -> str:
    """Seal an Edition payload with explicit typesetting controls."""
    payload = {
        "novel_id": novel_id,
        "title": title,
        "snapshot_token": snapshot_token,
        "project_revision": project_revision,
        "story_bible_revision": story_bible_revision,
        "novel_plan_revision": novel_plan_revision,
        "chapters": [item.model_dump(mode="json") for item in chapters],
        "review": review,
        "publication": publication.model_dump(mode="json"),
        "layout": book_edition_layout_v6_payload(layout),
        "cover": cover.model_dump(mode="json") if cover is not None else None,
    }
    return hashlib.sha256(_json_dump(payload).encode("utf-8")).hexdigest()


def book_edition_layout_v6_payload(
    layout: BookEditionLayout,
) -> dict[str, Any]:
    """Return the complete layout covered by the v6 payload seal."""
    payload = layout.model_dump(mode="json")
    return {key: payload[key] for key in _EDITION_LAYOUT_V6_FIELDS}


def book_edition_payload_digest_v7(
    *,
    novel_id: str,
    title: str,
    snapshot_token: str,
    project_revision: int,
    story_bible_revision: int,
    novel_plan_revision: int,
    chapters: list[BookEditionChapter],
    review: dict[str, Any],
    publication: BookEditionPublicationMetadata,
    layout: BookEditionLayout,
    cover: BookEditionCover | None,
) -> str:
    """Seal an Edition payload with explicit chapter parity controls."""
    payload = {
        "novel_id": novel_id,
        "title": title,
        "snapshot_token": snapshot_token,
        "project_revision": project_revision,
        "story_bible_revision": story_bible_revision,
        "novel_plan_revision": novel_plan_revision,
        "chapters": [item.model_dump(mode="json") for item in chapters],
        "review": review,
        "publication": publication.model_dump(mode="json"),
        "layout": book_edition_layout_v7_payload(layout),
        "cover": cover.model_dump(mode="json") if cover is not None else None,
    }
    return hashlib.sha256(_json_dump(payload).encode("utf-8")).hexdigest()


def book_edition_layout_v7_payload(
    layout: BookEditionLayout,
) -> dict[str, Any]:
    """Return the complete layout covered by the v7 payload seal."""
    payload = layout.model_dump(mode="json")
    return {key: payload[key] for key in _EDITION_LAYOUT_V7_FIELDS}


def book_edition_payload_digest_v8(
    *,
    novel_id: str,
    title: str,
    snapshot_token: str,
    project_revision: int,
    story_bible_revision: int,
    novel_plan_revision: int,
    chapters: list[BookEditionChapter],
    review: dict[str, Any],
    publication: BookEditionPublicationMetadata,
    layout: BookEditionLayout,
    cover: BookEditionCover | None,
) -> str:
    """Seal an Edition payload with mirrored running-header controls."""
    payload = {
        "novel_id": novel_id,
        "title": title,
        "snapshot_token": snapshot_token,
        "project_revision": project_revision,
        "story_bible_revision": story_bible_revision,
        "novel_plan_revision": novel_plan_revision,
        "chapters": [item.model_dump(mode="json") for item in chapters],
        "review": review,
        "publication": publication.model_dump(mode="json"),
        "layout": book_edition_layout_v8_payload(layout),
        "cover": cover.model_dump(mode="json") if cover is not None else None,
    }
    return hashlib.sha256(_json_dump(payload).encode("utf-8")).hexdigest()


def book_edition_layout_v8_payload(
    layout: BookEditionLayout,
) -> dict[str, Any]:
    """Return the complete layout covered by the v8 payload seal."""
    payload = layout.model_dump(mode="json")
    return {key: payload[key] for key in _EDITION_LAYOUT_V8_FIELDS}


def book_edition_payload_digest_v9(
    *,
    novel_id: str,
    title: str,
    snapshot_token: str,
    project_revision: int,
    story_bible_revision: int,
    novel_plan_revision: int,
    chapters: list[BookEditionChapter],
    review: dict[str, Any],
    publication: BookEditionPublicationMetadata,
    layout: BookEditionLayout,
    cover: BookEditionCover | None,
) -> str:
    """Seal an Edition payload with mirrored binding-margin controls."""
    payload = {
        "novel_id": novel_id,
        "title": title,
        "snapshot_token": snapshot_token,
        "project_revision": project_revision,
        "story_bible_revision": story_bible_revision,
        "novel_plan_revision": novel_plan_revision,
        "chapters": [item.model_dump(mode="json") for item in chapters],
        "review": review,
        "publication": publication.model_dump(mode="json"),
        "layout": book_edition_layout_v9_payload(layout),
        "cover": cover.model_dump(mode="json") if cover is not None else None,
    }
    return hashlib.sha256(_json_dump(payload).encode("utf-8")).hexdigest()


def book_edition_layout_v9_payload(
    layout: BookEditionLayout,
) -> dict[str, Any]:
    """Return the complete layout covered by the v9 payload seal."""
    payload = layout.model_dump(mode="json")
    return {key: payload[key] for key in _EDITION_LAYOUT_V9_FIELDS}


def book_edition_payload_digest_v10(
    *,
    novel_id: str,
    title: str,
    snapshot_token: str,
    project_revision: int,
    story_bible_revision: int,
    novel_plan_revision: int,
    chapters: list[BookEditionChapter],
    review: dict[str, Any],
    publication: BookEditionPublicationMetadata,
    layout: BookEditionLayout,
    cover: BookEditionCover | None,
) -> str:
    """Seal an Edition payload with outside page-number controls."""
    payload = {
        "novel_id": novel_id,
        "title": title,
        "snapshot_token": snapshot_token,
        "project_revision": project_revision,
        "story_bible_revision": story_bible_revision,
        "novel_plan_revision": novel_plan_revision,
        "chapters": [item.model_dump(mode="json") for item in chapters],
        "review": review,
        "publication": publication.model_dump(mode="json"),
        "layout": book_edition_layout_v10_payload(layout),
        "cover": cover.model_dump(mode="json") if cover is not None else None,
    }
    return hashlib.sha256(_json_dump(payload).encode("utf-8")).hexdigest()


def book_edition_layout_v10_payload(
    layout: BookEditionLayout,
) -> dict[str, Any]:
    """Return the complete layout covered by the v10 payload seal."""
    payload = layout.model_dump(mode="json")
    return {key: payload[key] for key in _EDITION_LAYOUT_V10_FIELDS}


def book_edition_payload_digest_v11(
    *,
    novel_id: str,
    title: str,
    snapshot_token: str,
    project_revision: int,
    story_bible_revision: int,
    novel_plan_revision: int,
    chapters: list[BookEditionChapter],
    review: dict[str, Any],
    publication: BookEditionPublicationMetadata,
    layout: BookEditionLayout,
    cover: BookEditionCover | None,
) -> str:
    """Seal an Edition payload with chapter-opening header controls."""
    payload = {
        "novel_id": novel_id,
        "title": title,
        "snapshot_token": snapshot_token,
        "project_revision": project_revision,
        "story_bible_revision": story_bible_revision,
        "novel_plan_revision": novel_plan_revision,
        "chapters": [item.model_dump(mode="json") for item in chapters],
        "review": review,
        "publication": publication.model_dump(mode="json"),
        "layout": book_edition_layout_v11_payload(layout),
        "cover": cover.model_dump(mode="json") if cover is not None else None,
    }
    return hashlib.sha256(_json_dump(payload).encode("utf-8")).hexdigest()


def book_edition_layout_v11_payload(
    layout: BookEditionLayout,
) -> dict[str, Any]:
    """Return the complete layout covered by the v11 payload seal."""
    payload = layout.model_dump(mode="json")
    return {key: payload[key] for key in _EDITION_LAYOUT_V11_FIELDS}


def validate_book_edition_cover_data(
    cover: BookEditionCover,
    data: bytes,
) -> None:
    expected_extension = {
        "image/png": "png",
        "image/jpeg": "jpg",
    }[cover.media_type]
    if cover.file_extension != expected_extension:
        raise ValueError("Book Edition cover extension does not match media type.")
    if len(data) != cover.byte_length or not data or len(data) > 5_000_000:
        raise ValueError("Book Edition cover byte length mismatch.")
    if hashlib.sha256(data).hexdigest() != cover.content_hash:
        raise ValueError("Book Edition cover content hash mismatch.")
    if cover.media_type == "image/png" and not data.startswith(
        b"\x89PNG\r\n\x1a\n"
    ):
        raise ValueError("Book Edition cover is not a valid PNG payload.")
    if cover.media_type == "image/png" and not data.endswith(
        b"IEND\xaeB`\x82"
    ):
        raise ValueError("Book Edition cover is not a complete PNG payload.")
    if cover.media_type == "image/jpeg" and not (
        data.startswith(b"\xff\xd8\xff") and data.endswith(b"\xff\xd9")
    ):
        raise ValueError("Book Edition cover is not a valid JPEG payload.")


class BookEditionStorage:
    """Append-only edition metadata in the Novel authority database."""

    def __init__(self, db_path: str | None = None) -> None:
        self.db_path = db_path or os.getenv(
            "NOVELFORGE_NOVEL_DB_PATH",
            "/app/data/novels.db",
        )
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    @contextmanager
    def _connect(self):
        conn = sqlite3.connect(self.db_path, timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 30000")
        try:
            yield conn
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS book_editions (
                    edition_id TEXT PRIMARY KEY,
                    novel_id TEXT NOT NULL,
                    edition_number INTEGER NOT NULL,
                    title TEXT NOT NULL,
                    status TEXT NOT NULL,
                    review_status TEXT NOT NULL,
                    snapshot_token TEXT NOT NULL,
                    project_revision INTEGER NOT NULL,
                    story_bible_revision INTEGER NOT NULL,
                    novel_plan_revision INTEGER NOT NULL,
                    chapters_json TEXT NOT NULL,
                    review_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY(novel_id)
                        REFERENCES novel_projects(novel_id)
                        ON DELETE CASCADE,
                    UNIQUE(novel_id, edition_number),
                    UNIQUE(novel_id, snapshot_token),
                    CHECK(status = 'frozen'),
                    CHECK(review_status = 'pass')
                );

                CREATE INDEX IF NOT EXISTS idx_book_editions_novel
                ON book_editions(novel_id, edition_number DESC);
                """
            )

    @staticmethod
    def _from_row(row: sqlite3.Row) -> BookEdition:
        chapters = [
            BookEditionChapter.model_validate(item)
            for item in _json_load(row["chapters_json"], [])
        ]
        stored_review = _json_load(row["review_json"], {})
        publication = BookEditionPublicationMetadata.model_validate(
            stored_review.pop(_PUBLICATION_METADATA_KEY, {})
        )
        layout_payload_v9 = stored_review.pop(_EDITION_LAYOUT_V9_KEY, None)
        layout_payload_v8 = stored_review.pop(_EDITION_LAYOUT_V8_KEY, None)
        layout_payload_v7 = stored_review.pop(_EDITION_LAYOUT_V7_KEY, None)
        layout_payload_v6 = stored_review.pop(_EDITION_LAYOUT_V6_KEY, None)
        layout_payload_v5 = stored_review.pop(_EDITION_LAYOUT_V5_KEY, None)
        layout_payload_v4 = stored_review.pop(_EDITION_LAYOUT_V4_KEY, None)
        layout_payload_v3 = stored_review.pop(_EDITION_LAYOUT_V3_KEY, None)
        layout_payload_v2 = stored_review.pop(_EDITION_LAYOUT_V2_KEY, None)
        layout_payload_v1 = stored_review.pop(_EDITION_LAYOUT_KEY, None)
        if sum(
            value is not None
            for value in (
                layout_payload_v1,
                layout_payload_v2,
                layout_payload_v3,
                layout_payload_v4,
                layout_payload_v5,
                layout_payload_v6,
                layout_payload_v7,
                layout_payload_v8,
                layout_payload_v9,
            )
        ) > 1:
            raise ValueError("Book Edition layout payload is ambiguous.")
        layout_payload = (
            layout_payload_v9
            if layout_payload_v9 is not None
            else layout_payload_v8
            if layout_payload_v8 is not None
            else layout_payload_v7
            if layout_payload_v7 is not None
            else layout_payload_v6
            if layout_payload_v6 is not None
            else layout_payload_v5
            if layout_payload_v5 is not None
            else layout_payload_v4
            if layout_payload_v4 is not None
            else layout_payload_v3
            if layout_payload_v3 is not None
            else layout_payload_v2
            if layout_payload_v2 is not None
            else layout_payload_v1
        )
        layout = (
            BookEditionLayout.model_validate(layout_payload)
            if layout_payload is not None
            else BookEditionLayout()
        )
        cover_asset = stored_review.pop(_EDITION_COVER_ASSET_KEY, None)
        cover: BookEditionCover | None = None
        cover_data: bytes | None = None
        if cover_asset is not None:
            if not isinstance(cover_asset, dict):
                raise ValueError("Book Edition cover asset is malformed.")
            cover = BookEditionCover.model_validate(
                cover_asset.get("descriptor")
            )
            try:
                cover_data = base64.b64decode(
                    str(cover_asset.get("data_base64") or ""),
                    validate=True,
                )
            except (TypeError, ValueError) as exc:
                raise ValueError("Book Edition cover asset is malformed.") from exc
            validate_book_edition_cover_data(cover, cover_data)
        payload_digest_v11 = stored_review.pop(
            _EDITION_PAYLOAD_DIGEST_V11_KEY, None
        )
        payload_digest_v10 = stored_review.pop(
            _EDITION_PAYLOAD_DIGEST_V10_KEY, None
        )
        payload_digest_v9 = stored_review.pop(
            _EDITION_PAYLOAD_DIGEST_V9_KEY, None
        )
        payload_digest_v8 = stored_review.pop(
            _EDITION_PAYLOAD_DIGEST_V8_KEY, None
        )
        payload_digest_v7 = stored_review.pop(
            _EDITION_PAYLOAD_DIGEST_V7_KEY, None
        )
        payload_digest_v6 = stored_review.pop(
            _EDITION_PAYLOAD_DIGEST_V6_KEY, None
        )
        payload_digest_v5 = stored_review.pop(
            _EDITION_PAYLOAD_DIGEST_V5_KEY, None
        )
        payload_digest_v4 = stored_review.pop(
            _EDITION_PAYLOAD_DIGEST_V4_KEY, None
        )
        payload_digest_v3 = stored_review.pop(
            _EDITION_PAYLOAD_DIGEST_V3_KEY, None
        )
        payload_digest_v2 = stored_review.pop(
            _EDITION_PAYLOAD_DIGEST_V2_KEY, None
        )
        payload_digest_v1 = stored_review.pop(_EDITION_PAYLOAD_DIGEST_KEY, None)
        for value in (
            payload_digest_v1,
            payload_digest_v2,
            payload_digest_v3,
            payload_digest_v4,
            payload_digest_v5,
            payload_digest_v6,
            payload_digest_v7,
            payload_digest_v8,
            payload_digest_v9,
            payload_digest_v10,
            payload_digest_v11,
        ):
            if value is not None and (
                not isinstance(value, str)
                or re.fullmatch(r"[0-9a-f]{64}", value) is None
            ):
                raise ValueError("Book Edition payload digest is malformed.")
        if sum(
            value is not None
            for value in (
                payload_digest_v1,
                payload_digest_v2,
                payload_digest_v3,
                payload_digest_v4,
                payload_digest_v5,
                payload_digest_v6,
                payload_digest_v7,
                payload_digest_v8,
                payload_digest_v9,
                payload_digest_v10,
                payload_digest_v11,
            )
        ) > 1:
            raise ValueError("Book Edition payload digest is ambiguous.")
        if (
            cover is not None
            and payload_digest_v2 is None
            and payload_digest_v3 is None
            and payload_digest_v4 is None
            and payload_digest_v5 is None
            and payload_digest_v6 is None
            and payload_digest_v7 is None
            and payload_digest_v8 is None
            and payload_digest_v9 is None
            and payload_digest_v10 is None
            and payload_digest_v11 is None
        ):
            raise ValueError(
                "Book Edition cover requires a v2, v3, v4, v5, v6, v7, "
                "v8, v9, v10, or v11 payload digest."
            )
        if cover is None and payload_digest_v2 is not None:
            raise ValueError("Book Edition v2 payload digest requires a cover asset.")
        if layout_payload_v1 is not None and payload_digest_v3 is None:
            raise ValueError("Book Edition v1 layout requires a v3 payload digest.")
        if payload_digest_v3 is not None and layout_payload_v1 is None:
            raise ValueError("Book Edition v3 payload digest requires a v1 layout.")
        if layout_payload_v2 is not None and payload_digest_v4 is None:
            raise ValueError("Book Edition v2 layout requires a v4 payload digest.")
        if payload_digest_v4 is not None and layout_payload_v2 is None:
            raise ValueError("Book Edition v4 payload digest requires a v2 layout.")
        if layout_payload_v3 is not None and payload_digest_v5 is None:
            raise ValueError("Book Edition v3 layout requires a v5 payload digest.")
        if payload_digest_v5 is not None and layout_payload_v3 is None:
            raise ValueError("Book Edition v5 payload digest requires a v3 layout.")
        if layout_payload_v4 is not None and payload_digest_v6 is None:
            raise ValueError("Book Edition v4 layout requires a v6 payload digest.")
        if payload_digest_v6 is not None and layout_payload_v4 is None:
            raise ValueError("Book Edition v6 payload digest requires a v4 layout.")
        if layout_payload_v5 is not None and payload_digest_v7 is None:
            raise ValueError("Book Edition v5 layout requires a v7 payload digest.")
        if payload_digest_v7 is not None and layout_payload_v5 is None:
            raise ValueError("Book Edition v7 payload digest requires a v5 layout.")
        if layout_payload_v6 is not None and payload_digest_v8 is None:
            raise ValueError("Book Edition v6 layout requires a v8 payload digest.")
        if payload_digest_v8 is not None and layout_payload_v6 is None:
            raise ValueError("Book Edition v8 payload digest requires a v6 layout.")
        if layout_payload_v7 is not None and payload_digest_v9 is None:
            raise ValueError("Book Edition v7 layout requires a v9 payload digest.")
        if payload_digest_v9 is not None and layout_payload_v7 is None:
            raise ValueError("Book Edition v9 payload digest requires a v7 layout.")
        if layout_payload_v8 is not None and payload_digest_v10 is None:
            raise ValueError("Book Edition v8 layout requires a v10 payload digest.")
        if payload_digest_v10 is not None and layout_payload_v8 is None:
            raise ValueError("Book Edition v10 payload digest requires a v8 layout.")
        if layout_payload_v9 is not None and payload_digest_v11 is None:
            raise ValueError("Book Edition v9 layout requires a v11 payload digest.")
        if payload_digest_v11 is not None and layout_payload_v9 is None:
            raise ValueError("Book Edition v11 payload digest requires a v9 layout.")
        payload_digest = (
            payload_digest_v11
            or payload_digest_v10
            or payload_digest_v9
            or payload_digest_v8
            or payload_digest_v7
            or payload_digest_v6
            or payload_digest_v5
            or payload_digest_v4
            or payload_digest_v3
            or payload_digest_v2
            or payload_digest_v1
        )
        edition = BookEdition(
            edition_id=str(row["edition_id"]),
            novel_id=str(row["novel_id"]),
            edition_number=int(row["edition_number"]),
            title=str(row["title"]),
            status=str(row["status"]),
            review_status=str(row["review_status"]),
            snapshot_token=str(row["snapshot_token"]),
            project_revision=int(row["project_revision"]),
            story_bible_revision=int(row["story_bible_revision"]),
            novel_plan_revision=int(row["novel_plan_revision"]),
            chapter_count=len(chapters),
            chapters=chapters,
            publication=publication,
            layout=layout,
            cover=cover,
            review=stored_review,
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
        )
        edition._payload_digest = payload_digest
        edition._payload_digest_version = (
            11
            if payload_digest_v11 is not None
            else 10
            if payload_digest_v10 is not None
            else 9
            if payload_digest_v9 is not None
            else 8
            if payload_digest_v8 is not None
            else 7
            if payload_digest_v7 is not None
            else 6
            if payload_digest_v6 is not None
            else 5
            if payload_digest_v5 is not None
            else 4
            if payload_digest_v4 is not None
            else 3
            if payload_digest_v3 is not None
            else 2
            if payload_digest_v2 is not None
            else 1
            if payload_digest_v1 is not None
            else None
        )
        edition._cover_data = cover_data
        return edition

    def get(self, novel_id: str, edition_id: str) -> BookEdition:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM book_editions "
                "WHERE novel_id = ? AND edition_id = ?",
                (novel_id, edition_id),
            ).fetchone()
        if row is None:
            raise BookEditionNotFoundError(
                f"Book Edition not found: {edition_id}"
            )
        return self._from_row(row)

    def list(
        self,
        novel_id: str,
        *,
        limit: int = 100,
        offset: int = 0,
    ) -> list[BookEdition]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM book_editions "
                "WHERE novel_id = ? "
                "ORDER BY edition_number DESC LIMIT ? OFFSET ?",
                (novel_id, limit, offset),
            ).fetchall()
        return [self._from_row(row) for row in rows]

    def create(
        self,
        *,
        novel_id: str,
        title: str,
        snapshot_token: str,
        project_revision: int,
        story_bible_revision: int,
        novel_plan_revision: int,
        expected_project_revision: int,
        chapters: list[BookEditionChapter],
        review: dict[str, Any],
        publication: BookEditionPublicationMetadata | None = None,
        layout: BookEditionLayout | None = None,
        cover: BookEditionCover | None = None,
        cover_data: bytes | None = None,
    ) -> tuple[BookEdition, bool]:
        now = _utc_now()
        publication = publication or BookEditionPublicationMetadata()
        explicit_layout = layout is not None
        layout = layout or BookEditionLayout()
        has_running_matter = (
            layout.running_header != "none"
            or layout.running_footer != "none"
            or layout.page_numbers
        )
        has_advanced_pagination = (
            layout.suppress_first_page_running_matter
            or layout.page_number_start != 1
        )
        has_typesetting_controls = layout.widow_orphan_control
        has_chapter_parity = layout.chapter_start_on_right_page
        has_mirrored_headers = layout.mirrored_running_headers
        has_binding_gutter = layout.binding_gutter_mm > 0
        has_outside_page_numbers = layout.outside_page_numbers
        has_chapter_opening_headers = (
            layout.suppress_chapter_opening_headers
        )
        if cover is None:
            if cover_data is not None:
                raise BookEditionConflictError(
                    "Book Edition cover bytes require a cover descriptor."
                )
        else:
            if cover_data is None:
                raise BookEditionConflictError(
                    "Book Edition cover descriptor requires frozen bytes."
                )
            try:
                validate_book_edition_cover_data(cover, cover_data)
            except ValueError as exc:
                raise BookEditionConflictError(str(exc)) from exc
        stored_review = dict(review)
        stored_review[_PUBLICATION_METADATA_KEY] = publication.model_dump(
            mode="json"
        )
        if cover is not None and cover_data is not None:
            stored_review[_EDITION_COVER_ASSET_KEY] = {
                "descriptor": cover.model_dump(mode="json"),
                "data_base64": base64.b64encode(cover_data).decode("ascii"),
            }
        if explicit_layout and has_chapter_opening_headers:
            stored_review[_EDITION_LAYOUT_V9_KEY] = (
                book_edition_layout_v11_payload(layout)
            )
            stored_review[_EDITION_PAYLOAD_DIGEST_V11_KEY] = (
                book_edition_payload_digest_v11(
                    novel_id=novel_id,
                    title=title,
                    snapshot_token=snapshot_token,
                    project_revision=project_revision,
                    story_bible_revision=story_bible_revision,
                    novel_plan_revision=novel_plan_revision,
                    chapters=chapters,
                    review=review,
                    publication=publication,
                    layout=layout,
                    cover=cover,
                )
            )
        elif explicit_layout and has_outside_page_numbers:
            stored_review[_EDITION_LAYOUT_V8_KEY] = (
                book_edition_layout_v10_payload(layout)
            )
            stored_review[_EDITION_PAYLOAD_DIGEST_V10_KEY] = (
                book_edition_payload_digest_v10(
                    novel_id=novel_id,
                    title=title,
                    snapshot_token=snapshot_token,
                    project_revision=project_revision,
                    story_bible_revision=story_bible_revision,
                    novel_plan_revision=novel_plan_revision,
                    chapters=chapters,
                    review=review,
                    publication=publication,
                    layout=layout,
                    cover=cover,
                )
            )
        elif explicit_layout and has_binding_gutter:
            stored_review[_EDITION_LAYOUT_V7_KEY] = (
                book_edition_layout_v9_payload(layout)
            )
            stored_review[_EDITION_PAYLOAD_DIGEST_V9_KEY] = (
                book_edition_payload_digest_v9(
                    novel_id=novel_id,
                    title=title,
                    snapshot_token=snapshot_token,
                    project_revision=project_revision,
                    story_bible_revision=story_bible_revision,
                    novel_plan_revision=novel_plan_revision,
                    chapters=chapters,
                    review=review,
                    publication=publication,
                    layout=layout,
                    cover=cover,
                )
            )
        elif explicit_layout and has_mirrored_headers:
            stored_review[_EDITION_LAYOUT_V6_KEY] = (
                book_edition_layout_v8_payload(layout)
            )
            stored_review[_EDITION_PAYLOAD_DIGEST_V8_KEY] = (
                book_edition_payload_digest_v8(
                    novel_id=novel_id,
                    title=title,
                    snapshot_token=snapshot_token,
                    project_revision=project_revision,
                    story_bible_revision=story_bible_revision,
                    novel_plan_revision=novel_plan_revision,
                    chapters=chapters,
                    review=review,
                    publication=publication,
                    layout=layout,
                    cover=cover,
                )
            )
        elif explicit_layout and has_chapter_parity:
            stored_review[_EDITION_LAYOUT_V5_KEY] = (
                book_edition_layout_v7_payload(layout)
            )
            stored_review[_EDITION_PAYLOAD_DIGEST_V7_KEY] = (
                book_edition_payload_digest_v7(
                    novel_id=novel_id,
                    title=title,
                    snapshot_token=snapshot_token,
                    project_revision=project_revision,
                    story_bible_revision=story_bible_revision,
                    novel_plan_revision=novel_plan_revision,
                    chapters=chapters,
                    review=review,
                    publication=publication,
                    layout=layout,
                    cover=cover,
                )
            )
        elif explicit_layout and has_typesetting_controls:
            stored_review[_EDITION_LAYOUT_V4_KEY] = (
                book_edition_layout_v6_payload(layout)
            )
            stored_review[_EDITION_PAYLOAD_DIGEST_V6_KEY] = (
                book_edition_payload_digest_v6(
                    novel_id=novel_id,
                    title=title,
                    snapshot_token=snapshot_token,
                    project_revision=project_revision,
                    story_bible_revision=story_bible_revision,
                    novel_plan_revision=novel_plan_revision,
                    chapters=chapters,
                    review=review,
                    publication=publication,
                    layout=layout,
                    cover=cover,
                )
            )
        elif explicit_layout and has_advanced_pagination:
            stored_review[_EDITION_LAYOUT_V3_KEY] = (
                book_edition_layout_v5_payload(layout)
            )
            stored_review[_EDITION_PAYLOAD_DIGEST_V5_KEY] = (
                book_edition_payload_digest_v5(
                    novel_id=novel_id,
                    title=title,
                    snapshot_token=snapshot_token,
                    project_revision=project_revision,
                    story_bible_revision=story_bible_revision,
                    novel_plan_revision=novel_plan_revision,
                    chapters=chapters,
                    review=review,
                    publication=publication,
                    layout=layout,
                    cover=cover,
                )
            )
        elif explicit_layout and has_running_matter:
            stored_review[_EDITION_LAYOUT_V2_KEY] = (
                book_edition_layout_v4_payload(layout)
            )
            stored_review[_EDITION_PAYLOAD_DIGEST_V4_KEY] = (
                book_edition_payload_digest_v4(
                    novel_id=novel_id,
                    title=title,
                    snapshot_token=snapshot_token,
                    project_revision=project_revision,
                    story_bible_revision=story_bible_revision,
                    novel_plan_revision=novel_plan_revision,
                    chapters=chapters,
                    review=review,
                    publication=publication,
                    layout=layout,
                    cover=cover,
                )
            )
        elif explicit_layout:
            stored_review[_EDITION_LAYOUT_KEY] = (
                book_edition_layout_v3_payload(layout)
            )
            stored_review[_EDITION_PAYLOAD_DIGEST_V3_KEY] = (
                book_edition_payload_digest_v3(
                    novel_id=novel_id,
                    title=title,
                    snapshot_token=snapshot_token,
                    project_revision=project_revision,
                    story_bible_revision=story_bible_revision,
                    novel_plan_revision=novel_plan_revision,
                    chapters=chapters,
                    review=review,
                    publication=publication,
                    layout=layout,
                    cover=cover,
                )
            )
        elif cover is not None and cover_data is not None:
            stored_review[_EDITION_PAYLOAD_DIGEST_V2_KEY] = (
                book_edition_payload_digest_v2(
                    novel_id=novel_id,
                    title=title,
                    snapshot_token=snapshot_token,
                    project_revision=project_revision,
                    story_bible_revision=story_bible_revision,
                    novel_plan_revision=novel_plan_revision,
                    chapters=chapters,
                    review=review,
                    publication=publication,
                    cover=cover,
                )
            )
        else:
            stored_review[_EDITION_PAYLOAD_DIGEST_KEY] = book_edition_payload_digest(
                novel_id=novel_id,
                title=title,
                snapshot_token=snapshot_token,
                project_revision=project_revision,
                story_bible_revision=story_bible_revision,
                novel_plan_revision=novel_plan_revision,
                chapters=chapters,
                review=review,
                publication=publication,
            )
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            project = conn.execute(
                "SELECT revision FROM novel_projects WHERE novel_id = ?",
                (novel_id,),
            ).fetchone()
            if project is None:
                conn.rollback()
                raise BookEditionNotFoundError(
                    f"Novel Project not found: {novel_id}"
                )
            if int(project["revision"]) != expected_project_revision:
                conn.rollback()
                raise BookEditionConflictError(
                    "Novel Project changed while the Edition was being frozen: "
                    f"expected={expected_project_revision}, "
                    f"current={int(project['revision'])}."
                )
            existing = conn.execute(
                "SELECT * FROM book_editions "
                "WHERE novel_id = ? AND snapshot_token = ?",
                (novel_id, snapshot_token),
            ).fetchone()
            if existing is not None:
                edition = self._from_row(existing)
                if edition.title != title:
                    conn.rollback()
                    raise BookEditionConflictError(
                        "An Edition already exists for this snapshot token "
                        "with a different title."
                    )
                if edition.publication != publication:
                    conn.rollback()
                    raise BookEditionConflictError(
                        "An Edition already exists for this snapshot token "
                        "with different publication metadata."
                    )
                if edition.cover != cover:
                    conn.rollback()
                    raise BookEditionConflictError(
                        "An Edition already exists for this snapshot token "
                        "with a different cover asset."
                    )
                if edition.layout != layout:
                    conn.rollback()
                    raise BookEditionConflictError(
                        "An Edition already exists for this snapshot token "
                        "with a different layout."
                    )
                conn.commit()
                return edition, True

            next_number = int(
                conn.execute(
                    "SELECT COALESCE(MAX(edition_number), 0) + 1 "
                    "FROM book_editions WHERE novel_id = ?",
                    (novel_id,),
                ).fetchone()[0]
            )
            edition_id = f"edition_{uuid.uuid4().hex}"
            conn.execute(
                """
                INSERT INTO book_editions (
                    edition_id, novel_id, edition_number, title, status,
                    review_status, snapshot_token, project_revision,
                    story_bible_revision, novel_plan_revision, chapters_json,
                    review_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, 'frozen', 'pass', ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    edition_id,
                    novel_id,
                    next_number,
                    title,
                    snapshot_token,
                    project_revision,
                    story_bible_revision,
                    novel_plan_revision,
                    _json_dump([item.model_dump(mode="json") for item in chapters]),
                    _json_dump(stored_review),
                    now,
                    now,
                ),
            )
            row = conn.execute(
                "SELECT * FROM book_editions WHERE edition_id = ?",
                (edition_id,),
            ).fetchone()
            conn.commit()
        assert row is not None
        return self._from_row(row), False
