from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, model_validator


class BookEditionChapter(BaseModel):
    model_config = ConfigDict(extra="forbid")

    chapter_number: int = Field(ge=1)
    title: str
    chapter_plan_id: str = Field(min_length=1, max_length=128)
    chapter_plan_revision: int = Field(ge=1)
    arc_id: str = Field(min_length=1, max_length=128)
    arc_revision: int = Field(ge=1)
    manuscript_chapter_id: str = Field(min_length=1, max_length=128)
    manuscript_revision: int = Field(ge=1)
    content: str = Field(min_length=1, max_length=1_000_000)
    content_hash: str = Field(min_length=64, max_length=64)
    source_workflow_run_id: str = Field(min_length=1, max_length=128)
    source_workflow_version_id: str = Field(min_length=1, max_length=128)


class BookEditionPublicationMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid")

    author: str | None = Field(default=None, max_length=256)
    subtitle: str | None = Field(default=None, max_length=256)
    description: str | None = Field(default=None, max_length=4000)
    publisher: str | None = Field(default=None, max_length=256)
    language: str = Field(default="zh-CN", min_length=2, max_length=16)
    copyright_notice: str | None = Field(default=None, max_length=1000)


class BookEditionCoverInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    media_type: Literal["image/png", "image/jpeg"]
    data_base64: str = Field(min_length=1, max_length=7_000_000)
    alt_text: str = Field(default="", max_length=512)


class BookEditionCover(BaseModel):
    model_config = ConfigDict(extra="forbid")

    media_type: Literal["image/png", "image/jpeg"]
    file_extension: Literal["png", "jpg"]
    byte_length: int = Field(ge=1, le=5_000_000)
    content_hash: str = Field(min_length=64, max_length=64)
    alt_text: str = Field(default="", max_length=512)


class BookEditionLayout(BaseModel):
    """Deterministic document formatting frozen with an Edition."""

    model_config = ConfigDict(extra="forbid")

    page_size: Literal["a4", "a5", "letter"] = "a4"
    font_family: Literal[
        "serif",
        "sans-serif",
        "Noto Serif CJK SC",
        "Noto Sans CJK SC",
    ] = "serif"
    margin_mm: int = Field(default=20, ge=8, le=40)
    font_size_pt: int = Field(default=11, ge=9, le=18)
    line_spacing: float = Field(default=1.5, ge=1.0, le=2.5)
    paragraph_indent_em: float = Field(default=0.0, ge=0.0, le=4.0)
    text_align: Literal["left", "justify"] = "left"
    chapter_page_break: bool = False
    include_toc: bool = False
    running_header: Literal["none", "book_title"] = "none"
    running_footer: Literal["none", "book_title"] = "none"
    page_numbers: bool = False
    suppress_first_page_running_matter: bool = False
    page_number_start: int = Field(default=1, ge=1, le=9999)
    widow_orphan_control: bool = False
    chapter_start_on_right_page: bool = False
    mirrored_running_headers: bool = False
    binding_gutter_mm: int = Field(default=0, ge=0, le=20)
    outside_page_numbers: bool = False
    suppress_chapter_opening_headers: bool = False

    @model_validator(mode="after")
    def validate_mirrored_running_headers(self) -> "BookEditionLayout":
        if (
            self.mirrored_running_headers
            and not self.chapter_start_on_right_page
        ):
            raise ValueError(
                "mirrored_running_headers requires "
                "chapter_start_on_right_page."
            )
        if self.outside_page_numbers and not self.page_numbers:
            raise ValueError(
                "outside_page_numbers requires page_numbers."
            )
        if (
            self.suppress_chapter_opening_headers
            and not self.chapter_start_on_right_page
        ):
            raise ValueError(
                "suppress_chapter_opening_headers requires "
                "chapter_start_on_right_page."
            )
        if (
            self.suppress_chapter_opening_headers
            and self.running_header == "none"
            and not self.mirrored_running_headers
        ):
            raise ValueError(
                "suppress_chapter_opening_headers requires a running header."
            )
        return self


class BookEditionCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    snapshot_token: str = Field(min_length=1, max_length=128)
    title: str | None = Field(default=None, max_length=256)
    publication: BookEditionPublicationMetadata | None = None
    layout: BookEditionLayout | None = None
    cover: BookEditionCoverInput | None = None
    expected_project_revision: int | None = Field(default=None, ge=1)


class BookEdition(BaseModel):
    model_config = ConfigDict(extra="forbid")

    edition_id: str
    novel_id: str
    edition_number: int = Field(ge=1)
    title: str
    publication: BookEditionPublicationMetadata = Field(
        default_factory=BookEditionPublicationMetadata,
    )
    layout: BookEditionLayout = Field(default_factory=BookEditionLayout)
    cover: BookEditionCover | None = None
    status: Literal["frozen"]
    review_status: Literal["pass"]
    snapshot_token: str = Field(min_length=1, max_length=128)
    project_revision: int = Field(ge=1)
    story_bible_revision: int = Field(ge=1)
    novel_plan_revision: int = Field(ge=1)
    chapter_count: int = Field(ge=1)
    chapters: list[BookEditionChapter] = Field(min_length=1)
    review: dict[str, Any] = Field(default_factory=dict)
    created_at: str
    updated_at: str
    _payload_digest: str | None = PrivateAttr(default=None)
    _payload_digest_version: int | None = PrivateAttr(default=None)
    _cover_data: bytes | None = PrivateAttr(default=None)


class BookEditionListResponse(BaseModel):
    code: int = 0
    message: str = "success"
    data: list[BookEdition] = Field(default_factory=list)


class BookEditionResponse(BaseModel):
    code: int = 0
    message: str = "success"
    data: BookEdition


class BookEditionCreateResponse(BaseModel):
    code: int = 0
    message: str = "success"
    data: BookEdition
    deduplicated: bool = False
