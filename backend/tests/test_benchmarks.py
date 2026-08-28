from __future__ import annotations

import unittest
import json
import re
import hashlib
import argparse
import tempfile
from pathlib import Path

from app.benchmarks.fixtures import BenchmarkScenario, build_chapter_fixture, build_scenarios
from app.benchmarks.schemas import BenchmarkReport, HumanRating
from app.benchmarks.service import BenchmarkService
from app.benchmarks.cli import _blind_from_existing_report, _merge_existing_report, _validate_cli_args
from app.llm.schemas import ChatResponse, TokenUsage


class FakeBenchmarkProvider:
    name = "fake_benchmark"
    model = "fake-v1"

    def __init__(
        self,
        *,
        force_review: bool = False,
        short_output: bool = False,
        repeat_output: bool = False,
    ) -> None:
        self.force_review = force_review
        self.short_output = short_output
        self.repeat_output = repeat_output
        self.calls: list[str] = []

    async def complete(self, *, stage, prompt, max_tokens, temperature, reasoning_effort):
        self.calls.append(stage)
        if stage in {"draft", "rewrite"}:
            contract_prompt = prompt.rsplit("SCENE_CONTRACT=", 1)[-1]
            contract, _ = json.JSONDecoder().raw_decode(contract_prompt)
            if '"beat_id": "arrival"' in contract_prompt:
                content = "沈璃走进旧码头，听见铜铃。她看见墙上的暗号，确认林昭留下了线索。"
            elif '"beat_id": "crossing"' in contract_prompt:
                content = "沈璃抵达北门，守卫拦住她，林昭现身。她做出选择，替林昭隐瞒来源。"
            else:
                content = "林昭亮出城主印，沈璃看见缺口，得知封锁并非意外。她决定追查伪造者。"
            if not self.short_output:
                filler_index = 1
                while len(re.sub(r"\s+", "", content)) < int(contract["target_word_count"] * 0.95):
                    content += (
                        f"她没有停在{contract['beat_id']}的原地，而是把眼前的线索重新排列，"
                        f"核对第{filler_index}处细节。潮湿的风从{contract['beat_id']}的门缝里灌进来，"
                        f"逼得她必须在天黑前做出第{filler_index}次判断。"
                    )
                    filler_index += 1
            if self.repeat_output:
                content = content + "\n\n" + content
            return ChatResponse(
                content=content,
                model=self.model,
                provider=self.name,
                usage=TokenUsage(prompt_tokens=100, completion_tokens=80, total_tokens=180),
                latency_ms=12.0,
            )
        approved = not self.force_review or stage == "re_review"
        score = 95 if approved else 60
        payload = {
            "approved": approved,
            "summary": "clean" if approved else "needs revision",
            "scores": {
                "continuity": score,
                "character_consistency": score,
                "world_consistency": score,
                "plot_logic": score,
                "prose_quality": score,
                "pacing": score,
                "overall": score,
            },
            "issues": [] if approved else [{
                "issue_id": "",
                "severity": "major",
                "category": "prose",
                "issue": "节奏需要进一步压缩",
                "evidence": "测试证据",
                "impact": "推进变慢",
                "recommendation": "压缩重复句",
            }],
            "candidate_facts": [],
            "story_state_proposal": None,
        }
        return ChatResponse(
            content=json.dumps(payload, ensure_ascii=False),
            model=self.model,
            provider=self.name,
            usage=TokenUsage(prompt_tokens=120, completion_tokens=90, total_tokens=210),
            latency_ms=8.0,
        )


