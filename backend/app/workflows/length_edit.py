"""A separately authorized copy edit of a retained length-only rejection."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, replace
from typing import Any, Callable

from app.chapter_length import ChapterLength, character_count
from app.scene_engine import ChapterBoundaryContract
from .committee import ReviewCommitteeReport
from .dialogue_revision import DIALOGUE, DialogueRevision
from .paragraph_revision import LengthQualityFloor, ParagraphRevision
from .schemas import ChapterWorkflowRequest, ChapterWorkflowResult


ACTION = "compact_reviewed_chapter_once"
RESIDUAL = "compact_remaining_narration_once"
ACTIONS = (ACTION, RESIDUAL)
REVIEWED_EDITS = (*ACTIONS, DIALOGUE)


def reject_unbound_length_resume(parent: dict) -> None:
    """Generic resume cannot carry the source draft's quality floor."""
    from .continuity_repair import SOURCE_EDIT

    metadata = (parent.get("request") or {}).get("metadata") or {}
    decision = metadata.get("reviewed_redraft") or {}
    result = parent.get("result") or {}
    if ((isinstance(decision, dict) and decision.get("action") == SOURCE_EDIT)
            or (result.get("metadata") or {}).get("termination_reason") == "continuity_edit_quality_regression"):
        raise ValueError("Cannot resume a source edit outside its original editorial commission.")
    if ((isinstance(decision, dict) and decision.get("action") in REVIEWED_EDITS)
            or (result.get("metadata") or {}).get("termination_reason") == "length_edit_quality_regression"):
        raise ValueError("A retained length edit requires its original quality evidence and explicit resolution.")


