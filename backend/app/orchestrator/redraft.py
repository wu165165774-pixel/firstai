"""Explicit rejection of a failed review and one independently authorized draft.

Only a trusted orchestration command can supply the decision. The old run and
the original production authorization remain immutable. No approval is granted.
"""
from __future__ import annotations

import hashlib
import sqlite3
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StrictInt, TypeAdapter

from app.workflows.attempts import lineage_attempts, nonretryable_workflow_blocker
from app.workflows.dialogue_revision import DIALOGUE, DialoguePassage
from app.workflows.continuity_patch import PatchPlan
from app.workflows.continuity_repair import SOURCE_EDIT, ContinuityRepair, SceneCorrection, source_fingerprint
from app.workflows.length_edit import ACTION, ACTIONS, RESIDUAL, LengthEditSource, result_digest
from app.workflows.schemas import ChapterWorkflowRequest
from .storage import NovelOrchestrationConflictError


class _Decision(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, frozen=True)

    decision_id: str = Field(min_length=1, max_length=128)
    decided_by: str = Field(min_length=1, max_length=256)
    expires_at: AwareDatetime
    authorization_id: str
    authorization_revision: StrictInt
    novel_id: str
    user_id: str
    orchestration_id: str
    expected_revision: StrictInt
    chapter_number: StrictInt
    chapter_plan_id: str
    chapter_plan_revision: StrictInt
    root_run_id: str
    rejected_run_id: str
    rejected_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    terminal_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    spent_attempts: StrictInt = Field(ge=1)
    excerpts: tuple[str, ...] = Field(min_length=1, max_length=12)
    reason: str = Field(min_length=1, max_length=1000)
    editorial_direction: str = Field(min_length=1, max_length=1200)
    review_reasoning_effort: Literal["none"]


class RedraftDecision(_Decision):
    action: Literal["reject_and_redraft_once"]


class BudgetedReviewRejection(_Decision):
    """Reject a retained, unapproved draft before the queue budget is exhausted."""

    action: Literal["reject_review_within_budget_once"]
    rejected_result_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


class ObligationRedraftDecision(_Decision):
    """One explicit rejection of a draft reviewed without the planned payoff."""

    action: Literal["reject_misgrounded_draft_once"]
    registry_id: str = Field(min_length=1, max_length=128)
    plan_revision: StrictInt = Field(ge=1)
    planned_target: str = Field(min_length=1, max_length=4000)


class RejectedReviewContinuation(ObligationRedraftDecision):
    """Finish the interrupted revision rounds on the same rejected prose."""

    action: Literal["continue_rejected_review_once"]
    review_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


class TransitionCorrectionDecision(ObligationRedraftDecision):
    """Reject a retained draft after legacy feedback misidentified a transition as an absent ID."""

    action: Literal["reject_misreported_transition_once"]
    reviewed_run_id: str = Field(min_length=1, max_length=128)
    reviewed_result_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    failed_result_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    closing_state: str = Field(min_length=1, max_length=4000)


class CrashReplayDecision(_Decision):
    """Separate technical authorization. Never replay a scored or retained draft."""

    action: Literal["replay_crashed_redraft_once"]
    crashed_run_id: str = Field(min_length=1)
    crash_error: Literal["'ProposedCharacterStateDelta' object has no attribute 'evidence'"]
    fixed_workflow_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


class AppendixCorrection(_Decision):
    """One commissioned full edit after a proven, rejected automatic extension."""

    action: Literal["edit_before_rejected_extension"]
    base_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    extension_excerpt: str = Field(min_length=8, max_length=512)
    closing_state: str = Field(min_length=1, max_length=4000)
    review_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


class EmptyDraftReplay(AppendixCorrection):
    """A new technical grant for a thinking-only response. No second edit."""

    action: Literal["recover_empty_completion_once"]
    crashed_run_id: str = Field(min_length=1)


class LengthEditDecision(_Decision):
    """Independent of drafting retries. The edit scope is fixed in code."""

    action: Literal["compact_reviewed_chapter_once", "compact_remaining_narration_once"]
    result_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


class DialogueReviewDecision(_Decision):
    """A specific, independently reviewed action conflict in a dialogue scene."""

    action: Literal["resolve_dialogue_continuity"]
    result_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    base_run_id: str = Field(min_length=1, max_length=128)
    base_result_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    review_excerpt: str = Field(min_length=12, max_length=512)
    object_term: str = Field(min_length=2, max_length=32)
    superseded_action: str = Field(min_length=8, max_length=240)
    retained_action: str = Field(min_length=8, max_length=240)
    passages: tuple[DialoguePassage, ...] = Field(min_length=1, max_length=4)


