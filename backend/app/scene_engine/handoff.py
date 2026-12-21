"""Local scene handoff checks before a generated segment can be committed."""
from __future__ import annotations

import re


_OPENING_DIALOGUE = re.compile(
    r'^(?:“[^“”\r\n]+”|「[^「」\r\n]+」|"[^"\r\n]+")(?=\s*(?:\r?\n|$))'
)
_OPENING_NARRATION = re.compile(r'^[^。！？“”「」『』"\r\n]+[。！？]')
_HANDOFF_CHANGE = re.compile(
    r"次日|翌日|隔天|后来|那年|当年|过了|之后|片刻后|不久|终于|再次|重新来过|回忆|回想|想起|"
    r"记得|仿佛|好像|如果|假如|要是|倘若|原来|其实|并非|不是|没有|并未|不再|再一次|又一次"
)


def repeats_closing_dialogue(previous: str, candidate: str) -> bool:
    """Match an entire opening line to the preceding scene's last utterance."""
    if not previous:
        return False
    match = _OPENING_DIALOGUE.match(candidate.lstrip())
    if not match:
        return False
    line = match.group()
    return sum(c.isalnum() for c in line) >= 6 and previous.rstrip().endswith(line)


def repeats_closing_narration(previous: str, candidate: str) -> bool:
    """Match complete sentences at the join, never a shared suffix alone."""
    match = _OPENING_NARRATION.match(candidate.lstrip())
    if not previous or not match:
        return False
    sentence = match.group()
    prior = previous.rstrip()
    if sum(c.isalnum() for c in sentence) < 5:
        return False
    if prior.endswith(sentence):
        before = prior[:-len(sentence)].rstrip(" \t\u3000")
        return not before or before[-1] in "。！？\r\n"
    # A new scene sometimes repeats both the cue and the action while
    # inserting a description between them. Require the same whole cue,
    # a long verbatim final clause, and no sign of a different time/POV.
    if not prior.endswith("。") or not sentence.endswith("。") or not 2 <= sentence.count("，") <= 3:
        return False
    closing = re.split(r"[。！？\r\n]", prior[:-1])[-1].strip()
    cue, _, action = closing.partition("，")
    start, *middle, end = sentence[:-1].split("，")
    if (cue != start or not re.fullmatch(r"[\u4e00-\u9fff]{4,16}", cue)
            or not re.fullmatch(r"[\u4e00-\u9fff]{12,48}", end)
            or not all(re.fullmatch(r"[\u4e00-\u9fff]{2,24}", text) for text in middle)
            or _HANDOFF_CHANGE.search(closing + sentence)):
        return False
    # Only an introductory location may disappear. A changed subject,
    # direction or outcome is new action even with similar wording.
    return action == end or (
        action.endswith(end) and bool(re.fullmatch(r"[\u4e00-\u9fff][上下里外旁边前后]", action[:-len(end)]))
    )
