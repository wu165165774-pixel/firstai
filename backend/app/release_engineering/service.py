from __future__ import annotations

import hashlib
import io
import json
import math
import os
import re
import subprocess
import tempfile
import tomllib
import zipfile

from pathlib import Path, PurePosixPath
from typing import Any

from app.schema_version import CURRENT_SCHEMA_VERSION


RELEASE_FORMAT = "novelforge-source-release"
RELEASE_FORMAT_VERSION = 1
_VERSION = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z.-]+)?$")
_BACKEND_VERSION = re.compile(
    r'^APP_VERSION\s*=\s*"([^"]+)"\s*$',
    re.MULTILINE,
)
_ABSOLUTE_WINDOWS = re.compile(r"(?im)^\s*context:\s*[A-Za-z]:[\\/]")
_LOCKED_REQUIREMENT = re.compile(
    r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([A-Za-z0-9][A-Za-z0-9.!+_-]*)$"
)
_DIRECT_REQUIREMENT = re.compile(
    r"^([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^]]+\])?"
)
_IMAGE_DIGEST = re.compile(r"^[^\s@]+@sha256:[0-9a-f]{64}$")
_SCRIPT_PATH_REFERENCE = re.compile(
    r"(?:(backend/)?scripts/)([A-Za-z0-9_.-]+\.(?:py|ps1))"
)
_ACTION_PIN = re.compile(
    r"^\s*-?\s*uses:\s*([^@\s]+)@([0-9a-f]{40})(?:\s+#.*)?$"
)
_ZIP_TIMESTAMP = (1980, 1, 1, 0, 0, 0)

# Only test source and shared fixtures used by the distributed drills belong
# in the ZIP. Databases, local notebooks and test output stay on the host.
_DRILL_INPUTS = {
    "scripts/sprint10e_v1_release_drill.ps1": (
        "docker-compose.yml", "docker-compose.worker.yml",
        "docker-compose.test-isolated.yml", "backend/Dockerfile.test",
        "backend/requirements-test.lock", "backend/pytest.ini",
        "backend/scripts/recheck_benchmark_review.py",
        "backend/tests/__init__.py", "backend/tests/roadmap_autobook_fixture.py",
        "backend/tests/sqlite_test_utils.py",
        "backend/tests/test_release_engineering.py", "backend/tests/test_dependency_lock.py",
        "backend/tests/test_schema_migrations.py", "backend/tests/test_plugin_catalog.py",
        "backend/tests/test_plugin_runtime.py", "frontend/tests/api.test.js",
    ),
    "scripts/sprint11h_book_revision_multicontainer_drill.ps1": (
        "docker-compose.book-revision-drill.yml", "backend/tests/__init__.py",
        "backend/tests/book_revision_multi_container_probe.py",
    ),
}

_PUBLISHED_OPERATIONS = (
    "docs/operations/RELEASE.md",
    "docs/operations/R8_QUALITY_ACCEPTANCE.md",
    "docs/operations/R8_ISOLATED_BOOK_RUN.md",
    "docs/operations/EDITION_STATE_RECOVERY.md",
    "docs/operations/EDITION_BOOK_REVISION.md",
)

# These entry points are imported by the public runners and operations guides.
# Keep historical single-book repairs and local experiments out of distributions.
_BACKEND_TOOLS = frozenset({
    "audit_blueprint_plan_deepseek.py",
    "audit_edition_continuity_deepseek.py",
    "bootstrap_review_database.py",
    "prepare_r8_isolated_book.py",
    "r8_autobook.py",
    "r8_author_design.py",
    "r8_autobook_status.py",
    "r8_blueprint_evidence.py",
    "r8_book_revision.py",
    "r8_chapter_plan_repair.py",
    "r8_chapter_replay.py",
    "r8_edition_human_review.py",
    "r8_edition_plan_preview.py",
    "r8_edition_resume.py",
    "r8_edition_state_recovery.py",
    "r8_fixed_brief_policy.py",
    "r8_isolated_recovery_drill.py",
    "r8_plan_revision_branch.py",
    "r8_requirement_review.py",
    "r8_revised_edition.py",
    "run_blueprint_creative_proposal.py",
    "run_blueprint_critic_advisory.py",
    "run_brief_history_migration_drill.py",
    "run_restored_brief_runtime_drill.py",
    "verify_auth_runtime.py",
})

# Needed by offline benchmark regression, never installed in production.
_TEST_ONLY_TOOLS = frozenset({"recheck_benchmark_review.py"})


class ReleaseValidationError(RuntimeError):
    pass


def _json_bytes(value: Any) -> bytes:
    return (
        json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True)
        + "\n"
    ).encode("utf-8")