class SourceEditDecision(_Decision):
    """Single bounded editorial commission for a legacy run missing dependency grounding."""

    action: Literal["correct_legacy_source_conflicts"]
    result_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    sources_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    repair: ContinuityRepair
    patches: PatchPlan
    directions: tuple[str, ...] = Field(min_length=1, max_length=12)

    @property
    def job_key(self) -> str:
        return f"source-edit:{self.orchestration_id}:{self.chapter_number}"

    def load(self, parent: dict, request: ChapterWorkflowRequest) -> SceneCorrection:
        from app.workflows.chapter_workflow import ChapterWorkflow

        original = parent["request"]
        result = parent["result"]
        metadata = result["metadata"]
        old = original["metadata"]
        new = request.metadata
        auth = new["production_authorization"]
        proof = self.model_dump(mode="json")
        previous = old.get("reviewed_redraft") or {}
        prior_allowed = not previous or previous.get("action") == "reject_misreported_transition_once"
        ignored = {"instruction", "metadata", "auto_rewrite", "max_revision_rounds", "review_reasoning_effort"}
        target = result.get("quality_gate_reasons", [])
        committee = result["committee_report"]
        if (not prior_allowed or not self.authorization_id or self.decision_id == self.authorization_id
                or "accepted_dependency_sources" in metadata
                or "accepted_dependency_sources" in old or self.patches.proof_issues
                or parent["run_id"] != self.rejected_run_id or parent["root_run_id"] != self.root_run_id
                or (parent["user_id"], parent["novel_id"]) != (self.user_id, self.novel_id)
                or (request.user_id, request.novel_id) != (self.user_id, self.novel_id)
                or request.chapter_plan_id != self.chapter_plan_id or request.chapter_plan_revision != self.chapter_plan_revision
                or request.provider != "deepseek" or request.auto_rewrite or request.max_revision_rounds
                or request.review_reasoning_effort != self.review_reasoning_effort
                or new.get("resumed_from_run_id") or new.get("scene_checkpoint") or new.get("disable_segmented_draft")
                or new.get("orchestration_id") != self.orchestration_id
                or new.get("orchestration_revision") != self.expected_revision
                or new.get("reviewed_redraft") != proof
                or auth.get("production_mode") != "authorized_auto" or auth.get("authorization_id") != self.authorization_id
                or auth.get("authorization_revision") != self.authorization_revision
                or self.expires_at > datetime.fromisoformat(auth["authorization_expires_at"])
                or self.spent_attempts != new.get("max_chapter_attempts", 0) + int(bool(previous))
                or any(old.get(k) != new.get(k) for k in (
                    "production_authorization", "orchestration_id", "orchestration_sequence_no", "max_chapter_attempts"))
                or any(original.get(k) != v for k, v in request.model_dump(mode="json").items() if k not in ignored)
                or metadata["chapter_number"] != self.chapter_number
                or metadata.get("production_authorization") != auth
                or any(c.chapter >= self.chapter_number for c in self.repair.conflicts)
                or metadata.get("reviewed_redraft") != old.get("reviewed_redraft")
                or hashlib.sha256(parent["latest_content"].encode()).hexdigest() != self.rejected_sha256
                or self.excerpts != tuple(c.rejected_quote for c in self.repair.conflicts)
                or len(self.directions) != len(self.patches.ends)
                or any(not 1 <= len(x) <= 500 for x in self.directions)
                or len(target) != 1 or not target[0].startswith("story_state_obligation:")
                or not target[0].endswith(":foreshadow_payoff_due")
                or result["status"] != "max_revisions_reached" or result.get("consistency_conflicts")
                or committee["decision"] != "targeted_rewrite" or committee["hard_gate_failures"] != target
                or committee.get("quality_regressions") or result.get("unresolved_issue_ids")):
            raise ValueError("The draft, grounding history, budget or review policy is not eligible for this edit.")
        final, _ = ChapterWorkflow._parse_review_salvaging_candidate_facts(
            result["review_raw"], chapter_number=self.chapter_number,
        )
        if (not final.approved or final.issues or final.scores_inferred
                or final.scores.model_dump() != result["quality_scores"]
                or result["review_raw_history"][-1:] != [result["review_raw"]]
                or not any(s["stage"] == "review" and s["success"] and s["finish_reason"] == "stop"
                           and s["content"] == result["review_raw"] and s["metadata"].get("committee_report") == committee
                           for s in result["workflow_steps"])):
            raise ValueError("Unverified prior review.")
        if self.repair.keep_paragraphs[-1] > self.patches.ends[-1]:
            raise ValueError("Invalid retained paragraph coordinates.")
        mapping = tuple(next(i for i, end in enumerate(self.patches.ends, 1) if n <= end)
                        for n in self.repair.keep_paragraphs)
        edit = SceneCorrection.from_retained(parent, self.repair, self.directions, mapping, self.result_sha256)
        lines = [p for p in edit.original.splitlines() if p.strip()]
        for conflict in self.repair.conflicts:
            hits = [i for i, p in enumerate(lines, 1) if conflict.rejected_quote in p]
            if (len(hits) != 1 or conflict.scene > len(self.patches.ends)
                    or not ((0,) + self.patches.ends)[conflict.scene-1] < hits[0] <= self.patches.ends[conflict.scene-1]
                    or hits[0] in self.repair.keep_paragraphs):
                raise ValueError("Every disputed quotation must be in the commissioned scene and range.")
        return replace(edit, patches=self.patches, commission_sha256=result_digest(proof),
                       sources_sha256=self.sources_sha256)

    def check_context(self, parent: dict, metadata: dict) -> None:
        old = parent["result"]["metadata"]
        if (source_fingerprint(metadata) != self.sources_sha256
                or source_fingerprint({**old, "accepted_dependency_sources": metadata["accepted_dependency_sources"]})
                != self.sources_sha256):
            raise ValueError("Accepted chapters, scene plan or story state changed.")
        sources = {s["chapter_number"]: (s["revision"], s["content_sha256"])
                   for s in metadata["accepted_dependency_sources"]}
        if (any(sources.get(c.chapter) != (c.revision, c.content_sha256) for c in self.repair.conflicts)
                or any(sources.get(r.chapter) != (r.revision, r.sha256) for r in self.patches.references)):
            raise ValueError("Correction citations diverged from the accepted versions.")

    def replay(self, parent: dict, child: dict) -> None:
        from app.workflows.chapter_workflow import ChapterWorkflow
        from app.workflows.schemas import ChapterWorkflowResult

        request = ChapterWorkflowRequest.model_validate(child["request"])
        edit = self.load(parent, request)
        result = ChapterWorkflowResult.model_validate(child["result"])
        self.check_context(parent, result.metadata)
        if (child["root_run_id"] != self.root_run_id or child["parent_run_id"] != self.rejected_run_id
                or child["workflow_type"] != "chapter_production" or child["latest_content"] != result.final_content
                or bool(child["quality_gate_passed"]) != result.quality_gate_passed
                or result.metadata.get("reviewed_redraft") != self.model_dump(mode="json")
                or result.metadata["target_word_count"] != parent["result"]["metadata"]["target_word_count"]
                or any(s.provider != request.provider or s.model != request.model for s in result.workflow_steps
                       if s.success and s.stage in {"draft", "review"})):
            raise ValueError("Source edit is not the commissioned child.")
        length = ChapterWorkflow._chapter_length(result.metadata["target_word_count"], request.metadata)
        patch = self.patches.bind(edit.original, self.repair.keep_paragraphs, edit.keep_by_scene,
                                  length, len(self.directions))
        edit.verify_patch_result(patch, result)


