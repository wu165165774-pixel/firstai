from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sqlite3
import subprocess
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any

from app.release_engineering.service import (
    ReleaseEngineeringService,
    ReleaseValidationError,
)
from app.schema_version import CURRENT_SCHEMA_VERSION


_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_COMMIT = re.compile(r"^[0-9a-f]{40}$")
_MANIFEST = "roadmap-2.1-acceptance.json"
_CONTAINER_DATA_ROOT = PurePosixPath("/app/data")
_QUALITY_DIMENSIONS = {
    "opening_appeal",
    "character_credibility",
    "causality",
    "pacing",
    "prose",
    "continuity",
    "reading_willingness",
}


def _is_deepseek_model(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    model = value.strip().lower().rsplit("/", 1)[-1]
    return bool(re.fullmatch(r"deepseek(?:-[a-z0-9._-]+)?", model)) and not any(
        marker in model for marker in ("qwen", "distill", "llama")
    )


class RoadmapReadinessService:
    """Validate final Roadmap 2.1 evidence without changing release history."""

    def __init__(self, repo_root: str | Path, evidence_root: str | Path) -> None:
        self.repo_root = Path(repo_root).resolve()
        self.evidence_root = Path(evidence_root).resolve()

    @staticmethod
    def _fetch_github_json(url: str) -> dict[str, Any]:
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme != "https" or parsed.netloc != "api.github.com":
            raise ReleaseValidationError("Hosted release API URL is invalid.")
        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": "NovelForge-roadmap-readiness",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        request = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=10.0) as response:
                payload = response.read(1_000_001)
        except urllib.error.HTTPError as exc:
            raise ReleaseValidationError(
                f"Hosted release API lookup failed with HTTP {exc.code}."
            ) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise ReleaseValidationError(
                "Hosted release API lookup failed."
            ) from exc
        if len(payload) > 1_000_000:
            raise ReleaseValidationError("Hosted release API response is too large.")
        try:
            value = json.loads(
                payload.decode("utf-8"),
                object_pairs_hook=RoadmapReadinessService._reject_duplicate_keys,
            )
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
            raise ReleaseValidationError(
                "Hosted release API returned invalid JSON."
            ) from exc
        if not isinstance(value, dict):
            raise ReleaseValidationError(
                "Hosted release API response must be an object."
            )
        return value

    @staticmethod
    def _fetch_github_asset(url: str) -> bytes:
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme != "https" or parsed.hostname not in {
            "github.com",
            "release-assets.githubusercontent.com",
        }:
            raise ReleaseValidationError("Hosted checksum asset URL is invalid.")
        request = urllib.request.Request(
            url,
            headers={
                "Accept": "application/octet-stream",
                "User-Agent": "NovelForge-roadmap-readiness",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=10.0) as response:
                payload = response.read(1_000_001)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise ReleaseValidationError(
                "Hosted checksum asset could not be downloaded."
            ) from exc
        if len(payload) > 1_000_000:
            raise ReleaseValidationError("Hosted checksum asset is too large.")
        return payload

    def _github_repository(self) -> str:
        try:
            result = subprocess.run(
                ["git", "-C", str(self.repo_root), "config", "--get", "remote.origin.url"],
                check=False,
                capture_output=True,
                text=True,
                timeout=5.0,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ReleaseValidationError(
                "A GitHub origin is required to verify hosted release evidence."
            ) from exc
        if result.returncode != 0:
            raise ReleaseValidationError(
                "A GitHub origin is required to verify hosted release evidence."
            )
        remote = result.stdout.strip()
        match = re.fullmatch(
            r"(?:https://github\.com/|ssh://git@github\.com/|git@github\.com:)"
            r"([^/]+)/([^/]+?)(?:\.git)?/?",
            remote,
            re.IGNORECASE,
        )
        if match is None:
            raise ReleaseValidationError(
                "Hosted release verification requires an HTTPS/SSH GitHub origin."
            )
        owner, repository = match.groups()
        if (
            re.fullmatch(r"[A-Za-z0-9-]{1,39}", owner) is None
            or re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", repository) is None
        ):
            raise ReleaseValidationError("GitHub origin repository coordinates are invalid.")
        return f"{owner}/{repository}"

    def _observe_hosted_release(
        self,
        *,
        version: str,
        source_commit: str,
        ci_run_id: int,
        release_run_id: int,
        claimed_assets: list[Any] | None = None,
    ) -> dict[str, Any]:
        if ci_run_id < 1 or release_run_id < 1 or ci_run_id == release_run_id:
            raise ReleaseValidationError(
                "Hosted CI and release must be distinct successful workflow runs."
            )

        repository = self._github_repository()
        api_root = f"https://api.github.com/repos/{repository}"
        tag = f"v{version}"
        tag_url = f"https://github.com/{repository}/releases/tag/{tag}"
        tag_ref = self._fetch_github_json(
            f"{api_root}/git/ref/tags/{urllib.parse.quote(tag, safe='')}"
        )
        target = tag_ref.get("object")
        for _ in range(5):
            if not isinstance(target, dict):
                break
            object_type = target.get("type")
            object_sha = target.get("sha")
            if object_type == "commit":
                break
            if object_type != "tag" or not isinstance(object_sha, str):
                break
            tag_object = self._fetch_github_json(
                f"{api_root}/git/tags/{urllib.parse.quote(object_sha, safe='')}"
            )
            target = tag_object.get("object")
        if (
            not isinstance(target, dict)
            or target.get("type") != "commit"
            or target.get("sha") != source_commit
        ):
            raise ReleaseValidationError(
                "Hosted Git tag does not resolve to the accepted source commit."
            )

        expected_workflows = {
            ci_run_id: (".github/workflows/ci.yml", "master"),
            release_run_id: (".github/workflows/release.yml", tag),
        }
        for run_id, (workflow_path, expected_branch) in expected_workflows.items():
            run = self._fetch_github_json(f"{api_root}/actions/runs/{run_id}")
            repository_info = run.get("repository")
            if (
                run.get("id") != run_id
                or run.get("path") != workflow_path
                or run.get("head_sha") != source_commit
                or run.get("status") != "completed"
                or run.get("conclusion") != "success"
                or run.get("event") != "push"
                or not isinstance(repository_info, dict)
                or not isinstance(repository_info.get("full_name"), str)
                or repository_info.get("full_name", "").casefold()
                != repository.casefold()
                or run.get("head_branch") != expected_branch
            ):
                raise ReleaseValidationError(
                    "Hosted CI/release workflow run is not a successful run for this commit."
                )

        hosted_release = self._fetch_github_json(
            f"{api_root}/releases/tags/{urllib.parse.quote(tag, safe='')}"
        )
        if (
            hosted_release.get("tag_name") != tag
            or hosted_release.get("html_url") != tag_url
            or hosted_release.get("draft") is not False
            or hosted_release.get("prerelease") is not False
            or type(hosted_release.get("id")) is not int
        ):
            raise ReleaseValidationError(
                "Hosted GitHub Release is missing, unpublished, or for another tag."
            )

        expected_assets = {
            f"novelforge-{tag}-source.zip",
            f"novelforge-{tag}-images.tar.gz",
            "SHA256SUMS",
        }
        claimed_by_name: dict[str, dict[str, Any]] | None = None
        if claimed_assets is not None:
            if not all(isinstance(item, dict) for item in claimed_assets):
                raise ReleaseValidationError(
                    "Hosted release evidence must include verified asset records."
                )
            if any(not isinstance(item.get("name"), str) for item in claimed_assets):
                raise ReleaseValidationError(
                    "Hosted release evidence contains an invalid asset name."
                )
            claimed_by_name = {item["name"]: item for item in claimed_assets}
            if len(claimed_by_name) != len(claimed_assets) or not expected_assets.issubset(
                claimed_by_name
            ):
                raise ReleaseValidationError(
                    "Hosted release evidence is missing or duplicates required assets."
                )
        remote_assets = hosted_release.get("assets")
        if not isinstance(remote_assets, list) or not all(
            isinstance(item, dict) for item in remote_assets
        ):
            raise ReleaseValidationError("Hosted GitHub Release assets are invalid.")
        if any(not isinstance(item.get("name"), str) for item in remote_assets):
            raise ReleaseValidationError("Hosted GitHub Release asset names are invalid.")
        remote_by_name = {item.get("name"): item for item in remote_assets}
        if len(remote_by_name) != len(remote_assets) or not expected_assets.issubset(
            remote_by_name
        ):
            raise ReleaseValidationError(
                "Hosted GitHub Release is missing or duplicates required assets."
            )

        verified_digests: dict[str, str] = {}
        observed_assets: list[dict[str, Any]] = []
        for name in sorted(expected_assets):
            remote_asset = remote_by_name[name]
            digest = remote_asset.get("digest")
            digest_match = (
                re.fullmatch(r"sha256:([0-9a-f]{64})", digest)
                if isinstance(digest, str)
                else None
            )
            size = remote_asset.get("size")
            download_url = remote_asset.get("browser_download_url")
            expected_download_url = (
                f"https://github.com/{repository}/releases/download/{tag}/"
                f"{urllib.parse.quote(name, safe='')}"
            )
            if (
                remote_asset.get("state") != "uploaded"
                or type(size) is not int
                or size < 1
                or digest_match is None
                or download_url != expected_download_url
            ):
                raise ReleaseValidationError(
                    "Hosted release asset metadata or SHA-256 is invalid."
                )
            if claimed_by_name is not None:
                claimed = claimed_by_name[name]
                if (
                    claimed.get("bytes") != size
                    or claimed.get("sha256") != digest_match.group(1)
                    or claimed.get("download_url") != download_url
                ):
                    raise ReleaseValidationError(
                        "Hosted release asset metadata or SHA-256 does not match GitHub."
                    )
            verified_digests[name] = digest_match.group(1)
            observed_assets.append(
                {
                    "name": name,
                    "bytes": size,
                    "sha256": digest_match.group(1),
                    "download_url": download_url,
                }
            )

        checksum_asset = remote_by_name["SHA256SUMS"]
        checksums = self._fetch_github_asset(checksum_asset["browser_download_url"])
        if hashlib.sha256(checksums).hexdigest() != verified_digests["SHA256SUMS"]:
            raise ReleaseValidationError(
                "Downloaded SHA256SUMS bytes do not match GitHub's asset digest."
            )
        parsed_checksums: dict[str, str] = {}
        try:
            checksum_lines = checksums.decode("utf-8").splitlines()
        except UnicodeDecodeError as exc:
            raise ReleaseValidationError("Hosted SHA256SUMS asset is invalid.") from exc
        for line in checksum_lines:
            parts = line.strip().split(maxsplit=1)
            if len(parts) != 2 or _SHA256.fullmatch(parts[0]) is None:
                raise ReleaseValidationError("Hosted SHA256SUMS asset is invalid.")
            filename = parts[1].lstrip("*")
            if filename in parsed_checksums:
                raise ReleaseValidationError("Hosted SHA256SUMS has duplicate entries.")
            parsed_checksums[filename] = parts[0]
        for name in expected_assets - {"SHA256SUMS"}:
            if parsed_checksums.get(name) != verified_digests[name]:
                raise ReleaseValidationError(
                    "Hosted SHA256SUMS does not match the published release assets."
                )

        return {
            "repository": repository,
            "release_id": hosted_release["id"],
            "release_url": tag_url,
            "tag": tag,
            "tag_commit": source_commit,
            "verified_workflow_runs": sorted(expected_workflows),
            "verified_assets": {
                name: verified_digests[name] for name in sorted(expected_assets)
            },
            "hosted_assets": observed_assets,
        }

    def _validate_hosted_release(
        self,
        *,
        release: dict[str, Any],
        version: str,
        source_commit: str,
    ) -> dict[str, Any]:
        automation = release.get("automation")
        hosted_assets = release.get("hosted_assets")
        if not isinstance(hosted_assets, list):
            raise ReleaseValidationError(
                "Hosted release evidence must include verified asset records."
            )
        if (
            release.get("version") != version
            or release.get("result") != "PASS"
            or not isinstance(automation, dict)
            or automation.get("hosted_ci_executed") is not True
            or automation.get("hosted_release_executed") is not True
            or type(automation.get("hosted_ci_run_id")) is not int
            or automation["hosted_ci_run_id"] < 1
            or type(automation.get("hosted_release_run_id")) is not int
            or automation["hosted_release_run_id"] < 1
            or automation.get("hosted_ci_commit") != source_commit
            or automation.get("hosted_release_tag_commit") != source_commit
        ):
            raise ReleaseValidationError(
                "Hosted CI and release evidence must pass for this exact source commit."
            )

        observed = self._observe_hosted_release(
            version=version,
            source_commit=source_commit,
            ci_run_id=automation["hosted_ci_run_id"],
            release_run_id=automation["hosted_release_run_id"],
            claimed_assets=hosted_assets,
        )
        if automation.get("hosted_release_url") != observed["release_url"]:
            raise ReleaseValidationError(
                "Hosted release URL does not identify this repository and version."
            )

        return observed

    def _clean_tagged_version(self, source_commit: str) -> str:
        release_service = ReleaseEngineeringService(self.repo_root)
        versions = release_service.versions()
        if len(set(versions.values())) != 1:
            raise ReleaseValidationError("Backend, frontend and lockfile versions do not match.")
        version = versions["backend"]
        release_service._verify_release_source(
            commit=source_commit,
            tag=f"v{version}",
            required=True,
        )
        try:
            status = subprocess.run(
                [
                    "git",
                    "-C",
                    str(self.repo_root),
                    "status",
                    "--porcelain",
                    "--untracked-files=all",
                ],
                check=False,
                capture_output=True,
                text=True,
                timeout=30.0,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ReleaseValidationError(
                "Git is required to verify the release checkout."
            ) from exc
        if status.returncode != 0 or status.stdout.strip():
            raise ReleaseValidationError(
                "Release acceptance evidence requires a clean tagged checkout."
            )
        return version

    def collect_release_acceptance(
        self,
        *,
        source_commit: str,
        ci_run_id: int,
        release_run_id: int,
    ) -> dict[str, Any]:
        normalized_commit = source_commit.strip().lower()
        version = self._clean_tagged_version(normalized_commit)
        observed = self._observe_hosted_release(
            version=version,
            source_commit=normalized_commit,
            ci_run_id=ci_run_id,
            release_run_id=release_run_id,
        )
        self._clean_tagged_version(normalized_commit)
        return {
            "version": version,
            "result": "PASS",
            "automation": {
                "hosted_ci_executed": True,
                "hosted_release_executed": True,
                "hosted_ci_run_id": ci_run_id,
                "hosted_release_run_id": release_run_id,
                "hosted_ci_commit": normalized_commit,
                "hosted_release_tag_commit": normalized_commit,
                "hosted_release_url": observed["release_url"],
            },
            "hosted_assets": observed["hosted_assets"],
        }

    @staticmethod
    def _json(path: Path, label: str) -> dict[str, Any]:
        try:
            value = json.loads(
                path.read_text(encoding="utf-8"),
                object_pairs_hook=RoadmapReadinessService._reject_duplicate_keys,
            )
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            raise ReleaseValidationError(f"{label} is missing or invalid JSON.") from exc
        if not isinstance(value, dict):
            raise ReleaseValidationError(f"{label} must be a JSON object.")
        return value

    @staticmethod
    def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        value: dict[str, Any] = {}
        for key, item in pairs:
            if key in value:
                raise ValueError(f"duplicate JSON key: {key}")
            value[key] = item
        return value

    @staticmethod
    def _sha256(path: Path) -> str:
        digest = hashlib.sha256()
        try:
            with path.open("rb") as handle:
                for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                    digest.update(chunk)
        except OSError as exc:
            raise ReleaseValidationError("A referenced evidence file is unavailable.") from exc
        return digest.hexdigest()


    def _evidence_path(self, raw: Any, *, label: str) -> Path:
        if not isinstance(raw, str) or not raw.strip():
            raise ReleaseValidationError(f"{label} path is invalid.")
        container_path = PurePosixPath(raw)
        if container_path.is_absolute() and _CONTAINER_DATA_ROOT in container_path.parents:
            relative = container_path.relative_to(_CONTAINER_DATA_ROOT)
            if any(part in {".", ".."} for part in relative.parts):
                raise ReleaseValidationError(
                    f"{label} must exist under the isolated evidence root."
                )
            # A single book may be mounted at its original absolute path.
            # Remap only when the evidence tree lives outside /app/data.
            mounted_root = PurePosixPath(self.evidence_root.as_posix())
            if mounted_root.is_relative_to(_CONTAINER_DATA_ROOT):
                path = Path(raw)
            else:
                path = self.evidence_root.joinpath(*relative.parts)
        else:
            path = Path(raw)
            if not path.is_absolute():
                path = self.evidence_root / path
        try:
            resolved = path.resolve(strict=True)
            resolved.relative_to(self.evidence_root)
        except (OSError, ValueError) as exc:
            raise ReleaseValidationError(
                f"{label} must exist under the isolated evidence root."
            ) from exc
        if not resolved.is_file():
            raise ReleaseValidationError(f"{label} must identify a file.")
        return resolved

    def _artifact(self, value: Any, *, label: str) -> tuple[Path, bytes]:
        if not isinstance(value, dict) or set(value) != {"path", "sha256"}:
            raise ReleaseValidationError(f"{label} reference is invalid.")
        path = self._evidence_path(value.get("path"), label=label)
        expected = value.get("sha256")
        if not isinstance(expected, str) or _SHA256.fullmatch(expected) is None:
            raise ReleaseValidationError(f"{label} SHA-256 is invalid.")
        try:
            payload = path.read_bytes()
        except OSError as exc:
            raise ReleaseValidationError(f"{label} cannot be read.") from exc
        if hashlib.sha256(payload).hexdigest() != expected:
            raise ReleaseValidationError(f"{label} SHA-256 does not match.")
        return path, payload

    def _artifact_json(self, value: Any, *, label: str) -> dict[str, Any]:
        _, payload = self._artifact(value, label=label)
        try:
            parsed = json.loads(
                payload.decode("utf-8"),
                object_pairs_hook=self._reject_duplicate_keys,
            )
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
            raise ReleaseValidationError(f"{label} is missing or invalid JSON.") from exc
        if not isinstance(parsed, dict):
            raise ReleaseValidationError(f"{label} must be a JSON object.")
        return parsed

    def _readiness_contract(self) -> dict[str, Any]:
        value = self._json(
            self.repo_root / "roadmap-readiness.json",
            "Roadmap readiness contract",
        )
        if (
            value.get("format") != "novelforge-roadmap-readiness"
            or value.get("format_version") != 2
            or value.get("roadmap") != "2.1"
            or type(value.get("minimum_book_word_count")) is not int
            or value["minimum_book_word_count"] < 80000
            or value.get("required_text_provider") != "deepseek"
            or not isinstance(value.get("required_exports"), list)
            or not all(isinstance(item, str) for item in value["required_exports"])
            or len(set(value["required_exports"])) != len(value["required_exports"])
            or not {"zip", "docx", "epub"}.issubset(
                set(value["required_exports"])
            )
            or value.get("human_review")
            != {
                "required": False,
                "default_status": "waived_by_user",
                "waiver_reason": "project_owner_opt_out",
                "optional_feedback_supported": True,
                "minimum_readers": 1,
                "minimum_overall_score": 80,
                "minimum_dimension_score": 70,
                "required_dimensions": sorted(_QUALITY_DIMENSIONS),
                "organizer_verification_required_if_provided": True,
            }
            or value.get("engineering_evidence")
            != ["migration", "rollback", "recovery"]
            or value.get("hosted_release_required") is not True
        ):
            raise ReleaseValidationError(
                "Roadmap readiness contract is invalid or weakens the fixed R8 policy."
            )
        return value

    @staticmethod
    def _require_int(value: Any, *, minimum: int, label: str) -> int:
        if type(value) is not int or value < minimum:
            raise ReleaseValidationError(f"{label} is below its required minimum.")
        return value

    def _validate_book_run(
        self,
        run: dict[str, Any],
        contract: dict[str, Any],
        book_path: Path,
    ) -> tuple[str, str, dict[str, Any], int, dict[str, Any]]:
        if run.get("result") != "pass":
            raise ReleaseValidationError("Brief-to-Edition run is not PASS.")
        workflow = run.get("workflow")
        brief = run.get("brief")
        blueprint_source = run.get("blueprint_source")
        review = run.get("book_review")
        edition = run.get("edition")
        if (
            not isinstance(workflow, dict)
            or workflow.get("provider") != "deepseek"
            or not isinstance(brief, dict)
            or brief.get("ready_for_outline") is not True
            or not isinstance(blueprint_source, dict)
            or not isinstance(review, dict)
            or not isinstance(edition, dict)
        ):
            raise ReleaseValidationError(
                "Brief-to-Edition evidence is incomplete or does not use DeepSeek."
            )
        minimum_words = contract["minimum_book_word_count"]
        self._require_int(
            brief.get("target_word_count"),
            minimum=minimum_words,
            label="Frozen Brief target word count",
        )
        if review.get("status") != "pass":
            raise ReleaseValidationError("Book Review is not PASS.")
        self._require_int(
            review.get("accepted_word_count"),
            minimum=minimum_words,
            label="Accepted Edition word count",
        )
        accepted_chapters = self._require_int(
            review.get("accepted_chapters"), minimum=1, label="Accepted chapters"
        )
        planned_chapters = self._require_int(
            review.get("planned_chapters"), minimum=1, label="Planned chapters"
        )
        accepted_list = run.get("accepted_chapters")
        blueprint = run.get("blueprint")
        accepted_numbers = (
            [item.get("chapter_number") for item in accepted_list]
            if isinstance(accepted_list, list)
            and all(isinstance(item, dict) for item in accepted_list)
            else []
        )
        if (
            accepted_chapters != planned_chapters
            or edition.get("status") != "frozen"
            or edition.get("edition_id") is None
            or type(edition.get("chapter_count")) is not int
            or edition.get("chapter_count") != accepted_chapters
            or not isinstance(accepted_list, list)
            or len(accepted_list) != accepted_chapters
            or accepted_numbers != list(range(1, accepted_chapters + 1))
            or not isinstance(blueprint, dict)
            or edition.get("chapter_count") != blueprint.get("chapter_count")
            or type(review.get("blocking_findings")) is not int
            or review.get("blocking_findings") != 0
        ):
            raise ReleaseValidationError(
                "Edition is incomplete, has blocking findings, or differs from the full plan."
            )
        brief_hash = blueprint_source.get("brief_sha256")
        if not isinstance(brief_hash, str) or _SHA256.fullmatch(brief_hash) is None:
            raise ReleaseValidationError("Accepted Blueprint lacks the frozen Brief hash.")
        source_path = self._evidence_path(
            blueprint_source.get("evidence_path"), label="Accepted Blueprint evidence"
        )
        if self._sha256(source_path) != blueprint_source.get("evidence_sha256"):
            raise ReleaseValidationError("Accepted Blueprint evidence hash does not match.")
        blueprint_evidence = self._json(source_path, "Accepted Blueprint evidence")
        model_configuration = blueprint_evidence.get("model_configuration")
        full_book_acceptance = blueprint_evidence.get("full_book_acceptance")
        if (
            not isinstance(model_configuration, dict)
            or model_configuration.get("provider") != "deepseek"
            or not _is_deepseek_model(model_configuration.get("requested_model"))
            or blueprint_evidence.get("source_brief_sha256") != brief_hash
            or not isinstance(full_book_acceptance, dict)
            or full_book_acceptance.get("status") != "accepted"
            or full_book_acceptance.get("authoritative_persisted") is not True
            or full_book_acceptance.get("full_book_acceptance_complete") is not True
            or (blueprint_evidence.get("validation") or {}).get(
                "acceptance_allowed"
            ) is not True
        ):
            raise ReleaseValidationError(
                "Blueprint evidence is not a DeepSeek full-book accepted plan for this Brief."
            )
        for model_field in (
            "story_bible_model",
            "novel_plan_model",
        ):
            if not _is_deepseek_model(blueprint_source.get(model_field)):
                raise ReleaseValidationError(
                    f"Accepted Blueprint {model_field} must be DeepSeek."
                )
        if not _is_deepseek_model(workflow.get("effective_model")):
            raise ReleaseValidationError("Edition generation model must be DeepSeek.")

        planning_origin = "not_verified"
        if (str(run.get("idempotency_key", "")).startswith("r8-auto-")
                or any(key in blueprint_evidence for key in (
                    "autobook_contract_sha256", "planning_review", "chapter_repair",
                ))):
            # Hashes bind files to each other, but don't prove the latest accepted
            # chapter plans are precisely what the authorized reviewer examined.
            from scripts.r8_autobook import verify_autobook_origin

            try:
                planning_origin = verify_autobook_origin(source_path.parent, run)
            except (ValueError, RuntimeError, KeyError, TypeError, AttributeError,
                    IndexError, OSError, sqlite3.Error) as exc:
                raise ReleaseValidationError(
                    f"Cannot verify automatic planning authorization and review: {exc}"
                ) from exc

        exports = run.get("exports")
        required_exports = contract["required_exports"]
        if not isinstance(exports, dict) or not set(required_exports).issubset(exports):
            raise ReleaseValidationError("ZIP, DOCX, and EPUB exports are required.")
        export_paths = {}
        for export_format in required_exports:
            record = exports.get(export_format)
            if not isinstance(record, dict):
                raise ReleaseValidationError(f"Edition {export_format} export is invalid.")
            path = self._evidence_path(
                record.get("path"), label=f"Edition {export_format} export"
            )
            expected = record.get("sha256")
            if not isinstance(expected, str) or _SHA256.fullmatch(expected) is None:
                raise ReleaseValidationError(
                    f"Edition {export_format} export SHA-256 is invalid."
                )
            if self._sha256(path) != expected:
                raise ReleaseValidationError(
                    f"Edition {export_format} export SHA-256 does not match."
                )
            export_paths[export_format] = path

        blind = run.get("human_blind_review")
        if not isinstance(blind, dict) or blind.get("status") != "pending_reader":
            raise ReleaseValidationError("Frozen Edition blind-review packet is missing.")
        packet_path = self._evidence_path(
            blind.get("reader_packet_path"), label="Blind-review reader packet"
        )
        mapping_path = self._evidence_path(
            blind.get("organizer_mapping_path"), label="Blind-review organizer mapping"
        )
        if (
            self._sha256(packet_path) != blind.get("reader_packet_sha256")
            or self._sha256(mapping_path) != blind.get("organizer_mapping_sha256")
        ):
            raise ReleaseValidationError("Blind-review packet or mapping hash does not match.")
        mapping = self._json(mapping_path, "Blind-review organizer mapping")
        edition_id = str(edition["edition_id"])
        identity = mapping.get("edition")
        chapter_sources = identity.get("chapters") if isinstance(identity, dict) else None
        edition_snapshot_hash = mapping.get("edition_snapshot_sha256")
        canonical_identity_hash = hashlib.sha256(
            json.dumps(
                identity,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        if (
            mapping.get("blind_sample_id") != blind.get("blind_sample_id")
            or mapping.get("reader_packet_sha256") != blind.get("reader_packet_sha256")
            or not isinstance(identity, dict)
            or identity.get("edition_id") != edition_id
            or type(identity.get("chapter_count")) is not int
            or identity.get("chapter_count") != edition.get("chapter_count")
            or not isinstance(chapter_sources, list)
            or len(chapter_sources) != edition.get("chapter_count")
            or not isinstance(edition_snapshot_hash, str)
            or _SHA256.fullmatch(edition_snapshot_hash) is None
            or edition_snapshot_hash != canonical_identity_hash
        ):
            raise ReleaseValidationError("Blind-review mapping does not bind this Edition.")
        for chapter_number, chapter in enumerate(chapter_sources, start=1):
            if (
                not isinstance(chapter, dict)
                or type(chapter.get("chapter_number")) is not int
                or chapter.get("chapter_number") != chapter_number
                or not isinstance(chapter.get("content_sha256"), str)
                or _SHA256.fullmatch(chapter["content_sha256"]) is None
            ):
                raise ReleaseValidationError(
                    "Blind-review mapping must cover every Edition chapter in order."
                )
        from app.novel_exports.edition_blind_review import (
            EditionBlindReviewError, create_edition_blind_review_artifacts,
        )
        from app.release_engineering.edition_exports import validate_edition_exports

        # A self-consistent manifest can still leak internal notes or supply
        # pre-filled scores. Replay the same deterministic packet as the runner.
        book = validate_edition_exports(export_paths, run, identity)
        try:
            sample_id = blind.get("blind_sample_id")
            if not isinstance(sample_id, str) or not sample_id:
                raise ReleaseValidationError("Blind-review sample ID is missing.")
            _, expected_mapping = create_edition_blind_review_artifacts(book, sample_id=sample_id)
        except EditionBlindReviewError as exc:
            raise ReleaseValidationError("Cannot reproduce blind-review packet.") from exc
        if mapping != expected_mapping:
            raise ReleaseValidationError("Blind-review packet does not reproduce the frozen reader copy.")
        try:
            with zipfile.ZipFile(packet_path) as packet_archive:
                names = packet_archive.namelist()
                if len(names) != len(set(names)):
                    raise ReleaseValidationError(
                        "Blind-review packet contains duplicate files."
                    )
                packet_manifest = json.loads(
                    packet_archive.read("packet_manifest.json").decode("utf-8"),
                    object_pairs_hook=self._reject_duplicate_keys,
                )
                if not isinstance(packet_manifest, dict):
                    raise ReleaseValidationError(
                        "Blind-review packet manifest must be an object."
                    )
                files = packet_manifest.get("files")
                if (
                    packet_manifest.get("packet_version")
                    != "r8_full_book_blind_packet_v1"
                    or packet_manifest.get("sample_id")
                    != blind.get("blind_sample_id")
                    or type(packet_manifest.get("chapter_count")) is not int
                    or packet_manifest.get("chapter_count")
                    != edition.get("chapter_count")
                    or packet_manifest.get("protocol_version")
                    != "r8_full_book_quality_acceptance_v1"
                    or not isinstance(files, dict)
                    or set(names) != set(files) | {"packet_manifest.json"}
                ):
                    raise ReleaseValidationError(
                        "Blind-review packet manifest is inconsistent."
                    )
                for name, digest in files.items():
                    if (
                        not isinstance(name, str)
                        or not isinstance(digest, str)
                        or _SHA256.fullmatch(digest) is None
                        or hashlib.sha256(packet_archive.read(name)).hexdigest() != digest
                    ):
                        raise ReleaseValidationError(
                            "Blind-review packet file hash is invalid."
                        )
                actual_word_count = 0
                for chapter in chapter_sources:
                    chapter_path = f"chapters/{chapter['chapter_number']:06d}.txt"
                    chapter_bytes = packet_archive.read(chapter_path)
                    if (
                        chapter_path not in files
                        or hashlib.sha256(chapter_bytes).hexdigest()
                        != chapter["content_sha256"]
                    ):
                        raise ReleaseValidationError(
                            "Blind-review packet chapters do not match the frozen Edition."
                        )
                    actual_word_count += len(
                        re.sub(r"\s+", "", chapter_bytes.decode("utf-8"))
                    )
                if (
                    actual_word_count < minimum_words
                    or actual_word_count != review["accepted_word_count"]
                ):
                    raise ReleaseValidationError(
                        "Frozen Edition content word count differs from the Book Review."
                    )
        except ReleaseValidationError:
            raise
        except (OSError, KeyError, UnicodeDecodeError, ValueError, zipfile.BadZipFile) as exc:
            raise ReleaseValidationError("Blind-review packet is invalid.") from exc
        from app.release_engineering.edition_quality import verify_machine_review

        # Revised Editions preserve the parent orchestration binding. Their
        # replacement workflows live in the isolated snapshot beside the journal.
        if "revision_origin" in run:
            database = str(book_path.parent / "workflow_runs.db")
            novels = str(book_path.parent / "novels.db")
        else:
            binding = run.get("run_binding")
            paths = binding.get("storage_paths") if isinstance(binding, dict) else None
            database = paths.get("NOVELFORGE_WORKFLOW_DB_PATH") if isinstance(paths, dict) else None
            novels = paths.get("NOVELFORGE_NOVEL_DB_PATH") if isinstance(paths, dict) else None
        workflow_path = self._evidence_path(database, label="Accepted workflow database")
        novel_path = self._evidence_path(novels, label="Frozen Story State database")
        machine = verify_machine_review(workflow_path, book, run, self._reject_duplicate_keys,
                                        blueprint=blueprint_evidence, novel_path=novel_path)
        machine["planning_origin"] = planning_origin
        if machine["verified_auto_acceptances"] or "production_authorization" in run:
            self.verify_production_scope(book_path, run, blueprint_evidence, book)
        return edition_id, edition_snapshot_hash, blind, edition["chapter_count"], machine

    @staticmethod
    def verify_production_scope(path: Path, run: dict, blueprint: dict, book) -> None:
        """Replay the original authorization, including the non-autobook Edition runner."""
        from app.planner.constraints import dialogue_time_issue, opening_credit_violations
        from app.workflows.quality_evidence import MINIMUM_DIMENSION, MINIMUM_OVERALL
        from scripts.r8_blueprint_evidence import _load_sealed_edition_evidence

        if "planning_review" in blueprint:
            candidate = blueprint["planning_review"]["input_payload"]
            accepted = blueprint["full_book_acceptance"]
            if (candidate["book_brief"].get("target_word_count") != run["brief"]["target_word_count"]
                    or len(candidate["chapter_candidates"]) != book.chapter_count
                    or accepted.get("accepted_chapter_plan_count") != book.chapter_count
                    or accepted.get("accepted_story_arc_count") != len(candidate["arc_candidates"])):
                raise ReleaseValidationError("Frozen Brief target or full-book plan differs from the Edition.")
            # Historical provenance can be genuine while an earlier model
            # review missed a time conflict. Keep that record intact.
            if errors := opening_credit_violations(candidate["book_brief"], candidate.get("story_bible_candidate")):
                raise ReleaseValidationError(f"Planning credit conflict: {errors[0]}")
            for chapter in candidate["chapter_candidates"]:
                if issue := dialogue_time_issue(chapter["candidate"], candidate.get("story_bible_candidate")):
                    raise ReleaseValidationError(f"Planning dialogue time conflict: {issue}")
        try:
            binding = run["run_binding"]
            auth, workflow = run["production_authorization"], run["workflow"]
            plan = run["blueprint_source"]
            expected_scope = {
                "production_mode": "authorized_auto", "provider": "deepseek",
                "novel_id": book.novel_id, "profile": blueprint["profile"],
                "blueprint_run_id": blueprint["run_id"], "blueprint_evidence_sha256": plan["evidence_sha256"],
                "minimum_overall_score": MINIMUM_OVERALL, "minimum_dimension_score": MINIMUM_DIMENSION,
                "idempotency_key": run["idempotency_key"],
                **{k: workflow[k] for k in ("start_chapter_number", "end_chapter_number",
                                           "max_accepted_chapters", "max_chapter_attempts", "authorization_revision")},
            }
            expected_binding = {
                "novel_id": book.novel_id, "user_id": run["user_id"], "workflow": workflow,
                "project_revision": book.project_revision, "story_bible_revision": book.story_bible_revision,
                "novel_plan_revision": book.novel_plan_revision, "brief_sha256": plan["brief_sha256"],
                "blueprint_run_id": blueprint["run_id"], "blueprint_revision": blueprint["full_book_acceptance"]["revision"],
                "blueprint_evidence_sha256": plan["evidence_sha256"],
                "accepted_blueprint_model": blueprint["model_configuration"]["requested_model"],
                "story_bible_model": plan["story_bible_model"], "novel_plan_model": plan["novel_plan_model"],
            }
            if (_load_sealed_edition_evidence(path) != run or run["checkpoint_status"] != "completed"
                    or run["orchestration_terminal"]["status"] != "completed"
                    or run["profile"] != blueprint["profile"] or blueprint["novel_id"] != book.novel_id
                    or blueprint["user_id"] != run["user_id"] or plan["accepted_run_id"] != blueprint["run_id"]
                    or plan["accepted_run_revision"] != expected_binding["blueprint_revision"]
                    or any(binding[k] != v for k, v in expected_binding.items())
                    or workflow["production_mode"] != "authorized_auto" or auth["scope"] != expected_scope
                    or any(auth[k] != workflow[k] for k in (
                        "authorization_id", "authorization_revision", "authorization_expires_at",
                    ))):
                raise ValueError("Changed authorization or binding.")
        except (ValueError, KeyError, TypeError, RuntimeError, OSError) as exc:
            raise ReleaseValidationError("Edition checkpoint or production authorization scope differs.") from exc

    @staticmethod
    def _automation(run: dict, machine: dict) -> dict:
        """Keep human-supervised editions useful for reading without crediting them as automated."""
        reasons = []
        origin = machine["planning_origin"]
        if origin not in {"automatic", "automatic_recovered"}:
            reasons.append("planning_" + origin)
        if "revision_origin" in run or "book_revision" in run:
            reasons.append("revised_edition")
        attempts = machine["automatic_attempts"] or {}
        if run.get("reviewed_redrafts") or run.get("pending_redraft") or attempts.get("reviewed_redrafts"):
            reasons.append("reviewed_redraft")
        if machine["verified_auto_acceptances"] != run["edition"]["chapter_count"]:
            reasons.append("incomplete_auto_acceptances")
        recovered = bool(origin == "automatic_recovered" or run.get("state_recovery")
                         or attempts.get("balance_stops"))
        return {"verified": not reasons, "recovery_recorded": recovered, "blockers": reasons}

    def _automatic_baseline(self, path, run, contract, machine):
        """Verify the automatic original separately from any later reader-facing revisions."""
        if (not isinstance(run.get("revision_origin"), dict) or "sha256" not in run["revision_origin"]
                or machine["planning_origin"] not in {"automatic", "automatic_recovered"}):
            return None
        from app.release_engineering.edition_quality import verify_revision_link

        seen = {path}
        try:
            while "revision_origin" in run:
                origin = run["revision_origin"]
                name = origin["path"]
                if not isinstance(name, str) or not name or Path(name).name != name:
                    raise ValueError("Expected a sibling Edition checkpoint.")
                ref = {"path": str(path.parent / name), "sha256": origin["sha256"]}
                path = self._evidence_path(ref["path"], label="Parent Edition")
                if path in seen or path != Path(ref["path"]):
                    raise ValueError("Repeated or redirected parent Edition.")
                seen.add(path)
                parent = self._artifact_json(ref, label="Parent Edition")
                verify_revision_link(run, parent, path.parent)
                edition_id, snapshot, _, count, machine = self._validate_book_run(parent, contract, path)
                run = parent
        except (ValueError, KeyError, TypeError, AttributeError, IndexError, RuntimeError, OSError) as exc:
            raise ReleaseValidationError("Cannot verify revised_edition against its original automatic run.") from exc
        return {
            **self._automation(run, machine), "edition_id": edition_id,
            "edition_snapshot_sha256": snapshot, "chapter_count": count,
            "verified_auto_acceptances": machine["verified_auto_acceptances"],
            "subsequent_editions": len(seen) - 1,
        }

    def _replay_human_review(
        self,
        merged: dict[str, Any],
        *,
        edition_id: str,
        edition_snapshot_hash: str,
        blind: dict[str, Any],
        chapter_count: int,
    ) -> dict[str, Any]:
        rating = merged.get("human_rating")
        binding = merged.get("edition_binding")
        if not isinstance(rating, dict) or not isinstance(binding, dict):
            raise ReleaseValidationError("Independent human review evidence is incomplete.")
        dimensions = rating.get("dimensions")
        rating_canonical = json.dumps(
            rating,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        rating_hash = hashlib.sha256(rating_canonical).hexdigest()
        if (
            rating.get("schema_version") != "r8_full_book_human_rating_v1"
            or rating.get("protocol_version") != "r8_full_book_quality_acceptance_v1"
            or merged.get("protocol_version") != "r8_full_book_quality_acceptance_v1"
            or merged.get("numeric_threshold_met") is not True
            or merged.get("human_quality_status")
            != "numeric_threshold_met_pending_organizer_adjudication"
            or merged.get("release_decision") != "pending"
            or rating.get("read_complete") is not True
            or rating.get("independent_reader_attested") is not True
            or not isinstance(rating.get("reviewer_id"), str)
            or not rating["reviewer_id"].strip()
            or rating.get("sample_id") != blind.get("blind_sample_id")
            or binding.get("edition_id") != edition_id
            or binding.get("chapter_count") != chapter_count
            or binding.get("edition_snapshot_sha256") != edition_snapshot_hash
            or binding.get("reader_packet_sha256")
            != blind.get("reader_packet_sha256")
            or not isinstance(dimensions, dict)
            or set(dimensions) != _QUALITY_DIMENSIONS
            or len(_QUALITY_DIMENSIONS) < 1
            or type(rating.get("overall_score")) not in {int, float}
            or not math.isfinite(rating["overall_score"])
            or not 0 <= rating["overall_score"] <= 100
            or rating["overall_score"] < 80
            or any(
                type(dimensions[name]) not in {int, float}
                or not math.isfinite(dimensions[name])
                or not 0 <= dimensions[name] <= 100
                or dimensions[name] < 70
                for name in _QUALITY_DIMENSIONS
            )
            or not isinstance(rating.get("blocking_findings"), list)
            or type(merged.get("blocking_finding_count")) is not int
            or merged.get("blocking_finding_count")
            != len(rating.get("blocking_findings", []))
            or merged.get("human_rating_sha256") != rating_hash
        ):
            raise ReleaseValidationError(
                "Independent human review did not meet the frozen R8 thresholds."
            )
        # Recompute the merge from verified packet bytes. A coherent set of
        # hashes alone cannot establish that a quoted passage exists.
        from app.novel_exports.edition_blind_review import (
            EditionBlindReviewError, merge_edition_human_rating,
        )

        _, packet = self._artifact({
            "path": blind.get("reader_packet_path"), "sha256": blind.get("reader_packet_sha256"),
        }, label="Blind-review reader packet")
        mapping = self._artifact_json({
            "path": blind.get("organizer_mapping_path"), "sha256": blind.get("organizer_mapping_sha256"),
        }, label="Blind-review organizer mapping")
        try:
            replayed = merge_edition_human_rating(
                packet_bytes=packet, mapping=mapping, rating_payload=rating,
            )
        except EditionBlindReviewError as exc:
            raise ReleaseValidationError("Independent human review replay failed.") from exc
        if json.dumps(replayed, sort_keys=True) != json.dumps(merged, sort_keys=True):
            raise ReleaseValidationError("Independent human review replay differs from the merge.")
        return {
            "overall_score": rating["overall_score"],
            "minimum_dimension_score": min(dimensions.values()),
            "blocking_findings": len(rating["blocking_findings"]),
        }

    def _validate_human_review(
        self,
        merged: dict[str, Any],
        organizer: dict[str, Any],
        *,
        source_commit: str,
        edition_id: str,
        edition_snapshot_hash: str,
        blind: dict[str, Any],
        chapter_count: int,
    ) -> dict[str, Any]:
        summary = self._replay_human_review(
            merged, edition_id=edition_id, edition_snapshot_hash=edition_snapshot_hash,
            blind=blind, chapter_count=chapter_count,
        )
        expected_organizer = {
            "format": "novelforge-roadmap-human-review-verification",
            "format_version": 1,
            "roadmap": "2.1",
            "source_commit": source_commit,
            "edition_id": edition_id,
            "edition_snapshot_sha256": edition_snapshot_hash,
            "reader_packet_sha256": blind.get("reader_packet_sha256"),
            "human_rating_sha256": merged.get("human_rating_sha256"),
            "independent_reader_confirmed": True,
            "full_book_read_confirmed": True,
            "blocking_findings_adjudicated_clear": True,
            "result": "PASS",
        }
        # JSON numbers (1, 1.0) must not count as personal attestations.
        if json.dumps(organizer, sort_keys=True) != json.dumps(expected_organizer, sort_keys=True):
            raise ReleaseValidationError(
                "Organizer verification must independently clear the frozen review."
            )
        return {**summary, "organizer_verified": True}

    def _validate_engineering_evidence(
        self,
        *,
        migration: dict[str, Any],
        rollback: dict[str, Any],
        recovery: dict[str, Any],
        source_commit: str,
    ) -> None:
        from app.release_engineering.drill_source import backend_fingerprints

        fingerprints = backend_fingerprints(self.repo_root / "backend")
        snapshot = recovery.get("source_snapshot_sha256")
        if (not isinstance(snapshot, str) or not _SHA256.fullmatch(snapshot)
                or any(item.get("source_commit") != source_commit
                       or item.get("rehearsal_only") is not False
                       or any(item.get(key) != value for key, value in fingerprints.items())
                       or item.get("source_snapshot_sha256") != snapshot
                       for item in (migration, rollback, recovery))):
            raise ReleaseValidationError(
                "Migration, rollback, and recovery evidence must bind the release commit and snapshot."
            )
        self.validate_drill_results(migration, rollback, recovery)

    @staticmethod
    def validate_drill_results(migration: dict, rollback: dict, recovery: dict) -> None:
        """Shared by the offline drill and the release gate after source verification."""
        from pydantic import ValidationError

        from app.backup.schemas import BackupVerification
        from app.backup.service import BackupService
        from app.schema_migrations.contracts import AUTHORITIES
        from app.schema_migrations.schemas import SchemaMigrationStatus, SchemaUpgradeResult

        try:
            before = SchemaMigrationStatus.model_validate(migration.get("before"), strict=True)
            upgrade = SchemaUpgradeResult.model_validate(migration.get("upgrade"), strict=True)
            repeat = SchemaUpgradeResult.model_validate(migration.get("idempotent_repeat"), strict=True)
        except ValidationError as exc:
            raise ReleaseValidationError("Isolated schema migration evidence is incomplete.") from exc
        version = CURRENT_SCHEMA_VERSION
        expected = [(a.key, a.filename, version) for a in AUTHORITIES]
        changed = [row.authority for row in before.authorities if row.current_version < version]
        unchanged = [row.authority for row in before.authorities if row.current_version == version]
        if (
            migration.get("production_written") is not False
            or migration.get("source_files_unchanged") is not True
            or migration.get("existing_rows_preserved") is not True
            or before.ready or not changed
            or any(report.target_version != version or [
                (row.authority, row.database, row.target_version) for row in report.authorities
            ] != expected for report in (before, upgrade, repeat))
            or any(row.current_version > version or row.state not in (
                ("current",) if row.current_version == version else ("upgrade_required", "schema_incomplete")
            ) for row in before.authorities)
            or not upgrade.backup_id.strip() or repeat.backup_id != upgrade.backup_id
            or upgrade.upgraded != changed or upgrade.already_current != unchanged
            or repeat.upgraded or repeat.already_current != [a.key for a in AUTHORITIES]
            or repeat.authorities != upgrade.authorities
            or any(row.state != "current" or row.current_version != version
                   or not row.contract_valid or not row.ledger_valid for row in upgrade.authorities)
        ):
            raise ReleaseValidationError("Isolated schema migration evidence did not pass.")
        try:
            original = SchemaMigrationStatus.model_validate(rollback.get("original_versions"), strict=True)
            backup = BackupVerification.model_validate(rollback.get("backup_reverified"), strict=True)
        except ValidationError as exc:
            raise ReleaseValidationError("Isolated rollback evidence is incomplete.") from exc
        base_files = len(BackupService.SQLITE_FILES) + len(BackupService.FAISS_FILES)
        if (
            rollback.get("production_written") is not False
            or rollback.get("source_files_unchanged") is not True
            or rollback.get("dry_run") is not False
            or type(rollback.get("restored_files")) is not int
            or rollback["restored_files"] != backup.checked_files
            or backup.checked_files not in (base_files, base_files + 1)
            or rollback.get("manifest_hashes_equal") is not True
            or rollback.get("rebuild_required") != []
            or not {"valid", "rebuild_required"} <= backup.model_fields_set
            or not backup.valid or backup.rebuild_required
            or backup.backup_id != upgrade.backup_id or rollback.get("backup_id") != upgrade.backup_id
            or original != before
        ):
            raise ReleaseValidationError("Isolated rollback evidence did not pass.")
        if (
            recovery.get("result") != "PASS"
            or recovery.get("production_written") is not False
            or recovery.get("source_files_unchanged") is not True
            or any(type(recovery.get(field)) is not int or recovery[field] != count
                   for field, count in (
                       ("schema_target", version), ("text_model_calls", 0),
                       ("legacy_backup_files", backup.checked_files),
                       ("source_files", base_files + 1), ("current_backup_files", base_files + 1),
                   ))
            or not isinstance(recovery.get("restored_blueprint_run_id"), str)
            or not recovery["restored_blueprint_run_id"].strip()
            or recovery.get("restored_runtime_stopped") is not True
        ):
            raise ReleaseValidationError("Isolated recovery evidence did not pass safely.")

    def _replay_continuity_audits(self, paths: list[str], checked: dict) -> list[dict]:
        from scripts.audit_edition_continuity_deepseek import reader_chapters, replay_audit

        chapters = reader_chapters(self, checked)
        reports = []
        responses = set()
        for name in paths:
            label = "Continuity audit"
            path = self._evidence_path(name, label=label)
            ref = {"path": path.relative_to(self.evidence_root).as_posix(), "sha256": self._sha256(path)}
            record = self._artifact_json(ref, label=label)
            try:
                summary = replay_audit(record, checked, chapters)
            except (ValueError, TypeError, KeyError) as exc:
                raise ReleaseValidationError("Continuity audit cannot be replayed against this Edition.") from exc
            if summary["raw_content_sha256"] in responses:
                raise ReleaseValidationError("Repeated continuity audit response.")
            responses.add(summary["raw_content_sha256"])
            reports.append({"record": ref, **summary})
        return reports

    def check_book(
        self, book_run: str, *, merged_review: str | None = None, continuity_audits: list[str] | None = None,
    ) -> dict[str, Any]:
        """Offline book and optional rating checks, without certifying a reader or release."""
        contract = self._readiness_contract()
        label = "Brief-to-Edition run"
        path = self._evidence_path(book_run, label=label)
        reference = {"path": path.relative_to(self.evidence_root).as_posix(),
                     "sha256": self._sha256(path)}
        run = self._artifact_json(reference, label=label)
        edition_id, snapshot_hash, blind, chapter_count, machine = self._validate_book_run(run, contract, path)
        result = {
            "result": "ok", "scope": "book_only", "roadmap": "2.1",
            "book_run": reference, "edition_id": edition_id,
            "edition_snapshot_sha256": snapshot_hash,
            "chapter_count": chapter_count,
            "word_count": run["book_review"]["accepted_word_count"],
            "exports": sorted(contract["required_exports"]),
            "reader_packet_sha256": blind["reader_packet_sha256"],
            "machine_review": machine,
            "automation": self._automation(run, machine),
            "human_review": "not_evaluated", "release_decision": "pending",
        }
        result["automatic_baseline"] = self._automatic_baseline(path, run, contract, machine)
        if continuity_audits:
            result["continuity_audits"] = self._replay_continuity_audits(continuity_audits, result)
        if merged_review is not None:
            label = "Merged blind review"
            path = self._evidence_path(merged_review, label=label)
            ref = {"path": path.relative_to(self.evidence_root).as_posix(), "sha256": self._sha256(path)}
            merged = self._artifact_json(ref, label=label)
            summary = self._replay_human_review(
                merged, edition_id=edition_id, edition_snapshot_hash=snapshot_hash,
                blind=blind, chapter_count=chapter_count,
            )
            result.update(scope="book_and_rating", merged_review=ref, human_review={
                **summary, "human_rating_sha256": merged["human_rating_sha256"],
                "status": merged["human_quality_status"], "organizer_verified": False,
            })
        return result

    def assemble_manifest(
        self, *, source_commit: str, book_run: str, drill_dir: str,
        merged_review: str | None = None,
        organizer_verification: str | None = None,
        release: str,
    ) -> dict[str, Any]:
        """Publish a new, fully checked manifest, never fabricate or overwrite evidence."""
        contract = self._readiness_contract()
        output = self.evidence_root / _MANIFEST
        if output.exists() or output.is_symlink():
            raise ReleaseValidationError("Acceptance manifest already exists. Refusing to overwrite it.")
        if not drill_dir.strip():
            raise ReleaseValidationError("Provide the isolated drill directory.")
        drill = Path(drill_dir)
        if (merged_review is None) != (organizer_verification is None):
            raise ReleaseValidationError(
                "Optional human feedback requires both the merged review and organizer verification."
            )
        files = {
            "book_run": book_run,
            "migration": str(drill / "migration.json"),
            "rollback": str(drill / "rollback.json"),
            "recovery": str(drill / "result.json"),
            "release": release,
        }
        if merged_review is not None and organizer_verification is not None:
            files["merged_review"] = merged_review
            files["organizer_verification"] = organizer_verification
        paths = {}
        missing = []
        for key, name in files.items():
            try:
                paths[key] = self._evidence_path(name, label=key)
            except ReleaseValidationError:
                missing.append(key)
        if missing:
            raise ReleaseValidationError("Missing or invalid isolated evidence: " + ", ".join(missing))
        if len(set(paths.values())) != len(files):
            raise ReleaseValidationError("Each evidence record needs a distinct file.")
        refs = {k: {"path": p.relative_to(self.evidence_root).as_posix(), "sha256": self._sha256(p)}
                for k, p in paths.items()}
        human_review = (
            {
                "status": "provided",
                "merged_review": refs["merged_review"],
                "organizer_verification": refs["organizer_verification"],
            }
            if merged_review is not None
            else {"status": "waived_by_user", "waiver": "project_owner_opt_out"}
        )
        manifest = {
            "format": "novelforge-roadmap-completion-evidence", "format_version": 2,
            "roadmap": "2.1", "source_commit": source_commit, "book_run": refs["book_run"],
            "human_review": human_review,
            "engineering": {k: refs[k] for k in ("migration", "rollback", "recovery")},
            "release": refs["release"],
        }
        self._verify_manifest(manifest, contract)
        # The hosted release lookup may take time. Recheck the references before
        # publishing so a concurrent evidence update cannot silently replace them.
        for key, ref in refs.items():
            self._artifact(ref, label=key)
        encoded = (json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode()
        try:
            with tempfile.TemporaryDirectory(dir=self.evidence_root, prefix=".roadmap-") as directory:
                temporary = Path(directory) / _MANIFEST
                temporary.write_bytes(encoded)
                os.link(temporary, output)
        except FileExistsError as exc:
            raise ReleaseValidationError("Acceptance manifest already exists. Refusing to overwrite it.") from exc
        except OSError as exc:
            raise ReleaseValidationError("Unable to publish the acceptance manifest atomically.") from exc
        return {"result": "assembled", "path": _MANIFEST, "sha256": hashlib.sha256(encoded).hexdigest(),
                "source_commit": source_commit}

    def go_no_go(self) -> dict[str, Any]:
        contract = self._readiness_contract()
        if not self.evidence_root.is_dir():
            raise ReleaseValidationError("Isolated evidence root is unavailable.")
        manifest_path = self._evidence_path(
            _MANIFEST, label="Roadmap 2.1 acceptance manifest"
        )
        manifest = self._json(manifest_path, "Roadmap 2.1 acceptance manifest")
        return self._verify_manifest(manifest, contract)

    def _verify_manifest(self, manifest: dict[str, Any], contract: dict[str, Any]) -> dict[str, Any]:
        if (
            manifest.get("format") != "novelforge-roadmap-completion-evidence"
            or type(manifest.get("format_version")) is not int or manifest["format_version"] != 2
            or manifest.get("roadmap") != "2.1"
            or set(manifest)
            != {
                "format",
                "format_version",
                "roadmap",
                "source_commit",
                "book_run",
                "human_review",
                "engineering",
                "release",
            }
        ):
            raise ReleaseValidationError("Roadmap 2.1 acceptance manifest is invalid.")
        source_commit = manifest.get("source_commit")
        if not isinstance(source_commit, str) or _COMMIT.fullmatch(source_commit) is None:
            raise ReleaseValidationError("Roadmap evidence requires a full source commit SHA.")

        version = self._clean_tagged_version(source_commit)

        run = self._artifact_json(manifest.get("book_run"), label="Brief-to-Edition run")
        path = self._evidence_path(manifest["book_run"]["path"], label="Brief-to-Edition run")
        edition_id, snapshot_hash, blind, chapter_count, machine = self._validate_book_run(run, contract, path)
        automation = self._automation(run, machine)
        baseline = self._automatic_baseline(path, run, contract, machine)
        if not automation["verified"] and not (baseline and baseline["verified"]):
            raise ReleaseValidationError(
                "Missing verified automatic Brief-to-Edition evidence: " + ", ".join(automation["blockers"])
            )
        review_inputs = manifest.get("human_review")
        if not isinstance(review_inputs, dict):
            raise ReleaseValidationError("Human review status is missing.")
        if review_inputs == {
            "status": "waived_by_user",
            "waiver": "project_owner_opt_out",
        }:
            human = {
                "status": "waived_by_user",
                "evaluated": False,
                "waiver": "project_owner_opt_out",
            }
        elif set(review_inputs) == {
            "status", "merged_review", "organizer_verification",
        } and review_inputs.get("status") == "provided":
            merged = self._artifact_json(
                review_inputs["merged_review"], label="Merged blind review"
            )
            organizer = self._artifact_json(
                review_inputs["organizer_verification"], label="Organizer verification"
            )
            human = self._validate_human_review(
                merged,
                organizer,
                source_commit=source_commit,
                edition_id=edition_id,
                edition_snapshot_hash=snapshot_hash,
                blind=blind,
                chapter_count=chapter_count,
            )
            human["status"] = "provided"
            human["evaluated"] = True
        else:
            raise ReleaseValidationError("Human review status or optional feedback references are invalid.")

        engineering = manifest.get("engineering")
        if not isinstance(engineering, dict) or set(engineering) != {
            "migration",
            "rollback",
            "recovery",
        }:
            raise ReleaseValidationError("Migration/rollback/recovery evidence is incomplete.")
        migration = self._artifact_json(engineering["migration"], label="Migration evidence")
        rollback = self._artifact_json(engineering["rollback"], label="Rollback evidence")
        recovery = self._artifact_json(engineering["recovery"], label="Recovery evidence")
        self._validate_engineering_evidence(
            migration=migration,
            rollback=rollback,
            recovery=recovery,
            source_commit=source_commit,
        )

        release = self._artifact_json(
            manifest.get("release"), label="Hosted release evidence"
        )
        hosted_release = self._validate_hosted_release(
            release=release,
            version=version,
            source_commit=source_commit,
        )
        self._clean_tagged_version(source_commit)
        return {
            "result": "ok",
            "roadmap": "2.1",
            "version": version,
            "commit": source_commit,
            "decision": "go",
            "brief_to_edition": {
                "edition_id": edition_id,
                "word_count": run["book_review"]["accepted_word_count"],
                "chapter_count": run["edition"]["chapter_count"],
                "provider": run["workflow"]["provider"],
                "exports": sorted(contract["required_exports"]),
            },
            "machine_review": machine,
            "automation": automation,
            "automatic_baseline": baseline,
            "human_review": human,
            "migration_rollback_recovery": "PASS",
            "hosted_release": {"result": "PASS", **hosted_release},
        }
