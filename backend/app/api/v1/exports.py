from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, HTTPException, Response, status

from app.novel_exports.service import (
    NovelExportConflictError,
    NovelExportIntegrityError,
    NovelExportNotFoundError,
    NovelExportService,
)


router = APIRouter(prefix="/novels")
service = NovelExportService()


@router.get(
    "/{novel_id}/export",
    response_class=Response,
    responses={
        200: {
            "content": {"application/zip": {}},
            "description": "Verifiable NovelForge novel export archive.",
        },
        404: {"description": "Novel Project not found."},
        409: {"description": "Novel changed during export."},
    },
)
async def export_novel(novel_id: str) -> Response:
    try:
        bundle = service.export(novel_id)
    except NovelExportNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except NovelExportConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    except NovelExportIntegrityError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Novel export integrity validation failed.",
        ) from exc

    return Response(
        content=bundle.content,
        media_type="application/zip",
        headers={
            "Content-Disposition": (
                f'attachment; filename="{bundle.filename}"'
            ),
            "X-NovelForge-Manifest-SHA256": bundle.manifest_sha256,
            "X-NovelForge-Export-Files": str(bundle.file_count),
            "X-NovelForge-Accepted-Chapters": str(
                bundle.accepted_chapter_count
            ),
        },
    )


@router.get(
    "/{novel_id}/editions/{edition_id}/export",
    response_class=Response,
    responses={
        200: {
            "content": {"application/zip": {}},
            "description": "Verifiable frozen Book Edition archive.",
        },
        404: {"description": "Book Edition not found."},
    },
)
async def export_book_edition(novel_id: str, edition_id: str) -> Response:
    try:
        bundle = service.export_edition(novel_id, edition_id)
    except NovelExportNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except NovelExportIntegrityError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Book Edition export integrity validation failed.",
        ) from exc

    return Response(
        content=bundle.content,
        media_type="application/zip",
        headers={
            "Content-Disposition": (
                f'attachment; filename="{bundle.filename}"'
            ),
            "X-NovelForge-Manifest-SHA256": bundle.manifest_sha256,
            "X-NovelForge-Export-Files": str(bundle.file_count),
            "X-NovelForge-Accepted-Chapters": str(
                bundle.accepted_chapter_count
            ),
            "X-NovelForge-Edition-ID": bundle.edition_id or edition_id,
            "X-NovelForge-Edition-Number": str(bundle.edition_number or 0),
        },
    )


@router.get(
    "/{novel_id}/editions/{edition_id}/export/{export_format}",
    response_class=Response,
    responses={
        200: {
            "content": {
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document": {},
                "application/epub+zip": {},
            },
            "description": "Verifiable frozen Book Edition document export.",
        },
        404: {"description": "Book Edition not found."},
        422: {"description": "Unsupported Edition export format."},
        500: {"description": "Frozen Book Edition integrity validation failed."},
    },
)
async def export_book_edition_format(
    novel_id: str,
    edition_id: str,
    export_format: Literal["docx", "epub"],
) -> Response:
    try:
        bundle = service.export_edition_format(
            novel_id,
            edition_id,
            export_format,
        )
    except NovelExportNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except NovelExportIntegrityError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Book Edition export integrity validation failed.",
        ) from exc

    return Response(
        content=bundle.content,
        media_type=bundle.media_type,
        headers={
            "Content-Disposition": (
                f'attachment; filename="{bundle.filename}"'
            ),
            "X-NovelForge-Manifest-SHA256": bundle.manifest_sha256,
            "X-NovelForge-Export-Files": str(bundle.file_count),
            "X-NovelForge-Accepted-Chapters": str(
                bundle.accepted_chapter_count
            ),
            "X-NovelForge-Edition-ID": bundle.edition_id or edition_id,
            "X-NovelForge-Edition-Number": str(bundle.edition_number or 0),
        },
    )
