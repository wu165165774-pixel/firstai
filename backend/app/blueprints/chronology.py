"""Conservative chronology checks for irreversible full-book events."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterable


@dataclass(frozen=True)
class DeferredDeadline:
    source: str
    term: str
    event: str
    chapter: int | None
    transfer_subjects: tuple[str, ...] = ()

    def violation(self, chapter: int, passages: Iterable[str]) -> str | None:
        if not self.chapter or chapter >= self.chapter:
            return None
        # Match a direct declaration only. A decision, a named future date
        # or a hypothetical consequence does not end the term.
        claim = re.compile(
            r"(?:^|[，,。；;！!？?\n])\s*" + re.escape(self.term)
            + r"(?:已经|已|正式|终于)?(?:届满|到期|期满)(?:时|后)?"
            r"(?!时|后|前|再|才|将|会|便会|须|应|可|方|的|还|尚|仍|怎么办)"
        )
        for text in passages:
            if self.transfer_subjects and self._early_transfer(text or ""):
                return (
                    f"作者要求《{self.source}》，《{self.event}》安排在第{self.chapter}章。"
                    f"第{chapter}章或更早已写成归典主。此处仅可决定放弃赎回，产权尚未转移。"
                    "将实际归属变化留到前置事件结束且典期届满后，核对卷末、下卷开头和主线节拍。"
                )
            for match in claim.finditer(text or ""):
                remainder = re.split(r"[，,。；;！!？?\n]", text[match.end():].lstrip("，, "), 1)[0]
                if re.search(r"将会|届时|恐怕|可能|必须|应当|打算|计划|预计|拟于|需要|才能"
                             r"|(?:将|会)(?:被|在|交|还|搬|离|走|失|归|由|收|放|转|换|回)", remainder):
                    continue
                return (
                    f"作者要求《{self.source}》，《{self.event}》安排在第{self.chapter}章。"
                    f"第{chapter}章或更早不能将{self.term}届满写作本段事件。"
                    "保留当下选择和代价，明确期限尚未到，只在前置事件结束后安排实际交接。"
                )
        return None

    def _early_transfer(self, text: str) -> bool:
        for sentence in re.split(r"[。；;！!\n]", text):
            if re.search(r"[？?]|如果|假如|倘|一旦|假设|等到|等典期|到时|届时|将来|担心|害怕|恐怕|"
                         r"以为|预[想计]|尚未|未到|才会|说到|约定|之后|届满后|到期后|提前", sentence):
                continue
            if re.search(r"(?:等|待|要等|直至)" + re.escape(self.event), sentence):
                continue
            for clause in re.split(r"[，,]", sentence):
                match = re.fullmatch(r"(.{1,12}?)(?:已经|已|正式)?归(?:了)?典主", clause.strip())
                if match and match[1] in self.transfer_subjects:
                    return True
        return False


def _transfer_subjects(text: str, source: str) -> tuple[str, ...]:
    """Use only asset names from the author's own linked ownership and expiry clauses."""
    if not source.startswith("典期") or "提前" in text or text.count("典期") != 1:
        return ()
    before, _, after = text.partition(source)
    owner = re.search(r"(?:^|[。；;，,])\s*([\u4e00-\u9fff]{1,10})原为[^。；;，,]{1,16}所有[，,]\s*$", before)
    outcome = re.match(
        r"[。；;，,]\s*[^。；;，,]{0,18}放弃赎回[，,]\s*([\u4e00-\u9fff]{1,10})归典主(?:[。；;，,]|$)", after,
    )
    if not owner or not outcome:
        return ()
    # Mere overlap (e.g. 东院 and 西院) does not establish a shared subject.
    if owner[1] != outcome[1]:
        stem = re.sub(r"^[小旧老]", "", owner[1])
        if not stem or outcome[1] != stem + "子":
            return ()
    return tuple(dict.fromkeys((owner[1], outcome[1])))


def _field(item: Any, key: str, default: Any = None) -> Any:
    return item.get(key, default) if isinstance(item, dict) else getattr(item, key, default)


