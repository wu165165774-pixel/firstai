"""Read-only preflight binding an isolated Edition run to accepted evidence.

Keep this module free of application imports: rejection must precede storage
initialization, SDK clients, model requests, and output creation.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Mapping
from uuid import UUID

from scripts.r8_edition_resume import validate_provider_recovery_checkpoint

from .r8_fixed_brief_policy import BOOK_PROFILES


def _is_deepseek_model(model: str) -> bool:
    basename = model.strip().lower().rsplit("/", 1)[-1]
    return bool(re.fullmatch(r"deepseek(?:-[a-z0-9._-]+)?", basename)) and not any(
        marker in basename for marker in ("qwen", "distill", "llama")
    )


def validate_isolated_workspace(root: Path, data_parent: Path) -> Path:
    """Resolve only an explicit r8_ subtree, never a production data root."""
    if not root.is_absolute() or not data_parent.is_absolute():
        raise ValueError("Use absolute workspace and data-parent paths.")
    if data_parent.resolve() != data_parent or not data_parent.is_dir():
        raise ValueError("Data parent must exist without symbolic links.")
    try:
        parts = root.relative_to(data_parent).parts
    except ValueError as exc:
        raise ValueError("Workspace must stay inside its explicit data parent.") from exc
    if (not parts or not re.fullmatch(r"r8_[a-z0-9_]+", parts[0])
            or any(not re.fullmatch(r"[a-z0-9_]+", part) for part in parts[1:])):
        raise ValueError("Use a dedicated r8_ workspace and safe subdirectories.")
    current = data_parent
    for part in parts:
        current /= part
        if current.resolve() != current or not current.is_dir():
            raise ValueError("Workspace components must exist without symbolic links.")
    return current


def validate_current_brief_against_frozen_source(
    current: Mapping, frozen: Mapping, expected_snapshot_sha256: str,
) -> dict:
    """Keep the frozen hash authoritative without treating a touch as an edit.

    Accepting planning can update Project.updated_at without changing its
    revision or author intent. All other fields (including IDs, source
    revision and derived readiness) must still match exactly.
    """
    def digest(value: Mapping) -> str:
        raw = json.dumps(dict(value), ensure_ascii=False, sort_keys=True,
                         separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()

    frozen_hash = digest(frozen)
    if frozen_hash != expected_snapshot_sha256:
        raise RuntimeError("Frozen Blueprint Brief SHA-256 does not match its evidence")
    if current.keys() != frozen.keys() or (
        {key: value for key, value in current.items() if key != "updated_at"}
        != {key: value for key, value in frozen.items() if key != "updated_at"}
    ):
        raise RuntimeError("Current Book Brief content or source revision differs from frozen Blueprint")
    return {
        "frozen_snapshot_sha256": frozen_hash,
        "current_projection_sha256": digest(current),
        "non_content_updated_at_differs": current.get("updated_at") != frozen.get("updated_at"),
    }


def load_blueprint_evidence(env: Mapping[str, str]) -> dict:
    root = Path(env["R8_ISOLATED_DATA_ROOT"]).resolve()
    source = env.get("R8_BRIEF_TO_EDITION_BLUEPRINT_EVIDENCE", "").strip()
    if not source:
        raise RuntimeError("explicit Blueprint evidence is required")
    path = Path(source).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise RuntimeError("Blueprint evidence must be a file inside the isolated root")
    raw = path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    if digest != env.get("R8_BRIEF_TO_EDITION_BLUEPRINT_EVIDENCE_SHA256", ""):
        raise RuntimeError("Blueprint evidence SHA-256 mismatch")
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise RuntimeError("Blueprint evidence must be an object")
    profile = value.get("profile")
    if not isinstance(profile, str) or profile not in BOOK_PROFILES:
        raise RuntimeError("Blueprint evidence requires a supported fixed Book Brief profile or custom")
    for field in ("novel_id", "run_id"):
        try:
            UUID(value[field])
        except (KeyError, ValueError, TypeError, AttributeError) as exc:
            raise RuntimeError(f"Blueprint evidence requires a valid {field} UUID") from exc
    user = value.get("user_id")
    if not isinstance(user, str) or not user.strip() or len(user) > 128:
        raise RuntimeError("Blueprint evidence requires its recorded user_id")
    for field, variable in (
        ("novel_id", "R8_BRIEF_TO_EDITION_NOVEL_ID"),
        ("user_id", "R8_BRIEF_TO_EDITION_USER_ID"),
        ("run_id", "R8_BRIEF_TO_EDITION_BLUEPRINT_RUN_ID"),
    ):
        if env.get(variable) != value[field]:
            raise RuntimeError(f"Edition {field} does not match Blueprint evidence")
    configuration = value.get("model_configuration") or {}
    model = str(configuration.get("requested_model") or "").lower()
    if (
        configuration.get("provider") != "deepseek"
        or not _is_deepseek_model(model)
        or env.get("DEEPSEEK_ONLY", "").lower() not in {"1", "true", "yes", "on"}
        or env.get("QWEN_CHAT_ENABLED", "").lower() not in {"0", "false", "no", "off"}
        or env.get("R8_BRIEF_TO_EDITION_PROVIDER", "").strip().lower() != "deepseek"
    ):
        raise RuntimeError("Blueprint evidence must record a DeepSeek text model")
    requested_model = env.get("R8_BRIEF_TO_EDITION_MODEL", "").strip()
    if requested_model and not _is_deepseek_model(requested_model):
        raise RuntimeError("Edition model must be a DeepSeek text model")
    accepted = value.get("full_book_acceptance") or {}
    if (
        accepted.get("status") != "accepted"
        or accepted.get("authoritative_persisted") is not True
        or accepted.get("full_book_acceptance_complete") is not True
        or any(type(accepted.get(field)) is not int or accepted[field] < 1 for field in (
            "revision", "accepted_story_arc_count", "accepted_chapter_plan_count",
        ))
        or (value.get("validation") or {}).get("acceptance_allowed") is not True
    ):
        raise RuntimeError("Blueprint evidence does not record complete full-book acceptance")
    name = value.get("blueprint_db_name", "")
    if not isinstance(name, str) or not re.fullmatch(r"blueprint_runs(?:_\d{8}T\d{6})?\.db", name):
        raise RuntimeError("Blueprint evidence requires its isolated database name")
    expected_db = (root / name).resolve()
    actual_db = Path(env["NOVELFORGE_BLUEPRINT_DB_PATH"]).resolve()
    if not expected_db.is_relative_to(root) or actual_db != expected_db or not actual_db.is_file():
        raise RuntimeError("Blueprint database does not match source evidence")
    if not re.fullmatch(r"[0-9a-f]{64}", str(value.get("source_brief_sha256", ""))):
        raise RuntimeError("Blueprint evidence requires its frozen Brief hash")
    output = Path(env["R8_BRIEF_TO_EDITION_EVIDENCE_OUTPUT"]).resolve()
    resume = env.get("R8_BRIEF_TO_EDITION_RESUME_EXISTING", "").lower() in {
        "1", "true", "yes", "on",
    }
    if not output.is_relative_to(root):
        raise RuntimeError("Edition evidence must stay inside the isolated root")
    if output.exists() != resume or (output.exists() and not output.is_file()):
        raise RuntimeError(
            "Edition evidence must be new for a fresh run and an existing file for resume"
        )
    for variable in (
        "NOVELFORGE_NOVEL_DB_PATH", "NOVELFORGE_WORKFLOW_DB_PATH",
        "NOVELFORGE_TEMPORAL_GRAPH_DB_PATH", "MEMORY_DB_PATH",
        "EXTERNAL_KNOWLEDGE_DB_PATH",
    ):
        if not Path(env[variable]).resolve().is_file():
            raise RuntimeError(f"isolated database is missing: {variable}")
    if not Path(env["FAISS_INDEX_DIR"]).resolve().is_dir():
        raise RuntimeError("isolated vector index is missing")
    return {"path": str(path), "sha256": digest, "evidence": value}


def _load_sealed_edition_evidence(
    path: str | Path,
    *,
    expected_binding: dict | None = None,
) -> dict:
    """Validate the shared seal without granting permission to resume."""

    output = Path(path).resolve()
    try:
        value = json.loads(output.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError("Edition resume evidence is unreadable or invalid JSON") from exc
    if not isinstance(value, dict) or value.get("schema_version") != 2:
        raise RuntimeError("Edition resume requires schema-version-2 evidence")
    checkpoint_payload = {
        key: item for key, item in value.items() if key != "checkpoint_sha256"
    }
    checkpoint_digest = hashlib.sha256(
        json.dumps(
            checkpoint_payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    if value.get("checkpoint_sha256") != checkpoint_digest:
        raise RuntimeError("Edition resume evidence checkpoint SHA-256 mismatch")
    binding = value.get("run_binding")
    if not isinstance(binding, dict) or (
        expected_binding is not None and binding != expected_binding
    ):
        raise RuntimeError("Edition resume evidence does not match the current run binding")
    expected_digest = hashlib.sha256(
        json.dumps(
            binding,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    if value.get("run_binding_sha256") != expected_digest:
        raise RuntimeError("Edition resume evidence binding digest is invalid")
    for field in ("events", "chapter_runs", "accepted_chapters", "exports"):
        expected_type = dict if field == "exports" else list
        if not isinstance(value.get(field), expected_type):
            raise RuntimeError(f"Edition resume evidence has invalid {field}")
    if not isinstance(value.get("idempotency_key"), str) or not value["idempotency_key"].strip():
        raise RuntimeError("Edition resume evidence has no stable idempotency key")
    orchestration_id = value.get("orchestration_id")
    if orchestration_id is not None and not isinstance(orchestration_id, str):
        raise RuntimeError("Edition resume evidence has an invalid orchestration ID")
    return value


def load_edition_resume_evidence(
    path: str | Path, *, expected_binding: dict | None = None,
) -> dict:
    """Ordinary resume remains strictly nonterminal and exact-source bound."""
    value = _load_sealed_edition_evidence(path, expected_binding=expected_binding)
    if value.get("result") is not None or value.get("finished_at") is not None:
        raise RuntimeError("Terminal Edition evidence cannot be resumed")
    checkpoint_status = value.get("checkpoint_status")
    pending_provider_recovery = value.get("pending_provider_recovery")
    if checkpoint_status == "waiting_for_provider_recovery":
        validate_provider_recovery_checkpoint(pending_provider_recovery)
        if (
            not isinstance(value.get("terminal_error"), str)
            or not value["terminal_error"].strip()
        ):
            raise RuntimeError("Edition provider recovery error is missing")
    elif pending_provider_recovery is not None:
        raise RuntimeError("Edition provider recovery checkpoint status is inconsistent")
    return value


def load_edition_terminal_recovery_source(
    root: Path, path: Path, *, expected_sha256: str, output: Path, confirm: bool,
) -> dict:
    """Read a blocked parent only for an explicit, create-only derived recovery.

    No terminal exemption is exposed on the ordinary resume loader. The output
    is content-addressed so copies of one parent cannot create competing forks.
    """
    if confirm is not True or not re.fullmatch(r"[0-9a-f]{64}", expected_sha256):
        raise RuntimeError("Terminal recovery requires confirmation and the parent SHA-256")
    for candidate in (path, output):
        if not candidate.is_absolute() or not candidate.is_relative_to(root):
            raise RuntimeError("Recovery paths must stay inside the isolated root")
        current = root
        for part in candidate.relative_to(root).parts:
            current /= part
            if current.is_symlink() or current.resolve() != current:
                raise RuntimeError("Recovery paths must not contain links")
    if output != root / "evidence" / f"edition_recovered_{expected_sha256}.json":
        raise RuntimeError("Recovery output must use the content-addressed parent filename")
    if output.exists():
        raise RuntimeError("Recovery output already exists; use ordinary resume")
    if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != expected_sha256:
        raise RuntimeError("Terminal recovery parent SHA-256 mismatch")
    value = _load_sealed_edition_evidence(path)
    # Older derived checkpoints used setdefault on an existing null result.
    # Require the independently recorded terminal failure and exact last
    # freeze event. Never change a sealed parent or allow an ordinary resume.
    terminal = value.get("orchestration_terminal")
    events = value.get("events")
    last = events[-1] if isinstance(events, list) and events else None
    legacy_failure = (
        "result" in value and value["result"] is None
        and isinstance(value.get("state_recovery"), dict)
        and isinstance(terminal, dict) and terminal.get("status") == "failed"
        and bool(terminal.get("error")) and terminal["error"] == value.get("terminal_error")
        and isinstance(last, dict) and last.get("stage") == "edition_freeze_blocked"
        and last.get("orchestration_status") == "failed"
        and "runner_result" in last and last["runner_result"] is None
        and last.get("blockers") == ["orchestration_failed"]
    )
    if ((value.get("result") != "blocked" and not legacy_failure)
            or value.get("checkpoint_status") != "terminal_blocked"
            or not value.get("finished_at") or not value.get("orchestration_id")
            or value.get("edition") is not None or value.get("exports")):
        raise RuntimeError("Recovery requires blocked terminal evidence without an Edition")
    return value


def save_edition_evidence(
    path: str | Path,
    evidence: dict,
    *,
    create_only: bool,
) -> None:
    """Durably create or atomically replace a single evidence checkpoint."""

    output = Path(path)
    output.parent.mkdir(parents=True, exist_ok=True)
    checkpoint_payload = {
        key: item for key, item in evidence.items() if key != "checkpoint_sha256"
    }
    evidence["checkpoint_sha256"] = hashlib.sha256(
        json.dumps(
            checkpoint_payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    serialized = json.dumps(evidence, ensure_ascii=False, indent=2, sort_keys=True)
    if create_only:
        temporary = output.with_name(
            f"{output.name}.tmp.{os.getpid()}.{uuid.uuid4().hex}"
        )
        try:
            with temporary.open("x", encoding="utf-8", newline="\n") as handle:
                handle.write(serialized)
                handle.flush()
                os.fsync(handle.fileno())
            os.link(temporary, output)
        finally:
            temporary.unlink(missing_ok=True)
        return

    temporary = output.with_name(f"{output.name}.tmp.{os.getpid()}.{uuid.uuid4().hex}")
    try:
        with temporary.open("x", encoding="utf-8", newline="\n") as handle:
            handle.write(serialized)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, output)
    finally:
        temporary.unlink(missing_ok=True)


@contextmanager
def edition_evidence_lock(path: str | Path) -> Iterator[None]:
    """Prevent two runner processes from advancing the same evidence file."""

    lock_path = Path(path).with_name(f"{Path(path).name}.lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    handle = lock_path.open("a+b")
    locked = False
    try:
        if os.name == "nt":
            import msvcrt

            try:
                # Reading an already locked byte raises PermissionError on
                # Windows before locking() can report the expected conflict.
                if os.fstat(handle.fileno()).st_size == 0:
                    handle.write(b"0")
                    handle.flush()
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise RuntimeError("Edition evidence is already being advanced") from exc
            locked = True
        else:
            import fcntl

            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise RuntimeError("Edition evidence is already being advanced") from exc
            locked = True
        yield
    finally:
        if locked:
            if os.name == "nt":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()
