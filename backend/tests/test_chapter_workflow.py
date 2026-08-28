from __future__ import annotations

import json
import unittest

from types import SimpleNamespace
from unittest.mock import AsyncMock

from app.workflows.chapter_workflow import (
    ChapterWorkflow,
)
from app.workflows.grounding import (
    ChapterWorkflowGrounding,
)
from app.workflows.quality import (
    build_revision_diff,
)
from app.workflows.schemas import (
    ChapterWorkflowRequest,
)
from app.scene_engine import SceneContract


def make_result(
    *,
    agent: str,
    content: str,
    success: bool = True,
    prompt_tokens: int = 10,
    completion_tokens: int = 20,
    latency_ms: float = 5.0,
):
    return SimpleNamespace(
        agent=agent,
        success=success,
        content=content,
        provider="test",
        model="test-model",
        finish_reason="stop",
        usage=SimpleNamespace(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=(
                prompt_tokens
                + completion_tokens
            ),
        ),
        latency_ms=latency_ms,
        metadata={
            "test": True
        },
    )


def issue_payload(
    *,
    severity: str = "major",
    issue_id: str = "",
    category: str = "continuity",
    issue: str = "A conflict exists.",
    evidence: str = "Known memory.",
    impact: str = "Breaks continuity.",
    recommendation: str = (
        "Revise the conflict."
    ),
) -> dict:

    return {
        "issue_id": issue_id,
        "severity": severity,
        "category": category,
        "issue": issue,
        "evidence": evidence,
        "impact": impact,
        "recommendation": recommendation,
    }


def score_payload(
    score: float,
) -> dict:

    return {
        "continuity": score,
        "character_consistency": score,
        "world_consistency": score,
        "plot_logic": score,
        "prose_quality": score,
        "pacing": score,
        "overall": score,
    }


def review_json(
    *,
    approved: bool,
    issues: list[dict] | None = None,
    score: float | None = None,
    include_scores: bool = True,
) -> str:

    if issues is None:
        issues = []

    if score is None:
        score = (
            90.0
            if approved
            else 60.0
        )

    payload = {
        "approved": approved,
        "summary": (
            "Approved."
            if approved
            else "Revision required."
        ),
        "issues": issues,
    }

    if include_scores:
        payload["scores"] = (
            score_payload(
                score
            )
        )

    return json.dumps(
        payload
    )


