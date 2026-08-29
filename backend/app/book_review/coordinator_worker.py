from __future__ import annotations

import asyncio
import os

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from loguru import logger

from .branch_service import BookRevisionBranchService
from .branch_storage import (
    BookRevisionBranchConflictError,
    BookRevisionBranchStorage,
)
from .schemas import (
    BookRevisionActionCoordinator,
    BookRevisionActionCoordinatorAdvanceRequest,
)


@dataclass
class BookRevisionCoordinatorWorkerResult:
    """Counters for one scheduler poll; no authority is carried in memory."""

    scanned: int = 0
    attempted: int = 0
    completed: int = 0
    ready: int = 0
    waiting: int = 0
    failed: int = 0
    skipped: int = 0
    conflicts: int = 0
    errors: list[str] = field(default_factory=list)


class BookRevisionCoordinatorWorker:
    """Schedule explicitly authorized book-revision coordinator ticks.

    The worker is deliberately a thin poller.  It never creates a
    coordinator, changes authorization, enqueues a Chapter Workflow, imports
    a Manuscript, or accepts a revision.  Every tick goes through the same
    coordinator service used by the HTTP endpoint, including source,
    authorization, optimistic revision, and durable lease gates.
    """

    # The storage query caps worker candidates at 500.  Scan the complete
    # bounded page, then stop advancing once this worker's configured action
    # budget is exhausted; otherwise active waiting leases could starve later
    # ready coordinators in the same page.
    _MAX_SCAN = 500

    def __init__(
        self,
        *,
        branch_service: BookRevisionBranchService | None = None,
        storage: BookRevisionBranchStorage | None = None,
        batch_size: int | None = None,
        poll_interval: float | None = None,
        enabled: bool | None = None,
    ) -> None:
        self._branch_service = branch_service
        self._storage = storage or (
            branch_service.storage if branch_service is not None else None
        )
        self.batch_size = min(
            max(
                int(
                    batch_size
                    if batch_size is not None
                    else os.getenv(
                        "NOVELFORGE_BOOK_REVISION_COORDINATOR_BATCH_SIZE",
                        "10",
                    )
                ),
                1,
            ),
            500,
        )
        self.poll_interval = max(
            float(
                poll_interval
                if poll_interval is not None
                else os.getenv(
                    "NOVELFORGE_BOOK_REVISION_COORDINATOR_POLL_SECONDS",
                    "5",
                )
            ),
            0.05,
        )
        self.enabled = (
            self._env_bool(
                os.getenv("NOVELFORGE_BOOK_REVISION_COORDINATOR_ENABLED", "false")
            )
            if enabled is None
            else bool(enabled)
        )

    @staticmethod
    def _env_bool(value: str) -> bool:
        return value.strip().lower() in {"1", "true", "yes", "on"}

    def _ensure_dependencies(self) -> tuple[
        BookRevisionBranchService, BookRevisionBranchStorage
    ]:
        if self._branch_service is None:
            self._branch_service = BookRevisionBranchService()
        if self._storage is None:
            self._storage = self._branch_service.storage
        return self._branch_service, self._storage

    @staticmethod
    def _worker_idempotency_key(
        coordinator: BookRevisionActionCoordinator,
    ) -> str:
        # Include the persisted revision so a recovered lease always creates
        # a distinct auditable transition while a repeated poll remains
        # idempotent for the same row state.
        return (
            "book-revision-coordinator-worker:"
            f"{coordinator.coordinator_id}:r{coordinator.revision}:"
            f"i{coordinator.current_action_index}:"
            f"a{coordinator.current_action_attempt + 1}"
        )

    @staticmethod
    def _nested_action_active(
        service: BookRevisionBranchService,
        storage: BookRevisionBranchStorage,
        coordinator: BookRevisionActionCoordinator,
    ) -> bool:
        action_name = coordinator.next_action
        if action_name is None:
            return False
        nested = storage.get_latest_assessment_action(
            coordinator.novel_id,
            coordinator.branch_id,
            action_name,
        )
        return nested is not None and service._assessment_action_lease_active(nested)

    def _eligible(
        self,
        service: BookRevisionBranchService,
        storage: BookRevisionBranchStorage,
        coordinator: BookRevisionActionCoordinator,
    ) -> bool:
        if coordinator.status == "ready":
            return True
        if coordinator.status == "running":
            return not storage._coordinator_lease_active(coordinator)
        if coordinator.status == "waiting":
            # Waiting means the nested action was already processing when the
            # previous request ended.  Only its expiry makes this row due.
            return not self._nested_action_active(service, storage, coordinator)
        return False

    async def run_once(self) -> BookRevisionCoordinatorWorkerResult:
        """Process at most one transition per due coordinator."""
        result = BookRevisionCoordinatorWorkerResult()
        if not self.enabled:
            return result
        service, storage = self._ensure_dependencies()
        coordinators = storage.list_action_coordinators_for_worker(
            limit=self._MAX_SCAN
        )
        result.scanned = len(coordinators)
        for coordinator in coordinators:
            if result.attempted >= self.batch_size:
                break
            if not self._eligible(service, storage, coordinator):
                result.skipped += 1
                continue
            result.attempted += 1
            payload = BookRevisionActionCoordinatorAdvanceRequest(
                expected_revision=coordinator.revision,
                idempotency_key=self._worker_idempotency_key(coordinator),
            )
            try:
                advanced = await service.advance_action_coordinator(
                    coordinator.novel_id,
                    coordinator.branch_id,
                    coordinator.coordinator_id,
                    payload,
                )
            except BookRevisionBranchConflictError as exc:
                # Conflicts are expected when an HTTP request wins the lease
                # or a user revokes scope.  Leave the durable state untouched.
                result.conflicts += 1
                result.errors.append(
                    f"{coordinator.coordinator_id}: {str(exc)[:500]}"
                )
                continue
            except (LookupError, ValueError) as exc:
                result.skipped += 1
                result.errors.append(
                    f"{coordinator.coordinator_id}: {str(exc)[:500]}"
                )
                continue
            except Exception as exc:  # pragma: no cover - provider/runtime dependent
                result.failed += 1
                result.errors.append(
                    f"{coordinator.coordinator_id}: {str(exc)[:500]}"
                )
                logger.exception(
                    "Book revision coordinator worker tick failed: coordinator_id={}",
                    coordinator.coordinator_id,
                )
                continue

            if advanced.status == "completed":
                result.completed += 1
            elif advanced.status in {"waiting", "running"}:
                result.waiting += 1
            elif advanced.status == "ready":
                result.ready += 1
            elif advanced.status == "failed":
                result.failed += 1
        return result

    async def run_forever(self, stop_event: asyncio.Event | None = None) -> None:
        """Poll until shutdown, keeping a disabled worker completely idle."""
        stop = stop_event or asyncio.Event()
        if not self.enabled:
            await stop.wait()
            return
        while not stop.is_set():
            started_at = datetime.now(timezone.utc)
            try:
                result = await self.run_once()
                if result.scanned:
                    logger.info(
                        "Book revision coordinator worker poll: scanned={}, "
                        "attempted={}, completed={}, ready={}, waiting={}, "
                        "failed={}, conflicts={}, skipped={}",
                        result.scanned,
                        result.attempted,
                        result.completed,
                        result.ready,
                        result.waiting,
                        result.failed,
                        result.conflicts,
                        result.skipped,
                    )
            except Exception:  # pragma: no cover - storage/runtime dependent
                logger.exception("Book revision coordinator worker poll failed")
            elapsed = (datetime.now(timezone.utc) - started_at).total_seconds()
            try:
                await asyncio.wait_for(
                    stop.wait(), timeout=max(self.poll_interval - elapsed, 0.05)
                )
            except asyncio.TimeoutError:
                continue
