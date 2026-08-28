from __future__ import annotations

import hashlib
import json
import re
import uuid

from datetime import datetime, timezone
from typing import Protocol, Sequence

from app.llm.base import BaseChatProvider
from app.llm.schemas import ChatMessage, ChatRequest, ChatResponse
from app.scene_engine import SceneContractValidator
from app.workflows.committee import ReviewCommittee
from app.workflows.schemas import ReviewReport

from .fixtures import BenchmarkScenario, build_chapter_fixture, build_scenarios
from .schemas import (
    BenchmarkReport,
    BenchmarkSampleReport,
    BenchmarkStageMetrics,
    HumanRating,
    aggregate_samples,
)


class BenchmarkProvider(Protocol):
    name: str
    model: str

    async def complete(
        self,
        *,
        stage: str,
        prompt: str,
        max_tokens: int,
        temperature: float,
        reasoning_effort: str,
    ) -> ChatResponse: ...


class ChatProviderAdapter:
    """Adapt an existing provider without using agents or domain services."""

    def __init__(self, provider: BaseChatProvider, model: str) -> None:
        self._provider = provider
        self.name = provider.name
        self.model = model

    async def complete(
        self,
        *,
        stage: str,
        prompt: str,
        max_tokens: int,
        temperature: float,
        reasoning_effort: str,
    ) -> ChatResponse:
        system = (
            "你是 NovelForge 的只读质量基准模型。严格遵守输入契约；"
            "不得声称已保存、接受或修改任何小说状态。"
        )
        return await self._provider.chat(
            ChatRequest(
                provider=self.name,
                model=self.model,
                messages=[
                    ChatMessage(role="system", content=system),
                    ChatMessage(role="user", content=prompt),
                ],
                max_tokens=max_tokens,
                temperature=temperature,
                reasoning_effort=reasoning_effort,  # type: ignore[arg-type]
                metadata={
                    "benchmark": "chapter_quality_v1",
                    "benchmark_stage": stage,
                    "generation_target": (
                        "critic_review" if stage in {"review", "re_review"} else "benchmark_prose"
                    ),
                },
            )
        )


