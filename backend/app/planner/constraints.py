"""Deterministic safety gates for structured planning candidates.

The planner is allowed to invent story developments, but it must not turn an
explicitly immutable piece of evidence into an object that characters modify,
or introduce high-risk facts as if they were already established.  These
checks are deliberately narrow and lexical: they are a fail-closed backstop
for obvious contradictions, not a replacement for the model review stage.
"""

from __future__ import annotations

import json
import re
import unicodedata
from typing import Any, Iterable

from app.novels.schemas import normalize_entity_name
from app.planner.payment_checks import payment_violations


def _chapter_contract_value(item: Any, field: str, default: Any = "") -> Any:
    if isinstance(item, dict):
        return item.get(field, default)
    return getattr(item, field, default)


def chapter_state_issue(candidate: Any) -> str | None:
    """Describe the existing compiled-chapter gate before a whole batch stalls."""
    opening = candidate.opening_state.strip()
    closing = candidate.closing_state.strip()
    missing = [key for key, value in (("opening_state", opening), ("closing_state", closing)) if not value]
    if missing:
        return "Chapter candidate must change concrete state. Missing " + ", ".join(missing) + "."
    if opening == closing:
        return (
            "Chapter candidate must change concrete state. opening_state and closing_state are identical. "
            "Describe the state before the first scene and the actual outcome of the last scene."
        )
    return None


TURN_CHAPTER = re.compile(r"^第([1-9][0-9]{0,5})章[：:]\s*")


def assigned_turns(arc: Any, number: int) -> list[tuple[int, Any]]:
    """Only explicit, in-range chapter labels are assignments. Never infer from order."""
    start = _chapter_contract_value(arc, "target_chapter_start")
    end = _chapter_contract_value(arc, "target_chapter_end")
    if type(start) is not int or type(end) is not int or type(number) is not int or not start <= number <= end:
        return []
    result = []
    for turn in _chapter_contract_value(arc, "turning_points", []) or []:
        match = TURN_CHAPTER.match((_chapter_contract_value(turn, "title") or "").strip())
        if match and start <= int(match[1]) <= end:
            result.append((int(match[1]), turn))
    return result


def early_turn_issue(candidate: Any, arc: Any) -> str | None:
    """Catch a chain of actions copied into a scene before its labelled turn."""
    number = _chapter_contract_value(candidate, "chapter_number")
    turns = assigned_turns(arc, number)
    if not turns:
        return None

    def sequences(text):
        for sentence in re.split(r"[。！？；\n]", text or ""):
            if re.search(
                r"打算|如果|假如|一旦|回忆|回想|想起|追忆|转述|复述|原话|曾经|当年|"
                r"尚未|并未|没有|计划|预想|担心|拟定|准备|可能", sentence,
            ):
                continue
            # A response after three completed actions does not make those
            # actions dialogue. Exclude the whole clause introducing the quote.
            parts = []
            for clause in sentence.split("，"):
                if re.search(r"[“「]", clause):
                    break
                parts.append(clause)
            for i in range(len(parts) - 2):
                segment = parts[i:i + 3]
                if all(len(p.strip()) >= 4 for p in segment) and sum(map(len, segment)) >= 24:
                    yield "，".join(segment)

    performed = {s for scene in _chapter_contract_value(candidate, "scene_beats", []) or []
                 for s in sequences(_chapter_contract_value(scene, "summary"))}
    for target, turn in turns:
        if target <= number:
            performed.difference_update(sequences(_chapter_contract_value(turn, "description")))
    for target, turn in turns:
        if target > number:
            for text in sequences(_chapter_contract_value(turn, "description")):
                if text in performed:
                    return (
                        f"第{number}章分场提前照搬了第{target}章指定的连续动作「{text}」。"
                        "留到指定章再执行。本章只推进前提，不要改写后照演。同步概述、分场、收束和衔接。"
                    )
    return None


def early_arc_plot_issues(candidate: Any, plan: Any, *, milestones: Iterable[Any] = ()) -> list[str]:
    """Check uniquely titled, verbatim future actions in live and replayed arcs."""
    value = _chapter_contract_value
    end = value(candidate, "target_chapter_end")
    beats = value(plan, "main_plot", []) or []
    if type(end) is not int or end < 1 or not beats:
        return []
    # Compiled targets also cover plans without explicit chapter coordinates.
    targets = {value(m, "beat_id"): value(m, "target_chapter") for m in milestones}
    titles = [value(beat, "title").strip() for beat in beats]
    issues = []
    for beat, title in zip(beats, titles):
        beat_id = value(beat, "beat_id")
        target = targets.get(beat_id, value(beat, "target_chapter"))
        if type(target) is not int or target <= end or not title or titles.count(title) != 1:
            continue
        summary = value(beat, "summary").strip().rstrip("。")
        if len(summary) < 12:
            continue
        for turn in value(candidate, "turning_points", []) or []:
            turn_title = value(turn, "title").strip()
            if turn_title != title and TURN_CHAPTER.sub("", turn_title) != title:
                continue
            text = value(turn, "description").strip().rstrip("。")
            # The full action may be followed by a separate consequence. Do
            # not match a partial sentence, a plan, or a repudiated account.
            extra = text[len(summary):] if text.startswith(summary) else ""
            extended = bool(extra and extra[0] in "。；;！？\n" and not re.search(
                r"只[是属]|设想|假[如设]|想象|打算|担心|可能|计划|并非事实|并未发生|尚未发生|没有发生|传言|梦境",
                text,
            ))
            suffix = summary.partition("，")[2]
            copied_outcome = (
                len(suffix) >= 14 and "，" in suffix and text.endswith(suffix)
                and not re.search(r"如果|假如|一旦|若|倘|打算|设想|担心|可能|尚未|不曾|并未|计划", text)
            )
            if text == summary or extended or copied_outcome:
                issues.append(
                    f"本弧止于第{end}章，转折《{title}》逐字提前执行了第{target}章"
                    f"的节拍 {beat_id}。把上一件事的后果留在本弧末章，后弧事件只可铺垫。"
                    "同步移除提前写入的行动、人物变化和弧末结果。"
                )
                break
    return issues


def premature_memory_issue(arc: Any, brief: Any) -> str | None:
    """Require an explicit private recollection, second listener and later public utterance."""
    from app.story_bible_generation.grounding_review import personal_memory_commission

    field = _chapter_contract_value
    turns = assigned_turns(arc, field(arc, "target_chapter_start"))
    if len(turns) < 2 or not personal_memory_commission(brief):
        return None
    chapters: dict[int, list[Any]] = {}
    for number, turn in turns:
        chapters.setdefault(number, []).append(turn)
    for number, group in chapters.items():
        following = chapters.get(number + 1, [])
        if len(group) != 1 or len(following) != 1:
            continue
        first, second = group[0], following[0]
        memory = field(first, "description") or ""
        result = field(first, "consequence") or ""
        call = field(second, "description") or ""
        # A public source, reported speech or conditional scene requires semantic review.
        if re.search(r"假如|如果|倘若|或许|可能|并未|没有|尚未|未曾|并非|准备|打算|猜想|"
                     r"转述|复述|转告|告诉|口述|另有|各自|同时听|也听见|又听到", memory + result + call):
            continue
        if re.search(r"喊|开口|说出|叫出|脱口|念出|低语|传来|出声|耳语|喃喃|口型|复诵", memory + result):
            continue
        claim = re.search(
            r"(?:^|[，。；])([\u4e00-\u9fff]{2,8}?)(?:第一次|首次)听(?:见|到)“([\u4e00-\u9fff]{1,5})”",
            result,
        )
        if not claim:
            continue
        listener, name = claim.groups()
        cast = set(field(first, "character_ids", []) or [])
        if listener not in cast or memory.count(name) != 1 or result.count(name) != 1:
            continue
        for owner in cast.intersection(field(second, "character_ids", []) or []):
            if owner == listener or not re.fullmatch(r"[\u4e00-\u9fff]{2,8}", owner):
                continue
            if not re.search(rf"(?:^|[，。；]){owner}[^。；，]{{0,16}}(?:旧忆|回忆|记忆)", result[:claim.start()]):
                continue
            if not re.search(
                rf"(?:^|[，。；]){owner}[^。；，]{{0,20}}认出[^。；，]{{1,16}}，"
                rf"(?:灯影里|记忆里|回忆中)?听(?:见|到)[^。；，“”]{{1,16}}叫(?:了)?(?:一声)?“{name}”", memory,
            ):
                continue
            if re.search(
                rf"(?:^|[，。；：]){owner}(?:听见的只是[^。；，]{{1,24}}，她?[^。；，]{{0,30}}，)?"
                rf"(?:当场|脱口|终于|才)?(?:喊|叫)出[：:]?“{name}(?:[，！。]|”)", call,
            ):
                return (f"第{number}章的私人记忆属于{owner}，consequence 却写{listener}首次听见「{name}」。"
                        f"第{number + 1}章{owner}才在现场喊出这个称呼。旁人只能从实际开口或独立来源得知，"
                        "同步修正转折后果和人物线，保留原定开口时点。")
    return None


def early_arc_dialogue_issue(candidate: Any, plan: Any) -> str | None:
    """Detect an arc ending with a line the named speaker delivers in a later plot beat."""
    end = _chapter_contract_value(candidate, "target_chapter_end")
    closing = _chapter_contract_value(candidate, "closing_state") or ""
    if type(end) is not int or end < 1 or "“" not in closing:
        return None
    beats = _chapter_contract_value(plan, "main_plot", []) or []
    # A title can itself be dialogue. Require its full wording in the beat's
    # own speech attribution, not just thematic overlap or a matching title.
    indirect = re.compile(
        r"尚未|还没|没有|并未|未曾|不曾|没能|不能|不得|不肯|没听|不敢|未听|不会|如果|假如|"
        r"回忆|记得|想起|转述|复述|曾经|当年|打算|准备|计划|担心|害怕|可能|再次|又说|重提|重申|"
        r"希望|期待|不愿|想听|将会|是否|未必"
    )

    # List commas in reported speech may become sentence commas in titles.
    def wording(text: str) -> str:
        return text.replace("、", "，")

    for beat in beats:
        target = _chapter_contract_value(beat, "target_chapter")
        if type(target) is not int or target <= end:
            continue
        title = (_chapter_contract_value(beat, "title") or "").strip()
        summary = wording(_chapter_contract_value(beat, "summary") or "")
        for speaker in _chapter_contract_value(beat, "character_ids", []) or []:
            if (not isinstance(speaker, str) or speaker not in closing
                    or not re.fullmatch(r"[\u4e00-\u9fff]{2,8}", speaker)):
                continue
            attribution = rf"{speaker}(?:对[\u4e00-\u9fff]{{2,8}})?(?:说出?|点出|喊出?|答道?|问道?)[:：]?"
            spoken = rf"(?:^|[。，！？；\n]|听见?|听到)(?P<speech>{attribution})“(?P<line>[^“”\n]{{10,80}})”"
            for match in re.finditer(spoken, closing):
                line = match["line"]
                if indirect.search(re.split(r"[。！？；\n]", closing[:match.start("speech")])[-1]):
                    continue
                quote = "“" + re.escape(wording(line)) + "”"
                if line == title:
                    quote = rf"(?:{quote}|{re.escape(wording(line))}(?=[。，！？；\n]|$))"
                source = re.search(r"(?<![对向朝问])" + attribution + quote, summary)
                if not source or indirect.search(re.split(r"[。！？；\n]", summary[:source.start()])[-1]):
                    continue
                if any(other is not beat and (
                        _chapter_contract_value(other, "title") == line
                        or wording(line) in wording(_chapter_contract_value(other, "summary") or "")
                ) for other in beats):
                    continue
                return (f"本弧止于第{end}章，closing_state 已写明{speaker}说出第{target}章"
                        f"才安排的台词「{line}」。区分人物自己作出判断和把话说给别人听。"
                        "保留本弧实际发生的事，告知和听者因此获得的消息留到指定章。同步弧末与人物变化。")
    return None


def early_plot_dialogue_issue(candidate: Any, plan: Any) -> str | None:
    """Match a named speaker delivering a full reserved line, even across an arc boundary."""
    number = _chapter_contract_value(candidate, "chapter_number")
    if type(number) is not int or number < 1:
        return None
    beats = [(_chapter_contract_value(beat, "target_chapter"), _chapter_contract_value(beat, "summary") or "")
             for beat in _chapter_contract_value(plan, "main_plot", []) or []]
    if not any(type(target) is int and target > number for target, _ in beats):
        return None
    # Only direct speech in a scene counts. A quotation in a plan, memory,
    # prohibition, or earlier assigned beat can legitimately recur later.
    indirect = re.compile(
        r"回忆|想起|记得|转述|复述|原话|当年|曾经|如果|假如|打算|准备|想说|没说|"
        r"不说|并未|尚未|没有|不能|不肯|不得|再次|重说|重复|重提|又说|再说|重申|重述"
    )
    for scene in _chapter_contract_value(candidate, "scene_beats", []) or []:
        names = [name for name in _chapter_contract_value(scene, "character_ids", []) or []
                 if isinstance(name, str) and re.fullmatch(r"[\u4e00-\u9fff]{2,8}", name)]
        for sentence in re.split(r"[。！？；\n]", _chapter_contract_value(scene, "summary") or ""):
            quote = re.search(r'(?:说道?|答道?|问道?|喊道?)[:：]?“([^“”]{12,80})”', sentence)
            if not quote or indirect.search(sentence[:quote.start() + 1]):
                continue
            line = quote[1]
            if "，" not in line or any(line in text and (type(n) is not int or n <= number) for n, text in beats):
                continue
            for name in names:
                # Require the speaker in both sources. Do not infer a speaker
                # from the cast list, another sentence, or the addressee.
                if not re.search(
                    rf"(?:^|，){name}(?:只|直|低声|当面|[^，]{{0,24}}(?:叫住|拦住|转向|拉住)[^，]{{2,8}}，)?$",
                    sentence[:quote.start()],
                ):
                    continue
                for target, text in beats:
                    if type(target) is not int or target <= number or line not in text:
                        continue
                    before = text.split(line, 1)[0].rsplit("。", 1)[-1]
                    if (not indirect.search(before)
                            and re.search(rf"{name}(?:告诉[\u4e00-\u9fff]{{2,8}}|(?:对[\u4e00-\u9fff]{{2,8}})?"
                                          r"(?:说|答|问|喊)道?)[，：:]?[“「]?$", before)):
                        return (f"第{number}章分场提前说出第{target}章主线指定给{name}的台词「{line}」。"
                                "本章仅铺垫开口的条件，保留后章的告知和回应，不要换词提前说出。"
                                "同步分场、概述、收束和衔接。")
    return None


def dialogue_time_issue(candidate: Any, bible: Any) -> str | None:
    """Catch an explicitly timed utterance moved between night and daylight.

    A date in the opening does not date later scenes. Require the chapter
    summary itself to place the direct line in that same sentence and confirm
    the speaker, quote and cast in a scene and in the author's timeline.
    """
    field = _chapter_contract_value
    summary = field(candidate, "summary") or ""
    timing = re.compile(r"当晚|当夜|同晚|同夜|夜里|深夜|晚上|清早|清晨|早晨|上午|中午|午后|下午")
    night = {"当晚", "当夜", "同晚", "同夜", "夜里", "深夜", "晚上"}
    indirect = re.compile(
        r"回忆|回想|记起|想起|转述|复述|原话|当年|曾经|如果|假如|打算|计划|约定|准备|"
        r"没有|并未|尚未|不曾|不能|拒绝|再次|又说|又喊|重复|重演|后来|傍晚|黄昏|天黑|天亮|"
        r"第二晚|次晚|入夜|日落|过夜|清早至|直到|等到|想象|假设|传言|昨日|昨晚|昨夜"
    )
    first = re.split(r"[。！？\n]", summary, 1)[0]
    when = re.match(r"(?:次日|翌日|当日|同日|第二天)?(" + timing.pattern + ")", first)
    if not when or "“" not in first:
        return None
    for scene in field(candidate, "scene_beats", []) or []:
        cast = set(field(scene, "character_ids", []) or [])
        if len(cast) < 2:
            continue
        for sentence in re.split(r"[。！？；\n]", field(scene, "summary") or ""):
            for match in re.finditer(r"(?:^|，)([\u4e00-\u9fff]{2,8}?)(?:突然|起身|高声|低声|当面)*"
                                     r"(说|喊|问|答)(?:出|道)?[：:]?(“[^“”\n]{10,80}”)", sentence):
                name, verb, line = match.groups()
                if name not in cast or first.count(line) != 1 or indirect.search(sentence[:match.start(3)]):
                    continue
                before = first.split(line, 1)[0]
                if (indirect.search(before) or len(timing.findall(before)) != 1
                        or not re.search(rf"(?:^|[，；]){name}[^，；“”]{{0,16}}{verb}(?:出|道)?[：:]?$", before)):
                    continue
                events = [e for e in field(bible, "timeline", []) or []
                          if line in (field(e, "event") or "") and set(field(e, "participants", []) or []) == cast]
                if len(events) != 1:
                    continue
                event = events[0]
                attribution = rf"{name}[^。！？；“”]{{0,60}}{verb}(?:出|道)?[：:]?{re.escape(line)}"
                event_text = field(event, "event")
                if not re.match(attribution, event_text) or indirect.search(event_text.split(line, 1)[0]):
                    continue
                facts = [s for s in re.split(r"[。！？；\n]", field(event, "hidden_truth") or "")
                         if re.match(attribution, s)]
                if len(facts) != 1:
                    continue
                prefix = facts[0].split(line, 1)[0]
                # The named person may be listening to someone else's line.
                if any(re.search(r"听|看见|记得|让|请|见到|转告|提醒|听到", text.rsplit("，", 1)[-1])
                       for text in (prefix, before, event_text.split(line, 1)[0])):
                    continue
                times = timing.findall(prefix)
                if (len(times) == 1 and prefix.startswith(name + times[0]) and not indirect.search(prefix)
                        and (times[0] in night) != (when[1] in night)):
                    return (f"第{field(candidate, 'chapter_number')}章把{name}的现场台词{line}安排在"
                            f"《{when[0]}》，作者时间线明确为《{times[0]}》。核对原场次，"
                            "保持指定章号与原话，同步开场、分场、概述和收束，不得另开一场重演。")
    return None


