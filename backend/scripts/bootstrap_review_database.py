"""Bootstrap every SQLite authority used by the clean49 review stack.

The clean49 evidence databases intentionally predate the current runtime
schema ledger and contain only the authorities needed by the candidate run.
The API startup contract still expects all tables to exist, so this script
invokes each storage initializer before Uvicorn imports ``app.main``. It is
guarded to the clean49 filename and must never be used against production
``novels.db``.
"""

from __future__ import annotations

import os
from pathlib import Path


def _required(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"{name} is required for the isolated review stack")
    return value


def main() -> None:
    if os.environ.get("NOVELFORGE_REVIEW_BOOTSTRAP") != "clean49":
        raise RuntimeError("Review bootstrap requires NOVELFORGE_REVIEW_BOOTSTRAP=clean49")

    novel_db = Path(_required("NOVELFORGE_NOVEL_DB_PATH"))
    if "clean49" not in novel_db.name.lower():
        raise RuntimeError("Refusing to bootstrap a non-clean49 novel database")

    # Import lazily so the guard above runs before any storage can resolve a
    # default path and accidentally initialize the production database.
    from app.book_edition.storage import BookEditionStorage
    from app.book_review.branch_storage import BookRevisionBranchStorage
    from app.book_review.finding_storage import BookReviewFindingStorage
    from app.blueprints.storage import BlueprintRunStorage
    from app.knowledge.storage import SQLiteExternalKnowledgeStorage
    from app.manuscripts.storage import ManuscriptStorage
    from app.memory.storage.sqlite import SQLiteMemoryStorage
    from app.novels.storage import NovelProjectStorage
    from app.orchestrator.storage import NovelOrchestrationStorage
    from app.story_state.storage import StoryStateStorage
    from app.temporal_graph.storage import TemporalGraphStorage
    from app.workflows.async_queue import WorkflowAsyncQueue

    # All constructors are idempotent CREATE TABLE/INDEX operations. The
    # existing clean49 rows are not rewritten or copied into the production
    # database.
    NovelProjectStorage(str(novel_db))
    ManuscriptStorage(str(novel_db))
    StoryStateStorage(str(novel_db))
    BookEditionStorage(str(novel_db))
    BookReviewFindingStorage(str(novel_db))
    BookRevisionBranchStorage(str(novel_db))

    BlueprintRunStorage(_required("NOVELFORGE_BLUEPRINT_DB_PATH"))
    WorkflowAsyncQueue(_required("NOVELFORGE_WORKFLOW_DB_PATH"))
    NovelOrchestrationStorage(_required("NOVELFORGE_WORKFLOW_DB_PATH"))
    SQLiteMemoryStorage(_required("MEMORY_DB_PATH"))
    SQLiteExternalKnowledgeStorage(_required("EXTERNAL_KNOWLEDGE_DB_PATH"))
    TemporalGraphStorage(_required("NOVELFORGE_TEMPORAL_GRAPH_DB_PATH"))


if __name__ == "__main__":
    main()
