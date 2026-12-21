from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from app.novels.schemas import ChapterPlanUpdate
from app.story_state.schemas import ChapterStateDeltaProposal, StoryStatePlan, StoryStateSource
from app.story_state.storage import StoryStateConflictError
from app.workflows.chapter_workflow import ChapterWorkflow
from app.workflows.committee import ReviewCommittee
from app.workflows.grounding import ChapterWorkflowGroundingService
from app.workflows.schemas import ReviewReport
from test_story_state import StoryStateFixture


class StoryStateObligationWindowTests(StoryStateFixture, unittest.TestCase):
    def _director(self, *characters):
        return SimpleNamespace(
            climax_chapter_start=3, climax_chapter_end=3,
            mainline_goal="核清删除者", narrative_questions=[],
            foreshadow_windows=[],
            character_arc_milestones=[
                SimpleNamespace(
                    character_id=identifier, character_name=identifier,
                    desire="找到原件", need="承担真相", end_state="完成核验",
                    resolution_chapter_start=3, resolution_chapter_end=3,
                )
                for identifier in characters
            ],
        )

    def _save_plan(self):
        return self.story_storage.save_plan(StoryStatePlan(
            novel_id=self.project.novel_id, plan_revision=1,
            source=StoryStateSource(
                source_type="full_book_blueprint", source_id="window-run",
                source_revision=1,
            ),
            threads=[
                {"thread_id": identifier, "thread_type": kind,
                 "title": "人物弧：阿岚" if identifier.endswith("char_lan") else identifier,
                 "objective": "核清删除者",
                 "open_chapter": opening, "resolution_chapter_start": 3,
                 "resolution_chapter_end": 3, "entity_ids": entities}
                for identifier, kind, opening, entities in (
                    ("THREAD-MAINLINE", "mainline", 1, []),
                    ("THREAD-CHAR-char_lan", "character_goal", 1, ["char_lan"]),
                    ("THREAD-CHAR-char_mo", "character_goal", 3, ["char_mo"]),
                )
            ],
            questions=[{
                "question_id": "Q-DELETE", "question": "谁删除了记录？",
                "open_chapter": 1, "resolution_chapter_start": 3,
                "resolution_chapter_end": 3,
            }],
            foreshadows=[{
                "foreshadow_id": "FS-COPY", "setup": "原件的编号",
                "intended_payoff": "用编号核验原件", "setup_chapter_start": 1,
                "setup_chapter_end": 2, "earliest_payoff_chapter": 3,
                "latest_payoff_chapter": 3,
            }],
        ))

    def test_character_introduction_uses_accepted_plan_participants(self):
        third = self.chapter_plans[3]
        beat = third.scene_beats[0].model_dump()
        beat["character_ids"] = ["char_lan", "char_mo"]
        self.novel_service.update_chapter_plan(
            self.project.novel_id, third.chapter_plan_id,
            ChapterPlanUpdate(expected_revision=third.revision, scene_beats=[beat]),
        )
        plan = self.service.persist_blueprint_plan(
            self.project.novel_id, run_id="scheduled-run", compilation_revision=1,
            director=self._director("char_lan", "char_mo"),
        ).plan
        self.assertEqual(
            {item.thread_id: item.open_chapter for item in plan.threads},
            {"THREAD-MAINLINE": 1, "THREAD-CHAR-char_lan": 1,
             "THREAD-CHAR-char_mo": 3},
        )
        report = self.service.obligation_report(self.project.novel_id, as_of_chapter=2)
        self.assertNotIn("THREAD-CHAR-char_mo", [item.registry_id for item in report.issues])
        self.assertEqual(report.through_chapter, 0)
        self.assertEqual(self.service.list_deltas(self.project.novel_id), [])

    def test_unplaced_character_is_not_silently_assigned_chapter_one(self):
        with self.assertRaisesRegex(StoryStateConflictError, "char_mo"):
            self.service.persist_blueprint_plan(
                self.project.novel_id, run_id="unplaced-run", compilation_revision=1,
                director=self._director("char_lan", "char_mo"),
            )

    def test_character_schedule_rejects_stale_chapter_sources(self):
        stale = self.chapter_plans[1].model_copy(update={"is_stale": True})
        with patch.object(self.service.novel_service, "list_chapter_plans", return_value=[stale]):
            with self.assertRaisesRegex(StoryStateConflictError, "fresh Chapter Plans"):
                self.service.persist_blueprint_plan(
                    self.project.novel_id, run_id="stale-run", compilation_revision=1,
                    director=self._director("char_lan"),
                )

    def test_existing_plan_is_not_rewritten_by_new_derivation_code(self):
        original = self._save_plan()
        repeated = self.service.persist_blueprint_plan(
            self.project.novel_id, run_id="window-run", compilation_revision=1,
            director=self._director("char_lan"),
        )
        self.assertEqual(repeated.plan_digest, original.plan_digest)
        self.assertEqual(repeated.plan.plan_revision, 1)
        self.assertEqual(len(repeated.plan.threads), 3)

    def test_introduction_and_setup_are_visible_before_they_become_overdue(self):
        self._save_plan()
        grounding = ChapterWorkflowGroundingService(self.novel_service, story_state_service=self.service)
        first = grounding._story_state_obligation_context(self.project.novel_id, 1)
        by_id = {item["registry_id"]: item for item in first["actionable_issues"]}
        self.assertEqual(first["overdue_count"], 0)
        self.assertEqual(first["due_count"], 4)
        self.assertEqual(by_id["THREAD-MAINLINE"]["issue_type"], "thread_introduction_due")
        self.assertTrue(by_id["THREAD-MAINLINE"]["proposal_required"])
        intro = by_id["THREAD-CHAR-char_lan"]["planned_target"]
        self.assertIn("人物弧：阿岚", intro)
        self.assertIn("本章引入", intro)
        self.assertIn("全程目标：核清删除者", intro)
        self.assertTrue(by_id["Q-DELETE"]["proposal_required"])
        self.assertFalse(by_id["FS-COPY"]["proposal_required"])
        self.assertNotIn("THREAD-CHAR-char_mo", by_id)
        second = grounding._story_state_obligation_context(self.project.novel_id, 2)
        self.assertTrue(next(item for item in second["actionable_issues"] if item["registry_id"] == "FS-COPY")["proposal_required"])
        self.assertTrue(all(not item["current_chapter_actionable"] for item in second["overdue_outside_window"]))

    def test_deadline_requires_a_proposal_but_early_window_does_not(self):
        obligations = [
            {"issue_type": "thread_introduction_due", "registry_id": "THREAD-1", "proposal_required": True},
            {"issue_type": "foreshadow_setup_due", "registry_id": "FS-EARLY", "proposal_required": False},
            {"issue_type": "question_open_overdue", "registry_id": "Q-PAST", "current_chapter_actionable": False},
        ]
        self.assertEqual(ChapterWorkflow._missing_story_state_obligation_ids(None, obligations), ["THREAD-1"])
        report = ReviewReport.model_validate({
            "approved": True, "summary": "通过", "issues": [],
            "scores": {key: 95 for key in (
                "continuity", "character_consistency", "world_consistency",
                "plot_logic", "prose_quality", "pacing", "overall",
            )},
        })
        committee = ReviewCommittee.evaluate(report, story_state_obligations=obligations)
        self.assertIn("story_state_obligation:THREAD-1:thread_introduction_due", committee.hard_gate_failures)
        self.assertEqual(len(committee.hard_gate_failures), 1)

    def test_resolution_deadline_cannot_be_covered_by_only_progress(self):
        obligation = {"issue_type": "thread_resolution_due",
                      "registry_id": "THREAD-MAINLINE", "proposal_required": True}
        proposal = ChapterStateDeltaProposal(thread_changes=[{
            "thread_id": "THREAD-MAINLINE", "after": "advanced",
            "progress_summary": "只推进，没有收束",
            "evidence": {"excerpt": "岚继续调查。", "reason": "调查仍在继续"},
        }])
        self.assertEqual(
            ChapterWorkflow._missing_story_state_obligation_ids(proposal, [obligation]),
            ["THREAD-MAINLINE"],
        )
        proposal.thread_changes[0].after = "resolved"
        self.assertEqual(ChapterWorkflow._missing_story_state_obligation_ids(proposal, [obligation]), [])

    def test_three_accepted_chapters_project_state_without_false_overdue_debt(self):
        self._save_plan()
        def change(identifier, after, content):
            return {"thread_id": identifier, "after": after,
                    "progress_summary": content,
                    "evidence": {"excerpt": content, "reason": "正文逐字支持"}}
        for number in (1, 2, 3):
            with self.subTest(chapter=number):
                before = self.service.obligation_report(self.project.novel_id, as_of_chapter=number)
                self.assertEqual(before.overdue_count, 0)
                if number == 3:
                    self.assertIn("thread_resolution_due", [item.issue_type for item in before.issues])
                    same_day = [item.issue_type for item in before.issues
                                if item.registry_id == "THREAD-CHAR-char_mo"]
                    self.assertEqual(same_day, ["thread_resolution_due"])
                content = {
                    1: "岚查问谁删除记录，记下原件的编号。",
                    2: "岚循编号继续核验原件。",
                    3: "墨带来原件，与岚核清删除者，调查至此结束。",
                }[number]
                proposal = {"thread_changes": []}
                if number == 1:
                    proposal["thread_changes"] = [change(key, "introduced", content) for key in ("THREAD-MAINLINE", "THREAD-CHAR-char_lan")]
                    proposal["question_changes"] = [{"question_id": "Q-DELETE", "after": "open", "evidence": {"excerpt": content, "reason": "问题明确打开"}}]
                    proposal["foreshadow_changes"] = [{"foreshadow_id": "FS-COPY", "after": "seeded", "evidence": {"excerpt": content, "reason": "编号已铺设"}}]
                elif number == 2:
                    proposal["thread_changes"] = [change("THREAD-MAINLINE", "advanced", content)]
                else:
                    proposal["thread_changes"] = [change(key, "resolved", content) for key in ("THREAD-MAINLINE", "THREAD-CHAR-char_lan", "THREAD-CHAR-char_mo")]
                    proposal["question_changes"] = [{"question_id": "Q-DELETE", "after": "resolved", "evidence": {"excerpt": content, "reason": "删除者已查清"}}]
                    proposal["foreshadow_changes"] = [{"foreshadow_id": "FS-COPY", "after": "paid_off", "evidence": {"excerpt": content, "reason": "原件完成核验"}}]
                identifier = self._put_revision(number, 1, content, [], accepted=True, proposal=proposal)
                projected = self.service.project_accepted_facts(self.project.novel_id, identifier, 1)
                self.assertEqual(projected.snapshot.through_chapter, number)
        final = self.service.obligation_report(self.project.novel_id, as_of_chapter=4)
        self.assertEqual(final.overdue_count, 0)
        self.assertEqual(final.issues, [])
