from __future__ import annotations

import asyncio
import os
import signal

from loguru import logger

from app.book_review.coordinator_worker import BookRevisionCoordinatorWorker
from app.schema_migrations.service import (
    SchemaMigrationError,
    SchemaMigrationService,
)


schema_migration_service = SchemaMigrationService()
schema_migration_service.assert_no_newer_versions()


def _novels_schema_is_current() -> bool:
    status = schema_migration_service.assert_runtime_compatible()
    novels = next(
        (item for item in status.authorities if item.authority == "novels"),
        None,
    )
    return novels is not None and novels.state == "current"


async def _wait_or_continue(stop_event: asyncio.Event, seconds: float) -> None:
    try:
        await asyncio.wait_for(stop_event.wait(), timeout=seconds)
    except asyncio.TimeoutError:
        return


async def _run_worker_loop() -> None:
    """Run the opt-in book-revision coordinator scheduler."""

    if not BookRevisionCoordinatorWorker._env_bool(
        os.getenv("NOVELFORGE_BOOK_REVISION_COORDINATOR_ENABLED", "false")
    ):
        logger.info(
            "Book revision coordinator worker is disabled; enable the "
            "book-revision Compose profile explicitly."
        )
        return

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()

    def request_stop() -> None:
        stop_event.set()

    for signal_name in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(signal_name, request_stop)
        except NotImplementedError:
            signal.signal(signal_name, lambda *_: request_stop())

    # Do not construct BookRevisionBranchStorage while the novels authority is
    # only upgrade_required: its compatibility bootstrap creates tables, which
    # would bypass the explicit offline migration boundary.
    while not stop_event.is_set():
        try:
            if not _novels_schema_is_current():
                logger.warning(
                    "Book revision coordinator worker paused: novels schema "
                    "is not current; run explicit migration before enabling it."
                )
                await _wait_or_continue(stop_event, 30.0)
                continue
        except SchemaMigrationError:
            logger.exception("Book revision coordinator schema check failed")
            await _wait_or_continue(stop_event, 30.0)
            continue

        worker = BookRevisionCoordinatorWorker(enabled=True)
        await worker.run_forever(stop_event)
        break


async def run_worker() -> None:
    await _run_worker_loop()


def main() -> None:
    try:
        asyncio.run(run_worker())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
