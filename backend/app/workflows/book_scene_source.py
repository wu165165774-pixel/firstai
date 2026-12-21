"""Reconstruct accepted scene boundaries for length-only book revision tasks."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
from typing import Any

from app.chapter_length import SceneBudget, character_count
from .committee import ReviewCommitteeReport
from .paragraph_revision import LengthQualityFloor, _quotes
from .schemas import ChapterWorkflowResult


def accepted_length_floor(run: dict[str, Any], accepted: Any) -> LengthQualityFloor:
    """Use both approved facts and state excerpts, including same-prose reassessments."""
    result = ChapterWorkflowResult.model_validate(run["result"])
    review = result.review_report
    text = accepted.content
    if (not accepted.is_accepted or run["run_id"] != accepted.source_workflow_run_id
            or run["novel_id"] != accepted.novel_id or run["execution_status"] != "succeeded"
            or run["workflow_status"] != "completed" or not run["quality_gate_passed"]
            or not result.quality_gate_passed or result.status != "completed" or result.quality_gate_reasons
            or result.final_content != text or run.get("latest_content") != text
            or hashlib.sha256(text.encode()).hexdigest() != accepted.content_hash
            or result.metadata.get("chapter_plan_id") != accepted.source_chapter_plan_id
            or result.metadata.get("chapter_plan_revision") != accepted.source_chapter_plan_revision
            or review is None or not review.approved or review.scores_inferred or review.issues
            or review.scores.model_dump() != accepted.quality_scores or result.quality_scores != review.scores
            or result.review_history[-1:] != [review]):
        raise ValueError("Accepted review, scores or chapter source changed.")
    committee = {}
    if (result.committee_report is not None or result.committee_history
            or result.metadata.get("production_authorization")):
        panel = ReviewCommitteeReport.model_validate(result.committee_report)
        if (panel.decision != "pass" or panel.findings or panel.critic_failures or panel.quality_regressions
                or panel.hard_gate_failures or result.committee_history[-1:] != [result.committee_report]):
            raise ValueError("Accepted committee evidence is incomplete.")
        committee = panel.quality_vector.model_dump()
    quotes = frozenset(_quotes(review.model_dump(mode="json"))) | frozenset(_quotes(
        accepted.model_dump(mode="json", include={"candidate_facts", "story_state_proposal"})
    ))
    if any(not q.strip() or q not in text for q in quotes):
        raise ValueError("Accepted fact or state evidence is missing from the source.")
    return LengthQualityFloor(review.scores.model_dump(), committee, quotes)


def verify_book_reduction(floor: LengthQualityFloor, result: ChapterWorkflowResult) -> None:
    """Recheck the stored candidate on both import and acceptance."""
    report = result.review_report
    if (result.status != "completed" or result.unresolved_issue_ids or result.consistency_conflicts
            or report is None or not report.approved or report.issues or report.scores_inferred
            or not result.quality_gate_passed or result.quality_gate_reasons
            or result.review_history[-1:] != [report] or result.quality_scores != report.scores
            or any(q not in result.final_content for q in floor.quotes)
            or any(getattr(report.scores, key) < value for key, value in floor.primary.items())):
        raise ValueError("Book reduction lost an approved citation or primary review quality.")
    if floor.committee or result.committee_report is not None or result.committee_history:
        committee = ReviewCommitteeReport.model_validate(result.committee_report)
        if (result.committee_history[-1:] != [result.committee_report]
                or committee.decision != "pass" or committee.findings
                or committee.hard_gate_failures or committee.quality_regressions
                or floor.violations(result.final_content, report, committee)):
            raise ValueError("Book reduction committee quality declined.")


@dataclass(frozen=True)
class BookSceneSource:
    scenes: tuple[str, ...]
    floor: LengthQualityFloor
    run_id: str

    @classmethod
    def verified(cls, run: dict[str, Any], accepted: Any, scene_plan: Any, novel_id: str) -> BookSceneSource | None:
        """Only a losslessly partitioned, unmodified segmented draft is eligible."""
        raw = run.get("result") or {}
        if (run.get("workflow_type") != "chapter_production"
                or not (raw.get("metadata") or {}).get("segmented_draft_used")
                or raw.get("revision_rounds") != 0):
            return None
        text = accepted.content
        if (run.get("run_id") != accepted.source_workflow_run_id or run.get("novel_id") != novel_id
                or run.get("execution_status") != "succeeded" or not run.get("quality_gate_passed")
                or raw.get("final_content") != text or run.get("latest_content") != text
                or hashlib.sha256(text.encode()).hexdigest() != accepted.content_hash):
            raise ValueError("Accepted scene source no longer matches its Workflow.")
        result = ChapterWorkflowResult.model_validate(raw)
        report = result.review_report
        committee = ReviewCommitteeReport.model_validate(result.committee_report)
        if (not result.quality_gate_passed or result.quality_gate_reasons
                or result.status != "completed" or report is None or not report.approved
                or report.scores_inferred or report.issues or committee.decision != "pass"
                or committee.critic_failures or committee.quality_regressions
                or report.scores.model_dump() != accepted.quality_scores):
            raise ValueError("Unverified review for the accepted scene source.")
        if result.metadata.get("scene_plan_source_digest") != scene_plan.source_digest:
            return None
        committed = [step for step in result.workflow_steps if step.stage == "draft"
                     and step.metadata.get("draft_mode") == "chapter_plan_scene_segments"
                     and step.metadata.get("scene_candidate_committed") is True]
        if len(committed) != len(scene_plan.scenes) or len(committed) < 2:
            return None
        scenes = []
        for order, (step, scene) in enumerate(zip(committed, scene_plan.scenes), 1):
            data = step.metadata
            if (not step.success or not step.content.strip()
                    or data.get("scene_order") != order or data.get("segment_index") != order
                    or data.get("scene_id") != scene.scene_id
                    or data.get("source_digest") != scene_plan.source_digest
                    or data.get("scene_candidate_content_hash") != hashlib.sha256(step.content.encode()).hexdigest()):
                raise ValueError("Accepted scene order, identity or hash changed.")
            scenes.append(step.content)
        # Historical overlap cleanup or a subsequent whole-chapter edit may
        # make the original boundaries unusable. Never guess new boundaries.
        if "\n\n".join(scenes) != text:
            return None
        floor = LengthQualityFloor.capture(report, committee)
        if any(not any(q in s for s in scenes) for q in floor.quotes):
            return None
        return cls(tuple(scenes), floor, run["run_id"])

    def instruction(self, index: int) -> str:
        scene = self.scenes[index-1]
        quotes = sorted((q for q in self.floor.quotes if q in scene), key=scene.index)
        return (
            "本次任务是按场精简已接受稿。只交付当前一场，系统将按原顺序拼回全章。"
            "参照原场景保留动作、视角、人物、关键对白、伏笔和结尾状态。缩短重复描写与解释。"
            "以本场字数指引控制节奏，不要把相邻场景的事件提前或重演。"
            "涉及登记人物的场景须让其身份和行为在视角允许的范围内可以辨认。"
            + ("下列原句须逐字保留在本场原意对应的位置，禁止重复或列成清单。\n" + "\n".join(quotes)
               if quotes else "")
        )

    def editing_guidance(self, index: int, budget: SceneBudget) -> str:
        actual = character_count(self.scenes[index-1])
        if budget.aim <= 0 or actual <= budget.aim:
            return "只写本场必要行动与变化，不为接近字数上限增加新情节。\n"
        cut = actual - budget.aim
        return (
            f"原场有{actual}字，重写成约{budget.aim}字，需减少约{cut}字（{round(100*cut/actual)}%）。"
            "把原场当作事实和文风依据，按行动和结果重新组织句群。"
            "先去掉同一信息的重复交代，再精简过渡动作和解释，保留关键意象、对话节奏、"
            "感官差异和本场须保留的原句。身份与行为用已规划的细节呈现，不能另起支线。"
            "不得整场照抄、从结尾截断或用提纲代替小说正文。\n"
        )
