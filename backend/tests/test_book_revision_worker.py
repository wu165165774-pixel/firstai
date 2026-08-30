from __future__ import annotations

import asyncio
import sqlite3
import tempfile
import unittest

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from app.book_review.branch_storage import (
    BookRevisionBranchConflictError,
    BookRevisionBranchStorage,
)
from app.book_review.coordinator_worker import BookRevisionCoordinatorWorker


def _coordinator(
    coordinator_id: str,
    *,
    status: str = "ready",
    lease_expires_at: str | None = None,
    next_action: str | None = "refresh_book_review",
    revision: int = 1,
    attempt: int = 0,
    updated_at: str | None = None,
):
    updated_at = updated_at or (
        datetime(2026, 1, 1, tzinfo=timezone.utc)
        + timedelta(seconds=int(coordinator_id.rsplit("-", 1)[-1]) if coordinator_id.rsplit("-", 1)[-1].isdigit() else 0)
    ).isoformat()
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
        updated_at=updated_at,
    )


class FakeStorage:
    def __init__(self, rows, nested=None):
        self.rows = list(rows)
        self.nested = dict(nested or {})

    def list_action_coordinators_for_worker(
        self,
        *,
        limit,
        after_updated_at=None,
        after_coordinator_id=None,
    ):
        rows = self.rows
        if after_updated_at is not None:
            rows = [
                row
                for row in rows
                if row.updated_at > after_updated_at
                or (
                    row.updated_at == after_updated_at
                    and row.coordinator_id > (after_coordinator_id or "")
                )
            ]
        return rows[:limit]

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
        self, novel_id, branch_id, coordinator_id, payload, *, lease_owner=None
    ):
        self.calls.append(
            (
                coordinator_id,
                payload.expected_revision,
                payload.idempotency_key,
                lease_owner,
            )
        )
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

    def test_run_once_scans_past_storage_page_boundary(self):
        """A bounded page must not starve ready work after 500 waiting rows."""
        active_rows = [
            _coordinator(
                f"waiting-active-{index}",
                status="waiting",
                next_action=f"action-{index}",
                updated_at=(
                    datetime(2026, 1, 1, tzinfo=timezone.utc)
                    + timedelta(seconds=index)
                ).isoformat(),
            )
            for index in range(503)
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
        ready = [
            _coordinator(
                f"ready-tail-{index}",
                updated_at=(
                    datetime(2026, 1, 2, tzinfo=timezone.utc)
                    + timedelta(seconds=index)
                ).isoformat(),
            )
            for index in range(2)
        ]
        rows = active_rows + ready
        storage = FakeStorage(rows, active_nested)
        service = FakeService(storage, {item.coordinator_id: "completed" for item in ready})
        worker = BookRevisionCoordinatorWorker(
            branch_service=service,
            storage=storage,
            batch_size=2,
            enabled=True,
        )

        result = asyncio.run(worker.run_once())

        self.assertEqual(result.scanned, 505)
        self.assertEqual(result.skipped, 503)
        self.assertEqual(result.attempted, 2)
        self.assertEqual(result.completed, 2)
        self.assertEqual(
            [item[0] for item in service.calls],
            ["ready-tail-0", "ready-tail-1"],
        )

    def test_run_once_honors_max_scan_bound(self):
        """A pathological backlog cannot make one poll scan without bound."""
        active_rows = [
            _coordinator(
                f"waiting-active-{index}",
                status="waiting",
                next_action="shared-active-action",
                updated_at=(
                    datetime(2026, 1, 1, tzinfo=timezone.utc)
                    + timedelta(seconds=index)
                ).isoformat(),
            )
            for index in range(BookRevisionCoordinatorWorker._MAX_SCAN + 3)
        ]
        active_nested = {
            "shared-active-action": SimpleNamespace(
                status="processing",
                _lease_refreshed_at=(
                    datetime.now(timezone.utc) + timedelta(minutes=5)
                ).isoformat(),
            )
        }
        storage = FakeStorage(active_rows, active_nested)
        service = FakeService(storage)
        worker = BookRevisionCoordinatorWorker(
            branch_service=service,
            storage=storage,
            batch_size=10,
            enabled=True,
        )

        result = asyncio.run(worker.run_once())

        self.assertEqual(result.scanned, BookRevisionCoordinatorWorker._MAX_SCAN)
        self.assertEqual(result.skipped, BookRevisionCoordinatorWorker._MAX_SCAN)
        self.assertEqual(result.attempted, 0)
        self.assertEqual(service.calls, [])

    def test_disabled_worker_does_not_initialize_dependencies(self):
        worker = BookRevisionCoordinatorWorker(enabled=False)
        result = asyncio.run(worker.run_once())
        self.assertEqual(result.scanned, 0)
        self.assertEqual(result.attempted, 0)

    def test_worker_identity_is_auditable_and_bounded(self):
        storage = FakeStorage([_coordinator("ready-1")])
        service = FakeService(storage, {"ready-1": "completed"})
        worker = BookRevisionCoordinatorWorker(
            branch_service=service,
            storage=storage,
            batch_size=1,
            worker_id="node-a/book-revision-1",
            enabled=True,
        )

        result = asyncio.run(worker.run_once())

        self.assertEqual(result.worker_id, "node-a/book-revision-1")
        self.assertEqual(service.calls[0][3], "node-a/book-revision-1")
        self.assertIn("wnode-a/book-revision-1:", service.calls[0][2])
        with self.assertRaises(ValueError):
            BookRevisionCoordinatorWorker(worker_id="x" * 65, enabled=False)

    def test_worker_idempotency_key_stays_within_request_limit(self):
        worker = BookRevisionCoordinatorWorker(
            worker_id="node-a/" + "x" * 56,
            enabled=False,
        )
        coordinator = _coordinator("c" * 128, revision=10**30, attempt=10**30)

        key = worker._worker_idempotency_key(coordinator)

        self.assertLessEqual(len(key), 256)
        self.assertTrue(key.startswith("book-revision-coordinator-worker:digest:"))


class BookRevisionCoordinatorStorageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db_path = f"{self.temp.name}/novels.db"
        self.storage = BookRevisionBranchStorage(self.db_path)

    def tearDown(self):
        self.temp.cleanup()

    def _insert_coordinator(
        self,
        coordinator_id: str,
        *,
        status: str,
        updated_at: str,
        lease_expires_at: str | None = None,
    ):
        digest = "a" * 64
        with sqlite3.connect(self.db_path) as conn:
            # This fixture exercises the scheduler SELECT in isolation; the
            # production write path still enforces all coordinator FKs.
            conn.execute("PRAGMA foreign_keys = OFF")
            conn.execute(
                """
                INSERT INTO book_revision_action_coordinators (
                    coordinator_id, novel_id, branch_id, revision, status,
                    authorization_id, authorization_revision,
                    assessment_digest, latest_assessment_digest, plan_digest,
                    actions_json, source_digest, lease_expires_at,
                    idempotency_key, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    coordinator_id,
                    "novel-1",
                    "branch-1",
                    1,
                    status,
                    "authorization-1",
                    1,
                    digest,
                    digest,
                    digest,
                    '["refresh_book_review"]',
                    digest,
                    lease_expires_at,
                    f"idempotency-{coordinator_id}",
                    updated_at,
                    updated_at,
                ),
            )

    def test_keyset_cursor_applies_to_ready_and_waiting_rows(self):
        timestamp = datetime(2026, 1, 1, tzinfo=timezone.utc).isoformat()
        self._insert_coordinator(
            "waiting-0",
            status="waiting",
            updated_at=timestamp,
        )
        self._insert_coordinator(
            "waiting-1",
            status="waiting",
            updated_at=timestamp,
        )
        self._insert_coordinator(
            "ready-tail",
            status="ready",
            updated_at=(
                datetime(2026, 1, 1, 0, 0, 1, tzinfo=timezone.utc)
            ).isoformat(),
        )

        first_page = self.storage.list_action_coordinators_for_worker(limit=2)
        self.assertEqual(
            [item.coordinator_id for item in first_page],
            ["waiting-0", "waiting-1"],
        )
        second_page = self.storage.list_action_coordinators_for_worker(
            limit=2,
            after_updated_at=first_page[-1].updated_at,
            after_coordinator_id=first_page[-1].coordinator_id,
        )
        self.assertEqual(
            [item.coordinator_id for item in second_page],
            ["ready-tail"],
        )

    def test_two_nodes_cannot_claim_the_same_coordinator(self):
        now = datetime.now(timezone.utc).isoformat()
        self._insert_coordinator("ready-1", status="ready", updated_at=now)

        claimed, idempotent, did_claim = self.storage.claim_action_coordinator(
            "novel-1",
            "branch-1",
            "ready-1",
            expected_revision=1,
            idempotency_key="node-a-tick",
            lease_seconds=30,
            lease_owner="node-a/book-revision-1",
        )
        self.assertFalse(idempotent)
        self.assertTrue(did_claim)
        self.assertIsNotNone(claimed._lease_token)
        self.assertTrue(
            claimed._lease_token.startswith(
                "book_revision_coordinator_lease_node-a_book-revision-1_"
            )
        )

        with self.assertRaises(BookRevisionBranchConflictError):
            self.storage.claim_action_coordinator(
                "novel-1",
                "branch-1",
                "ready-1",
                expected_revision=1,
                idempotency_key="node-b-tick",
                lease_seconds=30,
                lease_owner="node-b",
            )