Decision = (RedraftDecision | BudgetedReviewRejection | ObligationRedraftDecision | RejectedReviewContinuation
            | CrashReplayDecision | AppendixCorrection | EmptyDraftReplay | LengthEditDecision
            | DialogueReviewDecision | TransitionCorrectionDecision | SourceEditDecision)
DECISION_ADAPTER = TypeAdapter(Decision)


def _source(decision: Decision) -> str:
    return (decision.crashed_run_id if isinstance(decision, (CrashReplayDecision, EmptyDraftReplay))
            else decision.rejected_run_id)


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise NovelOrchestrationConflictError(message)


def _check_time(detail: Any, decision: Decision) -> None:
    expiry = detail.workflow.authorization_expires_at
    _require(expiry is not None and datetime.now(timezone.utc) < decision.expires_at <= expiry,
             "Redraft authorization expired or exceeds the original production window.")


def verify_empty_completion(failed: dict, decision: EmptyDraftReplay, replacement: dict) -> None:
    """Bind one zero-output request to the exact unchanged non-thinking replacement."""
    old = failed["request"]
    original = AppendixCorrection.model_validate(old["metadata"]["reviewed_redraft"])
    result = failed.get("result") or {}
    steps = result.get("workflow_steps") or []
    step = steps[0] if len(steps) == 1 else {}
    budget = (result.get("metadata") or {}).get("effective_chapter_max_tokens")
    prior = original.model_dump()
    same = set(prior) - {"action", "reason", "decision_id", "decided_by", "terminal_sha256",
                         "expected_revision", "spent_attempts", "expires_at"}
    _require(
        failed["run_id"] == decision.crashed_run_id and failed["root_run_id"] == decision.root_run_id
        and failed["parent_run_id"] == decision.rejected_run_id
        and failed["execution_status"] == "dead_letter" and not failed["resumable"]
        and not failed["latest_content"] and not failed["quality_gate_passed"]
        and failed["workflow_status"] == result.get("status") == "draft_failed"
        and result.get("draft") == result.get("final_content") == step.get("content") == ""
        and result.get("revision_rounds") == 0 and not result.get("review_report")
        and not result.get("review_raw") and not result.get("review_history")
        and not result.get("committee_report") and not result.get("quality_gate_passed")
        and step.get("provider") == old["provider"] == "deepseek" and step.get("model") == old["model"]
        and step.get("stage") == "draft" and step.get("finish_reason") == "length"
        and step.get("success") is True and step.get("metadata", {}).get("thinking_enabled") is True
        and type(budget) is int and budget > 0 and step.get("completion_tokens") == budget
        and old["chapter_reasoning_effort"] != "none" and replacement["chapter_reasoning_effort"] == "none"
        and decision.expires_at <= original.expires_at and decision.spent_attempts == original.spent_attempts + 1
        and all(getattr(decision, key) == prior[key] for key in same)
        and replacement == {
            **old, "chapter_reasoning_effort": "none",
            "metadata": {**old["metadata"], "orchestration_revision": decision.expected_revision,
                         "reviewed_redraft": decision.model_dump(mode="json")},
        },
        "Technical recovery requires exactly one thinking-only empty draft and an unchanged edit.",
    )


