from __future__ import annotations

import json
import os
import sqlite3
from sqlite_test_utils import sqlite_connection
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.prepare_r8_isolated_book import prepare_isolated_root


class R8IsolatedPreparationTests(unittest.TestCase):
    def test_new_root_has_current_empty_schema_and_cannot_be_reused(self) -> None:
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ):
            root = Path(directory).resolve() / "r8_fantasy_test"
            result = prepare_isolated_root(root, profile="fantasy")

            self.assertTrue(result["schema_verification"]["ready"])
            self.assertEqual(result["frozen_fixture_brief"]["target_word_count"], 80000)
            self.assertEqual(result["profile"], "fantasy")
            self.assertFalse(result["copied_accepted_content"])
            self.assertEqual(result["text_model_calls"], 0)
            with sqlite_connection(root / "novels.db") as connection:
                self.assertEqual(connection.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                for table in ("novel_projects", "story_bibles", "chapter_plans", "manuscript_revisions"):
                    self.assertEqual(connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0)
            manifest = (root / "preparation.json").read_bytes()
            with self.assertRaises(FileExistsError):
                prepare_isolated_root(root, profile="fantasy")
            self.assertEqual((root / "preparation.json").read_bytes(), manifest)
            self.assertEqual(json.loads(manifest)["profile"], "fantasy")

    def test_bad_profile_or_broad_path_fails_before_creating_files(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory).resolve()
            for name, profile in (("r8_bad", "unknown"), ("production", "fantasy")):
                root = parent / name
                with self.subTest(name=name), self.assertRaises(ValueError):
                    prepare_isolated_root(root, profile=profile)
                self.assertFalse(root.exists())


if __name__ == "__main__":
    unittest.main()