def unheard_recollection_issue(candidate: Any, prior_chapters: Iterable[Any]) -> str | None:
    """Check a POV character's verbatim recollection of explicitly unheard speech."""
    number = _chapter_contract_value(candidate, "chapter_number")
    pov = _chapter_contract_value(candidate, "pov_character_name")
    if type(number) is not int or number < 2 or not isinstance(pov, str) or not re.fullmatch(
        r"[\u4e00-\u9fff]{2,8}", pov,
    ):
        return None
    previous = next((c for c in prior_chapters if _chapter_contract_value(c, "chapter_number") == number - 1), None)
    scenes = _chapter_contract_value(previous, "scene_beats", []) or []
    if not scenes or _chapter_contract_value(previous, "pov_character_name") != pov:
        return None
    end = _chapter_contract_value(scenes[-1], "summary") or ""
    match = re.search(
        rf"(?:说|念|喊|问)(?:了)?(?:出|一句|半句)?[：:]?“([^“”]{{6,80}})”[。，；]{pov}[^。；，“”]{{0,18}}?"
        r"(?:只听(?:见|到)[\u4e00-\u9fff]{1,6}声|(?:没(?:有)?|未|并未)听(?:见|到)(?:那句话|这句话|原话)?)(?=[。，；]|$)",
        end,
    )
    if not match or re.search(r"转述|复述|又听|告诉|读唇|口型|猜出|写下|读到", end[match.end():]):
        return None
    line = match[1]
    if line in end[:match.start()] or line in end[match.end():]:
        return None
    for scene in _chapter_contract_value(candidate, "scene_beats", []) or []:
        text = _chapter_contract_value(scene, "summary") or ""
        if re.search(r"转述|复述|转告|告诉|听说|听见|听到|口型|读唇|猜出|写下|读到|如果|假如|并未|没能|无法|不能", text):
            return None
        if line not in text:
            continue
        if re.search(rf"(?:^|[。；]){pov}(?:[^。；，“”]{{1,32}}，)?(?:才|忽然)?想起(?:昨夜|昨日|刚才|方才)"
                     rf"[^，。；“”]{{0,18}}(?:那句|那半句|原话)“{re.escape(line)}”", text):
            return (f"第{number - 1}章末场明确写出{pov}没有听到「{line}」，第{number}章却回想起原话。"
                    "仅承接实际所见所闻，若后来得知须有新的信息来源。同步分场、概述、收束和衔接。")
        return None
    return None


_STORAGE = re.compile(
    r"(?:把|将)(?P<item>(?:旧|原|这|那)[\u4e00-\u9fff]{1,6}?)(?:单独|小心|仔细)?"
    r"(?:收进|放入|收回|放进)(?P<place>[\u4e00-\u9fff]{0,5}?(?:抽屉|木箱|铁盒|柜子|匣子|信封))"
    r"(?:里|中|内)?(?=[，。；！\n]|$)"
)


def repeated_storage_issue(candidate: Any) -> str | None:
    """Catch repeated physical storage of a specific item in separate scene actions."""
    scenes = _chapter_contract_value(candidate, "scene_beats", []) or []
    prior = {}
    text = ""
    for number, beat in enumerate(scenes, 1):
        start = len(text)
        summary = _chapter_contract_value(beat, "summary") or ""
        text += summary + "\n"
        for match in _STORAGE.finditer(summary):
            prefix = re.split(r"[。；！？\n]", summary[:match.start()])[-1]
            if (prefix.count("“") != prefix.count("”")
                    or re.search(r"回忆|回想|曾经|当年|如果|假如|打算|计划|准备", prefix)
                    or re.search(r"想要|还要|决定|要求|嘱咐|没|未|别|不|以为|声称|提醒|提起|转述|说|让|请|应当|必须|才会",
                                 prefix.split("，")[-1])):
                continue
            item, place = match.groups()
            old = prior.get(item)
            prior[item] = number, place, start + match.end()
            if not old or old[0] == number or not (place.endswith(old[1]) or old[1].endswith(place)):
                continue
            between = text[old[2]:start + match.start()]
            # Leave ambiguous exchanges, other copies and changes of day to the reader.
            accesses = re.split(r"[。！？；，\n]", between)
            if any(not re.search(r"没|未|不曾|禁止|别再", clause) and re.search(
                r"取|拿|掏|递|交给|翻出|翻看|抽出|找出|拉开|打开|摊开|摆出|移出|带走|还给|"
                rf"用{item}|从[^，。]{{1,8}}里|抽了出来|另|第二[张份件]|两[张份件]|一叠|一摞|"
                r"次日|翌日|隔日|过夜|几天后|多年后", clause,
            ) for clause in accesses):
                continue
            return (f"第{old[0]}场把{item}收进{old[1]}，第{number}场又收进{place}，中间缺少取用依据。"
                    "核对是否同一件物品。只写一次实际收存，若确有再次收存须交代何时取出，"
                    "不同物件须区分清楚。同步分场、概述、收束与衔接。")
    return None


def repeated_first_knowledge(candidate: Any, prior_chapters: Iterable[Any]) -> str | None:
    """Match a second explicit first disclosure to the same named listener, verbatim."""
    number = _chapter_contract_value(candidate, "chapter_number")
    scenes = _chapter_contract_value(candidate, "scene_beats", []) or []
    if type(number) is not int or number < 2 or not scenes:
        return None
    names = {name for scene in scenes for name in (_chapter_contract_value(scene, "character_ids", []) or [])
             if isinstance(name, str) and re.fullmatch(r"[\u4e00-\u9fff]{2,8}", name)}
    if not names:
        return None
    pattern = re.compile(
        r"(?:^|[。！？；，\n])(" + "|".join(sorted(names, key=len, reverse=True)) + r")"
        r"(?:在[\u4e00-\u9fff]{1,8}，?)?(?:首次|第一次)(?:听说|得知|知道|知晓)"
        r"([^。！？；，\n]{8,80})(?=[。！？；，\n]|$)"
    )

    def claims(text):
        if not isinstance(text, str) or not ("第一次" in text or "首次" in text):
            return
        for sentence in re.split(r"[。！？；\n]", text):
            if re.search(r"回忆|回想|当年|曾经|追述|转述|重提|复述|想起|并非第一次|不是第一次|假如|如果|失忆|据说|谎称", sentence):
                continue
            for match in pattern.finditer(sentence):
                name, message = match.groups()
                if re.search(r"今天|今日|明日|次日|此时|这次|当天|又一次", message):
                    continue
                yield name, message

    now = {pair for beat in scenes for pair in claims(_chapter_contract_value(beat, "summary"))
           if pair[0] in (_chapter_contract_value(beat, "character_ids", []) or [])}
    if not now:
        return None
    for prior in prior_chapters:
        n = _chapter_contract_value(prior, "chapter_number")
        if type(n) is not int or not 0 < n < number:
            continue
        for field in ("closing_state", "summary"):
            for name, message in claims(_chapter_contract_value(prior, field)):
                if (name, message) in now:
                    return (
                        f"第{n}章 {field} 已写明{name}首次得知“{message}”。第{number}章分场再次写为首次。"
                        "承接已知事实，写明此次实际新增的原因、证据或后果，核对分场和章末状态。"
                    )
    return None


def relative_deadline_issue(candidate: Any) -> str | None:
    """Find an explicitly pending next-day deadline repeated after an overnight cut."""
    scenes = [_chapter_contract_value(beat, "summary") or ""
              for beat in _chapter_contract_value(candidate, "scene_beats", []) or []]
    closing = _chapter_contract_value(candidate, "closing_state") or ""
    notes = _chapter_contract_value(candidate, "continuity_dependencies", []) or []
    if len(scenes) < 2 or "明" not in closing:
        return None
    # Do not infer a deadline from ordinary plans or infer that it was missed
    # if a later scene accounts for an extension, a no-show or a recurring task.
    deadline = "\n".join(note for note in notes if isinstance(note, str)
                         and re.search(r"期限|限期|截止|最后时限|死线", note))
    if not deadline or re.search(
        r"改期|改约|改到|改在|改至|改为|延期|延至|延后|推迟|推到|顺延|宽限|另约|重新约|"
        r"爽约|失约|没来|未到|没到|未能|再来|又来|每天|每日|每晚|照例|照常|轮流|轮班",
        "\n".join([*scenes, closing, deadline]),
    ):
        return None
    day = 0
    announced = {}
    for index, scene in enumerate(scenes):
        if re.match(r"^(?:第[0-9]+章)?(?:次日|翌日|过了一夜|又过一夜|第二天|第二日|隔日)", scene):
            day += 1
        for clause in re.split(r"[。！？，、；：\n]", scene):
            if re.search(r"复述|转述|回忆|回想|当时|昨晚|昨夜|昨日|昨天|原话|原定|曾说|还记得|[“‘「]", clause):
                continue
            match = re.search(r"([\u4e00-\u9fff]{2,6})(明早|明晨|明日|明天|明晚)(?:亲自)?([\u4e00-\u9fff]{4,16})$", clause)
            if not match:
                continue
            actor, when, action = match.groups()
            key = when + action
            if key not in deadline or key not in closing:
                continue
            if key not in announced:
                announced[key] = (index, day, actor)
                continue
            start, then, speaker = announced[key]
            if day <= then:
                continue
            # Keep distinct appointments with different parties out of the gate.
            if actor != speaker and actor + speaker not in scenes[start] and speaker + actor not in scene:
                continue
            return (
                f"scene_beats[{start}] 的期限「{key}」在跨夜后的 scene_beats[{index}] 和章末仍指向明天。"
                "按第一次约定核对日序，补足到期行动或真实改期的原因和后果，同步分场与章末状态。"
            )
    return None


def fixed_viewpoint(brief: Any, bible: Any) -> tuple[str, set[str]] | None:
    """Resolve an explicit single focal character only. Leave mixed POV to review."""
    strategy = normalize_entity_name(_chapter_contract_value(brief, "pov_strategy"))
    match = re.match(
        r"^第三人称限知\s*,\s*(?:始终|全程|只)?跟随\s*([^,。;!?、]+)(?:[,。;!?]|$)",
        strategy,
    )
    if not match or re.search(
        r"视角|跟随|例外|切换|交替|穿插|转入|转向|全知|旁白|插叙|另|除|允许|偶尔|但",
        strategy[match.end():],
    ):
        return None
    matches = []
    for person in _chapter_contract_value(bible, "characters", []) or []:
        name = _chapter_contract_value(person, "canonical_name")
        refs = {normalize_entity_name(value) for value in (
            name, *(_chapter_contract_value(person, "aliases", []) or []),
        ) if value}
        if name and match[1].strip() in refs:
            matches.append((name, refs))
    return matches[0] if len(matches) == 1 else None


def opening_mentor_audience(brief: Any, bible: Any) -> str | None:
    """Return the named pupil only when the Brief explicitly credits their mentor in public."""
    if not (focus := fixed_viewpoint(brief, bible)):
        return None
    name = focus[0]
    premise = str(_chapter_contract_value(brief, "premise") or "")
    if name not in premise or not re.search(
        r"(?:台下|观众|外界|城里人)只记得(?:她|他)?师父的名字", premise
    ):
        return None
    return name


def opening_audience_issue(brief: Any, bible: Any, plan: Any) -> str | None:
    """An exclusive opening credit cannot name a second known person in that same audience."""
    if not opening_mentor_audience(brief, bible):
        return None
    audience = re.search(r"(台下|观众|外界|城里人)只记得(?:她|他)?师父的名字",
                         _chapter_contract_value(brief, "premise"))
    if not audience:
        return None
    names = {n for person in _chapter_contract_value(bible, "characters", []) or []
             if (n := _chapter_contract_value(person, "canonical_name"))}
    entries = [("story_premise", _chapter_contract_value(plan, "story_premise"))]
    for i, beat in enumerate(_chapter_contract_value(plan, "main_plot", []) or []):
        if _chapter_contract_value(beat, "target_chapter") == 1:
            entries.append((f"main_plot[{i}].summary", _chapter_contract_value(beat, "summary")))
    # Do not equate knowing a work's signature with knowing the artist, or
    # extend the restriction to a different group or a later performance.
    pattern = re.compile(
        rf"(?:^|[，,。；;\n])(?:开篇时?)?{audience[1]}(?:却|仍|还)?只记得(?:她|他)?师父"
        r"([\u3400-\u9fff·]{2,24}?)(?:与|和|及|、)([\u3400-\u9fff·]{2,24}?)的名字(?=$|[，,。；;！!\n])"
    )
    for field, text in entries:
        for match in pattern.finditer(text or ""):
            if match[1] in names and any(n != match[1] and match[2].endswith(n) for n in names):
                return (f"{field} 改变了开篇观众只记得师父的设定。区分旧作落款、主顾所知与"
                        "开篇观众记得的姓名，按简报核对故事前提和第一章，不要追加其他名字。")
    return None


def opening_credit_violations(brief: Any, bible: Any) -> list[str]:
    """Flag an explicitly credited, publicly remembered artist described as unsigned at opening."""
    brief, bible = _dump(brief), _dump(bible)
    if not isinstance(brief, dict) or not isinstance(bible, dict):
        return []
    if not (name := opening_mentor_audience(brief, bible)):
        return []
    person = next((p for p in bible.get("characters", []) if isinstance(p, dict)
                   and p.get("canonical_name") == name), None)
    if not person or not re.search(r"(?:^|[，。；,;])(?:尚未|从未)署名(?:$|[，。；,;])",
                                   person.get("initial_state") or ""):
        return []
    timeline = bible.get("timeline") or []
    if not timeline or not isinstance(timeline[0], dict):
        return []
    old = timeline[0]
    if not re.match(r"^(?:旧作|当年|多年前|开篇前)", old.get("event") or ""):
        return []
    # A credit alone is compatible with being unknown to the audience.
    # Require both claims in the same unqualified account of the earlier work.
    text = old.get("consequence") or ""
    if not re.search(
        rf"落款只有[“「]?{re.escape(name)}[”」]?(?:[二三四两]字)?[，,]"
        rf"(?:外界|台下|观众|城里人)(?:也)?只记得{re.escape(name)}(?:的名字)?(?:$|[，。；,;])", text,
    ):
        return []
    return [
        f"开篇署名冲突。{name}的 initial_state 写尚未署名，旧作却已只署其名且外界只记得此人。"
        "核对旧作真实落款和开篇公众印象，按简报保留观众记得的名字。"
    ]