class BenchmarkService:
    """Run an in-memory chapter benchmark with no authoritative state writes."""

    REPORT_VERSION = "chapter_quality_v1"
    MAX_SCENE_COMPLETION_CALLS = 3
    LENGTH_TARGET_RATIO = 0.9
    REPETITION_MIN_CHARACTERS = 80

    def __init__(
        self,
        provider: BenchmarkProvider,
        *,
        minimum_overall_score: float = 80.0,
        minimum_dimension_score: float = 70.0,
        input_cost_per_million: float = 0.0,
        output_cost_per_million: float = 0.0,
    ) -> None:
        self._provider = provider
        self._minimum_overall = minimum_overall_score
        self._minimum_dimension = minimum_dimension_score
        self._input_cost = max(0.0, input_cost_per_million)
        self._output_cost = max(0.0, output_cost_per_million)

    @staticmethod
    def _fixture_digest(plan: object) -> str:
        payload = plan.model_dump(mode="json")  # type: ignore[attr-defined]
        return hashlib.sha256(
            json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()

    @staticmethod
    def _usage(response: ChatResponse) -> tuple[int, int, int]:
        usage = response.usage
        if usage is None:
            return 0, 0, 0
        return usage.prompt_tokens, usage.completion_tokens, usage.total_tokens

    def _metric(
        self,
        stage: str,
        responses: Sequence[ChatResponse],
        *,
        content_characters: int = 0,
        failed_calls: int = 0,
        error: str = "",
    ) -> BenchmarkStageMetrics:
        prompt = completion = total = 0
        latency = 0.0
        for response in responses:
            p, c, t = self._usage(response)
            prompt += p
            completion += c
            total += t
            latency += float(response.latency_ms or 0.0)
        return BenchmarkStageMetrics(
            stage=stage,  # type: ignore[arg-type]
            calls=len(responses) + failed_calls,
            successful_calls=len(responses),
            failed_calls=failed_calls,
            prompt_tokens=prompt,
            completion_tokens=completion,
            total_tokens=total,
            latency_ms=latency,
            content_characters=content_characters,
            error=error[:2000],
        )

    @staticmethod
    def _contract_markers(contract: object) -> tuple[list[str], list[str]]:
        required = [str(item) for item in getattr(contract, "required_terms", []) if str(item).strip()]
        state = [str(item) for item in getattr(contract, "state_change_markers", []) if str(item).strip()]
        return required, state

    @staticmethod
    def _writer_contract_context(contract: object) -> dict[str, object]:
        """Expose the current scene contract without future-scene sentinels."""

        payload = contract.model_dump(mode="json")  # type: ignore[attr-defined]
        payload.pop("reserved_terms", None)
        return payload

    @staticmethod
    def _plan_context(plan: object, contract: object) -> dict[str, object]:
        """Expose chapter-level grounding plus the current scene only.

        Future scene beats are intentionally omitted from Writer prompts. The
        validator still receives the complete immutable ScenePlan afterwards,
        so this is an information-boundary improvement rather than a relaxed
        correctness check.
        """

        return {
            "chapter_plan_id": str(getattr(plan, "chapter_plan_id", "")),
            "chapter_plan_revision": int(getattr(plan, "revision", 0) or 0),
            "chapter_number": int(getattr(plan, "chapter_number", 0) or 0),
            "title": str(getattr(plan, "title", "")),
            "pov_character_name": str(getattr(plan, "pov_character_name", "")),
            "opening_state": str(getattr(plan, "opening_state", "")),
            "closing_state": str(getattr(plan, "closing_state", "")),
            "conflict": str(getattr(plan, "conflict", "")),
            "hook": str(getattr(plan, "hook", "")),
            "current_scene_order": int(getattr(contract, "order", 0) or 0),
            "current_scene_title": str(getattr(contract, "title", "")),
            "current_scene_objective": str(getattr(contract, "surface_objective", "")),
            "current_scene_turning_point": str(getattr(contract, "turning_point", "")),
            "current_scene_exit_state": str(getattr(contract, "exit_state", "")),
            "chapter_target_word_count": int(getattr(plan, "target_word_count", 0) or 0),
        }

    @classmethod
    def _draft_prompt(cls, plan: object, contract: object) -> str:
        required, state = cls._contract_markers(contract)
        return (
            "只写一个连续小说场景，不要标题、提纲、说明或 Markdown。\n"
            "严格依据以下只读 Chapter Plan 与 Scene Contract，呈现目标、阻力、"
            "升级、转折和结束状态；不得提前泄露后续场景。\n"
            "场景必须自然包含 CONTRACT_REQUIRED_TERMS 中的每一个原文短语，"
            "并至少包含 CONTRACT_STATE_CHANGE_MARKERS 中的一个原文短语；"
            "这些是正文可验证的证据，不是可改写的建议。\n"
            "不得重复句子或段落来填充目标长度；每个段落都必须推进当前场景。\n"
            f"CONTRACT_REQUIRED_TERMS={json.dumps(required, ensure_ascii=False)}\n"
            f"CONTRACT_STATE_CHANGE_MARKERS={json.dumps(state, ensure_ascii=False)}\n"
            f"CHAPTER_CONTEXT={json.dumps(cls._plan_context(plan, contract), ensure_ascii=False)}\n"
            f"SCENE_CONTRACT={json.dumps(cls._writer_contract_context(contract), ensure_ascii=False)}\n"
            "输出仅包含本场景正文。"
        )

    @classmethod
    def _rewrite_prompt(cls, plan: object, contract: object, content: str, feedback: list[str]) -> str:
        required, state = cls._contract_markers(contract)
        return (
            "重写下面这个小说场景，只修复评审指出的问题并保留无关事实。"
            "不要输出标题、说明、标签或 Markdown。\n"
            "重写结果仍必须逐字包含每个 CONTRACT_REQUIRED_TERMS，且至少"
            "包含一个 CONTRACT_STATE_CHANGE_MARKERS；不得提前揭露后续场景信息。\n"
            "不得保留或新增重复句子、重复段落；只修复问题并推进当前场景。\n"
            f"CONTRACT_REQUIRED_TERMS={json.dumps(required, ensure_ascii=False)}\n"
            f"CONTRACT_STATE_CHANGE_MARKERS={json.dumps(state, ensure_ascii=False)}\n"
            f"CHAPTER_CONTEXT={json.dumps(cls._plan_context(plan, contract), ensure_ascii=False)}\n"
            f"SCENE_CONTRACT={json.dumps(cls._writer_contract_context(contract), ensure_ascii=False)}\n"
            f"FEEDBACK={json.dumps(feedback, ensure_ascii=False)}\n"
            f"SCENE_BEGIN\n{content}\nSCENE_END\n"
            "输出仅包含重写后的本场景正文。"
        )

    @classmethod
    def _continuation_prompt(
        cls,
        plan: object,
        contract: object,
        content: str,
        remaining: int,
        *,
        feedback: list[str] = (),
    ) -> str:
        required, state = cls._contract_markers(contract)
        compact = re.sub(r"\s+", "", content)
        missing_required = [item for item in required if item not in compact]
        missing_state = (
            state
            if state and not any(item in compact for item in state)
            else []
        )
        feedback_text = ""
        if feedback:
            feedback_text = f"REWRITE_FEEDBACK={json.dumps(feedback, ensure_ascii=False)}\n"
        return (
            "只输出当前场景新增的连续小说正文，不要重复 CURRENT_SCENE_BEGIN 中"
            "已有句子，不要标题、说明、总结或 Markdown。保持同一 POV、地点、"
            "人物位置和冲突，继续推进到 Scene Contract 的 exit_state。\n"
            f"REMAINING_NON_WHITESPACE_TARGET={max(0, remaining)}\n"
            "在新增正文中补齐尚未出现的必需词和状态证据；状态证据列表是"
            "可接受的替代短语，只需至少出现一个。不得使用后续场景的保留词。\n"
            f"MISSING_REQUIRED_TERMS={json.dumps(missing_required, ensure_ascii=False)}\n"
            f"MISSING_STATE_CHANGE_MARKERS={json.dumps(missing_state, ensure_ascii=False)}\n"
            f"CONTRACT_REQUIRED_TERMS={json.dumps(required, ensure_ascii=False)}\n"
            f"CONTRACT_STATE_CHANGE_MARKERS={json.dumps(state, ensure_ascii=False)}\n"
            f"CHAPTER_CONTEXT={json.dumps(cls._plan_context(plan, contract), ensure_ascii=False)}\n"
            f"SCENE_CONTRACT={json.dumps(cls._writer_contract_context(contract), ensure_ascii=False)}\n"
            + feedback_text
            + f"CURRENT_SCENE_BEGIN\n{content}\nCURRENT_SCENE_END\n"
            "输出仅包含需要追加的新正文。"
        )

    @staticmethod
    def _content_characters(content: str) -> int:
        return len(re.sub(r"\s+", "", content))

    @classmethod
    def _append_new_prose(cls, existing: str, addition: str) -> str:
        candidate = cls._clean_prose(addition)
        if not candidate:
            return existing.strip()
        if not existing.strip():
            return candidate
        existing_compact = re.sub(r"\s+", "", existing)
        candidate_compact = re.sub(r"\s+", "", candidate)
        maximum = min(160, len(existing_compact), len(candidate_compact))
        overlap = 0
        for size in range(maximum, 19, -1):
            if existing_compact[-size:] == candidate_compact[:size]:
                overlap = size
                break
        if overlap:
            seen = 0
            cutoff = 0
            for index, character in enumerate(candidate):
                if character.isspace():
                    continue
                seen += 1
                if seen == overlap:
                    cutoff = index + 1
                    break
            candidate = candidate[cutoff:].lstrip()
        return (existing.rstrip() + "\n\n" + candidate).strip()

    async def _complete_scene(
        self,
        *,
        stage: str,
        plan: object,
        contract: object,
        initial_prompt: str,
        initial_content: str = "",
        feedback: list[str] = (),
    ) -> tuple[str, list[ChatResponse], str]:
        responses: list[ChatResponse] = []
        content = self._clean_prose(initial_content)
        prompt = initial_prompt
        target = int(getattr(contract, "target_word_count", 0) or 0)
        try:
            for call_index in range(self.MAX_SCENE_COMPLETION_CALLS):
                response = await self._provider.complete(
                    stage=stage,
                    prompt=prompt,
                    max_tokens=max(1200, min(6000, max(1, target) * 3)),
                    temperature=0.65 if stage == "draft" else 0.45,
                    reasoning_effort="medium",
                )
                responses.append(response)
                content = self._append_new_prose(content, response.content)
                target_reached = (
                    target <= 0
                    or self._content_characters(content)
                    >= int(target * self.LENGTH_TARGET_RATIO)
                )
                if target_reached or call_index + 1 >= self.MAX_SCENE_COMPLETION_CALLS:
                    break
                prompt = self._continuation_prompt(
                    plan,
                    contract,
                    content,
                    target - self._content_characters(content),
                    feedback=feedback,
                )
        except Exception as exc:
            return content, responses, str(exc)[:2000]
        return content, responses, ""

    def _review_prompt(self, content: str, chapter_number: int) -> str:
        # Reuse the production parser's exact schema while omitting all domain
        # grounding calls. Candidate facts/state proposals are explicitly empty.
        return (
            "审阅以下候选章节。返回且仅返回一个 JSON 对象，不要 Markdown。"
            "不得假装正文已经保存或接受。candidate_facts 必须为空数组，"
            "story_state_proposal 必须为 null。\n"
            "JSON schema: {\"approved\":true,\"summary\":\"...\","
            "\"scores\":{\"continuity\":0,\"character_consistency\":0,"
            "\"world_consistency\":0,\"plot_logic\":0,\"prose_quality\":0,"
            "\"pacing\":0,\"overall\":0},\"issues\":[{\"issue_id\":\"\","
            "\"severity\":\"critical|major|moderate|minor\",\"category\":\"...\","
            "\"issue\":\"...\",\"evidence\":\"正文原句\",\"impact\":\"...\","
            "\"recommendation\":\"...\"}],\"candidate_facts\":[],"
            "\"story_state_proposal\":null}.\n"
            f"最低总分={self._minimum_overall}，最低单项={self._minimum_dimension}。"
            f"每个场景至少达到其 target_word_count 的 {self.LENGTH_TARGET_RATIO:.0%}；"
            "未达到时必须在 issues 中指出长度不足并将 approved=false。"
            "存在实质问题时 approved=false。\n"
            f"chapter_number={chapter_number}\nCHAPTER_BEGIN\n{content}\nCHAPTER_END"
        )

    @staticmethod
    def _feedback(committee: object) -> list[str]:
        findings = getattr(committee, "findings", [])
        values = [
            f"{item.critic}:{item.code}:{item.issue} 修复建议：{item.recommendation}"
            for item in findings
        ]
        values.extend(str(item) for item in getattr(committee, "hard_gate_failures", []))
        values.extend(str(item) for item in getattr(committee, "targeted_rewrite_plan", []))
        return list(dict.fromkeys(values)) or ["提高低于质量门槛的维度，不改变 Chapter Plan。"]

    @classmethod
    def _scene_length_gate_reasons(
        cls,
        scene_plan: object,
        scene_contents: Sequence[str],
    ) -> list[str]:
        reasons: list[str] = []
        scenes = list(getattr(scene_plan, "scenes", []))
        for contract, content in zip(scenes, scene_contents, strict=True):
            target = int(getattr(contract, "target_word_count", 0) or 0)
            actual = cls._content_characters(content)
            minimum = int(target * cls.LENGTH_TARGET_RATIO)
            if target > 0 and actual < minimum:
                reasons.append(
                    "scene_length_below_target:"
                    f"{getattr(contract, 'scene_id', '')}:"
                    f"{actual}/{target}:minimum={minimum}"
                )
        return reasons

    @classmethod
    def _longest_exact_repetition(
        cls,
        content: str,
    ) -> dict[str, object] | None:
        """Find a strong, deterministic repeated passage in one candidate.

        This intentionally only reports exact non-whitespace repetition. It
        is a hard gate for obvious copied prose, while semantic similarity
        remains a human/calibration concern rather than a false deterministic
        failure.
        """

        normalized = re.sub(r"\s+", "", str(content or ""))
        minimum = cls.REPETITION_MIN_CHARACTERS
        if len(normalized) < minimum * 2:
            return None
        first_positions: dict[str, int] = {}
        strongest: dict[str, object] | None = None
        for second_start in range(len(normalized) - minimum + 1):
            window = normalized[second_start : second_start + minimum]
            first_start = first_positions.get(window)
            if first_start is None:
                first_positions[window] = second_start
                continue
            if second_start - first_start < minimum:
                continue
            character_count = minimum
            while (
                second_start + character_count < len(normalized)
                and first_start + character_count < len(normalized)
                and normalized[first_start + character_count]
                == normalized[second_start + character_count]
            ):
                character_count += 1
            if strongest is None or character_count > int(strongest["character_count"]):
                strongest = {
                    "first_position": first_start,
                    "second_position": second_start,
                    "character_count": character_count,
                    "excerpt": normalized[
                        first_start : first_start + min(character_count, 160)
                    ],
                }
        return strongest

    @classmethod
    def _repetition_gate_reasons(
        cls,
        scene_plan: object,
        scene_contents: Sequence[str],
    ) -> list[str]:
        reasons: list[str] = []
        whole = cls._longest_exact_repetition("\n\n".join(scene_contents))
        if whole is not None:
            reasons.append(
                "intra_chapter_repetition:"
                f"{int(whole['character_count'])}"
            )
        scenes = list(getattr(scene_plan, "scenes", []))
        for contract, content in zip(scenes, scene_contents, strict=True):
            repetition = cls._longest_exact_repetition(content)
            if repetition is None:
                continue
            reasons.append(
                "intra_scene_repetition:"
                f"{getattr(contract, 'scene_id', '')}:"
                f"{int(repetition['character_count'])}"
            )
        return list(dict.fromkeys(reasons))

    @staticmethod
    def _clean_prose(value: str) -> str:
        cleaned = str(value or "").strip()
        # Keep the benchmark's prose-only boundary deterministic without
        # importing the production workflow (and its persistence graph).
        cleaned = re.sub(
            r"(?im)^\s*(?:\*{1,2})?\s*(?:revised\s+chapter|"
            r"rewritten\s+chapter|修订后章节|重写后章节|章节正文)\s*[:：]?\s*"
            r"(?:\*{1,2})?\s*$",
            "",
            cleaned,
        )
        return cleaned.strip()

    @staticmethod
    def _parse_review(content: str, chapter_number: int) -> ReviewReport:
        decoder = json.JSONDecoder()
        payload = None
        for index, character in enumerate(content):
            if character != "{":
                continue
            try:
                candidate, _ = decoder.raw_decode(content[index:])
            except json.JSONDecodeError:
                continue
            if isinstance(candidate, dict):
                payload = candidate
                break
        if payload is None:
            raise ValueError("benchmark review output did not contain JSON")
        payload.setdefault("candidate_facts", [])
        payload["story_state_proposal"] = None
        for item in payload.get("candidate_facts", []):
            if isinstance(item, dict):
                item["chapter_number"] = chapter_number
        return ReviewReport.model_validate(payload)

    async def run_sample(self, scenario: BenchmarkScenario) -> BenchmarkSampleReport:
        plan, scene_plan = build_chapter_fixture(
            scenario.target_characters,
            scenario.fixture_profile,
        )
        digest = self._fixture_digest(plan)
        metrics: list[BenchmarkStageMetrics] = []
        draft_responses: list[ChatResponse] = []
        scene_contents: list[str] = []
        try:
            for contract in scene_plan.scenes:
                content, responses, error = await self._complete_scene(
                    stage="draft",
                    plan=plan,
                    contract=contract,
                    initial_prompt=self._draft_prompt(plan, contract),
                )
                draft_responses.extend(responses)
                scene_contents.append(content)
                if error:
                    raise RuntimeError(error)
        except Exception as exc:
            metrics.append(self._metric("draft", draft_responses, failed_calls=1, error=str(exc)))
            return BenchmarkSampleReport(
                sample_id=f"{scenario.scenario_id}-{digest[:12]}",
                scenario_id=scenario.scenario_id,
                scenario_label=scenario.label,
                target_characters=scenario.target_characters,
                fixture_digest=digest,
                provider=self._provider.name,
                model=self._provider.model,
                status="provider_error",
                stage_metrics=metrics,
                error=str(exc)[:2000],
            )
        draft = "\n\n".join(scene_contents)
        metrics.append(self._metric("draft", draft_responses, content_characters=len(re.sub(r"\s+", "", draft))))
        validator = SceneContractValidator()
        validations = validator.validate_plan(scene_plan, scene_contents)

        review_responses: list[ChatResponse] = []
        try:
            review_response = await self._provider.complete(
                stage="review",
                prompt=self._review_prompt(draft, plan.chapter_number),
                max_tokens=3000,
                temperature=0.1,
                reasoning_effort="medium",
            )
            review_responses.append(review_response)
            review = self._parse_review(review_response.content, plan.chapter_number)
        except (ValueError, TypeError) as exc:
            metrics.append(self._metric("review", review_responses, error=str(exc)))
            return BenchmarkSampleReport(
                sample_id=f"{scenario.scenario_id}-{digest[:12]}", scenario_id=scenario.scenario_id,
                scenario_label=scenario.label, target_characters=scenario.target_characters,
                fixture_digest=digest, provider=self._provider.name, model=self._provider.model,
                status="parse_error", draft_content=draft, final_content=draft,
                stage_metrics=metrics, scene_validations=validations, error=str(exc)[:2000],
            )
        except Exception as exc:
            metrics.append(self._metric("review", review_responses, failed_calls=1, error=str(exc)))
            return BenchmarkSampleReport(
                sample_id=f"{scenario.scenario_id}-{digest[:12]}", scenario_id=scenario.scenario_id,
                scenario_label=scenario.label, target_characters=scenario.target_characters,
                fixture_digest=digest, provider=self._provider.name, model=self._provider.model,
                status="provider_error", draft_content=draft, final_content=draft,
                stage_metrics=metrics, scene_validations=validations, error=str(exc)[:2000],
            )
        metrics.append(self._metric("review", review_responses))
        validation_records = [
            {
                "scene_id": result.scene_id,
                "retry_index": 0,
                "valid": result.valid,
                "violation_codes": result.violation_codes,
            }
            for result in validations
        ]
        length_gate_reasons = self._scene_length_gate_reasons(
            scene_plan,
            scene_contents,
        )
        repetition_gate_reasons = self._repetition_gate_reasons(
            scene_plan,
            scene_contents,
        )
        committee = ReviewCommittee.evaluate(
            review,
            scene_validations=validation_records,
            deterministic_gate_reasons=[
                *length_gate_reasons,
                *repetition_gate_reasons,
            ],
            minimum_overall_score=self._minimum_overall,
            minimum_dimension_score=self._minimum_dimension,
        )
        final_content = draft

        if committee.decision != "pass":
            rewrite_responses: list[ChatResponse] = []
            revised_scenes: list[str] = []
            feedback = self._feedback(committee)
            try:
                for contract, content in zip(scene_plan.scenes, scene_contents, strict=True):
                    revised, responses, error = await self._complete_scene(
                        stage="rewrite",
                        plan=plan,
                        contract=contract,
                        initial_prompt=self._rewrite_prompt(plan, contract, content, feedback),
                        initial_content="",
                        feedback=feedback,
                    )
                    rewrite_responses.extend(responses)
                    revised_scenes.append(revised)
                    if error:
                        raise RuntimeError(error)
            except Exception as exc:
                metrics.append(self._metric("rewrite", rewrite_responses, failed_calls=1, error=str(exc)))
                return self._final_sample(
                    scenario, digest, draft, final_content, metrics, validations, committee,
                    status="provider_error", error=str(exc),
                )
            final_content = "\n\n".join(revised_scenes)
            metrics.append(self._metric(
                "rewrite", rewrite_responses,
                content_characters=len(re.sub(r"\s+", "", final_content)),
            ))
            validations = validator.validate_plan(scene_plan, revised_scenes)
            re_review_responses: list[ChatResponse] = []
            try:
                response = await self._provider.complete(
                    stage="re_review",
                    prompt=self._review_prompt(final_content, plan.chapter_number),
                    max_tokens=3000,
                    temperature=0.1,
                    reasoning_effort="medium",
                )
                re_review_responses.append(response)
                re_review = self._parse_review(response.content, plan.chapter_number)
            except (ValueError, TypeError) as exc:
                metrics.append(self._metric("re_review", re_review_responses, error=str(exc)))
                return self._final_sample(
                    scenario, digest, draft, final_content, metrics, validations, committee,
                    status="parse_error", error=str(exc),
                )
            except Exception as exc:
                metrics.append(self._metric("re_review", re_review_responses, failed_calls=1, error=str(exc)))
                return self._final_sample(
                    scenario, digest, draft, final_content, metrics, validations, committee,
                    status="provider_error", error=str(exc),
                )
            metrics.append(self._metric("re_review", re_review_responses))
            committee = ReviewCommittee.evaluate(
                re_review,
                scene_validations=[
                    {"scene_id": item.scene_id, "retry_index": 1, "valid": item.valid,
                     "violation_codes": item.violation_codes}
                    for item in validations
                ],
                deterministic_gate_reasons=self._scene_length_gate_reasons(
                    scene_plan,
                    revised_scenes,
                )
                + self._repetition_gate_reasons(
                    scene_plan,
                    revised_scenes,
                ),
                minimum_overall_score=self._minimum_overall,
                minimum_dimension_score=self._minimum_dimension,
            )

        return self._final_sample(
            scenario, digest, draft, final_content, metrics, validations, committee,
            status="pass" if committee.decision == "pass" else "review_required",
        )

    def _final_sample(
        self,
        scenario: BenchmarkScenario,
        digest: str,
        draft: str,
        final_content: str,
        metrics: list[BenchmarkStageMetrics],
        validations: list[object],
        committee: object,
        *,
        status: str,
        error: str = "",
    ) -> BenchmarkSampleReport:
        review_reasons = list(getattr(committee, "hard_gate_failures", []))
        review_reasons.extend(getattr(committee, "critic_failures", []))
        review_reasons.extend(
            item.finding_id for item in getattr(committee, "findings", [])
        )
        estimated_cost = sum(
            (item.prompt_tokens * self._input_cost + item.completion_tokens * self._output_cost)
            / 1_000_000
            for item in metrics
        )
        vector = getattr(committee, "quality_vector", None)
        return BenchmarkSampleReport(
            sample_id=f"{scenario.scenario_id}-{digest[:12]}",
            scenario_id=scenario.scenario_id,
            scenario_label=scenario.label,
            target_characters=scenario.target_characters,
            fixture_digest=digest,
            provider=self._provider.name,
            model=self._provider.model,
            status=status,  # type: ignore[arg-type]
            draft_content=draft,
            final_content=final_content,
            stage_metrics=metrics,
            scene_validations=validations,  # type: ignore[arg-type]
            quality_vector=vector,
            committee_report=committee,  # type: ignore[arg-type]
            review_required_reasons=list(dict.fromkeys(review_reasons)),
            machine_quality={
                "final_non_whitespace_characters": len(re.sub(r"\s+", "", final_content)),
                "target_ratio": round(
                    len(re.sub(r"\s+", "", final_content)) / scenario.target_characters,
                    4,
                ),
                "valid_scene_count": sum(bool(item.valid) for item in validations),
                "scene_count": len(validations),
                "target_length_gate_passed": not any(
                    str(item).startswith("scene_length_below_target:")
                    for item in review_reasons
                ),
                "repetition_gate_passed": not any(
                    str(item).startswith(
                        ("intra_chapter_repetition:", "intra_scene_repetition:")
                    )
                    for item in review_reasons
                ),
                "repetition_gate_reasons": [
                    str(item)
                    for item in review_reasons
                    if str(item).startswith(
                        ("intra_chapter_repetition:", "intra_scene_repetition:")
                    )
                ],
                "estimated_cost": round(estimated_cost, 8),
                "cost_currency": "configured_units",
            },
            error=error[:2000],
        )

    async def run(
        self,
        scenarios: Sequence[BenchmarkScenario] | None = None,
        *,
        human_ratings: dict[str, HumanRating] | None = None,
    ) -> BenchmarkReport:
        selected = list(build_scenarios() if scenarios is None else scenarios)
        samples = [await self.run_sample(item) for item in selected]
        suite_payload = [
            {
                "scenario_id": item.scenario_id,
                "fixture_profile": item.fixture_profile,
                "target_characters": item.target_characters,
                "fixture_digest": samples[index].fixture_digest,
            }
            for index, item in enumerate(selected)
        ]
        suite_digest = hashlib.sha256(
            json.dumps(
                suite_payload,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        report = BenchmarkReport(
            benchmark_id=f"bench-{uuid.uuid4()}",
            created_at=datetime.now(timezone.utc).isoformat(),
            provider=self._provider.name,
            model=self._provider.model,
            fixture_digest=suite_digest,
            samples=samples,
            aggregate=aggregate_samples(samples),
            metadata={
                "report_version": self.REPORT_VERSION,
                "fixture_profiles": sorted({item.fixture_profile for item in selected}),
                "authoritative_storage_used": False,
                "canon_written": False,
                "manuscript_written": False,
                "story_state_written": False,
                "orchestration_written": False,
                "input_cost_per_million": self._input_cost,
                "output_cost_per_million": self._output_cost,
                "max_scene_completion_calls": self.MAX_SCENE_COMPLETION_CALLS,
                "length_target_ratio": self.LENGTH_TARGET_RATIO,
                "repetition_min_characters": self.REPETITION_MIN_CHARACTERS,
            },
        )
        return report.with_human_ratings(human_ratings or {})
