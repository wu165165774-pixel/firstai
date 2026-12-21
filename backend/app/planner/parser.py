from __future__ import annotations

import json

from pydantic import ValidationError

from .schemas import (
    ChapterPlanCandidate,
    NovelPlanCandidate,
    PlannerCandidate,
    PlannerTarget,
    StoryArcCandidate,
)


class PlannerOutputError(ValueError):
    def __init__(
        self, message: str, *, rejected_candidates: list[dict] | None = None,
        repair_fields: tuple[str, ...] = (), failure_class: str | None = None,
    ):
        super().__init__(message)
        self.rejected_candidates = list(rejected_candidates or [])
        self.repair_fields = repair_fields
        self.failure_class = failure_class or (
            "candidate_validation" if self.rejected_candidates else "structured_output"
        )


_CANDIDATE_MODELS = {
    "novel_plan": NovelPlanCandidate,
    "story_arc": StoryArcCandidate,
    "chapter_plan": ChapterPlanCandidate,
}

_CANDIDATE_ROOT_KEYS = {
    "novel_plan": {
        "story_premise",
        "core_conflict",
        "central_question",
        "ending_direction",
        "themes",
        "main_plot",
        "plot_beats",
        "character_arcs",
        "character_development",
        "volume_plans",
        "volume_structure",
    },
    "story_arc": {
        "volume_number",
        "arc_number",
        "title",
    },
    "chapter_plan": {
        "arc_id",
        "chapter_number",
        "title",
    },
}


def candidate_model(target: PlannerTarget):
    return _CANDIDATE_MODELS[target]


def _top_level_object_starts(text: str) -> list[int]:
    starts: list[int] = []
    containers: list[str] = []
    in_string = False
    escaped = False

    for index, character in enumerate(text):
        if in_string:
            if escaped:
                escaped = False
            elif character == "\\":
                escaped = True
            elif character == '"':
                in_string = False
            continue

        if character == '"':
            in_string = True
        elif character == "{":
            if not containers:
                starts.append(index)
            containers.append("{")
        elif character == "[":
            containers.append("[")
        elif character in "}]" and containers:
            expected = "{" if character == "}" else "["
            if containers[-1] == expected:
                containers.pop()

    return starts


def extract_json_object(
    content: str,
    *,
    required_root_keys: set[str] | None = None,
) -> dict:
    text = (content or "").strip()

    if not text:
        raise PlannerOutputError("Planner returned empty content.")

    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].strip().startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()

    starts = _top_level_object_starts(text)
    if not starts:
        raise PlannerOutputError(
            "Planner output does not contain a JSON object."
        )

    decoder = json.JSONDecoder()
    first_error: json.JSONDecodeError | None = None

    for start in starts:
        try:
            value, _ = decoder.raw_decode(text, start)
        except json.JSONDecodeError as exc:
            if first_error is None:
                first_error = exc
            continue

        if not isinstance(value, dict):
            continue
        if required_root_keys and not required_root_keys.issubset(value):
            continue
        return value

    if first_error is not None:
        raise PlannerOutputError(
            f"Planner output is not valid JSON: {first_error.msg}"
        ) from first_error

    raise PlannerOutputError(
        "Planner output does not contain the required JSON object."
    )


def parse_candidate(
    target: PlannerTarget,
    content: str,
) -> PlannerCandidate:
    required_keys = _CANDIDATE_ROOT_KEYS[target]
    payload = extract_json_object(content)
    echoed_target = payload.get("target")
    if echoed_target is not None:
        if echoed_target != target:
            raise PlannerOutputError(
                "Planner JSON target does not match the requested target: "
                f"expected={target}, actual={echoed_target}."
            )
        payload = dict(payload)
        payload.pop("target")
    if target == "novel_plan":
        if not required_keys.intersection(payload):
            raise PlannerOutputError(
                "Planner Novel Plan JSON is missing planning fields."
            )
    elif not required_keys.issubset(payload):
        missing = sorted(required_keys.difference(payload))
        raise PlannerOutputError(
            "Planner JSON is missing required root fields: "
            + ", ".join(missing)
        )
    model = candidate_model(target)

    try:
        return model.model_validate(payload)
    except ValidationError as exc:
        raise PlannerOutputError(
            "Planner JSON failed candidate validation: "
            + str(exc)
        ) from exc