def result_digest(result: dict) -> str:
    return hashlib.sha256(json.dumps(
        result, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode()).hexdigest()


@dataclass(frozen=True)
class LengthEditSource:
    selection: ParagraphRevision | DialogueRevision
    floor: LengthQualityFloor
    binding: dict[str, Any]

    @classmethod
    def load(cls, parent: dict, request: ChapterWorkflowRequest, *,
             get_run: Callable[[str], dict] | None = None) -> LengthEditSource:
        proof = request.metadata["reviewed_redraft"]
        raw = parent.get("result") or {}
        text = parent.get("latest_content") or ""
        original = parent["request"]
        previous = original["metadata"].get("reviewed_redraft") or {}
        residual = proof["action"] == RESIDUAL
        dialogue = proof["action"] == DIALOGUE
        if (not text or proof["action"] not in REVIEWED_EDITS or request.auto_rewrite
                or (residual and previous.get("action") != ACTION)
                or (dialogue and previous.get("action") not in ACTIONS)
                or (not residual and not dialogue and previous.get("action") in REVIEWED_EDITS)
                or request.max_revision_rounds or request.metadata.get("disable_segmented_draft") is not True
                or request.provider != "deepseek" or request.metadata.get("resumed_from_run_id")
                or parent["workflow_type"] != "chapter_production"
                or parent["execution_status"] != "resumable" or not parent["resumable"]
                or parent["quality_gate_passed"] or parent["run_id"] != proof["rejected_run_id"]
                or parent["root_run_id"] != proof["root_run_id"]
                or hashlib.sha256(text.encode()).hexdigest() != proof["rejected_sha256"]
                or result_digest(raw) != proof["result_sha256"]
                or any(original.get(k) != getattr(request, k) for k in (
                    "novel_id", "user_id", "chapter_plan_id", "chapter_plan_revision", "provider",
                    "model", "minimum_overall_score", "minimum_dimension_score", "critic_mode",
                    "require_all_issues_resolved",
                ))
                or any(original["metadata"].get(k) != request.metadata.get(k) for k in (
                    "orchestration_id", "orchestration_sequence_no", "production_authorization",
                ))):
            raise ValueError("Length edit source, authorization or quality policy changed.")
        result = ChapterWorkflowResult.model_validate(raw)
        if dialogue:
            if get_run is None or parent["parent_run_id"] != previous["rejected_run_id"]:
                raise ValueError("Missing dialogue editorial lineage.")
            base = get_run(parent["parent_run_id"])
            before = cls.load(base, ChapterWorkflowRequest.model_validate(original), get_run=get_run)
            return before.dialogue_resolution(parent, base, result, proof)
        review = result.review_report
        committee = ReviewCommitteeReport.model_validate(result.committee_report)
        reasons = result.quality_gate_reasons
        if (parent["workflow_status"] != result.status or result.status not in {"completed", "max_revisions_reached"}
                or result.final_content != text or result.quality_gate_passed
                or review is None or review.scores_inferred or not result.review_raw
                or not result.review_history or result.review_history[-1] != review
                or not result.committee_history or result.committee_history[-1] != result.committee_report
                or result.unresolved_issue_ids or result.consistency_conflicts
                or committee.decision != "targeted_rewrite" or committee.critic_failures
                or committee.rewrite_scope.scope != "chapter" or committee.quality_regressions
                or len(reasons) != 1 or committee.hard_gate_failures != reasons
                or [f.code for f in committee.findings] != [f"deterministic_gate:{reasons[0]}"]
                or any(item not in {f"hard_gate:{reasons[0]}", f"finding:deterministic_gate:{reasons[0]}"}
                       for item in committee.targeted_rewrite_plan)):
            raise ValueError("A length edit requires a clean review and only one hard length failure.")
        floor = LengthQualityFloor.capture(review, committee)
        if (any(q not in text for q in floor.quotes)
                or any(score < (request.minimum_overall_score if key == "overall"
                                else request.minimum_dimension_score)
                       for scores in (floor.primary, floor.committee) for key, score in scores.items())):
            raise ValueError("Source scores or quoted evidence are insufficient for a length edit.")
        meta = result.metadata
        boundary = ChapterBoundaryContract.model_validate(meta.get("chapter_boundary_contract") or {})
        length = ChapterLength.for_plan(
            meta["target_word_count"], auto=True, minimum=boundary.minimum_non_whitespace_characters,
            maximum=boundary.maximum_non_whitespace_characters,
        )
        selection = ParagraphRevision.prepare(text, length, review, reasons, boundary.required_terms)
        if selection is None:
            raise ValueError("No safe paragraph budget for this source.")
        binding = {k: meta[k] for k in (
            "chapter_number", "chapter_plan_id", "chapter_plan_revision", "scene_plan_source_digest",
            "source_project_revision", "source_story_bible_revision", "novel_plan_revision",
            "story_arc_id", "story_arc_revision", "accepted_manuscript_revisions",
            "story_state_source_digest", "story_state_obligation_plan_revision", "story_state_obligation_targets",
        )}
        if residual:
            # A historical whole-paragraph edit can migrate once. Reconstruct
            # that result, including its old locks, before editing any spans.
            if (not get_run or parent["parent_run_id"] != previous["rejected_run_id"]
                    or proof["decision_id"] == previous["decision_id"]
                    or proof["terminal_sha256"] == previous["terminal_sha256"]
                    or proof["spent_attempts"] != previous["spent_attempts"] + 1):
                raise ValueError("Missing separate authorization for the retained paragraph edit.")
            before = cls.load(get_run(parent["parent_run_id"]), ChapterWorkflowRequest.model_validate(original))
            before.check_grounding(meta, length)
            steps = result.workflow_steps
            if (not steps or steps[0].stage != "rewrite" or steps[-1].stage != "review"
                    or any(s.stage == "rewrite" for s in steps[1:])
                    or not steps[0].success or steps[0].finish_reason != "stop"
                    or steps[0].content != text or result.revision_rounds != 1
                    or steps[0].metadata.get("rewrite_mode") != "paragraph_selection"
                    or "narration_spans" in steps[0].metadata):
                raise ValueError("Only a completed legacy paragraph edit can migrate.")
            replay, audit = before.selection.apply(steps[0].metadata["raw_selection"], replay_legacy=True)
            if (replay != text or any(steps[0].metadata.get(k) != v for k, v in audit.items())
                    or before.floor.violations(text, review, committee)
                    or steps[-1].metadata.get("length_edit_quality") != {
                        "original_review": before.floor.primary, "original_committee": before.floor.committee,
                        "protected_quotes": len(before.floor.quotes), "regressions": [],
                    }):
                raise ValueError("Cannot reproduce the earlier reduction and quality evidence.")
            selection = selection.protect(before.selection.locked)
            floor = replace(floor, quotes=floor.quotes | before.floor.quotes)
        return cls(selection, floor, binding)

    def dialogue_resolution(self, parent: dict, base: dict, result: ChapterWorkflowResult,
                            proof: dict) -> LengthEditSource:
        """Reject the regressed operation. Reconstruct its input and both reviews before editing."""
        previous = parent["request"]["metadata"]["reviewed_redraft"]
        steps = result.workflow_steps
        text = parent["latest_content"]
        review = result.review_report
        if (not isinstance(self.selection, ParagraphRevision) or not steps
                or proof["spent_attempts"] != previous["spent_attempts"] + 1
                or proof["terminal_sha256"] == previous["terminal_sha256"]
                or proof["decision_id"] == previous["decision_id"]
                or base["run_id"] != proof["base_run_id"]
                or base["root_run_id"] != parent["root_run_id"]
                or result_digest(base["result"]) != proof["base_result_sha256"]
                or proof["review_excerpt"] not in base["result"]["review_report"]["summary"]
                or result.draft != base["latest_content"] or result.final_content != text
                or parent["workflow_status"] != "review_required" or result.status != "review_required"
                or result.metadata.get("termination_reason") != "length_edit_quality_regression"
                or not result.metadata.get("source_preserved") or result.quality_gate_passed
                or result.revision_rounds != 1 or steps[0].stage != "rewrite" or not steps[0].success
                or steps[0].finish_reason != "stop" or steps[0].content != text
                or steps[0].metadata.get("rewrite_mode") != "paragraph_selection"
                or "narration_spans" not in steps[0].metadata or steps[-1].stage != "review"
                or not steps[-1].success or any(s.stage == "rewrite" for s in steps[1:])
                or not review or not review.approved or review.issues or review.scores_inferred
                or not result.review_raw or result.review_history[-1:] != [review]
                or result.committee_history[-1:] != [result.committee_report]
                or result.consistency_conflicts or result.unresolved_issue_ids):
            raise ValueError("Dialogue resolution requires the original review and a retained regression.")
        replay, audit = self.selection.apply(steps[0].metadata["raw_selection"])
        committee = ReviewCommitteeReport.model_validate(result.committee_report)
        # The workflow sets review_required *after* computing the declines.
        declines = [r for r in self.floor.violations(text, review, committee)
                    if r.startswith(("length_edit:review:", "length_edit:committee:"))]
        ceiling = self.selection.maximum
        size = character_count(text)
        expected = ([f"chapter_boundary:content_length_above_boundary:{size}:{ceiling}"]
                    if size > ceiling else []) + declines
        if (replay != text or any(steps[0].metadata.get(k) != v for k, v in audit.items())
                or any(result.metadata.get(k) != v for k, v in self.binding.items())
                or not declines or committee.decision != "review_required" or committee.critic_failures
                or committee.quality_regressions != declines or committee.hard_gate_failures != expected
                or result.quality_gate_reasons != expected
                or steps[-1].metadata.get("length_edit_quality") != {
                    "original_review": self.floor.primary, "original_committee": self.floor.committee,
                    "protected_quotes": len(self.floor.quotes), "regressions": declines,
                }):
            raise ValueError("Cannot replay the declined edit and review evidence.")
        latest = LengthQualityFloor.capture(review, committee)
        combined = LengthQualityFloor(
            {k: max(v, latest.primary[k]) for k, v in self.floor.primary.items()},
            {k: max(v, latest.committee[k]) for k, v in self.floor.committee.items()},
            self.floor.quotes | latest.quotes,
        )
        if any(q not in text for q in combined.quotes):
            raise ValueError("Missing preserved evidence in rejected edit.")
        scope = DialogueRevision.prepare(self.selection, proof, set(combined.quotes))
        if any(any(g.start <= i <= g.end for g in scope.passages) for i in audit["revised_paragraphs"]):
            raise ValueError("Cannot repeat an earlier edit under a dialogue decision.")
        return replace(self, selection=scope, floor=combined)

    def verify_dialogue_result(self, run: dict) -> None:
        """Recreate the edited prose from the raw model reply before import or ledger replay."""
        result = ChapterWorkflowResult.model_validate(run["result"])
        steps = result.workflow_steps
        if (not isinstance(self.selection, DialogueRevision) or not steps
                or result.revision_rounds != 1 or result.draft != "".join(self.selection.parts)
                or steps[0].stage != "rewrite" or not steps[0].success or steps[0].finish_reason != "stop"
                or steps[0].metadata.get("rewrite_mode") != "dialogue_revision"
                or any(s.stage == "rewrite" for s in steps[1:])):
            raise ValueError("Invalid dialogue revision history.")
        body, audit = self.selection.apply(steps[0].metadata["raw_selection"])
        if (body != steps[0].content or body != result.final_content or body != run["latest_content"]
                or any(steps[0].metadata.get(k) != v for k, v in audit.items())
                or any(result.metadata.get(k) != v for k, v in self.binding.items())
                or bool(run["quality_gate_passed"]) != result.quality_gate_passed):
            raise ValueError("Cannot replay dialogue revision.")
        if result.quality_gate_passed:
            review = result.review_report
            committee = ReviewCommitteeReport.model_validate(result.committee_report)
            reviewed = [s for s in steps if s.stage == "review"]
            if (not reviewed or not reviewed[-1].success or not review or result.quality_gate_reasons
                    or not result.review_raw or reviewed[-1].content != result.review_raw
                    or result.review_history[-1:] != [review] or result.committee_history[-1:] != [result.committee_report]
                    or result.status != "completed" or committee.decision != "pass"
                    or committee.hard_gate_failures or committee.quality_regressions
                    or self.floor.violations(body, review, committee)
                    or reviewed[-1].metadata.get("length_edit_quality") != {
                        "original_review": self.floor.primary, "original_committee": self.floor.committee,
                        "protected_quotes": len(self.floor.quotes), "regressions": [],
                    }):
                raise ValueError("Unverified dialogue resolution review.")

    def check_capacity(self) -> None:
        if not self.selection.can_fit():
            raise ValueError("Insufficient safe narration for a bounded length edit.")

    def check_grounding(self, metadata: dict, length: ChapterLength) -> None:
        if (any(metadata.get(k) != v for k, v in self.binding.items())
                or length.target != self.selection.target or length.maximum != self.selection.maximum):
            raise ValueError("Length edit planning, evidence or limits changed.")