class ChapterWorkflowTests(
    unittest.IsolatedAsyncioTestCase
):

    def _request(
        self,
        **updates,
    ) -> ChapterWorkflowRequest:

        payload = {
            "user_id": "user001",
            "novel_id": "novel001",
            "instruction": (
                "Write a complete chapter."
            ),
        }

        payload.update(
            updates
        )

        return ChapterWorkflowRequest(
            **payload
        )

    @staticmethod
    def _grounded_workflow(
        manager,
        *,
        target_word_count: int,
        accepted: tuple[tuple[int, str], ...] = (),
        scene_beats: tuple[str, ...] = (),
        segment_messages: tuple[str, ...] = (),
        segment_contracts: tuple[dict, ...] = (),
    ) -> ChapterWorkflow:
        grounding = ChapterWorkflowGrounding(
            message="[PLAN]",
            metadata={
                "chapter_number": 2,
                "active_entity_ids": [],
                "planning_freshness_validated": True,
            },
            target_word_count=target_word_count,
            scene_beats=scene_beats,
            segment_messages=segment_messages,
            segment_contracts=segment_contracts,
            accepted_manuscript_continuity=accepted,
        )
        grounding_service = SimpleNamespace(
            has_binding=lambda request: True,
            resolve=lambda request: grounding,
        )
        consistency_service = SimpleNamespace(
            build_constraints=lambda *args, **kwargs: SimpleNamespace(
                constraints=[]
            ),
            render_constraints=lambda *args, **kwargs: "",
            check=lambda *args, **kwargs: SimpleNamespace(conflicts=[]),
        )
        return ChapterWorkflow(
            manager,
            grounding_service=grounding_service,
            consistency_service=consistency_service,
        )

    async def test_approved_review_skips_rewrite(
        self,
    ) -> None:

        manager = SimpleNamespace()
        manager.execute = AsyncMock(
            side_effect=[
                make_result(
                    agent="chapter",
                    content="Draft chapter.",
                ),
                make_result(
                    agent="review",
                    content=review_json(
                        approved=True
                    ),
                ),
            ]
        )

        result = await ChapterWorkflow(
            manager
        ).run(
            self._request()
        )

        self.assertEqual(
            result.status,
            "completed",
        )
        self.assertTrue(
            result.quality_gate_passed
        )
        self.assertEqual(
            result.revision_rounds,
            0,
        )
        self.assertEqual(
            len(result.review_history),
            1,
        )
        self.assertEqual(
            result.quality_scores.overall,
            90.0,
        )
        self.assertEqual(
            len(result.workflow_steps),
            2,
        )

    async def test_hybrid_committee_runs_independent_specialists(self) -> None:
        critics = [
            "continuity",
            "character",
            "plot",
            "emotion",
            "pacing",
            "prose",
            "originality",
        ]
        manager = SimpleNamespace()
        manager.execute = AsyncMock(
            side_effect=[
                make_result(agent="chapter", content="Draft chapter."),
                make_result(
                    agent="review",
                    content=review_json(approved=True, score=95.0),
                ),
                *[
                    make_result(
                        agent=f"critic_{critic}",
                        content=json.dumps(
                            {
                                "critic": critic,
                                "score": 93,
                                "summary": "clean",
                                "findings": [],
                            }
                        ),
                    )
                    for critic in critics
                ],
            ]
        )

        result = await ChapterWorkflow(manager).run(
            self._request(
                critic_mode="hybrid",
                max_revision_rounds=0,
            )
        )

        self.assertEqual(result.status, "completed")
        self.assertTrue(result.quality_gate_passed)
        self.assertEqual(
            [step.agent for step in result.workflow_steps if step.stage == "critic"],
            [f"critic_{critic}" for critic in critics],
        )
        self.assertEqual(result.committee_report["critic_mode"], "hybrid")

    async def test_targeted_rewrite_rechecks_only_affected_specialist(self) -> None:
        critics = [
            "continuity",
            "character",
            "plot",
            "emotion",
            "pacing",
            "prose",
            "originality",
        ]
        first_review = review_json(approved=True, score=90.0)
        manager = SimpleNamespace()
        manager.execute = AsyncMock(
            side_effect=[
                make_result(agent="chapter", content="Draft chapter."),
                make_result(agent="review", content=first_review),
                *[
                    make_result(
                        agent=f"critic_{critic}",
                        content=json.dumps(
                            {
                                "critic": critic,
                                "score": 88,
                                "summary": "targeted",
                                "findings": (
                                    [
                                        {
                                            "code": "flat_reaction",
                                            "severity": "major",
                                            "category": "emotion",
                                            "issue": "情绪转折缺少可观察反应。",
                                            "evidence": "她只是感到难过。",
                                            "recommendation": "补充具体反应。",
                                            "confidence": 0.9,
                                            "scene_id": "scene-1",
                                            "rewrite_scope": "scene",
                                        }
                                    ]
                                    if critic == "emotion"
                                    else []
                                ),
                            }
                        ),
                    )
                    for critic in critics
                ],
                make_result(agent="rewrite", content="Rewritten chapter."),
                make_result(
                    agent="review",
                    content=review_json(approved=True, score=90.0),
                ),
                make_result(
                    agent="critic_emotion",
                    content=json.dumps(
                        {
                            "critic": "emotion",
                            "score": 92,
                            "summary": "fixed",
                            "findings": [],
                        }
                    ),
                ),
            ]
        )

        result = await ChapterWorkflow(manager).run(
            self._request(
                critic_mode="hybrid",
                max_revision_rounds=1,
            )
        )

        self.assertEqual(result.status, "completed")
        self.assertTrue(result.quality_gate_passed)
        critic_steps = [
            step for step in result.workflow_steps if step.stage == "critic"
        ]
        self.assertEqual(
            [step.agent for step in critic_steps],
            [f"critic_{critic}" for critic in critics] + ["critic_emotion"],
        )
        self.assertEqual(
            result.committee_history[-1]["evaluated_critic_names"],
            ["emotion"],
        )
        self.assertIn(
            "continuity",
            result.committee_history[-1]["protected_quality_dimensions"],
        )

    async def test_hybrid_critic_budget_shortage_fails_closed_before_model_calls(self) -> None:
        manager = SimpleNamespace()
        manager.execute = AsyncMock(
            side_effect=[
                make_result(agent="chapter", content="Draft chapter."),
                make_result(
                    agent="review",
                    content=review_json(approved=True, score=95.0),
                ),
            ]
        )

        result = await ChapterWorkflow(manager).run(
            self._request(
                critic_mode="hybrid",
                critic_budget_tokens=1,
                max_revision_rounds=0,
            )
        )

        self.assertEqual(result.status, "review_required")
        self.assertFalse(result.quality_gate_passed)
        self.assertEqual(manager.execute.await_count, 2)
        self.assertTrue(
            any(
                item.startswith("plot:critic_budget_insufficient")
                for item in result.committee_report["critic_failures"]
            )
        )
        self.assertEqual(result.metadata["critic_budget_tokens"], 1)
        self.assertEqual(result.metadata["critic_usage"]["total_tokens"], 0)

    async def test_grounded_short_chapter_cannot_pass_high_scores(
        self,
    ) -> None:
        manager = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    make_result(agent="chapter", content="短正文。"),
                    make_result(
                        agent="review",
                        content=review_json(approved=True, score=95),
                    ),
                ]
            )
        )

        result = await self._grounded_workflow(
            manager,
            target_word_count=3000,
        ).run(
            self._request(
                chapter_plan_id="chapter-plan-2",
                chapter_plan_revision=1,
                auto_rewrite=False,
                chapter_max_tokens=1600,
                rewrite_max_tokens=1600,
            )
        )

        self.assertEqual(result.status, "completed")
        self.assertFalse(result.quality_gate_passed)
        self.assertIn(
            "content_length_below_target:4:3000",
            result.quality_gate_reasons,
        )
        self.assertEqual(result.metadata["target_word_count"], 3000)
        self.assertEqual(result.metadata["content_non_whitespace_chars"], 4)
        self.assertEqual(result.metadata["effective_chapter_max_tokens"], 6000)
        self.assertEqual(result.metadata["effective_rewrite_max_tokens"], 6000)
        draft_context = manager.execute.await_args_list[0].kwargs["context"]
        self.assertEqual(draft_context.max_tokens, 6000)
        self.assertIn(
            "target_non_whitespace_characters=3000",
            draft_context.instruction,
        )
        self.assertIn("Cover every scene beat", draft_context.instruction)

    async def test_grounded_short_chapter_rewrites_to_target(
        self,
    ) -> None:
        expanded = "".join(
            f"第{index}个动作推动了场景并产生新的后果。"
            for index in range(180)
        )
        manager = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    make_result(agent="chapter", content="短正文。"),
                    make_result(
                        agent="review",
                        content=review_json(approved=True, score=95),
                    ),
                    make_result(agent="rewrite", content=expanded),
                    make_result(
                        agent="review",
                        content=review_json(approved=True, score=95),
                    ),
                ]
            )
        )

        result = await self._grounded_workflow(
            manager,
            target_word_count=3000,
        ).run(
            self._request(
                chapter_plan_id="chapter-plan-2",
                chapter_plan_revision=1,
                chapter_max_tokens=1600,
                rewrite_max_tokens=1600,
            )
        )

        self.assertEqual(result.status, "completed")
        self.assertTrue(result.quality_gate_passed)
        self.assertEqual(result.final_content, expanded)
        rewrite_context = manager.execute.await_args_list[2].kwargs["context"]
        self.assertEqual(rewrite_context.max_tokens, 6000)
        self.assertIn(
            "target_non_whitespace_characters=3000",
            rewrite_context.instruction,
        )
        self.assertIn(
            "distribute the length across all grounded scene beats",
            rewrite_context.instruction,
        )
        self.assertIn("DRAFT_BEGIN", rewrite_context.instruction)
        self.assertEqual(
            result.workflow_steps[2].metadata["rewrite_mode"],
            "full_revision",
        )

    async def test_long_grounded_chapter_drafts_each_scene_beat_separately(
        self,
    ) -> None:
        segments = [
            "".join(chr(0x3400 + group * 850 + index) for index in range(800))
            for group in range(3)
        ]
        manager = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    *[
                        make_result(agent="chapter", content=segment)
                        for segment in segments
                    ],
                    make_result(
                        agent="review",
                        content=review_json(approved=True, score=95),
                    ),
                ]
            )
        )

        result = await self._grounded_workflow(
            manager,
            target_word_count=2200,
            accepted=((1, "前章结束状态。"),),
            scene_beats=(
                '{"order":1,"summary":"第一节拍"}',
                '{"order":2,"summary":"第二节拍"}',
                '{"order":3,"summary":"第三节拍"}',
            ),
            segment_messages=("[SEGMENT-1]", "[SEGMENT-2]", "[SEGMENT-3]"),
        ).run(
            self._request(
                chapter_plan_id="chapter-plan-2",
                chapter_plan_revision=1,
            )
        )

        self.assertTrue(result.quality_gate_passed)
        self.assertEqual(manager.execute.await_count, 4)
        self.assertEqual(result.final_content, "\n\n".join(segments))
        self.assertTrue(result.metadata["segmented_draft_used"])
        self.assertEqual(result.metadata["segmented_draft_segments"], 3)
        for index, step in enumerate(result.workflow_steps[:3], start=1):
            self.assertEqual(
                step.metadata["draft_mode"],
                "chapter_plan_scene_segments",
            )
            self.assertEqual(step.metadata["segment_index"], index)
        first_context = manager.execute.await_args_list[0].kwargs["context"]
        second_context = manager.execute.await_args_list[1].kwargs["context"]
        self.assertFalse(
            any(
                message.metadata.get("source")
                == "accepted_manuscript_handoff"
                for message in first_context.messages
            )
        )
        self.assertEqual(first_context.messages[0].content, "[SEGMENT-1]")
        self.assertEqual(second_context.messages[0].content, "[SEGMENT-2]")
        self.assertFalse(
            any(
                message.metadata.get("source")
                == "accepted_manuscript_handoff"
                for message in second_context.messages
            )
        )
        self.assertIn("scene beat 2 of 3", second_context.instruction)
        self.assertIn("PREVIOUS_SEGMENT_BEGIN", second_context.instruction)

    async def test_scene_retry_does_not_commit_invalid_candidate(self) -> None:
        source_digest = "a" * 64
        first_contract = SceneContract(
            scene_id="scene-1",
            chapter_plan_id="chapter-plan-2",
            chapter_plan_revision=1,
            chapter_number=2,
            order=1,
            beat_id="beat-1",
            title="核对",
            pov_character_id="char-lan",
            participant_ids=["char-lan"],
            required_terms=["蓝色封条"],
            opening_state="开始",
            exit_state="发现",
            surface_objective="核对封条",
            turning_point="发现封条",
            required_changes=[
                {"change_type": "knowledge", "summary": "发现封条"}
            ],
            target_word_count=500,
            source_digest=source_digest,
        )
        second_contract = first_contract.model_copy(
            update={
                "scene_id": "scene-2",
                "order": 2,
                "beat_id": "beat-2",
                "required_terms": [],
                "opening_state": "发现",
                "exit_state": "离开",
            }
        )
        bad = "这一段没有满足场景要求。"
        good = (
            "岚看见蓝色封条，确认记录被动过。"
            + "".join(f"线索{i}在档案边缘留下不同刻痕。" for i in range(120))
        )
        second = (
            "岚带着证据离开档案室。"
            + "".join(f"门外{i}的风声逼近，新的决定必须立刻完成。" for i in range(120))
        )
        manager = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    make_result(agent="chapter", content=bad),
                    make_result(agent="chapter", content=good),
                    make_result(agent="chapter", content=second),
                    make_result(
                        agent="review",
                        content=review_json(approved=True, score=95),
                    ),
                ]
            )
        )
        workflow = self._grounded_workflow(
            manager,
            target_word_count=2200,
            scene_beats=("beat-1", "beat-2"),
            segment_messages=("[1]", "[2]"),
            segment_contracts=(
                {"scene_contract": first_contract.model_dump(mode="json")},
                {"scene_contract": second_contract.model_dump(mode="json")},
            ),
        )

        result = await workflow.run(
            self._request(
                chapter_plan_id="chapter-plan-2",
                chapter_plan_revision=1,
                scene_retry_attempts=1,
            )
        )

        self.assertTrue(result.quality_gate_passed)
        self.assertNotIn(bad, result.final_content)
        self.assertIn(good, result.final_content)
        self.assertEqual(manager.execute.await_count, 4)
        self.assertFalse(result.workflow_steps[0].metadata["scene_candidate_committed"])
        self.assertTrue(result.workflow_steps[1].metadata["scene_candidate_committed"])
        self.assertEqual(result.workflow_steps[0].metadata["scene_retry_index"], 0)
        self.assertEqual(result.workflow_steps[1].metadata["scene_retry_index"], 1)

    def test_segment_contract_blocks_missing_forbidden_and_future_terms(
        self,
    ) -> None:
        grounding = ChapterWorkflowGrounding(
            message="[PLAN]",
            metadata={"chapter_number": 2},
            scene_beats=("beat-1", "beat-2"),
            segment_contracts=(
                {
                    "required_terms": ["金红命纹"],
                    "forbidden_terms": ["旧开场"],
                },
                {
                    "reserved_terms": ["幽冥谷坐标"],
                },
            ),
        )

        violations = ChapterWorkflow._segment_contract_violations(
            grounding,
            1,
            "旧开场提前写出了幽冥谷坐标。",
        )

        self.assertEqual(
            violations,
            [
                "missing_required_term:金红命纹",
                "forbidden_term:旧开场",
                "future_term_leakage:幽冥谷坐标",
            ],
        )

    def test_continuation_overlap_is_trimmed_before_append(self) -> None:
        overlap = "暮色压低城墙他握紧密钥继续走向尚未开启的北门"
        existing = "不可重复的章节开头。" + overlap
        continuation = (
            "  暮色压低城墙 他握紧密钥继续走向尚未开启的北门\n"
            "守门人终于说出新的通行暗号。"
        )

        trimmed, overlap_characters = (
            ChapterWorkflow._trim_continuation_overlap(
                existing,
                continuation,
            )
        )

        self.assertEqual(
            trimmed,
            "守门人终于说出新的通行暗号。",
        )
        self.assertEqual(
            overlap_characters,
            ChapterWorkflow._content_character_count(overlap),
        )

    def test_continuation_meta_note_is_removed_before_append(self) -> None:
        combined, _, appended, _, _ = (
            ChapterWorkflow._append_continuation_without_repetition(
                "已有正文。",
                (
                    "新的因果动作继续推进。\n\n"
                    "（注：当前段落已达到目标字符数）"
                ),
            )
        )

        self.assertEqual(combined, "已有正文。\n\n新的因果动作继续推进。")
        self.assertEqual(appended, 11)

    def test_intra_chapter_repetition_cleanup_removes_later_copy(
        self,
    ) -> None:
        repeated = "".join(chr(0x5000 + index) for index in range(90))
        content = (
            "不可重复的开场。"
            + repeated
            + "\n\n场景发生新的变化。\n\n"
            + repeated
            + "\n\n不可重复的结尾。"
        )

        cleaned, occurrences, removed_characters = (
            ChapterWorkflow._remove_intra_chapter_repetition(content)
        )

        self.assertEqual(occurrences, 1)
        self.assertEqual(removed_characters, 90)
        self.assertEqual(cleaned.count(repeated), 1)
        self.assertIsNone(
            ChapterWorkflow._intra_chapter_repetition(cleaned)
        )

    async def test_short_continuations_continue_within_one_revision(self) -> None:
        draft = "".join(chr(0x4E00 + index) for index in range(100))
        overlap = draft[-30:]
        first_new = "".join(chr(0x5100 + index) for index in range(60))
        second_new = "".join(chr(0x5200 + index) for index in range(80))
        manager = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    make_result(agent="chapter", content=draft),
                    make_result(
                        agent="review",
                        content=review_json(approved=True, score=95),
                    ),
                    make_result(
                        agent="rewrite",
                        content=overlap + first_new,
                    ),
                    make_result(agent="rewrite", content=second_new),
                    make_result(
                        agent="review",
                        content=review_json(approved=True, score=95),
                    ),
                ]
            )
        )

        result = await self._grounded_workflow(
            manager,
            target_word_count=240,
        ).run(
            self._request(
                chapter_plan_id="chapter-plan-2",
                chapter_plan_revision=1,
                max_revision_rounds=1,
            )
        )

        first_version = draft + "\n\n" + first_new
        final_version = first_version + "\n\n" + second_new
        self.assertEqual(result.status, "completed")
        self.assertTrue(result.quality_gate_passed)
        self.assertEqual(result.revision_rounds, 1)
        self.assertEqual(result.final_content, final_version)
        self.assertEqual(manager.execute.await_count, 5)
        self.assertEqual(result.workflow_steps[2].content, first_version)
        self.assertEqual(result.workflow_steps[3].content, final_version)
        self.assertEqual(result.workflow_steps[2].attempt_index, 1)
        self.assertEqual(result.workflow_steps[3].attempt_index, 2)
        self.assertEqual(
            result.workflow_steps[2].metadata[
                "trimmed_overlap_non_whitespace_characters"
            ],
            30,
        )
        self.assertEqual(
            result.workflow_steps[2].metadata[
                "appended_non_whitespace_characters"
            ],
            60,
        )
        self.assertEqual(
            result.workflow_steps[3].metadata[
                "appended_non_whitespace_characters"
            ],
            80,
        )
        first_context = manager.execute.await_args_list[2].kwargs["context"]
        second_context = manager.execute.await_args_list[3].kwargs["context"]
        self.assertIn(
            "target_additional_non_whitespace_characters=140",
            first_context.instruction,
        )
        self.assertIn(
            "target_additional_non_whitespace_characters=80",
            second_context.instruction,
        )

    async def test_appended_content_cleans_meta_then_runs_gates(self) -> None:
        draft = "".join(chr(0x5300 + index) for index in range(100))
        repeated = "".join(chr(0x5400 + index) for index in range(90))
        fresh_continuation = "".join(
            chr(0x5500 + index) for index in range(60)
        )
        continuation = (
            "**Revised Chapter:**\n"
            + repeated
            + "\n\n"
            + repeated
        )
        manager = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    make_result(agent="chapter", content=draft),
                    make_result(
                        agent="review",
                        content=review_json(approved=True, score=95),
                    ),
                    make_result(agent="rewrite", content=continuation),
                    make_result(
                        agent="rewrite",
                        content=fresh_continuation,
                    ),
                    make_result(
                        agent="review",
                        content=review_json(approved=True, score=95),
                    ),
                ]
            )
        )

        result = await self._grounded_workflow(
            manager,
            target_word_count=250,
        ).run(
            self._request(
                chapter_plan_id="chapter-plan-2",
                chapter_plan_revision=1,
                max_revision_rounds=1,
            )
        )

        self.assertEqual(result.status, "completed")
        self.assertTrue(result.quality_gate_passed)
        self.assertNotIn(
            "content_length_below_target",
            "\n".join(result.quality_gate_reasons),
        )
        self.assertNotIn("meta_output_detected", result.quality_gate_reasons)
        self.assertFalse(
            any(
                reason.startswith("intra_chapter_repetition:")
                for reason in result.quality_gate_reasons
            )
        )
        self.assertEqual(
            result.workflow_steps[3].content,
            result.final_content,
        )
        self.assertEqual(
            result.workflow_steps[2].metadata[
                "post_append_repetition_cleanup_occurrences"
            ],
            1,
        )

    async def test_repetition_cleanup_then_continuation_can_pass(
        self,
    ) -> None:
        draft = "".join(chr(0x5600 + index) for index in range(100))
        repeated = "".join(chr(0x5700 + index) for index in range(90))
        fresh_continuation = "".join(
            chr(0x5800 + index) for index in range(80)
        )
        manager = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    make_result(agent="chapter", content=draft),
                    make_result(
                        agent="review",
                        content=review_json(approved=True, score=95),
                    ),
                    make_result(
                        agent="rewrite",
                        content=repeated + "\n\n" + repeated,
                    ),
                    make_result(
                        agent="rewrite",
                        content=fresh_continuation,
                    ),
                    make_result(
                        agent="review",
                        content=review_json(approved=True, score=95),
                    ),
                ]
            )
        )

        result = await self._grounded_workflow(
            manager,
            target_word_count=250,
        ).run(
            self._request(
                chapter_plan_id="chapter-plan-2",
                chapter_plan_revision=1,
                max_revision_rounds=2,
            )
        )

        self.assertEqual(result.status, "completed")
        self.assertTrue(result.quality_gate_passed)
        self.assertEqual(result.revision_rounds, 1)
        self.assertEqual(manager.execute.await_count, 5)
        self.assertIsNone(
            ChapterWorkflow._intra_chapter_repetition(
                result.final_content
            )
        )
        self.assertGreaterEqual(
            ChapterWorkflow._content_character_count(
                result.final_content
            ),
            250,
        )
        self.assertEqual(
            result.workflow_steps[2].metadata[
                "post_append_repetition_cleanup_occurrences"
            ],
            1,
        )
        final_rewrite_step = result.workflow_steps[-2]
        self.assertTrue(
            final_rewrite_step.metadata[
                "deterministic_repetition_cleanup_applied"
            ]
        )

    async def test_cleanup_compensation_can_exceed_four_continuation_calls(
        self,
    ) -> None:
        draft = "".join(chr(0x5C00 + index) for index in range(100))
        repeated_segments = [
            "".join(
                chr(0x5D00 + group * 0x100 + index)
                for index in range(90)
            )
            for group in range(4)
        ]
        fresh_continuation = "".join(
            chr(0x6200 + index) for index in range(90)
        )
        manager = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    make_result(agent="chapter", content=draft),
                    make_result(
                        agent="review",
                        content=review_json(approved=True, score=95),
                    ),
                    *[
                        make_result(
                            agent="rewrite",
                            content=segment + "\n\n" + segment,
                        )
                        for segment in repeated_segments
                    ],
                    make_result(
                        agent="rewrite",
                        content=fresh_continuation,
                    ),
                    make_result(
                        agent="review",
                        content=review_json(approved=True, score=95),
                    ),
                ]
            )
        )

        result = await self._grounded_workflow(
            manager,
            target_word_count=550,
        ).run(
            self._request(
                chapter_plan_id="chapter-plan-2",
                chapter_plan_revision=1,
                max_revision_rounds=1,
            )
        )

        self.assertEqual(result.status, "completed")
        self.assertTrue(result.quality_gate_passed)
        self.assertEqual(manager.execute.await_count, 8)
        self.assertIsNone(
            ChapterWorkflow._intra_chapter_repetition(
                result.final_content
            )
        )
        self.assertGreaterEqual(
            ChapterWorkflow._content_character_count(result.final_content),
            550,
        )
        for continuation_step in result.workflow_steps[2:6]:
            self.assertEqual(
                continuation_step.metadata[
                    "post_append_repetition_cleanup_occurrences"
                ],
                1,
            )
            self.assertEqual(
                continuation_step.metadata[
                    "net_appended_non_whitespace_characters"
                ],
                90,
            )
        compensation_step = result.workflow_steps[6]
        self.assertEqual(compensation_step.metadata["continuation_call"], 5)
        self.assertEqual(
            compensation_step.metadata["maximum_continuation_calls"],
            6,
        )

    async def test_rejected_duplicate_continuation_changes_next_prompt(
        self,
    ) -> None:
        draft = "".join(chr(0x6300 + index) for index in range(600))
        rejected_duplicate = draft[:90]
        fresh_continuation = "".join(
            chr(0x6600 + index) for index in range(150)
        )
        manager = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    make_result(agent="chapter", content=draft),
                    make_result(
                        agent="review",
                        content=review_json(approved=True, score=95),
                    ),
                    make_result(
                        agent="rewrite",
                        content=rejected_duplicate,
                    ),
                    make_result(
                        agent="rewrite",
                        content=fresh_continuation,
                    ),
                    make_result(
                        agent="review",
                        content=review_json(approved=True, score=95),
                    ),
                ]
            )
        )

        result = await self._grounded_workflow(
            manager,
            target_word_count=750,
        ).run(
            self._request(
                chapter_plan_id="chapter-plan-2",
                chapter_plan_revision=1,
                max_revision_rounds=1,
            )
        )

        self.assertEqual(result.status, "completed")
        self.assertTrue(result.quality_gate_passed)
        self.assertEqual(manager.execute.await_count, 5)
        first_context = manager.execute.await_args_list[2].kwargs["context"]
        retry_context = manager.execute.await_args_list[3].kwargs["context"]
        self.assertNotIn(
            "DUPLICATE_RETRY_CONTRACT",
            first_context.instruction,
        )
        self.assertIn(
            "DUPLICATE_RETRY_CONTRACT",
            retry_context.instruction,
        )
        self.assertIn(
            "previous_duplicate_attempts=1",
            retry_context.instruction,
        )
        self.assertNotIn(rejected_duplicate, retry_context.instruction)
        self.assertIn(
            "required_progression_strategy=advance a consequential dialogue",
            retry_context.instruction,
        )
        self.assertEqual(first_context.temperature, 0.5)
        self.assertEqual(retry_context.temperature, 0.65)

    async def test_stagnated_short_full_rewrite_uses_continuation_recovery(
        self,
    ) -> None:
        draft = "".join(chr(0x5900 + index) for index in range(100))
        revised = "".join(chr(0x5A00 + index) for index in range(150))
        continuation = "".join(
            chr(0x5B00 + index) for index in range(120)
        )
        issue = issue_payload(
            issue_id="ISSUE-001",
            category="world_rule",
            issue="The consequence of overusing the sigil is unclear.",
            recommendation=(
                "Show the character suffering the established consequence."
            ),
        )
        manager = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    make_result(agent="chapter", content=draft),
                    make_result(
                        agent="review",
                        content=review_json(
                            approved=True,
                            issues=[issue],
                            score=95,
                        ),
                    ),
                    make_result(agent="rewrite", content=revised),
                    make_result(
                        agent="review",
                        content=review_json(
                            approved=True,
                            issues=[issue],
                            score=95,
                        ),
                    ),
                    make_result(agent="rewrite", content=revised),
                    make_result(agent="rewrite", content=continuation),
                    make_result(
                        agent="review",
                        content=review_json(approved=True, score=95),
                    ),
                ]
            )
        )

        result = await self._grounded_workflow(
            manager,
            target_word_count=250,
        ).run(
            self._request(
                chapter_plan_id="chapter-plan-2",
                chapter_plan_revision=1,
                max_revision_rounds=2,
            )
        )

        self.assertEqual(result.status, "completed")
        self.assertTrue(result.quality_gate_passed)
        self.assertEqual(result.revision_rounds, 2)
        self.assertEqual(manager.execute.await_count, 7)
        recovery_step = result.workflow_steps[-2]
        self.assertEqual(
            recovery_step.metadata["rewrite_mode"],
            "stagnation_recovery_continuation",
        )
        self.assertIn(
            "REQUIRED_REPAIRS_BEGIN",
            manager.execute.await_args_list[5]
            .kwargs["context"]
            .instruction,
        )
        self.assertIn(
            "ISSUE-001",
            manager.execute.await_args_list[5]
            .kwargs["context"]
            .instruction,
        )

    async def test_intra_chapter_repetition_and_meta_output_block_high_scores(
        self,
    ) -> None:
        repeated = (
            "他推开石门，看见火光沿墙逐盏亮起，随即决定独自穿过长廊。"
            "身后的同伴叫住他，他却只留下约定的暗号，继续走向钟楼。"
            "钟声落下之前，他必须找到藏在顶层的名单并决定是否公开真相。"
        )
        content = "**Revised Chapter:**\n\n" + repeated + "\n\n" + repeated
        manager = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    make_result(agent="chapter", content=content),
                    make_result(
                        agent="review",
                        content=review_json(approved=True, score=95),
                    ),
                ]
            )
        )

        result = await self._grounded_workflow(
            manager,
            target_word_count=0,
        ).run(
            self._request(
                chapter_plan_id="chapter-plan-2",
                chapter_plan_revision=1,
                auto_rewrite=False,
            )
        )

        self.assertFalse(result.quality_gate_passed)
        self.assertTrue(
            any(
                reason.startswith("intra_chapter_repetition:")
                for reason in result.quality_gate_reasons
            )
        )
        self.assertNotIn("meta_output_detected", result.quality_gate_reasons)
        self.assertGreaterEqual(
            result.metadata["intra_chapter_repetition"]["character_count"],
            80,
        )
        self.assertIsNone(result.metadata["meta_output_prefix"])
        self.assertNotIn("Revised Chapter", result.final_content)

    async def test_previous_accepted_ending_has_reserved_handoff_context(
        self,
    ) -> None:
        accepted = (
            "PREVIOUS-OPENING-MARKER"
            + "中段状态持续推进。" * 220
            + "PREVIOUS-ENDING-MARKER"
        )
        manager = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    make_result(
                        agent="chapter",
                        content="新章从上一章的最终选择之后继续推进。",
                    ),
                    make_result(
                        agent="review",
                        content=review_json(approved=True, score=95),
                    ),
                ]
            )
        )

        result = await self._grounded_workflow(
            manager,
            target_word_count=0,
            accepted=((1, accepted),),
        ).run(
            self._request(
                chapter_plan_id="chapter-plan-2",
                chapter_plan_revision=1,
                auto_rewrite=False,
            )
        )

        self.assertTrue(result.quality_gate_passed)
        for index, call in enumerate(manager.execute.await_args_list):
            context = call.kwargs["context"]
            handoff = next(
                message
                for message in context.messages
                if message.metadata.get("source")
                == "accepted_manuscript_handoff"
            )
            self.assertIn("PREVIOUS-ENDING-MARKER", handoff.content)
            self.assertNotIn("PREVIOUS-OPENING-MARKER", handoff.content)
            self.assertEqual(
                context.metadata["previous_chapter_handoff_chapter_number"],
                1,
            )
            self.assertLessEqual(
                context.metadata["previous_chapter_handoff_chars"],
                (
                    ChapterWorkflow._generation_previous_chapter_handoff_chars
                    if index == 0
                    else ChapterWorkflow._previous_chapter_handoff_chars
                ),
            )
            self.assertIn("reference-only", handoff.content)
        review_context = manager.execute.await_args_list[1].kwargs["context"]
        self.assertIn(
            "OPENING_CONTINUITY_CONTRACT",
            review_context.instruction,
        )
        self.assertIn(
            "CANDIDATE_FACT_ENTITY_ID_CONTRACT",
            review_context.instruction,
        )
        self.assertIn(
            "CHAPTER_PLAN_REVIEW_AUTHORITY",
            review_context.instruction,
        )
        self.assertIn(
            "CHAPTER_PLAN_BOUNDARY_AND_PADDING_CONTRACT",
            review_context.instruction,
        )

    async def test_paraphrased_previous_opening_blocks_high_scores(
        self,
    ) -> None:
        accepted = (
            "青铜鼎蒸腾的雾气突然凝滞，我听见自己骨骼深处传来细碎的裂帛声。"
            "指尖抚过腰间玉佩，那枚刻着混沌纹路的玉坠正在发烫。"
            "三日前在幽冥谷深处截断命运线时，命纹术已经抽空灵脉。"
            "\n\n上一章随后发生了许多不同事件，并以一个尚未解决的选择结束。"
        )
        current = (
            "青铜鼎的雾气在子时凝滞成冰晶，我听见骨骼深处传来细碎的裂帛声。"
            "指尖抚过腰间玉佩，那枚被封印的命纹符文正在渗出暗红血珠。"
            "三日前在幽冥谷截断命运线时，本该消失的碎片正在经脉中游走。"
            "\n\n本章随后展开新的事件。"
        )
        manager = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    make_result(agent="chapter", content=current),
                    make_result(
                        agent="review",
                        content=review_json(approved=True, score=95),
                    ),
                ]
            )
        )

        result = await self._grounded_workflow(
            manager,
            target_word_count=0,
            accepted=((1, accepted),),
        ).run(
            self._request(
                chapter_plan_id="chapter-plan-2",
                chapter_plan_revision=1,
                auto_rewrite=False,
            )
        )

        self.assertFalse(result.quality_gate_passed)
        self.assertTrue(
            any(
                reason.startswith(
                    "cross_chapter_opening_repetition:1:"
                )
                for reason in result.quality_gate_reasons
            )
        )
        self.assertGreaterEqual(
            result.metadata["cross_chapter_opening_repetition"]["similarity"],
            ChapterWorkflow._cross_chapter_opening_repeat_min_similarity,
        )

    async def test_chinese_meta_note_does_not_hide_opening_repetition(
        self,
    ) -> None:
        accepted = (
            "青铜鼎蒸腾的雾气突然凝滞，我听见自己骨骼深处传来细碎的裂帛声。"
            "指尖抚过腰间玉佩，那枚刻着混沌纹路的玉坠正在发烫。"
            "三日前在幽冥谷深处截断命运线时，命纹术已经抽空灵脉。"
        )
        current = (
            "（注：以下内容严格遵循规划，采用第一人称视角）\n\n"
            "青铜鼎的雾气突然凝滞成冰，我听见骨骼深处传来细碎的裂帛声。"
            "指尖抚过腰间玉佩，那枚被封印的命纹符文正在渗出暗红血珠。"
            "三日前在幽冥谷截断命运线时，碎片正在经脉中游走。"
        )
        manager = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    make_result(agent="chapter", content=current),
                    make_result(
                        agent="review",
                        content=review_json(approved=True, score=95),
                    ),
                ]
            )
        )

        result = await self._grounded_workflow(
            manager,
            target_word_count=0,
            accepted=((1, accepted),),
        ).run(
            self._request(
                chapter_plan_id="chapter-plan-2",
                chapter_plan_revision=1,
                auto_rewrite=False,
            )
        )

        self.assertNotIn("meta_output_detected", result.quality_gate_reasons)
        self.assertNotIn("（注：", result.final_content)
        self.assertTrue(
            any(
                reason.startswith("cross_chapter_opening_repetition:1:")
                for reason in result.quality_gate_reasons
            )
        )

    async def test_single_copied_opening_sentence_with_paraphrase_is_blocked(
        self,
    ) -> None:
        accepted = (
            "青铜鼎蒸腾的雾气突然凝滞，我听见自己骨骼深处传来细碎的裂帛声。"
            "指尖抚过腰间玉佩，那枚刻着混沌纹路的玉坠正在发烫。"
            "三日前在幽冥谷深处截断游方道人命运线时，命纹刻印术抽空了灵脉。"
            "柳清渊从廊柱阴影中走来，手中握着破碎的命纹符文。"
        )
        current = (
            "青铜鼎的雾气在这一刻凝滞成冰，我听见自己骨骼深处传来细碎的裂帛声。"
            "那声音像古老咒文在血管里苏醒，又像命运线在伤口上撕扯。"
            "柳清渊的符文在掌心燃烧，金红光芒沿着手臂蔓延。"
            "他抬起手，将四周的雾气分割成无数碎片。"
            "\n\n（注：当前段落已经达到目标字符数）"
        )
        manager = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    make_result(agent="chapter", content=current),
                    make_result(
                        agent="review",
                        content=review_json(approved=True, score=98),
                    ),
                ]
            )
        )

        result = await self._grounded_workflow(
            manager,
            target_word_count=0,
            accepted=((1, accepted),),
        ).run(
            self._request(
                chapter_plan_id="chapter-plan-2",
                chapter_plan_revision=1,
                auto_rewrite=False,
            )
        )

        self.assertTrue(
            any(
                reason.startswith("cross_chapter_opening_repetition:1:")
                for reason in result.quality_gate_reasons
            )
        )
        self.assertNotIn("meta_output_detected", result.quality_gate_reasons)
        self.assertNotIn("（注：", result.final_content)

    async def test_draft_title_is_removed_before_review_and_delivery(
        self,
    ) -> None:
        prose = "命纹撞进胸口，他随即推门走进隔壁密室。"
        manager = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    make_result(
                        agent="chapter",
                        content="【裂隙回响】\n\n" + prose,
                    ),
                    make_result(
                        agent="review",
                        content=review_json(approved=True, score=95),
                    ),
                ]
            )
        )

        result = await self._grounded_workflow(
            manager,
            target_word_count=0,
        ).run(
            self._request(
                chapter_plan_id="chapter-plan-2",
                chapter_plan_revision=1,
                auto_rewrite=False,
            )
        )

        self.assertEqual(result.final_content, prose)
        review_instruction = manager.execute.await_args_list[1].kwargs[
            "context"
        ].instruction
        self.assertNotIn("裂隙回响", review_instruction)

    def test_generic_leading_generation_note_is_removed(self) -> None:
        content = (
            "（以下为符合所有规则的完整章节修订，已通过质量阈值验证）\n\n"
            "命纹撞入胸口，新的行动随即发生。"
        )

        self.assertEqual(
            ChapterWorkflow._remove_meta_output_blocks(content),
            "命纹撞入胸口，新的行动随即发生。",
        )
        self.assertEqual(
            ChapterWorkflow._remove_meta_output_blocks(
                "裂隙回响\n\n命纹撞入胸口，新的行动随即发生。"
            ),
            "命纹撞入胸口，新的行动随即发生。",
        )

    async def test_cross_chapter_repetition_blocks_high_scores(
        self,
    ) -> None:
        repeated = "这是一段不应在相邻章节中逐字复制的连续正文" * 4
        manager = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    make_result(
                        agent="chapter",
                        content="新章节开头。" + repeated + "新章节结尾。",
                    ),
                    make_result(
                        agent="review",
                        content=review_json(approved=True, score=95),
                    ),
                ]
            )
        )

        result = await self._grounded_workflow(
            manager,
            target_word_count=0,
            accepted=((1, "前章开头。" + repeated + "前章结尾。"),),
        ).run(
            self._request(
                chapter_plan_id="chapter-plan-2",
                chapter_plan_revision=1,
                auto_rewrite=False,
            )
        )

        self.assertFalse(result.quality_gate_passed)
        self.assertTrue(
            any(
                reason.startswith("cross_chapter_repetition:1:")
                for reason in result.quality_gate_reasons
            )
        )
        self.assertEqual(
            result.metadata["cross_chapter_repetition"]["chapter_number"],
            1,
        )

    async def test_cross_chapter_repetition_requests_fresh_full_rewrite(
        self,
    ) -> None:
        repeated = "这是一段已经发表且不应复制到下一章的连续正文" * 4
        manager = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    make_result(
                        agent="chapter",
                        content="新章节开头。" + repeated + "旧结尾。",
                    ),
                    make_result(
                        agent="review",
                        content=review_json(approved=True, score=95),
                    ),
                    make_result(
                        agent="rewrite",
                        content="承接最终动作后，人物作出新的选择并进入下一场景。",
                    ),
                    make_result(
                        agent="review",
                        content=review_json(approved=True, score=95),
                    ),
                ]
            )
        )

        result = await self._grounded_workflow(
            manager,
            target_word_count=0,
            accepted=((1, "前章开头。" + repeated + "前章结尾。"),),
        ).run(
            self._request(
                chapter_plan_id="chapter-plan-2",
                chapter_plan_revision=1,
                max_revision_rounds=1,
            )
        )

        rewrite_context = manager.execute.await_args_list[2].kwargs["context"]
        self.assertIn("discard the entire draft", rewrite_context.instruction)
        self.assertIn("complete replacement chapter", rewrite_context.instruction)
        self.assertTrue(result.quality_gate_passed)

    def test_untrusted_candidate_fact_entity_ids_are_sanitized(self) -> None:
        captured = {}

        def check(*args, **kwargs):
            captured["request"] = args[1]
            return SimpleNamespace(conflicts=[])

        workflow = ChapterWorkflow(
            SimpleNamespace(),
            consistency_service=SimpleNamespace(check=check),
        )
        report = ChapterWorkflow._parse_review(
            json.dumps(
                {
                    "approved": True,
                    "summary": "Approved.",
                    "scores": score_payload(95),
                    "issues": [],
                    "candidate_facts": [
                        {
                            "fact_id": "FACT-001",
                            "fact_type": "event",
                            "subject_entity_id": "char-main",
                            "subject_name": "主角",
                            "predicate": "experienced",
                            "object_entity_id": "evt-invented",
                            "object_name": "抽象事件",
                            "value": "发生",
                            "evidence": "主角经历了抽象事件。",
                            "chapter_number": 2,
                            "change_type": "assertion",
                            "confidence": 1.0,
                            "knowledge_scope": "WORLD_TRUTH",
                            "knowledge_holder_entity_id": "char-main",
                        },
                        {
                            "fact_id": "FACT-002",
                            "fact_type": "location",
                            "subject_entity_id": "char-main",
                            "subject_name": "主角",
                            "predicate": "located_at",
                            "object_entity_id": "loc-invented",
                            "object_name": "未注册密室",
                            "value": "present",
                            "evidence": "主角进入未注册密室。",
                            "chapter_number": 2,
                            "change_type": "assertion",
                            "confidence": 1.0,
                            "knowledge_scope": "WORLD_TRUTH",
                            "knowledge_holder_entity_id": "char-main",
                        },
                    ],
                },
                ensure_ascii=False,
            ),
            chapter_number=2,
        )
        grounding = ChapterWorkflowGrounding(
            message="[PLAN]",
            metadata={
                "chapter_number": 2,
                "active_entity_ids": ["char-main"],
                "active_location_ids": [],
            },
        )

        workflow._apply_consistency_review(
            request=self._request(),
            grounding=grounding,
            content="主角经历了抽象事件。主角进入未注册密室。",
            report=report,
            conflict_history=[],
        )

        facts = captured["request"].candidate_facts
        self.assertEqual(len(facts), 1)
        self.assertEqual(facts[0].fact_type, "event")
        self.assertIsNone(facts[0].object_entity_id)
        self.assertIsNone(facts[0].object_name)

    async def test_rewrite_is_re_reviewed(
        self,
    ) -> None:

        manager = SimpleNamespace()
        manager.execute = AsyncMock(
            side_effect=[
                make_result(
                    agent="chapter",
                    content="Draft chapter.",
                ),
                make_result(
                    agent="review",
                    content=review_json(
                        approved=False,
                        issues=[
                            issue_payload()
                        ],
                    ),
                ),
                make_result(
                    agent="rewrite",
                    content="Revised chapter.",
                ),
                make_result(
                    agent="review",
                    content=review_json(
                        approved=True
                    ),
                ),
            ]
        )

        result = await ChapterWorkflow(
            manager
        ).run(
            self._request()
        )

        self.assertEqual(
            result.status,
            "completed",
        )
        self.assertTrue(
            result.quality_gate_passed
        )
        self.assertTrue(
            result.revision_applied
        )
        self.assertEqual(
            result.revision_rounds,
            1,
        )
        self.assertEqual(
            result.final_content,
            "Revised chapter.",
        )
        self.assertEqual(
            [
                step.stage
                for step in result.workflow_steps
            ],
            [
                "draft",
                "review",
                "rewrite",
                "review",
            ],
        )
        self.assertEqual(
            [
                step.round_index
                for step in result.workflow_steps
            ],
            [
                0,
                1,
                1,
                2,
            ],
        )
        self.assertEqual(
            len(result.revision_diffs),
            1,
        )
        self.assertTrue(
            result.revision_diffs[
                0
            ].changed
        )

    async def test_two_revision_rounds_can_pass(
        self,
    ) -> None:

        manager = SimpleNamespace()
        manager.execute = AsyncMock(
            side_effect=[
                make_result(
                    agent="chapter",
                    content="Draft.",
                ),
                make_result(
                    agent="review",
                    content=review_json(
                        approved=False,
                        issues=[
                            issue_payload()
                        ],
                    ),
                ),
                make_result(
                    agent="rewrite",
                    content="Revision one.",
                ),
                make_result(
                    agent="review",
                    content=review_json(
                        approved=False,
                        issues=[
                            issue_payload(
                                issue_id=(
                                    "ISSUE-001"
                                )
                            )
                        ],
                    ),
                ),
                make_result(
                    agent="rewrite",
                    content="Revision two.",
                ),
                make_result(
                    agent="review",
                    content=review_json(
                        approved=True
                    ),
                ),
            ]
        )

        result = await ChapterWorkflow(
            manager
        ).run(
            self._request(
                max_revision_rounds=2
            )
        )

        self.assertEqual(
            result.status,
            "completed",
        )
        self.assertTrue(
            result.quality_gate_passed
        )
        self.assertEqual(
            result.revision_rounds,
            2,
        )
        self.assertEqual(
            len(result.review_history),
            3,
        )
        self.assertEqual(
            len(result.workflow_steps),
            6,
        )
        self.assertEqual(
            result.usage.total_tokens,
            180,
        )
        self.assertEqual(
            len(result.revision_diffs),
            2,
        )

    async def test_max_revision_limit_stops_loop(
        self,
    ) -> None:

        manager = SimpleNamespace()
        manager.execute = AsyncMock(
            side_effect=[
                make_result(
                    agent="chapter",
                    content="Draft.",
                ),
                make_result(
                    agent="review",
                    content=review_json(
                        approved=False,
                        issues=[
                            issue_payload()
                        ],
                    ),
                ),
                make_result(
                    agent="rewrite",
                    content="Revision one.",
                ),
                make_result(
                    agent="review",
                    content=review_json(
                        approved=False,
                        issues=[
                            issue_payload(
                                issue_id=(
                                    "ISSUE-001"
                                )
                            )
                        ],
                    ),
                ),
            ]
        )

        result = await ChapterWorkflow(
            manager
        ).run(
            self._request(
                max_revision_rounds=1
            )
        )

        self.assertEqual(
            result.status,
            "max_revisions_reached",
        )
        self.assertFalse(
            result.quality_gate_passed
        )
        self.assertEqual(
            result.revision_rounds,
            1,
        )
        self.assertEqual(
            result.final_content,
            "Revision one.",
        )
        self.assertEqual(
            manager.execute.await_count,
            4,
        )

    async def test_auto_rewrite_can_be_disabled(
        self,
    ) -> None:

        manager = SimpleNamespace()
        manager.execute = AsyncMock(
            side_effect=[
                make_result(
                    agent="chapter",
                    content="Draft.",
                ),
                make_result(
                    agent="review",
                    content=review_json(
                        approved=False,
                        issues=[
                            issue_payload()
                        ],
                    ),
                ),
            ]
        )

        result = await ChapterWorkflow(
            manager
        ).run(
            self._request(
                auto_rewrite=False
            )
        )

        self.assertEqual(
            result.status,
            "completed",
        )
        self.assertFalse(
            result.quality_gate_passed
        )
        self.assertEqual(
            result.metadata[
                "termination_reason"
            ],
            "auto_rewrite_disabled",
        )
        self.assertEqual(
            manager.execute.await_count,
            2,
        )

    async def test_zero_revision_limit_is_safe(
        self,
    ) -> None:

        manager = SimpleNamespace()
        manager.execute = AsyncMock(
            side_effect=[
                make_result(
                    agent="chapter",
                    content="Draft.",
                ),
                make_result(
                    agent="review",
                    content=review_json(
                        approved=False,
                        issues=[
                            issue_payload()
                        ],
                    ),
                ),
            ]
        )

        result = await ChapterWorkflow(
            manager
        ).run(
            self._request(
                max_revision_rounds=0
            )
        )

        self.assertEqual(
            result.status,
            "max_revisions_reached",
        )
        self.assertEqual(
            result.revision_rounds,
            0,
        )
        self.assertEqual(
            manager.execute.await_count,
            2,
        )

    async def test_empty_review_retries_without_reasoning(
        self,
    ) -> None:

        manager = SimpleNamespace()
        manager.execute = AsyncMock(
            side_effect=[
                make_result(
                    agent="chapter",
                    content="Draft.",
                ),
                make_result(
                    agent="review",
                    content="",
                ),
                make_result(
                    agent="review",
                    content=review_json(
                        approved=True
                    ),
                ),
            ]
        )

        result = await ChapterWorkflow(
            manager
        ).run(
            self._request(
                review_retry_attempts=1,
                review_reasoning_effort=(
                    "medium"
                ),
                review_retry_reasoning_effort=(
                    "none"
                ),
                review_max_tokens=900,
            )
        )

        self.assertEqual(
            result.status,
            "completed",
        )
        self.assertTrue(
            result.quality_gate_passed
        )
        self.assertEqual(
            manager.execute.await_count,
            3,
        )
        self.assertEqual(
            [
                step.stage
                for step in result.workflow_steps
            ],
            [
                "draft",
                "review",
                "review",
            ],
        )
        self.assertEqual(
            [
                step.attempt_index
                for step in result.workflow_steps
            ],
            [
                1,
                1,
                2,
            ],
        )

        retry_context = (
            manager.execute
            .await_args_list[2]
            .kwargs["context"]
        )

        self.assertEqual(
            retry_context.reasoning_effort,
            "none",
        )
        self.assertGreaterEqual(
            retry_context.max_tokens,
            2400,
        )

    async def test_review_retry_limit_stops_safely(
        self,
    ) -> None:

        manager = SimpleNamespace()
        manager.execute = AsyncMock(
            side_effect=[
                make_result(
                    agent="chapter",
                    content="Draft.",
                ),
                make_result(
                    agent="review",
                    content="",
                ),
                make_result(
                    agent="review",
                    content="",
                ),
            ]
        )

        result = await ChapterWorkflow(
            manager
        ).run(
            self._request(
                review_retry_attempts=1
            )
        )

        self.assertEqual(
            result.status,
            "review_failed",
        )
        self.assertEqual(
            result.metadata[
                "termination_reason"
            ],
            "review_retries_exhausted",
        )
        self.assertEqual(
            len(result.workflow_steps),
            3,
        )
        self.assertEqual(
            result.final_content,
            "Draft.",
        )

    async def test_truncated_review_retries_without_reasoning(
        self,
    ) -> None:

        truncated_review = make_result(
            agent="review",
            content='{"approved": true',
        )
        truncated_review.finish_reason = "length"

        manager = SimpleNamespace()
        manager.execute = AsyncMock(
            side_effect=[
                make_result(
                    agent="chapter",
                    content="Draft.",
                ),
                truncated_review,
                make_result(
                    agent="review",
                    content=review_json(
                        approved=True
                    ),
                ),
            ]
        )

        result = await ChapterWorkflow(
            manager
        ).run(
            self._request(
                review_retry_attempts=1,
                review_reasoning_effort=(
                    "medium"
                ),
                review_retry_reasoning_effort=(
                    "none"
                ),
                review_max_tokens=900,
            )
        )

        self.assertEqual(
            result.status,
            "completed",
        )
        self.assertTrue(
            result.quality_gate_passed
        )
        self.assertEqual(
            manager.execute.await_count,
            3,
        )
        self.assertTrue(
            result.workflow_steps[1]
            .metadata[
                "review_output_truncated"
            ]
        )
        self.assertFalse(
            result.workflow_steps[2]
            .metadata[
                "review_output_truncated"
            ]
        )

        retry_context = (
            manager.execute
            .await_args_list[2]
            .kwargs["context"]
        )
        self.assertEqual(
            retry_context.reasoning_effort,
            "none",
        )
        self.assertGreaterEqual(
            retry_context.max_tokens,
            2400,
        )

    async def test_invalid_review_fact_retries_with_validation_error(
        self,
    ) -> None:

        invalid_payload = json.loads(
            review_json(approved=True)
        )
        invalid_payload["candidate_facts"] = [
            {
                "fact_id": "FACT-001",
                "fact_type": "life_state",
                "subject_name": "萧景琰",
                "value": "突破命运枷锁",
                "evidence": "萧景琰突破命运枷锁。",
            }
        ]

        manager = SimpleNamespace()
        manager.execute = AsyncMock(
            side_effect=[
                make_result(
                    agent="chapter",
                    content="Draft.",
                ),
                make_result(
                    agent="review",
                    content=json.dumps(
                        invalid_payload
                    ),
                ),
                make_result(
                    agent="review",
                    content=review_json(
                        approved=True
                    ),
                ),
            ]
        )

        result = await ChapterWorkflow(
            manager
        ).run(
            self._request(
                review_retry_attempts=1,
                review_max_tokens=1200,
            )
        )

        self.assertEqual(
            result.status,
            "completed",
        )
        self.assertTrue(
            result.quality_gate_passed
        )
        self.assertEqual(
            manager.execute.await_count,
            3,
        )
        self.assertIn(
            "life_state value must be alive or dead",
            result.workflow_steps[1].metadata[
                "review_parse_error"
            ],
        )

        retry_context = (
            manager.execute
            .await_args_list[2]
            .kwargs["context"]
        )
        self.assertIn(
            "PREVIOUS_REVIEW_VALIDATION_ERROR",
            retry_context.instruction,
        )
        self.assertIn(
            "life_state value must be alive or dead",
            retry_context.instruction,
        )
        self.assertGreaterEqual(
            retry_context.max_tokens,
            2400,
        )

    async def test_final_review_retry_drops_only_invalid_candidate_facts(
        self,
    ) -> None:
        payload = json.loads(review_json(approved=True))
        payload["candidate_facts"] = [
            {
                "fact_id": "FACT-001",
                "fact_type": "event",
                "subject_name": "萧景琰",
                "value": "发现命纹线索",
                "evidence": "萧景琰发现了命纹线索。",
            },
            {
                "fact_id": "FACT-002",
                "fact_type": "location",
                "subject_name": "萧景琰",
                "value": "幽冥谷",
                "evidence": "萧景琰进入幽冥谷。",
            },
        ]
        invalid_review = json.dumps(payload)
        manager = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    make_result(agent="chapter", content="Draft."),
                    make_result(agent="review", content=invalid_review),
                    make_result(agent="review", content=invalid_review),
                ]
            )
        )

        result = await ChapterWorkflow(manager).run(
            self._request(
                review_retry_attempts=1,
                review_max_tokens=1200,
            )
        )

        self.assertEqual(result.status, "completed")
        self.assertTrue(result.quality_gate_passed)
        self.assertEqual(manager.execute.await_count, 3)
        self.assertEqual(len(result.review_report.candidate_facts), 1)
        self.assertEqual(
            result.review_report.candidate_facts[0].fact_id,
            "FACT-001",
        )
        final_review_step = result.workflow_steps[2]
        self.assertTrue(
            final_review_step.metadata["candidate_fact_salvage_used"]
        )
        self.assertEqual(
            final_review_step.metadata["dropped_candidate_fact_count"],
            1,
        )
        self.assertIn(
            "location fact requires an object entity",
            final_review_step.metadata["dropped_candidate_fact_errors"][0],
        )

    async def test_first_review_parse_failure_is_safe(
        self,
    ) -> None:

        manager = SimpleNamespace()
        manager.execute = AsyncMock(
            side_effect=[
                make_result(
                    agent="chapter",
                    content="Draft.",
                ),
                make_result(
                    agent="review",
                    content="not-json",
                ),
            ]
        )

        result = await ChapterWorkflow(
            manager
        ).run(
            self._request()
        )

        self.assertEqual(
            result.status,
            "review_parse_failed",
        )
        self.assertEqual(
            result.final_content,
            "Draft.",
        )
        self.assertEqual(
            result.revision_rounds,
            0,
        )

    async def test_second_review_parse_failure_keeps_revision(
        self,
    ) -> None:

        manager = SimpleNamespace()
        manager.execute = AsyncMock(
            side_effect=[
                make_result(
                    agent="chapter",
                    content="Draft.",
                ),
                make_result(
                    agent="review",
                    content=review_json(
                        approved=False,
                        issues=[
                            issue_payload()
                        ],
                    ),
                ),
                make_result(
                    agent="rewrite",
                    content="Revised.",
                ),
                make_result(
                    agent="review",
                    content="not-json",
                ),
            ]
        )

        result = await ChapterWorkflow(
            manager
        ).run(
            self._request()
        )

        self.assertEqual(
            result.status,
            "review_parse_failed",
        )
        self.assertEqual(
            result.final_content,
            "Revised.",
        )
        self.assertEqual(
            result.revision_rounds,
            1,
        )
        self.assertEqual(
            len(result.review_history),
            1,
        )
        self.assertEqual(
            len(result.review_raw_history),
            2,
        )

    def test_rewrite_prompt_requires_real_change(
        self,
    ) -> None:

        review = ChapterWorkflow._parse_review(
            review_json(
                approved=False,
                issues=[
                    issue_payload()
                ],
            )
        )

        from app.workflows.quality import (
            QualityTracker,
        )

        tracker = QualityTracker()
        tracker.apply_review(
            review,
            1,
        )

        prompt = (
            ChapterWorkflow
            ._rewrite_instruction(
                "Draft.",
                review,
                tracker.unresolved(),
                1,
                self._request(),
            )
        )

        self.assertIn(
            "Implement at least one concrete textual change",
            prompt,
        )
        self.assertIn(
            "Do not return the source text unchanged",
            prompt,
        )
        self.assertIn("SPECIALIST_REWRITE_SCOPE", prompt)
        self.assertIn("preserve every unaffected scene", prompt)

    async def test_repeated_rewrite_is_stopped(
        self,
    ) -> None:

        manager = SimpleNamespace()
        manager.execute = AsyncMock(
            side_effect=[
                make_result(
                    agent="chapter",
                    content="Same content.",
                ),
                make_result(
                    agent="review",
                    content=review_json(
                        approved=False,
                        issues=[
                            issue_payload()
                        ],
                    ),
                ),
                make_result(
                    agent="rewrite",
                    content="Same content.",
                ),
            ]
        )

        result = await ChapterWorkflow(
            manager
        ).run(
            self._request()
        )

        self.assertEqual(
            result.status,
            "stagnation_detected",
        )
        self.assertFalse(
            result.revision_applied
        )
        self.assertEqual(
            result.metadata[
                "termination_reason"
            ],
            "repeated_content",
        )
        self.assertEqual(
            len(result.revision_diffs),
            1,
        )
        self.assertFalse(
            result.revision_diffs[
                0
            ].changed
        )

    async def test_previous_revision_cycle_is_stopped(
        self,
    ) -> None:

        manager = SimpleNamespace()
        manager.execute = AsyncMock(
            side_effect=[
                make_result(
                    agent="chapter",
                    content="Draft.",
                ),
                make_result(
                    agent="review",
                    content=review_json(
                        approved=False,
                        issues=[
                            issue_payload()
                        ],
                    ),
                ),
                make_result(
                    agent="rewrite",
                    content="Revision.",
                ),
                make_result(
                    agent="review",
                    content=review_json(
                        approved=False,
                        issues=[
                            issue_payload(
                                issue_id=(
                                    "ISSUE-001"
                                )
                            )
                        ],
                    ),
                ),
                make_result(
                    agent="rewrite",
                    content="Draft.",
                ),
            ]
        )

        result = await ChapterWorkflow(
            manager
        ).run(
            self._request(
                max_revision_rounds=3
            )
        )

        self.assertEqual(
            result.status,
            "stagnation_detected",
        )
        self.assertEqual(
            result.final_content,
            "Revision.",
        )
        self.assertEqual(
            result.revision_rounds,
            1,
        )

    async def test_json_inside_code_fence_is_parsed(
        self,
    ) -> None:

        content = (
            "```json\n"
            + review_json(
                approved=True
            )
            + "\n```"
        )

        report = (
            ChapterWorkflow._parse_review(
                content
            )
        )

        self.assertTrue(
            report.approved
        )

    def test_grounded_chapter_overrides_review_fact_coordinate(
        self,
    ) -> None:

        payload = json.loads(
            review_json(approved=True)
        )
        payload["candidate_facts"] = [
            {
                "fact_id": "FACT-001",
                "fact_type": "relationship",
                "subject_name": "岚",
                "predicate": "敌对",
                "object_name": "祁",
                "evidence": "岚和祁是敌人。",
                "chapter_number": "wrong-coordinate",
            }
        ]

        report = ChapterWorkflow._parse_review(
            json.dumps(payload),
            chapter_number=3,
        )

        self.assertEqual(
            report.candidate_facts[0].chapter_number,
            3,
        )

    def test_review_parses_story_state_proposal_and_prompt_advertises_contract(
        self,
    ) -> None:
        payload = json.loads(review_json(approved=True))
        payload["story_state_proposal"] = {
            "character_changes": [
                {
                    "character_entity_id": "char-main",
                    "changes": [
                        {
                            "field": "emotion",
                            "after": "警惕",
                            "perspective": "CHARACTER_BELIEF",
                            "knowledge_holder_entity_id": "char-main",
                            "evidence": {
                                "excerpt": "主角握紧了钥匙。",
                                "reason": "动作体现情绪变化。",
                                "confidence": 0.9,
                            },
                        }
                    ],
                }
            ],
            "relationship_changes": [],
            "foreshadow_changes": [],
            "question_changes": [],
            "thread_changes": [],
        }
        report = ChapterWorkflow._parse_review(
            json.dumps(payload, ensure_ascii=False),
            chapter_number=4,
        )
        self.assertIsNotNone(report.story_state_proposal)
        self.assertEqual(
            report.story_state_proposal.character_changes[0]
            .changes[0]
            .after,
            "警惕",
        )
        instruction = ChapterWorkflow._review_instruction(
            "主角握紧了钥匙。",
            1,
            [],
            self._request(),
            4,
        )
        self.assertIn("STORY_STATE_PROPOSAL_CONTRACT", instruction)
        self.assertIn('"story_state_proposal": null', instruction)

    def test_missing_scores_are_inferred(
        self,
    ) -> None:

        report = ChapterWorkflow._parse_review(
            review_json(
                approved=True,
                include_scores=False,
            )
        )

        self.assertTrue(
            report.scores_inferred
        )
        self.assertEqual(
            report.scores.overall,
            90.0,
        )

    def test_ten_point_scores_are_normalized(
        self,
    ) -> None:

        payload = {
            "approved": True,
            "summary": "Approved.",
            "scores": score_payload(
                8.5
            ),
            "issues": [],
        }

        report = ChapterWorkflow._parse_review(
            json.dumps(
                payload
            )
        )

        self.assertTrue(
            report.scores_normalized
        )
        self.assertEqual(
            report.scores.overall,
            85.0,
        )

    async def test_low_score_triggers_rewrite_without_issues(
        self,
    ) -> None:

        manager = SimpleNamespace()
        manager.execute = AsyncMock(
            side_effect=[
                make_result(
                    agent="chapter",
                    content="Draft.",
                ),
                make_result(
                    agent="review",
                    content=review_json(
                        approved=True,
                        score=65.0,
                    ),
                ),
                make_result(
                    agent="rewrite",
                    content="Improved.",
                ),
                make_result(
                    agent="review",
                    content=review_json(
                        approved=True,
                        score=90.0,
                    ),
                ),
            ]
        )

        result = await ChapterWorkflow(
            manager
        ).run(
            self._request()
        )

        self.assertEqual(
            result.status,
            "completed",
        )
        self.assertTrue(
            result.quality_gate_passed
        )
        self.assertEqual(
            result.revision_rounds,
            1,
        )

    async def test_issue_id_is_assigned_and_resolved(
        self,
    ) -> None:

        manager = SimpleNamespace()
        manager.execute = AsyncMock(
            side_effect=[
                make_result(
                    agent="chapter",
                    content="Draft.",
                ),
                make_result(
                    agent="review",
                    content=review_json(
                        approved=False,
                        issues=[
                            issue_payload()
                        ],
                    ),
                ),
                make_result(
                    agent="rewrite",
                    content="Revised.",
                ),
                make_result(
                    agent="review",
                    content=review_json(
                        approved=True
                    ),
                ),
            ]
        )

        result = await ChapterWorkflow(
            manager
        ).run(
            self._request()
        )

        self.assertEqual(
            result.review_history[
                0
            ].issues[0].issue_id,
            "ISSUE-001",
        )
        self.assertEqual(
            result.issue_tracker[
                0
            ].status,
            "resolved",
        )
        self.assertEqual(
            result.unresolved_issue_ids,
            [],
        )
        self.assertEqual(
            [
                item.transition
                for item
                in result.issue_transitions
            ],
            [
                "new",
                "resolved",
            ],
        )

    async def test_persisting_issue_reuses_id(
        self,
    ) -> None:

        manager = SimpleNamespace()
        manager.execute = AsyncMock(
            side_effect=[
                make_result(
                    agent="chapter",
                    content="Draft.",
                ),
                make_result(
                    agent="review",
                    content=review_json(
                        approved=False,
                        issues=[
                            issue_payload()
                        ],
                    ),
                ),
                make_result(
                    agent="rewrite",
                    content="Revised.",
                ),
                make_result(
                    agent="review",
                    content=review_json(
                        approved=False,
                        issues=[
                            issue_payload(
                                issue_id=(
                                    "ISSUE-001"
                                )
                            )
                        ],
                    ),
                ),
            ]
        )

        result = await ChapterWorkflow(
            manager
        ).run(
            self._request(
                max_revision_rounds=1
            )
        )

        self.assertEqual(
            result.status,
            "max_revisions_reached",
        )
        self.assertEqual(
            result.unresolved_issue_ids,
            [
                "ISSUE-001"
            ],
        )
        self.assertEqual(
            [
                item.transition
                for item
                in result.issue_transitions
            ],
            [
                "new",
                "persisting",
            ],
        )

    async def test_second_rewrite_receives_only_unresolved_issue(
        self,
    ) -> None:

        first_issues = [
            issue_payload(
                category="continuity",
                issue="Conflict A.",
                recommendation="Fix A.",
            ),
            issue_payload(
                category="pacing",
                issue="Conflict B.",
                recommendation="Fix B.",
            ),
        ]

        manager = SimpleNamespace()
        manager.execute = AsyncMock(
            side_effect=[
                make_result(
                    agent="chapter",
                    content="Draft.",
                ),
                make_result(
                    agent="review",
                    content=review_json(
                        approved=False,
                        issues=first_issues,
                    ),
                ),
                make_result(
                    agent="rewrite",
                    content="Revision one.",
                ),
                make_result(
                    agent="review",
                    content=review_json(
                        approved=False,
                        issues=[
                            issue_payload(
                                issue_id=(
                                    "ISSUE-002"
                                ),
                                category="pacing",
                                issue="Conflict B.",
                                recommendation=(
                                    "Fix B."
                                ),
                            )
                        ],
                    ),
                ),
                make_result(
                    agent="rewrite",
                    content="Revision two.",
                ),
                make_result(
                    agent="review",
                    content=review_json(
                        approved=True
                    ),
                ),
            ]
        )

        result = await ChapterWorkflow(
            manager
        ).run(
            self._request(
                max_revision_rounds=2
            )
        )

        self.assertEqual(
            result.status,
            "completed",
        )

        second_rewrite_context = (
            manager.execute
            .await_args_list[4]
            .kwargs["context"]
        )

        self.assertIn(
            "ISSUE-002",
            second_rewrite_context.instruction,
        )
        self.assertNotIn(
            "ISSUE-001",
            second_rewrite_context.instruction,
        )

    def test_revision_diff_summary(
        self,
    ) -> None:

        diff = build_revision_diff(
            before="abc",
            after="abXYZ",
            round_index=1,
        )

        self.assertTrue(
            diff.changed
        )
        self.assertEqual(
            diff.before_length,
            3,
        )
        self.assertEqual(
            diff.after_length,
            5,
        )
        self.assertLess(
            diff.similarity_ratio,
            1.0,
        )

    async def test_dimension_score_reason_is_reported(
        self,
    ) -> None:

        payload = {
            "approved": True,
            "summary": "Pacing is weak.",
            "scores": (
                score_payload(
                    90.0
                )
                | {
                    "pacing": 60.0,
                    "overall": 85.0,
                }
            ),
            "issues": [],
        }

        manager = SimpleNamespace()
        manager.execute = AsyncMock(
            side_effect=[
                make_result(
                    agent="chapter",
                    content="Draft.",
                ),
                make_result(
                    agent="review",
                    content=json.dumps(
                        payload
                    ),
                ),
            ]
        )

        result = await ChapterWorkflow(
            manager
        ).run(
            self._request(
                auto_rewrite=False
            )
        )

        self.assertIn(
            "dimension_score_below_threshold:pacing",
            result.quality_gate_reasons,
        )


