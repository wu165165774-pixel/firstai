"""Shared strict JSON and score validation for chapter and specialist reviews."""
from __future__ import annotations

import json
import math
import re
from typing import Any


def unique_review_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("Ambiguous duplicate key in review JSON.")
        out[key] = value
    return out


def _invalid_constant(_: str) -> None:
    raise ValueError("Non-finite numeric constant in review JSON.")


def review_object(content: str) -> dict[str, Any]:
    # Do not scan a broken outer response for a nested verdict.
    raw = content.strip()
    fence = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", raw, re.I | re.S)
    if fence:
        raw = fence.group(1)
    try:
        value = json.loads(raw, object_pairs_hook=unique_review_fields,
                           parse_constant=_invalid_constant)
    except json.JSONDecodeError as exc:
        raise ValueError(
            f"Invalid review JSON at line {exc.lineno}, column {exc.colno}: "
            f"{exc.msg}. Close each evidence object and its enclosing change "
            "separately. Return exactly one complete review object."
        ) from exc
    except RecursionError as exc:
        raise ValueError("Review JSON is nested too deeply.") from exc
    if not isinstance(value, dict):
        raise ValueError("Expected one top-level review object.")
    return value


def review_number(value: Any, field: str, maximum: float = 100.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"{field} must be numeric.") from None
    if isinstance(value, bool) or not math.isfinite(number) or not 0 <= number <= maximum:
        raise ValueError(f"{field} must be finite and between 0 and {maximum:g}.")
    return number