class BenchmarkTests(unittest.IsolatedAsyncioTestCase):
    async def test_fixture_is_deterministic_and_read_only(self) -> None:
        first_plan, first_scene_plan = build_chapter_fixture(2400)
        second_plan, second_scene_plan = build_chapter_fixture(2400)
        self.assertEqual(first_scene_plan.source_digest, second_scene_plan.source_digest)
        self.assertEqual(first_plan.model_dump(mode="json"), second_plan.model_dump(mode="json"))
        self.assertEqual(first_scene_plan.scenes[0].scene_id, second_scene_plan.scenes[0].scene_id)

    async def test_romance_fixture_is_deterministic_and_topic_specific(self) -> None:
        first_plan, first_scene_plan = build_chapter_fixture(1200, "romance")
        second_plan, second_scene_plan = build_chapter_fixture(1200, "romance")
        self.assertEqual(first_scene_plan.source_digest, second_scene_plan.source_digest)
        self.assertEqual(first_plan.model_dump(mode="json"), second_plan.model_dump(mode="json"))
        self.assertNotEqual(first_plan.chapter_plan_id, "benchmark-chapter-001")
        self.assertIn("顾澜", first_plan.opening_state)
        self.assertIn("戒指", first_plan.scene_beats[2].metadata["required_terms"])
        self.assertEqual(first_plan.scene_beats[1].metadata["state_change_markers"], ["相信", "信任"])
        self.assertEqual(first_plan.scene_beats[2].metadata["state_change_markers"], ["刻痕", "改写"])
        self.assertNotEqual(first_scene_plan.source_digest, build_chapter_fixture(1200)[1].source_digest)

    async def test_scenario_profiles_are_explicit_and_selectable(self) -> None:
        mystery = build_scenarios()
        romance = build_scenarios("romance")
        self.assertEqual([item.scenario_id for item in mystery], ["short", "medium", "long"])
        self.assertEqual([item.scenario_id for item in romance], ["short", "medium", "long"])
        self.assertTrue(all(item.fixture_profile == "romance" for item in romance))

    async def test_empty_scenario_selection_does_not_silently_run_default_suite(self) -> None:
        provider = FakeBenchmarkProvider()
        report = await BenchmarkService(provider).run([])
        self.assertEqual(report.samples, [])
        self.assertEqual(report.aggregate.sample_count, 0)

    async def test_mixed_profiles_use_the_matching_fixture_digest(self) -> None:
        provider = FakeBenchmarkProvider(short_output=True)
        scenarios = [
            BenchmarkScenario("short", "短章节", 1200, "mystery"),
            BenchmarkScenario("short", "言情短章节", 1200, "romance"),
        ]
        report = await BenchmarkService(provider).run(scenarios)
        payload = [
            {
                "scenario_id": item.scenario_id,
                "fixture_profile": item.fixture_profile,
                "target_characters": item.target_characters,
                "fixture_digest": sample.fixture_digest,
            }
            for item, sample in zip(scenarios, report.samples, strict=True)
        ]
        expected = hashlib.sha256(
            json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        self.assertEqual(report.fixture_digest, expected)

    async def test_scene_prompt_does_not_expose_future_scene_beats(self) -> None:
        plan, scene_plan = build_chapter_fixture(2400)
        contract = scene_plan.scenes[0]
        prompts = [
            BenchmarkService._draft_prompt(plan, contract),
            BenchmarkService._rewrite_prompt(plan, contract, "已有正文", ["修复状态证据"]),
            BenchmarkService._continuation_prompt(plan, contract, "已有正文", 200),
        ]
        for prompt in prompts:
            self.assertIn('"beat_id": "arrival"', prompt)
            self.assertNotIn('"beat_id": "crossing"', prompt)
            self.assertNotIn('"scene_beats"', prompt)
            self.assertNotIn("CONTRACT_RESERVED_TERMS=", prompt)
            contract_prompt = prompt.rsplit("SCENE_CONTRACT=", 1)[-1]
            visible_contract, _ = json.JSONDecoder().raw_decode(contract_prompt)
            self.assertIn("required_terms", visible_contract)
            self.assertIn("state_change_markers", visible_contract)
            self.assertNotIn("reserved_terms", visible_contract)

    async def test_clean_fake_provider_produces_pass_report_without_writes(self) -> None:
        provider = FakeBenchmarkProvider()
        report = await BenchmarkService(provider).run([
            BenchmarkScenario("medium", "中章节", 2400),
        ])
        sample = report.samples[0]
        self.assertEqual(sample.status, "pass")
        self.assertFalse(report.persisted)
        self.assertFalse(report.writes_performed)
        self.assertFalse(sample.persisted)
        self.assertFalse(sample.writes_performed)
        self.assertEqual(provider.calls, ["draft", "draft", "draft", "review"])
        self.assertEqual(sample.machine_quality["valid_scene_count"], 3)
        self.assertTrue(sample.machine_quality["target_length_gate_passed"])
        self.assertEqual(sample.quality_vector.overall, 95.0)
        self.assertEqual(report.aggregate.average_total_tokens, 750.0)
        self.assertTrue(sample.machine_quality["repetition_gate_passed"])
        self.assertEqual(report.metadata["repetition_min_characters"], 80)

    async def test_short_scene_output_is_bounded_and_length_gate_is_fail_closed(self) -> None:
        provider = FakeBenchmarkProvider(short_output=True)
        report = await BenchmarkService(provider).run([
            BenchmarkScenario("medium", "中章节", 2400),
        ])
        sample = report.samples[0]
        self.assertEqual(sample.status, "review_required")
        self.assertEqual(sample.stage_metrics[0].calls, 9)
        self.assertFalse(sample.machine_quality["target_length_gate_passed"])
        self.assertTrue(
            any(item.startswith("scene_length_below_target:") for item in sample.review_required_reasons)
        )

    async def test_exact_repetition_is_a_fail_closed_quality_gate(self) -> None:
        provider = FakeBenchmarkProvider(repeat_output=True)
        report = await BenchmarkService(provider).run([
            BenchmarkScenario("short", "短章节", 1200),
        ])
        sample = report.samples[0]
        self.assertEqual(sample.status, "review_required")
        self.assertFalse(sample.machine_quality["repetition_gate_passed"])
        self.assertTrue(
            any(item.startswith("intra_scene_repetition:") for item in sample.review_required_reasons)
        )
        self.assertTrue(sample.machine_quality["repetition_gate_reasons"])

    async def test_review_failure_runs_rewrite_and_rereview(self) -> None:
        provider = FakeBenchmarkProvider(force_review=True)
        report = await BenchmarkService(provider).run([
            BenchmarkScenario("short", "短章节", 1200),
        ])
        self.assertEqual(report.samples[0].status, "pass")
        self.assertEqual(provider.calls, [
            "draft", "draft", "draft", "review",
            "rewrite", "rewrite", "rewrite", "re_review",
        ])
        self.assertEqual(
            [item.stage for item in report.samples[0].stage_metrics],
            ["draft", "review", "rewrite", "re_review"],
        )

    async def test_human_rating_adds_explicit_calibration_delta_only(self) -> None:
        provider = FakeBenchmarkProvider()
        probe = await BenchmarkService(provider).run([
            BenchmarkScenario("medium", "中章节", 2400),
        ])
        rating_key = probe.samples[0].sample_id
        rated = await BenchmarkService(provider).run(
            [BenchmarkScenario("medium", "中章节", 2400)],
            human_ratings={
                rating_key: HumanRating(
                    reviewer_id="reviewer-1",
                    overall=90,
                    prose_quality=88,
                )
            },
        )
        self.assertFalse(rated.samples[0].persisted)
        self.assertEqual(rated.aggregate.human_rated_count, 1)
        self.assertEqual(rated.samples[0].calibration_delta["overall"], 5.0)
        self.assertEqual(rated.samples[0].calibration_delta["prose_quality"], 7.0)

    async def test_blind_packet_excludes_machine_scores_and_provider_metadata(self) -> None:
        provider = FakeBenchmarkProvider()
        report = await BenchmarkService(provider).run([
            BenchmarkScenario("short", "短章节", 1200),
        ])
        packet = report.to_blind_review_packet()
        encoded = packet.model_dump_json()
        self.assertEqual(packet.samples[0].sample_id, report.samples[0].sample_id)
        self.assertIn(report.samples[0].final_content[:20], packet.samples[0].final_content)
        self.assertNotIn("quality_vector", encoded)
        self.assertNotIn("committee_report", encoded)
        self.assertNotIn("qwen", encoded)
        self.assertFalse(packet.metadata["machine_scores_included"])

    async def test_merge_human_ratings_rejects_unknown_sample_ids(self) -> None:
        provider = FakeBenchmarkProvider()
        report = await BenchmarkService(provider).run([
            BenchmarkScenario("short", "短章节", 1200),
        ])
        with self.assertRaises(ValueError):
            report.with_human_ratings({
                "unknown-sample": HumanRating(reviewer_id="r1", overall=80),
            })

    async def test_cli_blind_export_and_offline_merge_do_not_call_provider(self) -> None:
        provider = FakeBenchmarkProvider()
        report = await BenchmarkService(provider).run([
            BenchmarkScenario("short", "短章节", 1200),
        ])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            report_path = root / "report.json"
            blind_path = root / "blind.json"
            merged_path = root / "merged.json"
            report_path.write_text(report.model_dump_json(), encoding="utf-8")
            blind = _blind_from_existing_report(argparse.Namespace(
                blind_from_report=report_path,
                blind_output=blind_path,
            ))
            self.assertFalse(blind["metadata"]["machine_scores_included"])
            self.assertTrue(blind_path.exists())
            rating_path = root / "ratings.json"
            rating_path.write_text(json.dumps({
                report.samples[0].sample_id: {
                    "reviewer_id": "blind-reviewer",
                    "overall": 78,
                    "prose_quality": 80,
                },
            }), encoding="utf-8")
            merged = _merge_existing_report(argparse.Namespace(
                merge_report=report_path,
                ratings=rating_path,
                output=merged_path,
            ))
            self.assertEqual(merged["aggregate"]["human_rated_count"], 1)
            self.assertEqual(merged["samples"][0]["calibration_delta"]["overall"], 17.0)
            self.assertTrue(merged_path.exists())

    async def test_cli_rejects_conflicting_offline_modes(self) -> None:
        base = dict(
            blind_from_report=None,
            merge_report=None,
            ratings=None,
            output=None,
            blind_output=None,
        )
        for updates, message in (
            ({"blind_from_report": Path("report.json"), "ratings": Path("ratings.json")}, "--ratings"),
            ({"blind_from_report": Path("report.json"), "output": Path("out.json")}, "--output"),
            ({"merge_report": Path("report.json"), "blind_output": Path("blind.json")}, "--blind-output"),
        ):
            values = {**base, **updates}
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                _validate_cli_args(argparse.Namespace(**values))


if __name__ == "__main__":
    unittest.main()