def ending_mentor_violations(brief: Any, bible: Any) -> list[str]:
    """Check a single explicit mentor against a required future interaction."""
    brief = _dump(brief)
    bible = _dump(bible)
    if not isinstance(brief, dict) or not isinstance(bible, dict):
        return []
    ending = "\n".join(_walk_text([
        brief.get("ending_constraint"), _chapter_contract_value(brief.get("style_guide"), "ending"),
    ]))
    if "师徒" not in ending or not (focus := fixed_viewpoint(brief, bible)):
        return []
    pupil = focus[0]
    if not re.search(
        rf"{re.escape(pupil)}[^。！？；\n]*师徒(?:二人|两人)?(?:此后|今后|往后|日后)(?:如何|怎么)相处",
        ending,
    ):
        return []
    # Leave hypothetical or supernatural reunions to the semantic reviewer.
    if (re.search(r"不必|无需|无须|不用|不要|假如|假设|如果|梦中|回忆中|想象中", ending)
            or re.search(r"亡灵|鬼魂|复生|复活|还魂|死者可|死后仍能|亡魂|重生|穿越",
                         "\n".join(_walk_text(brief)))):
        return []
    people = {p["canonical_name"]: p for p in bible["characters"]
              if isinstance(p, dict) and p.get("canonical_name")}
    mentors = set()
    for link in people[pupil].get("relationships") or []:
        name = link.get("target_name")
        if not isinstance(name, str) or name not in people:
            continue
        if re.match(
            rf"^{re.escape(name)}(?:是|为)(?:她|他|{re.escape(pupil)})的(?:授业)?师父(?=$|[，。；、兼与])",
            str(link.get("description") or ""),
        ):
            mentors.add(name)
    if len(mentors) != 1:
        return []
    mentor = mentors.pop()
    if any("师父" in (p.get("role") or "") for n, p in people.items() if n != mentor):
        return []
    person = people[mentor]
    labels = re.split(r"[，,。；;、]", person.get("role") or "")
    initial = re.split(r"[，,。；;、]", person.get("initial_state") or "", maxsplit=1)[0]
    deceased = {"已故", "已逝", "已去世", "已离世"}
    for name in people:
        deceased.update((name + "的亡夫", name + "的亡妻", name + "亡夫", name + "亡妻"))
    if deceased.isdisjoint(labels + [initial]):
        return []
    return [
        f"结局要求师徒此后相处，但{pupil}的师父{mentor}已故。"
        "核对师承和在场人物，保留已故人物原有身份，确保结局所需的双方能实际相处。"
    ]


def chapter_viewpoint_violations(brief: Any, bible: Any, candidate: Any) -> list[str]:
    """Check the frame of each planned scene, not the cast of the underlying event."""
    focus = fixed_viewpoint(brief, bible)
    if not focus:
        return []
    name, refs = focus
    issues = []
    for key in ("pov_character_id", "pov_character_name"):
        value = normalize_entity_name(_chapter_contract_value(candidate, key))
        if value and value not in refs:
            issues.append(f"{key} 与作者指定的限知视角人物{name}不符。")
    for index, scene in enumerate(_chapter_contract_value(candidate, "scene_beats", []) or []):
        cast = _chapter_contract_value(scene, "character_ids", []) or []
        if not any(normalize_entity_name(value) in refs for value in cast):
            issues.append(
                f"scene_beats[{index}].character_ids 缺少限知视角人物{name}。"
                "请从其实际见闻安排分场。未亲历的事须有可见后果或有来源的转述，"
                "不能直接切到场外、只补姓名或提前揭晓。"
            )
    return issues


def _chapter_contract_text(value: Any) -> str:
    normalized = unicodedata.normalize("NFKC", str(value or "")).casefold()
    return "".join(
        character
        for character in normalized
        if not unicodedata.category(character).startswith(("P", "Z"))
    )


def _chapter_narrative_shape(item: Any) -> str | None:
    """Return an exact semantic shape while ignoring chapter coordinates."""

    text_fields = (
        "objective",
        "summary",
        "opening_state",
        "closing_state",
        "conflict",
        "reveal",
        "hook",
    )
    substantive = [
        _chapter_contract_text(_chapter_contract_value(item, field))
        for field in text_fields
    ]
    beats = list(_chapter_contract_value(item, "scene_beats", []) or [])
    beat_payload = [
        {
            "order": _chapter_contract_value(beat, "order", 0),
            "title": _chapter_contract_value(beat, "title"),
            "summary": _chapter_contract_value(beat, "summary"),
            "purpose": _chapter_contract_value(beat, "purpose"),
            "character_ids": sorted(
                _chapter_contract_value(beat, "character_ids", []) or []
            ),
            "location_id": _chapter_contract_value(beat, "location_id", None),
        }
        for beat in sorted(
            beats,
            key=lambda beat: int(_chapter_contract_value(beat, "order", 0)),
        )
    ]
    if sum(bool(value) for value in substantive) < 3 and len(beat_payload) < 2:
        return None
    payload = {
        field: _chapter_contract_value(item, field)
        for field in (
            *text_fields,
            "pov_character_id",
            "pov_character_name",
        )
    }
    payload["scene_beats"] = beat_payload
    return _chapter_contract_text(
        json.dumps(payload, ensure_ascii=False, sort_keys=True)
    )


def validate_adjacent_chapter_plan_contract(
    previous: Any,
    current: Any,
) -> list[str]:
    """Reject deterministic adjacent-plan duplication and state reversal."""

    previous_number = int(_chapter_contract_value(previous, "chapter_number", 0))
    current_number = int(_chapter_contract_value(current, "chapter_number", 0))
    if current_number != previous_number + 1:
        return []

    violations: list[str] = []
    previous_title = _chapter_contract_text(
        _chapter_contract_value(previous, "title")
    )
    current_title = _chapter_contract_text(
        _chapter_contract_value(current, "title")
    )
    if previous_title and previous_title == current_title:
        violations.append(
            "duplicate_title:"
            f"chapter_{current_number}:chapter_{previous_number}"
        )

    previous_shape = _chapter_narrative_shape(previous)
    current_shape = _chapter_narrative_shape(current)
    if previous_shape is not None and previous_shape == current_shape:
        violations.append(
            "duplicate_narrative_shape:"
            f"chapter_{current_number}:chapter_{previous_number}"
        )

    previous_opening = _chapter_contract_text(
        _chapter_contract_value(previous, "opening_state")
    )
    previous_closing = _chapter_contract_text(
        _chapter_contract_value(previous, "closing_state")
    )
    current_opening = _chapter_contract_text(
        _chapter_contract_value(current, "opening_state")
    )
    current_closing = _chapter_contract_text(
        _chapter_contract_value(current, "closing_state")
    )
    if (
        previous_opening
        and previous_closing
        and previous_opening != previous_closing
        and current_opening == previous_closing
        and current_closing == previous_opening
    ):
        violations.append(
            "reverse_state_transition:"
            f"chapter_{current_number}:chapter_{previous_number}"
        )
    return violations


EVIDENCE_TERMS = (
    "证物",
    "物证",
    "证据",
    "档案",
    "卷宗",
    "记录",
    "刻字",
    "刻痕",
    "封锁令",
    "禁令",
    "法令",
)

# These markers describe an author brief where evidence handling is part of
# the story contract.  Generic mentions of a "record" alone are intentionally
# excluded so legacy projects are not forced to adopt this planning rule.
EVIDENCE_BRIEF_MARKERS = (
    "物证",
    "证物",
    "公平推理",
    "可核对",
    "可验证线索",
    "可识别物证",
    "证词",
)

# These artifacts/mechanisms repeatedly appeared in model candidates without
# any support in the fixed mystery Brief.  They are deliberately narrow: the
# generic planner remains reusable, while Brief-to-Blueprint runs fail closed
# on unsupported evidence carriers instead of promoting them to canon.
BRIEF_UNGROUNDED_EVIDENCE_TERMS = (
    "胶片",
    "录音带",
    "录音档案",
    "录音装置",
    "录音设备",
    "隐藏录音",
    "微型录音装置",
    "微型装置",
    "铃舌",
    "印模",
    "原始印章",
    "密封蜡",
    "防爆玻璃",
    "霉斑层",
    "紫外线",
    "显影",
    "共振",
    "声纹",
    "数学关联",
    "城主家族",
    "量子",
    "隐藏层",
    "坐标网格",
    "馆长",
    "陈启",
    "苏怀",
)

_CONDITIONALLY_ALLOWED_EVIDENCE_MATERIALS = {
    "录音": re.compile(r"录音"),
    "信件": re.compile(r"信件"),
}
_CONFIRMED_EVIDENCE_MATERIAL_PATTERNS = {
    "录音": re.compile(
        r"(?:留下|遗留|保存|保留|录下|录制|发现|找到|取得|获取|收到|提供|"
        r"存在|含有|包含|附有|已有|既有|现有|一段|一条)"
        r"[^。！？；\n]{0,8}录音|录音(?:中|内容|片段|记录|文件|带)"
    ),
    "信件": re.compile(
        r"(?:留下|遗留|保存|保留|写下|寄出|发现|找到|取得|获取|收到|提供|"
        r"存在|含有|包含|附有|已有|既有|现有|一封|一份)"
        r"[^。！？；\n]{0,8}信件|信件(?:中|内容|正文|日期|往来)"
    ),
}
_CONDITIONAL_MATERIAL_SOURCE_MARKERS = (
    "若",
    "如果",
    "假如",
    "允许",
    "可以作为",
    "可作为",
    "可能",
    "或许",
    "假设",
)
_MATERIAL_NONEXISTENCE_MARKERS = (
    "不得新增",
    "不得引入",
    "不添加",
    "不引入",
    "不假定",
    "不能假定",
    "没有",
    "尚无",
    "未有",
    "未出现",
    "未见",
    "不存在",
    "待查",
    "待核",
    "可能",
    "或许",
    "若有",
    "如果有",
    "尚未确认",
    "不确定",
)
_MATERIAL_NONEXISTENCE_SUFFIXES = (
    "不存在",
    "尚不存在",
    "尚未出现",
    "未出现",
    "未发现",
    "未见",
    "未被确认存在",
    "未确认存在",
    "是否存在",
    "是否有",
)

_EVIDENCE_MARKER_NEGATIONS = (
    "不要",
    "不得",
    "禁止",
    "不需要",
    "不要求",
    "不添加",
    "不引入",
    "无关",
    "不以",
)


def is_evidence_sensitive_text(text: str) -> bool:
    """Detect affirmative evidence requirements, excluding nearby negation."""

    for marker in EVIDENCE_BRIEF_MARKERS:
        start = 0
        while (index := text.find(marker, start)) >= 0:
            prefix = text[max(0, index - 12) : index]
            if not any(negation in prefix for negation in _EVIDENCE_MARKER_NEGATIONS):
                return True
            start = index + len(marker)
    return False


def _brief_confirms_evidence_material(
    material: str,
    source_texts: Iterable[str],
) -> bool:
    confirmation_pattern = _CONFIRMED_EVIDENCE_MATERIAL_PATTERNS[material]
    for source_text in source_texts:
        for sentence in _sentences((source_text,)):
            match = confirmation_pattern.search(sentence)
            if match is None:
                continue
            before_confirmation = sentence[: match.start()]
            if _has_any(
                before_confirmation,
                _CONDITIONAL_MATERIAL_SOURCE_MARKERS,
            ):
                continue
            return True
    return False


def brief_ungrounded_evidence_terms(
    *,
    brief_context: Iterable[Any] = (),
) -> list[str]:
    """Return narrow evidence terms absent from the confirmed brief."""

    brief_values = tuple(brief_context)
    brief_text = "\n".join(
        text for value in brief_values for text in _walk_text(value)
    )
    if not is_evidence_sensitive_text(brief_text):
        return []
    return [
        term
        for term in BRIEF_UNGROUNDED_EVIDENCE_TERMS
        if term not in brief_text
    ]


def _candidate_affirms_unconfirmed_material(
    text: str,
    *,
    material_pattern: re.Pattern[str],
) -> bool:
    for sentence in _sentences((text,)):
        for match in material_pattern.finditer(sentence):
            prefix = sentence[max(0, match.start() - 24) : match.start()]
            suffix = sentence[match.end() : match.end() + 24]
            # In “只信件数账目” the verb 信 precedes 件数. Keep genuine
            # references such as “收到信件” and “核对信件数量” in scope.
            if (match.group() == "信件" and prefix.endswith(("只", "相", "坚", "笃"))
                    and suffix.startswith("数") and not suffix.startswith("数量")):
                continue
            if _has_any(prefix, _MATERIAL_NONEXISTENCE_MARKERS):
                continue
            if _has_any(suffix, _MATERIAL_NONEXISTENCE_SUFFIXES):
                continue
            return True
    return False


def validate_brief_grounding(
    candidate: Any,
    *,
    brief_context: Iterable[Any] = (),
) -> list[str]:
    """Reject high-risk evidence additions absent from the author Brief.

    Lexical grounding is intentionally conservative and only applies to
    evidence-sensitive briefs. It complements (rather than replaces) the
    existing structural and physical-operation validators.
    """

    brief_values = tuple(brief_context)
    unsupported_terms = brief_ungrounded_evidence_terms(
        brief_context=brief_values,
    )
    source_texts = [
        text for value in brief_values for text in _walk_text(value)
    ]
    candidate_fields = _candidate_text_paths_without_rules(candidate)
    violations: list[str] = []
    for term in unsupported_terms:
        paths = [path for path, text in candidate_fields if term in text]
        if paths:
            violations.append(
                "candidate introduces Brief-ungrounded evidence term: "
                + term
                + " at "
                + ", ".join(paths[:12])
            )
    for material, material_pattern in _CONDITIONALLY_ALLOWED_EVIDENCE_MATERIALS.items():
        if _brief_confirms_evidence_material(material, source_texts):
            continue
        paths = [
            path
            for path, text in candidate_fields
            if _candidate_affirms_unconfirmed_material(
                text,
                material_pattern=material_pattern,
            )
        ]
        if paths:
            violations.append(
                "candidate assumes a conditionally permitted Brief material "
                f"exists: {material} at "
                + ", ".join(paths[:12])
            )
    return violations


def validate_novel_plan_grounding(
    candidate: Any,
    *,
    story_bible: Any,
    brief_context: Iterable[Any] = (),
) -> list[str]:
    """Reject unsupported evidence terms and character arcs in a Novel Plan."""

    brief_values = tuple(brief_context)
    violations = validate_brief_grounding(
        candidate,
        brief_context=brief_values,
    )
    known_names = _known_names(story_bible, ())
    character_lookup: dict[str, str] = {}
    bible_value = _dump(story_bible)
    if isinstance(bible_value, dict):
        for character in bible_value.get("characters", []) or []:
            if not isinstance(character, dict):
                continue
            canonical = str(character.get("canonical_name") or character.get("name") or "").strip()
            if not canonical:
                continue
            for reference in (
                canonical,
                character.get("entity_id"),
                *(character.get("aliases") or []),
            ):
                if reference:
                    character_lookup[str(reference).strip()] = canonical
    candidate_value = _dump(candidate)
    if not isinstance(candidate_value, dict):
        return violations
    for source in brief_values:
        if issue := opening_audience_issue(source, bible_value, candidate_value):
            violations.append(issue)
            break
    seen_characters: dict[str, int] = {}
    for index, character_arc in enumerate(
        candidate_value.get("character_arcs") or []
    ):
        if not isinstance(character_arc, dict):
            continue
        name = str(character_arc.get("character_name") or "").strip()
        if name and name not in known_names:
            violations.append(
                "Novel Plan character arc character cannot be matched to a "
                "confirmed Story Bible character: "
                f"character_arcs[{index}]={name}"
            )
        canonical = character_lookup.get(name)
        id_canonical = character_lookup.get(str(character_arc.get("character_id") or "").strip())
        if canonical and id_canonical and canonical != id_canonical:
            violations.append(
                f"Novel Plan character arc has mismatched identities at character_arcs[{index}]"
            )
        identity = canonical or id_canonical
        if identity:
            if identity in seen_characters:
                violations.append(
                    "Novel Plan contains duplicate character arcs for the same "
                    f"Story Bible character (canonical name/alias): character_arcs[{index}] "
                    f"duplicates character_arcs[{seen_characters[identity]}] ({identity})"
                )
            else:
                seen_characters[identity] = index
    violations.extend(
        validate_unsubstantiated_culpability(
            candidate,
            brief_context=brief_values,
            supporting_context=(story_bible,),
        )
    )
    # The project/Brief target is an immutable planning source, not a model
    # preference. Reject volume allocations that would silently plan a
    # materially shorter (or longer) book than the author requested.
    target_word_count = 0
    for source in brief_values:
        value = _dump(source)
        if isinstance(value, dict):
            try:
                target_word_count = int(value.get("target_word_count") or 0)
            except (TypeError, ValueError):
                target_word_count = 0
        else:
            try:
                target_word_count = int(
                    getattr(source, "target_word_count", 0) or 0
                )
            except (TypeError, ValueError):
                target_word_count = 0
        if target_word_count > 0:
            break
    if target_word_count > 0:
        volumes = candidate_value.get("volume_plans") or []
        allocated_words = sum(
            int(item.get("target_word_count") or 0)
            for item in volumes
            if isinstance(item, dict)
        )
        tolerance_words = max(1, int(target_word_count * 0.05))
        if abs(allocated_words - target_word_count) > tolerance_words:
            violations.append(
                "Novel Plan volume target word count totals "
                f"{allocated_words}, outside target {target_word_count} "
                f"± {tolerance_words}."
            )
    return list(dict.fromkeys(violations))

