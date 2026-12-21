"""Run an isolated fixed Book Brief profile through a full Edition.

The accepted Blueprint is copied into an isolated Novel database before this
script is started.  Workflow, Memory, Temporal Graph and FAISS paths must also
point at isolated locations.  The script intentionally keeps every chapter
candidate/acceptance/review/export checkpoint in one JSON evidence file.

This is an operational R8 evidence runner, not a production migration tool.
It does not change the source database and it never performs reader-device or
complex publication-template validation.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sys
import traceback
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from scripts.r8_blueprint_evidence import validate_isolated_workspace


def _require_isolated_paths() -> None:
    root_value = os.getenv("R8_ISOLATED_DATA_ROOT", "").strip()
    if not root_value:
        raise RuntimeError("R8_ISOLATED_DATA_ROOT is required")
    root_candidate = Path(root_value)
    if not root_candidate.is_absolute():
        raise RuntimeError("R8_ISOLATED_DATA_ROOT must be an absolute path")
    root = validate_isolated_workspace(
        root_candidate, Path(os.getenv("R8_ISOLATED_DATA_PARENT", "/app/data")),
    )
    path_variables = {
        "NOVELFORGE_NOVEL_DB_PATH": "novel database",
        "NOVELFORGE_BLUEPRINT_DB_PATH": "blueprint database",
        "NOVELFORGE_WORKFLOW_DB_PATH": "workflow database",
        "NOVELFORGE_TEMPORAL_GRAPH_DB_PATH": "temporal graph database",
        "MEMORY_DB_PATH": "memory database",
        "EXTERNAL_KNOWLEDGE_DB_PATH": "external knowledge database",
        "FAISS_INDEX_DIR": "FAISS index directory",
        "R8_BRIEF_TO_EDITION_EVIDENCE_OUTPUT": "evidence output",
    }
    for variable, label in path_variables.items():
        value = os.getenv(variable, "").strip()
        if not value:
            raise RuntimeError(f"{variable} is required for isolated execution")
        resolved = Path(value).resolve()
        try:
            resolved.relative_to(root)
        except ValueError as exc:
            raise RuntimeError(
                f"{label} must stay under R8_ISOLATED_DATA_ROOT: {resolved}"
            ) from exc


_require_isolated_paths()

from app.orchestrator.projections import inspect_projections
from scripts import r8_blueprint_evidence as blueprint_evidence_module
from scripts import r8_edition_resume as edition_resume_module
from scripts import r8_edition_state_recovery as state_recovery_module
from scripts import r8_fixed_brief_policy as fixed_brief_policy_module
from scripts.r8_blueprint_evidence import (
    edition_evidence_lock,
    load_blueprint_evidence,
    load_edition_resume_evidence,
    load_edition_terminal_recovery_source,
    save_edition_evidence,
    validate_current_brief_against_frozen_source,
)
from scripts.r8_edition_resume import (
    advance_after_workflow,
    append_once,
    assert_orchestration_binding,
    chapter_generation_attempt_count,
    consume_provider_recovery_checkpoint_after_retry,
    edition_freeze_blockers,
    mark_provider_recovery_pending,
    nonretryable_workflow_blocker,
    provider_recovery_checkpoint,
    require_authorized_auto_acceptance,
    validate_isolated_production_authorization,
    workflow_result_payload,
    write_export_once,
)
from scripts.r8_fixed_brief_policy import (
    BOOK_PROFILES,
    build_edition_instruction,
    build_edition_policy_metadata,
)
from app.workflows.attempts import balance_stop
from scripts.r8_edition_state_recovery import (
    consume_redraft,
    derive_recovery_checkpoint,
    validate_recorded_acceptances,
)

SOURCE_BINDING = load_blueprint_evidence(os.environ)
SOURCE_BLUEPRINT_EVIDENCE = SOURCE_BINDING["evidence"]
PROFILE = str(SOURCE_BLUEPRINT_EVIDENCE["profile"]).strip().lower()
if PROFILE not in BOOK_PROFILES:
    raise RuntimeError("accepted Blueprint evidence has an unsupported profile")


def _stamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sha256(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _runner_sha256() -> str:
    supplied = os.getenv("R8_BRIEF_TO_EDITION_RUNNER_SHA256", "").strip().lower()
    if supplied:
        if len(supplied) != 64 or any(char not in "0123456789abcdef" for char in supplied):
            raise RuntimeError("R8 Edition runner SHA-256 is invalid")
        return supplied
    source = Path(__file__)
    if not source.is_file():
        raise RuntimeError("runner SHA-256 must be supplied when executing from stdin")
    return _sha256(source.read_bytes())


def _module_sha256(module: Any) -> str:
    source = Path(str(getattr(module, "__file__", "")))
    if not source.is_file():
        raise RuntimeError(f"cannot bind resume helper source: {source}")
    return _sha256(source.read_bytes())


OUTPUT = Path(os.environ["R8_BRIEF_TO_EDITION_EVIDENCE_OUTPUT"])
NOVEL_ID = SOURCE_BLUEPRINT_EVIDENCE["novel_id"]
EXPECTED_USER_ID = SOURCE_BLUEPRINT_EVIDENCE["user_id"]
BLUEPRINT_RUN_ID = SOURCE_BLUEPRINT_EVIDENCE["run_id"]
MAX_CHAPTER_ATTEMPTS = max(
    int(os.getenv("R8_BRIEF_TO_EDITION_MAX_CHAPTER_ATTEMPTS", "3")),
    1,
)
MAX_ACCEPTED_CHAPTERS = max(
    int(os.getenv("R8_BRIEF_TO_EDITION_MAX_ACCEPTED_CHAPTERS", "0")),
    0,
)


def _optional_chapter_number(name: str) -> int | None:
    raw = os.getenv(name, "").strip()
    if not raw:
        return None
    value = int(raw)
    if value < 1:
        raise ValueError(f"{name} must be at least 1")
    return value


START_CHAPTER_NUMBER = _optional_chapter_number(
    "R8_BRIEF_TO_EDITION_START_CHAPTER_NUMBER"
)
END_CHAPTER_NUMBER = _optional_chapter_number(
    "R8_BRIEF_TO_EDITION_END_CHAPTER_NUMBER"
)
if (
    START_CHAPTER_NUMBER is not None
    and END_CHAPTER_NUMBER is not None
    and START_CHAPTER_NUMBER > END_CHAPTER_NUMBER
):
    raise ValueError("Brief-to-Edition chapter selection is reversed")
WORKFLOW_TIMEOUT_SECONDS = max(
    int(os.getenv("R8_BRIEF_TO_EDITION_WORKFLOW_TIMEOUT_SECONDS", "1800")),
    60,
)
IDEMPOTENCY_KEY = os.getenv(
    "R8_BRIEF_TO_EDITION_IDEMPOTENCY_KEY",
    "",
).strip() or None
RESUME_EXISTING = os.getenv(
    "R8_BRIEF_TO_EDITION_RESUME_EXISTING", ""
).strip().lower() in {"1", "true", "yes", "on"}
CHAPTER_REASONING_EFFORT = os.getenv(
    "R8_BRIEF_TO_EDITION_CHAPTER_REASONING_EFFORT",
    "low",
).strip() or "low"
REWRITE_REASONING_EFFORT = os.getenv(
    "R8_BRIEF_TO_EDITION_REWRITE_REASONING_EFFORT",
    "none",
).strip() or "none"
WORKFLOW_PROVIDER = os.getenv(
    "R8_BRIEF_TO_EDITION_PROVIDER",
    "deepseek",
).strip() or "deepseek"
WORKFLOW_MODEL = os.getenv(
    "R8_BRIEF_TO_EDITION_MODEL",
    "",
).strip() or None
if WORKFLOW_PROVIDER.strip().lower() != "deepseek":
    raise RuntimeError("isolated Edition generation requires DeepSeek")
if WORKFLOW_MODEL is not None:
    normalized_model = WORKFLOW_MODEL.strip().lower().rsplit("/", 1)[-1]
    if (
        not normalized_model.startswith("deepseek")
        or any(marker in normalized_model for marker in ("qwen", "distill", "llama"))
    ):
        raise RuntimeError("isolated Edition model must be DeepSeek")

RESUME_CHECKPOINT = (
    load_edition_resume_evidence(OUTPUT, expected_binding=None)
    if RESUME_EXISTING
    else None
)
RECOVERY_SOURCE_PATH = os.getenv("R8_BRIEF_TO_EDITION_RECOVERY_SOURCE", "").strip()
RECOVERY_PARENT = None
RECOVERY_EXPECTED_REVISION = None
if RECOVERY_SOURCE_PATH:
    if RESUME_EXISTING:
        raise RuntimeError("Terminal recovery and ordinary resume are separate operations")
    RECOVERY_EXPECTED_REVISION = int(os.environ["R8_BRIEF_TO_EDITION_RECOVERY_EXPECTED_REVISION"])
    if RECOVERY_EXPECTED_REVISION < 1:
        raise RuntimeError("Terminal recovery requires a positive expected revision")
    RECOVERY_PARENT = load_edition_terminal_recovery_source(
        Path(os.environ["R8_ISOLATED_DATA_ROOT"]), Path(RECOVERY_SOURCE_PATH),
        expected_sha256=os.environ["R8_BRIEF_TO_EDITION_RECOVERY_SOURCE_SHA256"],
        output=OUTPUT,
        confirm=os.getenv("R8_BRIEF_TO_EDITION_RECOVERY_CONFIRMED", "").lower() == "true",
    )
CHECKPOINT_SOURCE = RESUME_CHECKPOINT if RESUME_CHECKPOINT is not None else RECOVERY_PARENT
REDRAFT_DIGEST = os.getenv("R8_BRIEF_TO_EDITION_REDRAFT_SHA256", "").strip()
REDRAFT_CONFIRMED = os.getenv("R8_BRIEF_TO_EDITION_REDRAFT_CONFIRMED", "").lower() == "true"
if REDRAFT_DIGEST and not (RECOVERY_PARENT or (RESUME_CHECKPOINT or {}).get("pending_redraft")):
    raise RuntimeError("Redraft requires a blocked parent or an explicitly prepared checkpoint")
REVIEW_REASONING_EFFORT = (
    os.getenv("R8_BRIEF_TO_EDITION_REVIEW_REASONING_EFFORT", "").strip()
    or (CHECKPOINT_SOURCE["workflow"]["review_reasoning_effort"] if CHECKPOINT_SOURCE else "none")
)
if CHECKPOINT_SOURCE is not None:
    resume_binding = CHECKPOINT_SOURCE["run_binding"]
    if (
        resume_binding.get("novel_id") != NOVEL_ID
        or resume_binding.get("user_id") != EXPECTED_USER_ID
        or resume_binding.get("blueprint_run_id") != BLUEPRINT_RUN_ID
        or resume_binding.get("blueprint_evidence_sha256") != SOURCE_BINDING["sha256"]
    ):
        raise RuntimeError("Edition resume checkpoint is bound to different Blueprint evidence")
    if IDEMPOTENCY_KEY and IDEMPOTENCY_KEY != CHECKPOINT_SOURCE["idempotency_key"]:
        raise RuntimeError("provided idempotency key does not match resume evidence")

RUN_IDEMPOTENCY_KEY = (
    str(CHECKPOINT_SOURCE["idempotency_key"])
    if CHECKPOINT_SOURCE is not None
    else IDEMPOTENCY_KEY or f"r8-brief-to-edition-{PROFILE}-{uuid.uuid4().hex}"
)


EXPECTED_AUTHORIZATION_SCOPE = {
    "profile": PROFILE,
    "novel_id": NOVEL_ID,
    "blueprint_run_id": BLUEPRINT_RUN_ID,
    "blueprint_evidence_sha256": SOURCE_BINDING["sha256"],
    "idempotency_key": RUN_IDEMPOTENCY_KEY,
    "max_accepted_chapters": MAX_ACCEPTED_CHAPTERS,
    "start_chapter_number": START_CHAPTER_NUMBER,
    "end_chapter_number": END_CHAPTER_NUMBER,
    "max_chapter_attempts": MAX_CHAPTER_ATTEMPTS,
    "minimum_overall_score": 80.0,
    "minimum_dimension_score": 70.0,
    "production_mode": "authorized_auto",
    "provider": "deepseek",
}


def _load_production_authorization() -> dict[str, Any]:
    if CHECKPOINT_SOURCE is not None:
        saved = CHECKPOINT_SOURCE.get("production_authorization")
        if not isinstance(saved, dict):
            raise RuntimeError(
                "resume checkpoint has no scoped production authorization; "
                "start a new isolated Edition run instead of upgrading it in place"
            )
        authorization = dict(saved)
        supplied_id = os.getenv(
            "R8_BRIEF_TO_EDITION_AUTHORIZATION_ID", ""
        ).strip()
        supplied_expiry = os.getenv(
            "R8_BRIEF_TO_EDITION_AUTHORIZATION_EXPIRES_AT", ""
        ).strip()
        supplied_revision = os.getenv(
            "R8_BRIEF_TO_EDITION_AUTHORIZATION_REVISION", ""
        ).strip()
        if supplied_id and supplied_id != authorization.get("authorization_id"):
            raise RuntimeError("resume authorization id differs from its checkpoint")
        if supplied_revision and supplied_revision != str(
            authorization.get("authorization_revision")
        ):
            raise RuntimeError("resume authorization revision differs from its checkpoint")
        if supplied_expiry:
            try:
                supplied_utc = datetime.fromisoformat(
                    supplied_expiry.replace("Z", "+00:00")
                ).astimezone(timezone.utc)
                saved_utc = datetime.fromisoformat(
                    str(authorization.get("authorization_expires_at", "")).replace(
                        "Z", "+00:00"
                    )
                ).astimezone(timezone.utc)
            except (TypeError, ValueError) as exc:
                raise RuntimeError("resume authorization expiry is invalid") from exc
            if supplied_utc != saved_utc:
                raise RuntimeError("resume authorization expiry differs from its checkpoint")
    else:
        if os.getenv(
            "R8_BRIEF_TO_EDITION_AUTHORIZATION_CONFIRMED", ""
        ).strip().lower() not in {"1", "true", "yes", "on"}:
            raise RuntimeError(
                "explicit isolated full-book automatic-acceptance opt-in is required"
            )
        authorization_id = os.getenv(
            "R8_BRIEF_TO_EDITION_AUTHORIZATION_ID", ""
        ).strip()
        raw_expiry = os.getenv(
            "R8_BRIEF_TO_EDITION_AUTHORIZATION_EXPIRES_AT", ""
        ).strip()
        if not authorization_id or len(authorization_id) > 256 or not raw_expiry:
            raise RuntimeError(
                "a scoped production authorization id and expiry are required"
            )
        raw_revision = os.getenv(
            "R8_BRIEF_TO_EDITION_AUTHORIZATION_REVISION", "1"
        ).strip()
        try:
            authorization_revision = int(raw_revision)
        except ValueError as exc:
            raise RuntimeError("production authorization revision is invalid") from exc
        expires_at = validate_isolated_production_authorization(
            authorization_id,
            authorization_revision,
            raw_expiry,
        )
        now = datetime.now(timezone.utc)
        authorization = {
            "authorization_id": authorization_id,
            "authorization_revision": authorization_revision,
            "authorization_expires_at": expires_at.isoformat(),
            "basis": "explicit isolated R8 Edition runner invocation",
            "scope": {
                **EXPECTED_AUTHORIZATION_SCOPE,
                "authorization_revision": authorization_revision,
            },
            "issued_at": now.isoformat(),
        }
    authorization_id = str(authorization.get("authorization_id", "")).strip()
    authorization_revision = authorization.get("authorization_revision", 0)
    expires_at = validate_isolated_production_authorization(
        authorization_id,
        authorization_revision,
        str(authorization.get("authorization_expires_at", "")),
    )
    if CHECKPOINT_SOURCE is not None and (
        not isinstance(authorization.get("scope"), dict)
        or authorization["scope"]
        != {
            **EXPECTED_AUTHORIZATION_SCOPE,
            "authorization_revision": authorization_revision,
        }
    ):
        raise RuntimeError(
            "resume authorization scope differs from the frozen full-run contract"
        )
    if CHECKPOINT_SOURCE is None:
        authorization["scope"] = {
            **EXPECTED_AUTHORIZATION_SCOPE,
            "authorization_revision": authorization_revision,
        }
    return authorization


PRODUCTION_AUTHORIZATION = _load_production_authorization()
PRODUCTION_AUTHORIZATION_ID = str(
    PRODUCTION_AUTHORIZATION["authorization_id"]
)
PRODUCTION_AUTHORIZATION_REVISION = int(
    PRODUCTION_AUTHORIZATION["authorization_revision"]
)
PRODUCTION_AUTHORIZATION_EXPIRES_AT = datetime.fromisoformat(
    str(PRODUCTION_AUTHORIZATION["authorization_expires_at"]).replace(
        "Z", "+00:00"
    )
)


_EVIDENCE_CREATED = RESUME_EXISTING


def _save(evidence: dict[str, Any]) -> None:
    global _EVIDENCE_CREATED
    save_edition_evidence(
        OUTPUT,
        evidence,
        create_only=not _EVIDENCE_CREATED,
    )
    _EVIDENCE_CREATED = True


def _event(evidence: dict[str, Any], stage: str, **payload: Any) -> None:
    evidence.setdefault("events", []).append(
        {"at": _stamp(), "stage": stage, **payload}
    )
    _save(evidence)


async def _wait_for_terminal(executor: Any, run_id: str) -> dict[str, Any]:
    """Poll the shared SQLite queue without imposing a short request timeout."""

    while True:
        submission = executor.get_submission(run_id)
        status = submission.job.queue_status
        if status in {"cancelled", "completed", "failed", "dead_letter"}:
            result = workflow_result_payload(submission.run.result)
            result_payload = result
            metadata = result_payload.get("metadata")
            metadata = metadata if isinstance(metadata, dict) else {}
            termination_reason = str(metadata.get("termination_reason") or "")
            provider_error = str(
                metadata.get("error") or submission.run.error or ""
            )
            return {
                "queue_status": status,
                "execution_status": submission.run.execution_status,
                "workflow_status": submission.run.workflow_status,
                "quality_gate_passed": submission.run.quality_gate_passed,
                "resumable": submission.run.resumable,
                "error": submission.run.error,
                "termination_reason": termination_reason or None,
                "provider_insufficient_balance": balance_stop(termination_reason, provider_error),
                "latest_content_length": len(
                    submission.run.latest_content or ""
                ),
                "budget_attempts": max(1, submission.job.attempt_count),
                "root_run_id": submission.run.root_run_id,
                # Keep only the optional proposal needed for the acceptance
                # preflight; the full draft/review payload is too large for
                # the evidence JSON and remains in Workflow SQLite.
                "story_state_proposal": (
                    (result.get("review_report") or {}).get(
                        "story_state_proposal"
                    )
                    if isinstance(result, dict)
                    else None
                ),
                "story_state_content": (
                    result.get("final_content", "")
                    if isinstance(result, dict)
                    else ""
                ),
            }
        await asyncio.sleep(2.0)


async def main() -> dict[str, Any]:
    # Imports happen after the caller has supplied isolated database paths.
    from app.agents.bootstrap import agent_manager
    from app.book_edition.schemas import (
        BookEditionCreateRequest,
        BookEditionPublicationMetadata,
    )
    from app.book_edition.service import BookEditionService
    from app.book_review.service import BookReviewService
    from app.blueprints.service import BlueprintRunService
    from app.blueprints.storage import BlueprintRunStorage
    from app.llm.policy import is_deepseek_model
    from app.config.settings import get_settings
    from app.fact_projection.service import FactProjectionService
    from app.memory.storage.sqlite import SQLiteMemoryStorage
    from app.novel_exports import edition_blind_review as edition_blind_review_module
    from app.novel_exports.edition_blind_review import (
        publish_verified_edition_blind_review_artifacts,
    )
    from app.novel_exports.service import NovelExportService
    from app.novels.service import NovelProjectService
    from app.orchestrator.schemas import (
        NovelOrchestrationCreateRequest,
        OrchestrationQueuePolicy,
        OrchestrationWorkflowPolicy,
    )
    from app.orchestrator.service import NovelOrchestrationService
    from app.rag.memory_indexer import memory_indexer
    from app.story_state.service import StoryStateService
    from app.story_state.storage import StoryStateStorage
    from app.temporal_graph.service import TemporalGraphService
    from app.temporal_graph.storage import TemporalGraphStorage
    from app.workflows.async_executor import AsyncWorkflowExecutor
    from app.workflows.grounding import chapter_workflow_grounding_service

    novels = NovelProjectService()
    project = novels.get_project(NOVEL_ID)
    if project.user_id != EXPECTED_USER_ID:
        raise RuntimeError(
            "isolated source project owner does not match the accepted Blueprint evidence"
        )

    chapters = novels.list_chapter_plans(NOVEL_ID, limit=1_000_000)
    chapters.sort(key=lambda item: item.chapter_number)
    arcs = novels.list_story_arcs(NOVEL_ID, limit=1_000_000)
    arcs.sort(key=lambda item: (item.volume_number, item.arc_number, item.arc_id))
    brief = novels.get_book_brief(NOVEL_ID)
    plan = novels.get_novel_plan(NOVEL_ID)
    blueprint_service = BlueprintRunService(
        novel_service=novels,
        storage=BlueprintRunStorage(),
    )
    blueprint_run = blueprint_service.get(NOVEL_ID, BLUEPRINT_RUN_ID, project.user_id)
    brief_binding = validate_current_brief_against_frozen_source(
        brief.model_dump(mode="json"),
        blueprint_run.book_brief.model_dump(mode="json"),
        SOURCE_BLUEPRINT_EVIDENCE["source_brief_sha256"],
    )
    brief_sha256 = brief_binding["frozen_snapshot_sha256"]
    if not chapters or not arcs or plan.is_stale:
        raise RuntimeError(
            "isolated source project is not an accepted, fresh full blueprint"
        )

    # Make the canonical vocabulary explicit to the local model.  Grounding
    # already carries these constraints, but a long segmented prompt can make
    # the entity/name pairing easy to miss.  Keeping this read-only mapping in
    # the workflow instruction prevents generated fact payloads from inventing
    # alternate names for registered locations or characters.
    canonical_entities = novels.list_entities(NOVEL_ID, limit=256)
    canonical_entity_lines = "\n".join(
        f"- {entity.entity_id}: {entity.canonical_name}"
        + (f"（别名：{'、'.join(entity.aliases)}）" if entity.aliases else "")
        for entity in canonical_entities
    )

    evidence: dict[str, Any] = {
        "schema_version": 2,
        "started_at": _stamp(),
        "profile": PROFILE,
        "novel_id": NOVEL_ID,
        "user_id": project.user_id,
        "source_project_revision": project.revision,
        "source_story_bible_revision": novels.get_story_bible(NOVEL_ID).revision,
        "source_novel_plan_revision": plan.revision,
        "workflow": {
            "provider": WORKFLOW_PROVIDER,
            "model": WORKFLOW_MODEL,
            "production_mode": "authorized_auto",
            "authorization_id": PRODUCTION_AUTHORIZATION_ID,
            "authorization_revision": PRODUCTION_AUTHORIZATION_REVISION,
            "authorization_expires_at": (
                PRODUCTION_AUTHORIZATION_EXPIRES_AT.isoformat()
            ),
            "max_chapter_attempts": MAX_CHAPTER_ATTEMPTS,
            "max_accepted_chapters": MAX_ACCEPTED_CHAPTERS,
            "start_chapter_number": START_CHAPTER_NUMBER,
            "end_chapter_number": END_CHAPTER_NUMBER,
            "timeout_seconds": WORKFLOW_TIMEOUT_SECONDS,
            "review_reasoning_effort": REVIEW_REASONING_EFFORT,
            "chapter_reasoning_effort": CHAPTER_REASONING_EFFORT,
            "rewrite_reasoning_effort": REWRITE_REASONING_EFFORT,
        },
        "brief": {
            "title": brief.title,
            "target_word_count": brief.target_word_count,
            "chapter_target_word_count": brief.chapter_target_word_count,
            "ready_for_outline": brief.is_ready_for_outline,
        },
        "blueprint_source": {
            "evidence_path": SOURCE_BINDING["path"],
            "evidence_sha256": SOURCE_BINDING["sha256"],
            "brief_sha256": brief_sha256,
            "brief_projection_binding": brief_binding,
        },
        "production_authorization": PRODUCTION_AUTHORIZATION,
        "blueprint": {
            "arc_count": len(arcs),
            "chapter_count": len(chapters),
            "chapter_numbers": [item.chapter_number for item in chapters],
            "target_word_count": sum(int(item.target_word_count or 0) for item in chapters),
        },
        "events": [],
        "checkpoint_status": "running",
        "chapter_runs": [],
        "accepted_chapters": [],
        "orchestration_id": None,
        "book_review": None,
        "edition": None,
        "exports": {},
    }
    # A full-book Blueprint acceptance creates the Story State plan that
    # serializes narrative obligations.  Rehydrate that plan in the isolated
    # workspace before chapter 1 is accepted, otherwise ordered grounding
    # correctly fails closed on a missing plan.
    if not blueprint_run.full_book_acceptance_complete:
        raise RuntimeError(
            "source Blueprint run is not fully accepted: "
            f"{blueprint_run.status}"
        )
    if blueprint_run.status != "accepted" or not blueprint_run.authoritative_persisted:
        raise RuntimeError("source Blueprint run is not authoritatively accepted")
    accepted = SOURCE_BLUEPRINT_EVIDENCE["full_book_acceptance"]
    if (
        blueprint_run.run_id != SOURCE_BLUEPRINT_EVIDENCE["run_id"]
        or blueprint_run.novel_id != NOVEL_ID
        or blueprint_run.user_id != project.user_id
        or blueprint_run.revision != accepted["revision"]
        or blueprint_run.accepted_story_arc_count != accepted["accepted_story_arc_count"]
        or blueprint_run.accepted_chapter_plan_count != accepted["accepted_chapter_plan_count"]
    ):
        raise RuntimeError("accepted Blueprint database state does not match its evidence")
    blueprint_brief_sha256 = _sha256(json.dumps(
        blueprint_run.book_brief.model_dump(mode="json"), ensure_ascii=False,
        sort_keys=True, separators=(",", ":"),
    ).encode("utf-8"))
    if blueprint_brief_sha256 != brief_sha256:
        raise RuntimeError("accepted Blueprint run is bound to a different Book Brief")
    if blueprint_run.request.provider.strip().lower() != "deepseek":
        raise RuntimeError(
            "source Blueprint must use the DeepSeek provider for this project run"
        )
    accepted_blueprint_model = (
        blueprint_run.request.model or get_settings().deepseek_model
    )
    if not is_deepseek_model(accepted_blueprint_model):
        raise RuntimeError("accepted Blueprint request model is not DeepSeek")
    for stage_name, stage_result in (
        ("Story Bible", blueprint_run.story_bible_result),
        ("Novel Plan", blueprint_run.novel_plan_result),
    ):
        if stage_result is None or stage_result.provider.strip().lower() != "deepseek":
            raise RuntimeError(
                f"accepted {stage_name} provenance must use the DeepSeek provider"
            )
        if not is_deepseek_model(stage_result.model):
            raise RuntimeError(f"accepted {stage_name} provenance model is not DeepSeek")

    effective_workflow_model = WORKFLOW_MODEL or get_settings().deepseek_model
    if not is_deepseek_model(effective_workflow_model):
        raise RuntimeError("effective isolated Edition model is not DeepSeek")
    evidence["workflow"]["effective_model"] = effective_workflow_model
    run_binding = {
        "novel_id": NOVEL_ID,
        "user_id": project.user_id,
        "blueprint_run_id": blueprint_run.run_id,
        "blueprint_revision": blueprint_run.revision,
        "blueprint_evidence_sha256": SOURCE_BINDING["sha256"],
        "brief_sha256": brief_sha256,
        "project_revision": project.revision,
        "story_bible_revision": novels.get_story_bible(NOVEL_ID).revision,
        "novel_plan_revision": plan.revision,
        "accepted_blueprint_model": accepted_blueprint_model,
        "story_bible_model": blueprint_run.story_bible_result.model,
        "novel_plan_model": blueprint_run.novel_plan_result.model,
        "workflow": evidence["workflow"],
        "runner_sources": {
            "edition_runner_sha256": _runner_sha256(),
            "blueprint_evidence_helper_sha256": _module_sha256(
                blueprint_evidence_module
            ),
            "edition_resume_helper_sha256": _module_sha256(
                edition_resume_module
            ),
            "edition_state_recovery_helper_sha256": _module_sha256(state_recovery_module),
            "edition_blind_review_helper_sha256": _module_sha256(
                edition_blind_review_module
            ),
            "fixed_brief_policy_sha256": _module_sha256(
                fixed_brief_policy_module
            ),
        },
        "storage_paths": {
            name: str(Path(os.environ[name]).resolve())
            for name in (
                "NOVELFORGE_NOVEL_DB_PATH",
                "NOVELFORGE_BLUEPRINT_DB_PATH",
                "NOVELFORGE_WORKFLOW_DB_PATH",
                "NOVELFORGE_TEMPORAL_GRAPH_DB_PATH",
                "MEMORY_DB_PATH",
                "EXTERNAL_KNOWLEDGE_DB_PATH",
                "FAISS_INDEX_DIR",
            )
        },
    }
    binding_sha256 = _sha256(json.dumps(
        run_binding,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8"))
    if RESUME_EXISTING:
        previous = load_edition_resume_evidence(
            OUTPUT,
            expected_binding=run_binding,
        )
        if IDEMPOTENCY_KEY and IDEMPOTENCY_KEY != previous["idempotency_key"]:
            raise RuntimeError("provided idempotency key does not match resume evidence")
        evidence = previous
        evidence["resume_count"] = int(evidence.get("resume_count", 0)) + 1
        evidence["last_resumed_at"] = _stamp()
    else:
        evidence["run_binding"] = run_binding
        evidence["run_binding_sha256"] = binding_sha256
        evidence["idempotency_key"] = RUN_IDEMPOTENCY_KEY
    evidence["blueprint_source"]["accepted_run_id"] = blueprint_run.run_id
    evidence["blueprint_source"]["accepted_run_revision"] = blueprint_run.revision
    evidence["blueprint_source"]["story_bible_model"] = blueprint_run.story_bible_result.model
    evidence["blueprint_source"]["novel_plan_model"] = blueprint_run.novel_plan_result.model
    orchestration = NovelOrchestrationService(novel_service=novels)
    fact_projection = FactProjectionService(
        manuscript_storage=orchestration.manuscript_service.storage,
        novel_service=novels,
        memory_storage=SQLiteMemoryStorage(),
        indexer=memory_indexer,
        temporal_service=TemporalGraphService(
            storage=TemporalGraphStorage(),
            novel_service=novels,
            manuscript_service=orchestration.manuscript_service,
        ),
    )
    story_state = StoryStateService(
        StoryStateStorage(novels.storage.db_path),
        orchestration.manuscript_service.storage,
        novels,
    )
    policy = OrchestrationWorkflowPolicy(
        instruction_template=build_edition_instruction(
            PROFILE,
            canonical_entity_lines,
        ),
        provider=WORKFLOW_PROVIDER,
        model=WORKFLOW_MODEL,
        use_memory=False,
        auto_rewrite=True,
        max_revision_rounds=2,
        review_retry_attempts=1,
        minimum_overall_score=80.0,
        minimum_dimension_score=70.0,
        require_all_issues_resolved=True,
        chapter_reasoning_effort=CHAPTER_REASONING_EFFORT,
        review_reasoning_effort=REVIEW_REASONING_EFFORT,
        rewrite_reasoning_effort=REWRITE_REASONING_EFFORT,
        chapter_temperature=0.65,
        review_temperature=0.0,
        rewrite_temperature=0.45,
        chapter_max_tokens=6000,
        # A 4,000-character chapter can legitimately produce several
        # candidate facts and state entries.  Keep enough room for one
        # complete JSON review so parse failures measure quality, not truncation.
        review_max_tokens=2600,
        rewrite_max_tokens=6000,
        critic_mode="deterministic",
        critic_routing="importance",
        production_mode="authorized_auto",
        authorization_id=PRODUCTION_AUTHORIZATION_ID,
        authorization_revision=PRODUCTION_AUTHORIZATION_REVISION,
        authorization_expires_at=PRODUCTION_AUTHORIZATION_EXPIRES_AT,
        workflow_metadata={
            "r8_evidence": f"brief_to_edition_{PROFILE}_v2",
            "fixture_profile": PROFILE,
            "workflow_provider": WORKFLOW_PROVIDER,
            "workflow_model": WORKFLOW_MODEL,
            "source_blueprint": SOURCE_BINDING["path"],
            **build_edition_policy_metadata(PROFILE),
        },
    )
    queue_policy = OrchestrationQueuePolicy(
        max_chapter_attempts=MAX_CHAPTER_ATTEMPTS,
        timeout_seconds=WORKFLOW_TIMEOUT_SECONDS,
    )
    if RECOVERY_PARENT is not None:
        detail = orchestration.get(NOVEL_ID, RECOVERY_PARENT["orchestration_id"])
        assert_orchestration_binding(
            detail, novel_id=NOVEL_ID, user_id=project.user_id,
            chapters=chapters, arcs=arcs, plan_revision=plan.revision,
            workflow=policy, queue=queue_policy,
            start_chapter_number=START_CHAPTER_NUMBER,
            end_chapter_number=END_CHAPTER_NUMBER, resuming=not REDRAFT_DIGEST,
        )
        checkpoint = derive_recovery_checkpoint(
            parent=RECOVERY_PARENT, current_binding=run_binding, detail=detail,
            expected_revision=RECOVERY_EXPECTED_REVISION,
            manuscripts=orchestration.manuscript_service, story_state=story_state,
            run_storage=orchestration.workflow_queue.run_storage,
            source_path=Path(RECOVERY_SOURCE_PATH),
            parent_sha256=os.environ["R8_BRIEF_TO_EDITION_RECOVERY_SOURCE_SHA256"],
            output=OUTPUT, root=Path(os.environ["R8_ISOLATED_DATA_ROOT"]), confirm=True,
            redraft_digest=REDRAFT_DIGEST, confirm_redraft=REDRAFT_CONFIRMED,
            orchestration=orchestration,
        )
        return {**checkpoint, "result": "checkpoint_recovered"}
    _save(evidence)
    blueprint_service._persist_full_book_story_state_plan(blueprint_run)
    _event(evidence, "story_state_plan_initialized", blueprint_run_id=BLUEPRINT_RUN_ID,
           source_compilation_revision=(
               blueprint_run.full_book_compilation_artifact.compilation_revision
               if blueprint_run.full_book_compilation_artifact is not None else None),
    )
    created = None
    if RESUME_EXISTING and evidence.get("orchestration_id"):
        detail = orchestration.get(NOVEL_ID, evidence["orchestration_id"])
        deduplicated = True
    else:
        created = orchestration.create(
            NOVEL_ID,
            NovelOrchestrationCreateRequest(
                user_id=project.user_id,
                start_chapter_number=START_CHAPTER_NUMBER,
                end_chapter_number=END_CHAPTER_NUMBER,
                workflow=policy,
                queue=queue_policy,
                metadata={
                    "r8_evidence": f"brief_to_edition_{PROFILE}_v1",
                    "fixture_profile": PROFILE,
                    "authorization_audit": [
                        {
                            "decision": "granted",
                            **PRODUCTION_AUTHORIZATION,
                            "reason": (
                                "Scoped to this explicit isolated Brief-to-Edition "
                                "runner invocation and accepted Blueprint evidence."
                            ),
                        }
                    ],
                },
            ),
            idempotency_key=evidence["idempotency_key"],
        )
        detail = created.orchestration
        deduplicated = created.deduplicated
    assert_orchestration_binding(
        detail,
        novel_id=NOVEL_ID,
        user_id=project.user_id,
        chapters=chapters,
        arcs=arcs,
        plan_revision=plan.revision,
        workflow=policy,
        queue=queue_policy,
        start_chapter_number=START_CHAPTER_NUMBER,
        end_chapter_number=END_CHAPTER_NUMBER,
        resuming=RESUME_EXISTING and not evidence.get("pending_redraft"),
    )
    if evidence.get("pending_redraft"):
        detail = consume_redraft(
            evidence, detail, orchestration, story_state,
            root=Path(os.environ["R8_ISOLATED_DATA_ROOT"]),
            digest=REDRAFT_DIGEST, confirm=REDRAFT_CONFIRMED,
        )
        reviewed = evidence["reviewed_redrafts"][-1]
        replay = reviewed["decision"]["action"] == "replay_crashed_redraft_once"
        _event(evidence, "crashed_draft_requeued" if replay else "rejected_draft_replaced_in_queue",
               decision_sha256=REDRAFT_DIGEST, workflow_run_id=reviewed["workflow_run_id"])
    pending_provider_resume = evidence.get("pending_provider_recovery")
    if pending_provider_resume is not None:
        resumed_step = next(
            (
                item
                for item in detail.steps
                if item.sequence_no == pending_provider_resume["sequence_no"]
            ),
            None,
        )
        consume_provider_recovery_checkpoint_after_retry(
            evidence,
            orchestration_status=detail.status,
            sequence_no=(
                resumed_step.sequence_no if resumed_step is not None else -1
            ),
            chapter_number=(
                resumed_step.chapter_number if resumed_step is not None else -1
            ),
            workflow_run_id=(resumed_step.workflow_run_id if resumed_step else None),
        )
    elif RESUME_EXISTING:
        evidence["checkpoint_status"] = "running"
    _save(evidence)
    evidence["orchestration_id"] = detail.orchestration_id
    _event(
        evidence,
        "orchestration_created",
        status=detail.status,
        revision=detail.revision,
        total_chapters=detail.total_chapters,
        deduplicated=deduplicated,
        resumed=RESUME_EXISTING,
    )
    validate_recorded_acceptances(
        evidence, detail, orchestration.manuscript_service, story_state,
    )

    def _new_executor(run_id: str) -> AsyncWorkflowExecutor:
        executor = AsyncWorkflowExecutor(
            agent_manager,
            only_run_id=run_id,
            db_path=os.getenv("NOVELFORGE_WORKFLOW_DB_PATH"),
            execution_mode="embedded",
            max_concurrency=1,
            max_active_per_user=1,
            default_timeout_seconds=WORKFLOW_TIMEOUT_SECONDS,
            grounding_service=chapter_workflow_grounding_service,
        )
        executor.ensure_started(force=True)
        return executor

    # Recreate the in-process worker between chapters.  Long synchronous
    # projection work after a Workflow can leave an old loop task registered
    # with active_count=1 even though its job is terminal; a fresh executor
    # keeps the evidence runner progressing without changing queue semantics.
    executor: AsyncWorkflowExecutor | None = None
    pending_provider_recovery: dict[str, Any] | None = None
    seen: set[tuple[Any, ...]] = set()
    try:
        while True:
            detail = orchestration.get(NOVEL_ID, detail.orchestration_id)
            validate_recorded_acceptances(
                evidence, detail, orchestration.manuscript_service, story_state,
            )
            step = (
                next(
                    (item for item in detail.steps if item.sequence_no == detail.current_sequence_no),
                    None,
                )
                if detail.current_sequence_no is not None
                else None
            )
            marker = (
                detail.status,
                detail.revision,
                detail.current_sequence_no,
                step.workflow_run_id if step else None,
                step.status if step else None,
                step.candidate_revision if step else None,
                step.accepted_revision if step else None,
            )
            if marker not in seen:
                seen.add(marker)
                _event(
                    evidence,
                    "orchestration_state",
                    status=detail.status,
                    revision=detail.revision,
                    current_sequence_no=detail.current_sequence_no,
                    current_chapter_number=step.chapter_number if step else None,
                    step_status=step.status if step else None,
                    workflow_run_id=step.workflow_run_id if step else None,
                    candidate_revision=step.candidate_revision if step else None,
                    accepted_revision=step.accepted_revision if step else None,
                )

            recorded_sequences = {
                int(item["sequence_no"])
                for item in evidence["accepted_chapters"]
                if isinstance(item, dict) and item.get("sequence_no") is not None
            }
            for accepted_step in detail.steps:
                if (
                    accepted_step.status != "accepted"
                    or accepted_step.sequence_no in recorded_sequences
                ):
                    continue
                if (
                    accepted_step.candidate_revision is None
                    or not accepted_step.workflow_run_id
                    or not accepted_step.manuscript_chapter_id
                ):
                    raise RuntimeError(
                        "accepted orchestration step has incomplete candidate binding"
                    )
                auto_acceptance_payload = require_authorized_auto_acceptance(
                    detail,
                    sequence_no=accepted_step.sequence_no,
                    candidate_revision=accepted_step.candidate_revision,
                    workflow_run_id=accepted_step.workflow_run_id,
                    authorization_id=PRODUCTION_AUTHORIZATION_ID,
                    authorization_revision=PRODUCTION_AUTHORIZATION_REVISION,
                    authorization_expires_at=(
                        PRODUCTION_AUTHORIZATION_EXPIRES_AT.isoformat()
                    ),
                )
                accepted_revision = orchestration.manuscript_service.get_revision(
                    NOVEL_ID,
                    accepted_step.manuscript_chapter_id,
                    accepted_step.candidate_revision,
                )
                if (
                    not accepted_revision.is_accepted
                    or accepted_revision.source_workflow_run_id
                    != accepted_step.workflow_run_id
                    or accepted_revision.source_chapter_plan_id
                    != accepted_step.chapter_plan_id
                    or accepted_revision.source_chapter_plan_revision
                    != accepted_step.chapter_plan_revision
                    or accepted_revision.source_story_arc_id != accepted_step.arc_id
                    or accepted_revision.source_story_arc_revision
                    != accepted_step.arc_revision
                ):
                    raise RuntimeError(
                        "authorized acceptance does not match the frozen candidate source"
                    )
                # Settle both accepted-only sinks before the next chapter can
                # enter Grounding, including acceptance performed inside advance().
                state_completed = story_state.recover_incomplete(limit=1000)
                fact_completed = await fact_projection.recover_incomplete(
                    limit=1000
                )
                projections = inspect_projections(
                    orchestration.manuscript_service, story_state.storage, NOVEL_ID,
                    accepted_step.manuscript_chapter_id, accepted_step.candidate_revision,
                )
                if projections.blockers:
                    evidence["result"] = "blocked"
                    evidence["terminal_error"] = (
                        "accepted-only projection is incomplete before continuing: "
                        f"chapter={accepted_step.chapter_number}, "
                        f"story_state={projections.state_status or 'missing'}, "
                        f"facts={projections.fact_status}, "
                        f"blockers={projections.blockers}"
                    )
                    _event(
                        evidence,
                        "accepted_projection_blocked",
                        chapter_number=accepted_step.chapter_number,
                        story_state_projection_status=projections.state_status or "missing",
                        fact_projection_status=projections.fact_status,
                    )
                    break
                append_once(
                    evidence["accepted_chapters"],
                    {
                        "sequence_no": accepted_step.sequence_no,
                        "chapter_number": accepted_step.chapter_number,
                        "manuscript_chapter_id": accepted_step.manuscript_chapter_id,
                        "candidate_revision": accepted_step.candidate_revision,
                        "accepted_revision": accepted_revision.revision,
                        "content_characters": len(accepted_revision.content),
                        "content_sha256": accepted_revision.content_hash,
                        "workflow_run_id": accepted_step.workflow_run_id,
                        "fact_projection_status": projections.fact_status,
                        "story_state_projection_status": projections.state_status,
                        "story_state_recovered_count": state_completed,
                        "fact_projection_recovered_count": fact_completed,
                        "authorization_id": PRODUCTION_AUTHORIZATION_ID,
                        "authorization_revision": PRODUCTION_AUTHORIZATION_REVISION,
                        "authorization_accepted_revision": auto_acceptance_payload[
                            "accepted_revision"
                        ],
                    },
                    ("sequence_no",),
                )
                _event(
                    evidence,
                    "chapter_auto_accepted",
                    chapter_number=accepted_step.chapter_number,
                    sequence_no=accepted_step.sequence_no,
                    accepted_revision=accepted_revision.revision,
                    authorization_id=PRODUCTION_AUTHORIZATION_ID,
                    authorization_revision=PRODUCTION_AUTHORIZATION_REVISION,
                )
                recorded_sequences.add(accepted_step.sequence_no)
            if evidence.get("result") == "blocked":
                break

            if (
                MAX_ACCEPTED_CHAPTERS
                and len(evidence["accepted_chapters"]) >= MAX_ACCEPTED_CHAPTERS
                and detail.status != "completed"
            ):
                evidence["result"] = "bounded_probe"
                _event(
                    evidence,
                    "accepted_chapter_bound_reached",
                    accepted_chapters=len(evidence["accepted_chapters"]),
                    max_accepted_chapters=MAX_ACCEPTED_CHAPTERS,
                )
                break

            if detail.status == "completed":
                break
            if detail.status == "failed":
                if pending_provider_recovery is not None:
                    mark_provider_recovery_pending(
                        evidence,
                        pending_provider_recovery,
                        error=detail.error,
                    )
                    _event(
                        evidence,
                        "provider_recovery_required",
                        **pending_provider_recovery,
                    )
                else:
                    evidence["terminal_error"] = detail.error
                break
            if detail.status == "paused":
                evidence["terminal_error"] = detail.error
                break
            if step is None:
                raise RuntimeError("orchestration has no current step")

            if detail.status == "ready":
                detail = orchestration.advance(
                    NOVEL_ID,
                    detail.orchestration_id,
                    expected_revision=detail.revision,
                    user_id=project.user_id,
                )
                continue

            if detail.status == "waiting_for_workflow":
                if not step.workflow_run_id:
                    raise RuntimeError("waiting step has no workflow run")
                if executor is None:
                    executor = _new_executor(step.workflow_run_id)
                run_summary = await _wait_for_terminal(
                    executor,
                    step.workflow_run_id,
                )
                await executor.shutdown()
                executor = None
                run_summary.pop("story_state_proposal", None)
                run_summary.pop("story_state_content", None)
                append_once(
                    evidence["chapter_runs"],
                    {
                        "sequence_no": step.sequence_no,
                        "chapter_number": step.chapter_number,
                        "workflow_run_id": step.workflow_run_id,
                        "workflow_attempt": step.workflow_attempt,
                        **run_summary,
                    },
                    ("sequence_no", "workflow_run_id", "workflow_attempt"),
                )
                _save(evidence)
                pending_provider_recovery = provider_recovery_checkpoint(
                    run_summary,
                    sequence_no=step.sequence_no,
                    chapter_number=step.chapter_number,
                    workflow_run_id=step.workflow_run_id,
                )
                retry_blocker = nonretryable_workflow_blocker(run_summary)
                # Let the domain service settle the terminal job before sealing
                # evidence. It owns retries, budget exhaustion and review holds.
                detail = advance_after_workflow(orchestration, detail, user_id=project.user_id)
                if detail.status == "paused":
                    # A terminal Workflow is not an accepted chapter. Preserve
                    # the run and stop before importing, retrying or freezing.
                    pending_provider_recovery = None
                    _event(evidence, "paused_after_workflow", revision=detail.revision,
                           chapter_number=step.chapter_number, workflow_run_id=step.workflow_run_id)
                    evidence["terminal_error"] = detail.error or "Orchestration paused after workflow."
                    break
                if run_summary["quality_gate_passed"] is not True and retry_blocker:
                    evidence["result"] = "blocked"
                    evidence["terminal_error"] = (
                        f"Workflow requires review resolution before retry: {retry_blocker}"
                    )
                    _event(evidence, "workflow_review_resolution_required",
                           chapter_number=step.chapter_number,
                           workflow_run_id=step.workflow_run_id,
                           termination_reason=retry_blocker)
                    break
                if (
                    run_summary["quality_gate_passed"] is not True
                    and pending_provider_recovery is None
                    and detail.status == "failed"
                    and (detail.error or "").startswith("chapter_attempt_limit_reached")
                ):
                    evidence["result"] = "blocked"
                    evidence["terminal_error"] = detail.error
                    _event(
                        evidence,
                        "chapter_attempt_limit_reached",
                        chapter_number=step.chapter_number,
                        attempts=chapter_generation_attempt_count(evidence["chapter_runs"], step.chapter_number),
                        workflow_status=run_summary["workflow_status"],
                    )
                    break
                continue

            if detail.status == "waiting_for_acceptance":
                if not step.manuscript_chapter_id or step.candidate_revision is None:
                    raise RuntimeError("candidate-waiting step has no manuscript binding")
                # Preflight the exact persisted candidate so the runner can
                # retry an invalid optional state change before acceptance,
                # including after a process restart at this state.
                persisted_candidate = orchestration.manuscript_service.get_revision(
                    NOVEL_ID,
                    step.manuscript_chapter_id,
                    step.candidate_revision,
                )
                persisted_proposal = persisted_candidate.story_state_proposal
                if persisted_proposal is not None:
                    try:
                        story_state.validate_proposal(
                            NOVEL_ID,
                            content=persisted_candidate.content,
                            chapter_number=step.chapter_number,
                            proposal=persisted_proposal,
                        )
                    except Exception as exc:
                        attempt_count = chapter_generation_attempt_count(
                            evidence["chapter_runs"],
                            step.chapter_number,
                        )
                        _event(
                            evidence,
                            "story_state_proposal_preflight_blocked",
                            chapter_number=step.chapter_number,
                            attempts=attempt_count,
                            error=str(exc)[:1000],
                        )
                        if attempt_count >= MAX_CHAPTER_ATTEMPTS:
                            evidence["result"] = "blocked"
                            evidence["terminal_error"] = (
                                "Story State proposal preflight failed after "
                                f"{attempt_count} attempts: {exc}"
                            )
                            break
                        detail = orchestration.retry(
                            NOVEL_ID,
                            detail.orchestration_id,
                            expected_revision=detail.revision,
                            user_id=project.user_id,
                        )
                        continue
                detail = orchestration.advance(
                    NOVEL_ID,
                    detail.orchestration_id,
                    expected_revision=detail.revision,
                    user_id=project.user_id,
                )
                accepted_step = next(
                    item
                    for item in detail.steps
                    if item.sequence_no == step.sequence_no
                )
                if accepted_step.status != "accepted":
                    blockers = [
                        event.payload.get("blockers", [])
                        for event in detail.events
                        if event.event_type == "auto_acceptance_blocked"
                        and event.chapter_sequence_no == step.sequence_no
                        and isinstance(event.payload, dict)
                    ]
                    error = (
                        "authorized automatic acceptance remains blocked: "
                        f"{blockers[-1] if blockers else 'no acceptance audit event'}"
                    )
                    evidence["result"] = "blocked"
                    evidence["terminal_error"] = error
                    _event(
                        evidence,
                        "authorized_auto_acceptance_blocked",
                        chapter_number=step.chapter_number,
                        sequence_no=step.sequence_no,
                        blockers=blockers[-1] if blockers else [],
                        error=error,
                    )
                    break
                continue

            raise RuntimeError(f"unsupported orchestration status: {detail.status}")
    finally:
        if executor is not None:
            await executor.shutdown()

    evidence["orchestration_terminal"] = {
        "status": detail.status,
        "revision": detail.revision,
        "accepted_chapters": detail.accepted_chapters,
        "total_chapters": detail.total_chapters,
        "error": detail.error,
    }
    _save(evidence)
    if pending_provider_recovery is not None:
        if detail.status != "failed":
            raise RuntimeError(
                "provider HTTP 402 did not stop the orchestration for explicit recovery"
            )
        # Keep this checkpoint nonterminal. Once balance is restored, an
        # explicit orchestration retry can be resumed through this same file.
        return evidence
    freeze_blockers = edition_freeze_blockers(
        detail.status,
        evidence.get("result"),
    )
    if freeze_blockers:
        # A derived recovery explicitly initializes result to None.
        if evidence.get("result") is None:
            evidence["result"] = "blocked"
        evidence["checkpoint_status"] = "terminal_blocked"
        _event(
            evidence,
            "edition_freeze_blocked",
            orchestration_status=detail.status,
            runner_result=evidence.get("result"),
            blockers=freeze_blockers,
        )
        evidence["finished_at"] = _stamp()
        _save(evidence)
        return evidence

    review_service = BookReviewService(
        novel_service=novels,
        manuscript_service=orchestration.manuscript_service,
    )
    review = review_service.review(
        NOVEL_ID,
        expected_project_revision=project.revision,
    )
    evidence["book_review"] = {
        "status": review.status,
        "snapshot_token": review.snapshot_token,
        "planned_chapters": review.summary.planned_chapters,
        "accepted_chapters": review.summary.accepted_chapters,
        "accepted_word_count": review.summary.accepted_word_count,
        "quality_vector": review.summary.quality_vector,
        "finding_count": len(review.findings),
        "blocking_findings": sum(1 for item in review.findings if item.blocking),
        "duplicate_chapter_pairs": review.summary.duplicate_chapter_pairs,
    }
    _event(evidence, "book_review", **evidence["book_review"])
    if review.status != "pass":
        evidence["checkpoint_status"] = "terminal_book_review_not_pass"
        evidence["finished_at"] = _stamp()
        _save(evidence)
        return evidence

    edition_service = BookEditionService(
        novel_service=novels,
        manuscript_service=orchestration.manuscript_service,
        review_service=review_service,
    )
    edition, deduplicated = edition_service.create(
        NOVEL_ID,
        BookEditionCreateRequest(
            snapshot_token=review.snapshot_token,
            expected_project_revision=review.project_revision,
            publication=BookEditionPublicationMetadata(
                author="NovelForge R8 evidence",
                language="zh-CN",
            ),
        ),
    )
    evidence["edition"] = {
        "edition_id": edition.edition_id,
        "edition_number": edition.edition_number,
        "status": edition.status,
        "chapter_count": edition.chapter_count,
        "snapshot_token": edition.snapshot_token,
        "deduplicated": deduplicated,
    }
    _event(evidence, "edition_frozen", **evidence["edition"])

    exporter = NovelExportService(
        novel_service=novels,
        manuscript_service=orchestration.manuscript_service,
        edition_storage=edition_service.storage,
    )
    export_root = OUTPUT.parent / (OUTPUT.stem + "_exports")
    export_root.mkdir(parents=True, exist_ok=True)
    for export_format, suffix in (("zip", "zip"), ("docx", "docx"), ("epub", "epub")):
        bundle = (
            exporter.export_edition(NOVEL_ID, edition.edition_id)
            if export_format == "zip"
            else exporter.export_edition_format(
                NOVEL_ID,
                edition.edition_id,
                export_format,
            )
        )
        output_path = export_root / bundle.filename
        write_export_once(output_path, bundle.content)
        evidence["exports"][export_format] = {
            "filename": bundle.filename,
            "path": str(output_path),
            "byte_length": len(bundle.content),
            "sha256": _sha256(bundle.content),
            "manifest_sha256": bundle.manifest_sha256,
            "file_count": bundle.file_count,
            "accepted_chapter_count": bundle.accepted_chapter_count,
            "media_type": bundle.media_type,
        }
        _event(evidence, f"export_{export_format}", **evidence["exports"][export_format])

    blind_review_dir = OUTPUT.parent / f"{OUTPUT.stem}_human_review"
    blind_mapping, reader_packet_path, organizer_mapping_path = (
        publish_verified_edition_blind_review_artifacts(
            edition,
            blind_review_dir,
            evidence["exports"],
        )
    )
    evidence["human_blind_review"] = {
        "status": "pending_reader",
        "protocol_version": blind_mapping["protocol_version"],
        "blind_sample_id": blind_mapping["blind_sample_id"],
        "edition_snapshot_sha256": blind_mapping["edition_snapshot_sha256"],
        "reader_packet_path": str(reader_packet_path),
        "reader_packet_sha256": blind_mapping["reader_packet_sha256"],
        "organizer_mapping_path": str(organizer_mapping_path),
        "organizer_mapping_sha256": _sha256(organizer_mapping_path.read_bytes()),
    }
    append_once(
        evidence.setdefault("events", []),
        {
            "at": _stamp(),
            "stage": "blind_review_packet_created",
            "edition_id": edition.edition_id,
            "blind_sample_id": blind_mapping["blind_sample_id"],
            "reader_packet_sha256": blind_mapping["reader_packet_sha256"],
        },
        ("stage", "edition_id"),
    )

    evidence["checkpoint_status"] = "completed"
    evidence["finished_at"] = _stamp()
    evidence["result"] = "pass"
    _save(evidence)
    return evidence


if __name__ == "__main__":
    # Different evidence filenames must not drive the same idempotent run in
    # parallel. The OS lock is released automatically after a process crash.
    run_lock = Path(os.environ["R8_ISOLATED_DATA_ROOT"]) / "evidence" / (
        "edition_run_" + _sha256(RUN_IDEMPOTENCY_KEY.encode())
    )
    with edition_evidence_lock(run_lock), edition_evidence_lock(OUTPUT):
        try:
            result = asyncio.run(main())
            print(
                json.dumps(
                    {
                        "result": result.get("result") or result.get(
                            "checkpoint_status",
                            "blocked",
                        ),
                        "orchestration_terminal": result.get("orchestration_terminal"),
                        "book_review": result.get("book_review"),
                        "edition": result.get("edition"),
                        "evidence": str(OUTPUT),
                    },
                    ensure_ascii=False,
                )
            )
            if result.get("result") not in {"pass", "checkpoint_recovered"}:
                sys.exit(2)
        except Exception as exc:
            failure = {
                "result": "error",
                "error": str(exc),
                "traceback": traceback.format_exc(limit=20),
                "finished_at": _stamp(),
            }
            failure_path = OUTPUT.with_name(
                f"{OUTPUT.stem}.error_{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')}_{uuid.uuid4().hex[:8]}.json"
            )
            save_edition_evidence(
                failure_path,
                {
                    "schema_version": 1,
                    "resume_evidence": str(OUTPUT),
                    "checkpoint_preserved": OUTPUT.exists(),
                    **failure,
                },
                create_only=True,
            )
            print(json.dumps({
                "result": "resume_error" if RESUME_EXISTING else "error",
                "error": str(exc),
                "evidence": str(OUTPUT),
                "failure_record": str(failure_path),
                "checkpoint_preserved": OUTPUT.exists(),
            }, ensure_ascii=False))
            raise