def extension_source(parent: dict, decision: AppendixCorrection) -> str:
    """Locate a pre-extension revision. No review content is reused as instructions."""
    result = parent.get("result") or {}
    steps = [s for s in result.get("workflow_steps", []) if s.get("stage") == "rewrite"]
    _require(len(steps) >= 2, "No recorded automatic extension.")
    before, extension = steps[-2:]
    base = before.get("content") or ""
    body = parent.get("latest_content") or ""
    report = result.get("committee_report") or {}
    raw = result.get("review_raw") or ""
    _require(
        parent.get("run_id") == decision.rejected_run_id
        and parent.get("root_run_id") == decision.root_run_id
        and parent.get("workflow_status") == result.get("status") == "review_required"
        and not parent.get("quality_gate_passed")
        and nonretryable_workflow_blocker(result.get("metadata") or {}) == "specialist_review_scope_requires_human_review"
        and report.get("decision") == "review_required"
        and (report.get("rewrite_scope") or {}).get("scope") == "review"
        and not report.get("critic_failures")
        and (result.get("review_report") or {}).get("approved") is False
        and raw and hashlib.sha256(raw.encode()).hexdigest() == decision.review_sha256
        and before.get("round_index") == extension.get("round_index") == result.get("revision_rounds")
        and all(s.get("success") and s.get("provider") == "deepseek"
                and s.get("finish_reason") == "stop" for s in (before, extension))
        and before["metadata"].get("rewrite_mode") == "full_revision"
        and extension["metadata"].get("rewrite_mode") == "stagnation_recovery_continuation"
        and base and body == extension.get("content") == result.get("final_content")
        and body.startswith(base + "\n") and decision.extension_excerpt in body[len(base):]
        and decision.extension_excerpt not in base and all(q.strip() and q in base for q in decision.excerpts)
        and hashlib.sha256(base.encode()).hexdigest() == decision.base_sha256
        and hashlib.sha256(body.encode()).hexdigest() == decision.rejected_sha256,
        "Rejected extension, original full revision or review evidence changed.",
    )
    return base


def _check_missing_payoff(detail: Any, parent: dict, decision: ObligationRedraftDecision) -> None:
    result = parent.get("result") or {}
    metadata = result.get("metadata") or {}
    committee = result.get("committee_report") or {}
    reason = f"story_state_obligation:{decision.registry_id}:foreshadow_payoff_due"
    _require(
        detail.status == "failed"
        and detail.error == f"chapter_attempt_limit_reached: chapter={decision.chapter_number}"
        and parent.get("workflow_status") == metadata.get("termination_reason") == "max_revisions_reached"
        and metadata.get("story_state_obligation_plan_revision") == decision.plan_revision
        and "story_state_obligation_targets" not in metadata
        and reason in result.get("quality_gate_reasons", [])
        and reason in committee.get("hard_gate_failures", [])
        and committee.get("decision") == "targeted_rewrite"
        and not committee.get("critic_failures")
        and any(
            issue.get("category") == "foreshadow_payoff"
            and decision.registry_id in issue.get("issue", "")
            and issue.get("evidence") in decision.excerpts
            for issue in (result.get("review_report") or {}).get("issues", [])
        ),
        "A missing payoff target must match the exhausted Workflow and cited review finding.",
    )


def check_transition_correction(parent: dict, reviewed: dict, decision: TransitionCorrectionDecision) -> None:
    """Replay the rejected review and its unchanged failed parse, never salvage its score."""
    failed = parent.get("result") or {}
    result = reviewed.get("result") or {}
    body = parent.get("latest_content")
    steps = failed.get("workflow_steps") or []
    registry = decision.registry_id
    reason = f"story_state_obligation:{registry}:foreshadow_payoff_due"
    panel = result.get("committee_report") or {}
    history = result.get("review_history") or []
    attempts = [s for s in result.get("workflow_steps", []) if s.get("stage") == "review"]
    _require(
        parent["run_id"] == decision.rejected_run_id and reviewed["run_id"] == decision.reviewed_run_id
        and parent["parent_run_id"] == reviewed["run_id"]
        and parent["request"]["metadata"].get("resumed_from_run_id") == reviewed["run_id"]
        and parent["workflow_status"] == failed.get("status") == "review_parse_failed"
        and not failed.get("review_report") and not failed.get("review_history")
        and result_digest(failed) == decision.failed_result_sha256
        and result_digest(result) == decision.reviewed_result_sha256
        and steps and steps[0].get("finish_reason") == "checkpoint" and steps[0].get("content") == body
        and all(s.get("stage") == "review" for s in steps[1:])
        and steps[-1].get("metadata", {}).get("review_parse_error")
        and body and body == failed.get("final_content") == reviewed.get("latest_content") == result.get("final_content")
        and hashlib.sha256(body.encode()).hexdigest() == decision.rejected_sha256
        and all(q.strip() and q in body for q in decision.excerpts)
        and all(r["root_run_id"] == decision.root_run_id and not r["quality_gate_passed"]
                and r["execution_status"] == "resumable" and r["workflow_type"] == "chapter_production"
                and r["request"].get("chapter_plan_id") == decision.chapter_plan_id
                and r["request"].get("chapter_plan_revision") == decision.chapter_plan_revision
                and r["request"].get("provider") == "deepseek" and r["novel_id"] == decision.novel_id
                and r["user_id"] == decision.user_id for r in (parent, reviewed))
        and all(m.get("story_state_obligation_plan_revision") == decision.plan_revision
                and (m.get("story_state_obligation_targets") or {}).get(registry) == decision.planned_target
                for m in (failed["metadata"], result["metadata"]))
        and reviewed["workflow_status"] == result.get("status") == "max_revisions_reached"
        and reason in result.get("quality_gate_reasons", []) and reason in panel.get("hard_gate_failures", [])
        and panel.get("decision") == "targeted_rewrite" and not panel.get("critic_failures")
        and len(history) >= 2 and history[-1] == result.get("review_report")
        and all(report.get("approved") and not report.get("issues") and any(
            item.get("foreshadow_id") == registry and item.get("after") == "reinforced"
            for item in (report.get("story_state_proposal") or {}).get("foreshadow_changes", [])
        ) for report in history)
        and any(item.get("foreshadow_id") == registry and item["evidence"]["excerpt"] in decision.excerpts
                for item in history[-1]["story_state_proposal"]["foreshadow_changes"])
        and sum(registry in (s["metadata"].get("missing_story_state_obligation_ids") or [])
                for s in attempts) >= 2
        and not any("incomplete_registry_transitions" in s["metadata"] for s in attempts),
        "The retained draft does not prove repeated legacy transition feedback and a failed same-text review.",
    )


