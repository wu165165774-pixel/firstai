"""Restricted dialogue edits with a separately documented continuity conflict."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import re

from pydantic import BaseModel, ConfigDict, Field, StrictInt

from app.chapter_length import character_count
from .paragraph_revision import ParagraphRevision


DIALOGUE = "resolve_dialogue_continuity"
DIALOGUE_CONTRACT = (
    "本轮仅编辑明确标出的对话组，完整章节由系统拼回。"
    "输出一个 JSON 对象，键是各组首段的十进制段号字符串，值是该组完整替换正文字符串。"
    "组内换人说话用空行分段。保留中文引号、叙述视角和各人语气。"
    "上下文只读。不得在正文中输出标题、段号、说明、删改标记或引用只读段落充数。"
)


class DialoguePassage(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)
    start: StrictInt = Field(ge=2)
    end: StrictInt = Field(ge=2)
    required: tuple[str, ...] = Field(min_length=1, max_length=12)
    objective: str = Field(min_length=6, max_length=320)


@dataclass(frozen=True)
class DialogueRevision:
    parts: tuple[str, ...]
    target: int
    maximum: int
    passages: tuple[DialoguePassage, ...]
    superseded: str
    retained: str
    direction: str

    @classmethod
    def prepare(cls, source: ParagraphRevision, decision: dict, protected: set[str]) -> DialogueRevision:
        parts = source.parts
        passages = tuple(DialoguePassage.model_validate(p) for p in decision["passages"])
        early, late = decision["superseded_action"], decision["retained_action"]
        text = "".join(parts)
        if not re.search(r"问答|对话|对白|交锋|对谈|对答|对峙|dialogue|dialog", decision["review_excerpt"], re.I):
            raise ValueError("A dialogue diagnosis from the original review is required.")
        if (not 1 <= len(passages) <= 4 or text.count(early) != 1 or text.count(late) != 1
                or text.index(early) + len(early) > text.index(late)
                or any(decision["object_term"] not in q for q in (early, late))):
            raise ValueError("Dialogue continuity anchors are missing, reversed or ambiguous.")
        protected = protected | {late} | set(decision["excerpts"])
        if any(not q.strip() or q not in text or "\n" in q for q in protected):
            raise ValueError("Missing or ambiguous protected dialogue evidence.")
        last = 0
        editable = []
        for group in passages:
            if (group.start <= last or not 0 <= group.end - group.start < 6
                    or group.end >= len(parts)):
                raise ValueError("Invalid or overlapping dialogue scope.")
            indices = range(group.start, group.end + 1)
            original = "".join(parts[group.start-1:group.end])
            if (source.locked.intersection(indices) or any(q in original for q in protected)
                    or not re.search("“[^”]+”", original)
                    or any(not term.strip() or term not in original for term in group.required)):
                raise ValueError("Dialogue scope crosses a lock or lacks its required evidence.")
            editable.append(original)
            last = group.end
        if not any(early in group for group in editable) or 4 * sum(map(character_count, editable)) > character_count(text):
            raise ValueError("Dialogue revision must be local and address the cited action.")
        return cls(parts, source.target, source.maximum, passages, early, late, decision["editorial_direction"])

    def can_fit(self) -> bool:
        available, editable = self.budget()
        return available * 2 >= editable > 0

    def budget(self) -> tuple[int, int]:
        editable = sum(character_count("".join(self.parts[g.start-1:g.end])) for g in self.passages)
        available = self.maximum - character_count("".join(self.parts)) + editable
        return available, editable

    def instruction(self) -> str:
        available, editable = self.budget()
        goal = max((editable + 1) // 2, int(available * .85))
        groups = []
        for g in self.passages:
            original = "".join(self.parts[g.start-1:g.end]).strip()
            groups.append({
                "key": str(g.start), "原段": [g.start, g.end], "任务": g.objective,
                "须逐字保留": g.required, "建议字数": round(goal * character_count(original) / editable),
            })
        first, last = self.passages[0].start, self.passages[-1].end
        context = {str(i): self.parts[i-1].strip()
                   for i in range(max(1, first-6), min(len(self.parts), last+5)+1)}
        return (
            DIALOGUE_CONTRACT + "\n" + self.direction
            + f"\n前一动作『{self.superseded}』必须改掉，后文『{self.retained}』保留。"
            + f"\n各组合计建议{goal}个非空白字符，至少{(editable+1)//2}个，最多{available}个。"
            "用字数控制节奏，不报字数。各组均须有中文引号包围的对白。"
            "保留必要的交锋、因果和具体细节，按要求保留词句，不要把沉默写成解释。"
            + "\n待改组\n" + json.dumps(groups, ensure_ascii=False)
            + "\n原稿，指定范围外只读\n" + json.dumps(context, ensure_ascii=False)
        )

    def apply(self, raw: str) -> tuple[str, dict]:
        def unique(pairs):
            if len(dict(pairs)) != len(pairs):
                raise ValueError("Duplicate dialogue group.")
            return dict(pairs)

        replacements = json.loads(raw, object_pairs_hook=unique)
        if not isinstance(replacements, dict) or set(replacements) != {str(g.start) for g in self.passages}:
            raise ValueError("Dialogue output must cover exactly the authorized groups.")
        parts = list(self.parts)
        for g in reversed(self.passages):
            new = replacements[str(g.start)]
            old = "".join(parts[g.start-1:g.end])
            if (not isinstance(new, str) or not new.strip() or new.strip() == old.strip()
                    or re.search(r"[\x00-\x09\x0b\x0c\x0e-\x1f\ud800-\udfff]", new)
                    or not re.fullmatch(r'(?:[^“”]|“[^“”]+”)+', new)
                    or "“" not in new or any(term not in new for term in g.required)
                    or self.retained in new or self.superseded in new
                    or re.findall(r"\d+", old) != re.findall(r"\d+", new)
                    or re.search(r"(?m)^\s*(?:\[?\d+\s*[:：\]]|#|```|第[零一二三四五六七八九十\d]+章)", new)):
                raise ValueError(f"Invalid dialogue replacement at paragraph {g.start}.")
            parts[g.start-1:g.end] = [old[:len(old)-len(old.lstrip())] + new.strip() + old[len(old.rstrip()):]]
        candidate = "".join(parts)
        actual = character_count(candidate)
        available, editable = self.budget()
        if (not self.target <= actual <= self.maximum or actual < self.maximum - available + (editable+1)//2
                or self.superseded in candidate or candidate.count(self.retained) != 1):
            raise ValueError("Dialogue revision failed the length or action contract.")
        return candidate, {
            "source_sha256": hashlib.sha256("".join(self.parts).encode()).hexdigest(),
            "dialogue_groups": [[g.start, g.end] for g in self.passages],
            "remaining_characters": actual,
        }
