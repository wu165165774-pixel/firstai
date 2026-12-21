from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from app.schema_version import CURRENT_SCHEMA_VERSION
from app.release_engineering.service import ReleaseEngineeringService
from app.version import APP_VERSION


class RoadmapReleaseCandidateCompatibilityTests(unittest.TestCase):
    def test_new_release_migrates_from_and_can_roll_back_to_v1(self) -> None:
        with tempfile.TemporaryDirectory(prefix="release-compatibility-") as root:
            repository = Path(root)
            self._write_repository_fixture(repository)
            service = ReleaseEngineeringService(repository)

            self.assertEqual(service.versions()["backend"], APP_VERSION)
            contract = service.readiness_contract(APP_VERSION)
            self.assertEqual(contract["baseline_version"], "1.0.0")

            upgrade = service.assess_compatibility(
                operation="upgrade", other_version="1.0.0", schema_version=1,
            )
            rollback = service.assess_compatibility(
                operation="rollback", other_version="1.0.0", schema_version=1,
            )
            migrated_rollback = service.assess_compatibility(
                operation="rollback",
                other_version="1.0.0",
                schema_version=CURRENT_SCHEMA_VERSION + 1,
            )

            self.assertEqual(upgrade["decision"], "migrate")
            self.assertEqual(rollback["decision"], "direct")
            self.assertEqual(migrated_rollback["decision"], "restore_backup")

    @staticmethod
    def _write_repository_fixture(repository: Path) -> None:
        backend_app = repository / "backend" / "app"
        frontend = repository / "frontend"
        backend_app.mkdir(parents=True)
        frontend.mkdir(parents=True)

        (backend_app / "version.py").write_text(
            f'APP_VERSION = "{APP_VERSION}"\n', encoding="utf-8"
        )
        (repository / "backend" / "pyproject.toml").write_text(
            "[project]\n"
            'name = "novelforge-backend"\n'
            f'version = "{APP_VERSION}"\n',
            encoding="utf-8",
        )
        package = {"name": "novelforge-frontend", "version": APP_VERSION}
        (frontend / "package.json").write_text(
            json.dumps(package), encoding="utf-8"
        )
        (frontend / "package-lock.json").write_text(
            json.dumps(
                {
                    **package,
                    "lockfileVersion": 3,
                    "packages": {"": package},
                }
            ),
            encoding="utf-8",
        )

        readiness = {
            "format": "novelforge-release-readiness",
            "format_version": 1,
            "release_version": APP_VERSION,
            "baseline_version": "1.0.0",
            "required_acceptance": [
                {"sprint": "10e", "capability": "product_journey"}
            ],
            "journey_sprint": "10e",
            "required_journey_checks": ["project_created"],
            "hosted_release_required": True,
        }
        (repository / "release-readiness.json").write_text(
            json.dumps(readiness), encoding="utf-8"
        )

        compatibility = {
            "format": "novelforge-release-compatibility",
            "format_version": 1,
            "release_version": APP_VERSION,
            "schema": {
                "minimum_runtime_version": 0,
                "current_version": CURRENT_SCHEMA_VERSION,
                "maximum_runtime_version": CURRENT_SCHEMA_VERSION,
            },
            "upgrade": [
                {
                    "from_version": "1.0.0",
                    "from_schema_version": 1,
                    "decision": "migrate",
                    "backup_required": True,
                }
            ],
            "rollback": [
                {
                    "to_version": "1.0.0",
                    "maximum_schema_version": 1,
                    "compatible_decision": "direct",
                    "newer_schema_decision": "restore_backup",
                    "backup_required": True,
                }
            ],
            "unknown_path_decision": "blocked",
        }
        (repository / "release-compatibility.json").write_text(
            json.dumps(compatibility), encoding="utf-8"
        )


if __name__ == "__main__":
    unittest.main()
