from __future__ import annotations

import unittest
import json
import re
import hashlib
import argparse
import io
import sys
import tempfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from pydantic import ValidationError

from app.benchmarks import cli as benchmark_cli
from app.benchmarks.book_briefs import build_fixed_book_brief
from app.benchmarks.fixtures import (
    SUPPORTED_FIXTURE_PROFILES,
    BenchmarkScenario,
    build_chapter_fixture,
    build_scenarios,
)
from app.benchmarks.schemas import (
    BenchmarkReport,
    FixedBookBriefFixture,
    HumanRating,
    SUPPORTED_BOOK_BRIEF_PROFILES,
)
from app.benchmarks.service import BenchmarkService
from app.benchmarks.cli import (
    _build_chat_provider,
    _blind_from_existing_report,
    _export_fixed_book_brief,
    _merge_existing_report,
    _parser,
    _validate_cli_args,
    _write_json,
)
from app.llm.schemas import ChatResponse, TokenUsage
from app.prose_contract import PROSE_NATURALNESS_VERSION, prose_naturalness_contract
from app.novels.schemas import NovelProjectCreate
from app.novels.service import NovelProjectService
from app.novels.storage import NovelProjectStorage


class FakeBenchmarkProvider:
    name = "fake_benchmark"
    model = "fake-v1"

    def __init__(
        self,
        *,
        force_review: bool = False,
        short_output: bool = False,
        repeat_output: bool = False,
        invalid_arrival_draft: bool = False,
        invalid_arrival_rewrite_attempts: int = 0,
        unlocated_issue_evidence: str = "",
    ) -> None:
        self.force_review = force_review
        self.short_output = short_output
        self.repeat_output = repeat_output
        self.invalid_arrival_draft = invalid_arrival_draft
        self.invalid_arrival_rewrite_attempts = invalid_arrival_rewrite_attempts
        self.unlocated_issue_evidence = unlocated_issue_evidence
        self.arrival_rewrite_calls = 0
        self.calls: list[str] = []
        self.reasoning_efforts: list[str] = []

    async def complete(self, *, stage, prompt, max_tokens, temperature, reasoning_effort):
        self.calls.append(stage)
        self.reasoning_efforts.append(reasoning_effort)
        if stage in {"draft", "rewrite"}:
            contract_prompt = prompt.rsplit("SCENE_CONTRACT=", 1)[-1]
            contract, _ = json.JSONDecoder().raw_decode(contract_prompt)
            if contract["beat_id"] == "arrival":
                content = "沈璃走进旧码头，听见铜铃。她看见墙上的暗号，确认林昭留下了线索。"
                if stage == "draft" and self.invalid_arrival_draft:
                    content = content.replace("暗号", "记号")
                if stage == "rewrite":
                    self.arrival_rewrite_calls += 1
                    if self.arrival_rewrite_calls <= self.invalid_arrival_rewrite_attempts:
                        content = content.replace("暗号", "记号")
                        content += f"她完成第{self.arrival_rewrite_calls}次核对后继续追问。"
            elif contract["beat_id"] == "crossing":
                content = "沈璃抵达北门，守卫拦住她，林昭现身。她做出选择，替林昭隐瞒来源。"
            else:
                content = "林昭亮出城主印，沈璃看见缺口，得知封锁并非意外。她决定追查伪造者。"
            if stage == "rewrite" and (
                self.force_review or self.unlocated_issue_evidence
            ):
                content += "她删去无效停顿，立刻用新的行动推进眼前冲突。"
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
        needs_review = self.force_review or bool(self.unlocated_issue_evidence)
        approved = not needs_review or stage == "re_review"
        score = 95 if approved else (85 if self.unlocated_issue_evidence else 60)
        if approved:
            issues = []
        elif self.unlocated_issue_evidence:
            issues = [{
                "issue_id": "LOCALIZE-001",
                "severity": "minor",
                "category": "pacing",
                "issue": "局部段落需要压缩",
                "evidence": self.unlocated_issue_evidence,
                "impact": "局部推进变慢",
                "recommendation": "压缩该证据所在场景",
            }]
        else:
            body = prompt.rsplit("CHAPTER_BEGIN\n", 1)[-1].split("\nCHAPTER_END", 1)[0]
            issues = [{
                "issue_id": "",
                "severity": "major",
                "category": "prose",
                "issue": "节奏需要进一步压缩",
                "evidence": body[:24],
                "impact": "推进变慢",
                "recommendation": "压缩重复句",
            }]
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
            "issues": issues,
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


class SequenceBenchmarkProvider:
    name = "sequence_benchmark"
    model = "sequence-v1"

    def __init__(self, contents: list[str]) -> None:
        self.contents = list(contents)
        self.prompts: list[str] = []

    async def complete(self, *, stage, prompt, max_tokens, temperature, reasoning_effort):
        self.prompts.append(prompt)
        return ChatResponse(
            content=self.contents.pop(0),
            model=self.model,
            provider=self.name,
            usage=TokenUsage(prompt_tokens=10, completion_tokens=10, total_tokens=20),
        )


