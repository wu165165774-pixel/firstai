from __future__ import annotations

import unittest

from app.planner.constraints import validate_story_bible_constraints


EVIDENCE_BRIEF = {
    "premise": (
        "港城档案修复师沈璃在整理受潮卷宗时，发现失踪记者林昭留下的铜铃暗号。"
    ),
    "pov_strategy": (
        "全书以沈璃第三人称限知为主；必要的林昭材料只能作为可核对档案出现。"
    ),
    "ending_constraint": (
        "结局必须解释铜铃暗号、北门封锁令和城主印调换之间的因果链；"
        "沈璃公开可证明的真相。"
    ),
    "additional_requirements": [
        "林昭的可信度必须通过行为与材料逐步变化。",
        "每章至少完成一个可验证的调查状态变化。",
    ],
    "constraints": [
        "调查只能观察、拍摄、扫描、测量、比对或引用既有记录；不得改变物证状态。"
    ],
    "estimated_chapter_count": 20,
}


def complete_candidate() -> dict:
    return {
        "world": {"premise": "围绕旧港口事故与档案展开的现实悬疑。"},
        "characters": [
            {"canonical_name": "沈璃", "role": "档案修复师"},
            {"canonical_name": "林昭", "role": "失踪记者"},
        ],
        "locations": [{"name": "档案馆"}],
        "rules": [
            {
                "name": "证据保全",
                "constraint": (
                    "调查只能观察、拍摄、扫描或比对证据，"
                    "不得修改、移动、销毁或制造证据。"
                ),
            }
        ],
        "timeline": [
            {
                "order": 1,
                "event": "沈璃从受潮卷宗中发现铜铃暗号。",
                "participants": ["沈璃"],
            },
            {
                "order": 2,
                "event": "北门封锁令的记录与铜铃暗号出现可核对的时间关联。",
                "participants": ["沈璃"],
            },
            {
                "order": 3,
                "event": "城主印调换的记录改变了林昭失踪案的调查方向。",
                "participants": ["沈璃", "林昭"],
            },
        ],
        "themes": ["真相与责任"],
    }


class StoryBibleBriefCoverageTests(unittest.TestCase):
    def test_realism_brief_extracts_people_instead_of_the_protagonists_actions(self):
        from app.benchmarks.book_briefs import build_fixed_book_brief
        from app.planner.constraints import _story_bible_required_character_violations

        brief = build_fixed_book_brief("realism").brief.model_dump(mode="json")
        missing = _story_bible_required_character_violations({}, brief)
        self.assertEqual({item.rsplit(": ", 1)[1] for item in missing}, {"林雯", "周启"})
        candidate = {"characters": [{"canonical_name": name} for name in ("林雯", "周启")]}
        self.assertEqual(_story_bible_required_character_violations(candidate, brief), [])
        for text in ("主角觉醒的工具", "主角成长的契机", "以主人公单一限知推进"):
            self.assertEqual(_story_bible_required_character_violations({}, {"pov_strategy": text}), [])
        explicit = {"premise": "主角觉醒在村中调查。"}
        self.assertTrue(_story_bible_required_character_violations({}, explicit)[0].endswith("觉醒"))

    def test_rejects_missing_explicit_person_and_ending_timeline_anchors(self) -> None:
        candidate = complete_candidate()
        candidate["characters"] = [{"canonical_name": "沈璃"}]
        candidate["timeline"] = candidate["timeline"][:1]

        violations = validate_story_bible_constraints(
            candidate,
            brief_context=(EVIDENCE_BRIEF,),
        )

        self.assertTrue(
            any("explicit Brief character" in item and "林昭" in item for item in violations),
            violations,
        )
        self.assertTrue(
            any("ending anchor" in item and "北门封锁令" in item for item in violations),
            violations,
        )
        self.assertTrue(
            any("ending anchor" in item and "城主印" in item for item in violations),
            violations,
        )
        self.assertTrue(
            any("causal timeline" in item and "3" in item for item in violations),
            violations,
        )

    def test_accepts_candidate_covering_explicit_people_and_ending_anchors(self) -> None:
        violations = validate_story_bible_constraints(
            complete_candidate(),
            brief_context=(EVIDENCE_BRIEF,),
        )

        self.assertEqual(violations, [])

    def test_accepts_compound_north_gate_order_written_in_natural_syntax(self) -> None:
        candidate = complete_candidate()
        candidate["timeline"][1]["event"] = (
            "沈璃前往北门调查封锁令的颁布。"
        )

        violations = validate_story_bible_constraints(
            candidate,
            brief_context=(EVIDENCE_BRIEF,),
        )

        self.assertEqual(violations, [])

    def test_compound_anchor_components_must_share_one_timeline_event(self) -> None:
        candidate = complete_candidate()
        candidate["timeline"][0]["event"] = (
            "沈璃根据铜铃暗号听闻封锁令曾经颁布。"
        )
        candidate["timeline"][1]["event"] = "沈璃随后前往北门。"

        violations = validate_story_bible_constraints(
            candidate,
            brief_context=(EVIDENCE_BRIEF,),
        )

        self.assertTrue(
            any("ending anchor" in item and "北门封锁令" in item for item in violations),
            violations,
        )

    def test_does_not_apply_full_book_coverage_floor_to_ordinary_brief(self) -> None:
        brief = {
            "premise": "一名旅人寻找故乡。",
            "estimated_chapter_count": 8,
            "ending_constraint": "旅人最终作出选择。",
        }
        candidate = {
            "world": {"premise": "旅人寻找故乡。"},
            "characters": [{"canonical_name": "旅人"}],
            "locations": [{"name": "故乡"}],
            "rules": [],
            "timeline": [],
            "themes": ["归途"],
        }

        violations = validate_story_bible_constraints(
            candidate,
            brief_context=(brief,),
        )

        self.assertEqual(violations, [])


if __name__ == "__main__":
    unittest.main()