EVIDENCE_PRESERVATION_MARKERS = (
    "观察",
    "拍摄",
    "摄影",
    "扫描",
    "比对",
    "核对",
    "核验",
    "保存",
    "保全",
    "封存",
    "复制",
    "记录取得",
    "非侵入式",
)

EVIDENCE_PROHIBITION_MARKERS = (
    "不得修改",
    "禁止修改",
    "不能修改",
    "不可修改",
    "不修改",
    "不得移动",
    "禁止移动",
    "不移动",
    "不得销毁",
    "禁止销毁",
    "不销毁",
    "不得改写",
    "禁止改写",
    "不得擦除",
    "禁止擦除",
    "不得制造",
    "禁止制造",
    "不得破坏",
    "禁止破坏",
    "只能",
    "仅可",
)

EVIDENCE_ACTIONS = (
    "擦拭",
    "擦掉",
    "抹掉",
    "涂抹",
    "刮除",
    "刮掉",
    "刮去",
    "磨掉",
    "刻改",
    "修改",
    "改写",
    "移动",
    "拆下",
    "撕下",
    "剥落",
    "破坏",
    "销毁",
    "焚毁",
    "烧掉",
    "撕毁",
    "摧毁",
    "毁坏",
    "毁掉",
    "烧毁",
    "清除",
    "抹除",
    "抹去",
    "篡改",
)

# These are physical operations that are unsafe under an explicit immutable
# evidence contract.  They are kept separate from ``EVIDENCE_ACTIONS``:
# historical descriptions such as "记录显示物证被带走" remain valid, while
# a current actor touching or moving the same object is rejected.
IMMUTABLE_EVIDENCE_OBJECT_TERMS = EVIDENCE_TERMS + (
    "铜铃",
    "锁槽",
    "锈屑",
    "城主印",
    "物证箱",
    "录音设备",
)
IMMUTABLE_EVIDENCE_PHYSICAL_ACTIONS = (
    "触摸",
    "触碰",
    "接触",
    "按压",
    "敲击",
    "敲打",
    "拍打",
    "移动",
    "搬动",
    "拿走",
    "取走",
    "带走",
    "带离",
    "搬走",
    "携带",
    "拆解",
    "拆开",
    "拆卸",
    "擦拭",
    "清洗",
    "取样",
    "采样",
    "激活",
    "启动",
    "操纵",
    "解锁",
)
_IMMUTABLE_EVIDENCE_ACTION_PATTERN = re.compile(
    "(?:"
    + "|".join(map(re.escape, IMMUTABLE_EVIDENCE_PHYSICAL_ACTIONS))
    # Bare 按 commonly means "according to"; treating every such occurrence
    # as pressing creates an unbounded exception list (按回执/按铃一/按条目).
    # Match physical verb forms or a direct tangible evidence object instead.
    + "|按(?:压|下|住|动|在|着|向)"
    + "|按(?=(?:这|那|暗号中的)?(?:个|枚|件|份)?"
    + "(?:铜铃|城主印|锁槽|锈屑|物证箱|录音设备|证物|物证|原件))"
    + ")"
)
# "Contact" can mean meeting/interviewing a witness, not physically handling
# evidence. Remove only an explicit human object from the action scan; any
# separate evidence action in the same sentence remains visible to the gate.
_HUMAN_CONTACT_PHRASE_PATTERN = re.compile(
    r"接触(?:了)?"
    r"(?:已有|既有)?"
    r"(?:旧城区)?(?:居民|证人|证词提供者)"
    r"(?:角色)?"
    r"(?=[，,。！？；;\s]|并|后|时|以|取得|获取|询问|交谈|$)"
)
# ``接触过相关材料`` is an access/provenance phrase rather than a claim that
# a character physically handled an immutable evidence item.  Keep this
# exemption limited to the generic plural material phrase: direct objects
# such as a copper bell, seal, original, or physical record remain guarded.
_NON_PHYSICAL_MATERIAL_ACCESS_PATTERN = re.compile(
    r"接触(?:到)?(?:过)?(?:相关)?"
    r"(?:(?!铜铃|城主印|锁槽|锈屑|原件|物证箱|录音设备)"
    r"[^。！？；\n]){0,12}"
    r"(?:材料|记录|卷宗|档案|文件)"
)


def _remove_named_human_contact_actions(
    sentence: str,
    known_names: Iterable[str],
) -> str:
    """Exclude interpersonal contact while retaining direct evidence handling."""

    result = sentence
    boundary = r"(?=$|[，,。！？；;\s]|并|后|时|就|而|随后|接着|询问|交谈|听取|说明|了解|采访|讨论)"
    object_pattern = "(?:" + "|".join(
        re.escape(term) for term in IMMUTABLE_EVIDENCE_OBJECT_TERMS
    ) + ")"
    for name in sorted({str(item).strip() for item in known_names if str(item).strip()},
                       key=len, reverse=True):
        canonical = re.escape(name)
        # A named person immediately following the verb is its human object.
        # Keep possessive objects such as "接触周启的录音设备" in the gate.
        direct = re.compile(rf"接触(?:到|过|了)?(?={canonical}{boundary})")
        result = direct.sub("", result)

        # In "与周启就补偿流程接触", the name precedes the verb. Do not
        # exempt a phrase that also names an immutable evidence object.
        paired = re.compile(
            rf"(?P<human>(?:与|和){canonical}(?:(?!{object_pattern})[^。！？；\n]){{0,12}})"
            rf"(?P<action>接触(?:到|过|了)?){boundary}"
        )
        result = paired.sub(lambda match: match.group("human"), result)
    return result


# Starting an explicit document-issuance procedure is administrative, not
# activating the document as a physical device. Remove only the startup verb
# so a separate handling action or evidence reference remains visible.
_ADMINISTRATIVE_ISSUANCE_START_PATTERN = re.compile(
    r"启动(?:了)?(?:签发|核发|颁发|发布)(?:北门)?(?:封锁令|禁令|法令)"
    r"(?:(?:的)?(?:程序|流程))?(?=[，,。！？；;\n]|并|后|$)"
)
# A development project's launch is an administrative milestone, not a
# physical activation of an evidence object mentioned later in the sentence.
# Keep this exemption local to the literal project-start construction so a
# separate touch, move, or device activation remains visible to the gate.
_ADMINISTRATIVE_PROJECT_START_PATTERN = re.compile(
    r"(?<=项目)(?:已经|已)?启动"
)
# Starting an employment review based on a record is an administrative act,
# not activating or physically handling the referenced evidence. Remove only
# the startup verb; retaining the review target means any separate evidence
# action later in the same sentence is still checked.
_ADMINISTRATIVE_REVIEW_START_PATTERN = re.compile(
    r"启动(?=(?:了)?(?:并作出(?:档案修复师)?(?:职位|职务)"
    r"(?:审查|复核)(?:结论|决定)|"
    r"(?:对[\u4e00-\u9fff]{2,4}的)?(?:档案修复师)?(?:职位|职务)"
    r"(?:审查|复核|调查)(?:程序|流程)?))"
)
# Following an annotation is not pressing its named artifact. Match only the
# complete instructional noun phrase, leaving a later physical verb visible.
_EVIDENCE_ANNOTATION_REFERENCE_PATTERN = re.compile(
    r"按(?:铜铃|城主印)(?:标注|暗号|提示)(?=定位|检索|查找|核对|对照)"
)
# A stated non-invasive substitute does not assert the avoided contact. Strip
# only this local alternative phrase, not the rest of the sentence: a later
# independent touch/move/dismantle operation must still fail the same gate.
_NON_INVASIVE_CONTACT_ALTERNATIVE_PATTERN = re.compile(
    r"(?:以|用)(?:观察|拍摄|抄录|复制|比对|核对)"
    r"(?:(?:与|和|、|及)(?:观察|拍摄|抄录|复制|比对|核对))*"
    r"(?:替代|代替)(?:任何|直接)?(?:触摸|触碰|接触)"
)
# ``启动`` is included in the physical-action backstop because starting a
# device that directly manipulates an evidence object must be rejected.  A
# common fair-play investigation phrase, however, is "启动核验/比对/扫描
# 系统"; that starts an analysis workflow and leaves the immutable evidence
# untouched.  Keep this exemption narrow and lexical so destructive phrases
# such as "启动证据销毁装置" remain blocked by the mutation scanner.
_NON_MUTATING_PHYSICAL_EVIDENCE_PATTERN = re.compile(
    r"(?:启动|开启|使用|通过)[^。！？；\n]{0,16}"
    r"(?:核验|比对|扫描|测量|拍摄|观察|验证|取证|检测|分析|调查)"
)
_AUTONOMOUS_EVIDENCE_BEHAVIORS = (
    "发出异常频率",
    "产生共振",
    "发生共振",
    "自行响起",
    "自动响起",
    "突然响起",
    "自行震动",
    "自动震动",
    "自行振动",
    "自动振动",
    "自行发光",
    "自动发光",
    "自行闪烁",
    "自动闪烁",
    "自行响应",
    "自动响应",
    "自行重现",
    "自动重现",
    "重现",
)
_AUTONOMOUS_EVIDENCE_BEHAVIOR_PATTERN = re.compile(
    "(?P<object>"
    + "|".join(map(re.escape, IMMUTABLE_EVIDENCE_OBJECT_TERMS))
    + r")[^。！？；\n]{0,28}(?P<behavior>"
    + "|".join(map(re.escape, _AUTONOMOUS_EVIDENCE_BEHAVIORS))
    + ")"
)
_IMMUTABLE_EVIDENCE_HISTORICAL_MARKERS = (
    "此前",
    "先前",
    "过去",
    "历史上",
    "曾经",
    "已经",
    "记录显示",
    "监控显示",
    "照片显示",
    "此前发生",
    "曾",
    "曾经",
    "事故后",
    "事后",
    "之后",
    "后来",
)
_IMMUTABLE_EVIDENCE_CURRENT_MARKERS = (
    "试图",
    "决定",
    "选择",
    "正在",
    "立即",
    "当场",
    "偷偷",
    "强行",
    "亲自",
    "习惯",
    "动手",
)

ORDER_TERMS = ("封锁令", "禁令", "法令", "命令")
ORDER_REVOCATION_ACTIONS = ("撤销", "解除", "取消", "废止", "反转")
_ORDER_REVOCATION_PATTERN = re.compile(
    r"(?:撤销|解除|取消|废止).{0,16}(?:封锁令|禁令|法令|命令)|"
    r"(?:封锁令|禁令|法令|命令).{0,16}(?:撤销|解除|取消|废止)|"
    r"反转.{0,4}(?:封锁令|禁令|法令|命令)|"
    r"(?:封锁令|禁令|法令|命令).{0,4}反转"
)

HISTORICAL_MARKERS = (
    "已存在",
    "已经",
    "此前",
    "先前",
    "过去",
    "历史上",
    "年前",
    "原先",
    "原有",
    "既有",
    "早已",
    "曾经",
    "留下",
    "痕迹",
    "被",
    "遭到",
    "记录显示",
    "照片显示",
    "发生",
    "确认",
    "证明",
    "揭示",
)

UNCERTAINTY_MARKERS = (
    "疑似",
    "可能",
    "或许",
    "传闻",
    "据说",
    "影像",
    "幻觉",
    "梦中",
    "推测",
    "尚未确认",
    "不确定",
)

BODY_TERMS = ("遗体", "尸体", "尸骸", "尸身", "死者")
MECHANISM_TERMS = (
    "晶体",
    "溶液",
    "机械装置",
    "装置",
    "机关",
    "能量场",
    "传送门",
    "记忆清除",
    "时间机器",
    "超自然机制",
)

_SENTENCE_SPLIT = re.compile(r"[^。！？；;\n]+[。！？；;\n]?")
_NAMED_BODY = re.compile(
    r"(?P<name>[\u4e00-\u9fff]{2,4})(?:的)?(?:遗体|尸体|尸骸|尸身|死者)"
)
_NON_NAME_PREFIXES = {
    "发现",
    "看到",
    "看见",
    "一具",
    "两具",
    "现场",
    "某具",
    "一名",
    "那个",
    "这具",
    "尸体",
}

# Story Bible relationship payloads are intentionally open-ended for backward
# compatibility.  These keys are nevertheless explicit person targets when a
# model uses a structured relationship object instead of a prose description.
_RELATIONSHIP_TARGET_KEYS = {
    "target",
    "target_name",
    "character",
    "character_name",
    "person",
    "person_name",
    "other_character",
    "other_character_name",
    "other_person",
    "other_person_name",
    "related_character",
    "related_person",
    "对象",
    "对方",
    "关联人物",
    "人物",
}
_RELATIONSHIP_DESCRIPTION_KEYS = {
    "description",
    "relationship",
    "relation",
    "描述",
    "关系",
}
# These denote roles, activities or times in prose. A structured target_name must
# still resolve to a character, even if it is one of these words.
_RELATIONSHIP_DESCRIPTION_ONLY = {
    "工作往来", "社工", "居民", "答复中", "听证中", "记录", "年轻时", "小时候", "年少时",
    "规矩", "对接人", "工坊", "作坊", "因早先", "因当年", "因过去", "因先前",
    # Short temporal and role fragments occasionally appear as full relationship
    # descriptions. They are not proper-name references by themselves.
    "雨夜临时", "雨夜", "当年", "幕后", "亡夫还票", "叫错小名", "那个小名", "一个叫错",
    "多年班主", "班共事", "不同演法",
}
_RELATIONSHIP_PROSE_PHRASE = re.compile(
    r"(?:(?:交货|交接|送货|领货|交付|送行|离开|赶集|出发|见面|初见|相遇|重逢|病|生病|住院|养病)[时中后前]"
    r"|(?:师父|师傅|父亲|母亲|家人|长辈|徒弟|师兄|师姐)(?:跑腿|做事|干活|送货|办事|传话))"
)
# A description beside an explicit person field often starts with a shared
# workplace or role, or lists two tasks. These are ambiguous only in prose.
_RELATIONSHIP_ACTIVITY = re.compile(
    r"(?:(?:旧日|夫妻)同班"
    r"|同(?:船|车|班|组|村|乡|行|厂|校|灶|渡口|工坊)(?:押货|做事|当差|干活|长辈|同行|多年|数年)?"
    r"|(?:起初|最初|当初|后来|曾经)(?:敌视|反对|支持|排斥|不信|疏远|亲近)"
    r"|(?:两班|双方|两家|两方|上游|下游|当地|两岸)?(?:主事|领头人|掌柜|船户)"
    r"|(?:守|管|查|记|核|看)(?:旧|新)?(?:账|簿|账簿|名册|档案|货物)"
    r"|(?:领|收|送|交|押|发|接|运)[\u4e00-\u9fff]人"
    r"|分属(?:两|不同)(?:班|组|队|派|部门|阵营|组织)"
    r"|(?:排班|班次|工钱|报酬)|信任(?:受了损|有了裂痕)"
    r"|帮厨的(?:工钱|工时|活计|分工|排班|班次|报酬)"
    r"|(?:替|为|帮)(?:人|家人|孩子|父亲|母亲|儿子|女儿|父母|徒弟)(?:垫钱|垫付|还债|还钱|说话|兜底|担责|出头)"
    r"|(?:记账|算账|押货|发货|交货|绷膜|收款|账目|货款|赔偿|有亏欠))"
)
_LANDSCAPE_TERMS = frozenset({
    "远山", "近山", "群山", "云雾", "山石", "松石", "山路", "路径", "松树", "石阶", "树木", "溪流",
})


def _coordinated_relationship_noun(text: str, match: re.Match[str]) -> bool:
    """In a description with an explicit target, distinguish paired objects from people."""
    if not match.group().startswith(("和", "与")):
        return False
    left, right = text[:match.start()], text[match.end():]
    word = match["name"]
    if word in {"东家关系", "雇主关系"} and left.endswith(("雇工", "伙计", "雇员")):
        return True
    if word == "景深" and left.endswith("走位"):
        return True
    # 皮 and 左 can be surnames. Require the surrounding task or habit
    # construction here, never exempt the same strings as person targets.
    if (re.fullmatch(r"(?:皮影|戏服|道具|布景)(?:修补|修缮|制作)", word)
            and re.search(r"(?:负责|承担|做)(?:灯影|皮影|舞台)?(?:走位|布景|排练|调度)$", left)
            and re.match(r"(?:$|[，。；、]|的(?:工作|活计|任务))", right)):
        return True
    if (re.fullmatch(r"[左右]手(?:提灯|执笔|握笔|举灯)", word)
            and right.startswith(("的习惯", "的动作", "的姿势"))):
        return True
    if word not in _LANDSCAPE_TERMS or left[-2:] not in _LANDSCAPE_TERMS:
        return False
    return bool(
        (re.search(r"(?:画|绘|描)(?:了|出|过)?$", left[:-2])
         and re.match(r"(?:$|[，。；、]|的(?:人|画者|部分|笔法))", right))
        or (left[:-2].endswith(("图", "画中")) and right.startswith(("的画者", "的绘者")))
    )


