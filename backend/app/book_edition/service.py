from __future__ import annotations

import base64
import binascii
import hashlib

from app.book_review.schemas import BookReview
from app.book_review.service import BookReviewService
from app.manuscripts.service import ManuscriptService
from app.manuscripts.storage import ManuscriptStorage
from app.novels.service import NovelProjectService
from app.novels.storage import NovelProjectNotFoundError

from .schemas import (
    BookEdition,
    BookEditionChapter,
    BookEditionCover,
    BookEditionCoverInput,
    BookEditionCreateRequest,
    BookEditionPublicationMetadata,
)
from .storage import (
    BookEditionConflictError,
    BookEditionNotFoundError,
    BookEditionStorage,
    validate_book_edition_cover_data,
)


class BookEditionReviewRequiredError(BookEditionConflictError):
    def __init__(self, review: BookReview) -> None:
        self.review = review
        super().__init__(
            "Book Edition can only be frozen from a passing Book Review: "
            f"status={review.status}"
        )


class BookEditionService:
    def __init__(
        self,
        novel_service: NovelProjectService | None = None,
        manuscript_service: ManuscriptService | None = None,
        review_service: BookReviewService | None = None,
        storage: BookEditionStorage | None = None,
    ) -> None:
        self.novel_service = novel_service or NovelProjectService()
        if manuscript_service is None:
            manuscript_service = ManuscriptService(
                ManuscriptStorage(self.novel_service.storage.db_path)
            )
        self.manuscript_service = manuscript_service
        self.review_service = review_service or BookReviewService(
            novel_service=self.novel_service,
            manuscript_service=manuscript_service,
        )
        self.storage = storage or BookEditionStorage(
            self.novel_service.storage.db_path
        )

    def list(self, novel_id: str, *, limit: int = 100, offset: int = 0) -> list[BookEdition]:
        self.novel_service.get_project(novel_id)
        return self.storage.list(novel_id, limit=limit, offset=offset)

    def get(self, novel_id: str, edition_id: str) -> BookEdition:
        self.novel_service.get_project(novel_id)
        return self.storage.get(novel_id, edition_id)

    def create(
        self,
        novel_id: str,
        payload: BookEditionCreateRequest,
    ) -> tuple[BookEdition, bool]:
        review = self.review_service.review(
            novel_id,
            expected_project_revision=payload.expected_project_revision,
        )
        if payload.snapshot_token != review.snapshot_token:
            raise BookEditionConflictError(
                "Book Review snapshot token is stale; refresh the review before freezing."
            )
        if review.status != "pass":
            raise BookEditionReviewRequiredError(review)

        chapters: list[BookEditionChapter] = []
        for chapter in review.chapters:
            if not chapter.accepted or chapter.accepted_revision is None:
                raise BookEditionConflictError(
                    "Book Review passed without a complete accepted chapter set."
                )
            detail = self.manuscript_service.get_chapter(
                novel_id,
                chapter.manuscript_chapter_id or "",
            )
            accepted = detail.accepted
            if accepted is None or accepted.revision != chapter.accepted_revision:
                raise BookEditionConflictError(
                    "Accepted Manuscript changed while the Edition was being frozen."
                )
            chapters.append(BookEditionChapter(
                chapter_number=chapter.chapter_number,
                title=chapter.title,
                chapter_plan_id=chapter.chapter_plan_id,
                chapter_plan_revision=chapter.chapter_plan_revision,
                arc_id=chapter.arc_id,
                arc_revision=self._arc_revision(review, chapter.arc_id),
                manuscript_chapter_id=accepted.manuscript_chapter_id,
                manuscript_revision=accepted.revision,
                content=accepted.content,
                content_hash=accepted.content_hash,
                source_workflow_run_id=accepted.source_workflow_run_id,
                source_workflow_version_id=accepted.source_workflow_version_id,
            ))

        project = self.novel_service.get_project(novel_id)
        title = (payload.title or project.title).strip() or project.title
        publication = payload.publication or BookEditionPublicationMetadata()
        cover, cover_data = self._freeze_cover(payload.cover)
        return self.storage.create(
            novel_id=novel_id,
            title=title,
            snapshot_token=review.snapshot_token,
            project_revision=review.project_revision,
            story_bible_revision=review.story_bible_revision,
            novel_plan_revision=review.novel_plan_revision,
            expected_project_revision=review.project_revision,
            chapters=chapters,
            review=review.model_dump(mode="json"),
            publication=publication,
            layout=payload.layout,
            cover=cover,
            cover_data=cover_data,
        )

    @staticmethod
    def _freeze_cover(
        value: BookEditionCoverInput | None,
    ) -> tuple[BookEditionCover | None, bytes | None]:
        if value is None:
            return None, None
        try:
            data = base64.b64decode(value.data_base64, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise BookEditionConflictError(
                "Book Edition cover must contain valid base64 data."
            ) from exc
        extension = "png" if value.media_type == "image/png" else "jpg"
        cover = BookEditionCover(
            media_type=value.media_type,
            file_extension=extension,
            byte_length=len(data),
            content_hash=hashlib.sha256(data).hexdigest(),
            alt_text=value.alt_text,
        )
        try:
            validate_book_edition_cover_data(cover, data)
        except ValueError as exc:
            raise BookEditionConflictError(str(exc)) from exc
        return cover, data

    @staticmethod
    def _arc_revision(review: BookReview, arc_id: str) -> int:
        for arc in review.arcs:
            if arc.arc_id == arc_id:
                return arc.arc_revision
        raise BookEditionConflictError(
            f"Book Review has no Story Arc revision for {arc_id}."
        )
