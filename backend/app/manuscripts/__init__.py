"""Manuscript domain exports without eager workflow/LLM initialization."""

from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING, Any


_SCHEMA_EXPORTS = {
    "ManuscriptAcceptRequest",
    "ManuscriptAcceptResult",
    "ManuscriptChapter",
    "ManuscriptChapterDetail",
    "ManuscriptImportRequest",
    "ManuscriptImportResult",
    "ManuscriptRevision",
}
_STORAGE_EXPORTS = {
    "ManuscriptConflictError",
    "ManuscriptNotFoundError",
    "ManuscriptStorage",
}
_SERVICE_EXPORTS = {"ManuscriptService"}

if TYPE_CHECKING:
    from .schemas import (
        ManuscriptAcceptRequest,
        ManuscriptAcceptResult,
        ManuscriptChapter,
        ManuscriptChapterDetail,
        ManuscriptImportRequest,
        ManuscriptImportResult,
        ManuscriptRevision,
    )
    from .service import ManuscriptService
    from .storage import (
        ManuscriptConflictError,
        ManuscriptNotFoundError,
        ManuscriptStorage,
    )


def __getattr__(name: str) -> Any:
    if name in _SCHEMA_EXPORTS:
        return getattr(import_module(".schemas", __name__), name)
    if name in _STORAGE_EXPORTS:
        return getattr(import_module(".storage", __name__), name)
    if name in _SERVICE_EXPORTS:
        return getattr(import_module(".service", __name__), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = sorted(_SCHEMA_EXPORTS | _STORAGE_EXPORTS | _SERVICE_EXPORTS)