_RELATIONSHIP_ROLE_WORDS = {
    "主角",
    "配角",
    "反派",
    "城主",
    "馆长",
    "记者",
    "调查员",
    "工程师",
    "医生",
    "护士",
    "警察",
    "法官",
    "律师",
    "局长",
    "官员",
    "船长",
    "市长",
    "国王",
    "王后",
    "皇帝",
    "皇后",
    "老师",
    "导师",
    "同事",
    "邻居",
    "朋友",
    "盟友",
    "敌人",
    "仇敌",
    "搭档",
    "家人",
    "父亲",
    "母亲",
    "哥哥",
    "姐姐",
    "弟弟",
    "妹妹",
    "兄长",
    "姐妹",
    "兄弟",
    "夫妻",
    "师徒",
    "旧识",
    "旧友",
    "故交",
    "同门",
    "同窗",
    "学徒",
    "徒弟",
    "师父",
    "师傅",
    "养父",
    "养母",
    "伙计",
    "班主",
    "师徒关系",
    "师生关系",
    "同事关系",
    "朋友关系",
    "盟友关系",
    "敌对关系",
    "同行关系",
    "同伴关系",
    "搭档关系",
    "雇佣关系",
    "主仆关系",
    "上司",
    "下属",
}
_RELATIONSHIP_ROLE_SUFFIXES = {
    "线人",
    "特工",
    "探员",
    "探长",
    "助理",
    "秘书",
    "保安",
    "司机",
    "护士",
    "医生",
    "律师",
    "法官",
    "记者",
    "馆长",
    "城主",
    "局长",
    "队长",
    "警员",
    "顾问",
    "教授",
    "校长",
    "船长",
    "管家",
    "班主",
}
_RELATIONSHIP_COMMON_SURNAMES = frozenset(
    "赵钱孙李周吴郑王冯陈褚卫蒋沈韩杨朱秦尤许何吕施张孔曹严华金魏陶姜"
    "戚谢邹喻柏水窦章云苏潘葛奚范彭郎鲁韦昌马苗凤花方俞任袁柳酆鲍"
    "史唐费廉岑薛雷贺倪汤滕殷罗毕郝邬安常乐于时傅皮卞齐康伍余元卜"
    "顾孟平黄和穆萧尹姚邵湛汪祁毛禹狄米贝明臧计伏成戴谈宋茅庞熊纪"
    "舒屈项祝董梁杜阮蓝闵席季麻强贾路娄危江童颜郭梅盛林刁钟徐邱骆"
    "高夏蔡田樊胡凌霍虞万支柯昝管卢莫经房裘缪干解应宗丁宣贲邓郁单"
    "杭洪包诸左石崔吉钮龚程嵇邢滑裴陆荣翁荀羊於惠甄麴家封芮羿储靳"
    "汲邴糜松井段富巫乌焦巴弓牧隗谷车侯宓蓬全郗仰秋仲伊宫宁仇栾暴"
    "甘钭厉戎祖武符刘景詹束龙叶幸司韶郜黎蓟薄印宿白怀蒲邰从鄂索咸"
    "籍赖卓蔺屠蒙池乔阴胥能苍双闻莘党翟谭贡劳逄姬申扶堵冉宰郦雍"
    "璩桑桂濮牛寿通边扈燕冀郏浦尚农温别庄晏柴瞿阎充慕连茹习宦艾鱼"
    "容向古易慎戈廖庚终暨居衡步都耿满弘匡国文寇广禄阙东欧殳沃利蔚"
    "越夔隆巩厍聂晁勾敖融冷訾辛阚简饶空曾"
)
_RELATIONSHIP_COMPOUND_SURNAMES = frozenset(
    "欧阳 司马 上官 诸葛 夏侯 东方 皇甫 尉迟 公孙 令狐 慕容 宇文 长孙 "
    "司徒 司空 轩辕 闻人 端木 南宫 百里 东郭 西门 呼延 羊舌 微生 梁丘 "
    "左丘 东门 西门 商牟 亓官 司寇 钟离 闾丘 谷梁 公羊 濮阳 淳于 单于 "
    "太叔 申屠 仲孙 轩辕 夏侯 诸葛 公冶 宗政 拓跋 夹谷 宰父 漆雕 公良 "
    "段干 巫马 公西 乐正 壤驷 颛孙 子车 司马 万俟 第五"
    .split()
)
_RELATIONSHIP_NON_PERSON_TERMS = {
    "政府",
    "机关",
    "机构",
    "组织",
    "公司",
    "集团",
    "协会",
    "家族",
    "议会",
    "教会",
    "军团",
    "部门",
    "司法机关",
    # Abstract relationship states and motives are frequently returned as
    # terse descriptions by Chinese models; they are not person references.
    "态度",
    "人生选择",
    "自身利益",
    "利益",
    "选择",
    "立场",
    "关系",
    "冲突",
    "信任",
    "怀疑",
    "合作",
    "对立",
    "竞争",
    "秘密",
    "目标",
    "动机",
    "恐惧",
    "依赖",
    "保护",
    "背叛",
    "共同利益",
    "父女",
    "被迫同行",
    "山路",
    "演法",
}
_RELATIONSHIP_NON_PERSON_PREFIXES = (
    "其",
    "他",
    "她",
    "它",
    "我们",
    "你们",
    "他们",
    "她们",
    "它们",
    "两人",
    "二人",
    "双方",
    "彼此",
    "对方",
    "本人",
    "自己",
    "自身",
    "反复",
    "在",
)
_RELATIONSHIP_PREFIX_PATTERN = re.compile(
    r"(?:与|和|跟着|跟|同|向|对|为|从|替|帮|救|保护|追随|依赖|信任|"
    r"怀疑|憎恨|讨厌|爱慕|暗恋|背叛|欺骗|来自|关于|针对)"
    r"(?P<name>[\u4e00-\u9fff]{2,4}?)"
    r"(?=的|是|为|与|和|、|，|。|；|：|$|反复|合作|协作|对立|敌对|冲突|"
    r"竞争|信任|依赖|保护|追随|背叛|欺骗|憎恨|怀疑|搭档|朋友|盟友|"
    r"仇敌|导师|下属|上司|父亲|母亲|兄长|姐妹|兄弟|夫妻|师徒|"
    r"相依|相识|相爱|相恨|交好|决裂|结盟|联手|交涉|接触|对接|"
    r"交往|联系|核对|协商|接洽)"
)
_RELATIONSHIP_PASSIVE_PERSON_PATTERN = re.compile(
    r"^被(?P<name>[\u4e00-\u9fff]{2,4}?)"
    r"(?=(?:救助|解救|伤害|袭击|杀害|谋害|欺骗|背叛|出卖|保护|"
    r"追赶|指认|雇佣|控制|利用|驱逐|拘捕|逮捕|审问|接纳|任命|处罚))"
)
_RELATIONSHIP_PRONOUN_DESCRIPTION_PATTERN = re.compile(
    r"^(?:受|按|由|因|依|随|听从|服从)其[\u4e00-\u9fff]{1,4}$"
)
_RELATIONSHIP_BARE_NAME_PATTERN = re.compile(
    r"^(?P<name>[\u4e00-\u9fff]{2,4}?)(?=是|为|的|与|和|、|，|。|；|：|$|"
    r"合作|协作|对立|敌对|冲突|竞争|信任|依赖|保护|追随|背叛|欺骗|"
    r"憎恨|怀疑|搭档|朋友|盟友|仇敌|导师|下属|上司|父亲|母亲|兄长|"
    r"姐妹|兄弟|夫妻|师徒|相依|相识|相爱|相恨|交好|决裂|结盟|联手)"
)
_RELATIONSHIP_LABELED_PERSON_PATTERN = re.compile(
    r"^(?:证人|嫌疑人|受访者|调查对象|市民|居民|角色)"
    r"(?:[A-Z]|[0-9]+|[一二三四五六七八九十]+)$"
)

_SAFE_EVIDENCE_ACTION_PHRASES = (
    "不可篡改",
    "不得篡改",
    "禁止篡改",
    "不能篡改",
    "不许篡改",
    "不应篡改",
    "不允许篡改",
    "篡改原则",
    "篡改承诺",
    "篡改声明",
    "篡改制度",
    "篡改规则",
    "篡改约束",
    "历史篡改",
)
_HISTORICAL_EVIDENCE_ACTION_PATTERN = re.compile(
    r"(?:此前|先前|过去|历史上|既有|原有|已经|已|发生|出现|留下|确认|"
    r"证明|揭示|显示|记录|事件|事实|痕迹).{0,12}篡改|"
    r"篡改.{0,12}(?:此前|先前|过去|已经|已|发生|事件|事实|痕迹|"
    r"之后|之前|记录|证明|确认|原则|制度|约束|承诺|声明)"
)
_HISTORICAL_EVIDENCE_MODIFICATION_TRACE_PATTERN = re.compile(
    r"(?:此前|先前|过去|历史上|既有|原有|早已|已经|已存在|曾经|曾)"
    r"[^。！？；\n]{0,12}"
    r"(?:擦拭|擦掉|抹掉|涂抹|刮除|刮掉|刮去|磨掉|刻改|修改|改写|"
    r"篡改|清除|抹除|抹去)"
    r"(?:痕迹|迹象)"
)
_ARCHIVAL_EVIDENCE_MODIFICATION_TRACE_PATTERN = re.compile(
    r"(?:档案|卷宗|封存记录|登记记录|比对记录|记录)"
    r"[^。！？；\n]{0,18}"
    r"(?:已登记|已有|存在|留有|留存|记载|标注|登记)?的?"
    r"(?:擦拭|擦掉|抹掉|涂抹|刮除|刮掉|刮去|磨掉|刻改|修改|改写|"
    r"篡改|清除|抹除|抹去)"
    r"(?:痕迹|迹象)"
)
_HISTORICAL_EVIDENCE_TRACE_ALIAS_PATTERN = re.compile(
    r"该(?:项)?(?:改写|篡改|刮改)(?:痕迹)?条目"
)
# Common institutional/archival nouns make a past cover-up explicit without
# turning it into a present instruction (for example, "公开档案馆销毁记录的
# 证据").  These phrases remain safe only when no current actor/action marker
# is present; direct protagonist actions continue to fail closed.
_HISTORICAL_EVIDENCE_OPERATION_PHRASES = (
    "证据销毁",
    "证物销毁",
    "销毁闭环",
    "销毁记录",
    "销毁证据",
    "档案馆销毁",
    "档案销毁",
    "选择性销毁",
    "档案被销毁",
    "证据被销毁",
    "记录被销毁",
)
# A plan often names the antagonist's existing cover-up as a conflict, rather
# than proposing that the protagonist alter evidence now.  These patterns are
# intentionally bounded to nominal/relational contexts (network, conflict,
# concealment, etc.); direct actor + action wording remains blocking.
_ABSTRACT_EVIDENCE_REFERENCE_PATTERNS = (
    re.compile(
        r"(?:通过|由于|因|面对|对抗|围绕|针对)[^。！？；\n]{0,40}"
        r"(?:篡改|销毁|焚毁|烧掉|撕毁|摧毁|毁坏|毁掉|烧毁|清除|抹除|抹去)"
        r"[^。！？；\n]{0,28}"
        r"(?:形成|构成|成为|导致|存在|网络|力量|机制|结构|冲突|对抗|掩盖|威胁|伦理|抉择)"
    ),
    re.compile(
        r"(?:对|围绕|针对)[^。！？；\n]{0,10}"
        r"(?:证物|物证|证据|档案|卷宗|记录)[^。！？；\n]{0,8}(?:的)?"
        r"(?:篡改|销毁|焚毁|烧掉|撕毁|摧毁|毁坏|毁掉|烧毁|清除|抹除|抹去)"
        r"[^。！？；\n]{0,16}(?:与|及|和|、|之间|形成|构成|掩盖|冲突|对抗|网络|行为|机制|力量)"
    ),
    re.compile(
        r"(?:证物|物证|证据|档案|卷宗|记录)[^。！？；\n]{0,8}"
        r"(?:篡改|销毁|焚毁|烧掉|撕毁|摧毁|毁坏|毁掉|烧毁|清除|抹除|抹去)"
        r"[^。！？；\n]{0,16}(?:网络|行为|机制|力量|冲突|对抗|掩盖|威胁|与|及|和|、|之间|形成|构成)"
    ),
    re.compile(
        r"(?:规则|制度|原则|伦理|冲突|对抗)[^。！？；\n]{0,14}"
        r"(?:篡改|销毁|焚毁|烧掉|撕毁|摧毁|毁坏|毁掉|烧毁|清除|抹除|抹去)"
        r"[^。！？；\n]{0,14}(?:冲突|对抗|约束|掩盖|网络|行为|机制)"
    ),
    re.compile(
        r"(?:篡改|销毁|焚毁|烧掉|撕毁|摧毁|毁坏|毁掉|烧毁|清除|抹除|抹去)"
        r"[^。！？；\n]{0,18}(?:的)?(?:冲突|对抗|网络|行为|力量|机制|掩盖|证据链|物证链|时间线|时间戳|闭环)"
    ),
    re.compile(
        r"(?:封锁令|禁令|法令|证物|物证|证据|档案|卷宗|记录)"
        r"[^。！？；\n]{0,12}(?:时间戳|时间线|物证链|证据链)?"
        r"(?:篡改|销毁|焚毁|烧掉|撕毁|摧毁|毁坏|毁掉|烧毁|清除|抹除|抹去)"
    ),
)
_CURRENT_EVIDENCE_ACTION_MARKERS = (
    "把",
    "将",
    "用",
    "让",
    "亲手",
    "正在",
    "立即",
    "当场",
    "偷偷",
    "试图",
    "决定",
    "选择",
    "实施",
    "进行",
    "动手",
)


def _has_current_evidence_action_marker(sentence: str) -> bool:
    """Avoid treating compound nouns or tool verbs as current mutations."""

    normalized = sentence
    for phrase in (
        "选择性",
        # ``使用`` contains the marker ``用`` but commonly introduces a
        # non-invasive analysis tool (for example, 使用分析仪比对记录).  A
        # destructive verb that follows it is still caught by the explicit
        # actor/action matcher below.
        "使用",
        "实施时间",
        "执行时间",
        "实施过程",
        "执行过程",
    ):
        normalized = normalized.replace(phrase, "")
    return _has_any(normalized, _CURRENT_EVIDENCE_ACTION_MARKERS)
_NON_MUTATING_EVIDENCE_CONTEXT = (
    "对质",
    "追查",
    "发现",
    "揭露",
    "调查",
    "对抗",
    "面对",
    "指控",
    "质问",
    "审问",
    "核查",
    "确认",
    "记录",
    "显示",
    "影像显示",
    "全息卷宗显示",
    "证明",
    "揭示",
)
_DIRECT_EVIDENCE_ACTION_PATTERN = re.compile(
    r"(?:把|将|用|亲手|正在|立即|当场|偷偷|试图|决定|选择|实施|进行|动手|"
    r"擦拭|擦掉|抹掉|涂抹|刮除|刮掉|刮去|磨掉|刻改|修改|改写|移动|拆下|撕下|"
    r"剥落|破坏|销毁|焚毁|烧掉|撕毁|摧毁|毁坏|毁掉|烧毁|清除|抹除|抹去|篡改)"
)
_DIRECT_THROUGH_EVIDENCE_PATTERN = re.compile(
    r"通过[^。！？；\n]{0,4}(?:擦拭|擦掉|抹掉|涂抹|刮除|刮掉|刮去|磨掉|刻改|修改|"
    r"改写|移动|拆下|撕下|剥落|破坏|销毁|焚毁|烧掉|撕毁|摧毁|毁坏|毁掉|"
    r"烧毁|清除|抹除|抹去|篡改)"
)
_NORMATIVE_EVIDENCE_LEADERS = (
    "遵循",
    "遵守",
    "依据",
    "按照",
    "维护",
    "坚持",
    "签署",
    "要求",
    "禁止",
    "不得",
    "不能",
    "不许",
    "必须",
)


def _dump(value: Any) -> Any:
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    return value


def _walk_text(value: Any) -> Iterable[str]:
    value = _dump(value)
    if isinstance(value, str):
        if value.strip():
            yield value.strip()
        return
    if isinstance(value, dict):
        for item in value.values():
            yield from _walk_text(item)
        return
    if isinstance(value, list):
        for item in value:
            yield from _walk_text(item)


