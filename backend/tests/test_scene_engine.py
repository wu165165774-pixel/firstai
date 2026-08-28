from __future__ import annotations

import unittest

from app.novels.schemas import ChapterPlan, ChapterPlanSceneBeat
from app.scene_engine import (
    SceneContract,
    SceneContractValidator,
    SceneEngineConflictError,
    ScenePlanner,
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


if __name__ == "__main__":
    unittest.main()
