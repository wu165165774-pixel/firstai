"""Consistency domain exports without eagerly bootstrapping LLM providers."""

from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING, Any


_SCHEMA_EXPORTS = {
    "ConsistencyAnalyzeRequest",
    "ConsistencyAnalyzeResult",
    "ConsistencyCheckRequest",
    "ConsistencyConflict",
    "ConsistencyConstraint",
    "ConsistencyConstraintRequest",
    "ConsistencyFactCandidate",
}
_SERVICE_EXPORTS = {"ConsistencyEngine", "consistency_engine"}

if TYPE_CHECKING:
    from .schemas import (
        ConsistencyAnalyzeRequest,
        ConsistencyAnalyzeResult,
        ConsistencyCheckRequest,
        ConsistencyConflict,
        ConsistencyConstraint,
        ConsistencyConstraintRequest,
        ConsistencyFactCandidate,
    )
    from .service import ConsistencyEngine, consistency_engine


def __getattr__(name: str) -> Any:
    if name in _SCHEMA_EXPORTS:
        return getattr(import_module(".schemas", __name__), name)
    if name in _SERVICE_EXPORTS:
        return getattr(import_module(".service", __name__), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = sorted(_SCHEMA_EXPORTS | _SERVICE_EXPORTS)