def deferred_deadlines(brief: Any, plan: Any) -> list[DeferredDeadline]:
    """Bind explicit author deadlines only to unique, dated plot events."""
    sources = [_field(brief, "premise", ""), _field(brief, "ending_constraint", ""),
               *(_field(brief, "constraints") or []), *(_field(brief, "additional_requirements") or []),
               *(_field(brief, "style_guide") or {}).values()]
    rules = []
    for text in sources:
        if not isinstance(text, str):
            continue
        for clause in re.split(r"[，,。；;！!？?\n]", text):
            match = re.fullmatch(
                r"(租期|典期|合同期|试用期|任期|保管期|借期|借用期|有效期|担保期|期限)"
                r"(?:在|于)([\u4e00-\u9fff]{2,10}?)(?:结束|过|完结)?(?:之|以)?后(?:才)?(?:届满|到期|期满)",
                clause.strip(),
            )
            if not match:
                continue
            term, event = match.groups()
            occurrence = re.compile(
                r"(?:^|[，,。；;！!？?\n])\s*(?:真实的?|真正的)?" + re.escape(event)
                + r"(?:如期|正式|终于)?(?:来临|到来|开始|召开|举行|开幕|结束|落幕)"
                r"(?=$|[，,。；;！!？?\n])"
            )
            anchors = [
                _field(beat, "target_chapter") for beat in _field(plan, "main_plot") or []
                if occurrence.search(_field(beat, "summary", "")) or occurrence.search(_field(beat, "title", ""))
            ]
            rule = DeferredDeadline(match[0], term, event, anchors[0] if len(anchors) == 1 else None,
                                    _transfer_subjects(text, match[0]))
            if rule not in rules:
                rules.append(rule)
    return rules


def deadline_violations(brief: Any, plan: Any, candidate: Any, end: int) -> list[str]:
    """Check the same fields in fresh candidates and the recorded review payload."""
    errors = []
    for rule in deferred_deadlines(brief, plan):
        passages = [
            _field(candidate, "opening_state"), _field(candidate, "summary"),
            *(_field(beat, "summary") for beat in _field(candidate, "scene_beats") or []),
            *(_field(turn, "description") for turn in _field(candidate, "turning_points") or []),
            _field(candidate, "closing_state"),
        ]
        if error := rule.violation(end, passages):
            errors.append(error)
    return errors


def timeline_day_violations(bible: Any, plan: Any) -> list[str]:
    """Reject an identical, unique action moved from a named day to before/after it."""
    def actions(items, key):
        result = {}
        for index, item in enumerate(items):
            parts = re.split(r"[，,]", (_field(item, key) or "").strip(), maxsplit=1)
            if len(parts) != 2:
                continue
            action = parts[1].strip().rstrip("。.")
            if len(action) >= 12:
                result.setdefault(action, []).append((index, parts[0].strip()))
        return result

    timeline = actions(_field(bible, "timeline") or [], "event")
    plot = actions(_field(plan, "main_plot") or [], "summary")
    errors = []
    for action, entries in plot.items():
        if len(entries) != 1 or len(timeline.get(action, [])) != 1:
            continue
        index, timing = entries[0]
        source, original = timeline[action][0]
        day = re.fullmatch(
            r"([\u4e00-\u9fff]{2,16}日)(?:(?:之|以)?[前后](?:一天|一日)?|的?次日|前夕)", timing,
        )
        if (not day or re.search(r"[零一二三四五六七八九十]+日$", day[1])
                or not re.search(re.escape(day[1]) + r"(?:当天|当日|那天)?$", original)):
            continue
        errors.append(
            f"main_plot[{index}] 把同一动作排在《{timing}》，故事圣经 timeline[{source}] 为《{original}》。"
            f"保留原定日期和动作《{action[:100]}》，不要挪到前后另一天。可在同日分章，交代时段和行程。"
        )
    return errors