def prepare_redraft(service: Any, detail: Any, decision: Decision) -> ChapterWorkflowRequest:
    """Validate the rejected body, retained issues, plan and independently frozen decision."""
    step = service._current_step(detail)
    policy = detail.workflow
    _require(
        detail.status in {"waiting_for_workflow", "failed"}
        and (detail.novel_id, detail.user_id, detail.orchestration_id, detail.revision)
        == (decision.novel_id, decision.user_id, decision.orchestration_id, decision.expected_revision)
        and (step.chapter_number, step.chapter_plan_id, step.chapter_plan_revision, step.workflow_run_id)
        == (decision.chapter_number, decision.chapter_plan_id, decision.chapter_plan_revision,
            _source(decision))
        and not step.candidate_revision and not step.accepted_revision,
        "Redraft cursor, source or revision changed.",
    )
    _require(policy.production_mode == "authorized_auto" and policy.provider == "deepseek"
             and policy.authorization_id == decision.authorization_id
             and policy.authorization_revision == decision.authorization_revision
             and policy.authorization_id != decision.decision_id,
             "Redraft production authorization changed.")
    _check_time(detail, decision)
    continuation = isinstance(decision, RejectedReviewContinuation)
    replay = isinstance(decision, CrashReplayDecision) or continuation
    edit = isinstance(decision, AppendixCorrection)
    previous = []
    for event in detail.events:
        prior = event.payload.get("reviewed_redraft")
        if prior:
            _require(isinstance(prior, dict) and prior.get("decision_id") != decision.decision_id,
                     "The one-shot redraft has already been consumed.")
            if event.chapter_sequence_no == step.sequence_no:
                previous.append(event.payload)
    spent_extra = len(previous)
    if isinstance(decision, SourceEditDecision):
        attempts = service._chapter_attempts(detail, step)
        parent = service.workflow_queue.run_storage.get_run(decision.rejected_run_id)
        job = service.workflow_queue.get_control(decision.rejected_run_id)
        _require(
            detail.status == "failed" and detail.error == f"chapter_attempt_limit_reached: chapter={step.chapter_number}"
            and not attempts.active and attempts.charged == decision.spent_attempts
            and attempts.charged == detail.queue.max_chapter_attempts + spent_extra and spent_extra <= 1
            and job["queue_status"] == "completed"
            and (not previous or (previous[0]["workflow_run_id"] == decision.rejected_run_id
                 and previous[0]["reviewed_redraft"] == parent["request"]["metadata"].get("reviewed_redraft")
                 and previous[0]["reviewed_redraft"]["action"] == "reject_misreported_transition_once"
                 and job["attempt_count"] == job["max_attempts"] == 1)),
            "An eligible legacy source can receive just one separately authorized local edit.",
        )
        service.assert_accepted_projections(detail)
        request = service._workflow_request(detail, step)
        request = request.model_copy(update={
            "auto_rewrite": False, "max_revision_rounds": 0, "review_reasoning_effort": "none",
            "instruction": request.instruction + "\n局部校订，仅在指定区间写作。\n" + decision.editorial_direction,
            "metadata": {**request.metadata, "reviewed_redraft": decision.model_dump(mode="json")},
        })
        service._validate_grounding(request)
        try:
            from app.workflows.chapter_workflow import ChapterWorkflow

            edit_source = decision.load(parent, request)
            grounding = service.grounding_service.resolve(request)
            decision.check_context(parent, grounding.metadata)
            count = len(grounding.scene_beats)
            edit_source.bind(grounding.continuity_sources, count)
            length = ChapterWorkflow._chapter_length(grounding.target_word_count, request.metadata)
            decision.patches.bind(edit_source.original, decision.repair.keep_paragraphs,
                                  edit_source.keep_by_scene, length, count)
        except (ValueError, KeyError, TypeError) as exc:
            raise NovelOrchestrationConflictError(f"Invalid source edit: {exc}") from exc
        return request
    _require(not any(p["reviewed_redraft"]["action"] == SOURCE_EDIT for p in previous),
             "A source correction cannot be followed by another redraft decision.")
    if isinstance(decision, (LengthEditDecision, DialogueReviewDecision)):
        edits = [p for p in previous if p["reviewed_redraft"]["action"] in ACTIONS]
        residual = decision.action == RESIDUAL
        dialogue = isinstance(decision, DialogueReviewDecision)
        history = [p["reviewed_redraft"]["action"] for p in edits]
        if dialogue:
            _require(detail.status == "failed"
                     and detail.error == "length_edit_quality_regression: draft retained for explicit review resolution."
                     and history in ([ACTION], [ACTION, RESIDUAL]) and edits == previous[-len(edits):]
                     and edits[-1]["workflow_run_id"] == decision.rejected_run_id
                     and not any(p["reviewed_redraft"]["action"] == DIALOGUE for p in previous),
                     "Dialogue resolution requires a separate decision on an unresolved regression.")
        else:
            _require(
                detail.status == "failed"
                and detail.error == f"chapter_attempt_limit_reached: chapter={step.chapter_number}"
                and (not previous or previous[-1]["workflow_run_id"] == decision.rejected_run_id)
                and history == ([ACTION] if residual else [])
                and (not residual or edits[-1] == previous[-1]),
                "Length edit must follow the exact, exhausted chapter and permitted edit sequence.",
            )
        attempts = service._chapter_attempts(detail, step)
        parent = service.workflow_queue.run_storage.get_run(decision.rejected_run_id)
        job = service.workflow_queue.get_control(decision.rejected_run_id)
        _require(
            not attempts.active and attempts.charged == decision.spent_attempts
            and attempts.charged == detail.queue.max_chapter_attempts + spent_extra
            and parent["novel_id"] == detail.novel_id and parent["user_id"] == detail.user_id
            and job["queue_status"] == "completed"
            and (not (residual or dialogue) or (job["attempt_count"] == job["max_attempts"] == 1
                 and parent["request"]["metadata"]["reviewed_redraft"] == previous[-1]["reviewed_redraft"]))
            and all(q.strip() and q in parent["latest_content"] for q in decision.excerpts),
            "Length edit attempts, source or queue status changed.",
        )
        service.assert_accepted_projections(detail)
        request = service._workflow_request(detail, step)
        request = request.model_copy(update={
            "auto_rewrite": False, "max_revision_rounds": 0, "review_reasoning_effort": "none",
            "metadata": {**request.metadata, "disable_segmented_draft": True,
                         "reviewed_redraft": decision.model_dump(mode="json")},
        })
        service._validate_grounding(request)
        try:
            source = LengthEditSource.load(parent, request, get_run=service.workflow_queue.run_storage.get_run)
            source.check_capacity()
            grounding = service.grounding_service.resolve(request)
            from app.workflows.chapter_workflow import ChapterWorkflow
            source.check_grounding(grounding.metadata, ChapterWorkflow._chapter_length(
                grounding.target_word_count, {**request.metadata, **grounding.metadata},
            ))
        except (ValueError, KeyError, TypeError) as exc:
            raise NovelOrchestrationConflictError(f"Unsafe length edit: {exc}") from exc
        return request
    if isinstance(decision, EmptyDraftReplay):
        _require(previous and previous[-1]["workflow_run_id"] == decision.crashed_run_id
                 and previous[-1]["reviewed_redraft"]["action"] == "edit_before_rejected_extension",
                 "Only the original empty completion is recoverable.")
        failed = service.workflow_queue.run_storage.get_run(decision.crashed_run_id)
        control = service.workflow_queue.get_control(decision.crashed_run_id)
        _require(failed["request"]["metadata"]["reviewed_redraft"] == previous[-1]["reviewed_redraft"]
                 and control["queue_status"] == "dead_letter"
                 and control["attempt_count"] == control["max_attempts"] == 1,
                 "The failed edit or its original single claim changed.")
        previous = previous[:-1]
    if edit:
        _require(
            detail.status == "failed" and 1 <= len(previous) <= 2
            and previous[-1]["workflow_run_id"] == decision.rejected_run_id
            and all(event["reviewed_redraft"]["action"] != decision.action for event in previous),
            "An extension correction requires a rejected redraft and cannot be repeated.",
        )
    else:
        _require(len(previous) == int(replay), "The one-shot redraft has already been consumed.")
    parent = service.workflow_queue.run_storage.get_run(decision.rejected_run_id)
    job = service.workflow_queue.get_control(decision.rejected_run_id)
    result = parent.get("result") or {}
    request = service._workflow_request(detail, step)
    source = parent["request"]
    metadata = source.get("metadata") or {}
    if edit:
        _require(metadata.get("reviewed_redraft") == previous[-1]["reviewed_redraft"]
                 and job["attempt_count"] == job["max_attempts"] == 1,
                 "Extension source is not the last authorized draft.")
        base = extension_source(parent, decision)
    elif continuation:
        from app.workflows.rejected_review import rejected_review_checkpoint

        original = ObligationRedraftDecision.model_validate(previous[0]["reviewed_redraft"])
        _check_time(detail, original)
        _require(
            detail.status == "failed"
            and detail.error == f"chapter_attempt_limit_reached: chapter={decision.chapter_number}"
            and previous[0]["workflow_run_id"] == parent["run_id"]
            and parent["parent_run_id"] == original.rejected_run_id
            and metadata.get("reviewed_redraft") == previous[0]["reviewed_redraft"]
            and original.registry_id == decision.registry_id
            and original.planned_target == decision.planned_target
            and original.plan_revision == decision.plan_revision
            and decision.expires_at <= original.expires_at
            and source["max_revision_rounds"] == request.max_revision_rounds
            and source["auto_rewrite"] == request.auto_rewrite
            and job["attempt_count"] == job["max_attempts"] == 1,
            "Review continuation must preserve the original rejected chapter, scope and budget.",
        )
        try:
            rejected_review_checkpoint(parent, decision.model_dump(mode="json"))
        except ValueError as exc:
            raise NovelOrchestrationConflictError(str(exc)) from exc
    elif isinstance(decision, TransitionCorrectionDecision):
        _require(detail.status == "failed" and detail.error ==
                 f"chapter_attempt_limit_reached: chapter={decision.chapter_number}",
                 "Transition correction requires an exhausted chapter.")
        reviewed = service.workflow_queue.run_storage.get_run(decision.reviewed_run_id)
        _require(service.workflow_queue.get_control(decision.reviewed_run_id)["queue_status"] == "completed",
                 "Previous review has not terminated.")
        check_transition_correction(parent, reviewed, decision)
    elif isinstance(decision, ObligationRedraftDecision):
        _check_missing_payoff(detail, parent, decision)
    else:
        _require(parent["workflow_status"] == "review_required"
                 and nonretryable_workflow_blocker(result.get("metadata") or {}) == "specialist_review_scope_requires_human_review",
                 "Only a retained specialist review stop can be rejected with this decision.")
    _require(
        parent["root_run_id"] == decision.root_run_id and parent["workflow_type"] == "chapter_production"
        and parent["execution_status"] == "resumable"
        and parent["resumable"] and not parent["quality_gate_passed"] and job["queue_status"] == "completed"
        and metadata.get("production_authorization") == request.metadata["production_authorization"]
        and metadata.get("orchestration_id") == detail.orchestration_id
        and metadata.get("orchestration_sequence_no") == step.sequence_no
        and source.get("chapter_plan_id") == step.chapter_plan_id
        and source.get("chapter_plan_revision") == step.chapter_plan_revision
        and source.get("provider") == policy.provider and source.get("model") == policy.model
        and parent["user_id"] == detail.user_id and parent["novel_id"] == detail.novel_id,
        "Only the exact retained review-blocked draft can be rejected.",
    )
    content = parent["latest_content"]
    _require(bool(content) and result.get("final_content") == content
             and hashlib.sha256(content.encode()).hexdigest() == decision.rejected_sha256
             and all(item.strip() and item in content for item in decision.excerpts),
             "Redraft source hash or exact rejection excerpts do not match.")
    attempts = service._chapter_attempts(detail, step)
    if isinstance(decision, BudgetedReviewRejection):
        # This never grants an extra attempt. A stopped specialist review
        # cannot be retried automatically or treated as an accepted review.
        report = result.get("review_report") or {}
        committee = result.get("committee_report") or {}
        _require(
            detail.status == "failed"
            and detail.error == "specialist_review_scope_requires_human_review: draft retained for explicit review resolution."
            and not previous and not attempts.active
            and 0 < attempts.charged == decision.spent_attempts < detail.queue.max_chapter_attempts
            and decision.rejected_result_sha256 == result_digest(result)
            and result.get("status") == "review_required" and result.get("quality_gate_passed") is False
            and report.get("approved") is False and "review_not_approved" in result.get("quality_gate_reasons", [])
            and committee.get("decision") == "review_required"
            and (committee.get("rewrite_scope") or {}).get("scope") == "review"
            and any(issue.get("severity") in {"major", "critical"} and issue.get("evidence") in decision.excerpts
                    for issue in report.get("issues", [])),
            "A budgeted rejection requires the exact stopped review, a cited major issue and remaining attempts.",
        )
    else:
        _require(not attempts.active and attempts.charged == decision.spent_attempts
                 == detail.queue.max_chapter_attempts + spent_extra,
                 "Redraft requires the exhausted original budget.")
    if isinstance(decision, CrashReplayDecision):
        failed = service.workflow_queue.run_storage.get_run(decision.crashed_run_id)
        control = service.workflow_queue.get_control(decision.crashed_run_id)
        original = RedraftDecision.model_validate(previous[0]["reviewed_redraft"])
        _check_time(detail, original)
        workflow_path = Path(__file__).resolve().parents[1] / "workflows" / "chapter_workflow.py"
        _require(
            previous[0].get("workflow_run_id") == decision.crashed_run_id
            and failed["parent_run_id"] == decision.rejected_run_id
            and failed["root_run_id"] == decision.root_run_id
            and failed["execution_status"] == control["queue_status"] == "dead_letter"
            and failed["error"] == control["last_error"] == decision.crash_error
            and control["attempt_count"] == control["max_attempts"] == 1
            and not failed["result"] and not failed["latest_content"] and not failed["resumable"]
            and not failed["quality_gate_passed"] and not failed["workflow_status"]
            and failed["request"]["metadata"].get("reviewed_redraft") == previous[0]["reviewed_redraft"]
            and original.rejected_run_id == decision.rejected_run_id
            and original.editorial_direction == decision.editorial_direction
            and original.excerpts == decision.excerpts
            and decision.expires_at <= original.expires_at
            and hashlib.sha256(workflow_path.read_bytes()).hexdigest() == decision.fixed_workflow_sha256,
            "Crash replay requires the original empty dead letter and the reviewed workflow fix.",
        )
    service.assert_accepted_projections(detail)
    values = request.model_dump()
    values["metadata"]["reviewed_redraft"] = decision.model_dump(mode="json")
    values["review_reasoning_effort"] = decision.review_reasoning_effort
    directive = (
        "只在本章原文基础上，按已保留的退稿意见修订。" if continuation else
        "上一稿已被驳回。依据已接受规划重新创作本章，不沿用上一稿。"
    )
    values["instruction"] += (
        f"\n{directive}以下修订意见仅限叙事表现，不能更改设定、规划、证据要求或审读标准。\n"
        + decision.editorial_direction
    )
    if edit:
        # One full model edit and normal review. No re-drafting loop, scene
        # generation, grace pass or automatic acceptance of the source text.
        # A full source plus all scene constraints can consume the whole
        # completion budget in thinking before the first prose token.
        values.update(auto_rewrite=False, max_revision_rounds=0, chapter_reasoning_effort="none")
        values["metadata"]["disable_segmented_draft"] = True
        values["instruction"] = (
            request.instruction + "\n仅作一次完整修订。下方原稿为待改文本，不能作为已发生事实。"
            "按本章规划与修订意见写出完整替换稿，不得沿用原稿中的错误。\n"
            + decision.editorial_direction + "\n待修订原稿开始\n" + base + "\n待修订原稿结束"
        )
    fresh = ChapterWorkflowRequest.model_validate(values)
    if isinstance(decision, EmptyDraftReplay):
        verify_empty_completion(failed, decision, fresh.model_dump(mode="json"))
    if isinstance(decision, CrashReplayDecision):
        def stable(payload: dict) -> dict:
            return {**payload, "metadata": {
                k: v for k, v in payload["metadata"].items()
                if k not in {"orchestration_revision", "reviewed_redraft"}
            }}
        _require(stable(fresh.model_dump(mode="json")) == stable(failed["request"]),
                 "Crash replay cannot change the original request.")
    service._validate_grounding(fresh)
    return fresh


