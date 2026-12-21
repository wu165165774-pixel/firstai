from __future__ import annotations

import asyncio
import os
import signal

from loguru import logger

from app.fact_projection.service import FactProjectionService
from app.novels.storage import NovelProjectStorage
from app.orchestrator.service import NovelOrchestrationService
from app.orchestrator.storage import (
    NovelOrchestrationConflictError,
    NovelOrchestrationStorage,
)
from app.schema_migrations.service import (
    SchemaMigrationError,
    SchemaMigrationService,
)
from app.story_state.service import StoryStateService
from app.story_state.storage import StoryStateStorage


schema_migration_service = SchemaMigrationService()
schema_migration_service.assert_no_newer_versions()


class NovelOrchestrationWorker:
    """Resume durable orchestration transitions independently of the API."""

    def __init__(
        self,
        service: NovelOrchestrationService | None = None,
        *,
        batch_size: int = 25,
    ) -> None:
        self.service = service or NovelOrchestrationService()
        self.storage: NovelOrchestrationStorage = self.service.storage
        self.batch_size = max(1, min(int(batch_size), 1000))
        self._scan_after = ("", "")
        novel_db_path = self.service.novel_service.storage.db_path
        manuscript_storage = self.service.manuscript_service.storage
        self.fact_projection = FactProjectionService(
            manuscript_storage=manuscript_storage,
            novel_service=self.service.novel_service,
        )
        self.story_state = StoryStateService(
            storage=StoryStateStorage(novel_db_path),
            manuscript_storage=manuscript_storage,
            novel_service=self.service.novel_service,
        )

    async def run_once(self) -> int:
        processed = 0
        recovered = False
        for item in self.storage.list_runnable(limit=self.batch_size, after=self._scan_after):
            # Pending jobs and deferred projections must also yield their place.
            self._scan_after = (item.created_at, item.orchestration_id)
            try:
                if item.status == "ready" and not recovered:
                    await self.fact_projection.recover_incomplete(limit=1000)
                    self.story_state.recover_incomplete(limit=1000)
                    recovered = True
                advanced = self.service.advance(
                    item.novel_id,
                    item.orchestration_id,
                    expected_revision=item.revision,
                    user_id=item.user_id,
                )
                if advanced.revision != item.revision:
                    processed += 1
            except NovelOrchestrationConflictError as exc:
                # Another worker won the revision or accepted projections are pending.
                logger.debug("Deferred orchestration {}: {}", item.orchestration_id, exc)
                continue
            except Exception:
                logger.exception(
                    "Novel orchestration advancement failed: "
                    f"orchestration_id={item.orchestration_id}, "
                    f"revision={item.revision}"
                )
        return processed


async def _wait_or_stop(stop_event: asyncio.Event, seconds: float) -> None:
    try:
        await asyncio.wait_for(stop_event.wait(), timeout=seconds)
    except asyncio.TimeoutError:
        pass


def _schemas_current() -> bool:
    status = schema_migration_service.assert_runtime_compatible()
    # Migration status uses authority keys. workflow_runs.db belongs to "workflow".
    required = {"novels", "workflow"}
    states = {
        item.authority: item.state
        for item in status.authorities
        if item.authority in required
    }
    return required.issubset(states) and all(
        states[name] == "current" for name in required
    )


async def run_worker() -> None:
    if os.getenv("NOVELFORGE_ORCHESTRATION_WORKER_ENABLED", "false").lower() not in {
        "1",
        "true",
        "yes",
        "on",
    }:
        logger.info(
            "Novel orchestration worker is disabled; enable the "
            "orchestration Compose profile explicitly."
        )
        return

    poll_seconds = max(
        0.25,
        float(os.getenv("NOVELFORGE_ORCHESTRATION_WORKER_POLL_SECONDS", "5")),
    )
    batch_size = max(
        1,
        min(
            1000,
            int(os.getenv("NOVELFORGE_ORCHESTRATION_WORKER_BATCH_SIZE", "25")),
        ),
    )
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signal_name in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(signal_name, stop_event.set)
        except NotImplementedError:
            signal.signal(signal_name, lambda *_: stop_event.set())

    worker: NovelOrchestrationWorker | None = None
    while not stop_event.is_set():
        try:
            if not _schemas_current():
                logger.warning(
                    "Novel orchestration worker paused: novels.db and "
                    "workflow_runs.db schemas must both be current."
                )
                await _wait_or_stop(stop_event, 30.0)
                continue
            if worker is None:
                worker = NovelOrchestrationWorker(batch_size=batch_size)
            count = await worker.run_once()
            if count:
                logger.info(
                    f"Novel orchestration worker processed {count} runnable items."
                )
        except SchemaMigrationError:
            logger.exception("Novel orchestration schema check failed")
            worker = None
            await _wait_or_stop(stop_event, 30.0)
            continue
        except Exception:
            logger.exception("Novel orchestration worker iteration failed")
        await _wait_or_stop(stop_event, poll_seconds)


def main() -> None:
    try:
        asyncio.run(run_worker())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
