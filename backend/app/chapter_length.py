"""Shared character counts and budgets for prose, scenes and book reviews."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Sequence


TARGET_MINIMUM = 3300
PREFERRED_MAXIMUM = 4500
HARD_MAXIMUM = 8000
SEGMENTED_DRAFT_MIN_TARGET = 2000


def character_count(content: str) -> int:
    return len("".join(content.split()))


def review_tolerance(target: int) -> int:
    return max(100, target // 5)


def book_revision_window(target: int, bounds: dict[str, Any]) -> tuple[int, int]:
    """The same verified plan and review window applies at drafting and import."""
    minimum = max(bounds.get("minimum_non_whitespace_characters") or target,
                  target - review_tolerance(target), 1)
    maximum = ChapterLength.for_plan(
        target, auto=True, maximum=bounds.get("maximum_non_whitespace_characters"),
    ).maximum
    if not target or maximum is None or minimum > maximum:
        raise ValueError("Book review length window conflicts with the accepted Chapter Plan.")
    return minimum, maximum


@dataclass(frozen=True)
class ChapterLength:
    target: int
    preferred_maximum: int
    maximum: int | None
    writing_aim: int | None = None

    @classmethod
    def for_plan(
        cls, target: int, *, auto: bool = False,
        minimum: int | None = None, preferred_maximum: int | None = None,
        writing_aim: int | None = None, maximum: int | None = None,
    ) -> ChapterLength:
        if auto:
            ceiling = min(HARD_MAXIMUM, target + review_tolerance(target)) if target else HARD_MAXIMUM
            # An explicit boundary maximum is the caller's hard limit. The
            # automatic target-based ceiling applies only when no maximum was
            # supplied.
            maximum = maximum if maximum is not None else ceiling
        aim = max(target, minimum or 0)
        if maximum is not None:
            aim = min(aim, maximum)
        if preferred_maximum is not None:
            preferred = max(aim, preferred_maximum)
        else:
            preferred = aim + max(300, aim // 5) if aim else 0
            if auto and TARGET_MINIMUM <= aim <= PREFERRED_MAXIMUM:
                preferred = min(preferred, PREFERRED_MAXIMUM)
        if maximum is not None:
            preferred = min(preferred, maximum)
        requested_writing_aim = (
            (aim + preferred) // 2
            if writing_aim is None
            else writing_aim
        )
        effective_writing_aim = min(
            preferred,
            max(aim, requested_writing_aim),
        )
        return cls(aim, preferred, maximum, effective_writing_aim)

    def revision_guidance(self, source: str, *, compact: bool, preserve_length: bool = False) -> str:
        """Budget from the text actually being edited. Never mutate the source."""
        actual = character_count(source)
        if 0 < actual < self.target and not compact and self.maximum is not None:
            aim = self.writing_aim or (
                self.target + self.preferred_maximum
            ) // 2
            return (
                "REVISION_LENGTH_BUDGET\n"
                f"source_non_whitespace_characters={actual}\n"
                f"editing_aim={aim}\n"
                f"minimum_net_growth={self.target - actual}\n"
                f"planned_net_growth={aim - actual}\n"
                f"hard_maximum={self.maximum}\n"
                f"现稿{actual}个非空白字符。扣除删改后，至少净增{self.target - actual}字，"
                f"争取净增{aim - actual}字，写到约{aim}字。"
                "在本轮允许修改的场景内，展开促成选择的动作、对话和后果。"
                "把新增内容安排在原定收束前，保持事件顺序和人物知情范围。"
                "禁止重复、提前兑现后续情节或在结尾另起一场。只交付修订后的完整正文。\n"
                "REVISION_LENGTH_BUDGET_END\n"
            )
        if not self.target or actual < self.target:
            return ""
        if not compact and (self.maximum is None or actual <= self.maximum):
            if not preserve_length or self.maximum is None:
                return ""
            # A chapter that already fits can shrink substantially when a reviewer
            # asks for tighter pacing. Give a limit on net cuts, never a cut quota.
            return (
                "REVISION_LENGTH_BUDGET\n"
                f"source_non_whitespace_characters={actual}\n"
                f"maximum_net_cut={actual - self.target}\n"
                f"hard_maximum={self.maximum}\n"
                f"现稿{actual}个非空白字符，已达标。修订后全章至少{self.target}字，"
                f"最多净减{actual - self.target}字，无须刻意增删。"
                "按审读意见修正，保留不涉及问题的有效段落。删去重复后若篇幅不足，只在可修改范围内、"
                "原定收束前展开已有的选择、动作及其后果。不得靠复述、提前写后章或续写结尾补字。"
                "只交付修订后的完整正文。\nREVISION_LENGTH_BUDGET_END\n"
            )
        ceiling = min(self.preferred_maximum, self.target + self.target // 10)
        aim = min(actual, (self.target + ceiling) // 2)
        cut = actual - aim
        fields = [
            "REVISION_LENGTH_BUDGET",
            f"source_non_whitespace_characters={actual}",
            f"editing_aim={aim}",
            f"planned_net_cut={cut}",
        ]
        if self.maximum is not None:
            fields += [f"hard_maximum={self.maximum}",
                       f"minimum_net_cut={max(0, actual - self.maximum)}"]
        if cut:
            fields.append(
                f"本轮以当前稿为准，全章约精简{cut}个非空白字符（约{round(100 * cut / actual)}%），"
                f"力争写到{aim}字。把删量分摊到各场的重复动作、问答和解释，"
                "不能只改几个词。保留因果、必要证据和结尾，禁止从末尾截断。"
            )
        else:
            fields.append("本轮保持当前篇幅。")
        fields += [
            "修正人物逻辑、补证或补过渡新写多少字，就在同一场另省多少字。"
            "只输出修订后的完整正文，不输出删改说明、字数或分段标记。",
            "REVISION_LENGTH_BUDGET_END",
        ]
        return "\n".join(fields) + "\n"


def scene_targets(
    target: int, count: int, contracts: Sequence[dict[str, Any]] = (),
) -> tuple[int, ...]:
    """Use a complete allocation or divide once, conserving the chapter total."""
    if len(contracts) == count and count:
        scenes = [item.get("scene_contract") for item in contracts]
        amounts = tuple(s.get("target_word_count") for s in scenes if isinstance(s, dict))
        if (len(amounts) == count and all(type(n) is int and n >= 0 for n in amounts)
                and sum(amounts) == target):
            return amounts
    base, extra = divmod(target, count)
    return tuple(base + int(index < extra) for index in range(count))


@dataclass(frozen=True)
class SceneBudget:
    """Reallocate only the unwritten portion, leaving the accepted plan intact."""

    planned: int
    written: int
    target: int
    aim: int
    preferred: int
    later: int
    hard_remaining: int | None

    @classmethod
    def for_prefix(
        cls, length: ChapterLength, targets: Sequence[int], index: int, written: int,
    ) -> SceneBudget:
        if not 1 <= index <= len(targets) or written < 0:
            raise ValueError("Invalid scene position or prefix length.")
        planned = targets[index - 1]
        later = sum(targets[index:])
        if length.maximum is None:
            return cls(planned, written, planned, planned, planned, later, None)

        # The original weights describe relative dramatic importance. Rounding
        # residue goes to later scenes. A replay derives the same numbers from
        # its committed prefix, without charging rejected or overlapping prose.
        remaining = max(0, length.maximum - written)
        weight = planned + later

        def share(total: int) -> int:
            available = min(remaining, max(0, total - written))
            if weight:
                return (available * planned + weight // 2) // weight
            return available // (len(targets) - index + 1)

        target = share(length.target)
        preferred = share(length.preferred_maximum)
        chapter_aim = length.writing_aim or (
            length.target + length.preferred_maximum
        ) // 2
        aim = min(preferred, max(target, share(chapter_aim)))
        return cls(planned, written, target, aim, preferred,
                   max(0, length.target - written - target), remaining)

    def guidance(self) -> str:
        if self.hard_remaining is None:
            return ""
        if self.target == 0:
            advice = "本场无须补字。仍须完整呈现关键行动、因果和收束，尽量凝练，禁止跳场或截尾。"
        else:
            advice = (
                f"按前文实际长度，本场约写{self.aim}个非空白字符，建议区间{self.target}至{self.preferred}字。"
                "场景规划中的字数仅用于分配比重。"
                + ("给后续场景保留篇幅。" if self.later else "最后一场完成收束就停笔。")
                + "靠本场必需的行动、反应和选择写足，不靠复述或收束后补写。"
            )
        return (
            f"scene_original_plan={self.planned}\n"
            f"chapter_written={self.written}\n"
            f"scene_writing_aim={self.aim}\n"
            f"scene_preferred_maximum={self.preferred}\n"
            f"chapter_remaining_before_hard_maximum={self.hard_remaining}\n"
            + advice + "\n"
        )