def midpoint_violations(
    brief: Any, plan: Any, *, fallback_chapter_word_count: int | None = None,
) -> list[str]:
    """A generated character turn needs one real chapter before director compilation."""
    from .compiler import FullBookBlueprintCompiler as Compiler

    total = _field(brief, "target_word_count")
    preferred = _field(brief, "chapter_target_word_count") or fallback_chapter_word_count
    arcs = _field(plan, "character_arcs") or []
    if not arcs:
        return []
    if not total or not preferred:
        return ["缺少核对人物转折章号所需的全书字数或章长。"]
    count = Compiler._chapter_count(total, preferred)
    problems = []
    for index, arc in enumerate(arcs):
        shift = _field(arc, "midpoint_shift") or ""
        try:
            chapter = Compiler._character_midpoint(shift, default=0, chapter_count=count)
        except ValueError:
            chapter = 0
        if not chapter:
            problems.append(
                f"character_arcs[{index}].midpoint_shift 需以第N章开头，N 为 1 至 {count} 的单一章号。"
                "按该人物实际转折选章，其他事件保留在 key_turning_points。"
            )
    return problems


def volume_event_violations(
    brief: Any, bible: Any, plan: Any, *, fallback_chapter_word_count: int | None = None,
) -> list[str]:
    """Check unique event coordinates in typed candidates and their saved JSON."""
    total = _field(brief, "target_word_count")
    preferred = _field(brief, "chapter_target_word_count") or fallback_chapter_word_count
    volumes = _field(plan, "volume_plans") or []
    beats = _field(plan, "main_plot") or []
    if not total or not preferred or len(volumes) < 2 or not beats:
        return []
    from .compiler import FullBookBlueprintCompiler as Compiler

    count = Compiler._chapter_count(total, preferred)
    if len(volumes) > count:
        return [f"共{count}章却安排了{len(volumes)}卷，每卷至少需要一章。"]
    ranges = Compiler._volume_ranges(count, [_field(v, "target_word_count") or 1 for v in volumes])

    # Exact titles and explicit participant + title are common forms
    # of major_events. Don't infer chapter coordinates from substrings.
    names = {}
    for person in _field(bible, "characters") or []:
        group = {_field(person, "canonical_name", ""), *(_field(person, "aliases") or [])} - {""}
        for name in group:
            names[name] = group
    by_event: dict[str, set[int]] = {}
    for index, beat in enumerate(beats):
        title = (_field(beat, "title") or "").strip()
        labels = {title}
        for person in _field(beat, "character_ids") or []:
            labels.update(alias + title for alias in names.get(person, ()))
        for label in labels:
            if title and len(label) >= 4:
                by_event.setdefault(label, set()).add(index)
    owners: dict[int, set[int]] = {}
    for index, volume in enumerate(volumes):
        for text in _field(volume, "major_events") or []:
            matches = by_event.get(text.strip(), set())
            if len(matches) == 1:
                owners.setdefault(next(iter(matches)), set()).add(index)

    problems = []
    for index, candidates in owners.items():
        beat = beats[index]
        chapter = _field(beat, "target_chapter")
        if len(candidates) != 1 or chapter is None:
            continue
        volume = next(iter(candidates))
        start, end = ranges[volume]
        if not start <= chapter <= end:
            problems.append(
                f"main_plot[{index}]《{_field(beat, 'title')}》指定第{chapter}章，"
                f"却列在第{volume + 1}卷 major_events，该卷按字数分配仅覆盖第{start}至{end}章。"
                "保留事件和因果，统一章号、分卷事件、高潮、卷首与卷尾状态。"
            )
    return problems


def plot_deadline_violations(
    brief: Any, plan: Any, *, fallback_chapter_word_count: int | None = None,
) -> list[str]:
    errors = []
    for rule in deferred_deadlines(brief, plan):
        for index, beat in enumerate(_field(plan, "main_plot") or []):
            number = _field(beat, "target_chapter")
            if number and (error := rule.violation(number, [_field(beat, "title"), _field(beat, "summary")])):
                errors.append(f"main_plot[{index}] {error}")
        total = _field(brief, "target_word_count")
        preferred = _field(brief, "chapter_target_word_count") or fallback_chapter_word_count
        volumes = _field(plan, "volume_plans") or []
        if not rule.chapter or not total or not preferred or len(volumes) < 2:
            continue
        from .compiler import FullBookBlueprintCompiler as Compiler

        count = Compiler._chapter_count(total, preferred)
        if len(volumes) > count:
            continue
        ranges = Compiler._volume_ranges(count, [_field(v, "target_word_count") or 1 for v in volumes])
        for index, (volume, (start, end)) in enumerate(zip(volumes, ranges, strict=True)):
            for key, number in (("start_state", start), ("end_state", end)):
                if error := rule.violation(number, [_field(volume, key)]):
                    errors.append(f"volume_plans[{index}].{key} {error}")
    return errors


