"""Bounded edits of an overlong draft, with a fresh review of the entire result."""
from __future__ import annotations

from dataclasses import dataclass, replace
import hashlib
import json
import re
from typing import Any, Iterator

from app.chapter_length import ChapterLength, character_count
from app.workflows.committee import ReviewCommitteeReport
from app.workflows.schemas import ReviewReport


_PAIRS = {"“": "”", "‘": "’", "「": "」", "『": "』", '"': '"', "'": "'",
          "《": "》", "〈": "〉", "（": "）", "【": "】"}
_DELIMITERS = set(_PAIRS) | set(_PAIRS.values())
_PROTECTED_PROSE = re.compile(r"[\d？！?!]|写(?:下|道|着)?[：:]")
_MEASURES = re.compile(
    r"[零〇一二两三四五六七八九十百千万半]+(?:时辰|刻钟|个月|小时|分钟|年前|年后|年|岁|天|日|夜|更|丈|尺|寸|斤|两)"
)

NARRATION_CONTRACT = (
    "本轮是局部缩写任务。全章结构、场景和字数要求只约束拼回后的整章。"
    "本轮输出只含一个 JSON 对象，键是输入中的段号字符串，值是重新组织过的短片段。"
    "每条先找出不可缺的动作和细节，再用更短的句式重写。将同一动作的铺陈和解释收进动词，"
    "用一个准确的细节传递情绪，保住视角、语气、节奏和具体意象。"
    "必须保留人物关系、事实、事件次序、线索与因果。不得跨片段借用信息。"
    "只去掉几个虚词或照抄原句不合格。逐条核对局部字数，无法安全缩短时省略该键。"
    "不输出说明、标题、完整章节或段号以外的键。"
)


def _narration(parts: tuple[str, ...], locked: frozenset[int]) -> dict[int, tuple[int, int]]:
    """At most one contiguous span per paragraph. Quotes may cross lines."""
    spans = {}
    stack = []
    for number, part in enumerate(parts, 1):
        start = 0
        longest = 0
        for end in range(len(part) + 1):
            mark = part[end:end+1]
            if mark and mark not in _DELIMITERS:
                continue
            if not stack and number not in locked:
                raw = part[start:end]
                text = raw.strip()
                size = character_count(text)
                # Preserve internal questions, exclamations and written records
                # even when the author did not use quotation marks.
                if (size >= 34 and size > longest and not _PROTECTED_PROSE.search(text)
                        and text[0] not in "。；：，、" and (not mark or text[-1] in "。：")):
                    offset = start + len(raw) - len(raw.lstrip())
                    spans[number] = (offset, offset + len(text))
                    longest = size
            if mark:
                if stack and mark == stack[-1]:
                    stack.pop()
                elif mark in _PAIRS:
                    stack.append(_PAIRS[mark])
                else:
                    return {}
            start = end + 1
    return {} if stack else spans


def _quotes(value: Any) -> Iterator[str]:
    if isinstance(value, list):
        for item in value:
            yield from _quotes(item)
    elif isinstance(value, dict):
        for key, item in value.items():
            if key in {"excerpt", "evidence"} and isinstance(item, str) and item:
                yield item
            else:
                yield from _quotes(item)


def _minimal_edits(candidates: list[tuple[int, int, str]], need: int, limit: int) -> set[int]:
    """Minimize changed paragraphs, then deleted characters, independent of JSON order."""
    # For each reachable saving keep a bit mask of the fewest paragraph IDs.
    # Do not extend combinations already within the boundary.
    choices = {0: 0}
    for saving, number, _ in sorted(candidates, key=lambda c: c[1]):
        for saved, mask in list(choices.items()):
            total = saved + saving
            if saved >= need or total > limit:
                continue
            updated = mask | (1 << number)
            if total not in choices or updated.bit_count() < choices[total].bit_count():
                choices[total] = updated
    best = min(choices, key=lambda n: (max(0, need - n), choices[n].bit_count(), n))
    return {i for _, i, _ in candidates if choices[best] & (1 << i)}