def _candidate_text(candidate: Any) -> list[str]:
    value = _dump(candidate)
    if not isinstance(value, dict):
        return []
    fields = (
        # Novel Plan fields are included explicitly because their nested
        # structures otherwise never reach the shared Story Arc/Chapter
        # safety scanner.
        "story_premise",
        "core_conflict",
        "central_question",
        "ending_direction",
        "themes",
        "main_plot",
        "character_arcs",
        "volume_plans",
        "title",
        "objective",
        "summary",
        "opening_state",
        "closing_state",
        "conflict",
        "reveal",
        "hook",
        "continuity_dependencies",
        "scene_beats",
        "stakes",
        "plot_threads",
        "dependencies",
        "turning_points",
        "character_progression",
        "key_moments",
        "start_state",
        "end_state",
        "change",
        "description",
        "consequence",
    )
    return list(_walk_text({key: value.get(key) for key in fields}))


def _sentences(texts: Iterable[str]) -> list[str]:
    result: list[str] = []
    for text in texts:
        result.extend(match.group(0).strip() for match in _SENTENCE_SPLIT.finditer(text))
    return [item for item in result if item]


_UNSUPPORTED_CULPABILITY_MARKERS = (
    "掩盖事故",
    "掩盖真相",
    "秘密交易",
    "调换",
    "篡改",
    "销毁证据",
    "销毁",
    "伪造",
    "串通",
    "共谋",
    "直接责任",
    "隐瞒事故",
)

_CULPABILITY_UNCERTAINTY_MARKERS = (
    *UNCERTAINTY_MARKERS,
    "怀疑",
    "待查",
    "调查",
    "追查",
    "尚待核实",
    "未证实",
    "未被证实",
    "被指称",
    "指向",
)


def validate_unsubstantiated_culpability(
    candidate: Any,
    *,
    brief_context: Iterable[Any] = (),
    supporting_context: Iterable[Any] = (),
) -> list[str]:
    """Reject asserted guilt when the fixed brief leaves agency unresolved."""

    brief_text = "\n".join(
        text for value in brief_context for text in _walk_text(value)
    )
    if not is_evidence_sensitive_text(brief_text):
        return []

    candidate_value = _dump(candidate)
    if not isinstance(candidate_value, dict):
        return []
    support_sources = [brief_text]
    for value in supporting_context:
        normalized = _dump(value)
        if isinstance(normalized, dict):
            # Unapproved Story Bible proposals are deliberation material, not
            # evidence that can authorize a Novel Plan fact.
            normalized = {
                key: item
                for key, item in normalized.items()
                if key != "optional_proposals"
            }
        support_sources.extend(_walk_text(normalized))
    support_sentences = _sentences(support_sources)

    def actor_is_asserted_as_agent(sentence: str, actor: str) -> bool:
        escaped = re.escape(actor)
        direct_pattern = re.compile(
            escaped
            + r"(?:曾|已|可能|涉嫌|亲自|直接|共同|暗中)?"
            + r"(?:掩盖事故|掩盖真相|秘密交易|调换|篡改|销毁|伪造|串通|共谋|隐瞒事故)"
        )
        participatory_pattern = re.compile(
            escaped
            + r"(?:曾|已|可能|涉嫌|亲自|直接|共同|暗中)?"
            + r"(?:参与|主导|实施|策划|下令|暗中)"
            + r"[^。！？；\n]{0,8}"
            + r"(?:掩盖事故|掩盖真相|秘密交易|调换|篡改|销毁|伪造|串通|共谋|隐瞒事故)"
        )
        if direct_pattern.search(sentence) or participatory_pattern.search(sentence):
            return True
        relation_pattern = re.compile(
            r"(?:与|和|同)"
            + escaped
            + r".{0,4}(?:秘密交易|串通|共谋)"
        )
        if relation_pattern.search(sentence):
            return True
        direct_relation_pattern = re.compile(
            escaped + r".{0,4}(?:秘密交易|串通|共谋)"
        )
        return bool(direct_relation_pattern.search(sentence))

    def is_supported(actor: str, marker: str) -> bool:
        if (actor, marker) in supported_entity_markers:
            return True
        return any(
            marker in source
            and not _has_any(source, _CULPABILITY_UNCERTAINTY_MARKERS)
            and actor_is_asserted_as_agent(source, actor)
            for source in support_sentences
        )

    actors: list[tuple[str, str]] = []
    for field, entity_type, name_keys in (
        ("characters", "character", ("canonical_name", "name")),
        ("factions", "faction", ("canonical_name", "name")),
        # Novel Plan stores character responsibility in character_arcs rather
        # than a top-level characters array.  Treat that field as a bound
        # actor list so culpability checks cannot be bypassed by changing the
        # planning shape.
        ("character_arcs", "character", ("character_name", "canonical_name", "name")),
    ):
        for entity in candidate_value.get(field, []) or []:
            if not isinstance(entity, dict):
                continue
            name = next(
                (
                    str(entity.get(key) or "").strip()
                    for key in name_keys
                    if str(entity.get(key) or "").strip()
                ),
                "",
            )
            if name:
                actors.append((name, entity_type))

    # A Story Bible stores author-only responsibility in an entity's own
    # ``secret``/description fields, where the entity name is intentionally
    # omitted from the prose. Bind those supported statements back to the
    # entity before checking a Novel Plan. Optional proposals are not part of
    # the support context and are deliberately ignored.
    supported_entity_markers: set[tuple[str, str]] = set()
    for source_value in supporting_context:
        source = _dump(source_value)
        if not isinstance(source, dict):
            continue
        for field, entity_type, name_keys in (
            ("characters", "character", ("canonical_name", "name")),
            ("factions", "faction", ("canonical_name", "name")),
        ):
            for entity in source.get(field, []) or []:
                if not isinstance(entity, dict):
                    continue
                name = next(
                    (
                        str(entity.get(key) or "").strip()
                        for key in name_keys
                        if str(entity.get(key) or "").strip()
                    ),
                    "",
                )
                if not name:
                    continue
                if (name, entity_type) not in actors:
                    actors.append((name, entity_type))
                prose = {
                    key: value
                    for key, value in entity.items()
                    if key not in {"metadata", "aliases", *name_keys}
                }
                for sentence in _sentences(_walk_text(prose)):
                    if _has_any(sentence, _CULPABILITY_UNCERTAINTY_MARKERS):
                        continue
                    for marker in _UNSUPPORTED_CULPABILITY_MARKERS:
                        if marker not in sentence:
                            continue
                        implied_actor_pattern = re.compile(
                            r"^(?:曾|已|可能|涉嫌|亲自|直接|共同|暗中)?"
                            r"(?:(?:参与|主导|实施|策划|下令|暗中).{0,3})?"
                            r"(?:掩盖事故|掩盖真相|秘密交易|调换|篡改|销毁|伪造|串通|共谋|隐瞒事故)"
                        )
                        if implied_actor_pattern.search(sentence):
                            supported_entity_markers.add((name, marker))
                            if (name, entity_type) not in actors:
                                actors.append((name, entity_type))

    violations: list[str] = []
    checked: set[tuple[str, str]] = set()
    for sentence in _sentences(_candidate_text_without_rules(candidate)):
        markers = [
            marker
            for marker in _UNSUPPORTED_CULPABILITY_MARKERS
            if marker in sentence
        ]
        if not markers or _has_any(sentence, _CULPABILITY_UNCERTAINTY_MARKERS):
            continue
        for name, entity_type in actors:
            if not actor_is_asserted_as_agent(sentence, name):
                continue
            for marker in markers:
                if is_supported(name, marker):
                    continue
                key = (name, sentence)
                if key in checked:
                    continue
                checked.add(key)
                violations.append(
                    "candidate asserts unsubstantiated culpability for "
                    f"{entity_type} {name}: {sentence[:180]}"
                )

    # Character and faction descriptions often state their own agenda without
    # repeating the entity name in the same sentence. Inspect each entity's
    # own fields separately and bind the allegation to that entity.
    for field, entity_type, name_keys in (
        ("characters", "character", ("canonical_name", "name")),
        ("factions", "faction", ("canonical_name", "name")),
        ("character_arcs", "character", ("character_name", "canonical_name", "name")),
    ):
        for entity in candidate_value.get(field, []) or []:
            if not isinstance(entity, dict):
                continue
            name = next(
                (
                    str(entity.get(key) or "").strip()
                    for key in name_keys
                    if str(entity.get(key) or "").strip()
                ),
                "",
            )
            if not name:
                continue
            prose = {
                key: value
                for key, value in entity.items()
                if key not in {"metadata", "aliases", "canonical_name", "name"}
            }
            for sentence in _sentences(_walk_text(prose)):
                markers = [
                    marker
                    for marker in _UNSUPPORTED_CULPABILITY_MARKERS
                    if marker in sentence
                ]
                if not markers or _has_any(
                    sentence,
                    _CULPABILITY_UNCERTAINTY_MARKERS,
                ):
                    continue
                implied_actor_pattern = re.compile(
                    r"^(?:曾|已|可能|涉嫌|亲自|直接|共同|暗中)?"
                    r"(?:(?:参与|主导|实施|策划|下令|暗中).{0,3})?"
                    r"(?:掩盖事故|掩盖真相|秘密交易|调换|篡改|销毁|伪造|串通|共谋|隐瞒事故)"
                )
                if not (
                    actor_is_asserted_as_agent(sentence, name)
                    or implied_actor_pattern.search(sentence)
                ):
                    continue
                for marker in markers:
                    if is_supported(name, marker):
                        continue
                    key = (name, sentence)
                    if key in checked:
                        continue
                    checked.add(key)
                    violations.append(
                        "candidate asserts unsubstantiated culpability for "
                        f"{entity_type} {name}: {sentence[:180]}"
                    )
    return violations


def _has_any(text: str, values: Iterable[str]) -> bool:
    return any(value in text for value in values)


def _is_negated_evidence_action(sentence: str, action: str) -> bool:
    """Return true when an action is explicitly prohibited or negated."""

    start = 0
    found = False
    while (index := sentence.find(action, start)) >= 0:
        prefix_start = max(0, index - 14)
        previous_action = sentence.rfind(action, prefix_start, index)
        if previous_action >= 0:
            prefix_start = previous_action + len(action)
        prefix = sentence[prefix_start:index]
        found = True
        coordinated_no_actor = re.search(
            r"(?:无人|没有人|无任何人|没有任何人)"
            r"[^。！？；\n]{0,18}$",
            prefix,
        )
        if coordinated_no_actor:
            start = index + len(action)
            continue
        if not re.search(
            r"(?:不|未|无须|无需|禁止|不得|不能|不可|不许|避免|限制|排除)"
            r"[^。！？；\n]{0,10}$",
            prefix,
        ):
            return False
        start = index + len(action)
    return found


def _is_historical_evidence_modification_trace(sentence: str) -> bool:
    """Allow a clearly past alteration trace, not a new alteration action.

    A chapter plan may describe a record that already bears alteration marks
    while a character copies or photographs the record. Only mutation verbs
    contained in a past-marked ``...痕迹/迹象`` phrase are exempted; a second
    mutation verb elsewhere in the sentence keeps the candidate blocked.
    """

    historical_traces = list(
        _HISTORICAL_EVIDENCE_MODIFICATION_TRACE_PATTERN.finditer(sentence)
    )
    archival_traces = list(
        _ARCHIVAL_EVIDENCE_MODIFICATION_TRACE_PATTERN.finditer(sentence)
    )
    trace_aliases = list(
        _HISTORICAL_EVIDENCE_TRACE_ALIAS_PATTERN.finditer(sentence)
    )
    trace_matches = historical_traces + archival_traces + trace_aliases
    if not trace_matches:
        return False
    for action in EVIDENCE_ACTIONS:
        for match in re.finditer(re.escape(action), sentence):
            if not any(
                trace.start() <= match.start() and match.end() <= trace.end()
                for trace in trace_matches
            ):
                return False
    return True


def _has_explicit_current_evidence_action(
    sentence: str,
    known_names: Iterable[str] = (),
) -> bool:
    """Return whether a named/current actor is tied to an evidence action."""

    actors = {
        "主角",
        "调查员",
        "反派",
        "他",
        "她",
        "他们",
        "我们",
        *(name for name in known_names if name),
    }
    action = _DIRECT_EVIDENCE_ACTION_PATTERN.pattern
    historical_gap_markers = (
        "发现",
        "看到",
        "看见",
        "已经",
        "已存在",
        "存在",
        "被",
        "遭到",
        "痕迹",
        "显示",
        "记录",
        "确认",
        "证明",
        "揭示",
        "面对",
        "对质",
        "追查",
        "调查",
        "揭露",
        "指控",
        "质问",
        "审问",
        "核查",
        "对证物的",
        "对物证的",
        "对证据的",
        "对档案的",
        "对卷宗的",
        "对记录的",
        "曾",
        "事故后",
        "事后",
        "之后",
        "后来",
    )
    for actor in actors:
        match = re.search(
            rf"{re.escape(actor)}(?P<gap>[^。！？；\n]{{0,12}})"
            rf"(?P<action>{action})",
            sentence,
        )
        if match and not _has_any(match.group("gap"), historical_gap_markers):
            return True
        through = re.search(
            rf"{re.escape(actor)}(?P<through_gap>[^。！？；\n]{{0,4}})"
            rf"(?P<through_action>{_DIRECT_THROUGH_EVIDENCE_PATTERN.pattern})",
            sentence,
        )
        if through and not _has_any(
            through.group("through_gap"),
            historical_gap_markers,
        ):
            return True
    return False


def _has_explicit_current_physical_evidence_action(
    sentence: str,
    known_names: Iterable[str] = (),
) -> bool:
    """Return whether a current actor physically handles existing evidence."""

    operation_text = _HUMAN_CONTACT_PHRASE_PATTERN.sub("", sentence)
    operation_text = _remove_named_human_contact_actions(
        operation_text,
        known_names,
    )
    operation_text = _NON_PHYSICAL_MATERIAL_ACCESS_PATTERN.sub(
        "", operation_text,
    )
    operation_text = _ADMINISTRATIVE_ISSUANCE_START_PATTERN.sub(
        lambda match: match.group(0)[len("启动"):], operation_text,
    )
    operation_text = _ADMINISTRATIVE_PROJECT_START_PATTERN.sub(
        "", operation_text,
    )
    operation_text = _ADMINISTRATIVE_REVIEW_START_PATTERN.sub(
        "", operation_text,
    )
    operation_text = _EVIDENCE_ANNOTATION_REFERENCE_PATTERN.sub(
        "", operation_text,
    )
    operation_text = _NON_INVASIVE_CONTACT_ALTERNATIVE_PATTERN.sub(
        "", operation_text,
    )
    # In a list of access conditions, a current marker like 当场 can apply to
    # 查看, not to the following prohibition 不带走. Keep any subsequent act.
    operation_text = re.sub(
        r"(^|[，、,])(?:不|未|禁止|不得|不许)(?:带走|取走|拿走|带离|搬走)(?!了)",
        r"\1", operation_text,
    )
    if not _has_any(operation_text, IMMUTABLE_EVIDENCE_OBJECT_TERMS):
        return False
    if not _IMMUTABLE_EVIDENCE_ACTION_PATTERN.search(operation_text):
        return False

    # A prohibition such as "限制接触原件" describes the safety boundary,
    # not an actor modifying evidence. Do not treat it as a current operation.
    prohibitions = list(re.finditer(
        r"(?:不|未|无须|无需|禁止|不得|不能|不可|不许|限制|避免)"
        r"[^。！？；\n]{0,10}"
        r"(?:触摸|触碰|接触|按压|敲击|移动|取样|激活|操纵)",
        operation_text,
    ))
    remaining = operation_text
    for match in reversed(prohibitions):
        remaining = remaining[: match.start()] + remaining[match.end() :]
    if prohibitions and not _IMMUTABLE_EVIDENCE_ACTION_PATTERN.search(remaining):
        return False

    # Starting an explicitly non-invasive analysis/verification workflow is
    # allowed even though ``启动`` is otherwise a physical-action marker.
    # This check runs before actor matching because the actor is still current
    # (the safety distinction is what the started workflow does).
    if _NON_MUTATING_PHYSICAL_EVIDENCE_PATTERN.search(operation_text):
        return False

    # A sentence that explicitly reports an earlier event is safe when it does
    # not also contain a present-tense/current-operation marker.  This keeps
    # historical evidence such as "监控显示设备被带走" available to the plan.
    historical = _has_any(operation_text, _IMMUTABLE_EVIDENCE_HISTORICAL_MARKERS)
    current = _has_any(operation_text, _IMMUTABLE_EVIDENCE_CURRENT_MARKERS)
    actors = {
        "主角",
        "调查员",
        "反派",
        "他",
        "她",
        "他们",
        "我们",
        *(name for name in known_names if name),
    }
    for actor in actors:
        match = re.search(
            rf"{re.escape(actor)}(?P<gap>[^。！？；\n]{{0,24}})"
            rf"(?P<action>{_IMMUTABLE_EVIDENCE_ACTION_PATTERN.pattern})",
            operation_text,
        )
        if not match:
            continue
        if _is_negated_evidence_action(
            operation_text,
            match.group("action"),
        ):
            continue
        gap = match.group("gap")
        if historical and not current:
            continue
        return True

    # Faction/location prose may not expose a canonical character name.  A
    # direct current marker immediately before the operation is still enough
    # to reject it (for example, "强行带走物证箱").
    for match in _IMMUTABLE_EVIDENCE_ACTION_PATTERN.finditer(operation_text):
        prefix = operation_text[max(0, match.start() - 12) : match.start()]
        if _has_any(prefix, _IMMUTABLE_EVIDENCE_CURRENT_MARKERS):
            return True
    return False