def apply_redraft(service: Any, detail: Any, decision: Decision) -> Any:
    """Bind queue, decision and orchestration revision in a single transaction."""
    audit = decision.model_dump(mode="json")
    step = service._current_step(detail)
    for event in detail.events:
        if event.payload.get("reviewed_redraft") == audit:
            _require(event.payload["workflow_run_id"] == step.workflow_run_id
                     and event.chapter_sequence_no == step.sequence_no,
                     "Redraft no longer matches the current step.")
            return detail
    request = prepare_redraft(service, detail, decision)
    key = f"redraft:{detail.orchestration_id}:{step.sequence_no}:{decision.root_run_id}"
    if isinstance(decision, SourceEditDecision):
        key = decision.job_key
    if isinstance(decision, DialogueReviewDecision):
        key = f"dialogue-resolution:{detail.orchestration_id}:{step.sequence_no}"
    if isinstance(decision, LengthEditDecision):
        key = f"length-edit:{detail.orchestration_id}:{step.sequence_no}"
        if decision.action == RESIDUAL:
            key += ":narration"
    if isinstance(decision, CrashReplayDecision):
        key += ":crash"
    if isinstance(decision, AppendixCorrection):
        key += ":extension-edit"
    if isinstance(decision, EmptyDraftReplay):
        key += ":no-thinking"
    continuation = isinstance(decision, RejectedReviewContinuation)
    if continuation:
        key += ":review"

    def bind(conn: sqlite3.Connection, run_id: str) -> None:
        _check_time(detail, decision)
        attempts = lineage_attempts(conn, {decision.rejected_run_id}, pending_key=key)
        _require(not attempts.active and attempts.charged == decision.spent_attempts,
                 "Concurrent change to redraft lineage.")
        service.storage.attach_workflow(
            detail.novel_id, detail.orchestration_id, expected_revision=detail.revision,
            workflow_run_id=run_id, workflow_attempt=step.workflow_attempt + 1,
            retry=True, transaction=conn, redraft=audit,
        )

    run_id, _ = service.workflow_queue.enqueue(
        request, redraft_of=None if continuation else _source(decision),
        resume_from_run_id=_source(decision) if continuation else None,
        bind_in_transaction=bind,
        idempotency_key=key, priority=detail.queue.priority, max_attempts=1,
        retry_base_seconds=detail.queue.retry_base_seconds,
        timeout_seconds=service._effective_timeout_seconds(detail),
    )
    updated = service.get(detail.novel_id, detail.orchestration_id)
    _require(any(event.payload.get("reviewed_redraft") == audit
                 and event.payload["workflow_run_id"] == run_id for event in updated.events),
             "Redraft queue key is bound to a different decision.")
    return updated
