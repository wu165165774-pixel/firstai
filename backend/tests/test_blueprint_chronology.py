from __future__ import annotations

from types import SimpleNamespace
import unittest

from app.blueprints.chronology import validate_irreversible_event_chronology


def chapter(number: int, **fields: str) -> SimpleNamespace:
    return SimpleNamespace(chapter_number=number, **{"scene_beats": [], **fields})


class BlueprintChronologyTests(unittest.TestCase):
    def test_repeated_publication_and_new_dismissal_are_blocked(self) -> None:
        issues = validate_irreversible_event_chronology([
            chapter(12, closing_state="沈璃已把本人署名的复制件张贴公开。"),
            chapter(14, closing_state="她已接受职务处置的最终结果。"),
            chapter(16, opening_state="沈璃已被解除修复师职务。"),
            chapter(
                18,
                summary="她张贴本人署名的公开声明复制件。",
                hook="城主府送达解除修复师职务的书面决定。",
            ),
        ])
        self.assertEqual(
            {issue["code"] for issue in issues},
            {"irreversible_publication_repeated", "irreversible_dismissal_repeated"},
        )
        self.assertTrue(all(issue["path"] == "chapters.18" for issue in issues))

    def test_completed_events_cannot_become_future_intents_or_suspensions(self) -> None:
        issues = validate_irreversible_event_chronology([
            chapter(11, closing_state="声明复制件已经张贴，她已被解除修复师职务。"),
            chapter(13, opening_state="她准备公开四项内容，被暂停修复职务。"),
        ])
        self.assertEqual(
            {issue["code"] for issue in issues},
            {"irreversible_publication_state_reversal", "irreversible_dismissal_state_reversal"},
        )

    def test_aftereffect_references_do_not_repeat_completed_events(self) -> None:
        self.assertEqual(validate_irreversible_event_chronology([
            chapter(11, closing_state="沈璃已把本人署名的复制件张贴公开。"),
            chapter(14, closing_state="她已接受职务处置的最终结果。"),
            chapter(16, opening_state="沈璃以被解职身份核对既有声明副本。"),
            chapter(18, summary="她核对已公开的复制件，记录解职后的问询答复。"),
        ]), [])

    def test_completed_but_unposted_statement_is_not_publication(self) -> None:
        issues = validate_irreversible_event_chronology([
            chapter(
                10,
                objective="完成个人署名的公开声明定稿。",
                closing_state=(
                    "定稿已经完成，但尚未张贴，公开仍未发生。"
                ),
                hook="定稿已署名，只差张贴这一步；张贴与否尚待决定。",
            ),
            chapter(
                11,
                summary="她把声明复制件张贴在阅览室。",
                closing_state="声明复制件已经张贴。",
            ),
        ])
        self.assertEqual(issues, [])

    def test_posted_existing_order_is_not_personal_statement_publication(self) -> None:
        issues = validate_irreversible_event_chronology([
            SimpleNamespace(
                chapter_number=7,
                scene_beats=[
                    SimpleNamespace(
                        title="查看已张贴条款",
                        purpose="核对既有秩序",
                        summary="她到北门外围观察已张贴条款，原件仍不可取用。",
                    )
                ]
            ),
            chapter(
                11,
                summary="她在既有卷宗阅览室张贴已署名的声明复制件。",
                closing_state="个人声明复制件已张贴并可供核验。",
            ),
        ])
        self.assertEqual(issues, [])

    def test_statement_ready_to_post_is_not_already_published(self) -> None:
        issues = validate_irreversible_event_chronology([
            chapter(
                10,
                summary="声明已具备张贴形态，但张贴、签收与存档程序都还没有发生。",
                closing_state="声明仍在沈璃手中，尚未张贴。",
            ),
            chapter(
                11,
                summary="她在既有卷宗阅览室张贴已署名的声明复制件。",
                closing_state="个人声明复制件已张贴并可供核验。",
            ),
        ])
        self.assertEqual(issues, [])

    def test_later_posted_personal_statement_is_still_blocked(self) -> None:
        issues = validate_irreversible_event_chronology([
            chapter(7, closing_state="个人声明已在阅览室张贴。"),
            chapter(11, summary="她重新张贴个人声明复制件。"),
        ])
        self.assertEqual(
            [issue["code"] for issue in issues],
            ["irreversible_publication_repeated"],
        )

    def test_later_chapter_may_reference_prior_chapter_posting(self) -> None:
        issues = validate_irreversible_event_chronology([
            chapter(11, closing_state="个人声明复制件已张贴并可供核验。"),
            chapter(
                12,
                opening_state="第11章张贴的声明复制件及登记时刻已留存。",
                summary="她把第11章的张贴登记时刻与本日送达时间并列誊写。",
            ),
        ])
        self.assertEqual(issues, [])

    def test_comparing_prior_posted_copy_is_not_a_new_publication(self) -> None:
        issues = validate_irreversible_event_chronology([
            chapter(11, closing_state="个人声明复制件已张贴并可供核验。"),
            chapter(
                13,
                objective="沈璃对照第11章已公开张贴的声明及旁边复制件，核验字段对应。",
                scene_beats=[
                    SimpleNamespace(
                        title="对照张贴声明与附页",
                        purpose="核对既有内容",
                        summary="她查看已张贴的声明复制件，不改变张贴物。",
                    )
                ],
            ),
        ])
        self.assertEqual(issues, [])

    def test_prior_posting_reference_does_not_hide_new_posting(self) -> None:
        issues = validate_irreversible_event_chronology([
            chapter(11, closing_state="个人声明复制件已张贴并可供核验。"),
            chapter(
                13,
                summary="她对照第11章已张贴的声明后，在另一处张贴新的公开声明复制件。",
            ),
        ])
        self.assertEqual(
            [issue["code"] for issue in issues],
            ["irreversible_publication_repeated"],
        )

    def test_posting_item_noun_phrase_is_not_an_action(self) -> None:
        issues = validate_irreversible_event_chronology([
            chapter(11, closing_state="个人声明复制件已张贴并可供核验。"),
            chapter(
                14,
                scene_beats=[
                    SimpleNamespace(
                        title="张贴件与旁附复制件对照",
                        purpose="核查附件范围",
                        summary="沈璃只做文字与字段核对。",
                    )
                ],
            ),
        ])
        self.assertEqual(issues, [])

    def test_v40_existing_posting_references_do_not_trigger_repeat_gate(self) -> None:
        issues = validate_irreversible_event_chronology([
            chapter(11, closing_state="个人声明复制件已张贴并可供核验。"),
            chapter(
                13,
                summary="沈璃在既有卷宗阅览室对照已张贴声明与旁边的封锁令、B-3复制件，编出自用字段索引。",
                conflict="沈璃需要把已张贴声明与旁边复制件整理成可重复核对的索引。",
                reveal="张贴声明旁的封锁令与B-3复制件只能支持字段名、位置与可读原文。",
                scene_beats=[
                    SimpleNamespace(
                        title="既有副本的字段核对",
                        purpose="确认可引用范围",
                        summary="沈璃在阅览室逐件核对已张贴声明、旁边的封锁令复制件与B-3复制件。",
                    )
                ],
            ),
        ])
        self.assertEqual(issues, [])

    def test_against_prior_chapter_reference_still_blocks_new_posting(self) -> None:
        issues = validate_irreversible_event_chronology([
            chapter(11, closing_state="个人声明复制件已张贴并可供核验。"),
            chapter(12, summary="承接第11章张贴声明后，她又张贴一份新的声明复制件。"),
        ])
        self.assertEqual(
            [issue["code"] for issue in issues],
            ["irreversible_publication_repeated"],
        )

    def test_explicitly_negated_reposting_is_not_a_new_publication(self) -> None:
        for text in (
            "她不重新张贴、不重新起草，也不改动任何张贴物。",
            "她不会再次张贴声明复制件。",
            "她未张贴本人署名的声明复制件。",
        ):
            with self.subTest(text=text):
                self.assertEqual(validate_irreversible_event_chronology([
                    chapter(11, closing_state="个人声明复制件已张贴并可供核验。"),
                    chapter(20, summary=text),
                ]), [])

    def test_negated_reposting_does_not_hide_later_positive_action(self) -> None:
        issues = validate_irreversible_event_chronology([
            chapter(11, closing_state="个人声明复制件已张贴并可供核验。"),
            chapter(20, summary="她不重新张贴旧声明，但随后又张贴一份新的声明复制件。"),
        ])
        self.assertEqual(
            [issue["code"] for issue in issues],
            ["irreversible_publication_repeated"],
        )

    def test_double_negation_still_blocks_positive_reposting(self) -> None:
        for text in (
            "她不得不重新张贴声明复制件。",
            "她并非不重新张贴声明复制件。",
        ):
            with self.subTest(text=text):
                issues = validate_irreversible_event_chronology([
                    chapter(11, closing_state="个人声明复制件已张贴并可供核验。"),
                    chapter(20, summary=text),
                ])
                self.assertEqual(
                    [issue["code"] for issue in issues],
                    ["irreversible_publication_repeated"],
                )


if __name__ == "__main__":
    unittest.main()
