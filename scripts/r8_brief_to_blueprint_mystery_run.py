"""Run a real, isolated fixed Book Brief through Blueprint generation.

This is an operational evidence script. It uses the production services and
the configured DeepSeek provider, while keeping all candidate generation in
the existing candidate workspace until the explicit full-book acceptance.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import traceback
from datetime import datetime, timezone
from pathlib import Path


def _require_isolated_paths() -> None:
    root_value = os.getenv("R8_ISOLATED_DATA_ROOT", "").strip()
    if not root_value:
        raise RuntimeError("R8_ISOLATED_DATA_ROOT is required")
    root_candidate = Path(root_value)
    if not root_candidate.is_absolute():
        raise RuntimeError("R8_ISOLATED_DATA_ROOT must be an absolute path")
    root = root_candidate.resolve()

    path_variables = {
        "NOVELFORGE_NOVEL_DB_PATH": "novel database",
        "NOVELFORGE_BLUEPRINT_DB_PATH": "blueprint database",
        "NOVELFORGE_WORKFLOW_DB_PATH": "workflow database",
        "NOVELFORGE_TEMPORAL_GRAPH_DB_PATH": "temporal graph database",
        "MEMORY_DB_PATH": "memory database",
        "EXTERNAL_KNOWLEDGE_DB_PATH": "external knowledge database",
        "FAISS_INDEX_DIR": "FAISS index directory",
        "R8_BLUEPRINT_EVIDENCE_OUTPUT": "evidence output",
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
        if (
            variable == "NOVELFORGE_BLUEPRINT_DB_PATH"
            and resolved.name == "blueprint_runs.db"
        ):
            raise RuntimeError("the default blueprint_runs.db is not allowed")


_require_isolated_paths()

from app.benchmarks.book_briefs import build_fixed_book_brief
from app.blueprints.schemas import (
    BlueprintAcceptRequest,
    BlueprintArcBatchGenerateRequest,
    BlueprintChapterBatchGenerateRequest,
    BlueprintFullBookAcceptRequest,
    BlueprintFullBookCompilationRequest,
    BlueprintGenerateRequest,
    BlueprintRunControlRequest,
)
from app.blueprints.service import BlueprintRunService
from app.config.settings import get_settings
from app.llm.retry_policy import is_insufficient_balance_error
from app.novels.schemas import BookBriefUpdate, NovelProjectCreate
from app.novels.service import NovelProjectService
from scripts.r8_fixed_brief_policy import (
    BOOK_PROFILES,
    FALLBACK_CHAPTER_WORD_COUNT,
    build_arc_instruction,
    build_generation_instruction,
    build_chapter_plan_instruction,
    planning_token_budgets,
    project_identity,
)


OUTPUT = Path(os.environ["R8_BLUEPRINT_EVIDENCE_OUTPUT"])
AUTOBOOK = os.getenv("R8_AUTOBOOK_CONTRACT_SHA256", "")
_EVIDENCE_CREATED = False
STOP_AFTER_STAGE = os.getenv("R8_BLUEPRINT_STOP_AFTER_STAGE", "").strip().lower()
CHAPTER_PLAN_ADDITIONAL_INSTRUCTION = os.getenv(
    "R8_CHAPTER_PLAN_ADDITIONAL_INSTRUCTION", ""
).strip()
SUPERVISOR_DECISION_PROFILE = os.getenv(
    "R8_SUPERVISOR_DECISION_PROFILE", ""
).strip()
PROFILE = os.getenv("R8_BOOK_BRIEF_PROFILE", "mystery").strip().lower()
SUPERVISOR_DECISION_PROFILES = {
    "supervisor_approved_options_a_20261128": [
        {
            "decision_id": "P1",
            "title": "核心因果链的具体机制",
            "selected_option": "A",
            "requirement": (
                "结局因果链使用现有卷宗、北门封锁令文本与城主印比对记录"
                "交叉核验；责任归属保持待查，不预设任何角色有罪。"
            ),
        },
        {
            "decision_id": "P2",
            "title": "可核验证词的来源",
            "selected_option": "A",
            "requirement": (
                "关键证词由旧城区居民提供书面陈述，并须能与已有档案或时间记录核对。"
            ),
        },
        {
            "decision_id": "P3",
            "title": "证人保护方式",
            "selected_option": "A",
            "requirement": (
                "沈璃采取延迟公开与匿名引用保护证人；不得借此新增未经支持的机构或设备。"
            ),
        },
        {
            "decision_id": "P4",
            "title": "沈璃的私人代价",
            "selected_option": "A",
            "requirement": (
                "沈璃公开可证明的真相后失去职业位置；该代价必须由其公开证据的可追溯后果造成。"
            ),
        },
    ]
}
if STOP_AFTER_STAGE not in {"", "story_bible", "novel_plan"}:
    raise RuntimeError(
        "R8_BLUEPRINT_STOP_AFTER_STAGE must be story_bible or novel_plan"
    )
if PROFILE not in BOOK_PROFILES:
    raise RuntimeError(f"unsupported R8_BOOK_BRIEF_PROFILE: {PROFILE}")
CHAPTER_BATCH_INSTRUCTION = build_chapter_plan_instruction(
    PROFILE, additional=CHAPTER_PLAN_ADDITIONAL_INSTRUCTION,
)
if (
    SUPERVISOR_DECISION_PROFILE
    and SUPERVISOR_DECISION_PROFILE not in SUPERVISOR_DECISION_PROFILES
):
    raise RuntimeError("unsupported R8_SUPERVISOR_DECISION_PROFILE")
if SUPERVISOR_DECISION_PROFILE and PROFILE != "mystery":
    raise RuntimeError("the supervisor decision profile is specific to mystery")


def _stamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def _save(evidence: dict) -> None:
    global _EVIDENCE_CREATED
    if AUTOBOOK:
        from scripts.r8_blueprint_evidence import save_edition_evidence

        evidence["autobook_contract_sha256"] = AUTOBOOK
        save_edition_evidence(OUTPUT, evidence, create_only=not _EVIDENCE_CREATED)
        _EVIDENCE_CREATED = True
        return
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    with OUTPUT.open("w" if _EVIDENCE_CREATED else "x", encoding="utf-8") as handle:
        json.dump(evidence, handle, ensure_ascii=False, indent=2)
    _EVIDENCE_CREATED = True


async def main() -> None:
    global _EVIDENCE_CREATED
    previous = None
    if AUTOBOOK and OUTPUT.exists():
        from scripts.r8_autobook import load_interrupted_plan

        previous = load_interrupted_plan(
            OUTPUT,
            AUTOBOOK,
            balance_recovery_parent_sha256=os.getenv(
                "R8_BALANCE_RECOVERY_PARENT_SHA256"
            ),
        )
    elif OUTPUT.exists():
        raise RuntimeError("choose a new evidence path; existing evidence is immutable")
    profile = PROFILE
    if profile == "custom":
        manifest = json.loads((OUTPUT.parent / "preparation.json").read_bytes())
        brief = BookBriefUpdate.model_validate(manifest["frozen_author_brief"])
        provenance = {"author_brief_sha256": manifest["author_brief_sha256"]}
    else:
        fixture = build_fixed_book_brief(profile)
        brief = fixture.brief
        provenance = {"fixture_digest": fixture.fixture_digest}
    existing_novel_id = os.getenv("R8_BLUEPRINT_EXISTING_NOVEL_ID", "").strip()
    existing_run_id = os.getenv("R8_BLUEPRINT_EXISTING_RUN_ID", "").strip()
    existing_user_id = os.getenv("R8_BLUEPRINT_EXISTING_USER_ID", "").strip()
    if previous:
        existing_novel_id = previous["novel_id"]
        existing_run_id = previous["run_id"]
        existing_user_id = previous["user_id"]
    if existing_run_id and not existing_novel_id:
        raise RuntimeError("an existing run requires its novel id")
    if existing_novel_id and SUPERVISOR_DECISION_PROFILE:
        raise RuntimeError("existing novels use their current Brief, not a decision profile")
    approved_decisions = SUPERVISOR_DECISION_PROFILES.get(
        SUPERVISOR_DECISION_PROFILE,
        [],
    )
    blueprint_db_name = Path(os.environ["NOVELFORGE_BLUEPRINT_DB_PATH"]).name
    user_id = existing_user_id or (
        "r8-brief-edition-20260903T" + datetime.now().strftime("%H%M%S")
    )
    novels = NovelProjectService()
    service = BlueprintRunService(
        novel_service=novels, require_recurring_locations=bool(AUTOBOOK) and profile == "custom",
        outline_fallback_chapter_word_count=FALLBACK_CHAPTER_WORD_COUNT,
    )
    if existing_novel_id and existing_run_id:
        project = novels.get_project(existing_novel_id)
        user_id = existing_user_id or project.user_id
        saved_brief = novels.get_book_brief(existing_novel_id)
        if brief.genre and saved_brief.genre != brief.genre:
            raise RuntimeError("existing Book Brief genre differs from the requested fixed profile")
        run = service.get(existing_novel_id, existing_run_id, user_id)
        evidence: dict = {
            "schema_version": 1,
            "started_at": _stamp(),
            "profile": profile,
            **provenance,
            "user_id": user_id,
            "novel_id": project.novel_id,
            "project_revision": saved_brief.project_revision,
            "brief_ready": saved_brief.is_ready_for_outline,
            "brief_blocking_fields": saved_brief.blocking_fields,
            "supervisor_decision_profile": SUPERVISOR_DECISION_PROFILE or None,
            "supervisor_approved_decisions": approved_decisions,
            "book_brief_constraints": saved_brief.constraints,
            "book_brief_additional_requirements": saved_brief.additional_requirements,
            "run_id": run.run_id,
            "blueprint_db_name": blueprint_db_name,
            "events": [],
            "arc_batches": [],
            "chapter_batches": [],
        }
        if previous:
            if (previous["blueprint_db_name"] != blueprint_db_name or previous["profile"] != profile
                    or previous.get("source_brief_sha256") != hashlib.sha256(
                        json.dumps(saved_brief.model_dump(mode="json"), ensure_ascii=False,
                                   sort_keys=True, separators=(",", ":")).encode()
                    ).hexdigest()):
                raise RuntimeError("The original planning source has changed.")
            evidence = previous
            _EVIDENCE_CREATED = True
        evidence["events"].append(
            {
                "at": _stamp(),
                "stage": "resume_existing",
                "status": run.status,
                "revision": run.revision,
                "candidate_revision": run.candidate_revision,
            }
        )
        _save(evidence)
    else:
        if existing_novel_id:
            project = novels.get_project(existing_novel_id)
            if existing_user_id and existing_user_id != project.user_id:
                raise RuntimeError("existing novel owner differs from the requested user")
            user_id = project.user_id
            saved_brief = novels.get_book_brief(existing_novel_id)
            if saved_brief.genre != brief.genre:
                raise RuntimeError("existing Book Brief genre differs from the requested fixed profile")
            if not saved_brief.is_ready_for_outline:
                raise RuntimeError("current Book Brief is not ready for outline generation")
        else:
            title, genre = project_identity(profile, title=brief.title, genre=brief.genre, premise=brief.premise)
            project = novels.create_project(
                NovelProjectCreate(
                    user_id=user_id,
                    title=title,
                    genre=genre,
                    premise=brief.premise or "",
                    language=brief.language or "zh-CN",
                    target_word_count=brief.target_word_count or 80000,
                    style_guide=brief.style_guide or {},
                    constraints=brief.constraints or [],
                    metadata=(
                        provenance if profile == "custom" else
                        {"r8_fixture_profile": profile, "r8_fixture_digest": fixture.fixture_digest}
                    ),
                )
            )
            approved_constraints = list(brief.constraints or [])
            approved_constraints.extend(
                "主管已批准创作方向〔"
                + decision["decision_id"]
                + " / 选项 "
                + decision["selected_option"]
                + "〕："
                + decision["requirement"]
                for decision in approved_decisions
            )
            brief_update = brief.model_copy(
                update={
                    "expected_project_revision": 1,
                    "constraints": approved_constraints,
                }
            )
            saved_brief = novels.update_book_brief(
                project.novel_id,
                brief_update,
            )
        evidence = {
            "schema_version": 1,
            "started_at": _stamp(),
            "profile": profile,
            **provenance,
            "user_id": user_id,
            "novel_id": project.novel_id,
            "project_revision": saved_brief.project_revision,
            "brief_ready": saved_brief.is_ready_for_outline,
            "brief_blocking_fields": saved_brief.blocking_fields,
            "supervisor_decision_profile": SUPERVISOR_DECISION_PROFILE or None,
            "supervisor_approved_decisions": approved_decisions,
            "book_brief_constraints": saved_brief.constraints,
            "book_brief_additional_requirements": saved_brief.additional_requirements,
            "run_id": None,
            "blueprint_db_name": blueprint_db_name,
            "events": [],
            "arc_batches": [],
            "chapter_batches": [],
        }
        _save(evidence)

        request = BlueprintGenerateRequest(
            user_id=user_id,
            instruction=(
                (
                "严格依据当前 Book Brief 及其目标规模生成完整、可执行的悬疑蓝图。"
                "所有人物引用必须来自 Story Bible，所有章节 scene beat 的 order "
                "必须从 1 开始连续递增；保持公平推理和可核对物证。"
                "遵守 Brief 的物证不可篡改规则：不得新增物证自行显影、重现、"
                "变化或触发机制，不得让人物触摸、移动、拆解、取样或修改既有物证；"
                "不得自行添加特工突袭、销毁证据、隐藏文件或未知访客等未被 Brief 支持的情节。"
                "特别区分‘Brief 允许的材料类型’和‘Brief 已确认存在的具体材料’；"
                "未被来源明确建立的录音、信件、证人证词、历史动作、责任人、动机或私人代价"
                "不得写入世界、人物、时间线等正史字段；主管已批准创作方向是明确的 Brief 约束，"
                "必须作为作者层设计进入正史，但批准只覆盖条目明示的结果，不授权额外人物、动机、"
                "物证来源或机制。P1-P4 四个决策类别已经选定 A；不得为这些类别重新提出 A/B 选项、"
                "重复提案或要求再次批准。未被来源建立的具体机制、证词内容、证人身份、公开流程细节、"
                "责任人和动机保持待查，不要用新提案替代未知状态；本次 optional_proposals 必须为空数组。"
                "Book Brief.additional_requirements 中以‘主管已批准具体创作设计’标识的D类条目，"
                "与constraints中P类条目同样是已授权的作者设计来源。必须原义落实其中的事故机制、"
                "记录字段、证词边界、检索规则与职业后果，不得因它们比原始简介具体就删去。"
                "原文中的‘待作者批准采纳’等历史提案措辞已由主管批准标识解决，不得重新请求批准；"
                "但作者知道的历史事实不等于主角已知或已被证据证明，人物知识须随调查发展。"
                "不得依赖新设备、超自然能力、未授权物证操作或未经支持的角色罪责。"
                "Book Brief.constraints 中以‘主管已批准创作方向’标识的条目是明确授权的创作约束，"
                "必须进入 Story Bible 正史并具体落实；不得将这些已批准方向重新放入 optional_proposals，"
                "也不得弱化、替换为互斥的其他选项。已批准方向未指定的事实细节仍是未知，"
                "不能因为它们与批准方向有关就视为已经存在。"
                )
                if profile == "mystery" and not AUTOBOOK
                else build_generation_instruction(profile)
            ),
            provider="deepseek",
            model=None,
            use_memory=False,
            reasoning_effort=os.getenv("R8_BLUEPRINT_REASONING_EFFORT", "medium"),
            **planning_token_budgets(profile, automatic=bool(AUTOBOOK)),
        )
        created = service.create(
            project.novel_id,
            request,
            idempotency_key=f"r8-{profile}-" + OUTPUT.stem,
        )
        run = created.run
        evidence["run_id"] = run.run_id
        evidence["events"].append(
            {"at": _stamp(), "stage": "created", "status": run.status}
        )
        _save(evidence)

    settings = get_settings()
    source_brief = saved_brief.model_dump(mode="json")
    evidence["source_brief_sha256"] = hashlib.sha256(
        json.dumps(source_brief, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    evidence["model_configuration"] = {
        "provider": run.request.provider,
        "requested_model": run.request.model or settings.deepseek_model,
        "deepseek_model": settings.deepseek_model,
    }
    evidence["chapter_plan_instruction"] = {
        "additional_instruction_sha256": (
            hashlib.sha256(CHAPTER_PLAN_ADDITIONAL_INSTRUCTION.encode("utf-8")).hexdigest()
            if CHAPTER_PLAN_ADDITIONAL_INSTRUCTION
            else None
        ),
        "additional_instruction_characters": len(CHAPTER_PLAN_ADDITIONAL_INSTRUCTION),
        "additional_instruction_applied": bool(CHAPTER_PLAN_ADDITIONAL_INSTRUCTION),
    }
    _save(evidence)

    initial_stage = {
        "pending_story_bible": "story_bible",
        "pending_novel_plan": "novel_plan",
    }.get(run.status)
    stage_order = {"story_bible": 1, "novel_plan": 2}
    if STOP_AFTER_STAGE and (
        initial_stage is None
        or stage_order[initial_stage] > stage_order[STOP_AFTER_STAGE]
    ):
        raise RuntimeError(
            "requested stop stage precedes the run's current stage: "
            f"requested={STOP_AFTER_STAGE}, current={initial_stage or run.status}"
        )

    from scripts import r8_author_design

    design_enabled = False
    if AUTOBOOK:
        from scripts.r8_autobook import check_scope, digest as source_digest, sealed

        scope = sealed(OUTPUT.parent / "authorization.json")
        if source_digest(scope) != AUTOBOOK:
            raise RuntimeError("Planning authorization changed.")
        if "author_design_version" in scope:
            if (profile != "custom" or type(scope["author_design_version"]) is not int
                    or scope["author_design_version"] not in r8_author_design.SUPPORTED_VERSIONS):
                raise RuntimeError("Unknown author design authorization.")
            design_enabled = True

    def volume_retry() -> bool:
        from scripts.r8_autobook import can_retry_volume

        if not can_retry_volume(scope, evidence, run):
            return False
        r8_author_design.check_binding(
            scope, evidence, source_brief, run.story_bible_result.model_dump(mode="json"),
        )
        return True

    def novel_plan_retry() -> bool:
        from scripts.r8_autobook import can_retry_novel_plan

        return can_retry_novel_plan(evidence, run)

    for stage_attempt in r8_author_design.stage_numbers(
        evidence,
        enabled=design_enabled,
        volume_retry=volume_retry if design_enabled else None,
        novel_plan_retry=novel_plan_retry if AUTOBOOK else None,
    ):
        if run.status == "pending_story_bible":
            stage_name = "story_bible"
        elif run.status == "pending_novel_plan":
            stage_name = "novel_plan"
        else:
            break
        if stage_attempt == 5 and stage_name != "novel_plan":
            raise RuntimeError("Reserved attempt 5 cannot regenerate the Story Bible.")
        if AUTOBOOK:
            check_scope(scope)
        if design_enabled and stage_name == "story_bible":
            r8_author_design.generation_settings(
                scope["author_design_version"], evidence.get("author_design_calls", []),
            )
        evidence["stage_attempts"] = stage_attempt
        _save(evidence)
        try:
            design = None
            if design_enabled and stage_name == "story_bible":
                from app.planner.bootstrap import planner_agent_manager

                calls = evidence.setdefault("author_design_calls", [])
                if len(calls) >= 4 or source_digest(source_brief) != evidence["source_brief_sha256"]:
                    raise RuntimeError("Invalid author design history or Brief.")
                audit = await r8_author_design.propose(
                    source_brief, user_id, scope["model"], planner_agent_manager,
                    version=scope["author_design_version"], history=calls,
                )
                calls.append({**audit, "stage_attempt": stage_attempt})
                _save(evidence)
                r8_author_design.replay(source_brief, scope["model"], audit, history=calls[:-1])
                check_scope(scope)
                design = audit["content"]
            run = await service.resume(
                project.novel_id,
                run.run_id,
                BlueprintRunControlRequest(
                    user_id=user_id,
                    expected_revision=run.revision,
                ),
                author_design=design,
                direct_story_bible=design is not None and scope["author_design_version"] >= 4,
                require_explicit_midpoints=bool(AUTOBOOK) and scope.get("finding_schema_version", 1) >= 16,
            )
            evidence["events"].append(
                {
                    "at": _stamp(),
                    "stage": stage_name,
                    "attempt": stage_attempt,
                    "status": run.status,
                    "revision": run.revision,
                    "candidate_revision": run.candidate_revision,
                }
            )
        except Exception as exc:
            evidence["events"].append(
                {
                    "at": _stamp(),
                    "stage": stage_name,
                    "attempt": stage_attempt,
                    "status": "error",
                    "error": str(exc)[:2000],
                }
            )
            # A failed stage may still persist a new candidate revision and
            # advance the optimistic-concurrency revision before raising a
            # validation error.  Reload the run so the next bounded retry
            # uses the current revision instead of replaying a stale one.
            try:
                run = service.get(project.novel_id, run.run_id, user_id)
                evidence["events"][-1]["reloaded_revision"] = run.revision
                evidence["events"][-1]["reloaded_status"] = run.status
            except Exception as reload_exc:
                evidence["events"][-1]["reload_error"] = str(reload_exc)[:1000]
            if is_insufficient_balance_error(exc):
                evidence["events"][-1]["provider_insufficient_balance"] = True
                _save(evidence)
                raise
            if STOP_AFTER_STAGE == stage_name:
                evidence["events"][-1]["stopped_after_requested_stage"] = True
                _save(evidence)
                break
            _save(evidence)
            continue
        _save(evidence)
        if STOP_AFTER_STAGE == stage_name:
            evidence["events"][-1]["stopped_after_requested_stage"] = True
            _save(evidence)
            break

    if STOP_AFTER_STAGE:
        target_status = {
            "story_bible": "pending_novel_plan",
            "novel_plan": "ready",
        }[STOP_AFTER_STAGE]
        target_reached = run.status == target_status
        evidence["stopped_after_stage"] = STOP_AFTER_STAGE
        evidence["stop_target_reached"] = target_reached
        evidence["final_status"] = run.status
        evidence["final_revision"] = run.revision
        evidence["candidate_revision"] = run.candidate_revision
        evidence["finished_at"] = _stamp()
        _save(evidence)
        print(
            json.dumps(
                {
                    "status": run.status,
                    "stopped_after_stage": STOP_AFTER_STAGE,
                    "revision": run.revision,
                    "candidate_revision": run.candidate_revision,
                },
                ensure_ascii=False,
            )
        )
        if not target_reached:
            raise RuntimeError(
                f"requested stop stage was not reached: {STOP_AFTER_STAGE}; "
                f"status={run.status}"
            )
        return

    if run.status != "ready":
        raise RuntimeError(f"Blueprint candidate did not become ready: {run.status}")

    if AUTOBOOK:
        from scripts.r8_autobook import require_resolved_outline

        # The automatic path cannot supply a manual confirmation. Check the
        # same immutable report before paying to generate any downstream plans.
        require_resolved_outline(
            run.coverage.model_dump(mode="json") if run.coverage else None,
            brief=run.book_brief.model_dump(mode="json"),
            story_bible=run.story_bible_result.candidate.model_dump(mode="json"),
            novel_plan=run.novel_plan_result.candidate.model_dump(mode="json"),
        )

    artifact = run.full_book_compilation_artifact
    if artifact is None or artifact.is_stale:
        compilation_request = BlueprintFullBookCompilationRequest(
            user_id=user_id,
            expected_revision=run.revision,
            preferred_arc_chapter_count=4,
            fallback_chapter_word_count=FALLBACK_CHAPTER_WORD_COUNT,
            tolerance_ratio=0.05,
        )
        run = service.save_full_book_compilation(
            project.novel_id,
            run.run_id,
            compilation_request,
        )
        artifact = run.full_book_compilation_artifact
    if artifact is None:
        raise RuntimeError("Full-book compilation was not persisted")
    evidence["events"].append(
        {
            "at": _stamp(),
            "stage": "full_book_compilation",
            "status": run.status,
            "revision": run.revision,
            "compilation_revision": artifact.compilation_revision,
            "chapter_count": len(artifact.compilation.chapters),
            "arc_count": len(artifact.compilation.arcs),
            "word_count": artifact.compilation.compiled_word_count,
        }
    )
    _save(evidence)

    arc_attempts = evidence.get("arc_attempts", 0)
    while True:
        arc_attempts += 1
        if arc_attempts > 20:
            raise RuntimeError("Arc candidate generation exceeded bounded attempts")
        evidence["arc_attempts"] = arc_attempts
        _save(evidence)
        result = await service.generate_arc_candidate_batch(
            project.novel_id,
            run.run_id,
            BlueprintArcBatchGenerateRequest(
                user_id=user_id,
                expected_revision=run.revision,
                max_items=5,
                retry_failed=True,
                instruction=build_arc_instruction(profile),
            ),
        )
        run = result.run
        evidence["arc_batches"].append(
            {
                "provider_insufficient_balance": result.provider_insufficient_balance,
                "at": _stamp(),
                "attempt": arc_attempts,
                "status": run.status,
                "revision": run.revision,
                "claimed_count": result.claimed_count,
                "ready_count": result.ready_count,
                "failed_count": result.failed_count,
                "remaining_count": result.remaining_count,
                "failed_candidates": [
                    {
                        "volume_number": item.volume_number,
                        "arc_number": item.arc_number,
                        "candidate_revision": item.candidate_revision,
                        "error": (item.error or "")[:1200],
                    }
                    for item in result.items if item.status == "failed" and not item.is_stale
                ],
            }
        )
        _save(evidence)
        if result.provider_insufficient_balance:
            raise RuntimeError("Arc generation stopped: provider_insufficient_balance (HTTP 402)")
        if AUTOBOOK and result.failed_count:
            from scripts.r8_autobook import check_arc_failures

            check_arc_failures(evidence)
        if result.remaining_count == 0:
            break
        if result.claimed_count == 0 and result.failed_count == 0:
            raise RuntimeError("Arc generation made no progress")

    chapter_attempts = evidence.get("chapter_attempts", 0)
    chapter_failure_counts: dict[int, int] = {}
    previous_chapter_failure_digests: dict[int, str] = {}
    if previous:
        from scripts.r8_autobook import prior_chapter_failures

        chapter_failure_counts, previous_chapter_failure_digests = prior_chapter_failures(previous)
    while True:
        chapter_attempts += 1
        if chapter_attempts > 30:
            raise RuntimeError(
                "Chapter candidate generation exceeded bounded attempts"
            )
        evidence["chapter_attempts"] = chapter_attempts
        _save(evidence)
        result = await service.generate_chapter_candidate_batch(
            project.novel_id,
            run.run_id,
            BlueprintChapterBatchGenerateRequest(
                user_id=user_id,
                expected_revision=run.revision,
                max_items=5,
                retry_failed=True,
                instruction=CHAPTER_BATCH_INSTRUCTION,
            ),
        )
        run = result.run
        # The service also returns previous heads to display their history.
        # Only a newly claimed coordinate can spend another retry this batch.
        claimed_numbers = set(result.claimed_chapter_numbers)
        failed_candidates = [
            {
                "chapter_number": item.chapter_number,
                "candidate_revision": item.candidate_revision,
                "error": (item.error or "")[:1200],
            }
            for item in result.items
            if item.status == "failed" and not item.is_stale
            and item.chapter_number in claimed_numbers
        ]
        evidence["chapter_batches"].append(
            {
                "claimed_chapter_numbers": result.claimed_chapter_numbers,
                "provider_insufficient_balance": result.provider_insufficient_balance,
                "at": _stamp(),
                "attempt": chapter_attempts,
                "status": run.status,
                "revision": run.revision,
                "claimed_count": result.claimed_count,
                "ready_count": result.ready_count,
                "failed_count": result.failed_count,
                "remaining_count": result.remaining_count,
                "blocked_by_arc_count": result.blocked_by_arc_count,
                "failed_candidates": failed_candidates,
            }
        )
        _save(evidence)
        if result.provider_insufficient_balance:
            raise RuntimeError("Chapter generation stopped: provider_insufficient_balance (HTTP 402)")
        repeated_failures: list[dict[str, object]] = []
        for failure in failed_candidates:
            error = str(failure["error"])
            # Later chapters are deliberately failed without a model call if
            # an earlier planned chapter is missing. Those are dependency
            # blockers, not independent retry failures.
            if error.startswith(
                "Chapter generation requires all preceding fresh candidates"
            ):
                continue
            chapter_number = int(failure["chapter_number"])
            digest = hashlib.sha256(error.encode("utf-8")).hexdigest()
            previous = previous_chapter_failure_digests.get(chapter_number)
            chapter_failure_counts[chapter_number] = (
                chapter_failure_counts.get(chapter_number, 0) + 1
            )
            previous_chapter_failure_digests[chapter_number] = digest
            if previous == digest or chapter_failure_counts[chapter_number] >= 4:
                repeated_failures.append(
                    {
                        "chapter_number": chapter_number,
                        "attempt_count": chapter_failure_counts[chapter_number],
                        "error": error,
                    }
                )
        if repeated_failures:
            evidence["events"].append(
                {
                    "at": _stamp(),
                    "stage": "chapter_generation_stopped_repeated_failure",
                    "failures": repeated_failures,
                }
            )
            _save(evidence)
            raise RuntimeError(
                "Chapter generation stopped after a repeated or exhausted "
                "per-chapter failure; original candidates and errors were preserved."
            )
        if result.remaining_count == 0:
            break
        if result.claimed_count == 0 and result.failed_count == 0:
            raise RuntimeError("Chapter generation made no progress")

    validation = service.validate_full_book_blueprint(
        project.novel_id,
        run.run_id,
        user_id,
    )
    evidence["validation"] = validation.model_dump(mode="json")
    _save(evidence)
    if not validation.acceptance_allowed:
        raise RuntimeError(
            "Full-book validation blocked acceptance: "
            + "; ".join(issue.code for issue in validation.issues)
        )

    accept_full_book = os.getenv(
        "R8_BLUEPRINT_ACCEPT_FULL_BOOK",
        "false",
    ).strip().lower() in {"1", "true", "yes", "on"}
    if not accept_full_book:
        evidence["full_book_acceptance"] = {
            "at": _stamp(),
            "status": "skipped_for_audit",
            "revision": run.revision,
            "accepted_story_arc_count": 0,
            "accepted_chapter_plan_count": 0,
            "authoritative_persisted": False,
            "full_book_acceptance_complete": False,
        }
        evidence["finished_at"] = _stamp()
        _save(evidence)
        print(json.dumps(evidence["full_book_acceptance"], ensure_ascii=False))
        return

    confirmation = False
    if AUTOBOOK:
        from scripts.r8_autobook import review_before_acceptance

        run = await review_before_acceptance(
            evidence, saved_brief, run, _save, root=OUTPUT.parent, contract_digest=AUTOBOOK, service=service,
        )
    if validation.requires_unresolved_confirmation:
        from scripts.r8_requirement_review import verify_requirement_review

        evidence["requirement_review"] = verify_requirement_review(
            root=Path(os.environ["R8_ISOLATED_DATA_ROOT"]),
            database=Path(os.environ["NOVELFORGE_BLUEPRINT_DB_PATH"]),
            profile=profile, model=settings.deepseek_model, run_id=run.run_id,
            revision=run.revision,
            decision_sha256=os.getenv("R8_BLUEPRINT_REQUIREMENT_REVIEW_SHA256", "").strip(),
            unresolved_ids={
                r.requirement_id for r in run.coverage.requirements if r.status == "unresolved"
            },
        )
        _save(evidence)
        confirmation = True

    accepted_full_book = service.accept_full_book(
        project.novel_id,
        run.run_id,
        BlueprintFullBookAcceptRequest(
            user_id=user_id,
            expected_revision=run.revision,
            confirm_unresolved_requirements=confirmation,
            lease_seconds=900,
        ),
    )
    run = accepted_full_book.run
    evidence["full_book_acceptance"] = {
        "at": _stamp(),
        "status": run.status,
        "revision": run.revision,
        "accepted_story_arc_count": accepted_full_book.accepted_story_arc_count,
        "accepted_chapter_plan_count": accepted_full_book.accepted_chapter_plan_count,
        "authoritative_persisted": run.authoritative_persisted,
        "full_book_acceptance_complete": run.full_book_acceptance_complete,
    }
    evidence["finished_at"] = _stamp()
    _save(evidence)
    print(json.dumps(evidence["full_book_acceptance"], ensure_ascii=False))


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception as exc:
        try:
            if _EVIDENCE_CREATED and OUTPUT.is_file():
                failed_evidence = json.loads(
                    OUTPUT.read_text(encoding="utf-8")
                )
                failed_evidence["finished_at"] = _stamp()
                failed_evidence["error"] = {
                    "type": type(exc).__name__,
                    "message": str(exc)[:2000],
                }
                _save(failed_evidence)
        except Exception as evidence_exc:
            print(
                json.dumps(
                    {
                        "status": "evidence_write_error",
                        "error": str(evidence_exc),
                    },
                    ensure_ascii=False,
                )
            )
        print(json.dumps({"status": "error", "error": str(exc)}, ensure_ascii=False))
        traceback.print_exc()
        raise
