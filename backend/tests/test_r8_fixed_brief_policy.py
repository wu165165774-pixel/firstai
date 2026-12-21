from __future__ import annotations

import unittest

from scripts.r8_fixed_brief_policy import (
    build_arc_instruction,
    build_blueprint_instruction,
    build_chapter_plan_instruction,
    build_edition_instruction,
    build_edition_policy_metadata,
    build_generation_instruction,
    planning_token_budgets,
)


class R8FixedBriefPolicyTests(unittest.TestCase):
    def test_missing_optional_fields_do_not_leak_runner_labels_into_a_custom_book(self) -> None:
        from scripts.r8_fixed_brief_policy import project_identity

        premise = "  清晨\n他在旧码头  发现了" + "一片海" * 15
        title, genre = project_identity("custom", title=None, genre=None, premise=premise)
        self.assertEqual((title, genre), (" ".join(premise.split())[:32], ""))
        self.assertEqual(project_identity("custom", title="未落潮", genre="奇幻", premise=premise),
                         ("未落潮", "奇幻"))
        self.assertEqual(project_identity("realism", title=None, genre=None, premise=premise),
                         ("R8 realism", "realism"))

    def test_planning_limits_for_new_automatic_books_by_profile(self) -> None:
        from app.blueprints.schemas import BlueprintGenerateRequest

        for profile in ("custom", "mystery", "fantasy", "realism"):
            for automatic in (False, True):
                with self.subTest(profile=profile, automatic=automatic):
                    request = BlueprintGenerateRequest(
                        user_id="planner-user", **planning_token_budgets(profile, automatic=automatic),
                    )
                    limits = (request.story_bible_max_tokens, request.novel_plan_max_tokens,
                              request.chapter_plan_max_tokens, request.chapter_token_budget)
                    if not automatic:
                        self.assertEqual(limits, (6500, 5000, None, 7500))
                    elif profile == "custom":
                        self.assertEqual(limits, (18000, 32000, 24000, 24000))
                    elif profile == "realism":
                        self.assertEqual(limits, (32000, 32000, 24000, 24000))
                    else:
                        self.assertEqual(limits, (18000, 16000, None, 16000))

    def test_each_fixed_profile_has_distinct_blueprint_constraints(self) -> None:
        mystery = build_blueprint_instruction("mystery")
        fantasy = build_blueprint_instruction("fantasy")
        realism = build_blueprint_instruction("realism")

        self.assertIn("锁槽", mystery)
        self.assertIn("星纹", fantasy)
        self.assertIn("现实法律意见", realism)
        self.assertIn("main_plot 各自落实为可核验不同的目标、参与者、行动和不可逆结果", realism)
        self.assertIn("重复节拍视为已覆盖", realism)
        self.assertIn("保有独立意愿和至少一条不围绕治疗费的生活线", realism)
        self.assertIn(
            "父亲必须保有独立意愿和至少一条不围绕治疗费的生活线。",
            realism,
        )
        self.assertIn("只改称角色姓名", realism)
        self.assertIn("不同目标、参与者与不可逆结果", realism)
        self.assertNotIn("铜铃", fantasy)
        self.assertNotIn("星纹", realism)
        self.assertNotIn("main_plot 各自落实", mystery)
        self.assertNotIn("main_plot 各自落实", fantasy)
        for instruction in (mystery, fantasy, realism):
            self.assertIn("固定章节号", instruction)
            self.assertIn("Story Bible", instruction)

    def test_arc_and_chapter_contracts_keep_profile_rules(self) -> None:
        for instruction in (build_arc_instruction("fantasy"), build_chapter_plan_instruction("fantasy")):
            self.assertIn("龙印规则", instruction)
            self.assertIn("燃料本质", instruction)
            self.assertIn("三组早先选择与后章延迟后果", instruction)
            self.assertIn("不能把当场损耗", instruction)
        chapter = build_chapter_plan_instruction("realism")
        self.assertIn("candidate_arc_id", chapter)
        self.assertIn("取得方式与知情范围", chapter)
        self.assertIn("opening_state", chapter)
        self.assertIn("如何通知、识别和核对参与者是否在范围内", chapter)
        self.assertIn("未确认项也只是被记为待核", chapter)
        self.assertIn("不重演选择过程或反复铺陈相同代价", chapter)
        self.assertNotIn("如何通知、识别和核对参与者是否在范围内", build_chapter_plan_instruction("fantasy"))

    def test_edition_contract_keeps_entity_and_story_state_guards(self) -> None:
        instruction = build_edition_instruction("fantasy", "- char-1: 阿岚")

        self.assertIn("{chapter_number}", instruction)
        self.assertIn("阿岚", instruction)
        self.assertIn("Story State", instruction)
        self.assertIn("每次使用星纹", instruction)
        self.assertNotIn("铜铃", instruction)

    def test_review_supplements_preserve_fixed_policy_and_combined_budget(self) -> None:
        for profile in ("realism", "fantasy"):
            base = build_chapter_plan_instruction(profile)
            suffix = "只听一次，不得另存。"
            combined = build_chapter_plan_instruction(profile, additional="  " + suffix + "  ")
            self.assertEqual(combined, base + "\n\n本轮隔离审阅附加约束：\n" + suffix)
            with self.assertRaisesRegex(ValueError, "combined"):
                build_chapter_plan_instruction(profile, additional="字" * 4000)
        with self.assertRaisesRegex(ValueError, "requires fantasy or realism"):
            build_chapter_plan_instruction("mystery", additional="额外指令")

    def test_custom_generation_registers_recurring_places_and_scopes_author_permission(self) -> None:
        custom = build_generation_instruction("custom")
        for clause in ("timeline.location", "locations.name", "后果与结局", "作者明确授权", "未授权的提案"):
            self.assertIn(clause, custom)
        for profile in ("mystery", "fantasy", "realism"):
            self.assertEqual(build_generation_instruction(profile), build_blueprint_instruction(profile))

    def test_custom_chapter_keeps_outcomes_out_of_opening(self) -> None:
        chapter = build_chapter_plan_instruction("custom")
        self.assertIn("第一场开始前", chapter)
        self.assertIn("最后一场后的实际变化", chapter)
        self.assertNotIn("同时体现本章", chapter)
        self.assertIn("拆出的任何一份", chapter)
        self.assertIn("同一事件只安排一次", build_arc_instruction("custom"))

    def test_unknown_profile_fails_closed(self) -> None:
        with self.assertRaisesRegex(ValueError, "unsupported R8 fixed"):
            build_blueprint_instruction("romance")
        with self.assertRaisesRegex(ValueError, "unsupported R8 fixed"):
            build_edition_instruction("unknown", "")

    def test_only_mystery_enables_protected_physical_evidence_gate(self) -> None:
        self.assertEqual(
            build_edition_policy_metadata("mystery"),
            {"immutable_evidence_contract": "mystery_grounding_v1"},
        )
        for profile in ("fantasy", "realism"):
            self.assertNotIn("immutable_evidence_contract", build_edition_policy_metadata(profile))
        with self.assertRaises(ValueError):
            build_edition_policy_metadata("unknown")


if __name__ == "__main__":
    unittest.main()
