from __future__ import annotations

import asyncio
import unittest

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from app.book_review.branch_storage import BookRevisionBranchConflictError
from app.book_review.coordinator_worker import BookRevisionCoordinatorWorker


def _coordinator(
    coordinator_id: str,
    *,
    status: str = "ready",
    lease_expires_at: str | None = None,
    next_action: str | None = "refresh_book_review",
    revision: int = 1,
    attempt: int = 0,
):
    return SimpleNamespace(
        coordinator_id=coordinator_id,
        novel_id="novel-1",
        branch_id="branch-1",
        status=status,
        lease_expires_at=lease_expires_at,
        next_action=next_action,
        revision=revision,
        current_action_index=0,
        current_action_attempt=attempt,
    )


class FakeStorage:
    def __init__(self, rows, nested=None):
        self.rows = list(rows)
        self.nested = dict(nested or {})

    def list_action_coordinators_for_worker(self, *, limit):
        return self.rows[:limit]

    def get_latest_assessment_action(self, novel_id, branch_id, action):
        return self.nested.get(action)

    @staticmethod
    def _coordinator_lease_active(coordinator):
        if not coordinator.lease_expires_at:
            return False
        return datetime.fromisoformat(coordinator.lease_expires_at) > datetime.now(
            timezone.utc
        )


class FakeService:
    def __init__(self, storage, outcomes=None):
        self.storage = storage
        self.outcomes = dict(outcomes or {})
        self.calls = []

    @staticmethod
    def _assessment_action_lease_active(action):
        if action.status != "processing":
            return False
        refreshed = datetime.fromisoformat(action._lease_refreshed_at)
        return refreshed > datetime.now(timezone.utc)

    async def advance_action_coordinator(
        self, novel_id, branch_id, coordinator_id, payload
    ):
        self.calls.append((coordinator_id, payload.expected_revision, payload.idempotency_key))
        outcome = self.outcomes.get(coordinator_id, "completed")
        if isinstance(outcome, Exception):
            raise outcome
        return SimpleNamespace(status=outcome)


class BookRevisionCoordinatorWorkerTests(unittest.TestCase):
    def test_run_once_schedules_due_rows_and_skips_active_leases(self):
        expired = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
        active_nested = SimpleNamespace(
            status="processing",
            _lease_refreshed_at=(datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat(),
        )
        rows = [
            _coordinator("ready-1"),
            _coordinator("waiting-active", status="waiting"),
            _coordinator("running-expired", status="running", lease_expires_at=expired, revision=4, attempt=1),
            _coordinator(
                "waiting-expired",
                status="waiting",
                next_action="run_continuity_recheck",
            ),
        ]
        storage = FakeStorage(rows, {"refresh_book_review": active_nested})
        service = FakeService(
            storage,
            {
                "ready-1": "completed",
                "running-expired": "ready",
                "waiting-expired": "waiting",
            },
        )
        worker = BookRevisionCoordinatorWorker(
            branch_service=service,
            storage=storage,
            batch_size=10,
            enabled=True,
        )

        result = asyncio.run(worker.run_once())

        self.assertEqual(result.scanned, 4)
        self.assertEqual(result.attempted, 3)
        self.assertEqual(result.completed, 1)
        self.assertEqual(result.ready, 1)
        self.assertEqual(result.waiting, 1)
        self.assertEqual(result.skipped, 1)
        self.assertEqual(
            [item[0] for item in service.calls],
            ["ready-1", "running-expired", "waiting-expired"],
        )
        self.assertIn("r4:i0:a2", service.calls[1][2])

    def test_run_once_isolates_conflicts_and_keeps_next_coordinator_due(self):
        rows = [_coordinator("conflict"), _coordinator("success")]
        storage = FakeStorage(rows)
        service = FakeService(
            storage,
            {
                "conflict": BookRevisionBranchConflictError("authorization revoked"),
                "success": "completed",
            },
        )
        worker = BookRevisionCoordinatorWorker(
            branch_service=service,
            storage=storage,
            enabled=True,
        )

        result = asyncio.run(worker.run_once())

        self.assertEqual(result.attempted, 2)
        self.assertEqual(result.conflicts, 1)
        self.assertEqual(result.completed, 1)
        self.assertEqual(len(result.errors), 1)

    def test_run_once_scans_past_active_waiting_leases(self):
        """Active nested work must not starve ready rows later in the page."""
        active_rows = [
            _coordinator(
                f"waiting-active-{index}",
                status="waiting",
                next_action=f"action-{index}",
            )
            for index in range(32)
        ]
        active_nested = {
            row.next_action: SimpleNamespace(
                status="processing",
                _lease_refreshed_at=(
                    datetime.now(timezone.utc) + timedelta(minutes=5)
                ).isoformat(),
            )
            for row in active_rows
        }
        rows = active_rows + [
            _coordinator("ready-tail-1"),
            _coordinator("ready-tail-2"),
        ]
        storage = FakeStorage(rows, active_nested)
        service = FakeService(
            storage,
            {"ready-tail-1": "completed", "ready-tail-2": "completed"},
        )
        worker = BookRevisionCoordinatorWorker(
            branch_service=service,
            storage=storage,
            batch_size=2,
            enabled=True,
        )

        result = asyncio.run(worker.run_once())

        self.assertEqual(result.scanned, 34)
        self.assertEqual(result.attempted, 2)
        self.assertEqual(result.skipped, 32)
        self.assertEqual(result.completed, 2)
        self.assertEqual(
            [item[0] for item in service.calls],
            ["ready-tail-1", "ready-tail-2"],
        )

    def test_disabled_worker_does_not_initialize_dependencies(self):
        worker = BookRevisionCoordinatorWorker(enabled=False)
        result = asyncio.run(worker.run_once())
        self.assertEqual(result.scanned, 0)
        self.assertEqual(result.attempted, 0)
