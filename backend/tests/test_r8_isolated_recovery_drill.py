import tempfile
import unittest
from argparse import Namespace
from pathlib import Path

from app.release_engineering.drill_source import drill_source
from scripts.r8_isolated_recovery_drill import drill_paths


class RecoveryDrillPathTests(unittest.TestCase):
    def test_general_isolated_source_and_immutable_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp).resolve()
            root = data / "r8_drill_new" / "source"
            root.mkdir(parents=True)
            legacy = root / "legacy"
            legacy.mkdir()
            db = root / "blueprint_runs.db"
            db.touch()
            args = dict(root=root, data_parent=data, output=root / "new", blueprint_db=db, legacy_backup=legacy)
            self.assertEqual(drill_paths(Namespace(**args)), (root, root / "new", db, legacy))
            for field, value in (("root", data), ("output", data / "outside"), ("output", legacy / "sub"),
                                 ("output", db), ("blueprint_db", data / "production.db"),
                                 ("legacy_backup", data), ("output", root / ".." / "outside")):
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    drill_paths(Namespace(**{**args, field: value}))
            self.assertFalse((root / "new").exists())

    def test_detached_source_fingerprint_changes_with_code(self):
        with tempfile.TemporaryDirectory() as tmp:
            backend = Path(tmp).resolve() / "mount"
            (backend / "app").mkdir(parents=True)
            module = backend / "app" / "main.py"
            module.write_bytes(b"x = 1\r\n")
            before = drill_source(backend)
            self.assertTrue(before["rehearsal_only"])
            self.assertIsNone(before["source_commit"])
            module.write_bytes(b"x = 1\n")
            self.assertEqual(drill_source(backend), before)
            module.write_bytes(b"x = 2\n")
            self.assertNotEqual(drill_source(backend), before)

    def test_delivery_matches_image_and_preserves_full_checkout_binding(self):
        with tempfile.TemporaryDirectory() as tmp:
            backend = Path(tmp).resolve() / "mount"
            (backend / "scripts").mkdir(parents=True)
            tool = backend / "scripts/r8_autobook.py"
            tool.write_text("pass\n")
            image = drill_source(backend)
            (backend / "scripts/local_diagnostic.py").write_text("pass\n")
            (backend / "scripts/recheck_benchmark_review.py").write_text("pass\n")
            checkout = drill_source(backend)
            self.assertNotEqual(image["backend_source_sha256"], checkout["backend_source_sha256"])
            self.assertEqual(image["release_backend_sha256"], checkout["release_backend_sha256"])
            for name in ("requirements.lock", "Dockerfile", ".dockerignore", "scripts/r8_autobook.py"):
                with self.subTest(name=name):
                    (backend / name).write_text("changed\n")
                    updated = drill_source(backend)
                    for key in ("backend_source_sha256", "release_backend_sha256"):
                        self.assertNotEqual(updated[key], checkout[key])
                    checkout = updated
