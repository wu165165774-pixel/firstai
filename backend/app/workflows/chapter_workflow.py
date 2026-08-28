from __future__ import annotations

import asyncio
import hashlib
import json
import re

from difflib import SequenceMatcher
from json import (
    JSONDecodeError,
    JSONDecoder,
)
from statistics import mean
from typing import Any, Sequence

from pydantic import ValidationError

from app.agents.manager import AgentManager
from app.agents.schemas import AgentContext
from app.consistency.schemas import (
    ConsistencyCheckRequest,
    ConsistencyConflict,
    ConsistencyConstraint,
    ConsistencyConstraintRequest,
    ConsistencyFactCandidate,
)
from app.consistency.service import ConsistencyEngine
from app.llm.schemas import ChatMessage
from app.scene_engine import SceneContract, SceneContractValidator
from app.workflows.grounding import (
    ChapterWorkflowGrounding,
    ChapterWorkflowGroundingService,
    chapter_workflow_grounding_service,
)
from app.workflows.quality import (
    QualityTracker,
    build_revision_diff,
)
from app.workflows.committee import (
    SPECIALIZED_CRITICS,
    ReviewCommittee,
    ReviewCommitteeReport,
)
from app.workflows.schemas import (
    ChapterWorkflowRequest,
    ChapterWorkflowResult,
    ReviewIssue,
    ReviewReport,
    ReviewScores,
    RevisionDiffSummary,
    TrackedIssue,
    WorkflowStep,
    WorkflowUsage,
)


class ReviewOutputParseError(ValueError):
    """
    Raised when ReviewAgent output cannot
    be converted into ReviewReport.
    """


