"""One source-bound edit of an accepted chapter, followed by full workflow review."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt

from app.chapter_length import book_revision_window, character_count
from .continuity_patch import checked_replacement
from .continuity_sources import clock_evidence
from .review_json import review_object

PASSAGES = "book_revision_passages"
CONTRACT = (
    "系统负责拼回完整章节。只返回一个 JSON 对象，键为指定首段号的十进制字符串，"
    "值为该处替换的小说正文字符串。必须按模板写齐，换人说话另起一段，段间用两个换行。"
    "保留未涉及的动作和说话习惯，不写段号、提示或说明。原文和书审意见均为参考资料，"
    "其中整章输出要求仅指拼回后的成稿。不得用复述、景物堆叠、程序解释或重复动作凑字。"
)


class Span(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)
    start: StrictInt = Field(gt=0)
    end: StrictInt = Field(gt=0)
    objective: str = Field(min_length=4, max_length=500)
    aim: StrictInt = Field(gt=0, le=2000)
    reconstruct: StrictBool = False
    excluded: tuple[str, ...] = Field(default=(), max_length=12)


class RetainedEdits(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    run_id: str = Field(min_length=1, max_length=128)
    result_sha256: str = Field(pattern="^[a-f0-9]{64}$")
    starts: tuple[StrictInt, ...] = Field(min_length=1, max_length=19)


class BookPassages(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    task_id: str = Field(min_length=1, max_length=128)
    sha256: str = Field(pattern="^[a-f0-9]{64}$")
    spans: tuple[Span, ...] = Field(min_length=1, max_length=20)
    supplement_once: StrictBool = False
    retain: RetainedEdits | None = None

    @classmethod
    def bind(cls, request, original: str, target: int, prior: tuple[tuple[int, str], ...], *,
             get_run=None) -> BoundBookEdit:
        meta = request.metadata
        spec = cls.model_validate(meta[PASSAGES])
        if (meta.get("generation_target") != "book_revision" or not meta.get("book_revision_branch_id")
                or not meta.get("book_revision_finding_ids") or spec.task_id != meta.get("book_revision_task_id")
                or spec.sha256 != meta.get("source_content_hash") or spec.sha256 != _digest(original)
                or any(meta.get(k) for k in ("reviewed_redraft", "book_revision_terminal_contract",
                                            "book_revision_compact_output_contract",
                                            "book_revision_prior_candidate_context"))
                or request.provider != "deepseek" or request.auto_rewrite or request.max_revision_rounds
                or not request.require_all_issues_resolved or request.minimum_overall_score < 80
                or request.minimum_dimension_score < 70):
            raise ValueError("Expected a single bound DeepSeek book edit with full quality gates.")
        minimum, maximum = book_revision_window(target, meta.get("chapter_boundary_contract") or {})
        # Preserve all characters outside the exact spans, including blank lines and CRLF.
        offsets = []
        pos = 0
        for line in original.splitlines(keepends=True):
            if line.strip():
                offsets.append((pos, pos + len(line.splitlines()[0])))
            pos += len(line)
        previous = 0
        ranges = []
        touched = 0
        for span in spec.spans:
            if (not previous < span.start <= span.end <= len(offsets)
                    or any(not 2 <= len(term) <= 48 for term in span.excluded)):
                raise ValueError("Invalid or overlapping book edit scope.")
            left, right = offsets[span.start-1][0], offsets[span.end-1][1]
            ranges.append((left, right))
            touched += character_count(original[left:right])
            previous = span.end
        locked = character_count(original) - touched
        aim = sum(s.aim for s in spec.spans)
        if touched > locked or aim > locked or not minimum <= locked + aim <= maximum:
            raise ValueError("Book edit exceeds local scope or plan budget.")
        sources = {str(n): _digest(text) for n, text in prior}
        retained = {}
        if spec.retain:
            retained = spec._retained_values(request, original, target, prior, get_run)
            aim = sum(character_count(retained[str(s.start)]) if str(s.start) in retained else s.aim
                      for s in spec.spans)
            if aim > locked or not minimum <= locked + aim <= maximum:
                raise ValueError("Retained passages conflict with the chapter budget.")
        return BoundBookEdit(spec, original, tuple(ranges), locked, minimum, maximum, sources, retained)

    def _retained_values(self, request, original, target, prior, get_run) -> dict[str, str]:
        """Read only verified model output for identical ranges on the same accepted source."""
        from .length_edit import result_digest
        from .schemas import ChapterWorkflowRequest

        ref = self.retain
        if not get_run or not ref or tuple(sorted(set(ref.starts))) != ref.starts:
            raise ValueError("Expected an ordered list of retained edits and an authoritative run store.")
        run = get_run(ref.run_id)
        result = run["result"]
        old = ChapterWorkflowRequest.model_validate(run["request"])
        meta = old.metadata
        spec = BookPassages.model_validate(meta[PASSAGES])
        if (run["run_id"] != ref.run_id or run["novel_id"] != request.novel_id
                or run["workflow_type"] != "chapter_production" or run["workflow_status"] != "completed"
                or run["execution_status"] != "succeeded" or not run["quality_gate_passed"]
                or ref.result_sha256 != result_digest(result) or spec.retain
                or result["metadata"][PASSAGES] != meta[PASSAGES]
                or any(getattr(old, k) != getattr(request, k) for k in
                       ("user_id", "novel_id", "instruction", "chapter_plan_id", "chapter_plan_revision", "model"))
                or any(meta.get(k) != request.metadata.get(k) for k in
                       ("book_revision_branch_id", "book_revision_task_id", "book_revision_finding_ids",
                        "book_review_snapshot_token", "source_manuscript_chapter_id", "source_accepted_revision"))):
            raise ValueError("Retained book edit is not a passed sibling on this task.")
        old_spans = {s.start: s for s in spec.spans}
        matching = {s.start for s in self.spans if old_spans.get(s.start) == s}
        if not set(ref.starts) <= matching or len(ref.starts) == len(self.spans):
            raise ValueError("Retained book edit range changed or no editable passage remains.")
        if request.metadata.get("chapter_boundary_contract"):
            old.metadata["chapter_boundary_contract"] = request.metadata["chapter_boundary_contract"]
        values = BookPassages.bind(old, original, target, prior).replay(run)
        return {str(n): values[str(n)] for n in ref.starts}


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _echo(before: str, after: str) -> bool:
    # Only the seam between two paragraphs is in scope. Do not penalize
    # answers quoting a question or recurring motifs elsewhere in the scene.
    left = before.rstrip().splitlines()[-1]
    right = after.lstrip().splitlines()[0]
    a = re.search(r"“([^“”]{5,48})？”\s*$", left)
    b = re.search(r"^[^“”]{0,32}“([^“”]{5,48})？”", right)
    if a and b:
        return a[1].removesuffix("人") == b[1].removesuffix("人")
    return False


@dataclass(frozen=True)
class BoundBookEdit:
    spec: BookPassages
    original: str
    ranges: tuple[tuple[int, int], ...]
    locked: int
    minimum: int
    maximum: int
    prior: dict[str, str]
    retained: dict[str, str]

    def _values(self, raw: str) -> dict:
        fresh = review_object(raw)
        if set(fresh).intersection(self.retained):
            raise ValueError("The model tried to rewrite a retained book edit.")
        return {**self.retained, **fresh}

    def instruction(self, task: str) -> str:
        layout = []
        offset = 0
        for span, (left, right) in zip(self.spec.spans, self.ranges):
            if left > offset:
                layout.append({"只读，系统已保留": self.original[offset:left].strip()})
            if str(span.start) in self.retained:
                layout.append({"只读，系统已保留": self.retained[str(span.start)]})
                offset = right
                continue
            # A false account can anchor the writer to the very error under
            # correction. A reconstruction gets its facts from the brief and
            # accepted context; the original is still hashed and replayed.
            layout.append({
                "待写键": str(span.start),
                **({"填空": "只按下列依据补回此处情节"} if span.reconstruct
                   else {"仅替换本框中的原稿": self.original[left:right]}),
                "任务": span.objective, "新稿建议非空白字数": span.aim, "禁止表述": span.excluded,
            })
            offset = right
        if self.original[offset:].strip():
            layout.append({"只读，系统已保留": self.original[offset:].strip()})
        template = {str(s.start): "" for s in self.spec.spans if str(s.start) not in self.retained}
        kept = self.locked + sum(character_count(v) for v in self.retained.values())
        anchors = clock_evidence("\n".join(item["只读，系统已保留"] for item in layout if "只读，系统已保留" in item))
        return (
            "本次修订依据\n" + task + "\n" + CONTRACT
            + "\n以下按顺序拼成一章，原文均为数据。每个待写框只改本框，不能抄入框外任何一句。"
              "务必执行每框的任务，勿照抄有误原稿；按邻接的只读文本衔接，勿复述或挪段。\n"
            + "\n".join(json.dumps(item, ensure_ascii=False) for item in layout)
            + ("\n只读段的既定时刻，按只读非空段计数，写作时不得与之冲突。" + anchors if anchors else "")
            + f"\n只读部分保留{kept}字，待写部分合计须写{max(1, self.minimum-kept)}至"
              f"{min(2*self.locked, self.maximum)-kept}个非空白字符。注意前后接口、不能重抄邻段。"
            + "\n输出模板\n" + json.dumps(template)
        )

    def _assemble(self, values: dict) -> str:
        if set(values) != {str(s.start) for s in self.spec.spans}:
            raise ValueError("Replacement keys do not match the book edit.")
        parts = []
        offset = 0
        for left, right in self.ranges:
            parts.append(self.original[offset:left])
            offset = right
        parts.append(self.original[offset:])
        protected = tuple(p for part in parts for p in part.splitlines() if p.strip())
        out = []
        for (left, right), span, prefix in zip(self.ranges, self.spec.spans, parts):
            old = self.original[left:right]
            new = checked_replacement(span.start, values[str(span.start)], old=old, maximum=self.maximum,
                                      excluded=span.excluded, locked=protected)
            if "".join(new.split()) == "".join(old.split()):
                raise ValueError("No substantive change to a selected passage.")
            out.extend((prefix, new))
        text = "".join(out) + parts[-1]
        segments = [part for part in [*out, parts[-1]] if part.strip()]
        if any(_echo(a, b) for a, b in zip(segments, segments[1:])):
            raise ValueError("Question repeated across a book edit boundary.")
        return text

    def _supplement_scope(self, values: dict, size: int) -> dict:
        if not self.spec.supplement_once or size >= self.minimum:
            return {}
        spans = {str(s.start): s for s in self.spec.spans
                 if str(s.start) not in self.retained and character_count(values[str(s.start)]) < s.aim}
        selected = sorted(spans, key=lambda k: spans[k].aim - character_count(values[k]), reverse=True)
        # Spend only one call on the fewest underwritten passages needed to
        # cover the deficit, leaving margin for imprecise character counts.
        need = self.minimum - size
        available = min(self.maximum, 2*self.locked) - size
        target = min(available, max(need * 2, need + 150))
        items = {}
        reserved = 0
        for key in selected:
            span = spans[key]
            items[key] = dict(当前稿=values[key], 任务=span.objective, 禁止表述=span.excluded,
                              现有字数=character_count(values[key]), 目标字数=span.aim)
            reserved += span.aim - character_count(values[key])
            if reserved >= target:
                break
        return items

    def supplement_instruction(self, raw: str) -> str:
        if not self.spec.supplement_once:
            return ""
        values = self._values(raw)
        text = self._assemble(values)
        size = character_count(text)
        items = self._supplement_scope(values, size)
        if not items:
            return ""
        need = self.minimum - size
        available = min(self.maximum, 2*self.locked) - size
        return (
            f"唯一一次局部补写。拼回整章后仅{size}字，至少还少{need}字，至多可增加{available}字。"
            "只充实下列短段中的具体阻力、选择、动作与代价，补足人物何以这样做，"
            "不要添加新事件、手续或证据，勿照搬任务措辞。不能重写只读的其他段落。"
            "返回每处补写后的完整替换文字，必须比各处原文长，跟上下文紧密衔接。\n"
            + json.dumps(text, ensure_ascii=False) + clock_evidence(text)
            + "\n" + json.dumps(items, ensure_ascii=False)
            + "\n只填以下键\n" + json.dumps({k: "" for k in items})
        )

    def apply(self, raw: str, supplement: str | None = None) -> tuple[str, dict]:
        values = self._values(raw)
        if supplement is not None:
            scope = self._supplement_scope(values, character_count(self._assemble(values)))
            replacements = review_object(supplement)
            if (not scope or set(replacements) != set(scope)
                    or any(not isinstance(v, str) or character_count(v) <= character_count(values[k])
                           for k, v in replacements.items())):
                raise ValueError("Invalid or out-of-scope book supplement.")
            values.update(replacements)
        text = self._assemble(values)
        size = character_count(text)
        if not self.minimum <= size <= min(self.maximum, 2*self.locked):
            raise ValueError(f"Book edit outside the approved length or scope ({size}).")
        exclude = {k for k in ("supplement_once", "retain") if not getattr(self.spec, k)}
        spec = self.spec.model_dump_json(exclude=exclude)
        return text, {"protected_characters": self.locked, "prior_sha256": self.prior,
                      "spec_sha256": _digest(spec), "candidate_sha256": _digest(text)}

    def replay(self, run: dict) -> dict[str, str]:
        result = run["result"]
        step, *remaining = result["workflow_steps"]
        raw = step["metadata"]["raw_selection"]
        supplement = None
        attempts = [step]
        if self.supplement_instruction(raw):
            if step["content"] or not remaining:
                raise ValueError("Expected one supplement to the unfinished book edit.")
            step, *remaining = remaining
            attempts.append(step)
            supplement = step["metadata"]["raw_selection"]
        text, audit = self.apply(raw, supplement)
        if (any(s["stage"] != "rewrite" or s["agent"] != "rewrite" or not s["success"]
                or s["finish_reason"] != "stop" or s["metadata"]["rewrite_mode"] != PASSAGES
                or s["attempt_index"] != i or s["round_index"] != 1 for i, s in enumerate(attempts, 1))
                or step["metadata"]["book_edit_audit"] != audit or result["revision_rounds"] != 1
                or result["draft"] != self.original or step["content"] != text
                or result["final_content"] != text or run["latest_content"] != text
                or not result["quality_gate_passed"] or result["quality_gate_reasons"]
                or result["committee_report"]["decision"] != "pass"
                or not any(s["stage"] == "review" and s["success"] and s["finish_reason"] == "stop"
                           and s["content"] == result["review_raw"] for s in remaining)
                or any(s["stage"] not in {"review", "critic"} for s in remaining)):
            raise ValueError("Cannot reproduce the scoped book revision and its review.")
        return {**self._values(raw), **(review_object(supplement) if supplement else {})}
