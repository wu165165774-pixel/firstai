"""Deterministic, opt-in chapter boundary checks.

The language model still owns prose, but an explicitly supplied chapter
boundary contract owns a small set of hard facts that must not be guessed:
named people/items that are forbidden, the terminal closing state, and facts
that may only be stated once. Empty contracts are intentionally inert so
legacy workflows keep their existing behaviour.
"""

from __future__ import annotations

import re
from typing import Iterable

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.chapter_length import character_count


def _clean_markers(values: Iterable[object]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        marker = " ".join(str(value or "").split()).strip()
        if not marker or marker in seen:
            continue
        seen.add(marker)
        result.append(marker)
    return result


class ChapterBoundaryContract(BaseModel):
    """Author/planner-owned lexical boundary contract for one chapter.

    ``forbidden_*`` lists are deliberately explicit. We do not attempt to
    infer Chinese names or objects from arbitrary prose, which would turn
    ordinary nouns into false positives. A caller can derive these lists from
    its canonical entity registry and the chapter's allow-list.
    """

    model_config = ConfigDict(extra="forbid")

    forbidden_character_markers: list[str] = Field(default_factory=list, max_length=64)
    forbidden_object_markers: list[str] = Field(default_factory=list, max_length=64)
    forbidden_terms: list[str] = Field(default_factory=list, max_length=64)
    required_terms: list[str] = Field(default_factory=list, max_length=64)
    forbidden_regex_patterns: list[str] = Field(default_factory=list, max_length=32)
    minimum_non_whitespace_characters: int | None = Field(default=None, ge=1)
    preferred_maximum_non_whitespace_characters: int | None = Field(default=None, ge=1)
    writing_aim_non_whitespace_characters: int | None = Field(default=None, ge=1)
    maximum_non_whitespace_characters: int | None = Field(default=None, ge=1)
    allowed_terminal_ids: list[str] = Field(default_factory=list, max_length=32)
    terminal_id_pattern: str | None = Field(default=None, max_length=128)
    allowed_account_markers: list[str] = Field(default_factory=list, max_length=32)
    account_id_pattern: str | None = Field(default=None, max_length=128)
    closing_markers: list[str] = Field(default_factory=list, max_length=32)
    closing_marker_alternatives: list[str] = Field(
        default_factory=list,
        max_length=32,
    )
    closing_must_be_terminal: bool = False
    post_closing_forbidden_terms: list[str] = Field(default_factory=list, max_length=64)
    unique_conclusion_markers: list[str] = Field(default_factory=list, max_length=32)

    @model_validator(mode="after")
    def validate_length_window(self) -> "ChapterBoundaryContract":
        if (
            self.minimum_non_whitespace_characters is not None
            and self.maximum_non_whitespace_characters is not None
            and self.minimum_non_whitespace_characters > self.maximum_non_whitespace_characters
        ):
            raise ValueError("chapter boundary length window is reversed")
        minimum = self.minimum_non_whitespace_characters
        preferred = self.preferred_maximum_non_whitespace_characters
        writing_aim = self.writing_aim_non_whitespace_characters
        maximum = self.maximum_non_whitespace_characters
        if minimum is not None and preferred is not None and minimum > preferred:
            raise ValueError("chapter boundary preferred maximum is below its minimum")
        if minimum is not None and writing_aim is not None and writing_aim < minimum:
            raise ValueError("chapter boundary writing aim is below its minimum")
        if preferred is not None and writing_aim is not None and writing_aim > preferred:
            raise ValueError("chapter boundary writing aim exceeds its preferred maximum")
        if preferred is not None and maximum is not None and preferred > maximum:
            raise ValueError("chapter boundary preferred maximum exceeds its maximum")
        if writing_aim is not None and maximum is not None and writing_aim > maximum:
            raise ValueError("chapter boundary writing aim exceeds its maximum")
        return self

    @field_validator(
        "forbidden_character_markers",
        "forbidden_object_markers",
        "forbidden_terms",
        "required_terms",
        "allowed_terminal_ids",
        "allowed_account_markers",
        "closing_markers",
        "closing_marker_alternatives",
        "post_closing_forbidden_terms",
        "unique_conclusion_markers",
    )
    @classmethod
    def normalize_markers(cls, values: list[str]) -> list[str]:
        return _clean_markers(values)

    @field_validator("forbidden_regex_patterns")
    @classmethod
    def validate_regex_patterns(cls, values: list[str]) -> list[str]:
        patterns = _clean_markers(values)
        for pattern in patterns:
            try:
                re.compile(pattern)
            except re.error as exc:
                raise ValueError(f"invalid forbidden regex pattern: {exc}") from exc
        return patterns

    @field_validator("terminal_id_pattern", "account_id_pattern")
    @classmethod
    def validate_patterns(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not value:
            return None
        try:
            re.compile(value)
        except re.error as exc:
            raise ValueError(f"invalid identifier pattern: {exc}") from exc
        return value


def _first_position(content: str, markers: Iterable[str]) -> tuple[int, str] | None:
    matches = [
        (content.find(marker), marker)
        for marker in markers
        if marker and content.find(marker) >= 0
    ]
    return min(matches, key=lambda item: item[0]) if matches else None


def terminal_marker_from_closing_state(closing_state: str) -> str:
    """Return the final actionable clause of a planner-owned closing state.

    Chapter plans often describe both the result and the next investigative
    direction. The last clause is the stable terminal anchor; using it avoids
    requiring generated prose to reproduce the plan's full summary verbatim.
    Callers should fail closed when this returns an empty value.
    """

    text = " ".join(str(closing_state or "").split()).strip()
    if not text:
        raise ValueError("closing_state must not be empty")
    clauses = re.split(r"[。！？!?；;，,：:]", text)
    marker = next(
        (
            clause.strip(" \t\r\n\"'“”‘’()（）[]【】")
            for clause in reversed(clauses)
            if clause.strip(" \t\r\n\"'“”‘’()（）[]【】")
        ),
        "",
    )
    if not marker:
        raise ValueError("closing_state must end with a non-empty clause")
    return marker


def validate_chapter_boundary(
    content: str,
    contract: ChapterBoundaryContract | dict[str, object] | None,
) -> list[str]:
    """Return stable, explainable hard-gate codes for explicit violations."""

    if contract is None:
        return []
    if not isinstance(contract, ChapterBoundaryContract):
        contract = ChapterBoundaryContract.model_validate(contract)
    text = str(content or "")
    violations: list[str] = []

    for marker in contract.forbidden_character_markers:
        if marker in text:
            violations.append(f"unauthorized_character:{marker}")
    for marker in contract.forbidden_object_markers:
        if marker in text:
            violations.append(f"unauthorized_object:{marker}")
    for marker in contract.forbidden_terms:
        if marker in text:
            violations.append(f"forbidden_term:{marker}")
    for marker in contract.required_terms:
        if marker not in text:
            violations.append(f"missing_required_term:{marker}")
    for pattern in contract.forbidden_regex_patterns:
        match = re.search(pattern, text)
        if match is not None:
            violations.append(f"forbidden_regex:{pattern}:{match.group(0)[:80]}")
    if contract.minimum_non_whitespace_characters is not None:
        actual = character_count(text)
        if actual < contract.minimum_non_whitespace_characters:
            violations.append(
                "content_length_below_boundary:"
                f"{actual}:{contract.minimum_non_whitespace_characters}"
            )
    if contract.maximum_non_whitespace_characters is not None:
        actual = character_count(text)
        if actual > contract.maximum_non_whitespace_characters:
            violations.append(
                "content_length_above_boundary:"
                f"{actual}:{contract.maximum_non_whitespace_characters}"
            )

    if contract.terminal_id_pattern:
        allowed_terminal_ids = set(contract.allowed_terminal_ids)
        for identifier in re.findall(contract.terminal_id_pattern, text):
            if identifier not in allowed_terminal_ids:
                violations.append(f"unauthorized_terminal_id:{identifier}")

    if contract.account_id_pattern:
        allowed_account_markers = set(contract.allowed_account_markers)
        for identifier in re.findall(contract.account_id_pattern, text):
            if identifier not in allowed_account_markers:
                violations.append(f"unauthorized_account_id:{identifier}")

    terminal_markers = list(contract.closing_markers)
    required_markers = list(contract.closing_markers)
    if contract.closing_marker_alternatives:
        # Alternatives replace only the final legacy closing marker. This
        # keeps multi-step legacy contracts intact while allowing an author to
        # explicitly list exact, equivalent phrasings for the terminal state.
        if contract.closing_markers:
            required_markers = contract.closing_markers[:-1]
            terminal_markers = [
                contract.closing_markers[-1],
                *contract.closing_marker_alternatives,
            ]
        else:
            required_markers = []
            terminal_markers = list(contract.closing_marker_alternatives)

    missing = [marker for marker in required_markers if marker not in text]
    violations.extend(f"closing_state_missing:{marker}" for marker in missing)
    if terminal_markers and not any(marker in text for marker in terminal_markers):
        violations.append(
            "closing_state_missing_any:" + "|".join(terminal_markers)
        )

    terminal = _first_position(text, terminal_markers)
    if terminal is not None:
        terminal_position = terminal[0]
        trailing = text[terminal_position + len(terminal[1]) :]
        for marker in contract.post_closing_forbidden_terms:
            if marker in trailing:
                violations.append(f"post_closing_event:{marker}")
        if contract.closing_must_be_terminal:
            remaining = trailing.strip(" \t\r\n。！？!?；;，,：:、\"'“”‘’）》)]】")
            if remaining:
                violations.append("post_closing_content:" + remaining[:120])

    for marker in contract.unique_conclusion_markers:
        occurrences = text.count(marker)
        if occurrences > 1:
            violations.append(f"repeated_conclusion:{marker}:{occurrences}")

    return list(dict.fromkeys(violations))