_PUBLISHED_STATE = re.compile(
    r"(?:(?:此前|先前)?(?:已经|已)?把?)?"
    r"(?:(?:本人)?署名的?)?(?:个人)?(?:公开)?"
    r"(?:声明(?:复制件)?|复制件)"
    r"(?:此前|先前|已经|已)?(?:在[^。！？；\n]{1,16})?张贴(?:公开)?"
    r"|(?:(?:此前|先前)?(?:已经|已)?张贴(?:了)?"
    r"(?:(?:已|本人)?署名的?)?(?:个人)?(?:公开)?"
    r"(?:声明(?:复制件)?|复制件))"
    r"|(?:张贴后|公开后)[^。！？；\n]{0,16}(?:复制件|声明|材料)"
    r"|已公开(?:的)?(?:声明|复制件|材料|内容)"
    r"|已张贴(?:的)?(?:声明|复制件|材料)"
)
_PUBLICATION_ACTION = re.compile(
    r"(?:并置|再次|重新|又)张贴"
    r"|张贴(?:本人署名|署名)(?:的)?(?:公开声明|声明|复制件)"
    r"|张贴(?!件|物|位置|登记|记录|点)[^，。！？；\n]{0,16}?(?:公开声明|复制件|附注)"
)
_PUBLICATION_INTENT = re.compile(
    r"(?:决定|打算|准备|计划|拟|考虑)[^。！？；\n]{0,24}"
    r"(?:张贴|公开(?:四项|可证明|既有|相关|复制件|结论|内容))"
)
_FINAL_DISMISSAL_STATE = re.compile(
    r"(?:职务处置的最终结果|已被解除[^，。！？；\n]{0,8}职务|"
    r"已(?:正式)?解职|接受(?:了)?解除职务(?:的)?(?:决定|结果))"
)
_NEW_DISMISSAL_ACTION = re.compile(
    r"(?:送达|发出|作出|下达)[^。！？；\n]{0,18}"
    r"(?:解除|解职)[^。！？；\n]{0,8}职务"
    r"|解除[^。！？；\n]{0,8}职务的书面(?:决定|通知)"
)
_SUSPENSION_REGRESSION = re.compile(
    r"(?:被|予以)?暂停[^。！？；\n]{0,8}职务"
)


def _candidate_text(candidate: Any) -> str:
    values: list[str] = []
    for field in (
        "objective",
        "summary",
        "opening_state",
        "closing_state",
        "conflict",
        "reveal",
        "hook",
    ):
        value = str(getattr(candidate, field, "") or "").strip()
        if value:
            values.append(value)
    for beat in getattr(candidate, "scene_beats", ()) or ():
        for field in ("title", "purpose", "summary"):
            value = str(getattr(beat, field, "") or "").strip()
            if value:
                values.append(value)
    return "\n".join(values)


