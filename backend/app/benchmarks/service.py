from __future__ import annotations

import hashlib
import json
import re
import uuid
from difflib import SequenceMatcher

from datetime import datetime, timezone
from typing import Protocol, Sequence

from app.llm.base import BaseChatProvider
from app.llm.schemas import ChatMessage, ChatRequest, ChatResponse
from app.prose_contract import (
    PROSE_NATURALNESS_VERSION,
    REVIEW_EVIDENCE_SCOPE_VERSION,
    prose_naturalness_contract,
)
from app.novels.schemas import ChapterPlan
from app.scene_engine import SceneContractValidator
from app.scene_engine.schemas import ScenePlan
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
                    "benchmark": "chapter_quality_v3",
                    "benchmark_stage": stage,
                    "generation_target": (
                        "critic_review" if stage in {"review", "re_review"} else "benchmark_prose"
                    ),
                },
            )
        )


class BenchmarkService:
    """Run an in-memory chapter benchmark with no authoritative state writes."""

    REPORT_VERSION = "chapter_quality_v3"
    MAX_SCENE_COMPLETION_CALLS = 3
    MAX_REPETITION_COMPENSATION_CALLS = 2
    MAX_SCENE_CONTRACT_REPAIR_ATTEMPTS = 1
    # DeepSeek includes hidden reasoning in the completion budget, including
    # when selected through an OpenAI-compatible gateway.
    DEEPSEEK_SCENE_COMPLETION_TOKEN_FLOOR = 12000
    # Production ChapterWorkflow grants a single bounded retry with extra
    # headroom when a DeepSeek scene exhausts its first completion budget.
    DEEPSEEK_SCENE_RETRY_COMPLETION_TOKEN_BUDGET = 24000
    MAX_DEEPSEEK_EMPTY_PROSE_RETRIES = 1
    # Rewrite has a larger production floor because the model must reason over
    # the existing scene and the review findings before emitting replacement prose.
    DEEPSEEK_REWRITE_COMPLETION_TOKEN_FLOOR = 40000
    # Review calls only need a bounded, schema-conformant verdict. Keeping
    # hidden reasoning off here prevents compatible gateways from spending the
    # entire proxy window on deliberation before returning the JSON report.
    REVIEW_REASONING_EFFORT = "none"
    LENGTH_TARGET_GUIDANCE_VERSION = "scene_target_near_v1"
    DEEPSEEK_REVIEW_TOKEN_FLOOR = 6000
    DEEPSEEK_REVIEW_RETRY_TOKEN_FLOOR = 8000
    MAX_REVIEW_EVIDENCE_ATTEMPTS = 2
    REVIEW_EVIDENCE_RECHECK_VERSION = "review_evidence_recheck_v3"
    MAX_REVIEW_EVIDENCE_CHARACTERS = 1000
    MAX_REVIEW_EVIDENCE_CONTEXT_CHARACTERS = 4000
    CONTINUATION_ENDING_CONTEXT_CHARACTERS = 400
    PREVIOUS_SCENE_HANDOFF_CHARACTERS = 400
    LENGTH_TARGET_RATIO = 0.9
    REPETITION_MIN_CHARACTERS = 80
    FINDING_EVIDENCE_MIN_CHARACTERS = 12
    SEMANTIC_STATE_REPETITION_MIN_ANCHOR_CATEGORIES = 2
    SEMANTIC_STATE_REPETITION_MIN_COMMON_CHARACTERS = 4

    @staticmethod
    def _uses_deepseek_token_budget(provider: BenchmarkProvider) -> bool:
        provider_name = provider.name.strip().lower()
        model_name = provider.model.strip().lower().rsplit("/", 1)[-1]
        return (
            provider_name == "deepseek"
            or (
                provider_name in {"openai", "openai_compatible"}
                and (model_name == "deepseek" or model_name.startswith("deepseek-"))
            )
        )

    # These are deliberately conservative, high-signal state anchors. They
    # describe a position, a body sensation, or an object being held/left in
    # place; they are not a general semantic-similarity vocabulary.
    _STATE_ANCHOR_MARKERS: tuple[tuple[str, str], ...] = (
        ("position", "背抵"),
        ("position", "背靠"),
        ("position", "靠着"),
        ("position", "倚着"),
        ("position", "贴着"),
        ("position", "贴在"),
        ("position", "站在"),
        ("position", "站于"),
        ("position", "坐在"),
        ("position", "蹲在"),
        ("position", "停在"),
        ("position", "退到"),
        ("position", "墙边"),
        ("position", "石墙"),
        ("position", "门洞"),
        ("position", "灯影"),
        ("position", "冷砖"),
        ("object", "袖中"),
        ("object", "衣袖"),
        ("object", "掌心"),
        ("object", "手里"),
        ("object", "手中"),
        ("object", "指间"),
        ("object", "腕骨"),
        ("object", "油纸"),
        ("object", "货签"),
        ("object", "令牌"),
        ("object", "绳结"),
        ("object", "麻绳"),
        ("object", "铜铃"),
        ("object", "纸条"),
        ("object", "班次簿"),
        ("object", "告示板"),
        ("object", "手套"),
        ("object", "链条"),
        ("object", "铁栅"),
    )
    _STATE_ANCHOR_STOP_CHARACTERS = "的着了过还又只却仍已正在是地得一下枚张个那这其她他"
    _STATE_PROGRESSION_MARKERS: tuple[str, ...] = (
        "转身", "掀", "抬", "拾", "拿", "取", "递", "打开", "抽出", "推开",
        "拉开", "抓住", "松开", "碰到", "敲", "撞", "进入", "离开", "挡住",
        "拦住", "跨过", "伸手", "收起", "写下", "拆开", "解开", "撕开", "撬开",
        "说", "问", "答", "喊", "解释", "承认", "确认", "发现", "看见",
        "听见", "收到", "意识", "明白", "认出", "核对", "判断", "决定", "选择",
        "提出", "拒绝", "同意", "警告", "暴露", "揭示", "露出", "改变", "消失",
        "出现", "威胁", "阻止", "逼近",
    )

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

    @classmethod
    def _without_reserved_values(
        cls,
        value: object,
        reserved_terms: Sequence[str],
    ) -> object | None:
        if isinstance(value, str):
            redacted = value
            for term in reserved_terms:
                if not term:
                    continue
                if term in redacted:
                    redacted = redacted.replace(term, "[后续场景信息]")
                elif re.sub(r"\s+", "", term) in re.sub(r"\s+", "", redacted):
                    return None
            return redacted
        if isinstance(value, list):
            return [
                scrubbed
                for item in value
                if (scrubbed := cls._without_reserved_values(item, reserved_terms))
                is not None
            ]
        if isinstance(value, dict):
            return {
                str(key): scrubbed
                for key, item in value.items()
                if (scrubbed := cls._without_reserved_values(item, reserved_terms))
                is not None
            }
        return value

    @classmethod
    def _writer_contract_context(cls, contract: object) -> dict[str, object]:
        """Expose the current scene contract without future-scene sentinels."""

        payload = contract.model_dump(mode="json")  # type: ignore[attr-defined]
        reserved = [
            str(item)
            for item in payload.get("reserved_terms", [])
            if str(item).strip()
        ]
        payload.pop("reserved_terms", None)
        scrubbed = cls._without_reserved_values(payload, reserved)
        return scrubbed if isinstance(scrubbed, dict) else {}

    @classmethod
    def _plan_context(cls, plan: object, contract: object) -> dict[str, object]:
        """Expose chapter-level grounding plus the current scene only.

        Future scene beats are intentionally omitted from Writer prompts. The
        validator still receives the complete immutable ScenePlan afterwards,
        so this is an information-boundary improvement rather than a relaxed
        correctness check.
        """

        payload = {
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
        reserved = [
            str(item)
            for item in getattr(contract, "reserved_terms", [])
            if str(item).strip()
        ]
        scrubbed = cls._without_reserved_values(payload, reserved)
        return scrubbed if isinstance(scrubbed, dict) else {}

    @classmethod
    def _previous_scene_handoff(
        cls,
        content: str,
        previous_scene_exit_state: str = "",
    ) -> str:
        ending = str(content or "").strip()
        exit_state = str(previous_scene_exit_state or "").strip()
        if not ending and not exit_state:
            return ""
        excerpt = ending[-cls.PREVIOUS_SCENE_HANDOFF_CHARACTERS :] if ending else ""
        state_line = (
            "PREVIOUS_SCENE_EXIT_STATE=" + json.dumps(exit_state, ensure_ascii=False) + "\n"
            if exit_state
            else ""
        )
        return (
            "PREVIOUS_SCENE_HANDOFF_BEGIN\n"
            "The excerpt is reference-only and has already happened. Continue "
            "from its actual time, location, character positions, decisions, "
            "and unresolved action. Do not replay, summarize, paraphrase, or "
            "restart any event from it. Write only the next causal scene.\n"
            "PREVIOUS_SCENE_EXIT_STATE is an immutable handoff ledger. It is the "
            "only previous-scene state that may be assumed without a new on-page "
            "source; do not silently add facts to it.\n"
            + state_line
            + excerpt
            + "\nPREVIOUS_SCENE_HANDOFF_END\n"
        )

    @staticmethod
    def _prose_balance_contract() -> str:
        return (
            "PROSE_BALANCE_CONTRACT：本场至少用一处简短的 POV 即时心理反应"
            "（判断、犹豫、欲望、恐惧或选择）把外部事件转化为行动；至少用一处"
            "与当前冲突互动的具体感官环境细节（声音、光线、温度、气味、触感或"
            "空间变化）建立氛围。两者都必须改变人物的注意、判断、动作或风险，"
            "不得堆砌独立抒情段落、重复已知信息或用景物和内心独白填充字数。"
            "语言清楚自然：主语、动作和比喻的搭配必须成立，避免生硬或逻辑不通的"
            "比喻；不确定时使用直接、具体的表达。首次引入读者尚不了解的世界观、"
            "机制、组织或器物专名时，必须在同一句或相邻一句交代其功能、状态或"
            "直接后果，不得只堆名词制造神秘感，也不得连续引入无法理解的新术语。\n"
            + prose_naturalness_contract()
        )

    @staticmethod
    def _causal_continuity_contract() -> str:
        return (
            "CAUSAL_CONTINUITY_CONTRACT：每个新事实、人物知识、地点变化、物件状态"
            "或对话前提都必须在当前场景中展示来源、传递过程或可观察证据；不能让角色"
            "凭空知道场外刚发生的事。当前场景中将要发生的行动，不能先写成已经完成的"
            "回忆、总结或既成事实；同一掩护、盘问、决定或揭示只能发生一次。若需要引用"
            "前场结果，只能依据 PREVIOUS_SCENE_HANDOFF 中实际已经发生的内容，并保持人物"
            "位置、时间、物件和未解决行动一致。任何因果跳步都应通过角色当场看到、听到、"
            "收到、推断或承认来补齐，而不是用省略的场外事件替代。每个地点、物件、身体"
            "触感或人物站位的状态锚点只能首次建立一次；再次提及时必须带来新的动作、"
            "信息或风险，不能只换几个词重复同一状态。数字、次数、先后顺序和人物当前"
            "目标也是连续性账本：首次给出后只能沿用或明确修正，不能凭空增加未计入的"
            "事件、改变动机或把临时目标换成另一件事。POV 只能写当前角色当场看见、"
            "听见或合理推断的细节；视角外的搜查结果、隐藏物件和他人未说出口的知识，"
            "必须通过可观察的发现过程或不确定表达引入。规则和术语已经解释后，后文只有"
            "在改变行动、判断或风险时才能再次说明，不能重复解释同一规则。\n"
            "CAUSAL_BRIDGE_CHECKLIST：地点改变时，必须交代角色为何去、如何得知目的地，以及"
            "至少一个可见的移动/场景切换动作；不能只用新地点的景物句代替过渡。悬而未决的"
            "怀疑在后文仍是怀疑，除非角色获得新的可观察证据；不得把条件句默默升级为既成"
            "事实。每句盘问、指控或回应都要有已在当前正文建立的信息来源：先展示对方看到的"
            "物件、听到的话或角色主动透露，再让其据此发问。推理结论必须逐步连接到正文证据，"
            "并区分观察、推断和待证；单件物证不能证明其本身无法排除的替代解释。主观揣测"
            "与外部动作要分开措辞，动作可直接描写，意图只能作为 POV 角色的判断。比喻须在"
            "同一意象链中自然成立；若两个意象不能形成清楚关系，使用直接表达，不为修辞强行"
            "拼接。\n"
            "SOURCE_LITERAL_BOUNDARY：具体编号、日期、次数、数量、测量值和专名只能逐字"
            "来自当前场景已经展示的文字、角色当场读到的物件或 PREVIOUS_SCENE_HANDOFF；"
            "上下文没有给出的具体值必须改用泛化说法，不能为了让对话显得具体而补写。\n"
            "STATE_TRANSFER_BOUNDARY：物件一旦被交出、收走、锁住、放回或遗失，后文必须"
            "沿用新的持有者和位置；只有写出可观察的递交、取回或转移动作后，才能改变状态。"
            "人物从一个地点进入另一个地点时，必须展示走动、押送、跟随或明确的场景切换，"
            "不能在没有过渡的情况下直接描写新地点。\n"
            "UNSOURCED_DETAIL_BOUNDARY：不能凭空补写未在当前正文、当前角色可观察证据或"
            "PREVIOUS_SCENE_EXIT_STATE 中出现的具体人物身份、身体特征、过去行动、编号、"
            "印记、日期和物件细节。若角色只是猜测，必须使用‘可能、像是、她无法确定’等"
            "不确定表达；若细节会改变行动或对话前提，必须先让角色当场看到、听到、读到"
            "或由另一角色明确说出。\n"
        )

    @classmethod
    def _length_target_guidance(
        cls,
        contract: object,
        *,
        current_content: str = "",
    ) -> str:
        target = int(getattr(contract, "target_word_count", 0) or 0)
        current = cls._content_characters(current_content) if current_content else 0
        payload = {
            "version": cls.LENGTH_TARGET_GUIDANCE_VERSION,
            "unit": "non_whitespace_characters",
            "target_characters": target,
            "current_characters": current,
            "remaining_to_target": max(0, target - current) if target > 0 else 0,
        }
        return (
            "SCENE_LENGTH_TARGET_GUIDANCE="
            + json.dumps(payload, ensure_ascii=False, sort_keys=True)
            + "\n"
            + "target_word_count 按非空白字符计数，是接近的目标值，不是必须突破的下限。"
            + "只写完成本场阻力、转折与 exit_state 所需的正文；达到场景结束状态后立即停止，"
            + "不得为消耗令牌、凑长或继续推进而添加无关事件、重复决定或额外场景。"
            + "若修复因果问题确实需要补充，只写该因果桥必需的内容，并尽量保持接近目标。\n"
        )

    @classmethod
    def _draft_prompt(
        cls,
        plan: object,
        contract: object,
        previous_scene_content: str = "",
        previous_scene_exit_state: str = "",
    ) -> str:
        required, state = cls._contract_markers(contract)
        return (
            "只写一个连续小说场景，不要标题、提纲、说明或 Markdown。\n"
            "严格依据以下只读 Chapter Plan 与 Scene Contract，呈现目标、阻力、"
            "升级、转折和结束状态；不得提前泄露后续场景。\n"
            "场景必须自然包含 CONTRACT_REQUIRED_TERMS 中的每一个原文短语，"
            "并至少包含 CONTRACT_STATE_CHANGE_MARKERS 中的一个原文短语；"
            "这些是正文可验证的证据，不是可改写的建议。\n"
            "CURRENT_SCENE_STOP_BOUNDARY：到达 SCENE_CONTRACT.exit_state 后立即"
            "停止。不得进入下一主要地点、开始下一障碍、完成下一揭示，或用同义词"
            "提前演出后续场景。\n"
            f"{cls._length_target_guidance(contract)}"
            f"{cls._prose_balance_contract()}"
            f"{cls._causal_continuity_contract()}"
            "不得重复句子或段落来填充目标长度；每个段落都必须推进当前场景。\n"
            f"CONTRACT_REQUIRED_TERMS={json.dumps(required, ensure_ascii=False)}\n"
            f"CONTRACT_STATE_CHANGE_MARKERS={json.dumps(state, ensure_ascii=False)}\n"
            f"CHAPTER_CONTEXT={json.dumps(cls._plan_context(plan, contract), ensure_ascii=False)}\n"
            f"SCENE_CONTRACT={json.dumps(cls._writer_contract_context(contract), ensure_ascii=False)}\n"
            f"{cls._previous_scene_handoff(previous_scene_content, previous_scene_exit_state)}"
            "输出仅包含本场景正文。"
        )

    @classmethod
    def _rewrite_prompt(
        cls,
        plan: object,
        contract: object,
        content: str,
        feedback: list[str],
        previous_scene_content: str = "",
        previous_scene_exit_state: str = "",
    ) -> str:
        required, state = cls._contract_markers(contract)
        target = int(getattr(contract, "target_word_count", 0) or 0)
        source_characters = cls._content_characters(content)
        minimum_characters = int(target * cls.LENGTH_TARGET_RATIO)
        length_requirement = ""
        if target > 0:
            length_requirement = (
                "SCENE_LENGTH_REQUIREMENT="
                + json.dumps(
                    {
                        "minimum_non_whitespace_characters": minimum_characters,
                        "source_non_whitespace_characters": source_characters,
                        "required_net_additional_characters": max(
                            0, minimum_characters - source_characters
                        ),
                    },
                    ensure_ascii=False,
                )
                + "\n"
                + (
                    "原场景低于确定性最低长度。重写后必须达到 minimum_non_whitespace_characters；"
                    "用当前计划内新的行动、阻力、选择及其后果补足，不得重复已有段落、填充氛围，"
                    "也不得添加没有来源的新事实。\n"
                    if source_characters < minimum_characters
                    else "原场景已达到最低长度，重写不得因修复其他问题而缩短到门槛以下。\n"
                )
            )
        return (
            "重写下面这个小说场景，只修复评审指出的问题并保留无关事实。"
            "不要输出标题、说明、标签或 Markdown。\n"
            "重写结果仍必须逐字包含每个 CONTRACT_REQUIRED_TERMS，且至少"
            "包含一个 CONTRACT_STATE_CHANGE_MARKERS；不得提前揭露后续场景信息。\n"
            "CURRENT_SCENE_STOP_BOUNDARY：到达 SCENE_CONTRACT.exit_state 后立即"
            "停止。不得进入下一主要地点、开始下一障碍、完成下一揭示，或用同义词"
            "提前演出后续场景。\n"
            f"{cls._length_target_guidance(contract, current_content=content)}"
            f"{cls._prose_balance_contract()}"
            f"{cls._causal_continuity_contract()}"
            "不得保留或新增重复句子、重复段落；只修复问题并推进当前场景。\n"
            f"CONTRACT_REQUIRED_TERMS={json.dumps(required, ensure_ascii=False)}\n"
            f"CONTRACT_STATE_CHANGE_MARKERS={json.dumps(state, ensure_ascii=False)}\n"
            f"{length_requirement}"
            f"CHAPTER_CONTEXT={json.dumps(cls._plan_context(plan, contract), ensure_ascii=False)}\n"
            f"SCENE_CONTRACT={json.dumps(cls._writer_contract_context(contract), ensure_ascii=False)}\n"
            f"{cls._previous_scene_handoff(previous_scene_content, previous_scene_exit_state)}"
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
        repetition_rejection_characters: int = 0,
        repetition_rejection_fingerprint: str = "",
        continuation_call: int = 1,
        maximum_calls: int = MAX_SCENE_COMPLETION_CALLS,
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
        rejection_text = ""
        if repetition_rejection_characters > 0:
            rejection_text = (
                "PREVIOUS_CONTINUATION_REJECTION="
                f"exact_repetition:{repetition_rejection_characters}\n"
                "REJECTED_REPETITION_FINGERPRINT="
                f"{repetition_rejection_fingerprint[:16]}\n"
                "上一次补写因复制已有正文或在自身内部重复而未被追加。"
                "这一次必须改用全新的动作、对话、感官细节和推进结果，不得复用"
                "被拒补写的句式或段落。\n"
            )
        progression_strategies = (
            "引入新的外部阻力，并让 POV 角色采取不同动作",
            "推进一段迫使角色选择或改变关系的关键对话",
            "揭示当前场景未完成目标的新证据并展示即时后果",
            "用不同的物理事件、代价或不可逆挫折升级冲突",
            "让 POV 角色执行一个把场景推向新状态的决定",
        )
        strategy = progression_strategies[
            max(0, continuation_call - 2) % len(progression_strategies)
        ]
        ending_context = content[-cls.CONTINUATION_ENDING_CONTEXT_CHARACTERS :].strip()
        content_digest = hashlib.sha256(
            re.sub(r"\s+", "", content).encode("utf-8")
        ).hexdigest()
        return (
            "只输出当前场景新增的连续小说正文，不要复述、重写或总结已有正文，"
            "不要标题、说明或 Markdown。保持同一 POV、地点、"
            "人物位置和冲突，继续推进到 Scene Contract 的 exit_state。\n"
            f"REMAINING_NON_WHITESPACE_TARGET={max(0, remaining)}\n"
            f"{cls._length_target_guidance(contract, current_content=content)}"
            f"CONTINUATION_CALL={continuation_call}/{maximum_calls}\n"
            f"REQUIRED_PROGRESSION_STRATEGY={strategy}\n"
            f"{cls._prose_balance_contract()}"
            f"{cls._causal_continuity_contract()}"
            "在新增正文中补齐尚未出现的必需词和状态证据；状态证据列表是"
            "可接受的替代短语，只需至少出现一个。不得使用后续场景的保留词。\n"
            f"MISSING_REQUIRED_TERMS={json.dumps(missing_required, ensure_ascii=False)}\n"
            f"MISSING_STATE_CHANGE_MARKERS={json.dumps(missing_state, ensure_ascii=False)}\n"
            f"CONTRACT_REQUIRED_TERMS={json.dumps(required, ensure_ascii=False)}\n"
            f"CONTRACT_STATE_CHANGE_MARKERS={json.dumps(state, ensure_ascii=False)}\n"
            f"CHAPTER_CONTEXT={json.dumps(cls._plan_context(plan, contract), ensure_ascii=False)}\n"
            f"SCENE_CONTRACT={json.dumps(cls._writer_contract_context(contract), ensure_ascii=False)}\n"
            + feedback_text
            + rejection_text
            + f"CURRENT_SCENE_SHA256={content_digest}\n"
            + "为避免锚定和回抄，较早正文已省略；下面只提供衔接所需的结尾。\n"
            + f"CURRENT_SCENE_ENDING_BEGIN\n{ending_context}\nCURRENT_SCENE_ENDING_END\n"
            "输出仅包含需要追加的新正文。"
        )

    @staticmethod
    def _content_characters(content: str) -> int:
        return len(re.sub(r"\s+", "", content))

    @classmethod
    def _new_prose_candidate(cls, existing: str, addition: str) -> str:
        candidate = cls._clean_prose(addition)
        if not candidate:
            return ""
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
        return candidate

    @classmethod
    def _append_new_prose(cls, existing: str, addition: str) -> str:
        candidate = cls._new_prose_candidate(existing, addition)
        if not candidate:
            return existing.strip()
        if not existing.strip():
            return candidate
        return (existing.rstrip() + "\n\n" + candidate).strip()

    @classmethod
    def _continuation_repetition(
        cls,
        existing: str,
        candidate: str,
    ) -> dict[str, object] | None:
        """Find exact repetition introduced by a continuation candidate.

        Existing draft repetition remains untouched for the final deterministic
        gate. Only a repetition whose later occurrence starts in the new
        continuation can cause candidate rejection here.
        """

        existing_compact = re.sub(r"\s+", "", existing)
        candidate_compact = re.sub(r"\s+", "", candidate)
        minimum = cls.REPETITION_MIN_CHARACTERS
        if len(candidate_compact) < minimum:
            return None
        combined = existing_compact + candidate_compact
        boundary = len(existing_compact)
        if len(combined) < minimum * 2:
            return None

        first_positions: dict[str, int] = {}
        strongest: dict[str, object] | None = None
        for second_start in range(len(combined) - minimum + 1):
            window = combined[second_start : second_start + minimum]
            first_start = first_positions.get(window)
            if first_start is None:
                first_positions[window] = second_start
                continue
            if second_start < boundary or second_start - first_start < minimum:
                continue
            character_count = minimum
            while (
                second_start + character_count < len(combined)
                and first_start + character_count < len(combined)
                and combined[first_start + character_count]
                == combined[second_start + character_count]
            ):
                character_count += 1
            if strongest is None or character_count > int(strongest["character_count"]):
                strongest = {
                    "first_position": first_start,
                    "second_position": second_start,
                    "character_count": character_count,
                    "excerpt_sha256": hashlib.sha256(
                        combined[first_start : first_start + character_count].encode("utf-8")
                    ).hexdigest(),
                }
        return strongest

    @classmethod
    def _append_continuation_without_repetition(
        cls,
        existing: str,
        addition: str,
    ) -> tuple[str, dict[str, object] | None]:
        candidate = cls._new_prose_candidate(existing, addition)
        if not candidate:
            return existing.strip(), None
        repetition = cls._continuation_repetition(existing, candidate)
        if repetition is not None:
            return existing.strip(), repetition
        if not existing.strip():
            return candidate, None
        return (existing.rstrip() + "\n\n" + candidate).strip(), None

    @staticmethod
    def _full_scene_retry_prompt(
        initial_prompt: str,
        rejection: dict[str, object],
        *,
        next_call: int,
        maximum_calls: int,
    ) -> str:
        reason = str(rejection.get("rejection_reason") or "exact_repetition")
        if reason == "unchanged_rewrite":
            detail = (
                "上一次完整重写与待修正文逐字相同，已被整体丢弃。"
                "请落实 FEEDBACK，生成有实质变化的当前场景，同时保留无关事实。"
            )
        else:
            detail = (
                "上一次完整候选在自身内部复制了句子或段落，已被整体丢弃。"
                "请从头生成全新的当前场景，不得复用被拒候选的句式或段落。"
            )
        return (
            initial_prompt.rstrip()
            + "\nPREVIOUS_FULL_SCENE_REJECTION="
            + reason
            + ":"
            + str(rejection["character_count"])
            + "\nREJECTED_REPETITION_FINGERPRINT="
            + str(rejection["excerpt_sha256"])[:16]
            + f"\nFULL_SCENE_RETRY_CALL={next_call}/{maximum_calls}\n"
            + detail
        )

    async def _complete_scene(
        self,
        *,
        stage: str,
        plan: object,
        contract: object,
        initial_prompt: str,
        initial_content: str = "",
        feedback: list[str] = (),
        must_differ_from: str = "",
    ) -> tuple[str, list[ChatResponse], str, list[dict[str, object]]]:
        responses: list[ChatResponse] = []
        repetition_rejections: list[dict[str, object]] = []
        content = self._clean_prose(initial_content)
        prompt = initial_prompt
        target = int(getattr(contract, "target_word_count", 0) or 0)
        maximum_calls = self.MAX_SCENE_COMPLETION_CALLS
        calls_executed = 0
        completion_tokens = max(1200, min(6000, max(1, target) * 3))
        if self._uses_deepseek_token_budget(self._provider):
            completion_tokens = max(
                completion_tokens, self.DEEPSEEK_SCENE_COMPLETION_TOKEN_FLOOR
            )
            if stage == "rewrite":
                completion_tokens = max(
                    completion_tokens, self.DEEPSEEK_REWRITE_COMPLETION_TOKEN_FLOOR
                )
        initial_completion_tokens = completion_tokens
        empty_prose_retries = 0
        try:
            while calls_executed < maximum_calls:
                call_index = calls_executed
                call_completion_tokens = completion_tokens
                response = await self._provider.complete(
                    stage=stage,
                    prompt=prompt,
                    max_tokens=call_completion_tokens,
                    temperature=0.65 if stage == "draft" else 0.45,
                    reasoning_effort="medium",
                )
                responses.append(response)
                calls_executed += 1
                if not self._clean_prose(response.content):
                    if (
                        stage == "draft"
                        and self._uses_deepseek_token_budget(self._provider)
                        and response.finish_reason == "length"
                        and empty_prose_retries < self.MAX_DEEPSEEK_EMPTY_PROSE_RETRIES
                    ):
                        empty_prose_retries += 1
                        completion_tokens = max(
                            completion_tokens,
                            self.DEEPSEEK_SCENE_RETRY_COMPLETION_TOKEN_BUDGET,
                        )
                        prompt = (
                            prompt.rstrip()
                            + "\nPREVIOUS_EMPTY_LENGTH_RESPONSE=上一次回复在输出正文前耗尽令牌；"
                            "本次请直接生成场景正文，不要先输出分析或解释。"
                        )
                        continue
                    raise RuntimeError(
                        "empty_prose_response: "
                        f"stage={stage}, finish_reason={response.finish_reason}, "
                        f"max_tokens={call_completion_tokens}"
                    )
                # The larger budget mirrors a single production retry. A later
                # continuation is a new completion and returns to the normal
                # per-scene floor.
                if empty_prose_retries:
                    completion_tokens = initial_completion_tokens
                rejection: dict[str, object] | None = None
                if not content:
                    candidate = self._new_prose_candidate("", response.content)
                    rejection = self._longest_exact_repetition(candidate)
                    if rejection is not None:
                        rejected_excerpt = str(rejection.pop("excerpt", ""))
                        rejection["excerpt_sha256"] = hashlib.sha256(
                            rejected_excerpt.encode("utf-8")
                        ).hexdigest()
                        compensation_granted = maximum_calls < (
                            self.MAX_SCENE_COMPLETION_CALLS
                            + self.MAX_REPETITION_COMPENSATION_CALLS
                        )
                        if compensation_granted:
                            maximum_calls += 1
                        rejection = {
                            "stage": stage,
                            "rejection_scope": "full_scene",
                            "rejection_reason": "exact_repetition",
                            "call_index": call_index + 1,
                            "compensation_granted": compensation_granted,
                            **rejection,
                        }
                        repetition_rejections.append(rejection)
                        prompt = self._full_scene_retry_prompt(
                            initial_prompt,
                            rejection,
                            next_call=calls_executed + 1,
                            maximum_calls=maximum_calls,
                        )
                        continue
                    candidate_compact = re.sub(r"\s+", "", candidate)
                    source_compact = re.sub(r"\s+", "", must_differ_from)
                    if (
                        stage == "rewrite"
                        and source_compact
                        and candidate_compact == source_compact
                    ):
                        compensation_granted = maximum_calls < (
                            self.MAX_SCENE_COMPLETION_CALLS
                            + self.MAX_REPETITION_COMPENSATION_CALLS
                        )
                        if compensation_granted:
                            maximum_calls += 1
                        rejection = {
                            "stage": stage,
                            "rejection_scope": "full_scene",
                            "rejection_reason": "unchanged_rewrite",
                            "call_index": call_index + 1,
                            "compensation_granted": compensation_granted,
                            "first_position": 0,
                            "second_position": 0,
                            "character_count": len(candidate_compact),
                            "excerpt_sha256": hashlib.sha256(
                                candidate_compact.encode("utf-8")
                            ).hexdigest(),
                        }
                        repetition_rejections.append(rejection)
                        prompt = self._full_scene_retry_prompt(
                            initial_prompt,
                            rejection,
                            next_call=calls_executed + 1,
                            maximum_calls=maximum_calls,
                        )
                        continue
                    content = candidate
                else:
                    content, rejection = self._append_continuation_without_repetition(
                        content,
                        response.content,
                    )
                    if rejection is not None:
                        compensation_granted = maximum_calls < (
                            self.MAX_SCENE_COMPLETION_CALLS
                            + self.MAX_REPETITION_COMPENSATION_CALLS
                        )
                        if compensation_granted:
                            maximum_calls += 1
                        rejection = {
                            "stage": stage,
                            "rejection_scope": "continuation",
                            "rejection_reason": "exact_repetition",
                            "call_index": call_index + 1,
                            "compensation_granted": compensation_granted,
                            **rejection,
                        }
                        repetition_rejections.append(rejection)
                target_reached = (
                    target <= 0
                    or self._content_characters(content)
                    >= int(target * self.LENGTH_TARGET_RATIO)
                )
                if target_reached or calls_executed >= maximum_calls:
                    break
                prompt = self._continuation_prompt(
                    plan,
                    contract,
                    content,
                    target - self._content_characters(content),
                    feedback=feedback,
                    repetition_rejection_characters=(
                        int(rejection["character_count"])
                        if rejection is not None
                        else 0
                    ),
                    repetition_rejection_fingerprint=(
                        str(rejection["excerpt_sha256"])
                        if rejection is not None
                        else ""
                    ),
                    continuation_call=calls_executed + 1,
                    maximum_calls=maximum_calls,
                )
        except Exception as exc:
            return (
                content or self._clean_prose(must_differ_from),
                responses,
                str(exc)[:2000],
                repetition_rejections,
            )
        return (
            content or self._clean_prose(must_differ_from),
            responses,
            "",
            repetition_rejections,
        )

    def _review_prompt(
        self, content: str, chapter_number: int, *,
        plan: ChapterPlan | None = None, scene_plan: ScenePlan | None = None,
        scene_contents: Sequence[str] | None = None,
    ) -> str:
        # Reuse the production parser's exact schema while omitting all domain
        # grounding calls. Candidate facts/state proposals are explicitly empty.
        context: dict[str, object] = {
            "actual_non_whitespace_characters": self._content_characters(content),
            "length_target_ratio": self.LENGTH_TARGET_RATIO,
            "length_measurement": "non_whitespace_characters",
        }
        if plan is not None:
            context["chapter_plan"] = plan.model_dump(mode="json")
        scenes = list(getattr(scene_plan, "scenes", []))
        if scene_contents is not None:
            if len(scenes) != len(scene_contents):
                raise ValueError("review scene coordinates do not match scene contents")
            if "\n\n".join(scene_contents) != content:
                raise ValueError("review scene contents do not match current chapter")
            length_reasons = self._scene_length_gate_reasons(scene_plan, scene_contents)
            context["scenes"] = [
                {
                    "scene_contract": scene.model_dump(mode="json"),
                    "actual_non_whitespace_characters": self._content_characters(body),
                    "length_gate_reasons": [
                        reason for reason in length_reasons
                        if reason.startswith(f"scene_length_below_target:{scene.scene_id}:")
                    ],
                }
                for scene, body in zip(scenes, scene_contents, strict=True)
            ]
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
            "重点检查 CAUSAL_CONTINUITY_CONTRACT：每个新事实、人物知识、地点变化、"
            "物件状态和对话前提是否有正文来源；是否把当前场景才发生的行动提前写成"
            "既成回忆；是否存在信息从场外无解释地跳入当前场景。发现任一实质因果跳步"
            "或同一行动前后重复发生，必须在 issues 中给出连续原句证据并 approved=false。"
            "状态锚点只能首次建立一次，再次提及时必须带来新的动作、信息或风险；"
            "同时核对数字/次数/先后顺序账本、人物当前目标是否漂移，以及 POV 是否越过"
            "当前角色可观察范围；规则已经解释后不得无新后果地重复说明。"
            "逐项执行 CAUSAL_BRIDGE_CHECKLIST：地点跃迁是否说明动机、目的地来源和行动过渡；"
            "条件性怀疑是否仍被标成怀疑，或有新证据才升级；对话前提是否在发问前由可观察"
            "信息建立；推断结论是否由证据逐步支持并保留合理替代解释；主观意图判断是否与"
            "客观动作区分；比喻意象是否连贯自然。任何一项存在实质缺口，都应引用连续原句"
            "列出 issue 并 approved=false，不能仅因句子流畅或证据引文匹配就放行。"
            "尤其检查具体编号、日期、次数、数量和测量值是否逐字有当前正文证据；没有"
            "来源的具体值属于因果跳步，必须在 issues 中指出。还要核对物件交接后的"
            "持有者/位置是否一致，以及地点切换是否有动作或场景过渡。"
            f"每场长度门槛为对应 target_word_count 的 {self.LENGTH_TARGET_RATIO:.0%}；"
            "系统已提供实际计数和确定性门结果，按该信息核对，不要猜测。"
            "同时检查 POV 即时心理反应是否让选择可信、具体感官环境是否塑造当前"
            "压力；两者必须服务行动、判断或风险。检查句子搭配和比喻是否自然成立，"
            "以及首次出现的世界观/机制/组织/器物专名是否在同句或相邻句给出功能、"
            "状态或后果；术语本身可以保留，但读者不能只能靠猜测理解。只在存在实质问题时列入 issues，"
            "不得因装饰性抒情较少而机械扣分，也不得要求用景物或内心独白填字数。"
            f"每个 issue.evidence 必须逐字引用正文中一段连续原句，长度不得超过 {self.MAX_REVIEW_EVIDENCE_CHARACTERS} 字符；"
            "不得拼接多处引文。若比较判断无法由该长度内的一段连续引文支持，应拆为各自有证据的问题；"
            "无法安全拆分时保留未解决状态，不要输出超长引文。"
            "涉及两处内容的比较时，引用覆盖两处及其中间文字的连续原文，保留换行和先后顺序；"
            "不能只引用一处就断言两处重复或矛盾。核对事件时序，不能把后文反应当成前文动机。"
            "审核上下文中的计划是预期目标，不是已发生事实；不得用计划代替正文证据。"
            "长度使用系统提供的非空白字符计数与确定性门禁结果；未提供分场长度时，"
            "不得因正文未标注 target_word_count 就判长度失败。节奏问题须单独引用正文。"
            "明确区分角色可观察的动作、角色自述、历史回忆、主观猜测和客观确认。"
            "角色以她觉得、像是、也许等表达对他人意图的猜测，本身不等于进入他人内心；"
            "仍须检查是否随后把猜测当成事实。历史回忆须核对 opening_state 和正文来源，"
            "不能仅因没有现场重演就判无来源；角色自述可解释物件来历，不能自动证明其真实。"
            "存在实质问题时 approved=false。\n"
            f"{prose_naturalness_contract(review=True)}"
            "REVIEW_CONTEXT_BEGIN\n"
            f"{json.dumps(context, ensure_ascii=False)}\nREVIEW_CONTEXT_END\n"
            f"chapter_number={chapter_number}\nCHAPTER_BEGIN\n{content}\nCHAPTER_END"
        )

    @staticmethod
    def _review_evidence_audit(
        review: ReviewReport, content: str, *, stage: str,
    ) -> dict[str, object]:
        """Audit quotations without treating a matched quote as a valid verdict."""
        records = []
        for index, issue in enumerate(review.issues):
            evidence = issue.evidence.strip()
            matched = bool(evidence) and evidence in content
            # Allow a single wrapping quote pair, but preserve internal punctuation
            # and whitespace. Joining fragments or normalizing prose is unsafe here.
            if not matched and len(evidence) >= 2:
                pairs = {"\"": "\"", "'": "'", "“": "”", "‘": "’", "「": "」", "『": "』"}
                if pairs.get(evidence[0]) == evidence[-1]:
                    evidence = evidence[1:-1]
                    matched = bool(evidence) and evidence in content
            records.append({
                "issue_index": index, "issue_id": issue.issue_id,
                "evidence_matched": matched,
                "evidence_characters": len(issue.evidence),
                "evidence_within_limit": (
                    len(issue.evidence) <= BenchmarkService.MAX_REVIEW_EVIDENCE_CHARACTERS
                ),
            })
        return {
            "stage": stage,
            "content_sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
            "review_report": review.model_dump(mode="json"),
            "issues": records,
            "gate_reasons": [
                f"review_evidence_not_in_current_content:{item['issue_index']}"
                for item in records if not item["evidence_matched"]
            ] + [
                f"review_evidence_over_length_limit:{item['issue_index']}"
                for item in records if not item["evidence_within_limit"]
            ],
        }

    @staticmethod
    def _has_overlong_review_evidence(
        audits: Sequence[dict[str, object]],
    ) -> bool:
        if not audits:
            return False
        gate_reasons = audits[-1].get("gate_reasons", [])
        return any(
            str(reason).startswith("review_evidence_over_length_limit:")
            for reason in gate_reasons
        )

    def _review_schema_failure_sample(
        self,
        *,
        scenario: BenchmarkScenario,
        digest: str,
        draft: str,
        final_content: str,
        metrics: list[BenchmarkStageMetrics],
        validations: Sequence[object],
        review_audits: Sequence[dict[str, object]],
        stage: str,
    ) -> BenchmarkSampleReport:
        return BenchmarkSampleReport(
            sample_id=f"{scenario.scenario_id}-{digest[:12]}",
            scenario_id=scenario.scenario_id,
            scenario_label=scenario.label,
            target_characters=scenario.target_characters,
            fixture_digest=digest,
            provider=self._provider.name,
            model=self._provider.model,
            status="parse_error",
            draft_content=draft,
            final_content=final_content,
            stage_metrics=metrics,
            scene_validations=list(validations),  # type: ignore[arg-type]
            error=(
                f"{stage}_evidence_exceeds_schema_limit:"
                f"{self.MAX_REVIEW_EVIDENCE_CHARACTERS}"
            ),
            machine_quality={
                "review_audits": list(review_audits),
                "review_schema_failure": "evidence_length_exceeds_contract",
                "max_review_evidence_characters": self.MAX_REVIEW_EVIDENCE_CHARACTERS,
            },
        )

    @classmethod
    def _review_evidence_source_context(
        cls, review: ReviewReport, content: str, invalid_indices: Sequence[int],
    ) -> list[dict[str, object]]:
        """Show omitted prose only when every paragraph fragment is unique.

        These are source excerpts for another review, never repaired evidence or
        an assertion that the original finding is supported by the excerpt.
        """
        contexts: list[dict[str, object]] = []
        for index in invalid_indices:
            fragments = review.issues[index].evidence.strip().split("\n\n")
            if len(fragments) < 2 or any(not part for part in fragments):
                continue
            offsets = [content.find(part) for part in fragments]
            if any(
                start < 0 or content.find(part, start + 1) >= 0
                for part, start in zip(fragments, offsets, strict=True)
            ):
                continue
            ordered = all(
                start + len(part) <= next_start
                for part, start, next_start in zip(fragments, offsets, offsets[1:])
            )
            record: dict[str, object] = {
                "issue_index": index,
                "fragment_start_offsets": offsets,
                "fragment_order_matches_content": ordered,
            }
            start = min(offsets)
            end = max(offset + len(part) for part, offset in zip(fragments, offsets, strict=True))
            if end - start <= cls.MAX_REVIEW_EVIDENCE_CONTEXT_CHARACTERS:
                record.update({
                    "source_start_offset": start,
                    "source_end_offset": end,
                    "continuous_source_excerpt": content[start:end],
                })
            contexts.append(record)
        return contexts

    async def _review_with_evidence_retry(
        self, *, stage: str, prompt: str, content: str, chapter_number: int,
        responses: list[ChatResponse], audits: list[dict[str, object]],
    ) -> ReviewReport:
        """Retry an invalid quotation once, without changing the candidate."""
        retry_feedback = ""
        for attempt in range(self.MAX_REVIEW_EVIDENCE_ATTEMPTS):
            request_prompt = prompt + retry_feedback
            review_tokens = 3000
            if self._uses_deepseek_token_budget(self._provider):
                review_tokens = (
                    self.DEEPSEEK_REVIEW_RETRY_TOKEN_FLOOR
                    if attempt else self.DEEPSEEK_REVIEW_TOKEN_FLOOR
                )
            response = await self._provider.complete(
                stage=stage, prompt=request_prompt,
                max_tokens=review_tokens, temperature=0.1,
                reasoning_effort=self.REVIEW_REASONING_EFFORT,
            )
            responses.append(response)
            review = self._parse_review(response.content, chapter_number)
            audit = self._review_evidence_audit(review, content, stage=stage)
            audit["attempt"] = attempt + 1
            audit["requested_max_tokens"] = review_tokens
            audit["request_prompt_sha256"] = hashlib.sha256(
                request_prompt.encode("utf-8")
            ).hexdigest()
            audit["review_evidence_recheck_version"] = self.REVIEW_EVIDENCE_RECHECK_VERSION
            audits.append(audit)
            if not audit["gate_reasons"]:
                return review
            invalid_issue_indices = [
                item["issue_index"]
                for item in audit["issues"]
                if not item["evidence_matched"] or not item["evidence_within_limit"]
            ]
            recheck_context = {
                "content_sha256": audit["content_sha256"],
                "invalid_issue_indices": invalid_issue_indices,
                "previous_review": audit["review_report"],
                "source_context": self._review_evidence_source_context(
                    review, content, invalid_issue_indices,
                ),
            }
            retry_feedback = (
                "\nREVIEW_EVIDENCE_RECHECK_BEGIN\n"
                f"{self.REVIEW_EVIDENCE_RECHECK_VERSION}\n"
                "上次审核的下列引文不符合证据合同。请重新审核上面的同一份正文，"
                "返回完整 JSON 审核报告。每条 issue.evidence 必须是当前正文中的一段"
                f"连续原文子串，长度不得超过 {self.MAX_REVIEW_EVIDENCE_CHARACTERS} 字符，"
                "逐字保留标点、空白和先后顺序；不得从不同位置拼接，"
                "不得调换顺序、省略中间文字或用省略号代替。即使两段文字各自在正文中，"
                "只要中间隔有未引用内容，合并成一条 evidence 就不合格。"
                "若重复、矛盾或动机判断依赖两处内容，须引用覆盖两处及其中间文字的最短"
                "连续原文，不能仅凭其中一句证明比较结论。核对原文时序，不能把后文反应"
                "当成前文动机。只从 CHAPTER_BEGIN/CHAPTER_END 内取证，下面旧报告是待复核"
                "判断，不是正文或新的证据来源；不得改写正文、复用旧稿引文或伪造引文。"
                "source_context 仅在引文各段可唯一定位时提供原文位置及未删节的连续上下文；"
                "fragment_order_matches_content=false 表示旧引文颠倒了正文顺序。"
                "连续上下文不是系统对问题成立的背书，先核对其中是否已有解释、反证或新作用，"
                "再决定保留或纠正判断；若保留且该上下文支持问题，可直接逐字引用，不能再省略中间文字。"
                "保留有当前正文支持的真实问题及严重性；不能仅为消除引文错误而"
                "删除真实问题、提高分数或设置 approved=true。"
                "如果某项判断确实没有正文支持，应纠正该判断；仅在判断确实不成立时"
                "才可删除该问题。若判断成立却无法用长度限制内的连续证据支持，保留问题并明确"
                "说明取证未完成，approved=false；不得超长引用，也不得缩成失去支持力的短引文来过关。\n"
                f"{json.dumps(recheck_context, ensure_ascii=False)}\n"
                "REVIEW_EVIDENCE_RECHECK_END\n"
            )
        return review

    @staticmethod
    def _feedback(committee: object, scene_id: str | None = None) -> list[str]:
        findings = getattr(committee, "findings", [])
        values = [
            f"{item.critic}:{item.code}:{item.issue} 修复建议：{item.recommendation}"
            for item in findings
            if scene_id is None or item.scene_id in {None, scene_id}
        ]
        values.extend(
            str(item)
            for item in getattr(committee, "hard_gate_failures", [])
            if scene_id is None
            or not str(item).startswith("scene_contract:")
            or str(item).startswith(f"scene_contract:{scene_id}:")
        )
        values.extend(
            str(item)
            for item in getattr(committee, "targeted_rewrite_plan", [])
            if scene_id is None
            or not str(item).startswith("scene:")
            or str(item).startswith(f"scene:{scene_id}:")
        )
        return list(dict.fromkeys(values)) or ["提高低于质量门槛的维度，不改变 Chapter Plan。"]

    @staticmethod
    def _rewrite_target_scene_ids(
        committee: object,
        scene_ids: Sequence[str],
    ) -> tuple[str, list[str]]:
        """Apply a scene boundary only when every finding is safely located."""

        known = list(dict.fromkeys(str(item) for item in scene_ids if str(item)))
        boundary = getattr(committee, "rewrite_scope", None)
        affected = {
            str(item)
            for item in getattr(boundary, "affected_scene_ids", [])
            if str(item)
        }
        findings = list(getattr(committee, "findings", []))
        safely_located = (
            getattr(boundary, "scope", None) == "scene"
            and bool(getattr(boundary, "preserve_unaffected_scenes", False))
            and bool(affected)
            and affected.issubset(set(known))
            and all(
                getattr(item, "rewrite_scope", None) == "scene"
                and getattr(item, "scene_id", None) in affected
                for item in findings
            )
        )
        if safely_located:
            return "scene", [item for item in known if item in affected]
        return "chapter", known

    @classmethod
    def _localize_scene_findings(
        cls,
        committee: object,
        scene_ids: Sequence[str],
        scene_contents: Sequence[str],
        *,
        stage: str,
    ) -> tuple[object, list[dict[str, str]]]:
        """Fill a missing scene coordinate only from unique exact evidence."""

        boundary = getattr(committee, "rewrite_scope", None)
        if (
            getattr(boundary, "scope", None) != "scene"
            or not bool(getattr(boundary, "preserve_unaffected_scenes", False))
        ):
            return committee, []
        known = [str(item) for item in scene_ids]
        if len(known) != len(scene_contents) or not all(known):
            return committee, []
        localized = committee.model_copy(deep=True)  # type: ignore[attr-defined]
        records: list[dict[str, str]] = []
        normalized_scenes = [re.sub(r"\s+", "", str(item)) for item in scene_contents]
        for finding in getattr(localized, "findings", []):
            if (
                getattr(finding, "rewrite_scope", None) != "scene"
                or getattr(finding, "scene_id", None)
            ):
                continue
            evidence = str(getattr(finding, "evidence", "") or "").strip()
            evidence = evidence.strip(" \t\r\n\"'“”‘’「」『』")
            normalized = re.sub(r"\s+", "", evidence)
            if len(normalized) < cls.FINDING_EVIDENCE_MIN_CHARACTERS:
                continue
            matches = [
                known[index]
                for index, content in enumerate(normalized_scenes)
                if normalized in content
            ]
            if len(matches) != 1:
                continue
            finding.scene_id = matches[0]
            records.append({
                "stage": stage,
                "finding_id": str(getattr(finding, "finding_id", "")),
                "scene_id": matches[0],
                "evidence_sha256": hashlib.sha256(
                    normalized.encode("utf-8")
                ).hexdigest(),
            })
        if records:
            affected = {
                str(item)
                for item in getattr(localized.rewrite_scope, "affected_scene_ids", [])
                if str(item)
            }
            affected.update(item["scene_id"] for item in records)
            localized.rewrite_scope.affected_scene_ids = [
                item for item in known if item in affected
            ]
        return localized, records

    @staticmethod
    def _contract_repair_feedback(validation: object) -> list[str]:
        scene_id = str(getattr(validation, "scene_id", ""))
        codes = [
            str(item)
            for item in getattr(validation, "violation_codes", [])
            if str(item)
        ]
        return [
            f"scene_contract:{scene_id}:{code}"
            for code in codes
        ] or [f"scene_contract:{scene_id}:invalid"]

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
    def _state_anchor_fingerprints(cls, sentence: str) -> list[tuple[str, str]]:
        """Extract bounded fingerprints for physical/object state anchors.

        This is intentionally not a Chinese NLP parser. A marker contributes a
        short local window, and later comparison requires both a strong local
        overlap and two independent categories (position plus object/body).
        That keeps ordinary repeated names or thematic words out of the gate.
        """

        value = re.sub(r"\s+", "", str(sentence or ""))
        fingerprints: list[tuple[str, str]] = []
        for category, marker in cls._STATE_ANCHOR_MARKERS:
            start_at = 0
            while True:
                index = value.find(marker, start_at)
                if index < 0:
                    break
                start = max(0, index - 6)
                end = min(len(value), index + len(marker) + 8)
                window = value[start:end]
                normalized = re.sub(
                    f"[{re.escape(cls._STATE_ANCHOR_STOP_CHARACTERS)}]",
                    "",
                    window,
                )
                if len(normalized) >= 4:
                    item = (category, normalized)
                    if item not in fingerprints:
                        fingerprints.append(item)
                start_at = index + len(marker)
        return fingerprints

    @classmethod
    def _matching_state_anchor_categories(
        cls,
        left: str,
        right: str,
    ) -> set[str]:
        matches: set[str] = set()
        left_fingerprints = cls._state_anchor_fingerprints(left)
        right_fingerprints = cls._state_anchor_fingerprints(right)
        for left_category, left_value in left_fingerprints:
            for right_category, right_value in right_fingerprints:
                common = SequenceMatcher(
                    None,
                    left_value,
                    right_value,
                    autojunk=False,
                ).find_longest_match(
                    0,
                    len(left_value),
                    0,
                    len(right_value),
                ).size
                if common < cls.SEMANTIC_STATE_REPETITION_MIN_COMMON_CHARACTERS:
                    continue
                # Keep the category from the later paragraph: it is the
                # paragraph whose repeated state we are deciding whether to
                # flag.
                matches.add(right_category)
        return matches

    @classmethod
    def _has_meaningful_state_progression(cls, text: str) -> bool:
        value = str(text or "")
        if any(mark in value for mark in ("“", "”", "\"", "‘", "’")):
            return True
        return any(marker in value for marker in cls._STATE_PROGRESSION_MARKERS)

    @classmethod
    def _semantic_state_repetition_reasons(
        cls,
        scene_plan: object,
        scene_contents: Sequence[str],
    ) -> list[str]:
        """Find adjacent paragraphs that re-establish unchanged physical state.

        The detector only considers adjacent paragraphs inside one scene. It
        requires two independent anchor categories and ignores the case where
        the repeated paragraph (or its remaining tail) contains a concrete
        action, new information, dialogue, or risk marker.
        """

        reasons: list[str] = []
        scenes = list(getattr(scene_plan, "scenes", []))
        for contract, content in zip(scenes, scene_contents, strict=True):
            paragraphs = [
                item.strip()
                for item in re.split(r"\n\s*\n", str(content or ""))
                if item.strip()
            ]
            if len(paragraphs) < 2:
                continue
            for paragraph_index in range(1, len(paragraphs)):
                previous_sentences = [
                    item.strip()
                    for item in re.split(
                        r"(?<=[。！？!?；])\s*", paragraphs[paragraph_index - 1]
                    )
                    if item.strip()
                ]
                current_sentences = [
                    item.strip()
                    for item in re.split(
                        r"(?<=[。！？!?；])\s*", paragraphs[paragraph_index]
                    )
                    if item.strip()
                ]
                flagged = False
                for current_index, current_sentence in enumerate(current_sentences):
                    current_anchors = cls._state_anchor_fingerprints(current_sentence)
                    if not current_anchors:
                        continue
                    for previous_sentence in previous_sentences:
                        categories = cls._matching_state_anchor_categories(
                            previous_sentence,
                            current_sentence,
                        )
                        if len(categories) < cls.SEMANTIC_STATE_REPETITION_MIN_ANCHOR_CATEGORIES:
                            continue
                        remaining = "。".join(current_sentences[current_index:])
                        if cls._has_meaningful_state_progression(remaining):
                            continue
                        scene_id = str(getattr(contract, "scene_id", ""))
                        reasons.append(
                            f"scene:{scene_id}:semantic_state_repetition:"
                            f"p{paragraph_index}-p{paragraph_index + 1}:"
                            f"anchors={len(categories)}"
                        )
                        flagged = True
                        break
                    if flagged:
                        break
        return list(dict.fromkeys(reasons))

    @staticmethod
    def _is_repetition_gate_reason(value: object) -> bool:
        reason = str(value)
        return reason.startswith((
            "intra_chapter_repetition:",
            "intra_scene_repetition:",
        )) or "semantic_state_repetition:" in reason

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
        reasons.extend(cls._semantic_state_repetition_reasons(scene_plan, scene_contents))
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
        repetition_rejections: list[dict[str, object]] = []
        scene_contents: list[str] = []
        try:
            for index, contract in enumerate(scene_plan.scenes):
                content, responses, error, rejected = await self._complete_scene(
                    stage="draft",
                    plan=plan,
                    contract=contract,
                    initial_prompt=self._draft_prompt(
                        plan,
                        contract,
                        scene_contents[-1] if scene_contents else "",
                        scene_plan.scenes[index - 1].exit_state if index else "",
                    ),
                )
                draft_responses.extend(responses)
                repetition_rejections.extend(rejected)
                scene_contents.append(content)
                if error:
                    raise RuntimeError(error)
        except Exception as exc:
            partial_draft = "\n\n".join(scene_contents).strip()
            metrics.append(self._metric(
                "draft", draft_responses, failed_calls=1, error=str(exc),
                content_characters=self._content_characters(partial_draft),
            ))
            return BenchmarkSampleReport(
                sample_id=f"{scenario.scenario_id}-{digest[:12]}",
                scenario_id=scenario.scenario_id,
                scenario_label=scenario.label,
                target_characters=scenario.target_characters,
                fixture_digest=digest,
                provider=self._provider.name,
                model=self._provider.model,
                status="provider_error",
                draft_content=partial_draft,
                final_content=partial_draft,
                stage_metrics=metrics,
                error=str(exc)[:2000],
            )
        draft = "\n\n".join(scene_contents)
        metrics.append(self._metric("draft", draft_responses, content_characters=len(re.sub(r"\s+", "", draft))))
        validator = SceneContractValidator()
        validations = validator.validate_plan(scene_plan, scene_contents)

        review_responses: list[ChatResponse] = []
        review_audits: list[dict[str, object]] = []
        try:
            review = await self._review_with_evidence_retry(
                stage="review",
                prompt=self._review_prompt(
                    draft, plan.chapter_number, plan=plan,
                    scene_plan=scene_plan, scene_contents=scene_contents,
                ),
                content=draft, chapter_number=plan.chapter_number,
                responses=review_responses, audits=review_audits,
            )
        except (ValueError, TypeError) as exc:
            metrics.append(self._metric("review", review_responses, error=str(exc)))
            return BenchmarkSampleReport(
                sample_id=f"{scenario.scenario_id}-{digest[:12]}", scenario_id=scenario.scenario_id,
                scenario_label=scenario.label, target_characters=scenario.target_characters,
                fixture_digest=digest, provider=self._provider.name, model=self._provider.model,
                status="parse_error", draft_content=draft, final_content=draft,
                stage_metrics=metrics, scene_validations=validations, error=str(exc)[:2000],
                machine_quality={"review_audits": review_audits},
            )
        except Exception as exc:
            metrics.append(self._metric("review", review_responses, failed_calls=1, error=str(exc)))
            return BenchmarkSampleReport(
                sample_id=f"{scenario.scenario_id}-{digest[:12]}", scenario_id=scenario.scenario_id,
                scenario_label=scenario.label, target_characters=scenario.target_characters,
                fixture_digest=digest, provider=self._provider.name, model=self._provider.model,
                status="provider_error", draft_content=draft, final_content=draft,
                stage_metrics=metrics, scene_validations=validations, error=str(exc)[:2000],
                machine_quality={"review_audits": review_audits},
            )
        metrics.append(self._metric("review", review_responses))
        if self._has_overlong_review_evidence(review_audits):
            return self._review_schema_failure_sample(
                scenario=scenario,
                digest=digest,
                draft=draft,
                final_content=draft,
                metrics=metrics,
                validations=validations,
                review_audits=review_audits,
                stage="review",
            )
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
                *review_audits[-1]["gate_reasons"],
            ],
            minimum_overall_score=self._minimum_overall,
            minimum_dimension_score=self._minimum_dimension,
        )
        committee, finding_scene_localizations = self._localize_scene_findings(
            committee,
            [item.scene_id for item in scene_plan.scenes],
            scene_contents,
            stage="review",
        )
        final_content = draft
        rewrite_scope_applied = "none"
        rewrite_target_scene_ids: list[str] = []
        contract_repair_scene_ids: list[str] = []

        if review_audits[-1]["gate_reasons"]:
            return self._final_sample(
                scenario, digest, draft, draft, metrics, validations, committee,
                status="review_required", review_audits=review_audits,
            )

        if committee.decision != "pass":
            rewrite_responses: list[ChatResponse] = []
            revised_scenes = list(scene_contents)
            rewrite_scope_applied, rewrite_target_scene_ids = (
                self._rewrite_target_scene_ids(
                    committee,
                    [item.scene_id for item in scene_plan.scenes],
                )
            )
            rewrite_targets = set(rewrite_target_scene_ids)
            try:
                for index, (contract, content) in enumerate(
                    zip(scene_plan.scenes, scene_contents, strict=True)
                ):
                    if contract.scene_id not in rewrite_targets:
                        continue
                    feedback = self._feedback(committee, contract.scene_id)
                    revised, responses, error, rejected = await self._complete_scene(
                        stage="rewrite",
                        plan=plan,
                        contract=contract,
                        initial_prompt=self._rewrite_prompt(
                            plan,
                            contract,
                            content,
                            feedback,
                            revised_scenes[index - 1] if index else "",
                            scene_plan.scenes[index - 1].exit_state if index else "",
                        ),
                        initial_content="",
                        feedback=feedback,
                        must_differ_from=content,
                    )
                    rewrite_responses.extend(responses)
                    repetition_rejections.extend(rejected)
                    revised_scenes[index] = revised
                    if error:
                        raise RuntimeError(error)

                validations = validator.validate_plan(scene_plan, revised_scenes)
                invalid_by_scene = {
                    item.scene_id: item
                    for item in validations
                    if not item.valid and item.scene_id in rewrite_targets
                }
                for index, (contract, content) in enumerate(
                    zip(scene_plan.scenes, revised_scenes, strict=True)
                ):
                    invalid = invalid_by_scene.get(contract.scene_id)
                    if invalid is None:
                        continue
                    feedback = self._contract_repair_feedback(invalid)
                    repaired, responses, error, rejected = await self._complete_scene(
                        stage="rewrite",
                        plan=plan,
                        contract=contract,
                        initial_prompt=self._rewrite_prompt(
                            plan,
                            contract,
                            content,
                            feedback,
                            revised_scenes[index - 1] if index else "",
                            scene_plan.scenes[index - 1].exit_state if index else "",
                        ),
                        initial_content="",
                        feedback=feedback,
                        must_differ_from=content,
                    )
                    rewrite_responses.extend(responses)
                    repetition_rejections.extend(rejected)
                    revised_scenes[index] = repaired
                    contract_repair_scene_ids.append(contract.scene_id)
                    if error:
                        raise RuntimeError(error)
            except Exception as exc:
                metrics.append(self._metric("rewrite", rewrite_responses, failed_calls=1, error=str(exc)))
                return self._final_sample(
                    scenario, digest, draft, final_content, metrics, validations, committee,
                    status="provider_error", error=str(exc),
                    repetition_rejections=repetition_rejections,
                    rewrite_scope_applied=rewrite_scope_applied,
                    rewrite_target_scene_ids=rewrite_target_scene_ids,
                    contract_repair_scene_ids=contract_repair_scene_ids,
                    finding_scene_localizations=finding_scene_localizations,
                    review_audits=review_audits,
                )
            final_content = "\n\n".join(revised_scenes)
            metrics.append(self._metric(
                "rewrite", rewrite_responses,
                content_characters=len(re.sub(r"\s+", "", final_content)),
            ))
            validations = validator.validate_plan(scene_plan, revised_scenes)
            re_review_responses: list[ChatResponse] = []
            try:
                re_review = await self._review_with_evidence_retry(
                    stage="re_review",
                    prompt=self._review_prompt(
                        final_content, plan.chapter_number, plan=plan,
                        scene_plan=scene_plan, scene_contents=revised_scenes,
                    ),
                    content=final_content, chapter_number=plan.chapter_number,
                    responses=re_review_responses, audits=review_audits,
                )
            except (ValueError, TypeError) as exc:
                metrics.append(self._metric("re_review", re_review_responses, error=str(exc)))
                return self._final_sample(
                    scenario, digest, draft, final_content, metrics, validations, committee,
                    status="parse_error", error=str(exc),
                    repetition_rejections=repetition_rejections,
                    rewrite_scope_applied=rewrite_scope_applied,
                    rewrite_target_scene_ids=rewrite_target_scene_ids,
                    contract_repair_scene_ids=contract_repair_scene_ids,
                    finding_scene_localizations=finding_scene_localizations,
                    review_audits=review_audits,
                )
            except Exception as exc:
                metrics.append(self._metric("re_review", re_review_responses, failed_calls=1, error=str(exc)))
                return self._final_sample(
                    scenario, digest, draft, final_content, metrics, validations, committee,
                    status="provider_error", error=str(exc),
                    repetition_rejections=repetition_rejections,
                    rewrite_scope_applied=rewrite_scope_applied,
                    rewrite_target_scene_ids=rewrite_target_scene_ids,
                    contract_repair_scene_ids=contract_repair_scene_ids,
                    finding_scene_localizations=finding_scene_localizations,
                    review_audits=review_audits,
                )
            metrics.append(self._metric("re_review", re_review_responses))
            if self._has_overlong_review_evidence(review_audits):
                return self._review_schema_failure_sample(
                    scenario=scenario,
                    digest=digest,
                    draft=draft,
                    final_content=final_content,
                    metrics=metrics,
                    validations=validations,
                    review_audits=review_audits,
                    stage="re_review",
                )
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
                ) + review_audits[-1]["gate_reasons"],
                minimum_overall_score=self._minimum_overall,
                minimum_dimension_score=self._minimum_dimension,
            )
            committee, re_review_localizations = self._localize_scene_findings(
                committee,
                [item.scene_id for item in scene_plan.scenes],
                revised_scenes,
                stage="re_review",
            )
            finding_scene_localizations.extend(re_review_localizations)

        return self._final_sample(
            scenario, digest, draft, final_content, metrics, validations, committee,
            status="pass" if committee.decision == "pass" else "review_required",
            repetition_rejections=repetition_rejections,
            rewrite_scope_applied=rewrite_scope_applied,
            rewrite_target_scene_ids=rewrite_target_scene_ids,
            contract_repair_scene_ids=contract_repair_scene_ids,
            finding_scene_localizations=finding_scene_localizations,
            review_audits=review_audits,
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
        repetition_rejections: Sequence[dict[str, object]] = (),
        rewrite_scope_applied: str = "none",
        rewrite_target_scene_ids: Sequence[str] = (),
        contract_repair_scene_ids: Sequence[str] = (),
        finding_scene_localizations: Sequence[dict[str, str]] = (),
        review_audits: Sequence[dict[str, object]] = (),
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
        repetition_rejection_records = [
            item
            for item in repetition_rejections
            if item.get("rejection_reason", "exact_repetition")
            == "exact_repetition"
        ]
        continuation_rejections = [
            item
            for item in repetition_rejection_records
            if item.get("rejection_scope", "continuation") == "continuation"
        ]
        full_scene_rejections = [
            item
            for item in repetition_rejection_records
            if item.get("rejection_scope") == "full_scene"
        ]
        unchanged_rewrite_rejections = [
            item
            for item in repetition_rejections
            if item.get("rejection_reason") == "unchanged_rewrite"
        ]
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
                "review_audits": list(review_audits),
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
                    self._is_repetition_gate_reason(item)
                    for item in review_reasons
                ),
                "repetition_gate_reasons": [
                    str(item)
                    for item in review_reasons
                    if self._is_repetition_gate_reason(item)
                ],
                "semantic_state_repetition_gate_passed": not any(
                    "semantic_state_repetition:" in str(item)
                    for item in review_reasons
                ),
                "semantic_state_repetition_reasons": [
                    str(item)
                    for item in review_reasons
                    if "semantic_state_repetition:" in str(item)
                ],
                "candidate_rejections": len(repetition_rejections),
                "candidate_rejection_records": list(repetition_rejections),
                "candidate_repetition_rejections": len(repetition_rejection_records),
                "candidate_repetition_rejection_records": repetition_rejection_records,
                "continuation_repetition_rejections": len(continuation_rejections),
                "continuation_repetition_rejection_records": continuation_rejections,
                "full_scene_repetition_rejections": len(full_scene_rejections),
                "full_scene_repetition_rejection_records": full_scene_rejections,
                "unchanged_rewrite_rejections": len(unchanged_rewrite_rejections),
                "unchanged_rewrite_rejection_records": unchanged_rewrite_rejections,
                "rewrite_scope_applied": rewrite_scope_applied,
                "rewrite_target_scene_ids": list(rewrite_target_scene_ids),
                "contract_repair_scene_ids": list(contract_repair_scene_ids),
                "contract_repair_attempts": len(contract_repair_scene_ids),
                "finding_scene_localizations": list(finding_scene_localizations),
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
                "generation_reasoning_effort": "medium",
                "scene_length_target_guidance_version": (
                    self.LENGTH_TARGET_GUIDANCE_VERSION
                ),
                "empty_length_response_policy": (
                    "deepseek_draft_one_retry_with_24000_tokens"
                ),
                "max_review_evidence_attempts": self.MAX_REVIEW_EVIDENCE_ATTEMPTS,
                "deepseek_review_token_floor": self.DEEPSEEK_REVIEW_TOKEN_FLOOR,
                "deepseek_review_retry_token_floor": self.DEEPSEEK_REVIEW_RETRY_TOKEN_FLOOR,
                "review_evidence_policy": "exact_quote_recheck_once_then_stop",
                "review_evidence_recheck_version": self.REVIEW_EVIDENCE_RECHECK_VERSION,
                "max_review_evidence_characters": self.MAX_REVIEW_EVIDENCE_CHARACTERS,
                "prose_naturalness_version": PROSE_NATURALNESS_VERSION,
                "review_evidence_scope_version": REVIEW_EVIDENCE_SCOPE_VERSION,
                "review_prose_contract_sha256": hashlib.sha256(
                    prose_naturalness_contract(review=True).encode("utf-8")
                ).hexdigest(),
                "prose_naturalness_sha256": hashlib.sha256(
                    prose_naturalness_contract().encode("utf-8")
                ).hexdigest(),
                "fixture_profiles": sorted({item.fixture_profile for item in selected}),
                "authoritative_storage_used": False,
                "canon_written": False,
                "manuscript_written": False,
                "story_state_written": False,
                "orchestration_written": False,
                "input_cost_per_million": self._input_cost,
                "output_cost_per_million": self._output_cost,
                "max_scene_completion_calls": self.MAX_SCENE_COMPLETION_CALLS,
                "max_repetition_compensation_calls": (
                    self.MAX_REPETITION_COMPENSATION_CALLS
                ),
                "max_scene_contract_repair_attempts": (
                    self.MAX_SCENE_CONTRACT_REPAIR_ATTEMPTS
                ),
                "deepseek_scene_completion_token_floor": (
                    self.DEEPSEEK_SCENE_COMPLETION_TOKEN_FLOOR
                ),
                "deepseek_scene_retry_completion_token_budget": (
                    self.DEEPSEEK_SCENE_RETRY_COMPLETION_TOKEN_BUDGET
                ),
                "max_deepseek_empty_prose_retries": (
                    self.MAX_DEEPSEEK_EMPTY_PROSE_RETRIES
                ),
                "deepseek_token_budget_applied": self._uses_deepseek_token_budget(
                    self._provider
                ),
                "deepseek_rewrite_completion_token_floor": (
                    self.DEEPSEEK_REWRITE_COMPLETION_TOKEN_FLOOR
                ),
                "continuation_ending_context_characters": (
                    self.CONTINUATION_ENDING_CONTEXT_CHARACTERS
                ),
                "previous_scene_handoff_characters": (
                    self.PREVIOUS_SCENE_HANDOFF_CHARACTERS
                ),
                "length_target_ratio": self.LENGTH_TARGET_RATIO,
                "repetition_min_characters": self.REPETITION_MIN_CHARACTERS,
                "semantic_state_repetition_min_anchor_categories": (
                    self.SEMANTIC_STATE_REPETITION_MIN_ANCHOR_CATEGORIES
                ),
                "semantic_state_repetition_min_common_characters": (
                    self.SEMANTIC_STATE_REPETITION_MIN_COMMON_CHARACTERS
                ),
                "semantic_state_repetition_policy": "adjacent_state_only",
                "continuation_repetition_policy": "reject_and_reprompt",
                "full_scene_repetition_policy": "reject_and_regenerate",
                "unchanged_rewrite_policy": "reject_and_regenerate",
            },
        )
        return report.with_human_ratings(human_ratings or {})