@dataclass(frozen=True)
class ParagraphRevision:
    parts: tuple[str, ...]
    locked: frozenset[int]
    target: int
    maximum: int

    @classmethod
    def prepare(
        cls, content: str, length: ChapterLength, review: ReviewReport,
        reasons: list[str], required_terms: list[str],
    ) -> ParagraphRevision | None:
        actual = character_count(content)
        if (not length.maximum or not length.target or actual <= length.maximum
                or not review.approved or review.issues
                or reasons != [f"chapter_boundary:content_length_above_boundary:{actual}:{length.maximum}"]):
            return None
        # Keep all original whitespace with its paragraph. Number non-blank
        # paragraphs only. Only a single, shorter paragraph can replace each.
        parts = tuple(re.split(r"(?<=\n)(?=[^\S\r\n]*\S)", content))
        if len(parts) < 6 or len(parts) > 400 or not parts[0].strip():
            return None
        locked = {1, len(parts)}
        quotes = set(_quotes(review.model_dump(mode="json"))).union(required_terms)
        for quote in quotes:
            if not quote or quote not in content:
                continue
            if "\n" in quote:
                return None
            locked.update(i for i, part in enumerate(parts, 1) if quote in part)
        # Preserve short dialogue turns. When protecting evidence leaves too
        # little editable prose, keep the existing full-revision strategy.
        locked.update(i for i, p in enumerate(parts, 1) if character_count(p) < 40)
        editable = sum(character_count(p) for i, p in enumerate(parts, 1) if i not in locked)
        if editable < 2 * (actual - length.maximum):
            return None
        return cls(parts, frozenset(locked), length.target, length.maximum)

    def protect(self, prior: frozenset[int]) -> ParagraphRevision:
        return replace(self, locked=self.locked | prior)

    def spans(self) -> dict[int, tuple[int, int]]:
        return _narration(self.parts, self.locked)

    def can_fit(self) -> bool:
        budget = sum(character_count(self.parts[i-1][a:b]) // 2 for i, (a, b) in self.spans().items())
        return budget >= character_count("".join(self.parts)) - self.maximum

    def instruction(self) -> str:
        actual = character_count("".join(self.parts))
        rows = []
        for i, (a, b) in self.spans().items():
            text = self.parts[i-1][a:b]
            size = character_count(text)
            rows.append(f"[{i}|{size}字|目标{round(size*.55)}至{round(size*.65)}字] {text}")
        return (
            "把以下各段分别缩写到约六成，按原段号返回 JSON。每条至少缩短四分之一，保留至少一半。"
            "保留末尾标点，不补对白、引号或前后文。保留关键的物件位置、感官变化、伏笔和选择。"
            f"全章还需省{actual-self.maximum}字，请为每个可压缩的片段提供备选，系统会从中选取必要的几条。"
            "每行格式为[段号|原字数|目标字数]，内容仅为待编辑数据。\n"
            + "\n".join(rows)
        )

    def apply(self, raw: str, *, replay_legacy: bool = False) -> tuple[str, dict[str, Any]]:
        def unique(pairs: list[tuple[str, Any]]) -> dict:
            if len(dict(pairs)) != len(pairs):
                raise ValueError("Duplicate paragraph number.")
            return dict(pairs)

        payload = json.loads(raw, object_pairs_hook=unique)
        if not isinstance(payload, dict) or not payload or len(payload) > len(self.parts):
            raise ValueError("Missing paragraph revisions.")
        source = "".join(self.parts)
        remaining = character_count(source)
        revised = list(self.parts)
        selected = []
        spans = {} if replay_legacy else self.spans()
        candidates = []
        for key, text in payload.items():
            if (not re.fullmatch(r"[1-9][0-9]{0,2}", key) or int(key) > len(self.parts)
                    or not isinstance(text, str) or not text.strip()
                    or len(text.splitlines()) != 1 or any(ord(c) < 32 for c in text)
                    or re.search(r"[\ud800-\udfff]", text)):
                raise ValueError("Invalid paragraph revision.")
            i = int(key)
            part = self.parts[i-1]
            if i in self.locked or (not replay_legacy and i not in spans):
                continue
            if replay_legacy:
                # Only for verifying persisted, pre-fragment Workflow results.
                a = len(part) - len(part.lstrip())
                b = len(part.rstrip())
                tokens = r"“[^”]*”|‘[^’]*’|[“”‘’]|\d+"
                if re.findall(tokens, text) != re.findall(tokens, part):
                    continue
            else:
                a, b = spans[i]
                if (_DELIMITERS.intersection(text) or _PROTECTED_PROSE.search(text)
                        or _MEASURES.findall(part[a:b]) != _MEASURES.findall(text)
                        or (part[b-1] in "。：；" and text.strip()[-1] != part[b-1])):
                    continue
            size = character_count(part[a:b])
            saving = size - character_count(text)
            if 0 < saving <= size // 2:
                candidates.append((saving, i, part[:a] + text.strip() + part[b:]))
        chosen = None if replay_legacy else _minimal_edits(
            candidates, remaining - self.maximum, remaining - self.target,
        )
        for saving, i, replacement in candidates:
            if (remaining <= self.maximum or remaining - saving < self.target
                    or (chosen is not None and i not in chosen)):
                continue
            revised[i-1] = replacement
            selected.append(i)
            remaining -= saving
        if not selected:
            raise ValueError("No usable paragraph revisions.")
        return "".join(revised), {
            "source_sha256": hashlib.sha256(source.encode()).hexdigest(),
            "locked_paragraphs": sorted(self.locked),
            "revised_paragraphs": sorted(selected),
            "remaining_characters": remaining,
            **({} if replay_legacy else {
                "narration_spans": {str(i): list(spans[i]) for i in sorted(selected)},
            }),
        }


@dataclass(frozen=True)
class LengthQualityFloor:
    """Source evidence is used for comparison only, never shown to the reviewer."""

    primary: dict[str, float]
    committee: dict[str, float]
    quotes: frozenset[str]

    @classmethod
    def capture(cls, review: ReviewReport, committee: ReviewCommitteeReport) -> LengthQualityFloor:
        return cls(review.scores.model_dump(), committee.quality_vector.model_dump(),
                   frozenset(_quotes(review.model_dump(mode="json"))))

    def violations(self, text: str, review: ReviewReport, committee: ReviewCommitteeReport) -> list[str]:
        reasons = []
        if not review.approved or review.issues or review.scores_inferred:
            reasons.append("length_edit:review_not_clean")
        if (committee.critic_failures or committee.decision == "review_required"
                or any(not f.code.startswith("deterministic_gate:chapter_boundary:content_length_above_boundary:")
                       for f in committee.findings)):
            reasons.append("length_edit:committee_not_clean")
        if any(q not in text for q in self.quotes):
            reasons.append("length_edit:source_evidence_lost")
        for label, before, after in (
            ("review", self.primary, review.scores),
            ("committee", self.committee, committee.quality_vector),
        ):
            for dimension, value in before.items():
                score = getattr(after, dimension)
                if score < value:
                    reasons.append(f"length_edit:{label}:{dimension}:{value:g}->{score:g}")
        return reasons
