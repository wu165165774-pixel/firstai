from __future__ import annotations

import os
import tempfile
import unittest

from pathlib import Path
from unittest.mock import patch

from tests.book_revision_multi_container_probe import (
    DrillError,
    claim_wave,
    seed,
    verify,
    wait_until_expired,
)


class BookRevisionMultiContainerProbeTests(unittest.TestCase):
    def test_probe_is_scoped_and_recovers_expired_backlog_without_new_attempt(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            database = root / "novels.db"
            environment = {
                "NOVELFORGE_BOOK_REVISION_DRILL": "true",
                "NOVELFORGE_BOOK_REVISION_DRILL_ROOT": str(root),
                "NOVELFORGE_NOVEL_DB_PATH": str(database),
            }
            with patch.dict(os.environ, environment, clear=False):
                seeded = seed(8)
                self.assertEqual(seeded["coordinator_count"], 8)
                self.assertEqual(
                    seeded["worker_index"],
                    "idx_book_revision_action_coordinators_worker",
                )

                first = claim_wave(
                    wave="first",
                    worker_id="node-first-0",
                    participants=1,
                    expected_revision=1,
                    lease_seconds=1,
                    scan_offset=0,
                )
                self.assertEqual(first["claimed"], 8)
                self.assertEqual(first["conflicts"], 0)
                verify(
                    expected_revision=2,
                    expected_attempt=1,
                    expected_status="running",
                    owner_prefix="node-first-",
                )

                premature = claim_wave(
                    wave="premature",
                    worker_id="node-premature",
                    participants=1,
                    expected_revision=2,
                    lease_seconds=1,
                    scan_offset=0,
                )
                self.assertEqual(premature["claimed"], 0)
                self.assertEqual(premature["conflicts"], 8)

                wait_until_expired(3)
                recovered = claim_wave(
                    wave="restart",
                    worker_id="node-restart-0",
                    participants=1,
                    expected_revision=2,
                    lease_seconds=1,
                    scan_offset=0,
                )
                self.assertEqual(recovered["claimed"], 8)
                self.assertEqual(recovered["conflicts"], 0)
                verified = verify(
                    expected_revision=3,
                    expected_attempt=1,
                    expected_status="running",
                    owner_prefix="node-restart-",
                )
                self.assertEqual(verified["coordinator_count"], 8)

                with self.assertRaisesRegex(DrillError, "overwrite"):
                    seed(8)

    def test_probe_rejects_database_outside_isolated_root(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir) / "allowed"
            database = Path(temp_dir) / "outside.db"
            environment = {
                "NOVELFORGE_BOOK_REVISION_DRILL": "true",
                "NOVELFORGE_BOOK_REVISION_DRILL_ROOT": str(root),
                "NOVELFORGE_NOVEL_DB_PATH": str(database),
            }
            with patch.dict(os.environ, environment, clear=False):
                with self.assertRaisesRegex(DrillError, "escaped"):
                    seed(1)