class WorkflowOpenApiTests(
    unittest.TestCase
):

    def test_quality_tracking_fields_are_registered(
        self,
    ) -> None:

        from app.main import app

        schema = app.openapi()
        paths = set(
            schema.get(
                "paths",
                {}
            ).keys()
        )
        components = (
            schema
            .get("components", {})
            .get("schemas", {})
        )

        request_schema = components[
            "ChapterWorkflowRequest"
        ]

        result_schema = components[
            "ChapterWorkflowResult"
        ]

        step_schema = components[
            "WorkflowStep"
        ]

        self.assertIn(
            "/api/v1/workflows/chapter",
            paths,
        )

        for name in [
            "minimum_overall_score",
            "minimum_dimension_score",
            "require_all_issues_resolved",
        ]:

            self.assertIn(
                name,
                request_schema[
                    "properties"
                ],
            )

        for name in [
            "quality_scores",
            "quality_score_history",
            "issue_tracker",
            "issue_transitions",
            "unresolved_issue_ids",
            "quality_gate_reasons",
            "revision_diffs",
        ]:

            self.assertIn(
                name,
                result_schema[
                    "properties"
                ],
            )

        self.assertIn(
            "round_index",
            step_schema[
                "properties"
            ],
        )
        self.assertIn(
            "attempt_index",
            step_schema[
                "properties"
            ],
        )

        for schema_name in [
            "ReviewScores",
            "TrackedIssue",
            "IssueTransition",
            "RevisionDiffSummary",
        ]:

            self.assertIn(
                schema_name,
                components,
            )
