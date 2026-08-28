from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr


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


class BookEditionCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    snapshot_token: str = Field(min_length=1, max_length=128)
    title: str | None = Field(default=None, max_length=256)
    publication: BookEditionPublicationMetadata | None = None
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
