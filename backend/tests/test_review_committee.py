from __future__ import annotations

import json
import unittest

from app.workflows.committee import ReviewCommittee
from app.workflows.schemas import ReviewReport


def _report(*, approved: bool = True, score: float = 95.0, critical: bool = False) -> ReviewReport:
    issues = []
    if critical:
        issues.append(
            {
                "issue_id": "ISSUE-CRITICAL",
                "severity": "critical",
                "category": "plot",
                "issue": "因果链断裂",
                "evidence": "证据片段",
                "impact": "结局无法成立",
                "recommendation": "补足导致结局的行动",
            }
        )
    return ReviewReport.model_validate(
        {
            "approved": approved,
            "summary": "review",
            "scores": {
                "continuity": score,
                "character_consistency": score,
                "world_consistency": score,
                "plot_logic": score,
                "prose_quality": score,
                "pacing": score,
                "overall": score,
            },
            "issues": issues,
        }
    )


class ReviewCommitteeTests(unittest.TestCase):
    def test_pass_has_a_stable_vector_and_no_findings(self) -> None:
        result = ReviewCommittee.evaluate(_report())
        self.assertEqual(result.decision, "pass")
        self.assertEqual(result.quality_vector.emotion, 95.0)
        self.assertEqual(result.quality_vector.originality, 95.0)
        self.assertEqual(result.findings, [])

    def test_latest_scene_retry_is_the_only_scene_candidate_reviewed(self) -> None:
        result = ReviewCommittee.evaluate(
            _report(),
            scene_validations=[
                {
                    "scene_id": "scene-1",
                    "retry_index": 0,
                    "valid": False,
                    "violation_codes": ["missing_required_term:钥匙"],
                },
                {
                    "scene_id": "scene-1",
                    "retry_index": 1,
                    "valid": True,
                    "violation_codes": [],
                },
            ],
        )
        self.assertEqual(result.decision, "pass")
        self.assertEqual(result.hard_gate_failures, [])
        self.assertEqual(result.reviewed_scene_ids, ["scene-1"])

    def test_invalid_scene_is_a_blocking_targeted_rewrite(self) -> None:
        result = ReviewCommittee.evaluate(
            _report(),
            scene_validations=[
                {
                    "scene_id": "scene-2",
                    "retry_index": 1,
                    "valid": False,
                    "violation_codes": ["future_information_leakage"],
                }
            ],
        )
        self.assertEqual(result.decision, "targeted_rewrite")
        self.assertEqual(
            result.hard_gate_failures,
            ["scene_contract:scene-2:future_information_leakage"],
        )
        self.assertTrue(result.findings[0].blocking)
        self.assertIn("scene:scene-2:future_information_leakage", result.targeted_rewrite_plan)
        self.assertEqual(result.rewrite_scope.scope, "scene")
        self.assertEqual(result.rewrite_scope.affected_scene_ids, ["scene-2"])
        self.assertTrue(result.rewrite_scope.preserve_unaffected_scenes)

    def test_critical_model_issue_requires_human_review(self) -> None:
        result = ReviewCommittee.evaluate(_report(approved=False, critical=True))
        self.assertEqual(result.decision, "review_required")
        self.assertEqual(result.findings[0].critic, "plot")

    def test_invalid_review_evidence_requires_review_instead_of_prose_rewrite(self) -> None:
        reason = "review_evidence_not_in_current_content:0"
        result = ReviewCommittee.evaluate(
            _report(), deterministic_gate_reasons=[reason],
        )
        self.assertEqual(result.decision, "review_required")
        self.assertEqual(result.rewrite_scope.scope, "review")
        self.assertIn(reason, result.hard_gate_failures)
        self.assertTrue(result.findings[0].blocking)
        self.assertIn("禁止据此直接改写正文", result.findings[0].recommendation)

    def test_deterministic_gate_and_score_failure_are_preserved(self) -> None:
        result = ReviewCommittee.evaluate(
            _report(score=65.0),
            deterministic_gate_reasons=["timeline_contradiction"],
            minimum_overall_score=80.0,
            minimum_dimension_score=70.0,
        )
        self.assertEqual(result.decision, "targeted_rewrite")
        self.assertIn("timeline_contradiction", result.hard_gate_failures)
        self.assertTrue(result.targeted_rewrite_plan)
        self.assertEqual(result.rewrite_scope.scope, "chapter")

    def test_length_gate_recommendations_match_the_required_direction(self) -> None:
        for reason in (
            "content_length_below_target:464:480",
            "chapter_boundary:content_length_below_boundary:464:480",
        ):
            with self.subTest(reason=reason):
                result = ReviewCommittee.evaluate(
                    _report(), deterministic_gate_reasons=[reason],
                )
                finding = next(item for item in result.findings if item.evidence == reason)
                self.assertEqual(finding.critic, "pacing")
                self.assertTrue(finding.blocking)
                self.assertIn(reason, result.hard_gate_failures)
                self.assertEqual(result.decision, "targeted_rewrite")
                self.assertIn("补足", finding.recommendation)
                self.assertIn("480", finding.recommendation)
                self.assertIn("收束前", finding.recommendation)
                self.assertNotIn("压缩", finding.recommendation)
        reason = "chapter_boundary:content_length_above_boundary:1784:1500"
        result = ReviewCommittee.evaluate(_report(), deterministic_gate_reasons=[reason])
        finding = next(item for item in result.findings if item.evidence == reason)
        self.assertIn("压缩", finding.recommendation)
        self.assertIn("1500", finding.recommendation)
        self.assertIn(reason, result.hard_gate_failures)
        ordinary = ReviewCommittee.evaluate(
            _report(), deterministic_gate_reasons=["dimension_score_below_threshold:pacing"],
        )
        self.assertEqual(
            ordinary.findings[0].recommendation,
            ReviewCommittee._critic_recommendations["pacing"],
        )

    def test_specialized_critic_panel_maps_gate_evidence_and_lowers_vector(self) -> None:
        result = ReviewCommittee.evaluate(
            _report(score=95.0),
            deterministic_gate_reasons=[
                "timeline_contradiction",
                "intra_chapter_repetition:120",
            ],
        )
        scores = {item.critic: item for item in result.critic_scores}
        self.assertEqual(scores["continuity"].score, 88.0)
        self.assertEqual(scores["prose"].score, 88.0)
        self.assertEqual(result.quality_vector.continuity, 88.0)
        self.assertEqual(result.quality_vector.prose_quality, 88.0)
        self.assertEqual(result.quality_vector.overall, 88.0)
        self.assertTrue(
            any(
                item.critic == "continuity"
                and item.code.startswith("deterministic_gate:")
                for item in result.findings
            )
        )

    def test_critic_panel_is_deterministic_and_keeps_clean_dimensions_at_100(self) -> None:
        first = ReviewCommittee.evaluate(_report(score=91.0))
        second = ReviewCommittee.evaluate(_report(score=91.0))
        self.assertEqual(first.critic_scores, second.critic_scores)
        self.assertEqual(
            [item.score for item in first.critic_scores],
            [100.0] * 7,
        )
        self.assertEqual(first.quality_vector.overall, 91.0)

    def test_scene_state_changes_are_reported_without_authoritative_projection(self) -> None:
        result = ReviewCommittee.evaluate(
            _report(),
            scene_validations=[
                {
                    "scene_id": "scene-3",
                    "retry_index": 0,
                    "valid": True,
                    "violation_codes": [],
                    "state_change_types": ["knowledge"],
                }
            ],
            story_state_proposal_present=False,
        )
        self.assertEqual(result.state_change_scene_count, 1)
        self.assertEqual(result.state_change_projection, "proposal_missing_advisory")
        self.assertEqual(result.decision, "pass")

    def test_hybrid_llm_critic_is_merged_with_audit_provenance(self) -> None:
        result = ReviewCommittee.evaluate(
            _report(),
            critic_mode="hybrid",
            llm_critic_results=[
                {
                    "critic": "emotion",
                    "content": (
                        '{"critic":"emotion","score":61,'
                        '"summary":"emotion is flat","findings":['
                        '{"code":"flat_reaction","severity":"major",'
                        '"category":"emotion","issue":"反应没有落地",'
                        '"evidence":"她只是感到难过",'
                        '"recommendation":"补充可观察反应",'
                        '"confidence":0.9,"scene_id":"s-1",'
                        '"blocking":false,"rewrite_scope":"scene"}]}'
                    ),
                    "provider": "qwen_local",
                    "model": "qwen3:8b",
                    "latency_ms": 12.5,
                    "usage": {
                        "prompt_tokens": 30,
                        "completion_tokens": 20,
                        "total_tokens": 50,
                    },
                    "metadata": {
                        "prompt_provenance": [
                            {
                                "prompt_id": "agent.critic_emotion.request",
                                "revision": 1,
                                "rendered_sha256": "abc",
                            }
                        ]
                    },
                }
            ],
        )
        score = next(
            item
            for item in result.critic_scores
            if item.critic == "emotion" and item.source == "llm"
        )
        self.assertEqual(score.source, "llm")
        self.assertEqual(score.score, 61.0)
        self.assertEqual(score.prompt_id, "agent.critic_emotion.request")
        self.assertEqual(score.total_tokens, 50)
        self.assertEqual(result.quality_vector.emotion, 61.0)
        self.assertTrue(any(item.critic == "emotion" for item in result.findings))

    def test_hybrid_rejects_ambiguous_or_unusable_critic_evidence(self) -> None:
        finding = {"issue": "conflict", "evidence": "text", "recommendation": "review"}
        for raw in (
            '{"outer":{"score":99}',
            '{"score":40,"score":99}',
            '{"score":NaN}',
            '{"score":"Infinity"}',
            '{"score":120}',
            '{"score":true}',
            json.dumps({"score": 99, "findings": [{**finding, "confidence": "NaN"}]}),
            json.dumps({"score": 99, "findings": [finding] * 64 + [{**finding, "blocking": True}]}),
        ):
            with self.subTest(raw=raw[:50]):
                result = ReviewCommittee.evaluate(
                    _report(), critic_mode="hybrid",
                    llm_critic_results=[{"critic": "plot", "content": raw}],
                )
                self.assertEqual(result.decision, "review_required")
                self.assertEqual(len(result.critic_failures), 1)

    def test_hybrid_malformed_critic_fails_closed_to_review_required(self) -> None:
        result = ReviewCommittee.evaluate(
            _report(),
            critic_mode="hybrid",
            llm_critic_results=[
                {"critic": "plot", "content": "not json"},
            ],
        )
        self.assertEqual(result.decision, "review_required")
        self.assertEqual(len(result.critic_failures), 1)
        self.assertTrue(
            any(item.startswith("critic_failed:plot:") for item in result.targeted_rewrite_plan)
        )

    def test_targeted_re_review_blocks_regression_in_protected_dimension(self) -> None:
        previous = ReviewCommittee.evaluate(_report(score=92.0))
        current = ReviewCommittee.evaluate(
            _report(score=60.0),
            evaluated_critic_names=["emotion"],
            protected_quality_vector=previous.quality_vector,
            protected_quality_dimensions=[
                "continuity",
                "plot_logic",
                "prose_quality",
            ],
        )
        self.assertEqual(current.decision, "review_required")
        self.assertEqual(
            current.quality_regressions,
            [
                "continuity:92->60",
                "plot_logic:92->60",
                "prose_quality:92->60",
            ],
        )
        self.assertEqual(current.evaluated_critic_names, ["emotion"])

    def test_overdue_story_state_obligation_is_a_targeted_hard_gate(self) -> None:
        result = ReviewCommittee.evaluate(
            _report(),
            story_state_obligations=[
                {
                    "issue_type": "foreshadow_payoff_overdue",
                    "registry_id": "FS-31",
                    "importance": 0.8,
                    "detail": "伏笔已越过最晚兑现章节。",
                }
            ],
        )
        self.assertEqual(result.decision, "targeted_rewrite")
        self.assertEqual(result.story_state_obligation_count, 1)
        self.assertEqual(result.story_state_overdue_count, 1)
        self.assertEqual(result.story_state_due_count, 0)
        self.assertIn(
            "story_state_obligation:FS-31:foreshadow_payoff_overdue",
            result.hard_gate_failures,
        )
        self.assertEqual(result.rewrite_scope.scope, "chapter")

    def test_high_importance_resolution_overdue_requires_review(self) -> None:
        result = ReviewCommittee.evaluate(
            _report(),
            story_state_obligations=[
                {
                    "issue_type": "question_resolution_overdue",
                    "registry_id": "Q-ROOT",
                    "importance": 0.95,
                    "detail": "问题已越过解答窗口。",
                }
            ],
        )
        self.assertEqual(result.decision, "review_required")
        self.assertEqual(result.rewrite_scope.scope, "review")

    def test_due_story_state_obligation_is_advisory(self) -> None:
        result = ReviewCommittee.evaluate(
            _report(),
            story_state_obligations=[
                {
                    "issue_type": "foreshadow_payoff_due",
                    "registry_id": "FS-32",
                    "importance": 0.9,
                    "detail": "伏笔进入兑现窗口。",
                }
            ],
        )
        self.assertEqual(result.decision, "pass")
        self.assertEqual(result.story_state_due_count, 1)
        self.assertEqual(result.hard_gate_failures, [])

    def test_overdue_resolution_cannot_pass_as_progress_or_introduction(self):
        from app.story_state.obligations import registry_transition_satisfies
        for kind, progress, complete in (
            ("thread_resolution", "introduced", "resolved"),
            ("question_resolution", "progressed", "resolved"),
            ("foreshadow_payoff", "reinforced", "paid_off"),
        ):
            for window in ("due", "overdue"):
                obligation = {"issue_type": f"{kind}_{window}"}
                self.assertFalse(registry_transition_satisfies(obligation, progress))
                self.assertTrue(registry_transition_satisfies(obligation, complete))

    def test_matching_story_state_proposal_covers_overdue_obligation(self) -> None:
        payload = _report().model_dump(mode="json")
        payload["story_state_proposal"] = {
            "foreshadow_changes": [
                {
                    "foreshadow_id": "FS-33",
                    "after": "paid_off",
                    "evidence": {
                        "excerpt": "铃声停下。",
                        "reason": "正文给出兑现证据。",
                        "confidence": 0.9,
                    },
                }
            ]
        }
        report = ReviewReport.model_validate(payload)
        result = ReviewCommittee.evaluate(
            report,
            story_state_obligations=[
                {
                    "issue_type": "foreshadow_payoff_overdue",
                    "registry_id": "FS-33",
                    "importance": 0.95,
                    "detail": "伏笔已越过最晚兑现章节。",
                }
            ],
        )
        self.assertEqual(result.decision, "pass")
        self.assertEqual(result.hard_gate_failures, [])


if __name__ == "__main__":
    unittest.main()