def _new_publication_action(text: str) -> bool:
    for match in _PUBLICATION_ACTION.finditer(text):
        sentence_start = max(
            text.rfind(mark, 0, match.start())
            for mark in ("。", "！", "？", "；", "，", ",", "\n")
        ) + 1
        sentence = text[sentence_start : match.start()]
        negation = re.search(r"(?:(?:不|未)(?:再|会|曾|得)?|没有)$", sentence)
        if negation and not re.search(
            r"(?:不得|不能|不可|不会|不是|并非|没有|未尝|何尝|不可能)$",
            sentence[: negation.start()],
        ):
            continue
        if match.group(0).startswith(("再次", "重新", "又")):
            return True
        if re.search(r"(?:已|已经|此前|先前)$", sentence):
            continue
        if re.search(r"张贴(?:本人署名|署名)?(?:的)?(?:个人)?(?:公开)?声明旁", match.group(0)):
            continue
        # A past chapter's already-posted copy may be the object of a later
        # verb such as "核对/对照". Do not mistake that noun phrase for a new
        # publication; a distinct positive action later in the sentence still
        # matches independently and is rejected.
        if re.search(
            r"(?:第\d+章|前章|此前|先前)[^。！？；\n]{0,24}(?:已|已经)(?:公开)?$",
            sentence,
        ) or re.search(
            r"(?:对照|核对|查看|阅读|确认)(?:第\d+章[^。！？；\n]{0,12})?(?:已|已经|此前|先前|的)?$",
            sentence,
        ):
            continue
        if (
            re.search(r"第\d+章[^。！？；\n]{0,16}$", sentence)
        ):
            continue
        if match.group(0).startswith("并置张贴"):
            return True
        if "并公开" in sentence:
            continue
        if re.search(r"(?:已|已经|此前|先前)(?:公开|张贴)", sentence):
            continue
        if re.search(r"(?:已|已经|此前|先前|承接)[^。！？；\n]{0,14}$", sentence):
            continue
        return True
    return False


def _publication_already_complete(text: str) -> bool:
    for sentence in re.split(r"[。！？；\n]+", text):
        if _PUBLICATION_INTENT.search(sentence):
            continue
        if _PUBLISHED_STATE.search(sentence):
            return True
    return False


def validate_irreversible_event_chronology(
    chapter_candidates: Iterable[Any],
) -> list[dict[str, str]]:
    """Reject a later first-time publication/dismissal after it is complete.

    This intentionally targets only high-confidence wording. Status references
    ("already posted", "after dismissal") remain valid; a new posting or a new
    dismissal notice after the terminal state is not.
    """

    candidates = sorted(
        chapter_candidates,
        key=lambda candidate: int(getattr(candidate, "chapter_number", 0)),
    )
    issues: list[dict[str, str]] = []
    publication_complete_chapter: int | None = None
    dismissal_complete_chapter: int | None = None

    for candidate in candidates:
        number = int(getattr(candidate, "chapter_number", 0))
        text = _candidate_text(candidate)
        if not text:
            continue
        if publication_complete_chapter is not None and number > publication_complete_chapter:
            if _new_publication_action(text):
                issues.append(
                    {
                        "code": "irreversible_publication_repeated",
                        "path": f"chapters.{number}",
                        "detail": (
                            f"Chapter {publication_complete_chapter} already "
                            "establishes that the statement/copy was posted; "
                            "this chapter plans or repeats a new posting. "
                            "Continue with its consequences or identify a "
                            "distinct, newly authorized document."
                        ),
                    }
                )
            elif _PUBLICATION_INTENT.search(text):
                issues.append(
                    {
                        "code": "irreversible_publication_state_reversal",
                        "path": f"chapters.{number}",
                        "detail": (
                            f"Chapter {publication_complete_chapter} already "
                            "establishes publication, but this chapter frames "
                            "publication as a future decision/plan."
                        ),
                    }
                )
        if dismissal_complete_chapter is not None and number > dismissal_complete_chapter:
            if _NEW_DISMISSAL_ACTION.search(text):
                issues.append(
                    {
                        "code": "irreversible_dismissal_repeated",
                        "path": f"chapters.{number}",
                        "detail": (
                            f"Chapter {dismissal_complete_chapter} already "
                            "establishes final dismissal, but this chapter "
                            "introduces a new dismissal decision/notice."
                        ),
                    }
                )
            elif _SUSPENSION_REGRESSION.search(text):
                issues.append(
                    {
                        "code": "irreversible_dismissal_state_reversal",
                        "path": f"chapters.{number}",
                        "detail": (
                            f"Chapter {dismissal_complete_chapter} already "
                            "establishes final dismissal, but this chapter "
                            "reverts to a suspension-only employment state."
                        ),
                    }
                )

        if publication_complete_chapter is None and _publication_already_complete(text):
            publication_complete_chapter = number
        if dismissal_complete_chapter is None and _FINAL_DISMISSAL_STATE.search(text):
            dismissal_complete_chapter = number

    return issues