def _sha256(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _line_ending_stable_sha256(value: bytes) -> str:
    """Hash UTF-8 text independent of BOM and Git line-ending conversion."""
    if value.startswith(b"\xef\xbb\xbf"):
        value = value[3:]
    return _sha256(value.replace(b"\r\n", b"\n").replace(b"\r", b"\n"))


class ReleaseEngineeringService:
    def __init__(self, repo_root: str | Path) -> None:
        self.repo_root = Path(repo_root).resolve()

    def _read_json(self, relative: str) -> dict[str, Any]:
        path = self.repo_root / relative
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ReleaseValidationError(
                f"Invalid release metadata file: {relative}"
            ) from exc
        if not isinstance(value, dict):
            raise ReleaseValidationError(
                f"Release metadata must be an object: {relative}"
            )
        return value

    def promote_10e_acceptance(self, source: str | Path) -> dict[str, Any]:
        """Register a verified clean-checkout isolated 10E run without editing it."""
        data_path = self.repo_root / "data"
        isolated_path = data_path / "isolated_acceptance_runs"
        if data_path.is_symlink() or isolated_path.is_symlink():
            raise ReleaseValidationError(
                "10E acceptance paths must not use directory symlinks."
            )
        try:
            isolated_root = isolated_path.resolve(strict=True)
            isolated_root.relative_to(self.repo_root)
        except (OSError, ValueError) as exc:
            raise ReleaseValidationError(
                "10E evidence directory must remain under the repository data directory."
            ) from exc
        try:
            source_path = Path(source)
            if not source_path.is_absolute():
                source_path = self.repo_root / source_path
            source_path = source_path.resolve(strict=True)
            source_path.relative_to(isolated_root)
        except (OSError, ValueError) as exc:
            raise ReleaseValidationError(
                "10E evidence must be an existing file under data/isolated_acceptance_runs."
            ) from exc
        if not source_path.is_file():
            raise ReleaseValidationError("10E evidence must be a regular file.")

        try:
            output_parent = (self.repo_root / "data").resolve(strict=True)
            output_parent.relative_to(self.repo_root)
        except (OSError, ValueError) as exc:
            raise ReleaseValidationError(
                "10E acceptance output directory must remain under the repository."
            ) from exc
        output_path = output_parent / "sprint10e_acceptance.json"

        root = self._git_root()
        if root is None or root != self.repo_root:
            raise ReleaseValidationError(
                "10E acceptance registration requires the repository Git root."
            )

        def git_output(*arguments: str) -> str:
            result = subprocess.run(
                ["git", "-C", str(self.repo_root), *arguments],
                check=False,
                capture_output=True,
                text=True,
            )
            if result.returncode != 0:
                raise ReleaseValidationError(
                    "Could not verify the current 10E source checkout."
                )
            return result.stdout.strip()

        status = git_output("status", "--porcelain=v1", "--untracked-files=all")
        if status:
            raise ReleaseValidationError(
                "10E acceptance can only be registered from a clean source checkout."
            )
        source_commit = git_output("rev-parse", "HEAD").lower()
        if re.fullmatch(r"[0-9a-f]{40}", source_commit) is None:
            raise ReleaseValidationError("Current Git source commit is invalid.")

        try:
            raw_evidence = source_path.read_bytes()
            evidence = json.loads(
                raw_evidence.decode("utf-8-sig"),
                object_pairs_hook=self._unique_json_object,
                parse_constant=self._reject_json_constant,
            )
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
            raise ReleaseValidationError("10E evidence JSON is invalid.") from exc
        if not isinstance(evidence, dict):
            raise ReleaseValidationError("10E evidence must be a JSON object.")

        contract = self.readiness_contract()
        if contract["journey_sprint"] != "10E":
            raise ReleaseValidationError(
                "Current release readiness does not require the 10E journey."
            )
        release_version = contract["release_version"]
        if set(self.versions().values()) != {release_version}:
            raise ReleaseValidationError(
                "Application, package, lock, and 10E readiness versions must match."
            )
        historical_acceptance: bytes | None = None
        if output_path.exists() or output_path.is_symlink():
            if output_path.is_symlink() or not output_path.is_file():
                raise ReleaseValidationError(
                    "Existing 10E acceptance path is not a regular tracked file."
                )
            try:
                historical_acceptance = output_path.read_bytes()
                tracked = subprocess.run(
                    [
                        "git",
                        "-C",
                        str(self.repo_root),
                        "show",
                        "HEAD:data/sprint10e_acceptance.json",
                    ],
                    check=False,
                    capture_output=True,
                )
                old_value = json.loads(
                    historical_acceptance.decode("utf-8-sig"),
                    object_pairs_hook=self._unique_json_object,
                    parse_constant=self._reject_json_constant,
                )
            except (
                OSError,
                UnicodeDecodeError,
                json.JSONDecodeError,
                ValueError,
            ) as exc:
                raise ReleaseValidationError(
                    "Existing 10E acceptance record is invalid."
                ) from exc
            if (
                tracked.returncode != 0
                or _line_ending_stable_sha256(tracked.stdout)
                != _line_ending_stable_sha256(historical_acceptance)
                or not isinstance(old_value, dict)
                or old_value.get("sprint") != "10E"
                or old_value.get("result") != "PASS"
                or not isinstance(old_value.get("version"), str)
                or self._version_core(old_value["version"])
                is None
                or self._version_core(contract["release_version"]) is None
                or self._version_core(old_value["version"])
                >= self._version_core(contract["release_version"])
            ):
                raise ReleaseValidationError(
                    "Only an unchanged, tracked PASS record from an older 10E version may be replaced."
                )
        if (
            evidence.get("sprint") != "10E"
            or evidence.get("version") != contract["release_version"]
            or evidence.get("result") != "PASS"
            or evidence.get("rehearsal_only") is not False
            or evidence.get("source_worktree_clean") is not True
            or evidence.get("source_commit") != source_commit
        ):
            raise ReleaseValidationError(
                "10E evidence must be a passing, non-rehearsal run from this clean source commit."
            )

        script_path = self.repo_root / "scripts/sprint10e_v1_release_drill.ps1"
        try:
            current_script_hash = _line_ending_stable_sha256(script_path.read_bytes())
        except OSError as exc:
            raise ReleaseValidationError("10E drill script is missing.") from exc
        if evidence.get("drill_script_sha256") != current_script_hash:
            raise ReleaseValidationError(
                "10E evidence drill script does not match the current source."
            )

        journey = evidence.get("product_journey")
        if not isinstance(journey, dict) or journey.get("result") != "OK":
            raise ReleaseValidationError("10E product journey result is invalid.")
        checks = journey.get("checks")
        if not isinstance(checks, dict) or any(
            checks.get(key) is not True
            for key in contract["required_journey_checks"]
        ):
            raise ReleaseValidationError("10E product journey checks are incomplete.")

        planning = journey.get("planning")
        manuscript = journey.get("manuscript")
        workflow = journey.get("workflow")
        projection = journey.get("fact_projection")
        export = journey.get("export")
        schema_migration = journey.get("schema_migration")
        if (
            not isinstance(planning, dict)
            or planning.get("targets") != 3
            or isinstance(planning.get("generations"), bool)
            or not isinstance(planning.get("generations"), int)
            or planning["generations"] < 3
            or planning.get("candidate_only") is not True
            or planning.get("explicitly_accepted") is not True
            or not isinstance(manuscript, dict)
            or manuscript.get("explicitly_accepted") is not True
            or not isinstance(workflow, dict)
            or workflow.get("execution_status") != "succeeded"
            or workflow.get("workflow_status") != "completed"
            or workflow.get("quality_gate_passed") is not True
            or workflow.get("review_approved") is not True
            or workflow.get("terminal_action_verified") is not True
            or workflow.get("unresolved_issue_ids") != []
            or not isinstance(workflow.get("quality_scores"), dict)
            or not isinstance(projection, dict)
            or projection.get("status") != "completed"
            or projection.get("failed") != 0
            or isinstance(projection.get("total"), bool)
            or not isinstance(projection.get("total"), int)
            or projection.get("completed") != projection.get("total")
            or projection.get("total", 0) < 1
            or not isinstance(export, dict)
            or export.get("deterministic") is not True
            or not isinstance(schema_migration, dict)
            or schema_migration.get("result") != "verified"
            or schema_migration.get("target_version") != CURRENT_SCHEMA_VERSION
            or not isinstance(schema_migration.get("backup_id"), str)
            or not schema_migration["backup_id"]
        ):
            raise ReleaseValidationError(
                "10E planning, quality, acceptance, projection, or export evidence is incomplete."
            )
        scores = workflow["quality_scores"]
        score_values = [
            scores.get(key)
            for key in (
                "overall",
                "continuity",
                "character_consistency",
                "world_consistency",
                "plot_logic",
                "prose_quality",
                "pacing",
            )
        ]
        final_characters = workflow.get("final_non_whitespace_characters")
        length_policy = planning.get("chapter_length_policy")
        if (
            any(
                isinstance(score, bool)
                or not isinstance(score, (int, float))
                or not math.isfinite(score)
                for score in score_values
            )
            or score_values[0] < 80
            or any(score < 70 for score in score_values[1:])
            or not isinstance(length_policy, dict)
            or not isinstance(final_characters, int)
            or isinstance(final_characters, bool)
            or not isinstance(
                length_policy.get("minimum_non_whitespace_characters"), int
            )
            or isinstance(
                length_policy.get("minimum_non_whitespace_characters"), bool
            )
            or not isinstance(
                length_policy.get("absolute_maximum_non_whitespace_characters"),
                int,
            )
            or isinstance(
                length_policy.get("absolute_maximum_non_whitespace_characters"),
                bool,
            )
            or length_policy["minimum_non_whitespace_characters"] < 1
            or length_policy["absolute_maximum_non_whitespace_characters"]
            < length_policy["minimum_non_whitespace_characters"]
            or final_characters
            < length_policy["minimum_non_whitespace_characters"]
            or final_characters
            > length_policy["absolute_maximum_non_whitespace_characters"]
        ):
            raise ReleaseValidationError(
                "10E chapter quality scores or length evidence do not meet the required gate."
            )
        runtime = journey.get("runtime")
        if not isinstance(runtime, dict) or (
            runtime.get("text_provider") != "deepseek"
            or runtime.get("worker_text_model") != runtime.get("text_model")
            or not isinstance(runtime.get("text_model"), str)
            or not runtime["text_model"]
            or runtime.get("worker_running") is not True
            or runtime.get("restart_durable") is not True
            or runtime.get("user_scope_isolated") is not True
            or runtime.get("backend_status") != 200
            or runtime.get("frontend_status") != 200
            or runtime.get("ollama_status") != 200
        ):
            raise ReleaseValidationError(
                "10E text generation must use the configured DeepSeek model."
            )

        production = evidence.get("production_data")
        if (
            not isinstance(production, dict)
            or production.get("modified") is not False
            or evidence.get("production_data_modified") is not False
            or not isinstance(production.get("novels_db_sha256_before"), str)
            or re.fullmatch(
                r"[0-9a-f]{64}", production["novels_db_sha256_before"]
            )
            is None
            or production.get("novels_db_sha256_after")
            != production.get("novels_db_sha256_before")
            or evidence.get("secrets_recorded") is not False
            or evidence.get("provider_endpoints_recorded") is not False
            or evidence.get("business_content_recorded") is not False
        ):
            raise ReleaseValidationError(
                "10E production-data or sensitive-data evidence is invalid."
            )

        automation = evidence.get("automation")
        if (
            not isinstance(automation, dict)
            or automation.get("hosted_ci_executed") is not False
            or automation.get("hosted_release_executed") is not False
            or automation.get("local_equivalent_gates_passed") is not True
        ):
            raise ReleaseValidationError("10E automation evidence is invalid.")

        temporary_path: str | None = None
        try:
            if historical_acceptance is None:
                with output_path.open("xb") as handle:
                    written = handle.write(raw_evidence)
                    handle.flush()
                    os.fsync(handle.fileno())
                    if written != len(raw_evidence):
                        raise OSError("Incomplete 10E acceptance evidence write")
            else:
                descriptor, temporary_path = tempfile.mkstemp(
                    prefix=".sprint10e-acceptance-",
                    suffix=".tmp",
                    dir=output_parent,
                )
                with os.fdopen(descriptor, "wb") as handle:
                    written = handle.write(raw_evidence)
                    handle.flush()
                    os.fsync(handle.fileno())
                    if written != len(raw_evidence):
                        raise OSError("Incomplete 10E acceptance evidence write")
                if output_path.read_bytes() != historical_acceptance:
                    raise ReleaseValidationError(
                        "Historical 10E acceptance changed during registration."
                    )
                os.replace(temporary_path, output_path)
                temporary_path = None
        except FileExistsError as exc:
            raise ReleaseValidationError(
                "10E acceptance evidence already exists; refusing to overwrite it."
            ) from exc
        except OSError as exc:
            raise ReleaseValidationError(
                "10E acceptance evidence could not be registered."
            ) from exc
        finally:
            if temporary_path is not None:
                try:
                    os.unlink(temporary_path)
                except OSError:
                    pass
        if output_path.read_bytes() != raw_evidence:
            raise ReleaseValidationError(
                "10E acceptance evidence changed while being registered."
            )
        return {
            "result": "registered",
            "path": "data/sprint10e_acceptance.json",
            "sha256": _sha256(raw_evidence),
            "version": contract["release_version"],
            "source_commit": source_commit,
        }

    @staticmethod
    def _unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        value: dict[str, Any] = {}
        for key, item in pairs:
            if key in value:
                raise ValueError(f"Duplicate JSON key: {key}")
            value[key] = item
        return value

    @staticmethod
    def _reject_json_constant(value: str) -> None:
        raise ValueError(f"Invalid JSON constant: {value}")

    @staticmethod
    def _version_core(version: str) -> tuple[int, int, int] | None:
        if _VERSION.fullmatch(version) is None:
            return None
        try:
            core = version.split("-", 1)[0]
            parts = tuple(int(part) for part in core.split("."))
        except ValueError:
            return None
        return parts if len(parts) == 3 else None

    @staticmethod
    def _canonical_package_name(value: str) -> str:
        return re.sub(r"[-_.]+", "-", value).lower()

    def dependency_contract(self) -> dict[str, Any]:
        lock_path = self.repo_root / "backend/requirements.lock"
        try:
            lock_bytes = lock_path.read_bytes()
            lock_text = lock_bytes.decode("utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise ReleaseValidationError(
                "Backend dependency lock is missing or invalid."
            ) from exc

        locked: dict[str, str] = {}
        lock_order: list[str] = []
        for raw in lock_text.splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            match = _LOCKED_REQUIREMENT.fullmatch(line)
            if match is None:
                raise ReleaseValidationError(
                    "Backend dependency lock must use exact name==version pins."
                )
            name = self._canonical_package_name(match.group(1))
            if name in locked:
                raise ReleaseValidationError(
                    "Backend dependency lock contains duplicate packages."
                )
            locked[name] = match.group(2)
            lock_order.append(name)
        if not locked or lock_order != sorted(lock_order):
            raise ReleaseValidationError(
                "Backend dependency lock must be non-empty and sorted."
            )

        try:
            metadata = tomllib.loads(
                (self.repo_root / "backend/pyproject.toml").read_text(
                    encoding="utf-8"
                )
            )
        except (OSError, tomllib.TOMLDecodeError) as exc:
            raise ReleaseValidationError(
                "Backend package metadata is invalid."
            ) from exc
        direct_names: list[str] = []
        for requirement in metadata.get("project", {}).get("dependencies", []):
            declaration = str(requirement).strip()
            match = _DIRECT_REQUIREMENT.match(declaration)
            if match is None:
                raise ReleaseValidationError(
                    "Backend direct dependency declaration is invalid."
                )
            name = self._canonical_package_name(match.group(1))
            direct_names.append(name)
            exact = re.search(r"==\s*([A-Za-z0-9][A-Za-z0-9.!+_-]*)", declaration)
            if exact is not None and locked.get(name) != exact.group(1):
                raise ReleaseValidationError(
                    "Backend dependency lock violates an exact direct pin."
                )
        missing = sorted(set(direct_names) - set(locked))
        if missing:
            raise ReleaseValidationError(
                "Backend dependency lock is missing direct packages: "
                + ", ".join(missing)
            )

        try:
            requirements_alias = (
                self.repo_root / "backend/requirements.txt"
            ).read_text(encoding="utf-8")
        except OSError as exc:
            raise ReleaseValidationError(
                "Backend requirements compatibility entry point is missing."
            ) from exc
        alias_lines = [
            item.strip()
            for item in requirements_alias.splitlines()
            if item.strip() and not item.lstrip().startswith("#")
        ]
        if alias_lines != ["-r requirements.lock"]:
            raise ReleaseValidationError(
                "Backend requirements.txt must delegate only to requirements.lock."
            )

        frontend_lock_path = self.repo_root / "frontend/package-lock.json"
        frontend_lock = self._read_json("frontend/package-lock.json")
        if frontend_lock.get("lockfileVersion") != 3:
            raise ReleaseValidationError(
                "Frontend package lock format must be version 3."
            )
        frontend_packages = frontend_lock.get("packages")
        if not isinstance(frontend_packages, dict):
            raise ReleaseValidationError("Frontend package lock is invalid.")
        registry_packages = 0
        for name, value in frontend_packages.items():
            if not name:
                continue
            if not isinstance(value, dict):
                raise ReleaseValidationError("Frontend package lock is invalid.")
            if value.get("link"):
                continue
            registry_packages += 1
            if not all(value.get(key) for key in ("version", "resolved", "integrity")):
                raise ReleaseValidationError(
                    "Frontend package lock contains an unpinned package."
                )

        image_refs = self._pinned_image_refs()
        action_count = self._pinned_action_count()
        return {
            "backend_lock_sha256": _sha256(lock_bytes),
            "backend_locked_packages": len(locked),
            "backend_direct_packages": len(set(direct_names)),
            "frontend_lock_sha256": _sha256(frontend_lock_path.read_bytes()),
            "frontend_locked_packages": registry_packages,
            "pinned_images": image_refs,
            "pinned_github_actions": action_count,
        }

    def _pinned_image_refs(self) -> dict[str, str]:
        refs: dict[str, str] = {}
        for relative in ("backend/Dockerfile", "frontend/Dockerfile"):
            try:
                text = (self.repo_root / relative).read_text(encoding="utf-8")
            except OSError as exc:
                raise ReleaseValidationError(
                    f"Release Dockerfile is missing: {relative}"
                ) from exc
            build_args: dict[str, str] = {}
            for index, line in enumerate(text.splitlines(), start=1):
                stripped = line.strip()
                if stripped.upper().startswith("ARG "):
                    declaration = stripped[4:].split("#", 1)[0].strip()
                    name, separator, value = declaration.partition("=")
                    if separator and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
                        build_args[name] = value.strip()
                if not stripped.upper().startswith("FROM "):
                    continue
                ref = stripped.split()[1]
                variable = re.fullmatch(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)", ref)
                if variable is not None:
                    ref = build_args.get(variable.group(1) or variable.group(2), "")
                if _IMAGE_DIGEST.fullmatch(ref) is None:
                    raise ReleaseValidationError(
                        f"Container base image is not digest-pinned: {relative}:{index}"
                    )
                refs[f"{relative}:{index}"] = ref
        try:
            compose = (self.repo_root / "docker-compose.yml").read_text(
                encoding="utf-8"
            )
        except OSError as exc:
            raise ReleaseValidationError("Compose configuration is missing.") from exc
        ollama = re.search(r"(?m)^\s*image:\s*(ollama/ollama\S*)\s*$", compose)
        if ollama is None or _IMAGE_DIGEST.fullmatch(ollama.group(1)) is None:
            raise ReleaseValidationError(
                "Ollama image must be pinned by SHA-256 digest."
            )
        refs["docker-compose.yml:ollama"] = ollama.group(1)
        frontend_base = re.search(
            r'(?m)^\s*NOVELFORGE_NGINX_BASE_IMAGE:\s*"'
            r"\$\{NOVELFORGE_NGINX_BASE_IMAGE:-([^}]+)\}"
            r'"\s*$',
            compose,
        )
        frontend_dockerfile_bases = [
            ref
            for key, ref in refs.items()
            if key.startswith("frontend/Dockerfile:")
        ]
        if (
            frontend_base is None
            or _IMAGE_DIGEST.fullmatch(frontend_base.group(1)) is None
            or frontend_base.group(1) not in frontend_dockerfile_bases
        ):
            raise ReleaseValidationError(
                "Frontend Compose base image default must match its digest-pinned Dockerfile ARG."
            )
        refs["docker-compose.yml:frontend_base_default"] = frontend_base.group(1)

        backend = (self.repo_root / "backend/Dockerfile").read_text(
            encoding="utf-8"
        )
        if (
            "COPY requirements.lock ./" not in backend
            or "-r requirements.lock" not in backend
            or "python -m pip check" not in backend
            or "pip install --upgrade" in backend
            or "pip install --no-cache-dir ." in backend
        ):
            raise ReleaseValidationError(
                "Backend Dockerfile must install and check only the dependency lock."
            )
        return refs

    def _pinned_action_count(self) -> int:
        workflows = self.repo_root / ".github/workflows"
        try:
            paths = sorted(workflows.glob("*.yml")) + sorted(
                workflows.glob("*.yaml")
            )
        except OSError as exc:
            raise ReleaseValidationError("GitHub workflows are unavailable.") from exc
        count = 0
        for path in paths:
            workflow_text = path.read_text(encoding="utf-8")
            if "${{ runner.temp }}" in workflow_text:
                raise ReleaseValidationError(
                    "GitHub workflow runner.temp context is not allowed; "
                    "use runner-local paths that are valid in job-level env: "
                    f"{path.name}"
                )
            for index, line in enumerate(workflow_text.splitlines(), start=1):
                if "uses:" not in line:
                    continue
                match = _ACTION_PIN.fullmatch(line)
                if match is None:
                    raise ReleaseValidationError(
                        "GitHub Action is not commit-pinned: "
                        f"{path.name}:{index}"
                    )
                count += 1
        if count == 0:
            raise ReleaseValidationError("No pinned GitHub Actions were found.")
        return count

    def compatibility_matrix(self, version: str | None = None) -> dict[str, Any]:
        value = self._read_json("release-compatibility.json")
        if (
            value.get("format") != "novelforge-release-compatibility"
            or value.get("format_version") != 1
        ):
            raise ReleaseValidationError(
                "Release compatibility matrix format is unsupported."
            )
        release_version = str(value.get("release_version") or "")
        if version is not None and release_version != version:
            raise ReleaseValidationError(
                "Release compatibility matrix version does not match."
            )
        schema = value.get("schema")
        if not isinstance(schema, dict):
            raise ReleaseValidationError(
                "Release compatibility schema policy is invalid."
            )
        minimum = schema.get("minimum_runtime_version")
        current = schema.get("current_version")
        maximum = schema.get("maximum_runtime_version")
        from app.schema_version import CURRENT_SCHEMA_VERSION

        if (
            not all(type(item) is int for item in (minimum, current, maximum))
            or not minimum <= current <= maximum
            or current != CURRENT_SCHEMA_VERSION
        ):
            raise ReleaseValidationError(
                "Release compatibility schema versions are invalid."
            )
        upgrade = value.get("upgrade")
        rollback = value.get("rollback")
        if not isinstance(upgrade, list) or not isinstance(rollback, list):
            raise ReleaseValidationError(
                "Release compatibility paths are invalid."
            )
        if len({item.get("from_version") for item in upgrade if isinstance(item, dict)}) != len(upgrade):
            raise ReleaseValidationError("Upgrade paths must be unique.")
        if len({item.get("to_version") for item in rollback if isinstance(item, dict)}) != len(rollback):
            raise ReleaseValidationError("Rollback paths must be unique.")
        for item in upgrade:
            if (
                not isinstance(item, dict)
                or not _VERSION.fullmatch(str(item.get("from_version") or ""))
                or type(item.get("from_schema_version")) is not int
                or not minimum <= item.get("from_schema_version") <= maximum
                or item.get("decision") not in {"direct", "migrate"}
                or item.get("backup_required") is not True
            ):
                raise ReleaseValidationError("Upgrade path is invalid.")
        for item in rollback:
            if (
                not isinstance(item, dict)
                or not _VERSION.fullmatch(str(item.get("to_version") or ""))
                or type(item.get("maximum_schema_version")) is not int
                or not minimum <= item.get("maximum_schema_version") <= current
                or item.get("compatible_decision") != "direct"
                or item.get("newer_schema_decision") != "restore_backup"
                or item.get("backup_required") is not True
            ):
                raise ReleaseValidationError("Rollback path is invalid.")
        if value.get("unknown_path_decision") != "blocked":
            raise ReleaseValidationError(
                "Unknown release paths must fail closed."
            )
        return value

    def assess_compatibility(
        self,
        *,
        operation: str,
        other_version: str,
        schema_version: int,
    ) -> dict[str, Any]:
        matrix = self.compatibility_matrix(self.versions()["backend"])
        if operation == "upgrade":
            item = next(
                (
                    candidate
                    for candidate in matrix["upgrade"]
                    if candidate["from_version"] == other_version
                ),
                None,
            )
            decision = (
                item["decision"]
                if item is not None
                and item["from_schema_version"] == schema_version
                else matrix["unknown_path_decision"]
            )
        elif operation == "rollback":
            item = next(
                (
                    candidate
                    for candidate in matrix["rollback"]
                    if candidate["to_version"] == other_version
                ),
                None,
            )
            if item is None:
                decision = matrix["unknown_path_decision"]
            elif schema_version <= item["maximum_schema_version"]:
                decision = item["compatible_decision"]
            else:
                decision = item["newer_schema_decision"]
        else:
            raise ReleaseValidationError(
                "Compatibility operation must be upgrade or rollback."
            )
        return {
            "result": "ok",
            "operation": operation,
            "release_version": matrix["release_version"],
            "other_version": other_version,
            "schema_version": schema_version,
            "decision": decision,
            "backup_required": decision != "blocked",
        }

    def _git_root(self) -> Path | None:
        try:
            result = subprocess.run(
                ["git", "-C", str(self.repo_root), "rev-parse", "--show-toplevel"],
                check=False,
                capture_output=True,
                text=True,
            )
        except OSError as exc:
            if (self.repo_root / ".git").exists():
                raise ReleaseValidationError(
                    "Git is required to verify a release checkout."
                ) from exc
            return None
        if result.returncode != 0:
            if (self.repo_root / ".git").exists():
                raise ReleaseValidationError(
                    "Git is required to verify a release checkout."
                )
            return None
        return Path(result.stdout.strip()).resolve()

    @classmethod
    def _is_release_input(cls, relative: str) -> bool:
        path = PurePosixPath(relative)
        if "__pycache__" in path.parts or path.suffix in {".pyc", ".pyo"}:
            return False
        return cls._wanted(path) or bool(
            re.fullmatch(r"data/sprint[^/]+_acceptance\.json", path.as_posix())
        )

    def _verify_release_source(
        self,
        *,
        commit: str | None,
        tag: str | None = None,
        required: bool = False,
    ) -> None:
        root = self._git_root()
        if root is None:
            if required or commit is not None:
                raise ReleaseValidationError(
                    "Release source identity requires a Git checkout."
                )
            return
        if root != self.repo_root:
            raise ReleaseValidationError(
                "Release repository root must be the Git checkout root."
            )
        if not commit:
            raise ReleaseValidationError(
                "A full commit SHA is required for a Git release checkout."
            )
        normalized_commit = commit.strip().lower()
        if re.fullmatch(r"[0-9a-f]{40}", normalized_commit) is None:
            raise ReleaseValidationError(
                "Release commit must be a full 40-character SHA."
            )

        def git_output(*arguments: str) -> str:
            try:
                result = subprocess.run(
                    ["git", "-C", str(self.repo_root), *arguments],
                    check=False,
                    capture_output=True,
                    text=True,
                )
            except OSError as exc:
                raise ReleaseValidationError(
                    "Git is required to verify a release checkout."
                ) from exc
            if result.returncode != 0:
                raise ReleaseValidationError(
                    "Release source identity could not be verified."
                )
            return result.stdout.strip()

        current_commit = git_output("rev-parse", "HEAD").lower()
        if normalized_commit != current_commit:
            raise ReleaseValidationError(
                "Release commit does not match the checked-out HEAD."
            )
        if tag is not None:
            tag_commit = git_output(
                "rev-parse", "--verify", f"refs/tags/{tag}^{{commit}}"
            ).lower()
            if tag_commit != normalized_commit:
                raise ReleaseValidationError(
                    "Release tag does not point to the checked-out commit."
                )

        tracked = git_output("diff", "--name-only", "HEAD", "--").splitlines()
        untracked = git_output(
            "ls-files", "--others", "--exclude-standard", "--"
        ).splitlines()
        ignored = git_output(
            "ls-files", "--others", "--ignored", "--exclude-standard", "--"
        ).splitlines()
        release_version = self.versions()["backend"]
        try:
            readiness = self.readiness_contract(release_version)
        except ReleaseValidationError:
            # Source identity tests and inspection tools may use a partial
            # checkout. Full stable-release admission validates this contract
            # later and remains fail-closed.
            required_sprints: set[str] = set()
        else:
            required_sprints = {
                item["sprint"] for item in readiness["required_acceptance"]
            }

        def ignored_release_input(path: str) -> bool:
            relative = PurePosixPath(path)
            if self._wanted(relative):
                return True
            if not re.fullmatch(
                r"data/sprint[^/]+_acceptance\.json", relative.as_posix()
            ):
                return False
            try:
                value = json.loads(
                    (self.repo_root / relative.as_posix()).read_text(
                        encoding="utf-8"
                    )
                )
            except (OSError, json.JSONDecodeError):
                return False
            if not isinstance(value, dict):
                return False
            if value.get("version") == release_version:
                return True
            return (
                value.get("sprint") in required_sprints
                and value.get("result") == "PASS"
                and _VERSION.fullmatch(
                    str(value.get("version") or "")
                )
                is not None
            )

        dirty_release_inputs = sorted(
            {
                PurePosixPath(path).as_posix()
                for path in tracked
                + untracked
                + [path for path in ignored if ignored_release_input(path)]
                if path and self._is_release_input(path)
            }
        )
        if dirty_release_inputs:
            raise ReleaseValidationError(
                "Release source or acceptance inputs contain uncommitted changes "
                f"({len(dirty_release_inputs)} file(s))."
            )

    def versions(self) -> dict[str, str]:
        version_path = self.repo_root / "backend/app/version.py"
        try:
            backend_text = version_path.read_text(encoding="utf-8")
        except OSError as exc:
            raise ReleaseValidationError("Backend version file is missing.") from exc
        match = _BACKEND_VERSION.search(backend_text)
        if match is None:
            raise ReleaseValidationError("Backend APP_VERSION is invalid.")
        package_metadata_path = self.repo_root / "backend/pyproject.toml"
        try:
            package_metadata = tomllib.loads(
                package_metadata_path.read_text(encoding="utf-8")
            )
        except (OSError, tomllib.TOMLDecodeError) as exc:
            raise ReleaseValidationError(
                "Backend package metadata is invalid."
            ) from exc
        package = self._read_json("frontend/package.json")
        lock = self._read_json("frontend/package-lock.json")
        lock_root = lock.get("packages", {}).get("", {})
        values = {
            "backend": match.group(1),
            "backend_package": str(
                package_metadata.get("project", {}).get("version") or ""
            ),
            "frontend": str(package.get("version") or ""),
            "frontend_lock": str(lock.get("version") or ""),
            "frontend_lock_root": str(lock_root.get("version") or ""),
        }
        if any(not _VERSION.fullmatch(value) for value in values.values()):
            raise ReleaseValidationError("A release version is malformed.")
        return values

    def _acceptance_records(self, version: str) -> list[dict[str, Any]]:
        data_dir = self.repo_root / "data"
        records: list[dict[str, Any]] = []
        if data_dir.is_dir():
            for path in sorted(data_dir.glob("sprint*_acceptance.json")):
                try:
                    value = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    continue
                if (
                    isinstance(value, dict)
                    and value.get("version") == version
                ):
                    records.append(
                        {
                            "path": path.relative_to(self.repo_root).as_posix(),
                            "sprint": str(value.get("sprint") or ""),
                            "result": str(value.get("result") or ""),
                        }
                    )
        return records

    def readiness_contract(
        self,
        version: str | None = None,
    ) -> dict[str, Any]:
        value = self._read_json("release-readiness.json")
        if (
            value.get("format") != "novelforge-release-readiness"
            or value.get("format_version") != 1
        ):
            raise ReleaseValidationError(
                "Release readiness contract format is unsupported."
            )
        release_version = str(value.get("release_version") or "")
        baseline_version = str(value.get("baseline_version") or "")
        if (
            _VERSION.fullmatch(release_version) is None
            or _VERSION.fullmatch(baseline_version) is None
            or release_version == baseline_version
        ):
            raise ReleaseValidationError(
                "Release readiness version policy is invalid."
            )
        if version is not None and release_version != version:
            raise ReleaseValidationError(
                "Release readiness version does not match."
            )

        required = value.get("required_acceptance")
        if not isinstance(required, list) or not required:
            raise ReleaseValidationError(
                "Release readiness acceptance requirements are invalid."
            )
        normalized: list[dict[str, str]] = []
        seen_sprints: set[str] = set()
        for item in required:
            if not isinstance(item, dict) or set(item) != {
                "sprint",
                "capability",
            }:
                raise ReleaseValidationError(
                    "Release readiness acceptance requirement is invalid."
                )
            sprint = str(item.get("sprint") or "")
            capability = str(item.get("capability") or "")
            if (
                not sprint
                or len(sprint) > 32
                or re.fullmatch(r"[a-z0-9_]+", capability) is None
                or sprint in seen_sprints
            ):
                raise ReleaseValidationError(
                    "Release readiness acceptance requirements must be unique."
                )
            seen_sprints.add(sprint)
            normalized.append(
                {"sprint": sprint, "capability": capability}
            )

        journey_sprint = str(value.get("journey_sprint") or "")
        checks = value.get("required_journey_checks")
        if (
            journey_sprint not in seen_sprints
            or not isinstance(checks, list)
            or not checks
            or any(
                not isinstance(item, str)
                or re.fullmatch(r"[a-z0-9_]+", item) is None
                for item in checks
            )
            or len(set(checks)) != len(checks)
        ):
            raise ReleaseValidationError(
                "Release readiness product journey policy is invalid."
            )
        if value.get("hosted_release_required") is not True:
            raise ReleaseValidationError(
                "Hosted release must remain a formal distribution gate."
            )
        return {
            **value,
            "required_acceptance": normalized,
            "required_journey_checks": list(checks),
        }

    def _all_acceptance_values(self) -> list[dict[str, Any]]:
        data_dir = self.repo_root / "data"
        records: list[dict[str, Any]] = []
        if not data_dir.is_dir():
            return records
        for path in sorted(data_dir.glob("sprint*_acceptance.json")):
            try:
                value = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(value, dict):
                continue
            records.append(
                {
                    "path": path.relative_to(self.repo_root).as_posix(),
                    "value": value,
                }
            )
        return records

    def go_no_go(
        self,
        *,
        expected_version: str | None = None,
        commit: str | None = None,
        tag: str | None = None,
    ) -> dict[str, Any]:
        status = self.validate(
            expected_version=expected_version,
            tag=tag,
            commit=commit,
        )
        version = status["version"]
        if "-" not in version and commit is None:
            raise ReleaseValidationError(
                "Stable release Go/No-Go requires a commit-bound checkout."
            )
        contract = self.readiness_contract(version)
        records = self._all_acceptance_values()

        accepted: list[dict[str, str]] = []
        for requirement in contract["required_acceptance"]:
            matches = [
                record
                for record in records
                if record["value"].get("sprint") == requirement["sprint"]
                and record["value"].get("result") == "PASS"
                and _VERSION.fullmatch(
                    str(record["value"].get("version") or "")
                )
                is not None
            ]
            if not matches:
                raise ReleaseValidationError(
                    "Required PASS acceptance is missing: "
                    + requirement["sprint"]
                )
            selected = matches[-1]
            accepted.append(
                {
                    **requirement,
                    "path": selected["path"],
                    "version": str(selected["value"].get("version") or ""),
                }
            )

        journey_records = [
            record
            for record in records
            if record["value"].get("sprint") == contract["journey_sprint"]
            and record["value"].get("version") == version
            and record["value"].get("result") == "PASS"
        ]
        if len(journey_records) != 1:
            raise ReleaseValidationError(
                "Exactly one current-version PASS product journey is required."
            )
        journey_record = journey_records[0]
        journey = journey_record["value"].get("product_journey")
        journey_checks = (
            journey.get("checks") if isinstance(journey, dict) else None
        )
        if not isinstance(journey_checks, dict):
            raise ReleaseValidationError(
                "Product journey acceptance checks are missing."
            )
        failed_checks = [
            item
            for item in contract["required_journey_checks"]
            if journey_checks.get(item) is not True
        ]
        if failed_checks:
            raise ReleaseValidationError(
                "Product journey checks are not PASS: "
                + ", ".join(failed_checks)
            )

        automation = journey_record["value"].get("automation")
        if (
            not isinstance(automation, dict)
            or type(automation.get("hosted_ci_executed")) is not bool
            or type(automation.get("hosted_release_executed")) is not bool
        ):
            raise ReleaseValidationError(
                "Product journey automation evidence is missing."
            )
        if (
            type(journey_record["value"].get("production_data_modified"))
            is not bool
            or journey_record["value"].get("secrets_recorded") is not False
            or journey_record["value"].get("provider_endpoints_recorded")
            is not False
            or journey_record["value"].get("business_content_recorded")
            is not False
        ):
            raise ReleaseValidationError(
                "Product journey data-handling evidence is invalid."
            )
        hosted_ci = automation.get("hosted_ci_executed") is True
        hosted_release = automation.get("hosted_release_executed") is True
        if contract["journey_sprint"] == "10E" and self._stable_version_after_1_0(version):
            self._validate_stable_10e_source(journey_record, commit=commit)
        distribution_decision = (
            "go"
            if hosted_ci and hosted_release
            else "pending_hosted_release"
        )
        return {
            "result": "ok",
            "version": version,
            "tag": f"v{version}",
            "baseline_version": contract["baseline_version"],
            "local_decision": "go",
            "distribution_decision": distribution_decision,
            "hosted_ci_executed": hosted_ci,
            "hosted_release_executed": hosted_release,
            "production_data_modified": journey_record["value"][
                "production_data_modified"
            ],
            "required_acceptance": accepted,
            "journey_acceptance": journey_record["path"],
            "journey_checks": {
                item: True
                for item in contract["required_journey_checks"]
            },
        }

    @staticmethod
    def _stable_version_after_1_0(version: str) -> bool:
        if "-" in version:
            return False
        try:
            parts = tuple(int(part) for part in version.split("."))
        except ValueError:
            return False
        return len(parts) == 3 and parts > (1, 0, 0)

    def _validate_stable_10e_source(
        self,
        journey_record: dict[str, Any],
        *,
        commit: str | None,
    ) -> None:
        value = journey_record["value"]
        if (
            value.get("rehearsal_only") is not False
            or value.get("source_worktree_clean") is not True
            or not isinstance(value.get("source_commit"), str)
            or re.fullmatch(r"[0-9a-f]{40}", value["source_commit"]) is None
        ):
            raise ReleaseValidationError(
                "Current stable 10E journey must be non-rehearsal evidence from a clean source commit."
            )
        if commit is None or value["source_commit"] == commit.lower():
            raise ReleaseValidationError(
                "Stable 10E journey must precede the acceptance-only release commit."
            )
        commit = commit.lower()

        script_path = self.repo_root / "scripts/sprint10e_v1_release_drill.ps1"
        try:
            script_hash = _line_ending_stable_sha256(script_path.read_bytes())
        except OSError as exc:
            raise ReleaseValidationError("Stable 10E journey script is missing.") from exc
        if value.get("drill_script_sha256") != script_hash:
            raise ReleaseValidationError(
                "Stable 10E journey script does not match the release source."
            )

        def git(*arguments: str) -> subprocess.CompletedProcess[str]:
            return subprocess.run(
                ["git", "-C", str(self.repo_root), *arguments],
                check=False,
                capture_output=True,
                text=True,
            )

        source_commit = value["source_commit"]
        ancestry = git("merge-base", "--is-ancestor", source_commit, commit)
        if ancestry.returncode != 0:
            raise ReleaseValidationError(
                "Stable 10E journey source commit is not an ancestor of the release commit."
            )
        changed = git(
            "diff", "--name-only", "--no-renames", source_commit, commit, "--"
        )
        if changed.returncode != 0 or changed.stdout.splitlines() != [journey_record["path"]]:
            raise ReleaseValidationError(
                "Stable release must add only the verified 10E acceptance record after its journey run."
            )

    def validate(
        self,
        *,
        expected_version: str | None = None,
        tag: str | None = None,
        commit: str | None = None,
    ) -> dict[str, Any]:
        versions = self.versions()
        unique = set(versions.values())
        if len(unique) != 1:
            raise ReleaseValidationError(
                "Backend application/package, Frontend and lockfile versions "
                "do not match."
            )
        version = versions["backend"]
        if expected_version is not None and expected_version != version:
            raise ReleaseValidationError(
                f"Expected version {expected_version}, found {version}."
            )
        if tag is not None and tag != f"v{version}":
            raise ReleaseValidationError(
                f"Tag {tag} does not match release version v{version}."
            )
        if self._git_root() is not None or commit is not None:
            self._verify_release_source(commit=commit, tag=tag, required=True)

        try:
            compose = (self.repo_root / "docker-compose.yml").read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise ReleaseValidationError(
                "Missing or unreadable release dependency: docker-compose.yml."
            ) from exc
        if _ABSOLUTE_WINDOWS.search(compose):
            raise ReleaseValidationError(
                "Compose build contexts must be repository-relative."
            )
        if "context: ./backend" not in compose:
            raise ReleaseValidationError(
                "Backend Compose build context must be ./backend."
            )

        records = self._acceptance_records(version)
        if not records:
            raise ReleaseValidationError(
                f"No acceptance record exists for version {version}."
            )
        failed = [item["path"] for item in records if item["result"] != "PASS"]
        if failed:
            raise ReleaseValidationError(
                "Release acceptance is not PASS: " + ", ".join(failed)
            )
        dependencies = self.dependency_contract()
        compatibility = self.compatibility_matrix(version)
        return {
            "result": "ok",
            "version": version,
            "tag": f"v{version}",
            "versions": versions,
            "acceptance": records,
            "compose_portable": True,
            "dependencies": dependencies,
            "compatibility": {
                "schema": compatibility["schema"],
                "upgrade_paths": len(compatibility["upgrade"]),
                "rollback_paths": len(compatibility["rollback"]),
                "unknown_path_decision": compatibility[
                    "unknown_path_decision"
                ],
            },
        }

    @staticmethod
    def _wanted(path: PurePosixPath) -> bool:
        value = path.as_posix()
        if value.startswith("backend/tests/"):
            return value in {
                "backend/tests/__init__.py", "backend/tests/roadmap_autobook_fixture.py",
                "backend/tests/sqlite_test_utils.py",
                "backend/tests/book_revision_multi_container_probe.py",
            } or bool(re.fullmatch(r"backend/tests/(?:llm/)?test_[a-z0-9_]+\.py", value))
        if value.startswith("frontend/tests/"):
            return bool(re.fullmatch(r"frontend/tests/[A-Za-z0-9_-]+\.test\.js", value))
        if path.parent == PurePosixPath("backend/scripts"):
            return path.name in _BACKEND_TOOLS or path.name in _TEST_ONLY_TOOLS
        if path.parent == PurePosixPath("scripts"):
            return path.name in {
                "r8_brief_to_blueprint_mystery_run.py", "r8_brief_to_edition_mystery_run.py",
                "r8_brief_to_blueprint_api.ps1", "run_r8_autobook.ps1",
                "run_r8_chapter_replay.ps1",
                "run_r8_isolated_blueprint.ps1", "run_r8_isolated_edition.ps1",
                "run_r8_isolated_book_revision.ps1", "run_r8_plan_revision_branch.ps1",
                "release.ps1",
            } or bool(re.fullmatch(r"sprint[0-9]+[a-z0-9]*_[a-z0-9_]+\.ps1", path.name))
        if value in {
            ".env.example",
            "README.md",
            "docker-compose.yml",
            "docker-compose.worker.yml",
            "docker-compose.test-isolated.yml",
            "docker-compose.book-revision-drill.yml",
            "backend/Dockerfile",
            "backend/Dockerfile.test",
            "backend/requirements-test.lock",
            "backend/pytest.ini",
            "backend/.dockerignore",
            "backend/.env.example",
            "backend/pyproject.toml",
            "backend/requirements.lock",
            "backend/requirements.txt",
            "frontend/Dockerfile",
            "frontend/.dockerignore",
            "frontend/index.html",
            "frontend/nginx.conf",
            "frontend/package.json",
            "frontend/package-lock.json",
            "frontend/vite.config.js",
            "docs/CHANGELOG.md",
            "docs/CURRENT_IMPLEMENTATION.md",
            "docs/ROADMAP.md",
            "plugins/.gitkeep",
            "release-compatibility.json",
            "release-readiness.json",
            "roadmap-readiness.json",
            ".github/dependabot.yml",
        }:
            return True
        prefixes = (
            ".github/workflows/",
            "backend/app/",
            "frontend/src/",
            "frontend/scripts/",
            "docs/operations/",
            "docs/sprints/",
        )
        return value.startswith(prefixes)

    def _source_files(self) -> dict[str, bytes]:
        # The source mount is read-only. Docker needs existing mount points
        # for the isolated data and log tmpfs even on a clean extraction.
        files = {name: b"" for name in (
            "data/.gitkeep", "backend/data/.gitkeep", "backend/logs/.gitkeep",
        )}
        for path in sorted(self.repo_root.rglob("*")):
            relative = PurePosixPath(path.relative_to(self.repo_root).as_posix())
            if "__pycache__" in relative.parts or path.suffix in {".pyc", ".pyo"}:
                continue
            if not self._wanted(relative):
                continue
            if path.is_symlink() or not path.is_file():
                continue
            files[relative.as_posix()] = path.read_bytes()
        return files

    @staticmethod
    def _validate_drill_inputs(files: dict[str, bytes]) -> None:
        for script, dependencies in _DRILL_INPUTS.items():
            if script not in files:
                continue
            missing = sorted(set(dependencies).difference(files))
            if missing:
                raise ReleaseValidationError(
                    f"Drill dependencies absent from the release package: {script} -> "
                    + ", ".join(missing)
                )

    @staticmethod
    def _validate_published_operations(files: dict[str, bytes]) -> None:
        for document in _PUBLISHED_OPERATIONS:
            if document not in files:
                continue
            text = files[document].decode("utf-8")
            pattern = re.compile(
                r"`(?:python -m )?(?:scripts|backend/scripts)/([A-Za-z0-9_.-]+\\.py)`"
            )
            for match in pattern.finditer(text):
                name = match.group(1)
                if f"backend/scripts/{name}" not in files:
                    raise ReleaseValidationError(
                        "Distributed documentation references a script absent "
                        f"from the release package: {document} -> {name}."
                    )
            module_pattern = re.compile(
                r"`python -m scripts\.([A-Za-z0-9_]+)(?:\s[^`]*)?`"
            )
            for match in module_pattern.finditer(text):
                name = match.group(1) + ".py"
                if f"backend/scripts/{name}" not in files:
                    raise ReleaseValidationError(
                        "Distributed documentation references a script absent "
                        f"from the release package: {document} -> {name}."
                    )

    @staticmethod
    def _validate_documented_script_references(files: dict[str, bytes]) -> None:
        packaged = set(files)
        for document, content in files.items():
            if not document.endswith(".md"):
                continue
            try:
                text = content.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise ReleaseValidationError(
                    f"Distributed Markdown is not valid UTF-8: {document}."
                ) from exc
            for backend_prefix, name in _SCRIPT_PATH_REFERENCE.findall(text):
                candidates = (
                    [f"backend/scripts/{name}"]
                    if backend_prefix
                    else [f"scripts/{name}", f"backend/scripts/{name}"]
                )
                if not any(candidate in packaged for candidate in candidates):
                    raise ReleaseValidationError(
                        "Distributed documentation references a script absent "
                        f"from the release package: {document} -> {name}."
                    )

    @staticmethod
    def _write_zip(files: dict[str, bytes]) -> bytes:
        output = io.BytesIO()
        with zipfile.ZipFile(
            output,
            "w",
            compression=zipfile.ZIP_DEFLATED,
            compresslevel=9,
        ) as archive:
            for name, content in sorted(files.items()):
                info = zipfile.ZipInfo(name, date_time=_ZIP_TIMESTAMP)
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = 0o100644 << 16
                archive.writestr(info, content, compresslevel=9)
        return output.getvalue()

    def package(
        self,
        output_dir: str | Path,
        *,
        expected_version: str | None = None,
        tag: str | None = None,
        commit: str | None = None,
    ) -> dict[str, Any]:
        if self._git_root() is not None and commit is None:
            raise ReleaseValidationError(
                "Packaging from a Git checkout requires --commit."
            )
        status = self.validate(
            expected_version=expected_version,
            tag=tag,
            commit=commit,
        )
        version = status["version"]
        readiness = None
        if "-" not in version:
            readiness = self.go_no_go(
                expected_version=version,
                commit=commit,
                tag=tag,
            )
        acceptance = [item["path"] for item in status["acceptance"]]
        payload = self._source_files()
        self._validate_documented_script_references(payload)
        self._validate_drill_inputs(payload)
        self._validate_published_operations(payload)
        manifest = {
            "format": RELEASE_FORMAT,
            "format_version": RELEASE_FORMAT_VERSION,
            "version": version,
            "tag": f"v{version}",
            "commit": commit or None,
            "acceptance": status["acceptance"],
            "files": [
                {
                    "path": name,
                    "bytes": len(content),
                    "sha256": _sha256(content),
                }
                for name, content in sorted(payload.items())
            ],
        }
        if readiness is not None:
            manifest["readiness"] = readiness
        archive = self._write_zip(
            {"release-manifest.json": _json_bytes(manifest), **payload}
        )
        target_dir = Path(output_dir).resolve()
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / f"novelforge-v{version}-source.zip"
        target.write_bytes(archive)
        digest = _sha256(archive)
        checksum = target_dir / "SHA256SUMS"
        checksum.write_text(
            f"{digest}  {target.name}\n",
            encoding="utf-8",
            newline="\n",
        )
        verified = self.verify(target)
        return {
            "result": "ok",
            "version": version,
            "artifact": str(target),
            "sha256": digest,
            "file_count": verified["file_count"],
            "acceptance": acceptance,
            "readiness": readiness,
        }

    @staticmethod
    def verify(archive_path: str | Path) -> dict[str, Any]:
        path = Path(archive_path)
        try:
            with zipfile.ZipFile(path, "r") as archive:
                names = archive.namelist()
                if len(names) != len(set(names)):
                    raise ReleaseValidationError(
                        "Release artifact contains duplicate members."
                    )
                if any(
                    name.startswith("/") or ".." in PurePosixPath(name).parts
                    for name in names
                ):
                    raise ReleaseValidationError(
                        "Release artifact contains an unsafe member path."
                    )
                if "release-manifest.json" not in names:
                    raise ReleaseValidationError(
                        "Release manifest is missing."
                    )
                manifest = json.loads(
                    archive.read("release-manifest.json").decode("utf-8")
                )
                if (
                    manifest.get("format") != RELEASE_FORMAT
                    or manifest.get("format_version")
                    != RELEASE_FORMAT_VERSION
                ):
                    raise ReleaseValidationError(
                        "Release manifest format is unsupported."
                    )
                declared = {
                    item["path"]: item
                    for item in manifest.get("files", [])
                }
                if set(names) - {"release-manifest.json"} != set(declared):
                    raise ReleaseValidationError(
                        "Release members do not match the manifest."
                    )
                for name, item in declared.items():
                    content = archive.read(name)
                    if (
                        len(content) != item.get("bytes")
                        or _sha256(content) != item.get("sha256")
                    ):
                        raise ReleaseValidationError(
                            f"Release member verification failed: {name}"
                        )
        except (OSError, zipfile.BadZipFile, json.JSONDecodeError) as exc:
            raise ReleaseValidationError(
                "Release artifact cannot be verified."
            ) from exc
        return {
            "result": "ok",
            "version": manifest["version"],
            "tag": manifest["tag"],
            "file_count": len(declared) + 1,
            "sha256": _sha256(path.read_bytes()),
        }
