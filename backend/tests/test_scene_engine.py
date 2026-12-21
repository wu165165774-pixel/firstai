from __future__ import annotations

import unittest

from app.novels.schemas import ChapterPlan, ChapterPlanSceneBeat
from app.scene_engine import (
    ChapterBoundaryContract,
    SceneContract,
    SceneContractValidator,
    SceneEngineConflictError,
    ScenePlanner,
    SceneStateChange,
    terminal_marker_from_closing_state,
    validate_chapter_boundary,
)
class ScenePlannerTests(unittest.TestCase):
    @staticmethod
    def _chapter(*, beats=None, target=3000) -> ChapterPlan:
        return ChapterPlan(
            chapter_plan_id="chapter-1",
            novel_id="novel-1",
            arc_id="arc-1",
            volume_number=1,
            arc_number=1,
            chapter_number=1,
            revision=2,
            source_project_revision=1,
            source_story_bible_revision=1,
            source_novel_plan_revision=1,
            source_story_arc_revision=1,
            title="潮洞",
            objective="确认记录是否被修改。",
            opening_state="岚仍相信记录是真的。",
            closing_state="岚决定进入潮洞。",
            conflict="纸本记录与港务数据库冲突。",
            reveal="删除记录来自内部权限。",
            target_word_count=target,
            scene_beats=beats or [
                ChapterPlanSceneBeat(
                    beat_id="beat-1",
                    order=1,
                    title="核对纸本",
                    summary="岚发现纸本有第二种墨迹。",
                    purpose="建立证据冲突。",
                    character_ids=["char-lan"],
                    location_id="loc-archive",
                    metadata={"rhythm": "quiet"},
                ),
                ChapterPlanSceneBeat(
                    beat_id="beat-2",
                    order=2,
                    title="追问墨",
                    summary="岚逼问墨的权限来源。",
                    purpose="推动关系冲突。",
                    character_ids=["char-lan", "char-mo"],
                    location_id="loc-archive",
                    metadata={
                        "turning_point": "墨承认自己见过删除指令。",
                        "state_changes": [
                            {
                                "change_type": "knowledge",
                                "summary": "岚确认删除记录并非系统故障。",
                            }
                        ],
                    },
                ),
            ],
            created_at="2026-08-24T00:00:00+00:00",
            updated_at="2026-08-24T00:00:00+00:00",
        )

    def test_compile_allocates_budget_and_carries_state(self) -> None:
        plan = ScenePlanner().compile(self._chapter(target=3001))
        self.assertEqual(plan.chapter_plan_revision, 2)
        self.assertEqual(len(plan.scenes), 2)
        self.assertEqual(
            sum(scene.target_word_count for scene in plan.scenes),
            3001,
        )
        self.assertEqual(plan.scenes[0].opening_state, "岚仍相信记录是真的。")
        self.assertEqual(
            plan.scenes[1].opening_state,
            plan.scenes[0].exit_state,
        )
        self.assertEqual(plan.scenes[0].rhythm, "quiet")
        self.assertEqual(plan.scenes[1].required_changes[0].change_type, "knowledge")
        self.assertNotEqual(
            plan.scenes[0].opening_state,
            plan.scenes[0].exit_state,
        )

    def test_rejects_non_contiguous_or_duplicate_beats(self) -> None:
        chapter = self._chapter(
            beats=[
                ChapterPlanSceneBeat(
                    beat_id="beat-1",
                    order=2,
                    title="失序",
                )
            ]
        )
        with self.assertRaisesRegex(SceneEngineConflictError, "contiguous"):
            ScenePlanner().compile(chapter)

    def test_compile_never_silently_discards_explicit_markers(self) -> None:
        chapter = self._chapter()
        terms = [f"证据-{index}" for index in range(32)]
        chapter.scene_beats[0].metadata["quality_contract"] = {"required_terms": terms}
        self.assertEqual(ScenePlanner().compile(chapter).scenes[0].required_terms, terms)
        for invalid in (terms + ["超限"], 42, ["有效", None]):
            with self.subTest(invalid=invalid):
                chapter.scene_beats[0].metadata["quality_contract"]["required_terms"] = invalid
                with self.assertRaisesRegex(SceneEngineConflictError, "required_terms"):
                    ScenePlanner().compile(chapter)

    def test_contract_source_digest_is_stable_and_coordinates_bound(self) -> None:
        first = ScenePlanner().compile(self._chapter())
        second = ScenePlanner().compile(self._chapter())
        self.assertEqual(first.source_digest, second.source_digest)
        self.assertEqual(first.scenes[0].source_digest, first.source_digest)
        self.assertTrue(first.scenes[0].scene_id.startswith("scene_chapter-1_2_"))

        changed_timestamps = self._chapter().model_copy(
            update={
                "created_at": "2030-01-01T00:00:00+00:00",
                "updated_at": "2030-01-02T00:00:00+00:00",
            }
        )
        self.assertEqual(
            first.source_digest,
            ScenePlanner().compile(changed_timestamps).source_digest,
        )

    def test_compile_rejects_discarded_state_change_requirements(self) -> None:
        chapter = self._chapter()
        change = {"change_type": "knowledge", "summary": "取得来源", "evidence_target": "生成日志"}
        for invalid in ([change] * 9, [change, None], "invalid"):
            with self.subTest(invalid=invalid):
                chapter.scene_beats[0].metadata["state_changes"] = invalid
                with self.assertRaisesRegex(SceneEngineConflictError, "state_changes"):
                    ScenePlanner().compile(chapter)

    def test_validator_checks_explicit_scene_boundaries(self) -> None:
        plan = ScenePlanner().compile(
            self._chapter(
                beats=[
                    ChapterPlanSceneBeat(
                        beat_id="beat-1",
                        order=1,
                        title="审问",
                        purpose="确认权限来源。",
                        character_ids=["char-lan", "char-mo"],
                        location_id="loc-archive",
                        metadata={
                            "quality_contract": {
                                "pov_markers": ["岚"],
                                "location_markers": ["档案室"],
                                "participant_markers": {"char-mo": ["墨"]},
                                "required_terms": ["证据"],
                                "state_change_markers": ["承认"],
                            }
                        },
                    ),
                    ChapterPlanSceneBeat(
                        beat_id="beat-2",
                        order=2,
                        title="离开",
                        purpose="带着证据离开。",
                        metadata={
                            "quality_contract": {
                                "reserved_terms": ["幽冥谷"]
                            }
                        },
                    ),
                ]
            )
        )
        validator = SceneContractValidator()
        result = validator.validate(
            plan.scenes[0],
            "岚在档案室找到证据，墨承认权限来自内部。",
            future_contracts=plan.scenes[1:],
        )
        self.assertTrue(result.valid)

        failed = validator.validate(
            plan.scenes[0],
            "岚在档案室听见幽冥谷的传闻。",
            future_contracts=plan.scenes[1:],
        )
        self.assertFalse(failed.valid)
        self.assertEqual(
            failed.violation_codes,
            ["missing_required_term", "future_information_leakage", "missing_participant", "required_state_change_missing"],
        )

    def test_validator_plan_requires_one_content_per_scene(self) -> None:
        plan = ScenePlanner().compile(self._chapter())
        with self.assertRaisesRegex(ValueError, "exactly one"):
            SceneContractValidator().validate_plan(plan, ["only one"])

    def test_each_explicit_evidence_target_is_required(self) -> None:
        contract = ScenePlanner().compile(self._chapter()).scenes[0].model_copy(update={
            "required_changes": [
                SceneStateChange(
                    change_type="knowledge", summary="取得来源", evidence_target="来源：生成日志"),
                SceneStateChange(
                    change_type="knowledge", summary="取得日期", evidence_target="日期：二十年前"),
            ],
            "state_change_markers": ["来源已核", "核对完成"],
        })
        validator = SceneContractValidator()
        partial = validator.validate(contract, "来源：生成日志。核对完成。")
        self.assertFalse(partial.valid)
        self.assertEqual(partial.issues[0].evidence, "日期：二十年前")
        self.assertTrue(validator.validate(contract, "来源：生成日志。日期：二十年前。来源已核。").valid)

    def test_boundary_contract_blocks_explicit_terms_and_patterns(self) -> None:
        contract = ChapterBoundaryContract(
            forbidden_terms=["account-unknown"],
            forbidden_regex_patterns=[r"chapter\s+\d+"],
            closing_markers=["approval_pending"],
            minimum_non_whitespace_characters=20,
            maximum_non_whitespace_characters=120,
        )
        safe = "The record remains unchanged and approval_pending."
        self.assertEqual(validate_chapter_boundary(safe, contract), [])
        violations = validate_chapter_boundary(
            "chapter 7 says account-unknown. The record remains approval_pending.", contract,
        )
        self.assertIn("forbidden_term:account-unknown", violations)
        self.assertTrue(any(item.startswith("forbidden_regex:") for item in violations))

    def test_boundary_contract_enforces_configured_length_and_closing_markers(self) -> None:
        contract = ChapterBoundaryContract(
            minimum_non_whitespace_characters=90,
            maximum_non_whitespace_characters=180,
            closing_markers=["approval_pending"],
            forbidden_terms=["approval granted"],
        )
        closing = "approval_pending"
        for length in (90, 135, 180):
            with self.subTest(length=length):
                self.assertEqual(validate_chapter_boundary("x" * (length - len(closing)) + closing, contract), [])
        for length, violation_prefix in (
            (89, "content_length_below_boundary:"),
            (181, "content_length_above_boundary:"),
        ):
            with self.subTest(length=length):
                violations = validate_chapter_boundary(
                    "x" * (length - len(closing)) + closing, contract,
                )
                self.assertTrue(any(item.startswith(violation_prefix) for item in violations))
        self.assertIn("closing_state_missing:approval_pending", validate_chapter_boundary("x" * 90, contract))
        self.assertIn("forbidden_term:approval granted", validate_chapter_boundary(
            "approval granted " + "x" * 90 + closing, contract,
        ))

    def test_boundary_contract_is_stateless_between_explicit_contracts(self) -> None:
        unknown_contract = ChapterBoundaryContract(closing_markers=["identifier remains unknown"])
        resolved_contract = ChapterBoundaryContract(
            required_terms=["identifier ZX-417"],
            forbidden_terms=["identifier remains unknown"],
        )
        discovered = "identifier ZX-417 appears in the register."
        self.assertIn("closing_state_missing:identifier remains unknown", validate_chapter_boundary(
            discovered, unknown_contract,
        ))
        self.assertEqual(validate_chapter_boundary(discovered, resolved_contract), [])
        self.assertIn("forbidden_term:identifier remains unknown", validate_chapter_boundary(
            discovered + " identifier remains unknown.", resolved_contract,
        ))

    def test_required_quotes_survive_compression_and_are_opt_in(self) -> None:
        contract = ChapterBoundaryContract(required_terms=[
            "目录页生成时统一写入", "  值班排班登记  ", "值班排班登记",
        ])
        self.assertEqual(contract.required_terms, ["目录页生成时统一写入", "值班排班登记"])
        compressed = "名册载明：值班排班登记。她收起回执。"
        self.assertEqual(validate_chapter_boundary(compressed, contract), [
            "missing_required_term:目录页生成时统一写入",
        ])
        self.assertEqual(validate_chapter_boundary(
            compressed + "来源栏：目录页生成时统一写入。", contract,
        ), [])
        self.assertEqual(validate_chapter_boundary(compressed, {}), [])
        bound = ChapterBoundaryContract(
            minimum_non_whitespace_characters=90,
            required_terms=["recorded by the index-generation process"],
        )
        self.assertIn("missing_required_term:recorded by the index-generation process",
                      validate_chapter_boundary("字" * 900, bound))
        self.assertEqual(ChapterBoundaryContract(required_terms=[""]).required_terms, [])
        for invalid in ("source", {"source": "value"}, [1], ["value"] * 65):
            with self.subTest(invalid=invalid):
                with self.assertRaises(ValueError):
                    ChapterBoundaryContract.model_validate({"required_terms": invalid})

    def test_explicit_length_band_counts_non_whitespace_and_rejects_reversed_window(self):
        contract = ChapterBoundaryContract(
            minimum_non_whitespace_characters=3, maximum_non_whitespace_characters=5,
        )
        self.assertEqual(validate_chapter_boundary("甲 乙\n丙", contract), [])
        self.assertIn("content_length_below_boundary:2:3", validate_chapter_boundary("甲 乙", contract))
        self.assertIn("content_length_above_boundary:6:5", validate_chapter_boundary("甲乙丙丁戊己", contract))
        with self.assertRaises(ValueError):
            ChapterBoundaryContract(minimum_non_whitespace_characters=5, maximum_non_whitespace_characters=3)

    def test_boundary_contract_keeps_minimum_aim_preference_and_hard_maximum_distinct(self):
        contract = ChapterBoundaryContract(
            minimum_non_whitespace_characters=3300,
            writing_aim_non_whitespace_characters=4100,
            preferred_maximum_non_whitespace_characters=4500,
            maximum_non_whitespace_characters=8000,
        )
        self.assertEqual(contract.minimum_non_whitespace_characters, 3300)
        self.assertEqual(contract.writing_aim_non_whitespace_characters, 4100)
        self.assertEqual(contract.preferred_maximum_non_whitespace_characters, 4500)
        self.assertEqual(contract.maximum_non_whitespace_characters, 8000)
        for invalid in (
            {"minimum_non_whitespace_characters": 4501,
             "preferred_maximum_non_whitespace_characters": 4500},
            {"minimum_non_whitespace_characters": 3300,
             "writing_aim_non_whitespace_characters": 3200},
            {"preferred_maximum_non_whitespace_characters": 4500,
             "writing_aim_non_whitespace_characters": 4600},
            {"preferred_maximum_non_whitespace_characters": 4501,
             "maximum_non_whitespace_characters": 4500},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                ChapterBoundaryContract(**invalid)

    def test_chapter_boundary_contract_blocks_explicit_leaks_and_repetition(self) -> None:
        contract = ChapterBoundaryContract(
            forbidden_character_markers=["馆长"],
            forbidden_object_markers=["无署名信封"],
            closing_markers=["调查目标转向账户持有人"],
            closing_must_be_terminal=True,
            post_closing_forbidden_terms=["打电话"],
            unique_conclusion_markers=["同一账户在七秒内写入两套记录"],
        )
        content = (
            "沈璃确认同一账户在七秒内写入两套记录。"
            "馆长留下无署名信封。"
            "结论是调查目标转向账户持有人。"
            "调查目标转向账户持有人后，她决定打电话。"
            "同一账户在七秒内写入两套记录。"
        )
        violations = validate_chapter_boundary(content, contract)
        self.assertEqual(
            violations[:3],
            [
                "unauthorized_character:馆长",
                "unauthorized_object:无署名信封",
                "post_closing_event:打电话",
            ],
        )
        self.assertTrue(
            any(
                item.startswith("post_closing_content:")
                for item in violations
            )
        )
        self.assertEqual(
            violations[-1],
            "repeated_conclusion:同一账户在七秒内写入两套记录:2",
        )

    def test_empty_chapter_boundary_contract_is_inert(self) -> None:
        self.assertEqual(
            validate_chapter_boundary("普通正文。", {}),
            [],
        )

    def test_chapter_boundary_contract_blocks_unplanned_identifier_variants(self) -> None:
        contract = ChapterBoundaryContract(
            allowed_terminal_ids=["A-12", "B-07"],
            terminal_id_pattern=r"(?<![A-Za-z0-9])(?:[A-Z]-\d{2,4}|T-\d{4})(?![A-Za-z0-9])",
            allowed_account_markers=["值字第〇四一号"],
            account_id_pattern=r"值字第[〇零一二三四五六七八九十\d]{2,8}号",
        )
        violations = validate_chapter_boundary(
            "A-12与B-07的记录旁出现了A-07、D-02和T-0000，账户值字第041号。",
            contract,
        )
        self.assertEqual(
            violations,
            [
                "unauthorized_terminal_id:A-07",
                "unauthorized_terminal_id:D-02",
                "unauthorized_terminal_id:T-0000",
                "unauthorized_account_id:值字第041号",
            ],
        )

    def test_chapter_boundary_accepts_only_explicit_closing_alternatives(self) -> None:
        contract = ChapterBoundaryContract(
            closing_markers=["调查目标转向账户持有人"],
            closing_marker_alternatives=["调查目标——账户持有人"],
            closing_must_be_terminal=True,
        )

        self.assertEqual(
            validate_chapter_boundary(
                "结论明确。调查目标转向账户持有人。",
                contract,
            ),
            [],
        )
        self.assertEqual(
            validate_chapter_boundary(
                "结论明确。调查目标——账户持有人。",
                contract,
            ),
            [],
        )
        self.assertEqual(
            validate_chapter_boundary("结论明确。", contract),
            [
                "closing_state_missing_any:"
                "调查目标转向账户持有人|调查目标——账户持有人"
            ],
        )
        # Any text after the first closing marker is post-closing content,
        # even if a later marker appears at the very end.
        self.assertEqual(
            validate_chapter_boundary(
                "调查目标转向账户持有人。调查目标——账户持有人。后续事件。",
                contract,
            ),
            [
                "post_closing_content:调查目标——账户持有人。后续事件"
            ],
        )

    def test_plan_closing_state_can_supply_terminal_boundary_anchor(self) -> None:
        marker = terminal_marker_from_closing_state(
            "持有人与经办人字段仍待核；下一步核查1998-07-15发放记录的原始经办字段。"
        )
        self.assertEqual(marker, "下一步核查1998-07-15发放记录的原始经办字段")
        contract = ChapterBoundaryContract(
            closing_markers=[marker],
            closing_must_be_terminal=True,
        )
        self.assertEqual(
            validate_chapter_boundary(
                "她标记两个字段待核。下一步核查1998-07-15发放记录的原始经办字段。",
                contract,
            ),
            [],
        )
        self.assertEqual(
            validate_chapter_boundary(
                "她标记两个字段待核。下一步核查1998-07-15发放记录的原始经办字段。她离开库房。",
                contract,
            )[0],
            "post_closing_content:她离开库房",
        )

    def test_plan_closing_state_terminal_anchor_fails_closed_when_empty(self) -> None:
        with self.assertRaisesRegex(ValueError, "must not be empty"):
            terminal_marker_from_closing_state("  ")

    def test_chapter_boundary_forbidden_terms_are_explicit(self) -> None:
        violations = validate_chapter_boundary(
            "沈璃没有使用T-0000，只看了审计屏幕。",
            {"forbidden_terms": ["T-0000"]},
        )
        self.assertEqual(violations, ["forbidden_term:T-0000"])

    def test_chapter_boundary_forbidden_regex_patterns_are_deterministic(self) -> None:
        contract = ChapterBoundaryContract(
            forbidden_regex_patterns=[r"(?:第二天|下午)", r"\d"],
        )
        self.assertEqual(
            validate_chapter_boundary("第二天下午，她看见第3页。", contract),
            [
                r"forbidden_regex:(?:第二天|下午):第二天",
                r"forbidden_regex:\d:3",
            ],
        )

    def test_invalid_chapter_boundary_forbidden_regex_fails_closed(self) -> None:
        with self.assertRaisesRegex(ValueError, "invalid forbidden regex"):
            ChapterBoundaryContract(forbidden_regex_patterns=["["])

    def test_chapter_boundary_can_cap_non_whitespace_length(self) -> None:
        self.assertEqual(
            validate_chapter_boundary(
                "甲 乙丙丁",
                {"maximum_non_whitespace_characters": 3},
            ),
            ["content_length_above_boundary:4:3"],
        )

    def test_boundary_contract_blocks_explicitly_unplanned_details(self) -> None:
        contract = ChapterBoundaryContract(
            forbidden_character_markers=["unlisted colleague"],
            forbidden_object_markers=["unapproved tool"],
            forbidden_terms=["record removed"],
            forbidden_regex_patterns=[r"(?:yesterday|tomorrow|next morning)"],
        )
        safe = "The archive remains in the room. The identity check is still pending."
        self.assertEqual(validate_chapter_boundary(safe, contract), [])
        violations = validate_chapter_boundary(
            "next morning, an unlisted colleague takes the unapproved tool. The record removed notice is visible.",
            contract,
        )
        self.assertIn("unauthorized_character:unlisted colleague", violations)
        self.assertIn("unauthorized_object:unapproved tool", violations)
        self.assertIn("forbidden_term:record removed", violations)
        self.assertTrue(any(item.startswith("forbidden_regex:") for item in violations))


if __name__ == "__main__":
    unittest.main()
