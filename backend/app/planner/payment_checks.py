"""Conservative, chapter-local checks for explicit payment and balance statements."""

from __future__ import annotations

import re
from typing import Any

# Only compare an exact withdrawal reconciled to a stated ending balance
# and a before/after funding gap in the same account entry.
_CASH = r"([0-9]{1,9}|[零一二两三四五六七八九十百千]{1,9})(?:元|块钱|块)?"
_WITHDRAWAL = re.compile(
    rf"从[^，。；\d零一二两三四五六七八九十百千约近]{{0,12}}{_CASH}[里中](?:抽出|取出|拿出){_CASH}"
    rf"[，,；;][^。！？]{{0,64}}?剩(?:余|下)?{_CASH}[，,；;]"
    rf"缺口(?:由|从){_CASH}变(?:成|为)?{_CASH}(?=[，,。；;]|$)"
)
_CN_UNITS = {"千": 1000, "百": 100, "十": 10}


def _amount(text: str) -> int | None:
    """Whole yuan, including spoken shorthand such as 八千四. Ignore unclear numerals."""
    if text.isascii():
        return int(text)
    digits = "零一二三四五六七八九"
    total, previous = 0, 10000
    rest = text.replace("两", "二")
    if rest.startswith("十"):
        rest = "一" + rest
    while rest:
        gap = rest.startswith("零")
        if gap:
            if not total:
                return None
            rest = rest[1:]
        if not rest or rest[0] not in digits[1:]:
            return None
        digit = digits.index(rest[0])
        if len(rest) == 1:
            if gap and previous <= 10:
                return None
            return total + digit * (1 if gap or not total else previous // 10)
        unit = _CN_UNITS.get(rest[1])
        if not unit or unit >= previous or (gap and unit * 10 >= previous):
            return None
        total += digit * unit
        previous, rest = unit, rest[2:]
    return total


def _gap_violations(chapter: dict) -> list[str]:
    errors = []
    for index, note in enumerate(chapter.get("continuity_dependencies") or []):
        if not isinstance(note, str) or re.search(
            r"估算|大约|大概|左右|可能|如果|假设|误算|算错|改价|涨价|降价|降租|涨租|减免|补贴|折扣", note
        ):
            continue
        for match in _WITHDRAWAL.finditer(note):
            if len(re.findall(r"抽出|取出|拿出", match[0])) != 1:
                continue
            amounts = [_amount(text) for text in match.groups()]
            if None in amounts:
                continue
            before, delta, balance, old, new = amounts
            if before - delta == balance and delta > 0 and new != old + delta:
                errors.append(
                    f"continuity_dependencies[{index}] 同笔存款 {before} - {delta} = {balance}，"
                    f"目标不变时缺口应为 {old} + {delta} = {old + delta}，记录为 {new}。"
                    "核对目标是否改变，同步修正分场、概述和收束，不能补造收入。"
                )
    return errors


_ADVANCE_SOURCE = re.compile(
    r"([\u4e00-\u9fff]{2,10})出自([\u4e00-\u9fff]{2,6}?)(?:自己)?的?(?:积蓄|存款|工资|工钱|钱)"
)
_JOINT_REPAYMENT = re.compile(
    r"还[他她]垫(?:付)?的([\u4e00-\u9fff]{2,6}?)[和与]([\u4e00-\u9fff]{2,6})(?=[，。；！]|$)"
)


def _advance_source_violations(chapter: dict, bible: Any) -> list[str]:
    """Check a single repayment against two explicit, uniquely attributed sources."""
    scenes = chapter.get("scene_beats") or []
    if not scenes or not isinstance(bible, dict):
        return []
    # Resolve shortened names only when there is exactly one possible owner.
    # Never register a new alias or infer payment from a promise.
    names = {}
    for person in bible.get("characters") or []:
        owner = person.get("canonical_name") if isinstance(person, dict) else None
        if not isinstance(owner, str) or not owner:
            continue
        for name in [owner, *(person.get("aliases") or [])]:
            if isinstance(name, str) and len(name) >= 2:
                names.setdefault(name, set()).add(owner)
        if len(owner) == 3:
            names.setdefault(owner[1:], set()).add(owner)

    sources = []
    for note in chapter.get("continuity_dependencies") or []:
        if isinstance(note, str):
            for label, person in _ADVANCE_SOURCE.findall(note):
                owners = names.get(person, set())
                sources.append((label, next(iter(owners)) if len(owners) == 1 else None))

    def owner_of(item):
        matches = {owner for label, owner in sources if label.endswith((item, item + "钱"))}
        return next(iter(matches)) if len(matches) == 1 else None

    if len(sources) < 2:
        return []
    errors = []
    for index, scene in enumerate(scenes):
        text = scene.get("summary") if isinstance(scene, dict) else None
        if not isinstance(text, str) or re.search(
            r"误以为|误会|以为|弄错|记错|撒谎|谎称|故意|假装|并非|不是|不用|不必|无需|"
            r"转交|代收|代领|转付|受托|托人|否认|如果|是否|[？?]", text
        ):
            continue
        for match in _JOINT_REPAYMENT.finditer(text):
            first, second = match.groups()
            a, b = owner_of(first), owner_of(second)
            # Bind the pronoun only to an explicit, immediate recipient in
            # the same sentence. A recipient in a different action is ambiguous.
            if not a or not b or a == b:
                continue
            before = text[:match.start()]
            if re.search(rf"给(?:{re.escape(a)}|{re.escape(b)})[，,]?(?:说是|说要|要|想|打算)?$", before):
                errors.append(
                    f"scene_beats[{index}].summary 将{first}和{second}写成同一人的垫款，"
                    f"continuity_dependencies 却分别记为{a}与{b}出资。"
                    "按前文逐笔核实垫付、收款人和是否实际归还，修正冲突并保留原定后果。"
                )
    return errors


def payment_violations(chapter: dict, bible: Any) -> list[str]:
    return _gap_violations(chapter) + _advance_source_violations(chapter, bible)