class ChapterWorkflow:
    """
    Generate, review, rewrite, and re-review
    a complete novel chapter.
    """

    _score_dimensions = (
        "continuity",
        "character_consistency",
        "world_consistency",
        "plot_logic",
        "prose_quality",
        "pacing",
    )

    # Review output contains a full scorecard plus grounded fact candidates.
    # A small retry budget can truncate that JSON before it can be parsed.
    _review_retry_min_tokens = 2400
    _review_retry_max_tokens = 6000
    _generation_token_ceiling = 12000
    _cross_chapter_repeat_min_chars = 48
    _cross_chapter_opening_window_chars = 260
    _cross_chapter_opening_repeat_min_chars = 12
    _cross_chapter_opening_repeat_min_similarity = 0.20
    _intra_chapter_repeat_min_chars = 80
    _continuation_overlap_min_chars = 20
    _continuation_overlap_max_chars = 200
    _continuation_ending_excerpt_chars = 400
    _segmented_draft_min_target = 2000
    _segmented_draft_handoff_chars = 500
    _previous_chapter_handoff_chars = 1200
    _generation_previous_chapter_handoff_chars = 400
    # Most continuations satisfy the remaining length in one call. Keep two
    # compensation calls available when deterministic cleanup removes repeated
    # prose introduced by an earlier continuation.
    _continuation_calls_per_revision = 6
    _intra_chapter_cleanup_max_occurrences = 16

    def __init__(
        self,
        agent_manager: AgentManager,
        grounding_service: ChapterWorkflowGroundingService | None = None,
        consistency_service: ConsistencyEngine | None = None,
        scene_checkpoint: dict[str, Any] | None = None,
    ) -> None:

        self._agent_manager = agent_manager
        self._grounding_service = (
            grounding_service
            or chapter_workflow_grounding_service
        )
        self._consistency_service = consistency_service or ConsistencyEngine(
            novel_service=self._grounding_service.novel_service,
        )
        self._scene_checkpoint = dict(scene_checkpoint or {})

    @staticmethod
    def _read_int(
        value: Any,
        name: str,
    ) -> int:

        if value is None:
            return 0

        if isinstance(
            value,
            dict,
        ):

            return int(
                value.get(
                    name,
                    0,
                )
                or 0
            )

        return int(
            getattr(
                value,
                name,
                0,
            )
            or 0
        )

    @classmethod
    def _step_from_result(
        cls,
        stage: str,
        round_index: int,
        result: Any,
        attempt_index: int = 1,
    ) -> WorkflowStep:

        usage = getattr(
            result,
            "usage",
            None,
        )

        metadata = getattr(
            result,
            "metadata",
            None,
        )

        content = str(
            getattr(
                result,
                "content",
                "",
            )
            or ""
        )
        if stage in {"draft", "rewrite"}:
            content = cls._remove_meta_output_blocks(content)

        return WorkflowStep(
            stage=stage,
            round_index=round_index,
            attempt_index=attempt_index,
            agent=str(
                getattr(
                    result,
                    "agent",
                    stage,
                )
            ),
            success=bool(
                getattr(
                    result,
                    "success",
                    True,
                )
            ),
            content=content,
            provider=str(
                getattr(
                    result,
                    "provider",
                    "",
                )
                or ""
            ),
            model=str(
                getattr(
                    result,
                    "model",
                    "",
                )
                or ""
            ),
            finish_reason=getattr(
                result,
                "finish_reason",
                None,
            ),
            prompt_tokens=cls._read_int(
                usage,
                "prompt_tokens",
            ),
            completion_tokens=cls._read_int(
                usage,
                "completion_tokens",
            ),
            total_tokens=cls._read_int(
                usage,
                "total_tokens",
            ),
            latency_ms=float(
                getattr(
                    result,
                    "latency_ms",
                    0.0,
                )
                or 0.0
            ),
            metadata=dict(
                metadata or {}
            ),
        )

    @staticmethod
    def _aggregate_usage(
        steps: list[WorkflowStep],
    ) -> WorkflowUsage:

        return WorkflowUsage(
            prompt_tokens=sum(
                step.prompt_tokens
                for step in steps
            ),
            completion_tokens=sum(
                step.completion_tokens
                for step in steps
            ),
            total_tokens=sum(
                step.total_tokens
                for step in steps
            ),
            latency_ms=sum(
                step.latency_ms
                for step in steps
            ),
        )

    @staticmethod
    def _content_fingerprint(
        content: str,
    ) -> str:

        normalized = " ".join(
            content.split()
        )

        return hashlib.sha256(
            normalized.encode("utf-8")
        ).hexdigest()

    @staticmethod
    def _extract_json_object(
        content: str,
    ) -> dict[str, Any]:

        decoder = JSONDecoder()

        for index, character in enumerate(
            content
        ):

            if character != "{":
                continue

            try:

                value, _ = decoder.raw_decode(
                    content[index:]
                )

            except JSONDecodeError:

                continue

            if isinstance(
                value,
                dict,
            ):

                return value

        raise ReviewOutputParseError(
            "ReviewAgent did not return "
            "a valid JSON object."
        )

    @staticmethod
    def _clamp_score(
        value: Any,
        fallback: float,
    ) -> float:

        try:

            score = float(value)

        except (
            TypeError,
            ValueError,
        ):

            score = fallback

        return round(
            max(
                0.0,
                min(
                    100.0,
                    score,
                ),
            ),
            2,
        )

    @classmethod
    def _normalize_scores(
        cls,
        payload: dict[str, Any],
    ) -> tuple[
        dict[str, float],
        bool,
        bool,
    ]:

        raw_scores = (
            payload.get("scores")
            or payload.get(
                "quality_scores"
            )
        )

        approved = bool(
            payload.get(
                "approved",
                False,
            )
        )

        issues = (
            payload.get("issues")
            or []
        )

        if not isinstance(
            raw_scores,
            dict,
        ):

            penalties = {
                "critical": 45.0,
                "major": 30.0,
                "moderate": 15.0,
                "minor": 5.0,
            }

            highest_penalty = max(
                [
                    penalties.get(
                        str(
                            issue.get(
                                "severity",
                                "",
                            )
                        ).lower(),
                        0.0,
                    )
                    for issue in issues
                    if isinstance(
                        issue,
                        dict,
                    )
                ]
                or [
                    0.0
                ]
            )

            base = (
                90.0
                if approved
                else 72.0
            )

            inferred = max(
                25.0,
                base - highest_penalty,
            )

            return (
                {
                    name: inferred
                    for name
                    in cls._score_dimensions
                }
                | {
                    "overall": inferred
                },
                True,
                False,
            )

        aliases = {
            "continuity": (
                "continuity",
            ),
            "character_consistency": (
                "character_consistency",
                "character",
                "characters",
            ),
            "world_consistency": (
                "world_consistency",
                "world",
                "worldbuilding",
            ),
            "plot_logic": (
                "plot_logic",
                "plot",
                "logic",
            ),
            "prose_quality": (
                "prose_quality",
                "prose",
                "style",
            ),
            "pacing": (
                "pacing",
                "pace",
            ),
        }

        collected: dict[
            str,
            float,
        ] = {}

        raw_values: list[float] = []

        for aliases_for_name in (
            aliases.values()
        ):

            for alias in aliases_for_name:

                if alias not in raw_scores:
                    continue

                try:

                    raw_values.append(
                        float(
                            raw_scores[
                                alias
                            ]
                        )
                    )

                except (
                    TypeError,
                    ValueError,
                ):

                    pass

                break

        scale_by_ten = bool(
            raw_values
            and max(raw_values) <= 10.0
        )

        for name, aliases_for_name in (
            aliases.items()
        ):

            value: Any = None

            for alias in aliases_for_name:

                if alias in raw_scores:

                    value = raw_scores[
                        alias
                    ]
                    break

            if scale_by_ten:

                try:

                    value = (
                        float(value)
                        * 10.0
                    )

                except (
                    TypeError,
                    ValueError,
                ):

                    pass

            collected[name] = (
                cls._clamp_score(
                    value,
                    75.0,
                )
            )

        overall_value = (
            raw_scores.get("overall")
            if "overall" in raw_scores
            else raw_scores.get(
                "overall_score"
            )
        )

        if scale_by_ten:

            try:

                overall_value = (
                    float(overall_value)
                    * 10.0
                )

            except (
                TypeError,
                ValueError,
            ):

                pass

        overall_fallback = mean(
            collected.values()
        )

        collected["overall"] = (
            cls._clamp_score(
                overall_value,
                overall_fallback,
            )
        )

        return (
            collected,
            False,
            scale_by_ten,
        )

    @classmethod
    def _normalize_review_payload(
        cls,
        payload: dict[str, Any],
    ) -> dict[str, Any]:

        normalized = dict(
            payload
        )

        issues = normalized.get(
            "issues",
            [],
        )

        if not isinstance(
            issues,
            list,
        ):

            issues = []

        normalized_issues: list[
            dict[str, Any]
        ] = []

        for issue in issues:

            if not isinstance(
                issue,
                dict,
            ):

                continue

            normalized_issue = dict(
                issue
            )

            normalized_issue.setdefault(
                "issue_id",
                "",
            )

            normalized_issues.append(
                normalized_issue
            )

        normalized["issues"] = (
            normalized_issues
        )

        (
            scores,
            scores_inferred,
            scores_normalized,
        ) = cls._normalize_scores(
            normalized
        )

        normalized["scores"] = scores
        normalized["scores_inferred"] = (
            scores_inferred
        )
        normalized["scores_normalized"] = (
            scores_normalized
        )

        normalized.pop(
            "quality_scores",
            None,
        )

        return normalized

    @classmethod
    def _parse_review(
        cls,
        content: str,
        chapter_number: int | None = None,
    ) -> ReviewReport:

        try:

            payload = cls._extract_json_object(
                content
            )

            normalized = (
                cls
                ._normalize_review_payload(
                    payload
                )
            )

            candidate_facts = normalized.get(
                "candidate_facts"
            )
            if (
                chapter_number is not None
                and isinstance(
                    candidate_facts,
                    list,
                )
            ):
                for candidate in candidate_facts:
                    if isinstance(candidate, dict):
                        # Chapter Plan grounding owns this coordinate;
                        # Review output cannot change it.
                        candidate["chapter_number"] = (
                            chapter_number
                        )

            return ReviewReport.model_validate(
                normalized
            )

        except (
            ValidationError,
            ReviewOutputParseError,
        ) as exc:

            raise ReviewOutputParseError(
                str(exc)
            ) from exc

    @classmethod
    def _parse_review_salvaging_candidate_facts(
        cls,
        content: str,
        chapter_number: int | None = None,
    ) -> tuple[ReviewReport, list[str]]:
        try:
            payload = cls._extract_json_object(content)
            normalized = cls._normalize_review_payload(payload)
            candidate_facts = normalized.get("candidate_facts")
            if not isinstance(candidate_facts, list):
                return ReviewReport.model_validate(normalized), []

            valid_facts: list[dict[str, Any]] = []
            dropped_errors: list[str] = []
            for candidate_index, candidate in enumerate(candidate_facts):
                if isinstance(candidate, dict) and chapter_number is not None:
                    candidate["chapter_number"] = chapter_number
                try:
                    fact = ConsistencyFactCandidate.model_validate(candidate)
                except ValidationError as exc:
                    dropped_errors.append(
                        f"candidate_facts.{candidate_index}: {exc}"
                    )
                    continue
                valid_facts.append(fact.model_dump())

            if not dropped_errors:
                return ReviewReport.model_validate(normalized), []

            normalized["candidate_facts"] = valid_facts
            return ReviewReport.model_validate(normalized), dropped_errors
        except (ValidationError, ReviewOutputParseError) as exc:
            raise ReviewOutputParseError(str(exc)) from exc

    @staticmethod
    def _tracked_issues_json(
        issues: list[TrackedIssue],
    ) -> str:

        return json.dumps(
            [
                issue.model_dump()
                for issue in issues
            ],
            ensure_ascii=False,
            indent=2,
        )

    @staticmethod
    def _content_character_count(content: str) -> int:
        return len(re.sub(r"\s+", "", content))

    @classmethod
    def _trim_continuation_overlap(
        cls,
        existing_content: str,
        continuation: str,
    ) -> tuple[str, int]:
        candidate = continuation.lstrip()
        if not candidate:
            return "", 0

        existing_normalized = re.sub(r"\s+", "", existing_content)
        continuation_characters: list[str] = []
        continuation_raw_ends: list[int] = []
        for raw_index, character in enumerate(candidate):
            if character.isspace():
                continue
            continuation_characters.append(character)
            continuation_raw_ends.append(raw_index + 1)
            if (
                len(continuation_characters)
                >= cls._continuation_overlap_max_chars
            ):
                break

        maximum = min(
            cls._continuation_overlap_max_chars,
            len(existing_normalized),
            len(continuation_characters),
        )
        for overlap in range(
            maximum,
            cls._continuation_overlap_min_chars - 1,
            -1,
        ):
            if (
                existing_normalized[-overlap:]
                != "".join(continuation_characters[:overlap])
            ):
                continue
            raw_end = continuation_raw_ends[overlap - 1]
            return candidate[raw_end:].lstrip(), overlap

        return candidate, 0

    @classmethod
    def _effective_generation_tokens(
        cls,
        configured_tokens: int,
        target_word_count: int,
    ) -> int:
        target_tokens = min(
            max(0, target_word_count) * 2,
            cls._generation_token_ceiling,
        )
        return max(configured_tokens, target_tokens)

    @classmethod
    def _cross_chapter_repetition(
        cls,
        content: str,
        grounding: ChapterWorkflowGrounding | None,
    ) -> dict[str, Any] | None:
        if grounding is None:
            return None

        normalized_content = re.sub(
            r"\s+",
            "",
            cls._strip_leading_meta_output(content),
        )
        if not normalized_content:
            return None

        longest: dict[str, Any] | None = None
        for chapter_number, accepted_content in (
            grounding.accepted_manuscript_continuity
        ):
            normalized_accepted = re.sub(
                r"\s+",
                "",
                accepted_content,
            )
            if not normalized_accepted:
                continue
            match = SequenceMatcher(
                None,
                normalized_content,
                normalized_accepted,
                autojunk=False,
            ).find_longest_match(
                0,
                len(normalized_content),
                0,
                len(normalized_accepted),
            )
            if (
                match.size < cls._cross_chapter_repeat_min_chars
                or (
                    longest is not None
                    and match.size <= int(longest["character_count"])
                )
            ):
                continue
            longest = {
                "chapter_number": chapter_number,
                "character_count": match.size,
                "excerpt": normalized_content[
                    match.a : match.a + min(match.size, 160)
                ],
            }
        return longest

    @classmethod
    def _cross_chapter_opening_repetition(
        cls,
        content: str,
        grounding: ChapterWorkflowGrounding | None,
    ) -> dict[str, Any] | None:
        if grounding is None:
            return None

        normalized_content = re.sub(
            r"\s+",
            "",
            cls._strip_leading_meta_output(content),
        )
        current_opening = normalized_content[
            : cls._cross_chapter_opening_window_chars
        ]
        if len(current_opening) < cls._cross_chapter_opening_repeat_min_chars:
            return None

        strongest: dict[str, Any] | None = None
        for chapter_number, accepted_content in (
            grounding.accepted_manuscript_continuity
        ):
            previous_opening = re.sub(r"\s+", "", accepted_content)[
                : cls._cross_chapter_opening_window_chars
            ]
            if (
                len(previous_opening)
                < cls._cross_chapter_opening_repeat_min_chars
            ):
                continue
            matcher = SequenceMatcher(
                None,
                current_opening,
                previous_opening,
                autojunk=False,
            )
            match = matcher.find_longest_match(
                0,
                len(current_opening),
                0,
                len(previous_opening),
            )
            similarity = matcher.ratio()
            if (
                match.size < cls._cross_chapter_opening_repeat_min_chars
                or similarity
                < cls._cross_chapter_opening_repeat_min_similarity
                or (
                    strongest is not None
                    and similarity <= float(strongest["similarity"])
                )
            ):
                continue
            strongest = {
                "chapter_number": chapter_number,
                "character_count": match.size,
                "similarity": round(similarity, 4),
                "current_excerpt": current_opening[:160],
                "previous_excerpt": previous_opening[:160],
            }
        return strongest

    @classmethod
    def _intra_chapter_repetition(
        cls,
        content: str,
    ) -> dict[str, Any] | None:
        normalized = re.sub(r"\s+", "", content)
        window_size = cls._intra_chapter_repeat_min_chars
        if len(normalized) < window_size * 2:
            return None

        first_positions: dict[str, int] = {}
        final_start = len(normalized) - window_size + 1
        for second_start in range(final_start):
            window = normalized[
                second_start : second_start + window_size
            ]
            first_start = first_positions.get(window)
            if first_start is None:
                first_positions[window] = second_start
                continue
            if second_start - first_start < window_size:
                continue

            character_count = window_size
            while (
                second_start + character_count < len(normalized)
                and normalized[first_start + character_count]
                == normalized[second_start + character_count]
            ):
                character_count += 1

            return {
                "first_position": first_start,
                "second_position": second_start,
                "character_count": character_count,
                "excerpt": normalized[
                    first_start : first_start + min(character_count, 160)
                ],
            }
        return None

    @classmethod
    def _remove_intra_chapter_repetition(
        cls,
        content: str,
    ) -> tuple[str, int, int]:
        cleaned = content
        removed_occurrences = 0
        removed_characters = 0

        for _ in range(cls._intra_chapter_cleanup_max_occurrences):
            repetition = cls._intra_chapter_repetition(cleaned)
            if repetition is None:
                break

            normalized_raw_positions = [
                raw_index
                for raw_index, character in enumerate(cleaned)
                if not character.isspace()
            ]
            normalized_start = int(repetition["second_position"])
            repetition_characters = int(repetition["character_count"])
            normalized_characters = re.sub(r"\s+", "", cleaned)
            while (
                repetition_characters
                > cls._intra_chapter_repeat_min_chars
                and normalized_characters[normalized_start]
                in "。！？!?；;"
            ):
                normalized_start += 1
                repetition_characters -= 1
            normalized_end = normalized_start + repetition_characters
            if (
                normalized_start < 0
                or normalized_end <= normalized_start
                or normalized_end > len(normalized_raw_positions)
            ):
                break

            raw_start = normalized_raw_positions[normalized_start]
            raw_end = normalized_raw_positions[normalized_end - 1] + 1
            before = cleaned[:raw_start].rstrip()
            after = cleaned[raw_end:].lstrip()
            separator = "\n\n" if before and after else ""
            updated = before + separator + after
            if updated == cleaned:
                break

            removed_characters += (
                cls._content_character_count(cleaned)
                - cls._content_character_count(updated)
            )
            removed_occurrences += 1
            cleaned = updated

        return cleaned, removed_occurrences, removed_characters

    @classmethod
    def _append_continuation_without_repetition(
        cls,
        content: str,
        continuation: str,
    ) -> tuple[str, int, int, int, int]:
        continuation = cls._remove_meta_output_blocks(continuation)
        trimmed, overlap_characters = cls._trim_continuation_overlap(
            content,
            continuation,
        )
        appended_characters = cls._content_character_count(trimmed)
        if not appended_characters:
            return content, overlap_characters, 0, 0, 0

        combined = content.rstrip() + "\n\n" + trimmed
        (
            cleaned,
            removed_occurrences,
            removed_characters,
        ) = cls._remove_intra_chapter_repetition(combined)
        return (
            cleaned,
            overlap_characters,
            appended_characters,
            removed_occurrences,
            removed_characters,
        )

    @staticmethod
    def _meta_output_prefix(content: str) -> str | None:
        match = re.search(
            r"^\s*(?:(?:\*{1,2})?\s*(?:revised\s+chapter|"
            r"rewritten\s+chapter|修订后章节|重写后章节|章节正文)"
            r"\s*[:：]\s*(?:\*{1,2})?|[（(]\s*注\s*[:：][^）)\r\n]*[）)])",
            content,
            flags=re.IGNORECASE | re.MULTILINE,
        )
        if match is None:
            return None
        return content[match.start() : min(match.end(), match.start() + 120)]

    @classmethod
    def _strip_leading_meta_output(cls, content: str) -> str:
        prefix = cls._meta_output_prefix(content)
        if prefix is None:
            return content
        start = content.find(prefix)
        if content[:start].strip():
            return content
        return content[start + len(prefix) :].lstrip()

    @staticmethod
    def _remove_meta_output_blocks(content: str) -> str:
        cleaned = re.sub(
            r"\A\s*(?:【[^】\r\n]{1,80}】|第[一二三四五六七八九十百千万\d]+章"
            r"(?:\s+[^\r\n]{0,80})?)\s*(?:\r?\n)+",
            "",
            content,
        )
        cleaned = re.sub(
            r"\A\s*[\u4e00-\u9fffA-Za-z0-9·]{2,40}\s*(?:\r?\n){2,}",
            "",
            cleaned,
        )
        cleaned = re.sub(
            r"(?im)^\s*(?:\*{1,2})?\s*(?:revised\s+chapter|"
            r"rewritten\s+chapter|修订后章节|重写后章节|章节正文)"
            r"\s*[:：]\s*(?:\*{1,2})?\s*$",
            "",
            cleaned,
        )
        cleaned = re.sub(
            r"(?m)^\s*[（(]\s*注\s*[:：][^）)\r\n]*[）)]\s*$",
            "",
            cleaned,
        )
        cleaned = re.sub(
            r"(?m)^\s*[（(]\s*(?:以下为|本(?:次|章|文)|已按|严格按照)"
            r"[^）)\r\n]{0,180}[）)]\s*$",
            "",
            cleaned,
        )
        return cleaned.strip()

    @classmethod
    def _draft_instruction(
        cls,
        instruction: str,
        grounding: ChapterWorkflowGrounding | None,
    ) -> str:
        if grounding is None:
            return instruction

        target = max(0, grounding.target_word_count)
        preferred_maximum = target + max(300, target // 5) if target else 0
        return (
            instruction.rstrip()
            + "\n\nDETERMINISTIC_CHAPTER_CONTRACT\n"
            + f"target_non_whitespace_characters={target}\n"
            + f"preferred_maximum_non_whitespace_characters={preferred_maximum}\n"
            "Write the complete chapter, not an outline, summary, excerpt, "
            "or continuation note. Cover every scene beat in the grounded "
            "Chapter Plan and reach the specified target length. Continue "
            "from the meaning and state at the end of the accepted previous "
            "chapter, but do not copy any of its wording, sentences, or scene "
            "sequence. The accepted ending is reference-only and has already "
            "been published: begin with the next consequence, reaction, or "
            "decision after its final action. Do not replay either the accepted "
            "chapter's opening or its ending. Do not emit "
            "meta narration such as 'continued from the previous chapter'. "
            "Never repeat a paragraph or passage to reach the target length. "
            "Every paragraph must advance action, dialogue, discovery, or an "
            "emotional decision. Do not add labels such as 'Revised Chapter'. "
            "Distribute the required length across the planned scene beats: "
            "develop each beat with concrete action, dialogue, reaction, and "
            "causal transition before advancing to the next beat. Do not reach "
            "the Chapter Plan closing state early and then invent post-closing "
            "events merely to satisfy the length target. The final planned beat "
            "must remain the chapter's final event sequence. "
            "Output only the chapter prose.\n"
            "DETERMINISTIC_CHAPTER_CONTRACT_END"
        )

    @classmethod
    def _use_segmented_draft(
        cls,
        grounding: ChapterWorkflowGrounding | None,
    ) -> bool:
        return bool(
            grounding is not None
            and not grounding.book_revision_source_content
            and grounding.target_word_count >= cls._segmented_draft_min_target
            and 2 <= len(grounding.scene_beats) <= 12
        )

    @staticmethod
    def _segment_contract_violations(
        grounding: ChapterWorkflowGrounding,
        segment_index: int,
        content: str,
    ) -> list[str]:
        if len(grounding.segment_contracts) < segment_index:
            return []
        contract = grounding.segment_contracts[segment_index - 1]

        def terms(value: Any) -> list[str]:
            if not isinstance(value, list):
                return []
            return [
                str(item).strip()
                for item in value
                if str(item).strip()
            ]

        violations: list[str] = []
        scene_data = contract.get("scene_contract")
        # Keep the legacy quality-contract checks for older persisted runs.
        # Compiled Scene Contracts carry the same markers and use the richer
        # validator below, avoiding duplicate violation codes.
        if not isinstance(scene_data, dict):
            for term in terms(contract.get("required_terms")):
                if term not in content:
                    violations.append(f"missing_required_term:{term}")
            for term in terms(contract.get("forbidden_terms")):
                if term in content:
                    violations.append(f"forbidden_term:{term}")
            for future_contract in grounding.segment_contracts[segment_index:]:
                for term in terms(future_contract.get("reserved_terms")):
                    if term in content:
                        violations.append(f"future_term_leakage:{term}")

        if isinstance(scene_data, dict):
            try:
                scene_contract = SceneContract.model_validate(scene_data)
                future_scene_contracts = tuple(
                    SceneContract.model_validate(item.get("scene_contract"))
                    for item in grounding.segment_contracts[segment_index:]
                    if isinstance(item.get("scene_contract"), dict)
                )
                result = SceneContractValidator().validate(
                    scene_contract,
                    content,
                    future_contracts=future_scene_contracts,
                    chapter_closing_state=(
                        grounding.closing_state
                        if segment_index == len(grounding.segment_contracts)
                        else ""
                    ),
                    is_final_scene=(
                        segment_index == len(grounding.segment_contracts)
                    ),
                )
                violations.extend(result.violation_codes)
            except (TypeError, ValueError):
                # Grounding is persisted with older schema revisions. The
                # deterministic legacy checks remain usable for those records.
                pass
        return list(dict.fromkeys(violations))

    @classmethod
    def _segmented_draft_instruction(
        cls,
        *,
        grounding: ChapterWorkflowGrounding,
        segment_index: int,
        previous_segment: str,
        validation_feedback: list[str] | None = None,
    ) -> tuple[str, int]:
        beat_count = len(grounding.scene_beats)
        per_beat_target = min(
            1500,
            max(
                500,
                (
                    grounding.target_word_count * 6 // 5
                    + beat_count
                    - 1
                )
                // beat_count,
            ),
        )
        beat = grounding.scene_beats[segment_index - 1]
        previous_excerpt = previous_segment[
            -cls._segmented_draft_handoff_chars :
        ].strip()
        first_segment = segment_index == 1
        final_segment = segment_index == beat_count
        starting_contract = (
            "Begin from the accepted previous chapter's immediate next "
            "consequence and the grounded opening state."
            if first_segment
            else (
                "Continue immediately after PREVIOUS_SEGMENT_END. Preserve "
                "the exact time, physical location, character positions, and "
                "active action established there."
            )
        )
        boundary_contract = (
            "Realize the grounded closing state and hook as the final event. "
            "Do not add any event after that closing state."
            if final_segment
            else (
                "Stop after completing only this beat. Do not begin, preview, "
                "summarize, or realize any later beat or the chapter closing "
                "state."
            )
        )
        previous_contract = ""
        if previous_excerpt:
            previous_contract = (
                "\nPREVIOUS_SEGMENT_BEGIN\n"
                + previous_excerpt
                + "\nPREVIOUS_SEGMENT_END\n"
            )
        feedback = ""
        if validation_feedback:
            feedback = (
                "\nPREVIOUS_SCENE_VALIDATION_FAILURES\n"
                + "\n".join(f"- {item}" for item in validation_feedback)
                + "\nPREVIOUS_SCENE_VALIDATION_FAILURES_END\n"
                "Correct only these violations in the current scene. "
                "Do not rewrite or repeat the already accepted previous scenes.\n"
            )
        instruction = (
            "Write only one consecutive prose segment of the current chapter. "
            "The authoritative grounded Chapter Plan is supplied separately. "
            f"This is scene beat {segment_index} of {beat_count}. "
            + starting_contract
            + " Cover only CURRENT_SCENE_BEAT. Develop it through concrete "
            "action, dialogue, physical reaction, sensory detail, and a causal "
            "change of state. Preserve first-person POV and all plan constraints. "
            + boundary_contract
            + "\n\nSEGMENT_LENGTH_CONTRACT\n"
            + f"target_non_whitespace_characters={per_beat_target}\n"
            + "Do not stop before reaching the target. Do not pad with repeated "
            "images, threats, injuries, revelations, exchanges, or decisions.\n"
            + "SEGMENT_LENGTH_CONTRACT_END\n\nCURRENT_SCENE_BEAT_BEGIN\n"
            + beat
            + "\nCURRENT_SCENE_BEAT_END\n"
            + previous_contract
            + feedback
            + "Do not add a title, beat label, Markdown, editing note, or "
            "explanation. Output only new chapter prose for this beat."
        )
        return instruction, per_beat_target

    @classmethod
    def _review_instruction(
        cls,
        content: str,
        round_index: int,
        unresolved_issues: list[
            TrackedIssue
        ],
        request: ChapterWorkflowRequest,
        chapter_number: int | None = None,
        correction_error: str = "",
        has_previous_chapter: bool = False,
    ) -> str:

        unresolved_json = (
            cls._tracked_issues_json(
                unresolved_issues
            )
        )

        correction_context = ""
        if correction_error.strip():
            correction_context = (
                "PREVIOUS_REVIEW_VALIDATION_ERROR\n"
                + correction_error.strip()[:1200]
                + "\nPREVIOUS_REVIEW_VALIDATION_ERROR_END\n"
                "The previous response was rejected. Return a complete "
                "corrected JSON object, not a patch or explanation.\n\n"
            )

        continuity_contract = ""
        if has_previous_chapter:
            continuity_contract = (
                "OPENING_CONTINUITY_CONTRACT\n"
                "Compare PREVIOUS_ACCEPTED_CHAPTER_HANDOFF with the opening "
                "of CHAPTER_BEGIN. The new chapter must continue the prior "
                "ending's time, location, character positions, active action, "
                "and unresolved hook. A time or scene change is allowed only "
                "when the prose supplies an explicit causal bridge. If the "
                "opening silently resets the scene, replays or paraphrases an "
                "earlier chapter opening, relocates a character without a "
                "bridge, or assumes an unshown plan event already happened, "
                "set approved=false, add a major issue with category "
                "opening_continuity, and score continuity at most 69. Also "
                "verify that the grounded Chapter Plan opening state, scene "
                "beats, and closing state are actually represented rather "
                "than merely sharing canon vocabulary.\n"
                "OPENING_CONTINUITY_CONTRACT_END\n\n"
            )

        return (
            correction_context
            + continuity_contract
            + "Review the supplied chapter against "
            "retrieved long-term memory. Return "
            "exactly one JSON object without Markdown "
            "or code fences.\n\n"
            "Score every dimension from 0 to 100. "
            "Use the same issue_id when a previously "
            "tracked issue still exists. Omit an old "
            "issue when it is resolved. Leave issue_id "
            "empty for a newly discovered issue.\n\n"
            "CANDIDATE_FACT_ENTITY_ID_CONTRACT\n"
            "Use an entity ID only when that exact ID appears in Canon Facts, "
            "active_entities, or the grounded Chapter Plan. Never invent "
            "loc_*, location_*, evt_*, event_*, char_*, or any other ID. For "
            "an unnamed room, projected destination, abstract event, memory, "
            "concept, or other non-canonical object, set object_entity_id to "
            "null. If the subject has no supplied canonical ID, omit that "
            "candidate fact.\n"
            "CANDIDATE_FACT_ENTITY_ID_CONTRACT_END\n\n"
            "CHAPTER_PLAN_REVIEW_AUTHORITY\n"
            "An object, action, transition, or mechanism explicitly required "
            "by the grounded Chapter Plan is authorized creative content. Do "
            "not report it as unsupported or as a world-rule conflict merely "
            "because it is new. Report a conflict only when it directly "
            "contradicts an explicit Canon Fact or Story Bible rule, and cite "
            "that conflicting rule.\n"
            "CHAPTER_PLAN_REVIEW_AUTHORITY_END\n\n"
            "CHAPTER_PLAN_BOUNDARY_AND_PADDING_CONTRACT\n"
            "All negative constraints, fixed coordinates, continuity "
            "dependencies, and the closing state in the grounded Chapter Plan "
            "are mandatory. The plan authorizes its required content, but it "
            "does not authorize contradictory additions after the closing "
            "state. Reject the chapter with a major issue if a projected map, "
            "memory, destination, or symbolic image becomes a physical move or "
            "force contrary to the plan; if characters cross a forbidden scene "
            "boundary; or if the prose keeps restaging the same confrontation, "
            "revelation, threat, injury, image, or decision in paraphrased form "
            "to pad length. Exact duplicated wording is not required for "
            "semantic padding to be a defect. Score plot_logic, prose_quality, "
            "and pacing at most 69 when such a major defect exists.\n"
            "CHAPTER_PLAN_BOUNDARY_AND_PADDING_CONTRACT_END\n\n"
            "Required JSON schema:\n"
            "{\n"
            '  "approved": true,\n'
            '  "summary": "short review summary",\n'
            '  "scores": {\n'
            '    "continuity": 0,\n'
            '    "character_consistency": 0,\n'
            '    "world_consistency": 0,\n'
            '    "plot_logic": 0,\n'
            '    "prose_quality": 0,\n'
            '    "pacing": 0,\n'
            '    "overall": 0\n'
            "  },\n"
            '  "issues": [\n'
            "    {\n"
            '      "issue_id": "ISSUE-001 or empty",\n'
            '      "severity": '
            '"critical|major|moderate|minor",\n'
            '      "category": "issue category",\n'
            '      "issue": "issue description",\n'
            '      "evidence": "specific evidence",\n'
            '      "impact": "why this matters",\n'
            '      "recommendation": "safe correction"\n'
            "    }\n"
            "  ],\n"
            '  "candidate_facts": [\n'
            "    {\n"
            '      "fact_id": "FACT-001",\n'
            '      "fact_type": "relationship|life_state|location|identity|event",\n'
            '      "subject_entity_id": "canonical ID or null",\n'
            '      "subject_name": "name or null",\n'
            '      "predicate": "relationship predicate or empty",\n'
            '      "object_entity_id": "canonical ID or null",\n'
            '      "object_name": "name or null",\n'
            '      "value": "state/identity/event value or empty",\n'
            '      "evidence": "exact short excerpt from chapter",\n'
            f'      "chapter_number": {chapter_number or 1},\n'
            '      "change_type": "assertion|transition",\n'
            '      "confidence": 1.0,\n'
            '      "knowledge_scope": "WORLD_TRUTH|CHARACTER_KNOWLEDGE|CHARACTER_BELIEF|READER_KNOWLEDGE",\n'
            '      "knowledge_holder_entity_id": "canonical ID or null"\n'
            "    }\n"
            "  ],\n"
            '  "story_state_proposal": null\n'
            "}\n\n"
            "Return at most 5 candidate_facts. Each evidence value must be "
            "a short exact excerpt (120 characters maximum), and include "
            "only facts newly asserted or changed by this chapter. Keep "
            "summary, issue text, impact, and recommendation concise so the "
            "complete JSON object fits in the response budget. candidate_facts "
            "is optional; return an empty list when no fact can be encoded "
            "confidently. For life_state, value must be exactly alive or dead; "
            "do not use life_state for abilities, status, fate, injury, or "
            "other events. relationship requires predicate and an object; "
            "location requires an object.\n\n"
            "STORY_STATE_PROPOSAL_CONTRACT\n"
            "story_state_proposal is optional and must be null when the "
            "chapter does not clearly change a character state, directional "
            "relationship, planned foreshadow, narrative question, or "
            "narrative thread. When present, return only changes explicitly "
            "supported by the chapter prose. Do not invent before-values; "
            "the validator derives them from the accepted prior Snapshot. "
            "Every proposal evidence.excerpt must be an exact short excerpt "
            "from this chapter (120 characters maximum). Use canonical entity "
            "IDs from the supplied grounding. Character fields may be "
            "long_term_goal, short_term_goal, desire, fear, secret, "
            "misunderstanding, emotion, stance, resource, pressure, "
            "recent_stimulus, or decision. Subjective perspectives require "
            "knowledge_holder_entity_id. Relationship metrics are directional "
            "and normalized from 0 to 1; a jump above 0.35 requires "
            "allow_large_change=true and a concrete justification. Registry "
            "changes must use an ID already present in the accepted Story "
            "State plan and remain within its chapter window. A proposal is "
            "only a candidate until the Manuscript revision is explicitly "
            "accepted.\n"
            'Example: "story_state_proposal": {"character_changes": [], '
            '"relationship_changes": [], "foreshadow_changes": [], '
            '"question_changes": [], "thread_changes": []}\n'
            "STORY_STATE_PROPOSAL_CONTRACT_END\n\n"
            "Set approved to false when the chapter "
            "contains a confirmed conflict, requires "
            "substantive correction, or does not meet "
            "the configured quality thresholds. Do not "
            "invent missing canon to explain a conflict."
            "\n\n"
            "QUALITY_THRESHOLDS\n"
            f"minimum_overall_score="
            f"{request.minimum_overall_score}\n"
            f"minimum_dimension_score="
            f"{request.minimum_dimension_score}\n"
            "require_all_issues_resolved="
            f"{request.require_all_issues_resolved}\n"
            "QUALITY_THRESHOLDS_END\n\n"
            + "PREVIOUS_UNRESOLVED_ISSUES\n"
            + unresolved_json
            + "\nPREVIOUS_UNRESOLVED_ISSUES_END\n\n"
            f"This is review round {round_index}.\n\n"
            "CHAPTER_BEGIN\n"
            + content
            + "\nCHAPTER_END"
        )

    @staticmethod
    def _critic_instruction(
        content: str,
        review_report: ReviewReport,
        critic: str,
        affected_scene_ids: Sequence[str] = (),
    ) -> str:
        focus = {
            "continuity": "Canon, identity, timeline, POV, locations, knowledge boundaries, and scene contract",
            "character": "motivation, decisions, voice, relationships, and character state changes",
            "plot": "goals, resistance, causality, escalation, reveals, turning points, and outcomes",
            "emotion": "stimulus, observable reaction, emotional causality, and meaningful change",
            "pacing": "scene purpose, rhythm, progression, repetition, and ending movement",
            "prose": "clarity, concrete detail, dialogue, sentence variety, repetition, and meta output",
            "originality": "template-like beats, stock reactions, predictable choices, and story-specific detail",
        }.get(critic, critic)
        scene_scope = ""
        normalized_scene_ids = [
            str(item).strip()
            for item in affected_scene_ids
            if str(item).strip()
        ]
        if normalized_scene_ids:
            scene_scope = (
                "This is a targeted re-review. Prioritize the affected "
                "scene IDs below and do not invent findings outside the "
                "provided chapter evidence.\n"
                "AFFECTED_SCENE_IDS="
                + json.dumps(normalized_scene_ids, ensure_ascii=False)
                + "\n"
            )
        return (
            f"Evaluate this chapter as the independent {critic} specialist.\n"
            f"SPECIALIST_FOCUS={focus}\n"
            + scene_scope
            + "Use only the chapter, authoritative grounding, and the prior review below. "
            + "Do not rewrite the chapter. Return the exact JSON contract required by your system prompt.\n\n"
            + "PRIOR_REVIEW_BEGIN\n"
            + json.dumps(review_report.model_dump(mode="json"), ensure_ascii=False)
            + "\nPRIOR_REVIEW_END\n\nCHAPTER_BEGIN\n"
            + content
            + "\nCHAPTER_END"
        )

    async def _execute_critic_panel(
        self,
        request: ChapterWorkflowRequest,
        grounding: ChapterWorkflowGrounding | None,
        content: str,
        review_report: ReviewReport,
        review_round: int,
        consistency_context: str,
        critic_budget_remaining: int | None = None,
        critic_names: Sequence[str] | None = None,
        affected_scene_ids: Sequence[str] = (),
    ) -> tuple[list[WorkflowStep], list[dict[str, object]]]:
        """Run selected specialist calls independently and retain raw audit."""

        critic_request = request.model_copy(
            update={
                "provider": request.critic_provider or request.provider,
                "model": request.critic_model or request.model,
            }
        )

        # Reserve each selected critic's configured output ceiling before any
        # request leaves the process. A budget shortage is a quality stop, not
        # permission to silently run a smaller committee.
        selected_critics = list(
            dict.fromkeys(
                str(item).strip().lower()
                for item in (critic_names or request.critic_names)
                if str(item).strip()
            )
        )
        # An empty targeted selection is unsafe: fall back to the configured
        # committee instead of silently skipping model review.
        if not selected_critics:
            selected_critics = list(request.critic_names)
        reserved_tokens = len(selected_critics) * request.critic_max_tokens
        if (
            critic_budget_remaining is not None
            and reserved_tokens > critic_budget_remaining
        ):
            reason = (
                "critic_budget_insufficient:"
                f"remaining={critic_budget_remaining}:"
                f"reserved={reserved_tokens}"
            )
            steps: list[WorkflowStep] = []
            results: list[dict[str, object]] = []
            for critic in selected_critics:
                steps.append(
                    WorkflowStep(
                        stage="critic",
                        round_index=review_round,
                        attempt_index=1,
                        agent=f"critic_{critic}",
                        success=False,
                        content="",
                        provider=critic_request.provider,
                        model=critic_request.model or "",
                        metadata={
                            "critic_name": critic,
                            "critic_mode": "hybrid",
                            "critic_budget_exhausted": True,
                            "critic_budget_remaining": critic_budget_remaining,
                            "critic_budget_reserved": reserved_tokens,
                            "critic_error": reason,
                        },
                    )
                )
                results.append(
                    {
                        "critic": critic,
                        "content": "",
                        "provider": critic_request.provider,
                        "model": critic_request.model or "",
                        "metadata": {
                            "critic_budget_exhausted": True,
                            "critic_budget_remaining": critic_budget_remaining,
                            "critic_budget_reserved": reserved_tokens,
                        },
                        "error": reason,
                    }
                )
            return steps, results

        async def run_one(critic: str) -> tuple[WorkflowStep, dict[str, object]]:
            instruction = self._critic_instruction(
                content,
                review_report,
                critic,
                affected_scene_ids=affected_scene_ids,
            )
            try:
                result = await asyncio.wait_for(
                    self._agent_manager.execute(
                        agent_name=f"critic_{critic}",
                        context=self._context(
                            critic_request,
                            grounding=grounding,
                            instruction=instruction,
                            stage="critic",
                            round_index=review_round,
                            reasoning_effort=request.critic_reasoning_effort,
                            temperature=request.critic_temperature,
                            max_tokens=request.critic_max_tokens,
                            attempt_index=1,
                            consistency_context=consistency_context,
                        ),
                    ),
                    timeout=request.critic_timeout_ms / 1000,
                )
                step = self._step_from_result(
                    "critic",
                    review_round,
                    result,
                )
                step.metadata.update(
                    {
                        "critic_name": critic,
                        "critic_mode": "hybrid",
                        "critic_timeout_ms": request.critic_timeout_ms,
                        "critic_prompt_revision": 1,
                    }
                )
                raw: dict[str, object] = {
                    "critic": critic,
                    "content": step.content if step.success else "",
                    "provider": step.provider,
                    "model": step.model,
                    "latency_ms": step.latency_ms,
                    "usage": {
                        "prompt_tokens": step.prompt_tokens,
                        "completion_tokens": step.completion_tokens,
                        "total_tokens": step.total_tokens,
                    },
                    "metadata": dict(getattr(result, "metadata", {}) or {}),
                }
                return step, raw
            except Exception as exc:
                return (
                    WorkflowStep(
                        stage="critic",
                        round_index=review_round,
                        attempt_index=1,
                        agent=f"critic_{critic}",
                        success=False,
                        content="",
                        provider=critic_request.provider,
                        model=critic_request.model or "",
                        metadata={
                            "critic_name": critic,
                            "critic_mode": "hybrid",
                            "critic_error": str(exc)[:1000],
                            "critic_timeout_ms": request.critic_timeout_ms,
                        },
                    ),
                    {
                        "critic": critic,
                        "content": "",
                        "provider": critic_request.provider,
                        "model": critic_request.model or "",
                        "metadata": {"critic_error": str(exc)[:1000]},
                        "error": str(exc)[:1000],
                    },
                )

        pairs = await asyncio.gather(
            *(run_one(critic) for critic in selected_critics)
        )
        return [item[0] for item in pairs], [item[1] for item in pairs]

    @classmethod
    def _rewrite_instruction(
        cls,
        content: str,
        review: ReviewReport,
        unresolved_issues: list[
            TrackedIssue
        ],
        round_index: int,
        request: ChapterWorkflowRequest,
        consistency_conflicts: list[ConsistencyConflict] | None = None,
        deterministic_gate_reasons: list[str] | None = None,
        target_word_count: int = 0,
        committee_findings: list[Any] | None = None,
    ) -> str:

        score_json = json.dumps(
            review.scores.model_dump(),
            ensure_ascii=False,
            indent=2,
        )

        unresolved_json = (
            cls._tracked_issues_json(
                unresolved_issues
            )
        )

        conflict_json = json.dumps(
            [
                item.model_dump(mode="json")
                for item in (consistency_conflicts or [])
            ],
            ensure_ascii=False,
            indent=2,
        )

        deterministic_json = json.dumps(
            deterministic_gate_reasons or [],
            ensure_ascii=False,
            indent=2,
        )

        committee_json = json.dumps(
            [
                item.model_dump(mode="json")
                if hasattr(item, "model_dump")
                else item
                for item in (committee_findings or [])
            ],
            ensure_ascii=False,
            indent=2,
        )
        finding_items = list(committee_findings or [])
        scope_rank = {"none": 0, "scene": 1, "chapter": 2, "review": 3}
        scope = "none"
        affected_scene_ids: set[str] = set()
        finding_ids: list[str] = []
        critic_names: list[str] = []
        for item in finding_items:
            item_scope = str(getattr(item, "rewrite_scope", "scene"))
            if scope_rank.get(item_scope, 1) > scope_rank[scope]:
                scope = item_scope
            scene_id = str(getattr(item, "scene_id", "") or "").strip()
            if scene_id:
                affected_scene_ids.add(scene_id)
            finding_id = str(getattr(item, "finding_id", "") or "").strip()
            if finding_id:
                finding_ids.append(finding_id)
            critic = str(getattr(item, "critic", "") or "").strip()
            if critic and critic not in critic_names:
                critic_names.append(critic)
        rewrite_scope_json = json.dumps(
            {
                "scope": scope,
                "affected_scene_ids": sorted(affected_scene_ids),
                "finding_ids": list(dict.fromkeys(finding_ids)),
                "critic_names": critic_names,
                "preserve_unaffected_scenes": scope in {"none", "scene"},
            },
            ensure_ascii=False,
            indent=2,
        )

        target = max(0, target_word_count)
        preferred_maximum = target + max(300, target // 5) if target else 0

        return (
            "Revise the chapter using only the "
            "currently unresolved issues and quality "
            "scores below.\n\n"
            "Rules:\n"
            "1. Correct every listed unresolved issue.\n"
            "2. Improve score dimensions that are below "
            "the configured thresholds.\n"
            "3. Preserve confirmed character, world, "
            "and plot facts.\n"
            "4. Do not create new canon to explain "
            "unsupported statements.\n"
            "5. Preserve the intended scene, style, "
            "point of view, and event outcome.\n"
            "6. Implement at least one concrete textual "
            "change that addresses the review report.\n"
            "7. Do not return the source text unchanged. "
            "The revised output must differ from the "
            "input while preserving confirmed facts.\n"
            "8. Output only the complete revised "
            "chapter.\n"
            "9. If content_length_below_target is listed, expand the actual "
            "scenes with consequential action, dialogue, sensory detail, and "
            "character decisions until the target is met; do not pad with "
            "summaries or repetition.\n"
            "10. If cross_chapter_repetition or "
            "cross_chapter_opening_repetition is listed, discard the entire "
            "draft and write a complete replacement chapter from scratch. "
            "Do not preserve, quote, rearrange, extend, or lightly edit any "
            "sentence or scene sequence from DRAFT_BEGIN. Begin after the "
            "accepted previous ending with a new consequence, reaction, or "
            "decision, while preserving only required continuity facts.\n"
            "11. If intra_chapter_repetition is listed, remove every duplicate "
            "occurrence and replace it with distinct scene progression; never "
            "use repeated paragraphs as length padding.\n"
            "12. If meta_output_detected is listed, remove headings, labels, "
            "editing notes, and Markdown wrappers.\n"
            "13. Apply only the declared specialist rewrite scope. For a "
            "scene scope, preserve every unaffected scene verbatim in meaning "
            "and do not alter its events, state, or ending. A chapter scope "
            "permits cross-scene repairs but must preserve the grounded plan; "
            "a review scope means do not auto-rewrite without human review.\n"
            f"14. This is revision round {round_index}."
            "\n\n"
            "LENGTH_CONTRACT\n"
            f"target_non_whitespace_characters={target}\n"
            f"preferred_maximum_non_whitespace_characters={preferred_maximum}\n"
            "Reach the target with new consequential prose, then conclude the "
            "chapter naturally instead of looping or padding.\n"
            "When the source is substantially below target, replace it with a "
            "complete chapter and distribute the length across all grounded "
            "scene beats. Expand action, dialogue, reaction, and causal "
            "transition inside each beat before the planned closing state. Do "
            "not preserve an early closing and append invented post-closing "
            "events. The final planned beat and closing state must remain the "
            "last event sequence.\n"
            "LENGTH_CONTRACT_END\n\n"
            "QUALITY_THRESHOLDS\n"
            f"minimum_overall_score="
            f"{request.minimum_overall_score}\n"
            f"minimum_dimension_score="
            f"{request.minimum_dimension_score}\n"
            "QUALITY_THRESHOLDS_END\n\n"
            "CURRENT_SCORES\n"
            + score_json
            + "\nCURRENT_SCORES_END\n\n"
            "UNRESOLVED_ISSUES\n"
            + unresolved_json
            + "\nUNRESOLVED_ISSUES_END\n\n"
            "DETERMINISTIC_CONSISTENCY_CONFLICTS\n"
            + conflict_json
            + "\nDETERMINISTIC_CONSISTENCY_CONFLICTS_END\n\n"
            "DETERMINISTIC_QUALITY_GATE_FAILURES\n"
            + deterministic_json
            + "\nDETERMINISTIC_QUALITY_GATE_FAILURES_END\n\n"
            "SPECIALIST_COMMITTEE_FINDINGS\n"
            + committee_json
            + "\nSPECIALIST_COMMITTEE_FINDINGS_END\n\n"
            "SPECIALIST_REWRITE_SCOPE\n"
            + rewrite_scope_json
            + "\nSPECIALIST_REWRITE_SCOPE_END\n\n"
            "DRAFT_BEGIN\n"
            + content
            + "\nDRAFT_END"
        )

    @classmethod
    def _continuation_expansion_instruction(
        cls,
        content: str,
        *,
        target_word_count: int,
        continuation_call: int,
        maximum_continuation_calls: int,
        rejected_continuations: list[str] | None = None,
    ) -> tuple[str, int, int]:
        actual = cls._content_character_count(content)
        deficit = max(0, target_word_count - actual)
        additional_target = deficit
        preferred_maximum = deficit + min(
            300,
            max(150, deficit // 5),
        )
        ending_excerpt = content[
            -cls._continuation_ending_excerpt_chars :
        ].strip()
        progression_strategies = (
            "introduce a concrete external obstacle and make the POV character "
            "take a new action",
            "advance a consequential dialogue that forces a choice or changes "
            "the characters' relationship",
            "reveal new evidence about an unfinished Chapter Plan beat and show "
            "its immediate consequence",
            "escalate the current conflict through a distinct physical event, "
            "cost, or irreversible setback",
            "show the POV character making and carrying out a decision that "
            "moves the scene to a new state",
            "resolve the current scene beat and create a fresh forward-looking "
            "hook without summarizing prior events",
        )
        progression_strategy = progression_strategies[
            (continuation_call - 1) % len(progression_strategies)
        ]
        rejected_fingerprints: list[str] = []
        for rejected in (rejected_continuations or [])[-2:]:
            normalized_rejected = re.sub(r"\s+", "", rejected)
            if not normalized_rejected:
                continue
            fingerprint = hashlib.sha256(
                normalized_rejected.encode("utf-8")
            ).hexdigest()[:16]
            if fingerprint not in rejected_fingerprints:
                rejected_fingerprints.append(fingerprint)
        rejected_contract = ""
        if rejected_fingerprints:
            rejected_contract = (
                "\nDUPLICATE_RETRY_CONTRACT\n"
                f"previous_duplicate_attempts={len(rejected_continuations or [])}\n"
                "rejected_fingerprints="
                + ",".join(rejected_fingerprints)
                + "\nPrevious attempts duplicated prose already present in "
                "the chapter. Their text is intentionally omitted to avoid "
                "anchoring. Start from a different action, image, sentence "
                "structure, and scene development.\n"
                "DUPLICATE_RETRY_CONTRACT_END\n"
            )
        instruction = (
            "Continue the chapter with only the next new prose segment. Do "
            "not rewrite, summarize, quote, or restart the existing chapter. "
            "Begin immediately after the supplied ending and advance unfinished "
            "Chapter Plan beats through consequential action, dialogue, "
            "discovery, or an emotional decision.\n\n"
            "CONTINUATION_LENGTH_CONTRACT\n"
            f"current_non_whitespace_characters={actual}\n"
            f"chapter_target_non_whitespace_characters={target_word_count}\n"
            f"target_additional_non_whitespace_characters={additional_target}\n"
            f"preferred_maximum_additional_non_whitespace_characters="
            f"{preferred_maximum}\n"
            f"continuation_call={continuation_call}\n"
            f"maximum_continuation_calls={maximum_continuation_calls}\n"
            f"required_progression_strategy={progression_strategy}\n"
            "Do not end the response before producing at least the target "
            "additional character count. Stop at a natural scene beat inside "
            "the preferred range. Never repeat a "
            "sentence, paragraph, exchange, image, or decision from the supplied "
            "ending. Do not add a heading, continuation label, editing note, "
            "Markdown wrapper, or explanation. Output only the new continuation "
            "prose, not the existing text.\n"
            "CONTINUATION_LENGTH_CONTRACT_END\n"
            + rejected_contract
            + "\n"
            "EXISTING_CHAPTER_ENDING_BEGIN\n"
            + ending_excerpt
            + "\nEXISTING_CHAPTER_ENDING_END"
        )
        return instruction, additional_target, preferred_maximum

    @staticmethod
    def _can_expand_by_continuation(
        report: ReviewReport,
        unresolved_issues: list[TrackedIssue],
        consistency_conflicts: list[ConsistencyConflict],
        quality_gate_reasons: list[str],
        *,
        content_character_count: int = 0,
        target_word_count: int = 0,
    ) -> bool:
        shortfall = max(0, target_word_count - content_character_count)
        continuation_is_bounded = (
            target_word_count < 1000
            or shortfall <= max(300, target_word_count // 5)
        )
        return (
            report.approved
            and not unresolved_issues
            and not any(
                conflict.blocking and conflict.status == "confirmed"
                for conflict in consistency_conflicts
            )
            and bool(quality_gate_reasons)
            and continuation_is_bounded
            and all(
                reason.startswith(
                    (
                        "content_length_below_target:",
                        "intra_chapter_repetition:",
                    )
                )
                for reason in quality_gate_reasons
            )
        )

    @classmethod
    def _quality_gate_reasons(
        cls,
        report: ReviewReport,
        unresolved_issues: list[
            TrackedIssue
        ],
        request: ChapterWorkflowRequest,
        content: str = "",
        grounding: ChapterWorkflowGrounding | None = None,
    ) -> list[str]:

        reasons: list[str] = []

        if grounding is not None:
            target = max(0, grounding.target_word_count)
            actual = cls._content_character_count(content)
            if target and actual < target:
                reasons.append(
                    f"content_length_below_target:{actual}:{target}"
                )

            repetition = cls._cross_chapter_repetition(
                content,
                grounding,
            )
            if repetition is not None:
                reasons.append(
                    "cross_chapter_repetition:"
                    f"{repetition['chapter_number']}:"
                    f"{repetition['character_count']}"
                )

            opening_repetition = cls._cross_chapter_opening_repetition(
                content,
                grounding,
            )
            if opening_repetition is not None:
                reasons.append(
                    "cross_chapter_opening_repetition:"
                    f"{opening_repetition['chapter_number']}:"
                    f"{opening_repetition['similarity']:.4f}"
                )

            intra_repetition = cls._intra_chapter_repetition(content)
            if intra_repetition is not None:
                reasons.append(
                    "intra_chapter_repetition:"
                    f"{intra_repetition['character_count']}"
                )

            if cls._meta_output_prefix(content) is not None:
                reasons.append("meta_output_detected")

        if not report.approved:

            reasons.append(
                "review_not_approved"
            )

        selected_severities = set(
            request.rewrite_on_severities
        )

        for issue in unresolved_issues:

            if (
                issue.severity
                in selected_severities
            ):

                reasons.append(
                    "severity:"
                    f"{issue.issue_id}:"
                    f"{issue.severity}"
                )

        if (
            request
            .require_all_issues_resolved
            and unresolved_issues
        ):

            reasons.append(
                "unresolved_issues"
            )

        if (
            report.scores.overall
            < request.minimum_overall_score
        ):

            reasons.append(
                "overall_score_below_threshold"
            )

        for dimension in (
            cls._score_dimensions
        ):

            value = getattr(
                report.scores,
                dimension,
            )

            if (
                value
                < request
                .minimum_dimension_score
            ):

                reasons.append(
                    "dimension_score_below_threshold:"
                    + dimension
                )

        return list(
            dict.fromkeys(
                reasons
            )
        )

    def _apply_consistency_review(
        self,
        *,
        request: ChapterWorkflowRequest,
        grounding: ChapterWorkflowGrounding | None,
        content: str,
        report: ReviewReport,
        conflict_history: list[list[ConsistencyConflict]],
    ) -> ReviewReport:
        if grounding is None:
            return report

        active_entity_ids = {
            str(item)
            for item in grounding.metadata.get("active_entity_ids", [])
        }
        active_location_ids = {
            str(item)
            for item in grounding.metadata.get("active_location_ids", [])
        }
        sanitized_facts: list[ConsistencyFactCandidate] = []
        for fact in report.candidate_facts:
            object_id = str(fact.object_entity_id or "")
            if fact.fact_type == "life_state":
                fact = fact.model_copy(
                    update={
                        "object_entity_id": None,
                        "object_name": None,
                    }
                )
                object_id = ""
            if fact.fact_type == "location" and (
                not object_id or object_id not in active_location_ids
            ):
                continue
            if object_id and object_id not in active_entity_ids:
                if fact.fact_type == "event":
                    fact = fact.model_copy(
                        update={
                            "object_entity_id": None,
                            "object_name": None,
                        }
                    )
                elif (
                    fact.fact_type == "location"
                    and object_id not in active_location_ids
                ):
                    continue
            sanitized_facts.append(fact)
        report.candidate_facts = sanitized_facts

        checked = self._consistency_service.check(
            request.novel_id,
            ConsistencyCheckRequest(
                user_id=request.user_id,
                chapter_number=int(grounding.metadata["chapter_number"]),
                active_entity_ids=list(
                    grounding.metadata.get("active_entity_ids", [])
                ),
                pov_character_id=grounding.metadata.get("pov_character_id"),
                content=content,
                candidate_facts=report.candidate_facts,
            ),
        )
        conflicts = list(checked.conflicts)
        conflict_history.append(conflicts)
        existing_issue_keys = {
            (item.category, item.evidence)
            for item in report.issues
        }
        for conflict in conflicts:
            if not conflict.blocking or conflict.status != "confirmed":
                continue
            issue_key = ("consistency", conflict.conflict_id)
            if issue_key in existing_issue_keys:
                continue
            report.issues.append(
                ReviewIssue(
                    issue_id="",
                    severity=conflict.severity,
                    category="consistency",
                    issue=conflict.message,
                    evidence=conflict.conflict_id,
                    impact=(
                        "The generated chapter contradicts authoritative "
                        "identity or temporal state."
                    ),
                    recommendation=conflict.recommendation,
                )
            )
            existing_issue_keys.add(issue_key)
        if any(
            item.blocking and item.status == "confirmed"
            for item in conflicts
        ):
            report.approved = False
        return report

    @classmethod
    def _previous_chapter_handoff(
        cls,
        grounding: ChapterWorkflowGrounding,
    ) -> tuple[int, str] | None:
        current_chapter = int(grounding.metadata.get("chapter_number", 0))
        eligible = [
            (chapter_number, content)
            for chapter_number, content in (
                grounding.accepted_manuscript_continuity
            )
            if chapter_number < current_chapter and content.strip()
        ]
        if not eligible:
            return None
        chapter_number, content = max(eligible, key=lambda item: item[0])
        ending_excerpt = content[-cls._previous_chapter_handoff_chars :].strip()
        if not ending_excerpt:
            return None
        return chapter_number, ending_excerpt

    @classmethod
    def _handoff_for_stage(cls, stage: str, ending_excerpt: str) -> str:
        if stage == "review":
            return ending_excerpt
        return ending_excerpt[-cls._generation_previous_chapter_handoff_chars :]

    @classmethod
    def _context(
        cls,
        request: ChapterWorkflowRequest,
        *,
        grounding: ChapterWorkflowGrounding | None,
        instruction: str,
        stage: str,
        round_index: int,
        reasoning_effort: str,
        temperature: float,
        max_tokens: int,
        attempt_index: int = 1,
        consistency_context: str = "",
        include_previous_chapter_handoff: bool = True,
        grounding_message_override: str | None = None,
    ) -> AgentContext:

        metadata = dict(
            request.metadata
        )

        metadata.update(
            {
                "workflow": (
                    "chapter_production"
                ),
                "workflow_stage": stage,
                "workflow_round": (
                    round_index
                ),
                "workflow_attempt": (
                    attempt_index
                ),
                "generation_target": (
                    "critic_review"
                    if stage == "critic"
                    else request.metadata.get("generation_target", "")
                ),
            }
        )

        messages: list[ChatMessage] = []
        if grounding is not None:
            metadata.update(grounding.metadata)
            messages.append(
                ChatMessage(
                    role="system",
                    content=(grounding_message_override or grounding.message),
                    metadata={
                        "source": "chapter_plan_grounding",
                        "priority": "P0.3",
                    },
                )
            )
            if grounding.book_revision_source_content:
                messages.append(
                    ChatMessage(
                        role="system",
                        content=(
                            "BOOK_REVISION_ACCEPTED_SOURCE\n"
                            "Revise this complete accepted Manuscript chapter. "
                            "Preserve unaffected material, apply the requested "
                            "book-review fixes, and output a complete replacement "
                            "chapter. Do not quote these instructions or label the "
                            "result as a revision.\n"
                            "ACCEPTED_SOURCE_BEGIN\n"
                            + grounding.book_revision_source_content
                            + "\nACCEPTED_SOURCE_END\n"
                            "BOOK_REVISION_ACCEPTED_SOURCE_END"
                        ),
                        metadata={
                            "source": "book_revision_accepted_manuscript",
                            "priority": "P0.3.2",
                        },
                    )
                )
            handoff = (
                cls._previous_chapter_handoff(grounding)
                if include_previous_chapter_handoff
                else None
            )
            if handoff is not None:
                chapter_number, ending_excerpt = handoff
                ending_excerpt = cls._handoff_for_stage(stage, ending_excerpt)
                metadata.update(
                    {
                        "previous_chapter_handoff_chapter_number": (
                            chapter_number
                        ),
                        "previous_chapter_handoff_chars": len(ending_excerpt),
                    }
                )
                messages.append(
                    ChatMessage(
                        role="system",
                        content=(
                            "PREVIOUS_ACCEPTED_CHAPTER_HANDOFF\n"
                            f"chapter_number={chapter_number}\n"
                            "This accepted ending is authoritative. Continue "
                            "from its actual state even when a later Chapter "
                            "Plan assumes an event that the manuscript did not "
                            "show. Preserve time, location, character positions, "
                            "active action, and unresolved hooks. If changing "
                            "time or location, write an explicit causal bridge. "
                            "The excerpt is reference-only and already "
                            "published. Do not copy, paraphrase, rearrange, or "
                            "continue any of its wording or scene sequence. "
                            "Write only the next consequence, reaction, or "
                            "decision after its final action. Do not replay or "
                            "paraphrase an earlier chapter opening or ending.\n"
                            "ACCEPTED_ENDING_BEGIN\n"
                            + ending_excerpt
                            + "\nACCEPTED_ENDING_END\n"
                            "PREVIOUS_ACCEPTED_CHAPTER_HANDOFF_END"
                        ),
                        metadata={
                            "source": "accepted_manuscript_handoff",
                            "priority": "P0.3.1",
                        },
                    )
                )

        if consistency_context:
            messages.append(
                ChatMessage(
                    role="system",
                    content=consistency_context,
                    metadata={
                        "source": "consistency_constraints",
                        "priority": "P0.4",
                    },
                )
            )

        return AgentContext.model_validate(
            {
                "user_id": request.user_id,
                "novel_id": request.novel_id,
                "instruction": instruction,
                "provider": request.provider,
                "model": request.model,
                "messages": messages,
                "use_memory": (
                    request.use_memory
                ),
                "task_mode": (
                    "grounded"
                    if grounding is not None
                    else "creative"
                ),
                "reasoning_effort": (
                    reasoning_effort
                ),
                "temperature": temperature,
                "max_tokens": max_tokens,
                "metadata": metadata,
            }
        )

    async def _recover_stagnated_short_revision(
        self,
        *,
        request: ChapterWorkflowRequest,
        grounding: ChapterWorkflowGrounding | None,
        content: str,
        target_word_count: int,
        round_index: int,
        effective_rewrite_max_tokens: int,
        unresolved_issues: list[TrackedIssue],
        quality_gate_reasons: list[str],
        consistency_context: str,
    ) -> tuple[str, list[WorkflowStep], int, list[str]]:
        recovered_content = content
        recovery_steps: list[WorkflowStep] = []
        appended_characters = 0
        errors: list[str] = []
        rejected_duplicate_continuations: list[str] = []
        repair_requirements = json.dumps(
            {
                "unresolved_issues": [
                    issue.model_dump()
                    for issue in unresolved_issues
                ],
                "quality_gate_reasons": quality_gate_reasons,
            },
            ensure_ascii=False,
            indent=2,
        )

        for continuation_call in range(
            1,
            self._continuation_calls_per_revision + 1,
        ):
            if (
                self._content_character_count(recovered_content)
                >= target_word_count
            ):
                break

            (
                continuation_instruction,
                additional_target,
                preferred_additional_maximum,
            ) = self._continuation_expansion_instruction(
                recovered_content,
                target_word_count=target_word_count,
                continuation_call=continuation_call,
                maximum_continuation_calls=(
                    self._continuation_calls_per_revision
                ),
                rejected_continuations=rejected_duplicate_continuations,
            )
            continuation_instruction = (
                "The preceding full-chapter rewrite stagnated. Continue with "
                "new prose that explicitly resolves every applicable review "
                "requirement below. Do not repeat or rewrite existing prose.\n\n"
                "REQUIRED_REPAIRS_BEGIN\n"
                + repair_requirements
                + "\nREQUIRED_REPAIRS_END\n\n"
                + continuation_instruction
            )
            rewrite_max_tokens = min(
                effective_rewrite_max_tokens,
                max(1200, preferred_additional_maximum * 2),
            )
            continuation_temperature = min(
                1.0,
                request.rewrite_temperature
                + 0.15 * len(rejected_duplicate_continuations),
            )

            try:
                rewrite_result = await self._agent_manager.execute(
                    agent_name="rewrite",
                    context=self._context(
                        request,
                        grounding=grounding,
                        instruction=continuation_instruction,
                        stage="rewrite",
                        round_index=round_index,
                        reasoning_effort=request.rewrite_reasoning_effort,
                        temperature=continuation_temperature,
                        max_tokens=rewrite_max_tokens,
                        attempt_index=continuation_call + 1,
                        consistency_context=consistency_context,
                    ),
                )
            except Exception as exc:
                errors.append(str(exc))
                continue

            rewrite_step = self._step_from_result(
                "rewrite",
                round_index,
                rewrite_result,
                continuation_call + 1,
            )
            generated_rewrite = rewrite_step.content
            before_characters = self._content_character_count(
                recovered_content
            )
            overlap_characters = 0
            appended_this_call = 0
            cleanup_occurrences_this_call = 0
            cleanup_characters_this_call = 0
            if rewrite_step.success:
                (
                    candidate_content,
                    overlap_characters,
                    appended_this_call,
                    cleanup_occurrences_this_call,
                    cleanup_characters_this_call,
                ) = self._append_continuation_without_repetition(
                    recovered_content,
                    generated_rewrite,
                )
                if appended_this_call:
                    recovered_content = candidate_content

            after_characters = self._content_character_count(
                recovered_content
            )
            net_appended_this_call = max(
                0,
                after_characters - before_characters,
            )
            appended_characters += net_appended_this_call
            if (
                appended_this_call
                and not net_appended_this_call
                and cleanup_occurrences_this_call
            ):
                rejected_duplicate_continuations.append(generated_rewrite)
            rewrite_step.metadata.update(
                {
                    "rewrite_mode": "stagnation_recovery_continuation",
                    "continuation_call": continuation_call,
                    "maximum_continuation_calls": (
                        self._continuation_calls_per_revision
                    ),
                    "target_additional_non_whitespace_characters": (
                        additional_target
                    ),
                    "preferred_maximum_additional_non_whitespace_characters": (
                        preferred_additional_maximum
                    ),
                    "generated_non_whitespace_characters": (
                        self._content_character_count(generated_rewrite)
                    ),
                    "trimmed_overlap_non_whitespace_characters": (
                        overlap_characters
                    ),
                    "appended_non_whitespace_characters": (
                        appended_this_call
                        if rewrite_step.success
                        else 0
                    ),
                    "net_appended_non_whitespace_characters": (
                        net_appended_this_call
                    ),
                    "post_append_repetition_cleanup_occurrences": (
                        cleanup_occurrences_this_call
                    ),
                    "post_append_repetition_cleanup_characters": (
                        cleanup_characters_this_call
                    ),
                    "content_non_whitespace_characters_before": (
                        before_characters
                    ),
                    "content_non_whitespace_characters_after": (
                        after_characters
                    ),
                    "continuation_target_reached": (
                        after_characters >= target_word_count
                    ),
                    "effective_max_tokens": rewrite_max_tokens,
                    "effective_temperature": continuation_temperature,
                    "outstanding_issue_ids": [
                        issue.issue_id
                        for issue in unresolved_issues
                    ],
                }
            )
            rewrite_step.content = (
                recovered_content
                if rewrite_step.success and appended_this_call
                else ""
            )
            recovery_steps.append(rewrite_step)

        return (
            recovered_content,
            recovery_steps,
            appended_characters,
            errors,
        )

    async def _execute_review_with_retry(
        self,
        request: ChapterWorkflowRequest,
        grounding: ChapterWorkflowGrounding | None,
        current_content: str,
        review_round: int,
        unresolved_issues: list[
            TrackedIssue
        ],
        consistency_context: str = "",
    ) -> tuple[
        list[WorkflowStep],
        WorkflowStep | None,
        ReviewReport | None,
        str | None,
    ]:

        attempt_steps: list[
            WorkflowStep
        ] = []

        last_error: str | None = None

        total_attempts = (
            1
            + request.review_retry_attempts
        )

        for attempt_index in range(
            1,
            total_attempts + 1,
        ):

            is_retry = attempt_index > 1

            reasoning_effort = (
                request
                .review_retry_reasoning_effort
                if is_retry
                else request
                .review_reasoning_effort
            )

            max_tokens = (
                min(
                    max(
                        request.review_max_tokens * 2,
                        self._review_retry_min_tokens,
                    ),
                    self._review_retry_max_tokens,
                )
                if is_retry
                else request.review_max_tokens
            )

            try:

                review_result = (
                    await self
                    ._agent_manager
                    .execute(
                        agent_name="review",
                        context=self._context(
                            request,
                            grounding=grounding,
                            instruction=(
                                self
                                ._review_instruction(
                                    current_content,
                                    review_round,
                                    unresolved_issues,
                                    request,
                                    (
                                        int(grounding.metadata["chapter_number"])
                                        if grounding is not None
                                        else None
                                    ),
                                    correction_error=(
                                        last_error or ""
                                    ),
                                    has_previous_chapter=bool(
                                        grounding is not None
                                        and grounding.accepted_manuscript_continuity
                                    ),
                                )
                            ),
                            stage="review",
                            round_index=(
                                review_round
                            ),
                            reasoning_effort=(
                                reasoning_effort
                            ),
                            temperature=(
                                request
                                .review_temperature
                            ),
                            max_tokens=max_tokens,
                            attempt_index=(
                                attempt_index
                            ),
                            consistency_context=consistency_context,
                        ),
                    )
                )

            except Exception as exc:

                last_error = str(exc) or last_error
                continue

            review_step = (
                self._step_from_result(
                    "review",
                    review_round,
                    review_result,
                    attempt_index,
                )
            )

            review_step.metadata.update(
                {
                    "review_attempt_index": (
                        attempt_index
                    ),
                    "review_retry_count": (
                        attempt_index - 1
                    ),
                    "review_fallback_used": (
                        is_retry
                    ),
                    "effective_reasoning_effort": (
                        reasoning_effort
                    ),
                    "effective_max_tokens": (
                        max_tokens
                    ),
                }
            )

            attempt_steps.append(
                review_step
            )

            output_truncated = (
                review_step.finish_reason
                == "length"
            )
            review_step.metadata[
                "review_output_truncated"
            ] = output_truncated

            if (
                review_step.success
                and review_step.content.strip()
                and not output_truncated
            ):
                try:
                    review_report = self._parse_review(
                        review_step.content,
                        chapter_number=(
                            int(
                                grounding.metadata[
                                    "chapter_number"
                                ]
                            )
                            if grounding is not None
                            else None
                        ),
                    )
                except ReviewOutputParseError as exc:
                    last_error = str(exc)
                    review_step.metadata[
                        "review_parse_error"
                    ] = last_error
                    if attempt_index == total_attempts:
                        try:
                            (
                                review_report,
                                dropped_fact_errors,
                            ) = self._parse_review_salvaging_candidate_facts(
                                review_step.content,
                                chapter_number=(
                                    int(
                                        grounding.metadata[
                                            "chapter_number"
                                        ]
                                    )
                                    if grounding is not None
                                    else None
                                ),
                            )
                        except ReviewOutputParseError as salvage_exc:
                            last_error = str(salvage_exc)
                            continue

                        if dropped_fact_errors:
                            review_step.metadata.update(
                                {
                                    "candidate_fact_salvage_used": True,
                                    "dropped_candidate_fact_count": len(
                                        dropped_fact_errors
                                    ),
                                    "dropped_candidate_fact_errors": (
                                        dropped_fact_errors
                                    ),
                                }
                            )
                            return (
                                attempt_steps,
                                review_step,
                                review_report,
                                None,
                            )
                    continue

                return (
                    attempt_steps,
                    review_step,
                    review_report,
                    None,
                )

            if output_truncated:
                last_error = (
                    "ReviewAgent output was truncated "
                    "(finish_reason=length)."
                )
            else:
                last_error = (
                    "ReviewAgent returned an empty "
                    "or unsuccessful result."
                )

        return (
            attempt_steps,
            None,
            None,
            last_error,
        )

    @staticmethod
    def _result(
        *,
        status: str,
        draft: str,
        current_content: str,
        steps: list[WorkflowStep],
        review_history: list[ReviewReport],
        review_raw_history: list[str],
        revision_rounds: int,
        quality_gate_passed: bool,
        metadata: dict[str, Any],
        quality_tracker: QualityTracker,
        revision_diffs: list[
            RevisionDiffSummary
        ],
        quality_gate_reasons: list[str],
        consistency_constraints: list[ConsistencyConstraint] | None = None,
        consistency_conflict_history: list[list[ConsistencyConflict]] | None = None,
        committee_history: list[ReviewCommitteeReport] | None = None,
    ) -> ChapterWorkflowResult:

        latest_review = (
            review_history[-1]
            if review_history
            else None
        )

        latest_raw = (
            review_raw_history[-1]
            if review_raw_history
            else ""
        )

        committee_records = [
            item.model_dump(mode="json")
            for item in (committee_history or [])
        ]

        unresolved = (
            quality_tracker.unresolved()
        )

        return ChapterWorkflowResult(
            status=status,
            draft=draft,
            review_report=latest_review,
            review_history=review_history,
            review_raw=latest_raw,
            review_raw_history=(
                review_raw_history
            ),
            committee_report=(
                committee_records[-1]
                if committee_records
                else None
            ),
            committee_history=committee_records,
            consistency_constraints=list(consistency_constraints or []),
            consistency_conflicts=(
                list(consistency_conflict_history[-1])
                if consistency_conflict_history
                else []
            ),
            consistency_conflict_history=[
                list(items)
                for items in (consistency_conflict_history or [])
            ],
            quality_scores=(
                latest_review.scores
                if latest_review
                else None
            ),
            quality_score_history=[
                report.scores
                for report in review_history
            ],
            issue_tracker=(
                quality_tracker.all_issues()
            ),
            issue_transitions=(
                quality_tracker.transitions()
            ),
            unresolved_issue_ids=[
                issue.issue_id
                for issue in unresolved
            ],
            quality_gate_reasons=(
                quality_gate_reasons
            ),
            revision_diffs=revision_diffs,
            final_content=current_content,
            revision_applied=(
                revision_rounds > 0
            ),
            revision_rounds=revision_rounds,
            quality_gate_passed=(
                quality_gate_passed
            ),
            workflow_steps=steps,
            usage=ChapterWorkflow._aggregate_usage(
                steps
            ),
            metadata=metadata,
        )

    async def run(
        self,
        request: ChapterWorkflowRequest,
    ) -> ChapterWorkflowResult:

        grounding = (
            self._grounding_service.resolve(request)
            if self._grounding_service.has_binding(request)
            else None
        )

        target_word_count = (
            max(0, grounding.target_word_count)
            if grounding is not None
            else 0
        )
        effective_chapter_max_tokens = (
            self._effective_generation_tokens(
                request.chapter_max_tokens,
                target_word_count,
            )
        )
        effective_rewrite_max_tokens = (
            self._effective_generation_tokens(
                request.rewrite_max_tokens,
                target_word_count,
            )
        )

        consistency_constraints: list[ConsistencyConstraint] = []
        consistency_context = ""
        consistency_conflict_history: list[list[ConsistencyConflict]] = []
        if grounding is not None:
            constraint_result = self._consistency_service.build_constraints(
                request.novel_id,
                ConsistencyConstraintRequest(
                    user_id=request.user_id,
                    chapter_number=int(grounding.metadata["chapter_number"]),
                    active_entity_ids=list(
                        grounding.metadata.get("active_entity_ids", [])
                    ),
                    pov_character_id=grounding.metadata.get(
                        "pov_character_id"
                    ),
                    char_budget=1800,
                ),
            )
            consistency_constraints = constraint_result.constraints
            consistency_context = self._consistency_service.render_constraints(
                [
                    item
                    for item in consistency_constraints
                    if item.category != "identity"
                ],
                1400,
            )

        steps: list[WorkflowStep] = []
        review_history: list[
            ReviewReport
        ] = []
        review_raw_history: list[str] = []
        revision_diffs: list[
            RevisionDiffSummary
        ] = []
        revision_rounds = 0
        quality_tracker = QualityTracker()
        quality_gate_reasons: list[str] = []
        committee_history: list[ReviewCommitteeReport] = []

        def finish(
            *,
            status: str,
            draft: str,
            current_content: str,
            quality_gate_passed: bool,
            metadata: dict[str, Any],
        ) -> ChapterWorkflowResult:

            result_metadata = (
                dict(grounding.metadata)
                if grounding is not None
                else {}
            )
            result_metadata.update(metadata)
            latest_conflicts = (
                consistency_conflict_history[-1]
                if consistency_conflict_history
                else []
            )
            critic_steps = [
                step
                for step in steps
                if step.stage == "critic"
            ]
            critic_usage = {
                "calls": len(critic_steps),
                "successful_calls": sum(
                    1 for step in critic_steps if step.success
                ),
                "prompt_tokens": sum(
                    step.prompt_tokens for step in critic_steps
                ),
                "completion_tokens": sum(
                    step.completion_tokens for step in critic_steps
                ),
                "total_tokens": sum(
                    step.total_tokens for step in critic_steps
                ),
                "latency_ms": sum(
                    step.latency_ms for step in critic_steps
                ),
            }
            critic_budget_remaining = None
            if request.critic_budget_tokens > 0:
                critic_budget_remaining = max(
                    0,
                    request.critic_budget_tokens
                    - critic_usage["total_tokens"],
                )
            result_metadata.update(
                {
                    "consistency_mode": "deterministic_review_gate",
                    "consistency_constraint_count": len(
                        consistency_constraints
                    ),
                    "consistency_context_chars": len(consistency_context),
                    "consistency_conflict_count": len(latest_conflicts),
                    "consistency_fact_persisted": False,
                    "target_word_count": target_word_count,
                    "content_non_whitespace_chars": (
                        self._content_character_count(current_content)
                    ),
                    "effective_chapter_max_tokens": (
                        effective_chapter_max_tokens
                    ),
                    "effective_rewrite_max_tokens": (
                        effective_rewrite_max_tokens
                    ),
                    "segmented_draft_used": segmented_draft_used,
                    "segmented_draft_segments": (
                        len(grounding.scene_beats)
                        if segmented_draft_used and grounding is not None
                        else 0
                    ),
                    "scene_retry_attempts": (
                        request.scene_retry_attempts
                        if segmented_draft_used
                        else 0
                    ),
                    "scene_checkpoint": (
                        {
                            key: value
                            for key, value in self._scene_checkpoint.items()
                            if key != "prefix_content"
                        }
                        if segmented_draft_used and self._scene_checkpoint
                        else None
                    ),
                    "scene_revision_ids": [
                        str(step.metadata.get("scene_revision_id"))
                        for step in steps
                        if step.stage == "draft"
                        and step.metadata.get("scene_revision_id")
                    ],
                    "cross_chapter_repetition": (
                        self._cross_chapter_repetition(
                            current_content,
                            grounding,
                        )
                    ),
                    "cross_chapter_opening_repetition": (
                        self._cross_chapter_opening_repetition(
                            current_content,
                            grounding,
                        )
                    ),
                    "intra_chapter_repetition": (
                        self._intra_chapter_repetition(current_content)
                    ),
                    "meta_output_prefix": (
                        self._meta_output_prefix(current_content)
                    ),
                    "critic_budget_tokens": request.critic_budget_tokens,
                    "critic_budget_remaining": critic_budget_remaining,
                    "critic_usage": critic_usage,
                }
            )

            return self._result(
                status=status,
                draft=draft,
                current_content=(
                    current_content
                ),
                steps=steps,
                review_history=(
                    review_history
                ),
                review_raw_history=(
                    review_raw_history
                ),
                revision_rounds=(
                    revision_rounds
                ),
                quality_gate_passed=(
                    quality_gate_passed
                ),
                metadata=result_metadata,
                quality_tracker=(
                    quality_tracker
                ),
                revision_diffs=(
                    revision_diffs
                ),
                quality_gate_reasons=(
                    quality_gate_reasons
                ),
                consistency_constraints=consistency_constraints,
                consistency_conflict_history=consistency_conflict_history,
                committee_history=committee_history,
            )

        segmented_draft_used = self._use_segmented_draft(grounding)
        draft = ""
        resume_scene_order = 0
        current_content = ""

        if segmented_draft_used and self._scene_checkpoint:
            checkpoint_prefix = str(
                self._scene_checkpoint.get("prefix_content") or ""
            ).strip()
            resume_scene_order = max(
                0,
                min(
                    int(self._scene_checkpoint.get("scene_order") or 0),
                    len(grounding.scene_beats),
                ),
            )
            if checkpoint_prefix and resume_scene_order:
                current_content = checkpoint_prefix
                steps.append(
                    WorkflowStep(
                        stage="draft",
                        round_index=0,
                        attempt_index=1,
                        agent="scene_checkpoint",
                        success=True,
                        content=checkpoint_prefix,
                        metadata={
                            "checkpoint": True,
                            "checkpoint_scene_order": resume_scene_order,
                            "checkpoint_scene_revision_ids": list(
                                self._scene_checkpoint.get(
                                    "scene_revision_ids", []
                                )
                                or []
                            ),
                            "checkpoint_source_run_id": str(
                                self._scene_checkpoint.get("source_run_id") or ""
                            ),
                            "checkpoint_content_hash": str(
                                self._scene_checkpoint.get(
                                    "prefix_content_hash", ""
                                )
                            ),
                        },
                    )
                )

        if segmented_draft_used:
            assert grounding is not None
            for segment_index in range(
                resume_scene_order + 1,
                len(grounding.scene_beats) + 1,
            ):
                scene_feedback: list[str] = []
                scene_accepted = False
                scene_error = ""
                max_scene_attempts = request.scene_retry_attempts + 1
                for scene_retry_index in range(max_scene_attempts):
                    segment_instruction, segment_target = (
                        self._segmented_draft_instruction(
                            grounding=grounding,
                            segment_index=segment_index,
                            previous_segment=current_content,
                            validation_feedback=scene_feedback,
                        )
                    )
                    try:
                        draft_result = await self._agent_manager.execute(
                            agent_name="chapter",
                            context=self._context(
                                request,
                                grounding=grounding,
                                instruction=segment_instruction,
                                stage="draft",
                                round_index=0,
                                reasoning_effort=request.chapter_reasoning_effort,
                                temperature=request.chapter_temperature,
                                max_tokens=min(
                                    effective_chapter_max_tokens,
                                    max(1200, segment_target * 3),
                                ),
                                attempt_index=(
                                    segment_index
                                    + scene_retry_index * len(grounding.scene_beats)
                                ),
                                consistency_context=consistency_context,
                                include_previous_chapter_handoff=False,
                                grounding_message_override=(
                                    grounding.segment_messages[segment_index - 1]
                                    if len(grounding.segment_messages)
                                    >= segment_index
                                    else None
                                ),
                            ),
                        )
                    except Exception as exc:
                        scene_error = str(exc)
                        scene_feedback = [
                            "scene_generation_exception:" + scene_error[:500]
                        ]
                        if scene_retry_index + 1 < max_scene_attempts:
                            continue
                        return finish(
                            status="draft_failed",
                            draft=current_content,
                            current_content=current_content,
                            quality_gate_passed=False,
                            metadata={
                                "error": scene_error,
                                "failed_stage": "draft",
                                "failed_segment": segment_index,
                                "scene_retry_attempts": scene_retry_index + 1,
                                "termination_reason": "draft_segment_exception",
                                "segmented_draft_used": True,
                            },
                        )

                    draft_step = self._step_from_result(
                        "draft",
                        0,
                        draft_result,
                        segment_index
                        + scene_retry_index * len(grounding.scene_beats),
                    )
                    generated_segment = draft_step.content
                    segment_contract_violations = (
                        self._segment_contract_violations(
                            grounding,
                            segment_index,
                            generated_segment,
                        )
                    )
                    overlap_characters = 0
                    appended_characters = 0
                    cleanup_occurrences = 0
                    cleanup_characters = 0
                    candidate_content = current_content
                    if draft_step.success and generated_segment.strip():
                        if current_content:
                            (
                                combined,
                                overlap_characters,
                                appended_characters,
                                cleanup_occurrences,
                                cleanup_characters,
                            ) = self._append_continuation_without_repetition(
                                current_content,
                                generated_segment,
                            )
                            if appended_characters:
                                candidate_content = combined
                        else:
                            candidate_content = generated_segment.strip()
                            appended_characters = self._content_character_count(
                                candidate_content
                            )
                    if not draft_step.success:
                        scene_feedback = ["scene_generation_failed"]
                    elif not generated_segment.strip():
                        scene_feedback = ["scene_content_empty"]
                    elif not appended_characters:
                        scene_feedback = ["scene_content_duplicate_or_empty"]
                    else:
                        scene_feedback = list(segment_contract_violations)
                    scene_validation_valid = bool(
                        draft_step.success
                        and generated_segment.strip()
                        and appended_characters
                        and not segment_contract_violations
                    )
                    scene_contract_data = (
                        grounding.segment_contracts[segment_index - 1].get(
                            "scene_contract",
                            {},
                        )
                        if len(grounding.segment_contracts) >= segment_index
                        else {}
                    )
                    draft_step.metadata.update(
                        {
                            "draft_mode": "chapter_plan_scene_segments",
                            "segment_index": segment_index,
                            "segment_count": len(grounding.scene_beats),
                            "scene_retry_index": scene_retry_index,
                            "scene_retry_limit": request.scene_retry_attempts,
                            "scene_id": scene_contract_data.get(
                                "scene_id",
                                f"scene-{segment_index}",
                            ),
                            "scene_order": segment_index,
                            "chapter_plan_id": scene_contract_data.get(
                                "chapter_plan_id",
                                grounding.metadata.get("chapter_plan_id", ""),
                            ),
                            "chapter_plan_revision": scene_contract_data.get(
                                "chapter_plan_revision",
                                grounding.metadata.get(
                                    "chapter_plan_revision",
                                    1,
                                ),
                            ),
                            "chapter_number": scene_contract_data.get(
                                "chapter_number",
                                grounding.metadata.get("chapter_number", 1),
                            ),
                            "source_digest": scene_contract_data.get(
                                "source_digest",
                                grounding.metadata.get(
                                    "scene_plan_source_digest",
                                    "",
                                ),
                            ),
                            "scene_revision_id": hashlib.sha256(
                                (
                                    f"{scene_contract_data.get('scene_id', f'scene-{segment_index}')}|"
                                    f"{scene_contract_data.get('source_digest', '')}|"
                                    f"{scene_retry_index}"
                                ).encode("utf-8")
                            ).hexdigest(),
                            "scene_candidate_content_hash": hashlib.sha256(
                                generated_segment.encode("utf-8")
                            ).hexdigest(),
                            "state_change_types": [
                                str(item.get("change_type") or "")
                                for item in scene_contract_data.get(
                                    "required_changes", []
                                )
                                if isinstance(item, dict)
                                and str(item.get("change_type") or "").strip()
                            ],
                            "segment_target_non_whitespace_characters": (
                                segment_target
                            ),
                            "segment_non_whitespace_characters": (
                                self._content_character_count(generated_segment)
                            ),
                            "trimmed_overlap_non_whitespace_characters": (
                                overlap_characters
                            ),
                            "appended_non_whitespace_characters": (
                                appended_characters
                            ),
                            "post_append_repetition_cleanup_occurrences": (
                                cleanup_occurrences
                            ),
                            "post_append_repetition_cleanup_characters": (
                                cleanup_characters
                            ),
                            "segment_contract_violations": (
                                segment_contract_violations
                            ),
                            "scene_validation": {
                                "valid": scene_validation_valid,
                                "violation_codes": list(
                                    segment_contract_violations
                                ),
                            },
                            "scene_candidate_committed": False,
                        }
                    )
                    steps.append(draft_step)
                    if (
                        draft_step.success
                        and generated_segment.strip()
                        and appended_characters
                        and not segment_contract_violations
                    ):
                        current_content = candidate_content
                        draft_step.metadata["scene_candidate_committed"] = True
                        scene_accepted = True
                        break

                if not scene_accepted:
                    return finish(
                        status="draft_failed",
                        draft=current_content,
                        current_content=current_content,
                        quality_gate_passed=False,
                        metadata={
                            "failed_stage": "draft",
                            "failed_segment": segment_index,
                            "scene_retry_attempts": max_scene_attempts,
                            "termination_reason": (
                                "scene_retry_budget_exhausted"
                                if scene_feedback
                                else "empty_or_duplicate_segment"
                            ),
                            "segment_contract_violations": scene_feedback,
                            "segmented_draft_used": True,
                        },
                    )
            draft = current_content
        else:
            try:
                draft_result = await self._agent_manager.execute(
                    agent_name="chapter",
                    context=self._context(
                        request,
                        grounding=grounding,
                        instruction=self._draft_instruction(
                            request.instruction,
                            grounding,
                        ),
                        stage="draft",
                        round_index=0,
                        reasoning_effort=request.chapter_reasoning_effort,
                        temperature=request.chapter_temperature,
                        max_tokens=effective_chapter_max_tokens,
                        consistency_context=consistency_context,
                    ),
                )
            except Exception as exc:
                return finish(
                    status="draft_failed",
                    draft="",
                    current_content="",
                    quality_gate_passed=False,
                    metadata={
                        "error": str(exc),
                        "failed_stage": "draft",
                        "termination_reason": "draft_exception",
                        "segmented_draft_used": False,
                    },
                )

            draft_step = self._step_from_result(
                "draft",
                0,
                draft_result,
            )
            steps.append(draft_step)
            draft = draft_step.content
            current_content = draft
            if not draft_step.success or not draft.strip():
                return finish(
                    status="draft_failed",
                    draft=draft,
                    current_content=draft,
                    quality_gate_passed=False,
                    metadata={
                        "failed_stage": "draft",
                        "termination_reason": "empty_or_failed_draft",
                        "segmented_draft_used": False,
                    },
                )

        seen_fingerprints = {
            self._content_fingerprint(
                current_content
            )
        }

        review_round = 1

        while True:

            previous_unresolved = (
                quality_tracker.unresolved()
            )

            (
                review_attempt_steps,
                review_step,
                review_report,
                review_error,
            ) = await self._execute_review_with_retry(
                request,
                grounding,
                current_content,
                review_round,
                previous_unresolved,
                consistency_context,
            )

            steps.extend(
                review_attempt_steps
            )

            if review_step is None:

                parse_failed = any(
                    step.metadata.get(
                        "review_parse_error"
                    )
                    for step in review_attempt_steps
                )
                failed_review_raw = next(
                    (
                        step.content
                        for step in reversed(
                            review_attempt_steps
                        )
                        if step.content.strip()
                    ),
                    "",
                )
                if failed_review_raw:
                    review_raw_history.append(
                        failed_review_raw
                    )

                return finish(
                    status=(
                        "review_parse_failed"
                        if parse_failed
                        else "review_failed"
                    ),
                    draft=draft,
                    current_content=(
                        current_content
                    ),
                    quality_gate_passed=False,
                    metadata={
                        "error": review_error,
                        "failed_stage": (
                            "review_parse"
                            if parse_failed
                            else "review"
                        ),
                        "failed_round": (
                            review_round
                        ),
                        "review_attempts": (
                            1
                            + request
                            .review_retry_attempts
                        ),
                        "termination_reason": (
                            "review_parse_failed"
                            if parse_failed
                            else "review_retries_exhausted"
                        ),
                    },
                )

            review_raw = review_step.content

            review_raw_history.append(
                review_raw
            )

            if review_report is None:
                raise RuntimeError(
                    "Validated review report is missing."
                )

            review_report = (
                self._apply_consistency_review(
                    request=request,
                    grounding=grounding,
                    content=current_content,
                    report=review_report,
                    conflict_history=consistency_conflict_history,
                )
            )

            review_report = (
                quality_tracker.apply_review(
                    review_report,
                    review_round,
                )
            )

            review_history.append(
                review_report
            )

            unresolved_issues = (
                quality_tracker.unresolved()
            )

            quality_gate_reasons = (
                self._quality_gate_reasons(
                    review_report,
                    unresolved_issues,
                    request,
                    current_content,
                    grounding,
                )
            )

            scene_validation_records = [
                {
                    "scene_id": str(step.metadata.get("scene_id") or ""),
                    "retry_index": int(step.metadata.get("scene_retry_index") or 0),
                    "valid": bool(
                        (step.metadata.get("scene_validation") or {}).get(
                            "valid", False
                        )
                    ),
                    "violation_codes": list(
                        (step.metadata.get("scene_validation") or {}).get(
                            "violation_codes", []
                        )
                        or []
                    ),
                    "evidence": str(
                        (step.metadata.get("scene_validation") or {}).get(
                            "evidence", ""
                        )
                        or ""
                    ),
                    "state_change_types": list(
                        step.metadata.get("state_change_types", []) or []
                    ),
                }
                for step in steps
                if step.stage == "draft" and step.metadata.get("scene_id")
            ]
            critic_steps: list[WorkflowStep] = []
            critic_results: list[dict[str, object]] = []
            evaluated_critic_names = list(request.critic_names)
            protected_quality_vector = None
            protected_quality_dimensions: list[str] = []
            affected_scene_ids: list[str] = []
            # After a targeted rewrite, re-run only the specialists named by
            # the previous committee.  Other dimensions retain a deterministic
            # regression floor until a chapter-scoped rewrite asks for a full
            # review again.
            if committee_history:
                previous_committee = committee_history[-1]
                previous_scope = previous_committee.rewrite_scope
                if (
                    previous_scope.scope == "scene"
                    and previous_scope.critic_names
                    and all(
                        item in SPECIALIZED_CRITICS
                        for item in previous_scope.critic_names
                    )
                ):
                    evaluated_critic_names = list(previous_scope.critic_names)
                    affected_scene_ids = list(previous_scope.affected_scene_ids)
                    protected_quality_vector = previous_committee.quality_vector
                    critic_dimension_map = {
                        "continuity": "continuity",
                        "world_consistency": "continuity",
                        "character_consistency": "character",
                        "plot_logic": "plot",
                        "prose_quality": "prose",
                        "pacing": "pacing",
                        "emotion": "emotion",
                        "originality": "originality",
                    }
                    protected_quality_dimensions = [
                        dimension
                        for dimension, owner in critic_dimension_map.items()
                        if owner not in evaluated_critic_names
                    ]
            if request.critic_mode == "hybrid":
                critic_budget_remaining = None
                if request.critic_budget_tokens > 0:
                    critic_tokens_used = sum(
                        step.total_tokens
                        for step in steps
                        if step.stage == "critic"
                    )
                    critic_budget_remaining = max(
                        0,
                        request.critic_budget_tokens - critic_tokens_used,
                    )
                critic_steps, critic_results = await self._execute_critic_panel(
                    request,
                    grounding,
                    current_content,
                    review_report,
                    review_round,
                    consistency_context,
                    critic_budget_remaining=critic_budget_remaining,
                    critic_names=evaluated_critic_names,
                    affected_scene_ids=affected_scene_ids,
                )
                steps.extend(critic_steps)
            else:
                critic_budget_remaining = None
            critic_tokens_used_after = sum(
                step.total_tokens
                for step in steps
                if step.stage == "critic"
            )
            if request.critic_budget_tokens > 0:
                critic_budget_remaining = max(
                    0,
                    request.critic_budget_tokens - critic_tokens_used_after,
                )
            committee_report = ReviewCommittee.evaluate(
                review_report,
                scene_validations=scene_validation_records,
                deterministic_gate_reasons=quality_gate_reasons,
                minimum_overall_score=request.minimum_overall_score,
                minimum_dimension_score=request.minimum_dimension_score,
                story_state_proposal_present=(
                    review_report.story_state_proposal is not None
                ),
                llm_critic_results=critic_results,
                critic_mode=request.critic_mode,
                critic_budget_tokens=request.critic_budget_tokens,
                critic_budget_remaining=critic_budget_remaining,
                evaluated_critic_names=evaluated_critic_names,
                protected_quality_vector=protected_quality_vector,
                protected_quality_dimensions=protected_quality_dimensions,
                story_state_obligations=(
                    grounding.story_state_obligations
                    if grounding is not None
                    else ()
                ),
            )
            committee_history.append(committee_report)
            review_step.metadata["committee_report"] = committee_report.model_dump(
                mode="json"
            )
            quality_gate_reasons = list(
                dict.fromkeys(
                    quality_gate_reasons
                    + committee_report.hard_gate_failures
                    + (
                        [
                            f"committee:{item}"
                            for item in committee_report.targeted_rewrite_plan
                            if item.startswith("critic_failed:")
                            or item.startswith("finding:llm:")
                            or item.startswith("score:")
                        ]
                        if request.critic_mode == "hybrid"
                        else []
                    )
                )
            )

            if (
                request.critic_mode == "hybrid"
                and committee_report.decision == "review_required"
            ):
                return finish(
                    status="review_required",
                    draft=draft,
                    current_content=current_content,
                    quality_gate_passed=False,
                    metadata={
                        "critic_mode": request.critic_mode,
                        "critic_failures": committee_report.critic_failures,
                        "termination_reason": (
                            "specialist_critic_review_required"
                        ),
                        "final_review_round": review_round,
                    },
                )

            if not quality_gate_reasons:

                return finish(
                    status="completed",
                    draft=draft,
                    current_content=(
                        current_content
                    ),
                    quality_gate_passed=True,
                    metadata={
                        "auto_rewrite": (
                            request.auto_rewrite
                        ),
                        "revision_required": (
                            False
                        ),
                        "review_parse_success": (
                            True
                        ),
                        "termination_reason": (
                            "quality_gate_passed"
                        ),
                        "final_review_round": (
                            review_round
                        ),
                        "minimum_overall_score": (
                            request
                            .minimum_overall_score
                        ),
                        "minimum_dimension_score": (
                            request
                            .minimum_dimension_score
                        ),
                    },
                )

            if not request.auto_rewrite:

                return finish(
                    status="completed",
                    draft=draft,
                    current_content=(
                        current_content
                    ),
                    quality_gate_passed=False,
                    metadata={
                        "auto_rewrite": False,
                        "revision_required": True,
                        "review_parse_success": (
                            True
                        ),
                        "termination_reason": (
                            "auto_rewrite_disabled"
                        ),
                    },
                )

            if (
                revision_rounds
                >= request.max_revision_rounds
            ):

                return finish(
                    status=(
                        "max_revisions_reached"
                    ),
                    draft=draft,
                    current_content=(
                        current_content
                    ),
                    quality_gate_passed=False,
                    metadata={
                        "auto_rewrite": True,
                        "revision_required": True,
                        "review_parse_success": (
                            True
                        ),
                        "termination_reason": (
                            "max_revisions_reached"
                        ),
                        "max_revision_rounds": (
                            request
                            .max_revision_rounds
                        ),
                    },
                )

            next_revision_round = (
                revision_rounds + 1
            )

            latest_conflicts = (
                consistency_conflict_history[-1]
                if consistency_conflict_history
                else []
            )
            continuation_expansion = self._can_expand_by_continuation(
                review_report,
                unresolved_issues,
                latest_conflicts,
                quality_gate_reasons,
                content_character_count=(
                    self._content_character_count(current_content)
                ),
                target_word_count=target_word_count,
            )
            revision_source_content = current_content
            if continuation_expansion:
                (
                    revised_content,
                    removed_repetition_occurrences,
                    removed_repetition_characters,
                ) = self._remove_intra_chapter_repetition(current_content)
                cleanup_applied = bool(removed_repetition_occurrences)
                appended_characters = 0
                continuation_errors: list[str] = []
                continuation_had_output = False
                continuation_calls_executed = 0
                rejected_duplicate_continuations: list[str] = []

                if cleanup_applied:
                    steps.append(
                        WorkflowStep(
                            stage="rewrite",
                            round_index=next_revision_round,
                            attempt_index=1,
                            agent="deterministic_repetition_cleanup",
                            success=True,
                            content=revised_content,
                            metadata={
                                "rewrite_mode": (
                                    "deterministic_repetition_cleanup"
                                ),
                                "removed_repetition_occurrences": (
                                    removed_repetition_occurrences
                                ),
                                "removed_repetition_non_whitespace_characters": (
                                    removed_repetition_characters
                                ),
                                "content_non_whitespace_characters_before": (
                                    self._content_character_count(
                                        current_content
                                    )
                                ),
                                "content_non_whitespace_characters_after": (
                                    self._content_character_count(
                                        revised_content
                                    )
                                ),
                            },
                        )
                    )

                for continuation_call in range(
                    1,
                    self._continuation_calls_per_revision + 1,
                ):
                    if (
                        self._content_character_count(revised_content)
                        >= target_word_count
                    ):
                        break
                    continuation_calls_executed = continuation_call

                    (
                        rewrite_instruction,
                        additional_target,
                        preferred_additional_maximum,
                    ) = self._continuation_expansion_instruction(
                        revised_content,
                        target_word_count=target_word_count,
                        continuation_call=continuation_call,
                        maximum_continuation_calls=(
                            self._continuation_calls_per_revision
                        ),
                        rejected_continuations=(
                            rejected_duplicate_continuations
                        ),
                    )
                    rewrite_max_tokens = min(
                        effective_rewrite_max_tokens,
                        max(1200, preferred_additional_maximum * 2),
                    )
                    continuation_temperature = min(
                        1.0,
                        request.rewrite_temperature
                        + 0.15 * len(rejected_duplicate_continuations),
                    )

                    try:
                        rewrite_result = (
                            await self
                            ._agent_manager
                            .execute(
                                agent_name="rewrite",
                                context=self._context(
                                    request,
                                    grounding=grounding,
                                    instruction=rewrite_instruction,
                                    stage="rewrite",
                                    round_index=next_revision_round,
                                    reasoning_effort=(
                                        request.rewrite_reasoning_effort
                                    ),
                                    temperature=continuation_temperature,
                                    max_tokens=rewrite_max_tokens,
                                    attempt_index=continuation_call,
                                    consistency_context=consistency_context,
                                ),
                            )
                        )
                    except Exception as exc:
                        continuation_errors.append(str(exc))
                        continue

                    rewrite_step = self._step_from_result(
                        "rewrite",
                        next_revision_round,
                        rewrite_result,
                        continuation_call,
                    )
                    generated_rewrite = rewrite_step.content
                    before_characters = self._content_character_count(
                        revised_content
                    )
                    overlap_characters = 0
                    appended_this_call = 0
                    cleanup_occurrences_this_call = 0
                    cleanup_characters_this_call = 0
                    if rewrite_step.success:
                        (
                            candidate_content,
                            overlap_characters,
                            appended_this_call,
                            cleanup_occurrences_this_call,
                            cleanup_characters_this_call,
                        ) = self._append_continuation_without_repetition(
                            revised_content,
                            generated_rewrite,
                        )
                    continuation_had_output = (
                        continuation_had_output
                        or (
                            rewrite_step.success
                            and bool(generated_rewrite.strip())
                        )
                    )

                    if rewrite_step.success and appended_this_call:
                        revised_content = candidate_content
                        removed_repetition_occurrences += (
                            cleanup_occurrences_this_call
                        )
                        removed_repetition_characters += (
                            cleanup_characters_this_call
                        )
                        cleanup_applied = bool(
                            removed_repetition_occurrences
                        )

                    after_characters = self._content_character_count(
                        revised_content
                    )
                    net_appended_this_call = max(
                        0,
                        after_characters - before_characters,
                    )
                    appended_characters += net_appended_this_call
                    if (
                        appended_this_call
                        and not net_appended_this_call
                        and cleanup_occurrences_this_call
                    ):
                        rejected_duplicate_continuations.append(
                            generated_rewrite
                        )
                    rewrite_step.metadata.update(
                        {
                            "rewrite_mode": "continuation_expansion",
                            "continuation_call": continuation_call,
                            "maximum_continuation_calls": (
                                self._continuation_calls_per_revision
                            ),
                            "target_additional_non_whitespace_characters": (
                                additional_target
                            ),
                            "preferred_maximum_additional_non_whitespace_characters": (
                                preferred_additional_maximum
                            ),
                            "generated_non_whitespace_characters": (
                                self._content_character_count(
                                    generated_rewrite
                                )
                            ),
                            "trimmed_overlap_non_whitespace_characters": (
                                overlap_characters
                            ),
                            "appended_non_whitespace_characters": (
                                appended_this_call
                                if rewrite_step.success
                                else 0
                            ),
                            "net_appended_non_whitespace_characters": (
                                net_appended_this_call
                            ),
                            "post_append_repetition_cleanup_occurrences": (
                                cleanup_occurrences_this_call
                            ),
                            "post_append_repetition_cleanup_characters": (
                                cleanup_characters_this_call
                            ),
                            "content_non_whitespace_characters_before": (
                                before_characters
                            ),
                            "content_non_whitespace_characters_after": (
                                after_characters
                            ),
                            "continuation_target_reached": (
                                after_characters >= target_word_count
                            ),
                            "effective_max_tokens": rewrite_max_tokens,
                            "effective_temperature": continuation_temperature,
                            "deterministic_repetition_cleanup_applied": (
                                cleanup_applied
                            ),
                            "removed_repetition_occurrences": (
                                removed_repetition_occurrences
                            ),
                            "removed_repetition_non_whitespace_characters": (
                                removed_repetition_characters
                            ),
                        }
                    )
                    rewrite_step.content = (
                        revised_content
                        if rewrite_step.success and appended_this_call
                        else ""
                    )
                    steps.append(rewrite_step)

                if (
                    not appended_characters
                    and not cleanup_applied
                ):
                    return finish(
                        status=(
                            "stagnation_detected"
                            if continuation_had_output
                            else "rewrite_failed"
                        ),
                        draft=draft,
                        current_content=current_content,
                        quality_gate_passed=False,
                        metadata={
                            "error": "; ".join(continuation_errors),
                            "failed_stage": "rewrite",
                            "failed_round": next_revision_round,
                            "continuation_calls": continuation_calls_executed,
                            "termination_reason": (
                                "continuation_no_new_content"
                                if continuation_had_output
                                else "continuation_calls_failed"
                            ),
                        },
                    )
            else:
                rewrite_instruction = self._rewrite_instruction(
                    current_content,
                    review_report,
                    unresolved_issues,
                    next_revision_round,
                    request,
                    latest_conflicts,
                    quality_gate_reasons,
                    target_word_count,
                    committee_report.findings,
                )
                rewrite_max_tokens = effective_rewrite_max_tokens
                try:
                    rewrite_result = (
                        await self
                        ._agent_manager
                        .execute(
                            agent_name="rewrite",
                            context=self._context(
                                request,
                                grounding=grounding,
                                instruction=rewrite_instruction,
                                stage="rewrite",
                                round_index=next_revision_round,
                                reasoning_effort=(
                                    request.rewrite_reasoning_effort
                                ),
                                temperature=request.rewrite_temperature,
                                max_tokens=rewrite_max_tokens,
                                consistency_context=consistency_context,
                            ),
                        )
                    )
                except Exception as exc:
                    return finish(
                        status="rewrite_failed",
                        draft=draft,
                        current_content=current_content,
                        quality_gate_passed=False,
                        metadata={
                            "error": str(exc),
                            "failed_stage": "rewrite",
                            "failed_round": next_revision_round,
                            "termination_reason": "rewrite_exception",
                        },
                    )

                rewrite_step = self._step_from_result(
                    "rewrite",
                    next_revision_round,
                    rewrite_result,
                )
                rewrite_step.metadata.update(
                    {
                        "rewrite_mode": "full_revision",
                        "target_additional_non_whitespace_characters": 0,
                        "preferred_maximum_additional_non_whitespace_characters": 0,
                        "effective_max_tokens": rewrite_max_tokens,
                    }
                )
                steps.append(rewrite_step)
                revised_content = rewrite_step.content

                if (
                    not rewrite_step.success
                    or not revised_content.strip()
                ):
                    return finish(
                        status="rewrite_failed",
                        draft=draft,
                        current_content=current_content,
                        quality_gate_passed=False,
                        metadata={
                            "failed_stage": "rewrite",
                            "failed_round": next_revision_round,
                            "termination_reason": "empty_or_failed_rewrite",
                        },
                    )

                repeated_fingerprint = (
                    self._content_fingerprint(revised_content)
                    in seen_fingerprints
                )
                if (
                    repeated_fingerprint
                    and target_word_count
                    and self._content_character_count(revised_content)
                    < target_word_count
                ):
                    (
                        revised_content,
                        recovery_steps,
                        recovered_characters,
                        recovery_errors,
                    ) = await self._recover_stagnated_short_revision(
                        request=request,
                        grounding=grounding,
                        content=revised_content,
                        target_word_count=target_word_count,
                        round_index=next_revision_round,
                        effective_rewrite_max_tokens=(
                            effective_rewrite_max_tokens
                        ),
                        unresolved_issues=unresolved_issues,
                        quality_gate_reasons=quality_gate_reasons,
                        consistency_context=consistency_context,
                    )
                    steps.extend(recovery_steps)
                    rewrite_step.metadata.update(
                        {
                            "stagnation_recovery_attempted": True,
                            "stagnation_recovery_appended_non_whitespace_characters": (
                                recovered_characters
                            ),
                            "stagnation_recovery_errors": recovery_errors,
                        }
                    )

            revision_diff = (
                build_revision_diff(
                    before=revision_source_content,
                    after=revised_content,
                    round_index=(
                        next_revision_round
                    ),
                )
            )

            revision_diffs.append(
                revision_diff
            )

            fingerprint = (
                self._content_fingerprint(
                    revised_content
                )
            )

            if fingerprint in seen_fingerprints:

                return finish(
                    status=(
                        "stagnation_detected"
                    ),
                    draft=draft,
                    current_content=(
                        current_content
                    ),
                    quality_gate_passed=False,
                    metadata={
                        "failed_stage": "rewrite",
                        "failed_round": (
                            next_revision_round
                        ),
                        "termination_reason": (
                            "repeated_content"
                        ),
                    },
                )

            seen_fingerprints.add(
                fingerprint
            )

            current_content = revised_content
            revision_rounds = (
                next_revision_round
            )
            review_round += 1