class BenchmarkTests(unittest.IsolatedAsyncioTestCase):

    def test_human_rating_rejects_coercion_and_non_finite_scores(self) -> None:
        for value in (True, "80", float("nan"), float("inf")):
            with self.subTest(value=repr(value)), self.assertRaises(ValidationError):
                HumanRating(reviewer_id="strict-reviewer", overall=value)

    def test_human_rating_without_machine_vector_is_still_counted(self) -> None:
        report = BenchmarkReport(
            benchmark_id="bench-strict-rating",
            created_at="2026-10-10T00:00:00+00:00",
            provider="offline",
            model="offline",
            fixture_digest="a" * 64,
            samples=[
                {
                    "sample_id": "sample-1",
                    "scenario_id": "short",
                    "target_characters": 1200,
                    "fixture_digest": "b" * 64,
                    "provider": "offline",
                    "model": "offline",
                    "status": "provider_error",
                    "human_rating": {"reviewer_id": "r1", "overall": 75},
                }
            ],
        )
        merged = report.with_human_ratings({})
        self.assertEqual(merged.aggregate.human_rated_count, 1)
        self.assertEqual(merged.aggregate.average_calibration_delta, {})

    async def test_merge_recomputes_delta_and_preserves_machine_evidence(self) -> None:
        report = await BenchmarkService(FakeBenchmarkProvider()).run([
            BenchmarkScenario("short", "短章节", 1200),
        ])
        sample_id = report.samples[0].sample_id
        before = report.model_dump()
        rated = report.with_human_ratings({
            sample_id: HumanRating(reviewer_id="r1", overall=60),
        })
        self.assertEqual(rated.samples[0].calibration_delta["overall"], 35.0)
        self.assertEqual(rated.samples[0].status, report.samples[0].status)
        self.assertEqual(report.model_dump(), before)
        # A report without machine scores cannot retain an old calibration.
        rated.samples[0].quality_vector = None
        merged = rated.with_human_ratings({
            sample_id: HumanRating(reviewer_id="r2", overall=70),
        })
        self.assertEqual(merged.aggregate.human_rated_count, 1)
        self.assertEqual(merged.samples[0].calibration_delta, {})
        self.assertEqual(merged.aggregate.average_calibration_delta, {})
        invalid_rating = HumanRating(reviewer_id="r3", overall=80).model_copy(
            update={"overall": True},
        )
        with self.assertRaises(ValidationError):
            report.with_human_ratings({sample_id: invalid_rating})

    def test_cli_rejects_existing_and_colliding_outputs_before_provider(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "existing.json"
            output.write_text("original evidence", encoding="utf-8")
            with patch.object(benchmark_cli, "_build_chat_provider") as provider:
                with patch.object(sys, "argv", ["benchmark", "--output", str(output)]):
                    self.assertEqual(benchmark_cli.main(), 1)
                provider.assert_not_called()
            self.assertEqual(output.read_text(encoding="utf-8"), "original evidence")
            new_path = Path(directory) / "new.json"
            args = _parser().parse_args([
                "--output", str(new_path), "--blind-output", str(new_path),
            ])
            with self.assertRaisesRegex(ValueError, "distinct"):
                _validate_cli_args(args)
            # Direct writers also protect evidence, beyond CLI preflight.
            with self.assertRaises(FileExistsError):
                _write_json(output, "replacement")
            self.assertEqual(output.read_text(encoding="utf-8"), "original evidence")

    def test_benchmark_report_rejects_duplicate_sample_ids(self) -> None:
        sample = {
            "sample_id": "duplicate",
            "scenario_id": "short",
            "target_characters": 1200,
            "fixture_digest": "b" * 64,
            "provider": "offline",
            "model": "offline",
            "status": "provider_error",
        }
        with self.assertRaises(ValueError):
            BenchmarkReport(
                benchmark_id="bench-duplicate",
                created_at="2026-10-10T00:00:00+00:00",
                provider="offline",
                model="offline",
                fixture_digest="a" * 64,
                samples=[sample, sample],
            )
    async def test_fixed_book_briefs_are_deterministic_complete_and_replayable(self) -> None:
        expected_terms = {
            "mystery": "铜铃",
            "fantasy": "龙印",
            "realism": "补偿",
        }
        self.assertEqual(
            SUPPORTED_BOOK_BRIEF_PROFILES,
            ("mystery", "fantasy", "realism"),
        )
        digests: set[str] = set()
        for profile, term in expected_terms.items():
            with self.subTest(profile=profile):
                first = build_fixed_book_brief(profile)
                second = build_fixed_book_brief(profile)
                self.assertEqual(
                    first.model_dump(mode="json"),
                    second.model_dump(mode="json"),
                )
                self.assertFalse(first.persisted)
                self.assertFalse(first.writes_performed)
                self.assertEqual(first.brief.target_word_count, 80000)
                self.assertEqual(first.brief.chapter_target_word_count, 4000)
                self.assertIn(term, first.brief.premise)
                self.assertTrue(first.brief.audience)
                self.assertTrue(first.brief.tones)
                self.assertTrue(first.brief.pov_strategy)
                self.assertTrue(first.brief.ending_constraint)
                self.assertTrue(first.brief.additional_requirements)
                rebound = first.to_update(7)
                self.assertEqual(rebound.expected_project_revision, 7)
                self.assertEqual(
                    rebound.model_dump(
                        mode="json",
                        exclude={"expected_project_revision"},
                    ),
                    first.brief.model_dump(
                        mode="json",
                        exclude={"expected_project_revision"},
                    ),
                )
                self.assertEqual(first.brief.expected_project_revision, 1)
                digests.add(first.fixture_digest)
        self.assertEqual(len(digests), len(SUPPORTED_BOOK_BRIEF_PROFILES))

    async def test_fixed_book_brief_digest_and_profile_fail_closed(self) -> None:
        fixture = build_fixed_book_brief("mystery")
        payload = fixture.model_dump(mode="json")
        payload["brief"]["title"] = "被篡改的标题"
        with self.assertRaisesRegex(ValueError, "digest mismatch"):
            FixedBookBriefFixture.model_validate(payload)

        revision_payload = fixture.model_dump(mode="json")
        revision_payload["brief"]["expected_project_revision"] = 2
        with self.assertRaisesRegex(ValueError, "template revision"):
            FixedBookBriefFixture.model_validate(revision_payload)
        with self.assertRaisesRegex(ValueError, "unsupported fixed Book Brief profile"):
            build_fixed_book_brief("romance")

    async def test_fixed_book_brief_round_trips_through_domain_service(self) -> None:
        fixture = build_fixed_book_brief("realism")
        source = fixture.brief
        with tempfile.TemporaryDirectory() as directory:
            service = NovelProjectService(
                NovelProjectStorage(str(Path(directory) / "novels.db"))
            )
            project = service.create_project(NovelProjectCreate(
                user_id="benchmark-fixture-user",
                title=source.title,
                genre=source.genre,
                premise=source.premise,
                language=source.language,
                target_word_count=source.target_word_count,
                style_guide=source.style_guide,
                constraints=source.constraints,
            ))
            brief = service.update_book_brief(
                project.novel_id,
                fixture.to_update(project.revision),
            )

            self.assertTrue(brief.is_ready_for_outline)
            self.assertEqual(brief.blocking_fields, [])
            self.assertEqual(brief.advisory_fields, [])
            self.assertEqual(brief.estimated_chapter_count, 20)
            self.assertEqual(brief.additional_requirements, source.additional_requirements)

    async def test_fixed_book_brief_cli_export_is_offline_and_scoped(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "fantasy-book-brief.json"
            args = _parser().parse_args([
                "--book-brief-profile",
                "fantasy",
                "--book-brief-output",
                str(output),
            ])
            _validate_cli_args(args)
            payload = _export_fixed_book_brief(args)
            self.assertTrue(output.exists())
            self.assertEqual(payload["profile"], "fantasy")
            self.assertFalse(payload["persisted"])
            FixedBookBriefFixture.model_validate_json(
                output.read_text(encoding="utf-8")
            )

            stdout = io.StringIO()
            with (
                patch.object(
                    sys,
                    "argv",
                    [
                        "benchmark",
                        "--book-brief-profile",
                        "realism",
                    ],
                ),
                patch.object(
                    benchmark_cli,
                    "get_settings",
                    side_effect=AssertionError("provider path must stay offline"),
                ),
                redirect_stdout(stdout),
            ):
                self.assertEqual(benchmark_cli.main(), 0)
            self.assertEqual(
                json.loads(stdout.getvalue())["profile"],
                "realism",
            )

        with self.assertRaisesRegex(ValueError, "requires --book-brief-profile"):
            _validate_cli_args(_parser().parse_args([
                "--book-brief-output",
                "brief.json",
            ]))
        with self.assertRaisesRegex(ValueError, "--fixture-profile"):
            _validate_cli_args(_parser().parse_args([
                "--book-brief-profile",
                "fantasy",
                "--fixture-profile",
                "realism",
            ]))
        with self.assertRaisesRegex(ValueError, "--provider"):
            _validate_cli_args(_parser().parse_args([
                "--book-brief-profile",
                "fantasy",
                "--provider",
                "openai",
            ]))

    async def test_cli_defaults_to_deepseek_and_keeps_explicit_overrides(self) -> None:
        class ProviderStub:
            def __init__(self, name: str) -> None:
                self.name = name

        settings = argparse.Namespace(
            deepseek_model="deepseek-default",
            openai_model="deepseek-v4.1-flash",
        )
        with (
            patch.object(benchmark_cli, "get_settings", return_value=settings),
            patch.object(
                benchmark_cli,
                "DeepSeekProvider",
                return_value=ProviderStub("deepseek"),
            ) as deepseek_factory,
            patch.object(
                benchmark_cli,
                "OpenAIProvider",
                return_value=ProviderStub("openai"),
            ) as openai_factory,
        ):
            default_provider = _build_chat_provider(None, None)
            deepseek_provider = _build_chat_provider("deepseek", None)
            overridden_deepseek = _build_chat_provider("deepseek", "deepseek-override")
            openai_provider = _build_chat_provider("openai", None)
            overridden_openai = _build_chat_provider("openai", "vendor/deepseek-model")

        self.assertEqual(default_provider.name, "deepseek")
        self.assertEqual(default_provider.model, "deepseek-default")
        self.assertEqual(deepseek_provider.name, "deepseek")
        self.assertEqual(deepseek_provider.model, "deepseek-default")
        self.assertEqual(overridden_deepseek.model, "deepseek-override")
        self.assertEqual(openai_provider.name, "openai")
        self.assertEqual(openai_provider.model, "deepseek-v4.1-flash")
        self.assertEqual(overridden_openai.model, "vendor/deepseek-model")
        self.assertEqual(deepseek_factory.call_count, 3)
        self.assertEqual(openai_factory.call_count, 2)

    async def test_benchmark_iteration_rejects_qwen_and_non_deepseek_models(self) -> None:
        with self.assertRaisesRegex(ValueError, "unsupported benchmark provider"):
            _build_chat_provider("qwen_local", None)
        with self.assertRaisesRegex(ValueError, "only allow DeepSeek"):
            _build_chat_provider("openai", "gpt-compatible-model")
        with self.assertRaisesRegex(ValueError, "only allow DeepSeek"):
            _build_chat_provider("deepseek", "qwen3:8b")
        with self.assertRaises(SystemExit):
            _parser().parse_args(["--provider", "qwen_local"])

    async def test_frozen_review_iteration_rejects_qwen_provider(self) -> None:
        from scripts.recheck_benchmark_review import recheck

        with self.assertRaisesRegex(ValueError, "unsupported review provider"):
            await recheck(
                Path("missing-source.json"),
                Path("new-review.json"),
                "mystery",
                provider_name="qwen_local",
            )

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

    async def test_fantasy_and_realism_fixtures_are_deterministic_and_topic_specific(self) -> None:
        expectations = {
            "fantasy": {
                "opening": "阿岚",
                "required": "龙印",
                "markers": ["裂痕", "血脉"],
            },
            "realism": {
                "opening": "林雯",
                "required": "录音",
                "markers": ["证词", "隐瞒", "承诺"],
            },
        }
        profile_digests: set[str] = set()
        for profile, expected in expectations.items():
            with self.subTest(profile=profile):
                first_plan, first_scene_plan = build_chapter_fixture(1200, profile)
                second_plan, second_scene_plan = build_chapter_fixture(1200, profile)
                self.assertEqual(first_scene_plan.source_digest, second_scene_plan.source_digest)
                self.assertEqual(
                    first_plan.model_dump(mode="json"),
                    second_plan.model_dump(mode="json"),
                )
                self.assertIn(expected["opening"], first_plan.opening_state)
                self.assertIn(
                    expected["required"],
                    first_plan.scene_beats[2].metadata["required_terms"],
                )
                self.assertEqual(
                    first_plan.scene_beats[2].metadata["state_change_markers"],
                    expected["markers"],
                )
                profile_digests.add(first_scene_plan.source_digest)
        self.assertEqual(len(profile_digests), 2)
        self.assertNotIn(build_chapter_fixture(1200)[1].source_digest, profile_digests)

    async def test_scenario_profiles_are_explicit_and_selectable(self) -> None:
        self.assertEqual(
            SUPPORTED_FIXTURE_PROFILES,
            ("mystery", "romance", "fantasy", "realism"),
        )
        for profile in SUPPORTED_FIXTURE_PROFILES:
            with self.subTest(profile=profile):
                scenarios = build_scenarios(profile)
                self.assertEqual(
                    [item.scenario_id for item in scenarios],
                    ["short", "medium", "long"],
                )
                self.assertTrue(all(item.fixture_profile == profile for item in scenarios))

    async def test_fixture_profile_validation_and_cli_choices_share_one_contract(self) -> None:
        for profile in SUPPORTED_FIXTURE_PROFILES:
            with self.subTest(profile=profile):
                args = _parser().parse_args([
                    "--fixture-profile",
                    profile,
                    "--scenario",
                    "short",
                ])
                self.assertEqual(args.fixture_profile, profile)
        with self.assertRaisesRegex(ValueError, "unsupported benchmark fixture profile"):
            build_scenarios("unsupported")
        with self.assertRaisesRegex(ValueError, "unsupported benchmark fixture profile"):
            build_chapter_fixture(1200, "unsupported")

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
            BenchmarkScenario("short", "幻想短章节", 1200, "fantasy"),
            BenchmarkScenario("short", "现实短章节", 1200, "realism"),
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
        self.assertEqual(len({sample.fixture_digest for sample in report.samples}), 4)
        self.assertEqual(
            report.metadata["fixture_profiles"],
            ["fantasy", "mystery", "realism", "romance"],
        )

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
            self.assertIn("SCENE_LENGTH_TARGET_GUIDANCE=", prompt)
            self.assertIn('"unit": "non_whitespace_characters"', prompt)
            self.assertIn("不是必须突破的下限", prompt)
            contract_prompt = prompt.rsplit("SCENE_CONTRACT=", 1)[-1]
            visible_contract, _ = json.JSONDecoder().raw_decode(contract_prompt)
            self.assertIn("required_terms", visible_contract)
            self.assertIn("state_change_markers", visible_contract)
            self.assertNotIn("reserved_terms", visible_contract)
            for reserved_term in contract.reserved_terms:
                self.assertNotIn(reserved_term, prompt)

    async def test_writer_context_recursively_omits_reserved_future_terms(self) -> None:
        for profile in SUPPORTED_FIXTURE_PROFILES:
            with self.subTest(profile=profile):
                plan, scene_plan = build_chapter_fixture(1200, profile)
                for contract in scene_plan.scenes:
                    prompt = BenchmarkService._draft_prompt(plan, contract)
                    for reserved_term in contract.reserved_terms:
                        self.assertNotIn(reserved_term, prompt)

    async def test_reserved_terms_are_redacted_without_removing_stop_boundary(self) -> None:
        plan, scene_plan = build_chapter_fixture(1200, "fantasy")
        contract = scene_plan.scenes[0]
        visible = BenchmarkService._writer_contract_context(contract)
        prompt = BenchmarkService._draft_prompt(plan, contract)

        self.assertIn("exit_state", visible)
        self.assertIn("turning_point", visible)
        self.assertIn("surface_objective", visible)
        self.assertIn("[后续场景信息]", visible["exit_state"])
        self.assertNotIn("云桥", json.dumps(visible, ensure_ascii=False))
        self.assertNotIn("龙印", prompt)
        self.assertIn("CURRENT_SCENE_STOP_BOUNDARY", prompt)

    async def test_scene_prompts_use_only_bounded_previous_scene_handoff(self) -> None:
        plan, scene_plan = build_chapter_fixture(1200)
        contract = scene_plan.scenes[1]
        previous = "".join(
            f"前场动作{i:03d}已经发生并改变人物位置。"
            for i in range(80)
        )
        ending = previous[-BenchmarkService.PREVIOUS_SCENE_HANDOFF_CHARACTERS :]

        draft = BenchmarkService._draft_prompt(plan, contract, previous)
        rewrite = BenchmarkService._rewrite_prompt(
            plan,
            contract,
            "待修正文",
            ["不要重演前场事件"],
            previous,
        )
        handoff_draft = BenchmarkService._draft_prompt(
            plan,
            contract,
            previous,
            "沈璃掌握了上一场留下的第三班货签线索。",
        )

        for prompt in (draft, rewrite):
            self.assertIn("PREVIOUS_SCENE_HANDOFF_BEGIN", prompt)
            self.assertIn(ending, prompt)
            self.assertNotIn(previous[:200], prompt)
            self.assertIn("Do not replay", prompt)

        self.assertIn(
            'PREVIOUS_SCENE_EXIT_STATE="沈璃掌握了上一场留下的第三班货签线索。"',
            handoff_draft,
        )
        self.assertIn("immutable handoff ledger", handoff_draft)

        first_scene = BenchmarkService._draft_prompt(
            plan,
            scene_plan.scenes[0],
        )
        self.assertNotIn("PREVIOUS_SCENE_HANDOFF_BEGIN", first_scene)

    def test_scene_length_guidance_uses_character_target_without_adding_a_gate(self) -> None:
        plan, scene_plan = build_chapter_fixture(2400)
        contract = scene_plan.scenes[0]
        target = contract.target_word_count
        source = "甲 乙\n丙"
        guidance = BenchmarkService._length_target_guidance(
            contract,
            current_content=source,
        )
        payload_text = guidance.split("=", 1)[1].split("\n", 1)[0]
        payload = json.loads(payload_text)

        self.assertEqual(payload["version"], "scene_target_near_v1")
        self.assertEqual(payload["unit"], "non_whitespace_characters")
        self.assertEqual(payload["target_characters"], target)
        self.assertEqual(payload["current_characters"], 3)
        self.assertEqual(payload["remaining_to_target"], target - 3)
        self.assertIn("不是必须突破的下限", guidance)
        self.assertNotIn("maximum", payload)
        self.assertNotIn("upper_bound", payload)

    async def test_writer_and_reviewer_require_causal_prose_balance(self) -> None:
        plan, scene_plan = build_chapter_fixture(1200)
        contract = scene_plan.scenes[0]
        service = BenchmarkService(FakeBenchmarkProvider())
        prompts = (
            service._draft_prompt(plan, contract),
            service._rewrite_prompt(plan, contract, "待修正文", ["增强人物反应"]),
            service._continuation_prompt(plan, contract, "已有正文", 200),
        )

        for prompt in prompts:
            self.assertIn("PROSE_BALANCE_CONTRACT", prompt)
            self.assertIn("CAUSAL_CONTINUITY_CONTRACT", prompt)
            self.assertIn("POV 即时心理反应", prompt)
            self.assertIn("具体感官环境细节", prompt)
            self.assertIn("不得堆砌独立抒情段落", prompt)
            self.assertIn("主语、动作和比喻的搭配必须成立", prompt)
            self.assertIn("首次引入读者尚不了解", prompt)
            self.assertIn("数字、次数、先后顺序和人物当前目标也是连续性账本", prompt)
            self.assertIn("POV 只能写当前角色当场看见", prompt)
            self.assertIn("不能重复解释同一规则", prompt)
            self.assertIn("SOURCE_LITERAL_BOUNDARY", prompt)
            self.assertIn("具体编号、日期、次数、数量、测量值和专名只能逐字", prompt)
            self.assertIn("STATE_TRANSFER_BOUNDARY", prompt)
            self.assertIn("物件一旦被交出、收走、锁住、放回或遗失", prompt)
            self.assertIn("UNSOURCED_DETAIL_BOUNDARY", prompt)
            self.assertIn("CAUSAL_BRIDGE_CHECKLIST", prompt)
            self.assertIn("必须交代角色为何去、如何得知目的地", prompt)
            self.assertIn("不得把条件句默默升级为既成事实", prompt)
            self.assertIn("先展示对方看到的物件、听到的话或角色主动透露", prompt)
            self.assertIn("单件物证不能证明其本身无法排除的替代解释", prompt)
            self.assertIn("主观揣测与外部动作要分开措辞", prompt)
            self.assertIn("不为修辞强行拼接", prompt)
            self.assertIn("连续短句之间必须有清晰的动作、感知对象和因果或并列关系", prompt)
            self.assertIn("避免把‘停下/停住’一类动作后单独接", prompt)

        review_prompt = service._review_prompt("候选正文", 1)
        self.assertIn("CAUSAL_CONTINUITY_CONTRACT", review_prompt)
        self.assertIn("信息从场外无解释地跳入当前场景", review_prompt)
        self.assertIn("状态锚点只能首次建立一次", review_prompt)
        self.assertIn("数字/次数/先后顺序账本", review_prompt)
        self.assertIn("人物当前目标是否漂移", review_prompt)
        self.assertIn("POV 是否越过", review_prompt)
        self.assertIn("不得无新后果地重复说明", review_prompt)
        self.assertIn("具体编号、日期、次数、数量和测量值是否逐字有当前正文证据", review_prompt)
        self.assertIn("物件交接后的持有者/位置是否一致", review_prompt)
        self.assertIn("地点切换是否有动作或场景过渡", review_prompt)
        self.assertIn("心理反应是否让选择可信", review_prompt)
        self.assertIn("句子搭配和比喻是否自然成立", review_prompt)
        self.assertIn("首次出现的世界观/机制/组织/器物专名", review_prompt)
        self.assertIn("不得因装饰性抒情较少而机械扣分", review_prompt)
        self.assertIn("evidence 必须逐字引用", review_prompt)
        self.assertIn("逐项执行 CAUSAL_BRIDGE_CHECKLIST", review_prompt)
        self.assertIn("条件性怀疑是否仍被标成怀疑", review_prompt)
        self.assertIn("推断结论是否由证据逐步支持并保留合理替代解释", review_prompt)
        self.assertIn("不能仅因句子流畅或证据引文匹配就放行", review_prompt)
        self.assertIn("REVIEW_EVIDENCE_SCOPE (review_evidence_scope_v1)", review_prompt)
        self.assertIn("查找会反驳该判断的句子", review_prompt)
        self.assertIn("引文本身已经建立的信息", review_prompt)
        self.assertIn("这些规则不豁免真实矛盾", review_prompt)
        self.assertIn("检查短句衔接时，确认停顿动作后是否明确连接到人物正在听、看或触到的对象", review_prompt)
        self.assertIn("她停住，听。只有……", review_prompt)

    def test_review_evidence_audit_fails_closed_on_nonmatching_quote(self) -> None:
        from app.workflows.schemas import ReviewReport

        review = ReviewReport.model_validate({
            "approved": False,
            "summary": "有问题",
            "scores": {
                "continuity": 80, "character_consistency": 80,
                "world_consistency": 80, "plot_logic": 80,
                "prose_quality": 80, "pacing": 80, "overall": 80,
            },
            "issues": [{
                "severity": "major", "category": "plot_logic",
                "issue": "引用不在本稿", "evidence": "上一轮草稿里的句子",
                "impact": "证据失效", "recommendation": "需复核",
            }],
        })
        audit = BenchmarkService._review_evidence_audit(
            review, "当前候选正文只有另一句话。", stage="review",
        )
        self.assertFalse(audit["issues"][0]["evidence_matched"])
        self.assertEqual(
            audit["gate_reasons"], ["review_evidence_not_in_current_content:0"],
        )
        content = "沈璃回到旧码头。\n林昭没有回头。"
        for evidence, expected in (
            ("“沈璃回到旧码头。”", True),
            ("沈璃回到旧码头。\n林昭没有回头。", True),
            ("沈璃回到旧码头。林昭没有回头。", False),
            ("沈璃回到旧码头……林昭没有回头。", False),
            (" \t\n", False),
            ("“”", False),
        ):
            with self.subTest(evidence=evidence):
                review.issues[0].evidence = evidence
                audit = BenchmarkService._review_evidence_audit(
                    review, content, stage="re_review",
                )
                self.assertEqual(audit["issues"][0]["evidence_matched"], expected)
                self.assertEqual(audit["review_report"]["scores"]["overall"], 80)

    def test_review_evidence_audit_fails_closed_on_overlong_matching_quote(self) -> None:
        from app.workflows.schemas import ReviewReport

        content = "甲" * 1001 + "乙"
        review = ReviewReport.model_validate({
            "approved": False,
            "summary": "证据引文超过委员会字段上限",
            "scores": {
                "continuity": 80, "character_consistency": 80,
                "world_consistency": 80, "plot_logic": 80,
                "prose_quality": 80, "pacing": 80, "overall": 80,
            },
            "issues": [{
                "severity": "major", "category": "plot_logic",
                "issue": "需要对照长段落", "evidence": content[:1001],
                "impact": "评审结构上限无法表示该引文",
                "recommendation": "重审并使用合规证据",
            }],
        })
        audit = BenchmarkService._review_evidence_audit(
            review, content, stage="review",
        )

        self.assertTrue(audit["issues"][0]["evidence_matched"])
        self.assertFalse(audit["issues"][0]["evidence_within_limit"])
        self.assertEqual(audit["issues"][0]["evidence_characters"], 1001)
        self.assertEqual(audit["gate_reasons"], ["review_evidence_over_length_limit:0"])

    async def test_persistently_overlong_review_evidence_is_audited_and_fails_closed(self) -> None:
        class OverlongEvidenceProvider(FakeBenchmarkProvider):
            def __init__(self):
                super().__init__()
                self.review_prompts: list[str] = []

            async def complete(self, **kwargs):
                if kwargs["stage"] != "review":
                    return await super().complete(**kwargs)
                self.calls.append(kwargs["stage"])
                self.review_prompts.append(kwargs["prompt"])
                body = kwargs["prompt"].split("CHAPTER_BEGIN\n", 1)[1].split(
                    "\nCHAPTER_END", 1
                )[0]
                payload = {
                    "approved": False,
                    "summary": "需要比较前后两处证据",
                    "scores": {
                        "continuity": 70, "character_consistency": 80,
                        "world_consistency": 80, "plot_logic": 70,
                        "prose_quality": 80, "pacing": 80, "overall": 70,
                    },
                    "issues": [{
                        "severity": "major", "category": "plot_logic",
                        "issue": "长证据超过委员会记录上限",
                        "evidence": body[:BenchmarkService.MAX_REVIEW_EVIDENCE_CHARACTERS + 1],
                        "impact": "finding 无法安全地进入委员会报告",
                        "recommendation": "应该通过一次复审给出有界证据",
                    }],
                    "candidate_facts": [],
                    "story_state_proposal": None,
                }
                return ChatResponse(
                    content=json.dumps(payload, ensure_ascii=False),
                    model=self.model,
                    provider=self.name,
                    usage=TokenUsage(prompt_tokens=100, completion_tokens=100, total_tokens=200),
                )

        provider = OverlongEvidenceProvider()
        report = await BenchmarkService(provider).run([
            BenchmarkScenario("short", "短章节", 1200),
        ])
        sample = report.samples[0]

        self.assertEqual(sample.status, "parse_error")
        self.assertIn("review_evidence_exceeds_schema_limit:1000", sample.error)
        self.assertEqual(provider.calls.count("review"), 2)
        self.assertIn("长度不得超过 1000 字符", provider.review_prompts[1])
        self.assertEqual(len(sample.machine_quality["review_audits"]), 2)
        self.assertTrue(all(
            audit["issues"][0]["evidence_matched"]
            and not audit["issues"][0]["evidence_within_limit"]
            for audit in sample.machine_quality["review_audits"]
        ))
        self.assertFalse(report.writes_performed)

    async def test_invalid_review_quote_blocks_rewrite_and_preserves_report(self) -> None:
        provider = FakeBenchmarkProvider(unlocated_issue_evidence="不存在于本章的伪造引文")
        report = await BenchmarkService(provider).run([
            BenchmarkScenario("short", "短章节", 1200),
        ])
        sample = report.samples[0]
        self.assertEqual(provider.calls, ["draft", "draft", "draft", "review", "review"])
        self.assertEqual(sample.status, "review_required")
        self.assertEqual(sample.draft_content, sample.final_content)
        self.assertIn("review_evidence_not_in_current_content:0", sample.review_required_reasons)
        audit = sample.machine_quality["review_audits"][0]
        self.assertEqual(audit["review_report"]["issues"][0]["evidence"], "不存在于本章的伪造引文")
        self.assertEqual(audit["review_report"]["scores"]["overall"], 85)
        self.assertEqual(len(sample.machine_quality["review_audits"]), 2)
        self.assertFalse(report.writes_performed)

    async def test_re_review_rejects_old_quote_and_has_updated_scene_context(self) -> None:
        class StaleReviewProvider(FakeBenchmarkProvider):
            contexts: list[dict] = []

            async def complete(self, **kwargs):
                response = await super().complete(**kwargs)
                if kwargs["stage"] in {"review", "re_review"}:
                    context = json.loads(kwargs["prompt"].split(
                        "REVIEW_CONTEXT_BEGIN\n", 1,
                    )[1].split("\nREVIEW_CONTEXT_END", 1)[0])
                    self.contexts.append(context)
                if kwargs["stage"] == "re_review":
                    payload = json.loads(response.content)
                    payload["issues"] = [{
                        "severity": "minor", "category": "pacing", "issue": "过期引用",
                        "evidence": "只有旧草稿才有的句子", "impact": "无法核验",
                        "recommendation": "重新审阅当前稿",
                    }]
                    response = response.model_copy(update={"content": json.dumps(payload)})
                return response

        provider = StaleReviewProvider(force_review=True)
        sample = (await BenchmarkService(provider).run([
            BenchmarkScenario("short", "短章节", 1200),
        ])).samples[0]
        self.assertEqual(sample.status, "review_required")
        self.assertIn("review_evidence_not_in_current_content:0", sample.review_required_reasons)
        self.assertEqual([a["stage"] for a in sample.machine_quality["review_audits"]], ["review", "re_review", "re_review"])
        self.assertEqual(len(provider.contexts), 3)
        self.assertNotEqual(
            provider.contexts[0]["actual_non_whitespace_characters"],
            provider.contexts[1]["actual_non_whitespace_characters"],
        )

    async def test_evidence_recheck_repairs_quote_without_overriding_low_scores(self) -> None:
        class RepairingReviewProvider(FakeBenchmarkProvider):
            def __init__(self):
                super().__init__(force_review=True)
                self.review_prompts = []

            async def complete(self, **kwargs):
                response = await super().complete(**kwargs)
                if kwargs["stage"] == "review":
                    self.review_prompts.append(kwargs["prompt"])
                    if len(self.review_prompts) == 1:
                        payload = json.loads(response.content)
                        payload["issues"][0]["evidence"] = "不在当前稿的旧引文"
                        response = response.model_copy(update={"content": json.dumps(payload)})
                return response

        provider = RepairingReviewProvider()
        sample = (await BenchmarkService(provider).run([
            BenchmarkScenario("short", "短章节", 1200),
        ])).samples[0]
        audits = sample.machine_quality["review_audits"]
        self.assertEqual([a["attempt"] for a in audits], [1, 2, 1])
        self.assertTrue(audits[0]["gate_reasons"])
        self.assertEqual(audits[1]["gate_reasons"], [])
        self.assertFalse(audits[1]["review_report"]["approved"])
        self.assertEqual(audits[1]["review_report"]["scores"]["overall"], 60)
        self.assertEqual(audits[0]["content_sha256"], audits[1]["content_sha256"])
        for prompt in provider.review_prompts:
            body = prompt.split("CHAPTER_BEGIN\n", 1)[1].split("\nCHAPTER_END", 1)[0]
            self.assertEqual(body, sample.draft_content)
        self.assertIn("REVIEW_EVIDENCE_RECHECK_BEGIN", provider.review_prompts[1])
        self.assertIn("不能仅为消除引文错误", provider.review_prompts[1])
        self.assertEqual(provider.calls.count("rewrite"), 3)
        self.assertEqual(sample.status, "pass")
        review_metric = next(m for m in sample.stage_metrics if m.stage == "review")
        self.assertEqual(review_metric.calls, 2)
        self.assertEqual(review_metric.total_tokens, 420)

    async def test_evidence_recheck_failures_preserve_first_audit_and_candidate(self) -> None:
        class FailingRecheckProvider(FakeBenchmarkProvider):
            def __init__(self, failure):
                super().__init__(unlocated_issue_evidence="旧稿才有的引文")
                self.failure = failure

            async def complete(self, **kwargs):
                if kwargs["stage"] == "review" and self.calls.count("review") == 1:
                    self.calls.append("review")
                    if self.failure == "provider_error":
                        raise RuntimeError("recheck unavailable")
                    return ChatResponse(content="invalid JSON", model=self.model, provider=self.name)
                return await super().complete(**kwargs)

        for failure in ("provider_error", "parse_error"):
            with self.subTest(failure=failure):
                provider = FailingRecheckProvider(failure)
                sample = (await BenchmarkService(provider).run([
                    BenchmarkScenario("short", "短章节", 1200),
                ])).samples[0]
                self.assertEqual(sample.status, failure)
                self.assertEqual(sample.final_content, sample.draft_content)
                self.assertEqual(provider.calls.count("review"), 2)
                self.assertNotIn("rewrite", provider.calls)
                self.assertEqual(len(sample.machine_quality["review_audits"]), 1)
                self.assertTrue(sample.machine_quality["review_audits"][0]["gate_reasons"])
                metric = sample.stage_metrics[-1]
                self.assertEqual(metric.calls, 2)
                self.assertEqual(metric.failed_calls, 1 if failure == "provider_error" else 0)

    async def test_comparison_evidence_retry_preserves_context_and_verdict(self) -> None:
        # Both end quotations exist, but joining them skips the intervening action.
        first = "她选择亮出木牌。"
        middle = "守卫看过木牌，转身去查下一堆货。"
        last = "她决定瞒住来源。"
        content = "\n\n".join((first, middle, last))
        payload = {
            "approved": False, "summary": "需要复核人物选择",
            "scores": dict.fromkeys((
                "continuity", "character_consistency", "world_consistency",
                "plot_logic", "prose_quality", "pacing", "overall",
            ), 60),
            "issues": [
                {"issue_id": "local", "severity": "moderate", "category": "pacing",
                 "issue": "局部停顿", "evidence": middle,
                 "impact": "影响推进", "recommendation": "复核节奏"},
                {"issue_id": "comparison", "severity": "major", "category": "plot_logic",
                 "issue": "两次选择需要复核", "evidence": first + "\n\n" + last,
                 "impact": "影响人物动机", "recommendation": "复核两次行动的关系"},
            ],
        }
        original = json.dumps(payload, ensure_ascii=False)
        payload["issues"][1]["evidence"] = content
        repaired = json.dumps(payload, ensure_ascii=False)
        for stage in ("review", "re_review"):
            with self.subTest(stage=stage):
                provider = SequenceBenchmarkProvider([original, repaired])
                service = BenchmarkService(provider)
                prompt = service._review_prompt(content, 1)
                responses, audits = [], []
                review = await service._review_with_evidence_retry(
                    stage=stage, prompt=prompt, content=content, chapter_number=1,
                    responses=responses, audits=audits,
                )
                self.assertFalse(review.approved)
                self.assertEqual(review.scores.overall, 60)
                self.assertEqual([i.issue_id for i in review.issues], ["local", "comparison"])
                self.assertEqual(audits[0]["gate_reasons"], ["review_evidence_not_in_current_content:1"])
                self.assertEqual(audits[1]["gate_reasons"], [])
                self.assertEqual(audits[0]["content_sha256"], audits[1]["content_sha256"])
                feedback = provider.prompts[1].split("REVIEW_EVIDENCE_RECHECK_BEGIN\n", 1)[1]
                retry_context = json.loads(feedback.splitlines()[-2])
                self.assertEqual(retry_context["invalid_issue_indices"], [1])
                self.assertEqual(retry_context["previous_review"], audits[0]["review_report"])
                self.assertEqual(retry_context["content_sha256"], audits[0]["content_sha256"])
                source_context = retry_context["source_context"][0]
                self.assertEqual(source_context["continuous_source_excerpt"], content)
                self.assertTrue(source_context["fragment_order_matches_content"])
                self.assertIn("中间隔有未引用内容", feedback)
                self.assertIn(service.REVIEW_EVIDENCE_RECHECK_VERSION, feedback)
                self.assertIn("不能把后文反应当成前文动机", feedback)
                self.assertIn("保留问题并明确说明取证未完成", feedback)
                for audit, request in zip(audits, provider.prompts, strict=True):
                    self.assertEqual(audit["request_prompt_sha256"], hashlib.sha256(request.encode()).hexdigest())
                    self.assertEqual(audit["review_evidence_recheck_version"], service.REVIEW_EVIDENCE_RECHECK_VERSION)
                    body = request.split("CHAPTER_BEGIN\n", 1)[1].split("\nCHAPTER_END", 1)[0]
                    self.assertEqual(body, content)

    async def test_unresolved_comparison_evidence_stops_after_one_retry(self) -> None:
        class ComparisonReviewProvider(FakeBenchmarkProvider):
            def __init__(self, target_stage, failure):
                super().__init__(force_review=True)
                self.target_stage, self.failure = target_stage, failure

            async def complete(self, **kwargs):
                response = await super().complete(**kwargs)
                if kwargs["stage"] != self.target_stage:
                    return response
                body = kwargs["prompt"].split("CHAPTER_BEGIN\n", 1)[1].split("\nCHAPTER_END", 1)[0]
                first, last = body[:24], body[-24:]
                evidence = first + "\n\n" + last
                if self.failure == "reversed":
                    evidence = last + "\n\n" + first
                elif self.failure == "unresolved" and self.calls.count(self.target_stage) == 2:
                    # Keep the unresolved evidence; do not invent a quote or drop the issue.
                    evidence = first + "\n\n" + last
                payload = json.loads(response.content)
                payload["issues"] = [{
                    "issue_id": "comparison", "severity": "major", "category": "plot_logic",
                    "issue": "比较两处行动", "evidence": evidence,
                    "impact": "待核验", "recommendation": "重新取证",
                }]
                # Even a high-scoring approved report cannot bypass the evidence gate.
                payload["approved"] = self.failure != "unresolved"
                if self.failure == "unresolved":
                    payload["summary"] = "连续取证未完成，保留原问题等待复核"
                payload["scores"] = dict.fromkeys(payload["scores"], 95)
                return response.model_copy(update={"content": json.dumps(payload)})

        for stage in ("review", "re_review"):
            for failure in ("stitched", "reversed", "unresolved"):
                with self.subTest(stage=stage, failure=failure):
                    provider = ComparisonReviewProvider(stage, failure)
                    report = await BenchmarkService(provider).run([
                        BenchmarkScenario("short", "短章节", 1200),
                    ])
                    sample = report.samples[0]
                    self.assertEqual(sample.status, "review_required")
                    self.assertEqual(provider.calls.count(stage), 2)
                    audits = [a for a in sample.machine_quality["review_audits"] if a["stage"] == stage]
                    self.assertEqual(len(audits), 2)
                    for audit in audits:
                        self.assertEqual(audit["gate_reasons"], ["review_evidence_not_in_current_content:0"])
                        self.assertEqual(audit["review_report"]["issues"][0]["issue_id"], "comparison")
                    if stage == "review":
                        self.assertNotIn("rewrite", provider.calls)
                        self.assertEqual(sample.final_content, sample.draft_content)
                    else:
                        self.assertEqual(provider.calls.count("rewrite"), 3)
                    self.assertFalse(report.writes_performed)

    def test_evidence_source_context_requires_unique_fragments_and_preserves_order(self) -> None:
        from app.workflows.schemas import ReviewReport

        content = "先看木牌。\n\n守卫转身，留下脚印。\n\n再收木牌。"
        review = ReviewReport.model_validate({
            "approved": False, "summary": "待核验",
            "scores": dict.fromkeys((
                "continuity", "character_consistency", "world_consistency",
                "plot_logic", "prose_quality", "pacing", "overall",
            ), 60),
            "issues": [{
                "severity": "major", "category": "plot_logic", "issue": "比较",
                "evidence": "再收木牌。\n\n先看木牌。", "impact": "待核验",
                "recommendation": "核对时序",
            }],
        })
        context = BenchmarkService._review_evidence_source_context(review, content, [0])[0]
        self.assertFalse(context["fragment_order_matches_content"])
        self.assertEqual(context["continuous_source_excerpt"], content)
        self.assertEqual(content[context["source_start_offset"]:context["source_end_offset"]], content)
        for source in (content + "先看木牌。", content.replace("先看木牌。", "别的正文。")):
            self.assertEqual(BenchmarkService._review_evidence_source_context(review, source, [0]), [])
        with patch.object(BenchmarkService, "MAX_REVIEW_EVIDENCE_CONTEXT_CHARACTERS", 8):
            bounded = BenchmarkService._review_evidence_source_context(review, content, [0])[0]
            self.assertNotIn("continuous_source_excerpt", bounded)
            self.assertFalse(bounded["fragment_order_matches_content"])
        # The helper must not rewrite the failed report or make its quote pass.
        audit = BenchmarkService._review_evidence_audit(review, content, stage="review")
        self.assertEqual(audit["gate_reasons"], ["review_evidence_not_in_current_content:0"])

    def test_review_prompt_contains_plan_and_actual_scene_lengths(self) -> None:
        plan, scene_plan = build_chapter_fixture(1200)
        scene_contents = ["甲" * 800, "乙" * 800, "丙" * 800]
        content = "\n\n".join(scene_contents)
        prompt = BenchmarkService(FakeBenchmarkProvider())._review_prompt(
            content, plan.chapter_number, plan=plan,
            scene_plan=scene_plan, scene_contents=scene_contents,
        )
        self.assertIn("REVIEW_CONTEXT_BEGIN", prompt)
        context = json.loads(
            prompt.split("REVIEW_CONTEXT_BEGIN\n", 1)[1].split(
                "\nREVIEW_CONTEXT_END", 1,
            )[0]
        )
        self.assertEqual(
            context["chapter_plan"]["opening_state"],
            "沈璃只知道铜铃失踪，尚不确定林昭是否可信。",
        )
        self.assertEqual(context["scenes"][0]["actual_non_whitespace_characters"], 800)
        self.assertEqual(context["scenes"][0]["scene_contract"]["target_word_count"], 400)
        self.assertIn("角色自述可解释物件来历，不能自动证明其真实", prompt)
        with self.assertRaisesRegex(ValueError, "do not match"):
            BenchmarkService(FakeBenchmarkProvider())._review_prompt(
                content, plan.chapter_number, plan=plan,
                scene_plan=scene_plan, scene_contents=["错"] * 3,
            )

    def test_frozen_review_scene_recovery_uses_exact_hashes(self) -> None:
        from scripts.recheck_benchmark_review import recover_scenes

        scenes = ["第一场。\n\n仍是第一场。", "第二场。", "第三场。"]
        content = "\n\n".join(scenes)
        hashes = [hashlib.sha256(body.encode()).hexdigest() for body in scenes]
        self.assertEqual(recover_scenes(content, hashes), scenes)
        for changed_content, changed_hashes in (
            (content + "\n\n未审核尾段。", hashes),
            (content.replace("第一场", "改动正文"), hashes),
            (content, list(reversed(hashes))),
        ):
            with self.subTest(content=changed_content), self.assertRaises(ValueError):
                recover_scenes(changed_content, changed_hashes)

    async def test_frozen_review_preflight_rejects_overwrite_before_provider(self) -> None:
        from scripts.recheck_benchmark_review import recheck

        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source.json"
            source.write_text("preserved evidence", encoding="utf-8")
            with patch("scripts.recheck_benchmark_review.DeepSeekProvider") as provider:
                with self.assertRaisesRegex(ValueError, "output already exists"):
                    await recheck(source, source, "mystery")
                provider.assert_not_called()
            self.assertEqual(source.read_text(encoding="utf-8"), "preserved evidence")

    async def test_frozen_review_replay_recomputes_committee_without_provider(self) -> None:
        from scripts.recheck_benchmark_review import recheck

        report = await BenchmarkService(FakeBenchmarkProvider()).run([
            BenchmarkScenario("medium", "中章节", 2400),
        ])
        sample = report.samples[0]
        # Use report-generated candidates and exact stored scene content hashes.
        from scripts.recheck_benchmark_review import recover_scenes
        scenes = recover_scenes(
            sample.final_content, [item.content_hash for item in sample.scene_validations],
        )
        evidence = scenes[0].split("。", 1)[0] + "。"
        payload = {
            "approved": False, "summary": "存在可核验问题",
            "scores": {
                "continuity": 60, "character_consistency": 60,
                "world_consistency": 60, "plot_logic": 60,
                "prose_quality": 60, "pacing": 60, "overall": 60,
            },
            "issues": [{
                "severity": "major", "category": "plot_logic", "issue": "需要复核",
                "evidence": evidence, "impact": "逻辑风险", "recommendation": "复核因果",
            }],
            "candidate_facts": [], "story_state_proposal": None,
        }
        response = ChatResponse(
            content=json.dumps(payload, ensure_ascii=False), model="replay-model",
            provider="deepseek", usage=TokenUsage(prompt_tokens=10, completion_tokens=10, total_tokens=20),
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source.json"
            recorded = root / "recorded.json"
            output = root / "replayed.json"
            source.write_text(report.model_dump_json(), encoding="utf-8")
            recorded.write_text(json.dumps({
                "schema_version": "benchmark_review_recheck_v1",
                "source_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
                "content_sha256": hashlib.sha256(sample.final_content.encode()).hexdigest(),
                "sample_id": sample.sample_id, "provider": "deepseek", "model": "replay-model",
                "responses": [response.model_dump(mode="json")],
            }), encoding="utf-8")
            with patch("scripts.recheck_benchmark_review.DeepSeekProvider") as provider:
                result = await recheck(source, output, "mystery", recorded)
                provider.assert_not_called()
            replay = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(result["status"], "review_required")
            self.assertEqual(replay["new_provider_calls"], 0)
            self.assertTrue(replay["offline_replay"])
            self.assertEqual(replay["review"]["scores"]["overall"], 60)
            self.assertEqual(replay["quality_vector"]["overall"], 60)
            self.assertTrue(replay["review_required_reasons"])
            self.assertIn("MODEL-001", replay["review_required_reasons"])
            self.assertEqual(replay["review_audits"][0]["gate_reasons"], [])
            self.assertEqual(replay["review_evidence_recheck_version"], BenchmarkService.REVIEW_EVIDENCE_RECHECK_VERSION)
            self.assertFalse(replay["persisted"])
            self.assertFalse(replay["writes_performed"])

    async def test_frozen_review_can_resume_openai_without_regenerating_prose(self) -> None:
        from types import SimpleNamespace
        from scripts.recheck_benchmark_review import recheck

        report = await BenchmarkService(FakeBenchmarkProvider()).run([
            BenchmarkScenario("short", "短章节", 1200),
        ])
        # Reproduce a completed draft whose review was interrupted by networking.
        report.samples[0].status = "provider_error"
        report.samples[0].error = "Connection error."
        report.samples[0].quality_vector = None
        report.samples[0].committee_report = None
        report.samples[0].machine_quality = {}
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source.json"
            source.write_text(report.model_dump_json(), encoding="utf-8")
            original = source.read_bytes()
            for interrupted in (False, True):
                with self.subTest(interrupted=interrupted):
                    provider = FakeBenchmarkProvider()
                    provider.name = "openai"
                    provider.model = "deepseek-v4.1-flash"
                    client = SimpleNamespace(close=AsyncMock())
                    client.with_options = Mock(return_value=client)
                    provider._provider = SimpleNamespace(
                        client=client, name="openai", model="deepseek-v4.1-flash",
                    )
                    if interrupted:
                        provider.complete = AsyncMock(side_effect=RuntimeError("Connection error."))
                    output = Path(directory) / f"review-{interrupted}.json"
                    with patch("scripts.recheck_benchmark_review._build_chat_provider", return_value=provider) as factory:
                        result = await recheck(
                            source, output, "mystery", provider_name="openai",
                            model_override="deepseek-v4.1-flash",
                        )
                    factory.assert_called_once_with("openai", "deepseek-v4.1-flash")
                    client.with_options.assert_called_once_with(timeout=180, max_retries=0)
                    client.close.assert_awaited_once()
                    self.assertEqual(result["status"], "provider_error" if interrupted else "pass")
                    self.assertEqual(result["new_provider_calls"], 1)
                    self.assertEqual(source.read_bytes(), original)
                    artifact = json.loads(output.read_text(encoding="utf-8"))
                    self.assertEqual(artifact["provider"], "openai")
                    self.assertFalse(artifact["prose_regenerated"])
                    self.assertFalse(artifact["writes_performed"])
                    self.assertEqual(artifact["content_sha256"], hashlib.sha256(report.samples[0].final_content.encode()).hexdigest())
                    if not interrupted:
                        self.assertEqual(provider.calls, ["re_review"])

    async def test_frozen_review_offline_rejects_provider_override_before_factory(self) -> None:
        from scripts.recheck_benchmark_review import recheck

        with patch("scripts.recheck_benchmark_review._build_chat_provider") as factory:
            with self.assertRaisesRegex(ValueError, "offline replay cannot"):
                await recheck(Path("source.json"), Path("output.json"), "mystery", Path("recorded.json"), provider_name="openai")
            factory.assert_not_called()

    async def test_frozen_review_replay_rejects_mismatched_source_before_provider(self) -> None:
        from scripts.recheck_benchmark_review import recheck

        report = await BenchmarkService(FakeBenchmarkProvider()).run([
            BenchmarkScenario("short", "短章节", 1200),
        ])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source.json"
            replay = root / "replay.json"
            source.write_text(report.model_dump_json(), encoding="utf-8")
            replay.write_text(json.dumps({
                "schema_version": "benchmark_review_recheck_v1",
                "source_sha256": "0" * 64,
            }), encoding="utf-8")
            with patch("scripts.recheck_benchmark_review.DeepSeekProvider") as provider:
                with self.assertRaisesRegex(ValueError, "does not match frozen source"):
                    await recheck(source, root / "output.json", "mystery", replay)
                provider.assert_not_called()

    async def test_naturalness_guidance_covers_all_benchmark_stages_and_is_audited(self) -> None:
        plan, scene_plan = build_chapter_fixture(1200)
        scene = scene_plan.scenes[0]
        service = BenchmarkService(FakeBenchmarkProvider())
        for prompt in (
            service._draft_prompt(plan, scene),
            service._continuation_prompt(plan, scene, "现有正文", 200),
            service._rewrite_prompt(plan, scene, "待修正文", ["表达生硬"]),
        ):
            with self.subTest(stage=prompt[:20]):
                self.assertIn(prose_naturalness_contract(), prompt)
                self.assertIn("CONTRACT_REQUIRED_TERMS", prompt)
                self.assertIn("不得新增事实、情节或人物知识", prompt)
        self.assertIn(
            prose_naturalness_contract(review=True),
            service._review_prompt("待审正文", 1),
        )
        report = await service.run([BenchmarkScenario("short", "短章节", 1200)])
        self.assertEqual(report.metadata["prose_naturalness_version"], PROSE_NATURALNESS_VERSION)
        self.assertEqual(
            report.metadata["prose_naturalness_sha256"],
            hashlib.sha256(prose_naturalness_contract().encode("utf-8")).hexdigest(),
        )
        self.assertEqual(report.samples[0].status, "pass")
        self.assertFalse(report.writes_performed)
        self.assertIsNone(report.samples[0].human_rating)

    async def test_continuation_prompt_exposes_only_bounded_ending_context(self) -> None:
        plan, scene_plan = build_chapter_fixture(1200)
        contract = scene_plan.scenes[0]
        existing = "".join(
            f"历史段落{i:03d}记录不同的已发生动作与结果。"
            for i in range(60)
        )

        prompt = BenchmarkService._continuation_prompt(
            plan,
            contract,
            existing,
            200,
            continuation_call=3,
            maximum_calls=5,
        )

        ending = existing[-BenchmarkService.CONTINUATION_ENDING_CONTEXT_CHARACTERS :]
        self.assertNotIn(existing, prompt)
        self.assertIn(ending, prompt)
        self.assertNotIn(existing[:200], prompt)
        self.assertIn("CONTINUATION_CALL=3/5", prompt)
        self.assertIn("CURRENT_SCENE_SHA256=", prompt)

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
        self.assertEqual(report.metadata["report_version"], "chapter_quality_v3")
        self.assertEqual(
            report.metadata["scene_length_target_guidance_version"],
            "scene_target_near_v1",
        )
        self.assertEqual(report.aggregate.average_total_tokens, 750.0)
        self.assertTrue(sample.machine_quality["repetition_gate_passed"])
        self.assertEqual(sample.machine_quality["continuation_repetition_rejections"], 0)
        self.assertEqual(report.metadata["repetition_min_characters"], 80)
        self.assertEqual(
            report.metadata["continuation_repetition_policy"],
            "reject_and_reprompt",
        )

    async def test_direct_deepseek_scene_budget_and_proxy_budget_remain_distinct(self) -> None:
        class BudgetProvider(FakeBenchmarkProvider):
            def __init__(self, name):
                super().__init__()
                self.name = name
                self.budgets = []

            async def complete(self, **kwargs):
                self.budgets.append((kwargs["stage"], kwargs["max_tokens"]))
                return await super().complete(**kwargs)

        for name, model in (
            ("deepseek", "deepseek-chat"),
            ("openai", "deepseek-v4.1-flash"),
            ("openai", "deepseek/DeepSeek-V4.1-Flash"),
            ("openai_compatible", "deepseek-v4.1-flash"),
            ("openai", "gpt-compatible-model"),
            ("qwen_local", "qwen3:8b"),
            ("qwen_local", "deepseek-distill-local"),
        ):
            with self.subTest(provider=name, model=model):
                provider = BudgetProvider(name)
                provider.model = model
                report = await BenchmarkService(provider).run([
                    BenchmarkScenario("medium", "中章节", 2400),
                ])
                self.assertEqual(report.samples[0].status, "pass")
                drafts = [budget for stage, budget in provider.budgets if stage == "draft"]
                deepseek_budget = name == "deepseek" or (
                    name in {"openai", "openai_compatible"}
                    and "deepseek" in model.lower()
                )
                self.assertEqual(drafts, [12000] * 3 if deepseek_budget else [2400] * 3)
                self.assertEqual(report.metadata["deepseek_token_budget_applied"], deepseek_budget)
                self.assertEqual(provider.budgets[-1], ("review", 6000 if deepseek_budget else 3000))
                self.assertFalse(report.writes_performed)

    async def test_direct_deepseek_rewrite_budget_matches_production_floor(self) -> None:
        class RewriteBudgetProvider(FakeBenchmarkProvider):
            def __init__(self):
                super().__init__(force_review=True)
                self.name = "deepseek"
                self.budgets = []

            async def complete(self, **kwargs):
                self.budgets.append((kwargs["stage"], kwargs["max_tokens"]))
                return await super().complete(**kwargs)

        provider = RewriteBudgetProvider()
        report = await BenchmarkService(provider).run([
            BenchmarkScenario("short", "短章节", 1200),
        ])
        self.assertEqual(report.samples[0].status, "pass")
        self.assertIn(("rewrite", 40000), provider.budgets)
        self.assertFalse(report.writes_performed)

    async def test_deepseek_review_evidence_retry_has_bounded_budget(self) -> None:
        class ReviewBudgetProvider(FakeBenchmarkProvider):
            name = "openai"
            model = "deepseek-v4.1-flash"

            def __init__(self):
                super().__init__(unlocated_issue_evidence="不存在于候选正文中的引文")
                self.budgets = []

            async def complete(self, **kwargs):
                self.budgets.append((kwargs["stage"], kwargs["max_tokens"]))
                return await super().complete(**kwargs)

        provider = ReviewBudgetProvider()
        report = await BenchmarkService(provider).run([
            BenchmarkScenario("short", "短章节", 1200),
        ])
        sample = report.samples[0]
        self.assertEqual(sample.status, "review_required")
        self.assertEqual(provider.budgets[-2:], [("review", 6000), ("review", 8000)])
        self.assertEqual(provider.calls, ["draft", "draft", "draft", "review", "review"])
        self.assertEqual([audit["requested_max_tokens"] for audit in sample.machine_quality["review_audits"]], [6000, 8000])
        self.assertFalse(sample.writes_performed)

    async def test_empty_prose_stops_before_review_and_preserves_usage(self) -> None:
        class EmptyProvider(FakeBenchmarkProvider):
            async def complete(self, **kwargs):
                self.calls.append(kwargs["stage"])
                return ChatResponse(
                    content="  \n", model=self.model, provider=self.name,
                    finish_reason="length",
                    usage=TokenUsage(prompt_tokens=100, completion_tokens=2400, total_tokens=2500),
                )

        provider = EmptyProvider()
        report = await BenchmarkService(provider).run([BenchmarkScenario("medium", "中章节", 2400)])
        sample = report.samples[0]
        self.assertEqual(provider.calls, ["draft"])
        self.assertEqual(sample.status, "provider_error")
        self.assertIn("empty_prose_response", sample.error)
        self.assertIn("finish_reason=length", sample.error)
        self.assertEqual(sample.stage_metrics[0].total_tokens, 2500)
        self.assertIsNone(sample.quality_vector)
        self.assertFalse(report.writes_performed)

    async def test_deepseek_empty_length_response_gets_one_bounded_scene_retry(self) -> None:
        class DeepSeekRetryProvider:
            name = "deepseek"
            model = "deepseek-flash"

            def __init__(self):
                self.budgets: list[int] = []
                self.prompts: list[str] = []

            async def complete(
                self, *, stage, prompt, max_tokens, temperature, reasoning_effort
            ):
                self.budgets.append(max_tokens)
                self.prompts.append(prompt)
                if len(self.budgets) == 1:
                    return ChatResponse(
                        content="", model=self.model, provider=self.name,
                        finish_reason="length",
                    )
                return ChatResponse(
                    content=body, model=self.model, provider=self.name,
                    finish_reason="stop",
                )

        plan, scene_plan = build_chapter_fixture(1200)
        contract = scene_plan.scenes[0]
        body = "".join(
            f"第{index:03d}次核对北门卷宗后，沈璃追问守卫并记下新的线索。"
            for index in range(1, 80)
        )

        provider = DeepSeekRetryProvider()
        service = BenchmarkService(provider)
        content, responses, error, _ = await service._complete_scene(
            stage="draft",
            plan=plan,
            contract=contract,
            initial_prompt=service._draft_prompt(plan, contract),
        )

        self.assertEqual(error, "")
        self.assertEqual(content, body)
        self.assertEqual(len(responses), 2)
        self.assertEqual(provider.budgets, [12000, 24000])
        self.assertIn("PREVIOUS_EMPTY_LENGTH_RESPONSE=", provider.prompts[1])

    async def test_deepseek_empty_length_retry_still_fails_closed_after_one_retry(self) -> None:
        class EmptyDeepSeekProvider(FakeBenchmarkProvider):
            name = "deepseek"
            model = "deepseek-flash"

            def __init__(self):
                super().__init__()
                self.budgets: list[int] = []

            async def complete(self, **kwargs):
                self.budgets.append(kwargs["max_tokens"])
                self.calls.append(kwargs["stage"])
                return ChatResponse(
                    content="", model=self.model, provider=self.name,
                    finish_reason="length",
                    usage=TokenUsage(prompt_tokens=100, completion_tokens=12000, total_tokens=12100),
                )

        provider = EmptyDeepSeekProvider()
        report = await BenchmarkService(provider).run([
            BenchmarkScenario("medium", "中章节", 2400),
        ])
        sample = report.samples[0]

        self.assertEqual(sample.status, "provider_error")
        self.assertEqual(provider.budgets, [12000, 24000])
        self.assertIn("max_tokens=24000", sample.error)
        self.assertEqual(sample.stage_metrics[0].successful_calls, 2)
        self.assertEqual(sample.stage_metrics[0].failed_calls, 1)
        self.assertFalse(report.writes_performed)

    async def test_provider_failure_keeps_partial_candidate_without_review(self) -> None:
        class InterruptedProvider(FakeBenchmarkProvider):
            async def complete(self, **kwargs):
                if self.calls:
                    self.calls.append(kwargs["stage"])
                    raise RuntimeError("interrupted")
                return await super().complete(**kwargs)

        provider = InterruptedProvider()
        report = await BenchmarkService(provider).run([BenchmarkScenario("medium", "中章节", 2400)])
        sample = report.samples[0]
        self.assertEqual(provider.calls, ["draft", "draft"])
        self.assertEqual(sample.status, "provider_error")
        self.assertIn("沈璃走进旧码头", sample.draft_content)
        self.assertEqual(sample.draft_content, sample.final_content)
        self.assertGreater(sample.stage_metrics[0].content_characters, 0)
        self.assertFalse(report.writes_performed)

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

    async def test_full_scene_repetition_is_rejected_and_bounded(self) -> None:
        provider = FakeBenchmarkProvider(repeat_output=True)
        report = await BenchmarkService(provider).run([
            BenchmarkScenario("short", "短章节", 1200),
        ])
        sample = report.samples[0]
        self.assertEqual(sample.status, "review_required")
        self.assertTrue(sample.machine_quality["repetition_gate_passed"])
        self.assertFalse(sample.machine_quality["target_length_gate_passed"])
        maximum_calls = (
            BenchmarkService.MAX_SCENE_COMPLETION_CALLS
            + BenchmarkService.MAX_REPETITION_COMPENSATION_CALLS
        )
        self.assertEqual(
            sample.machine_quality["full_scene_repetition_rejections"],
            maximum_calls * 3 * 3,
        )
        self.assertEqual(sample.stage_metrics[0].calls, 15)
        self.assertEqual(sample.stage_metrics[2].calls, 30)

    async def test_exact_repetition_remains_a_final_fail_closed_gate(self) -> None:
        _, scene_plan = build_chapter_fixture(1200)
        repeated = "".join(
            f"重复门禁段落{i:03d}包含独立编号但整个片段稍后会被原样复制。"
            for i in range(12)
        )
        reasons = BenchmarkService._repetition_gate_reasons(
            scene_plan,
            [repeated + repeated, "独立第二场", "独立第三场"],
        )

        self.assertTrue(
            any(item.startswith("intra_scene_repetition:") for item in reasons)
        )

    async def test_adjacent_repeated_state_anchors_are_detected(self) -> None:
        _, scene_plan = build_chapter_fixture(2400, "mystery")
        contents = [
            "独立场景，没有重复状态。",
            (
                "沈璃退到石墙边，背抵着冷砖。林昭站在她半步外，货签在他指间轻轻磕了一下。"
                "她没有看他，只感觉袖中的油纸还在。\n\n"
                "守卫把班次簿夹回腋下，转身去掀下一辆车的油布。铁栅外的海风贴着石墙钻进来，"
                "灯焰缩成一条细线。沈璃背抵冷砖，袖中的油纸还硌着腕骨。她没看林昭，却知道"
                "他在等她先开口。"
            ),
            "独立场景，没有重复状态。",
        ]

        reasons = BenchmarkService._semantic_state_repetition_reasons(
            scene_plan,
            contents,
        )

        self.assertEqual(len(reasons), 1)
        self.assertIn("semantic_state_repetition:", reasons[0])
        self.assertIn("anchors=2", reasons[0])

    async def test_repeated_state_with_new_action_is_not_flagged(self) -> None:
        _, scene_plan = build_chapter_fixture(2400, "mystery")
        contents = [
            "独立场景。",
            (
                "沈璃退到石墙边，背抵着冷砖，袖中的油纸还在。\n\n"
                "她背抵冷砖，袖中的油纸硌着腕骨。她推开铁栅，叫住守卫，拿出货签。"
            ),
            "独立场景。",
        ]

        reasons = BenchmarkService._semantic_state_repetition_reasons(
            scene_plan,
            contents,
        )

        self.assertEqual(reasons, [])

    async def test_unrelated_or_cross_scene_state_is_not_flagged(self) -> None:
        _, scene_plan = build_chapter_fixture(2400, "mystery")
        contents = [
            "沈璃背抵着冷砖，袖中的油纸还在。",
            "她走到雨棚下，打开纸条，读出新的班次。",
            "林昭背抵着冷砖，袖中的油纸还在。",
        ]

        reasons = BenchmarkService._semantic_state_repetition_reasons(
            scene_plan,
            contents,
        )

        self.assertEqual(reasons, [])

    async def test_repeated_full_candidate_is_rejected_before_acceptance(self) -> None:
        plan, scene_plan = build_chapter_fixture(1200)
        contract = scene_plan.scenes[0]
        repeated = "".join(
            f"被拒候选{i:03d}沿用不同编号构成一个完整但会复制的段落。"
            for i in range(12)
        )
        fresh = "".join(
            f"新候选{i:03d}让沈璃围绕铜铃和暗号采取不同动作并取得结果。"
            for i in range(20)
        )
        provider = SequenceBenchmarkProvider([repeated + repeated, fresh])
        service = BenchmarkService(provider)

        content, responses, error, rejections = await service._complete_scene(
            stage="draft",
            plan=plan,
            contract=contract,
            initial_prompt=service._draft_prompt(plan, contract),
        )

        self.assertEqual(error, "")
        self.assertEqual(len(responses), 2)
        self.assertEqual(len(rejections), 1)
        self.assertEqual(rejections[0]["rejection_scope"], "full_scene")
        self.assertEqual(content, fresh)
        self.assertNotIn(repeated, content)
        self.assertIn("PREVIOUS_FULL_SCENE_REJECTION=", provider.prompts[1])

    async def test_unchanged_rewrite_is_rejected_before_acceptance(self) -> None:
        plan, scene_plan = build_chapter_fixture(1200)
        contract = scene_plan.scenes[0]
        source = "".join(
            f"原稿{i:03d}让沈璃核对旧码头的铜铃与暗号并持续推进调查。"
            for i in range(20)
        )
        revised = "".join(
            f"修订稿{i:03d}让沈璃围绕铜铃与暗号采取新行动并承担后果。"
            for i in range(20)
        )
        provider = SequenceBenchmarkProvider([source, revised])
        service = BenchmarkService(provider)

        content, responses, error, rejections = await service._complete_scene(
            stage="rewrite",
            plan=plan,
            contract=contract,
            initial_prompt=service._rewrite_prompt(
                plan,
                contract,
                source,
                ["scene_contract:required_state_change_missing"],
            ),
            must_differ_from=source,
        )

        self.assertEqual(error, "")
        self.assertEqual(len(responses), 2)
        self.assertEqual(content, revised)
        self.assertEqual(rejections[0]["rejection_reason"], "unchanged_rewrite")
        self.assertIn(
            "PREVIOUS_FULL_SCENE_REJECTION=unchanged_rewrite:",
            provider.prompts[1],
        )

    def test_rewrite_prompt_carries_deterministic_length_deficit(self) -> None:
        plan, scene_plan = build_chapter_fixture(1200)
        contract = scene_plan.scenes[0]
        content = "沈璃站在门边，手里握着铜铃。"
        service = BenchmarkService(SequenceBenchmarkProvider([]))

        prompt = service._rewrite_prompt(
            plan,
            contract,
            content,
            ["scene_length_below_target"],
        )

        expected_minimum = int(contract.target_word_count * service.LENGTH_TARGET_RATIO)
        expected_source = service._content_characters(content)
        self.assertIn(
            f'"minimum_non_whitespace_characters": {expected_minimum}',
            prompt,
        )
        self.assertIn(
            f'"source_non_whitespace_characters": {expected_source}',
            prompt,
        )
        self.assertIn(
            f'"required_net_additional_characters": {expected_minimum - expected_source}',
            prompt,
        )
        self.assertIn("原场景低于确定性最低长度", prompt)

    async def test_duplicate_continuation_is_rejected_and_changes_next_prompt(self) -> None:
        plan, scene_plan = build_chapter_fixture(1200)
        contract = scene_plan.scenes[0]
        initial = "".join(
            f"旧线索{i:03d}指向不同门牌，沈璃逐项核对后继续向前。"
            for i in range(12)
        )
        fresh = "".join(
            f"新行动{i:03d}改变现场局势，守卫随即给出不同回应。"
            for i in range(20)
        )
        provider = SequenceBenchmarkProvider([initial, initial, initial, fresh])
        service = BenchmarkService(provider)

        content, responses, error, rejections = await service._complete_scene(
            stage="draft",
            plan=plan,
            contract=contract,
            initial_prompt=service._draft_prompt(plan, contract),
        )

        self.assertEqual(error, "")
        self.assertEqual(len(responses), 4)
        self.assertEqual(len(rejections), 2)
        self.assertTrue(
            all(item["rejection_scope"] == "continuation" for item in rejections)
        )
        self.assertGreaterEqual(
            int(rejections[0]["character_count"]),
            service.REPETITION_MIN_CHARACTERS,
        )
        self.assertTrue(all(item["compensation_granted"] for item in rejections))
        self.assertEqual(content.count(initial), 1)
        self.assertIn(fresh, content)
        self.assertIn(
            "PREVIOUS_CONTINUATION_REJECTION=exact_repetition:",
            provider.prompts[3],
        )

    async def test_repetition_compensation_is_bounded(self) -> None:
        plan, scene_plan = build_chapter_fixture(1200)
        contract = scene_plan.scenes[0]
        initial = "".join(
            f"边界线索{i:03d}只用于验证有界调用，角色继续观察现场。"
            for i in range(12)
        )
        provider = SequenceBenchmarkProvider([initial] * 10)
        service = BenchmarkService(provider)

        content, responses, error, rejections = await service._complete_scene(
            stage="draft",
            plan=plan,
            contract=contract,
            initial_prompt=service._draft_prompt(plan, contract),
        )

        self.assertEqual(error, "")
        self.assertEqual(
            len(responses),
            service.MAX_SCENE_COMPLETION_CALLS
            + service.MAX_REPETITION_COMPENSATION_CALLS,
        )
        self.assertEqual(content, initial)
        self.assertEqual(len(rejections), len(responses) - 1)
        self.assertEqual(
            sum(bool(item["compensation_granted"]) for item in rejections),
            service.MAX_REPETITION_COMPENSATION_CALLS,
        )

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
        self.assertEqual(provider.reasoning_efforts, [
            "medium", "medium", "medium", "none",
            "medium", "medium", "medium", "none",
        ])
        self.assertEqual(
            [item.stage for item in report.samples[0].stage_metrics],
            ["draft", "review", "rewrite", "re_review"],
        )
        self.assertEqual(
            report.samples[0].machine_quality["rewrite_scope_applied"],
            "chapter",
        )

    async def test_scene_scoped_failure_preserves_unaffected_scenes(self) -> None:
        provider = FakeBenchmarkProvider(invalid_arrival_draft=True)
        report = await BenchmarkService(provider).run([
            BenchmarkScenario("short", "短章节", 1200),
        ])
        sample = report.samples[0]
        _, scene_plan = build_chapter_fixture(1200)
        arrival_id = scene_plan.scenes[0].scene_id

        self.assertEqual(sample.status, "pass")
        self.assertEqual(provider.calls, [
            "draft", "draft", "draft", "review", "rewrite", "re_review",
        ])
        self.assertEqual(sample.machine_quality["rewrite_scope_applied"], "scene")
        self.assertEqual(
            sample.machine_quality["rewrite_target_scene_ids"],
            [arrival_id],
        )
        self.assertEqual(sample.machine_quality["contract_repair_attempts"], 0)

    async def test_unique_finding_evidence_localizes_scene_rewrite(self) -> None:
        provider = FakeBenchmarkProvider(
            unlocated_issue_evidence="“沈璃走进旧码头，听见铜铃。”",
        )
        report = await BenchmarkService(provider).run([
            BenchmarkScenario("short", "短章节", 1200),
        ])
        sample = report.samples[0]
        _, scene_plan = build_chapter_fixture(1200)
        arrival_id = scene_plan.scenes[0].scene_id

        self.assertEqual(sample.status, "pass")
        self.assertEqual(provider.calls, [
            "draft", "draft", "draft", "review", "rewrite", "re_review",
        ])
        self.assertEqual(sample.machine_quality["rewrite_scope_applied"], "scene")
        self.assertEqual(
            sample.machine_quality["rewrite_target_scene_ids"],
            [arrival_id],
        )
        self.assertEqual(
            sample.machine_quality["finding_scene_localizations"][0]["scene_id"],
            arrival_id,
        )
        self.assertEqual(
            sample.machine_quality["finding_scene_localizations"][0]["stage"],
            "review",
        )

    async def test_ambiguous_finding_evidence_keeps_chapter_rewrite(self) -> None:
        provider = FakeBenchmarkProvider(
            unlocated_issue_evidence="而是把眼前的线索重新排列",
        )
        report = await BenchmarkService(provider).run([
            BenchmarkScenario("short", "短章节", 1200),
        ])
        sample = report.samples[0]

        self.assertEqual(sample.status, "pass")
        self.assertEqual(provider.calls, [
            "draft", "draft", "draft", "review",
            "rewrite", "rewrite", "rewrite", "re_review",
        ])
        self.assertEqual(sample.machine_quality["rewrite_scope_applied"], "chapter")
        self.assertEqual(sample.machine_quality["finding_scene_localizations"], [])

    async def test_scene_contract_repair_is_single_and_bounded(self) -> None:
        provider = FakeBenchmarkProvider(
            invalid_arrival_draft=True,
            invalid_arrival_rewrite_attempts=99,
        )
        report = await BenchmarkService(provider).run([
            BenchmarkScenario("short", "短章节", 1200),
        ])
        sample = report.samples[0]
        _, scene_plan = build_chapter_fixture(1200)
        arrival_id = scene_plan.scenes[0].scene_id

        self.assertEqual(sample.status, "review_required")
        self.assertEqual(provider.calls, [
            "draft", "draft", "draft", "review",
            "rewrite", "rewrite", "re_review",
        ])
        self.assertEqual(provider.arrival_rewrite_calls, 2)
        self.assertEqual(
            sample.machine_quality["contract_repair_scene_ids"],
            [arrival_id],
        )
        self.assertEqual(sample.machine_quality["contract_repair_attempts"], 1)

    async def test_scene_contract_repair_can_recover_targeted_rewrite(self) -> None:
        provider = FakeBenchmarkProvider(
            invalid_arrival_draft=True,
            invalid_arrival_rewrite_attempts=1,
        )
        report = await BenchmarkService(provider).run([
            BenchmarkScenario("short", "短章节", 1200),
        ])
        sample = report.samples[0]

        self.assertEqual(sample.status, "pass")
        self.assertEqual(provider.calls, [
            "draft", "draft", "draft", "review",
            "rewrite", "rewrite", "re_review",
        ])
        self.assertEqual(provider.arrival_rewrite_calls, 2)
        self.assertEqual(sample.machine_quality["contract_repair_attempts"], 1)
        self.assertEqual(sample.machine_quality["valid_scene_count"], 3)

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