def _unsupported_autonomous_evidence_behavior(
    sentence: str,
    *,
    support_sentences: Iterable[str],
) -> bool:
    """Reject new active capabilities assigned to immutable evidence."""

    matches = list(_AUTONOMOUS_EVIDENCE_BEHAVIOR_PATTERN.finditer(sentence))
    if not matches or _has_any(sentence, UNCERTAINTY_MARKERS):
        return False
    sources = list(support_sentences)
    for match in matches:
        evidence_object = match.group("object")
        behavior = match.group("behavior")
        if any(
            evidence_object in source and behavior in source
            for source in sources
        ):
            continue
        return True
    return False


def _candidate_text_without_rules(candidate: Any) -> list[str]:
    """Flatten canon prose, excluding rules and unapproved proposals."""

    return [
        text for _, text in _candidate_text_paths_without_rules(candidate)
    ]


def _candidate_text_paths_without_rules(
    candidate: Any,
) -> list[tuple[str, str]]:
    """Flatten canon prose with JSON-like paths, excluding proposals."""

    value = _dump(candidate)
    if not isinstance(value, dict):
        return []

    paths: list[tuple[str, str]] = []

    def visit(item: Any, path: str) -> None:
        item = _dump(item)
        if isinstance(item, str):
            if item.strip():
                paths.append((path, item.strip()))
            return
        if isinstance(item, dict):
            for key, child in item.items():
                if not path and key in {
                    "rules",
                    "metadata",
                    "optional_proposals",
                }:
                    continue
                child_path = f"{path}.{key}" if path else str(key)
                visit(child, child_path)
            return
        if isinstance(item, list):
            for index, child in enumerate(item):
                visit(child, f"{path}[{index}]")

    visit(value, "")
    return paths


def _is_abstract_evidence_reference(
    sentence: str,
    *,
    known_names: Iterable[str] = (),
) -> bool:
    """Recognize bounded noun/relationship phrases about existing conflict."""

    if _has_current_evidence_action_marker(sentence):
        return False
    if _has_explicit_current_evidence_action(sentence, known_names):
        return False
    return any(
        pattern.search(sentence)
        for pattern in _ABSTRACT_EVIDENCE_REFERENCE_PATTERNS
    )


def _is_non_mutating_evidence_reference(
    sentence: str,
    *,
    known_names: Iterable[str] = (),
) -> bool:
    """Recognize investigation of tampering rather than tampering itself."""

    if _has_current_evidence_action_marker(sentence):
        return False
    if any(
        marker in sentence
        and any(action in sentence[sentence.index(marker) :] for action in EVIDENCE_ACTIONS)
        for marker in _NON_MUTATING_EVIDENCE_CONTEXT
    ):
        return not _has_explicit_current_evidence_action(sentence, known_names)
    if any(
        marker in sentence
        for marker in (
            "目的",
            "证据链",
            "网络",
            "行为",
            "力量",
            "机制",
            "冲突",
            "对抗",
            "形成",
            "构成",
            "成为",
            "线索",
            "闭环",
            "掩盖",
        )
    ):
        return not _has_explicit_current_evidence_action(sentence, known_names)
    # Short, actor-free labels such as ``封锁令篡改``, ``篡改发现`` or
    # ``档案馆副本篡改发现`` are evidence/event names, not instructions for a
    # character to alter evidence.
    if re.fullmatch(
        r"(?:档案馆副本|封锁令|禁令|法令|证物|物证|证据|档案|卷宗|记录|刻字|刻痕)?"
        r"(?:篡改|销毁|焚毁|烧掉|撕毁|摧毁|毁坏|毁掉|烧毁|清除|抹除|抹去)"
        r"(?:发现|证据|记录|事件|痕迹|链|网络)?[。！？；]?",
        sentence,
    ):
        return True
    return False


def validate_story_bible_constraints(
    candidate: Any,
    *,
    brief_context: Iterable[Any] = (),
) -> list[str]:
    """Return deterministic Story Bible violations for evidence-sensitive briefs.

    This is a safety and minimum-coverage backstop, not a literary-quality
    judge. It checks relationship and timeline references, non-invasive
    evidence rules, explicit physical evidence operations, and whether
    explicitly named Brief characters and ending evidence anchors appear in
    the Story Bible's cast and causal timeline.
    """

    candidate_value = _dump(candidate)
    if not isinstance(candidate_value, dict):
        return []
    brief_values = tuple(brief_context)
    brief_text = "\n".join(
        text
        for value in brief_values
        for text in _walk_text(value)
    )
    violations = _validate_story_bible_relationship_references(candidate)
    brief = _story_bible_book_brief(brief_values)
    violations.extend(opening_credit_violations(brief, candidate_value))
    violations.extend(ending_mentor_violations(brief, candidate_value))
    if not is_evidence_sensitive_text(brief_text):
        return violations

    violations.extend(
        _validate_story_bible_timeline_participants(candidate)
    )

    rules = candidate_value.get("rules") or []
    for rule in rules:
        rule_text = "\n".join(_walk_text(rule))
        if not _has_any(rule_text, EVIDENCE_TERMS):
            continue
        if not _has_any(rule_text, EVIDENCE_PRESERVATION_MARKERS):
            continue
        if _has_any(rule_text, EVIDENCE_PROHIBITION_MARKERS):
            preservation_rule_present = True
            break
    else:
        preservation_rule_present = False

    if preservation_rule_present:
        known_names = _known_evidence_actors(candidate, ())
        for sentence in _sentences(_candidate_text_without_rules(candidate)):
            if _has_explicit_current_physical_evidence_action(
                sentence,
                known_names,
            ):
                violations.append(
                    "candidate describes a current physical operation on "
                    "immutable evidence: "
                    + sentence[:180]
                )
    else:
        violations.append(
            "evidence-sensitive brief requires an explicit non-invasive "
            "evidence preservation rule in Story Bible rules"
        )

    if brief is not None:
        violations.extend(
            _story_bible_required_character_violations(candidate_value, brief)
        )
        violations.extend(
            _story_bible_ending_timeline_violations(candidate_value, brief)
        )
    return list(dict.fromkeys(violations))


_STORY_BIBLE_PERSON_ROLE_PATTERN = re.compile(
    r"(?:档案修复师|修复师|记者|证人|嫌疑人|主角|主人公|侦探|调查员|"
    r"工程师|馆员|警员)"
    # “推动主角觉醒的工具” describes an action. Do not turn it into a
    # missing character and feed it back to the model as an author demand.
    r"(?!(?:觉醒|成长|转变|蜕变|改变|反思|行动)的(?:工具|道具|手段|契机|催化剂))"
    r"(?P<name>[\u4e00-\u9fff]{2,4}?)(?=的|在|与|和|留下|发现|负责|必须|$)"
)
_STORY_BIBLE_POV_PERSON_PATTERN = re.compile(
    r"(?:以|由)(?P<name>[\u4e00-\u9fff]{2,4}?)(?:的)?(?:第三人称|单一限知)"
)
_STORY_BIBLE_PERSON_REQUIREMENT_PATTERN = re.compile(
    r"(?P<name>[\u4e00-\u9fff]{2,4}?)的"
    r"(?=可信度|证词|嫌疑|动机|人物弧|弧线|选择|责任|命运|行为|行动)"
)
_STORY_BIBLE_ENDING_ANCHOR_TERMS = (
    "北门封锁令",
    "铜铃暗号",
    "城主印",
    "封锁令",
    "印章",
    "铜铃",
    "物证",
    "证物",
    "证词",
    "证据",
    "档案",
    "卷宗",
    "记录",
    "录音",
    "照片",
    "信件",
    "账本",
    "刻痕",
)
_STORY_BIBLE_ENDING_ANCHOR_COMPONENTS = {
    # Chinese compounds may be written in natural syntax without repeating
    # the exact compound as one uninterrupted substring. Keep this alias
    # narrow and require all components in the same causal timeline event.
    "北门封锁令": ("北门", "封锁令"),
}


def _story_bible_book_brief(
    brief_context: Iterable[Any],
) -> dict[str, Any] | None:
    for value in brief_context:
        dumped = _dump(value)
        if not isinstance(dumped, dict):
            continue
        if any(
            key in dumped
            for key in (
                "pov_strategy",
                "ending_constraint",
                "additional_requirements",
                "estimated_chapter_count",
            )
        ):
            return dumped
    return None


def _story_bible_required_character_violations(
    candidate: dict[str, Any],
    brief: dict[str, Any],
) -> list[str]:
    required_names: set[str] = set()
    for field in (
        "premise",
        "pov_strategy",
        "ending_constraint",
        "additional_requirements",
        "constraints",
    ):
        text = "\n".join(_walk_text(brief.get(field)))
        for pattern in (
            _STORY_BIBLE_PERSON_ROLE_PATTERN,
            _STORY_BIBLE_POV_PERSON_PATTERN,
            _STORY_BIBLE_PERSON_REQUIREMENT_PATTERN,
        ):
            for match in pattern.finditer(text):
                name = match.group("name")
                if pattern is _STORY_BIBLE_POV_PERSON_PATTERN and name in {
                    "主角", "主人公", "主视角", "单一", "有限", "全知", "限知",
                }:
                    continue
                required_names.add(name)

    canonical_names = {
        str(character.get("canonical_name") or "").strip()
        for character in candidate.get("characters") or []
        if isinstance(character, dict)
        and str(character.get("canonical_name") or "").strip()
    }
    return [
        "Story Bible candidate omits explicit Brief character from characters: "
        + name
        for name in sorted(required_names - canonical_names)
    ]


def _story_bible_ending_timeline_violations(
    candidate: dict[str, Any],
    brief: dict[str, Any],
) -> list[str]:
    ending = str(brief.get("ending_constraint") or "")
    present_terms = [
        term for term in _STORY_BIBLE_ENDING_ANCHOR_TERMS if term in ending
    ]
    anchors = [
        term
        for term in present_terms
        if not any(
            term != other and term in other for other in present_terms
        )
    ]
    if not anchors:
        return []

    timeline = candidate.get("timeline") or []
    timeline_text = "\n".join(_walk_text(timeline))

    def anchor_is_present(anchor: str) -> bool:
        if anchor in timeline_text:
            return True
        components = _STORY_BIBLE_ENDING_ANCHOR_COMPONENTS.get(anchor)
        if not components:
            return False
        return any(
            all(component in "\n".join(_walk_text(event)) for component in components)
            for event in timeline
        )

    violations = [
        "Story Bible candidate omits ending anchor from causal timeline: "
        + anchor
        for anchor in anchors
        if not anchor_is_present(anchor)
    ]
    if len(anchors) >= 2:
        minimum_events = min(3, len(anchors))
        if len(timeline) < minimum_events:
            violations.append(
                "Story Bible candidate causal timeline must include at least "
                f"{minimum_events} distinct events for ending anchors; "
                f"found {len(timeline)}"
            )
    return violations


def _validate_story_bible_timeline_participants(
    candidate: Any,
) -> list[str]:
    """Require evidence-sensitive timeline actors to resolve to cast entries."""

    value = _dump(candidate)
    if not isinstance(value, dict):
        return []
    names = {
        str(character.get("canonical_name") or "").strip()
        for character in value.get("characters") or []
        if isinstance(character, dict)
        and str(character.get("canonical_name") or "").strip()
    }
    violations: list[str] = []
    for event_index, event in enumerate(value.get("timeline") or []):
        if not isinstance(event, dict):
            continue
        for participant in event.get("participants") or []:
            name = str(participant or "").strip()
            if name and name not in names:
                violations.append(
                    "Story Bible timeline participant is not listed in "
                    "characters: "
                    f"timeline[{event_index}].participants={name}"
                )
    return violations


def _known_names(story_bible: Any, supporting: Iterable[Any]) -> set[str]:
    names: set[str] = set()
    for value in (story_bible, *supporting):
        dumped = _dump(value)
        if not isinstance(dumped, dict):
            continue
        for key in ("characters", "locations", "factions"):
            for item in dumped.get(key, []) or []:
                if not isinstance(item, dict):
                    continue
                for field in ("canonical_name", "name"):
                    name = str(item.get(field) or "").strip()
                    if name:
                        names.add(name)
                names.update(
                    str(alias).strip()
                    for alias in item.get("aliases", []) or []
                    if str(alias).strip()
                )
    return names


def _known_evidence_actors(story_bible: Any, supporting: Iterable[Any]) -> set[str]:
    """Return people and organizations that can perform physical actions.

    Place names help ground prose, but using them as actors can connect an
    administrative event at a location to an unrelated evidence reference in
    the same sentence.
    """

    names: set[str] = set()
    for value in (story_bible, *supporting):
        dumped = _dump(value)
        if not isinstance(dumped, dict):
            continue
        for key in ("characters", "factions"):
            for item in dumped.get(key, []) or []:
                if not isinstance(item, dict):
                    continue
                for field in ("canonical_name", "name"):
                    name = str(item.get(field) or "").strip()
                    if name:
                        names.add(name)
                names.update(
                    str(alias).strip()
                    for alias in item.get("aliases", []) or []
                    if str(alias).strip()
                )
    return names


def _relationship_prefixes(text: str, names: tuple[str, ...]) -> Iterable[re.Match[str]]:
    """A final 和 in a registered name is not a conjunction introducing a person."""
    offset = 0
    while match := _RELATIONSHIP_PREFIX_PATTERN.search(text, offset):
        boundary = match.start("name")
        if match.group().startswith("和") and text.endswith(names, 0, boundary):
            # Search again immediately after the name. Skipping the whole
            # match would hide the real next reference in 春和与林昭合作.
            offset = boundary
            continue
        # The short-name regex may stop just before the last 和 in 许春和.
        if not (text.startswith("和", match.end()) and match["name"] + "和" in names):
            yield match
        offset = match.end()


def _relationship_description_names(
    value: str,
    *,
    has_target: bool = False,
    affiliations: frozenset[str] = frozenset(),
    targets: tuple[str, ...] = (),
    names: tuple[str, ...] = (),
) -> Iterable[str]:
    """Extract high-confidence Chinese person references throughout a description.

    Relationship descriptions remain free-form, so broad name extraction would
    incorrectly reject locations, factions, and ordinary nouns.  We therefore
    accept exact short names and names bounded by common relationship wording.
    """

    text = re.sub(r"[\s\u3000]+", "", value.strip())
    text = text.strip("：:，,。；;、()（）[]【】\"'“”")
    if not text:
        return
    if _RELATIONSHIP_LABELED_PERSON_PATTERN.fullmatch(text):
        yield text
        return
    prefixed_start = False
    for prefixed in _relationship_prefixes(text, names):
        prefixed_start |= prefixed.start() == 0
        reference = prefixed.group("name")
        if (
            prefixed.group().startswith("对应")
            and (
                reference[1:] in names
                or _is_non_person_relationship_description(reference[1:])
            )
        ):
            # ``对应盛小楼`` and ``对应他`` start with the ordinary verb
            # ``对应``. The generic ``对`` prefix otherwise consumes ``应``
            # plus the following known name/pronoun and invents a person.
            # A real unregistered name after another clear introducer (such
            # as ``与应盛小楼合作``) is still checked below.
            continue
        # In "与某人同为..." the final 同 belongs to the shared predicate.
        # Require the named, registered target and keep scanning later references.
        if (reference.endswith("同") and reference[:-1] in names and reference[:-1] in targets
                and text.startswith(("为", "是"), prefixed.end())):
            continue
        if prefixed.group().startswith("同") and text[:prefixed.start()].endswith("共"):
            # 共同 is an adverb, not the preposition 同 introducing a name.
            continue
        if (
            prefixed.group().startswith("同")
            and reference not in names
            and re.match(r"(?:意|画|走|演|行|游|看|做|用|学|住|吃|唱)", reference)
        ):
            # 同意、同画、同走等 are ordinary predicates. A later person
            # introduced by 与/和 is still scanned independently.
            continue
        if prefixed.group() == "对接人" or (
            reference not in names
            and _is_non_person_relationship_description(reference)
        ):
            continue
        if has_target and reference in affiliations:
            # An affiliation can qualify the *explicit* person or be one
            # of two registered groups. It cannot replace a person field.
            before, after = text[:prefixed.start()], text[prefixed.end():]
            if after.startswith("的") and after[1:].startswith(targets):
                member = _RELATIONSHIP_BARE_NAME_PATTERN.match(after[1:])
                if not member or member.group("name") in targets:
                    continue
            if (prefixed.group().startswith(("与", "和"))
                    and any(before.endswith("分属" + other) for other in affiliations)):
                continue
        if has_target and (
            (reference.startswith("的") and reference[1:] in _RELATIONSHIP_ROLE_WORDS | {"帮厨", "厨师"})
            or (reference.endswith("常") and reference[:-1] in names and text.startswith("为", prefixed.end()))
            or (reference.endswith("当家") and reference[:-2] in names and text.startswith("的", prefixed.end()))
            or (prefixed.group().startswith(("和", "与"))
                and text[:prefixed.start()].endswith(("排班", "工钱", "报酬", "分工", "待遇", "座次"))
                and re.fullmatch(r"(?:位置|排班|工钱|报酬|分工|待遇|座次)(?:拌嘴|争执|争吵)", reference))
        ):
            continue
        if has_target and (
            _coordinated_relationship_noun(text, prefixed)
            or _RELATIONSHIP_ACTIVITY.fullmatch(reference)
            or _RELATIONSHIP_ACTIVITY.fullmatch(prefixed.group())
            or (prefixed.group().startswith("同中的") and text[:prefixed.start()].endswith("赞"))
            or re.fullmatch(r"为.{1,2}(?:争执|争吵|僵持|争论|争辩)", prefixed.group())
        ):
            continue
        yield reference
    passive = _RELATIONSHIP_PASSIVE_PERSON_PATTERN.search(text)
    if passive:
        yield passive.group("name")
        return
    if prefixed_start:
        return
    bare = _RELATIONSHIP_BARE_NAME_PATTERN.match(text)
    if bare:
        reference = bare.group("name")
        if text.startswith("和", bare.end()) and reference + "和" in names:
            return
        if any(text.startswith(name) for name in names):
            # A registered short name can be followed directly by an action
            # (for example, "小满传话"). Do not extend it into a false name.
            return
        if _is_non_person_relationship_description(reference):
            return
        if has_target and (
            _RELATIONSHIP_ACTIVITY.fullmatch(reference)
            or (re.fullmatch(r"(?:母女|母子|父女|父子)(?:二人|两人|俩)?", reference)
                and text.startswith("相依", bare.end()))
        ):
            return
        yield reference


def _is_non_person_relationship_description(reference: str) -> bool:
    """Avoid interpreting common Chinese relationship prose as a name."""

    return (
        reference in _RELATIONSHIP_DESCRIPTION_ONLY
        or _RELATIONSHIP_PROSE_PHRASE.fullmatch(reference) is not None
        or reference in _RELATIONSHIP_ROLE_WORDS
        or reference in _RELATIONSHIP_NON_PERSON_TERMS
        or _RELATIONSHIP_PRONOUN_DESCRIPTION_PATTERN.fullmatch(reference)
        is not None
        or reference.startswith(_RELATIONSHIP_NON_PERSON_PREFIXES)
        or re.fullmatch(r"[\u4e00-\u9fff]+之[上下中间内外]", reference)
        is not None
    )


def _relationship_references(candidate: Any) -> Iterable[tuple[int, int, str, str]]:
    """Yield character relationship references with their source path."""

    value = _dump(candidate)
    if not isinstance(value, dict):
        return
    characters = value.get("characters") or []
    names = tuple(name for name in _known_names({"characters": characters}, ()) if len(name) > 1)
    affiliations = frozenset(
        item["name"].strip() for item in value.get("factions") or []
        if isinstance(item, dict) and isinstance(item.get("name"), str) and item["name"].strip()
    )
    for character_index, character in enumerate(characters):
        if not isinstance(character, dict):
            continue
        relationships = character.get("relationships") or []
        if not isinstance(relationships, list):
            continue
        for relationship_index, relationship in enumerate(relationships):
            if isinstance(relationship, str):
                for reference in _relationship_description_names(relationship, names=names):
                    yield (
                        character_index,
                        relationship_index,
                        "description",
                        reference,
                    )
                continue
            if not isinstance(relationship, dict):
                continue
            targets = tuple(
                raw.strip()
                for key, raw in relationship.items()
                if str(key).strip() in _RELATIONSHIP_TARGET_KEYS and isinstance(raw, str) and raw.strip()
            )
            for key, raw in relationship.items():
                key_text = str(key).strip()
                if key_text not in (
                    _RELATIONSHIP_TARGET_KEYS | _RELATIONSHIP_DESCRIPTION_KEYS
                ):
                    continue
                for text in _walk_text(raw):
                    if key_text in _RELATIONSHIP_TARGET_KEYS:
                        # Never extract just a substring of a structured person field.
                        yield character_index, relationship_index, key_text, text
                        continue
                    for reference in _relationship_description_names(
                        text, has_target=bool(targets), affiliations=affiliations, targets=targets, names=names,
                    ):
                        yield (
                            character_index,
                            relationship_index,
                            key_text,
                            reference,
                        )


def _validate_story_bible_relationship_references(
    candidate: Any,
) -> list[str]:
    """Reject person names mentioned in relationships but absent from characters."""

    value = _dump(candidate)
    if not isinstance(value, dict):
        return []
    people = {"characters": value.get("characters")}
    known_names = _known_names(people, ())
    canonical_names = {
        str(character.get("canonical_name") or character.get("name") or "").strip()
        for character in people["characters"] or [] if isinstance(character, dict)
    }
    violations: list[str] = []
    for character_index, relationship_index, field, reference in (
        _relationship_references(candidate)
    ):
        normalized = reference.strip()
        if field in _RELATIONSHIP_TARGET_KEYS:
            if normalized in canonical_names:
                continue
        elif (normalized in known_names or normalized in _RELATIONSHIP_ROLE_WORDS
              or normalized.endswith(tuple(_RELATIONSHIP_ROLE_SUFFIXES))
              or normalized in _RELATIONSHIP_NON_PERSON_TERMS):
            continue
        elif field in _RELATIONSHIP_DESCRIPTION_KEYS and not (
            _looks_like_person_name(normalized)
            or _looks_like_group_reference(normalized)
        ):
            # Free-form prose extraction is heuristic. Require a high-confidence
            # Chinese name form before rejecting a description, while explicit
            # target fields above remain exact and fail closed.
            continue
        violations.append(
            "Story Bible character relationship references an ungrounded "
            "character: "
            f"characters[{character_index}].relationships[{relationship_index}]"
            f".{field}={reference}"
        )
    return list(dict.fromkeys(violations))


def _looks_like_person_name(value: str) -> bool:
    """Recognize common Chinese name shapes in free-form prose references."""

    if _RELATIONSHIP_LABELED_PERSON_PATTERN.fullmatch(value):
        return True
    if value.startswith("的"):
        value = value[1:]
    if re.fullmatch(r"[\u4e00-\u9fff]{2,4}", value) is None:
        return False
    # The bare-name extractor can be forced past its minimum length by a
    # grammatical particle, as in ``应的人``. ``的`` is a modifier boundary,
    # not a plausible character in a Chinese personal name, so such fragments
    # must stay ordinary prose even when their first character is a surname.
    if "的" in value:
        return False
    if value.startswith("阿") and len(value) in {2, 3}:
        return True
    return (
        value[:2] in _RELATIONSHIP_COMPOUND_SURNAMES
        or value[0] in _RELATIONSHIP_COMMON_SURNAMES
    )


def _looks_like_group_reference(value: str) -> bool:
    """Keep troupe/faction-like references visible for grounding checks."""

    return value.endswith(("队", "班", "组", "派", "帮", "团", "社", "会", "门"))


def validate_chapter_plan_constraints(
    candidate: Any,
    story_bible: Any,
    *,
    project_constraints: Iterable[Any] = (),
    supporting_context: Iterable[Any] = (),
    prior_chapters: Iterable[Any] = (),
) -> list[str]:
    """Return high-confidence planning violations for a Chapter candidate."""

    candidate_value = _dump(candidate)
    if not isinstance(candidate_value, dict):
        return []
    chapter_number = int(candidate_value.get("chapter_number") or 0)
    candidate_texts = _candidate_text(candidate)
    sentences = _sentences(candidate_texts)
    bible_text = "\n".join(_walk_text(story_bible))
    project_text = "\n".join(_walk_text(list(project_constraints)))
    supporting_context = list(supporting_context)
    support_text = "\n".join(
        [bible_text, project_text, *["\n".join(_walk_text(item)) for item in supporting_context]]
    )
    prior_chapters = list(prior_chapters)
    prior_text = "\n".join(
        "\n".join(_walk_text(item)) for item in prior_chapters
    )
    rules_text = "\n".join(
        _walk_text(
            {
                "rules": _dump(story_bible).get("rules", [])
                if isinstance(_dump(story_bible), dict)
                else []
            }
        )
    )
    known_names = _known_names(story_bible, supporting_context)
    known_evidence_actors = _known_evidence_actors(
        story_bible,
        supporting_context,
    )
    immutable_evidence_rule = _has_any(
        rules_text + "\n" + project_text,
        (
            "禁止对证物",
            "禁止修改",
            "不得修改",
            "不能修改",
            "任何修改",
            "不可修改",
            "不可逆",
            "不得改写",
            "禁止改写",
            "不得擦除",
            "禁止擦除",
            "不得触摸",
            "禁止触摸",
            "不得按压",
            "禁止按压",
            "不得敲击",
            "禁止敲击",
            "不得取样",
            "禁止取样",
            "不得激活",
            "禁止激活",
            "不得操纵",
            "禁止操纵",
            "只能观察",
            "只能拍摄",
            "只能扫描",
            "只能测量",
            "只能比对",
            "证物完整",
            "档案完整",
        ),
    )
    if (
        _has_any(project_text, ("物证", "证物", "证据", "记录"))
        and _has_any(
            project_text,
            ("可核对", "可识别", "公平推理", "共同支持", "可验证"),
        )
    ):
        immutable_evidence_rule = True

    violations = payment_violations(candidate_value, _dump(story_bible))
    if issue := dialogue_time_issue(candidate_value, story_bible):
        violations.append(issue)
    if issue := relative_deadline_issue(candidate_value):
        violations.append(issue)
    if issue := repeated_first_knowledge(candidate_value, prior_chapters):
        violations.append(issue)
    if issue := repeated_storage_issue(candidate_value):
        violations.append(issue)
    if issue := unheard_recollection_issue(candidate_value, prior_chapters):
        violations.append(issue)
    for source in supporting_context:
        if issue := early_plot_dialogue_issue(candidate_value, source):
            violations.append(issue)
            break
    for source in supporting_context:
        if issue := early_turn_issue(candidate_value, source):
            violations.append(issue)
            break
    if immutable_evidence_rule:
        support_sentences = _sentences((support_text, prior_text))
        for sentence in sentences:
            if _has_explicit_current_physical_evidence_action(
                sentence,
                known_evidence_actors,
            ):
                violations.append(
                    "candidate describes a current physical operation on "
                    "immutable evidence: "
                    + sentence[:180]
                )
            if _unsupported_autonomous_evidence_behavior(
                sentence,
                support_sentences=support_sentences,
            ):
                violations.append(
                    "candidate establishes unsupported autonomous evidence "
                    "behavior: "
                    + sentence[:180]
                )
        for original in sentences:
            if not _has_any(original, EVIDENCE_TERMS):
                continue
            # A loss of evidentiary limits is not damage to a physical object.
            # Mask only this bounded predicate. An adjacent action must still
            # be checked without being mistaken for an abstract reference.
            sentence = re.sub(
                r"破坏证据边界(?=并影响|[，,。！？；\n]|$)", "越界", original,
            )
            actions = [action for action in EVIDENCE_ACTIONS if action in sentence]
            actions = [
                action
                for action in actions
                if not _is_negated_evidence_action(sentence, action)
            ]
            if not actions:
                continue
            if _has_any(
                sentence,
                ("未被修改", "没有修改", "未修改", "不曾修改", "没有被改写", "未被改写"),
            ):
                continue
            if _is_abstract_evidence_reference(
                sentence,
                known_names=known_names,
            ):
                continue
            if _is_non_mutating_evidence_reference(
                sentence,
                known_names=known_names,
            ):
                continue
            if _has_any(sentence, UNCERTAINTY_MARKERS) and not _has_explicit_current_evidence_action(
                sentence,
                known_names,
            ):
                continue
            historical = _has_any(sentence, HISTORICAL_MARKERS)
            # “发现被篡改的记录” and “记录上已有刮改痕迹” describe an
            # earlier event.  They are safe unless the sentence also assigns
            # the modifying action to a current character.
            active_agent = _has_any(
                sentence,
                (
                    "主角",
                    "调查员",
                    "他",
                    "她",
                    "他们",
                    "我们",
                    "用棉签",
                    "用刀",
                    "用溶液",
                    *known_names,
                ),
            )
            passive_historical = _has_any(
                sentence,
                ("被", "遭到", "痕迹", "历史", "既有", "此前", "原有", "系统性"),
            )
            historical_tampering_report = (
                actions
                and all(action in EVIDENCE_ACTIONS for action in actions)
                and passive_historical
                and not _has_current_evidence_action_marker(sentence)
                and not _has_explicit_current_evidence_action(
                    sentence,
                    known_names,
                )
            )
            normative_evidence_reference = (
                actions == ["篡改"]
                and _has_any(sentence, _SAFE_EVIDENCE_ACTION_PHRASES)
                and (
                    not _has_current_evidence_action_marker(sentence)
                    or _has_any(sentence, _NORMATIVE_EVIDENCE_LEADERS)
                )
            )
            historical_evidence_reference = (
                actions == ["篡改"]
                and _HISTORICAL_EVIDENCE_ACTION_PATTERN.search(sentence)
                and not _has_current_evidence_action_marker(sentence)
                and not _has_explicit_current_evidence_action(
                    sentence,
                    known_names,
                )
            )
            historical_operation_reference = (
                _has_any(sentence, _HISTORICAL_EVIDENCE_OPERATION_PHRASES)
                and not _has_current_evidence_action_marker(sentence)
                and not _has_explicit_current_evidence_action(
                    sentence,
                    known_names,
                )
            )
            historical_modification_trace = (
                _is_historical_evidence_modification_trace(sentence)
            )
            if (
                normative_evidence_reference
                or historical_evidence_reference
                or historical_operation_reference
                or historical_modification_trace
            ):
                continue
            if historical and (not active_agent or historical_tampering_report):
                continue
            violations.append(
                "candidate describes a current modification of immutable evidence: "
                + original[:180]
            )

        for sentence in sentences:
            if not _has_any(sentence, ORDER_TERMS):
                continue
            if "不可撤销" in sentence or "不可逆" in sentence:
                continue
            # Narrative reversals (for example, "证据反转") are not order
            # revocations.  Require a bounded textual proximity between the
            # order and the revocation verb to avoid blocking fair-play
            # briefs that mention both concepts in one long sentence.
            if _ORDER_REVOCATION_PATTERN.search(sentence):
                violations.append(
                    "candidate attempts to revoke an irreversible order: "
                    + sentence[:180]
                )

    for sentence in sentences:
        if not _has_any(sentence, BODY_TERMS):
            continue
        match = _NAMED_BODY.search(sentence)
        if match:
            name = match.group("name")
            if name not in known_names and name not in _NON_NAME_PREFIXES:
                violations.append(
                    "candidate establishes an ungrounded named body: "
                    + sentence[:180]
                )
        elif chapter_number == 1 and not _has_any(
            support_text,
            BODY_TERMS,
        ) and not _has_any(sentence, UNCERTAINTY_MARKERS):
            violations.append(
                "chapter 1 establishes an ungrounded body as fact: "
                + sentence[:180]
            )

    for sentence in sentences:
        mechanisms = [term for term in MECHANISM_TERMS if term in sentence]
        for mechanism in mechanisms:
            if mechanism == "机关" and not _has_any(
                sentence,
                (
                    "机关装置",
                    "机关陷阱",
                    "机关门",
                    "机关盒",
                    "机关术",
                    "机关启动",
                    "机关运转",
                    "机关触发",
                ),
            ):
                # In Chinese, "机关" commonly means an institution (for
                # example, 司法机关), not a mechanical story mechanism.
                continue
            if mechanism in support_text or mechanism in prior_text:
                continue
            if _has_any(sentence, UNCERTAINTY_MARKERS):
                continue
            violations.append(
                "candidate establishes an unsupported mechanism: "
                + sentence[:180]
            )

    return list(dict.fromkeys(violations))


def validate_story_arc_constraints(
    candidate: Any,
    story_bible: Any,
    *,
    project_constraints: Iterable[Any] = (),
    supporting_context: Iterable[Any] = (),
) -> list[str]:
    """Apply world-rule safety gates to a Story Arc candidate."""

    return validate_chapter_plan_constraints(
        candidate,
        story_bible,
        project_constraints=project_constraints,
        supporting_context=supporting_context,
    )
