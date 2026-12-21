from __future__ import annotations

import hashlib
import json
from typing import Any

from app.chapter_length import scene_targets
from app.novels.schemas import ChapterPlan

from .schemas import SceneContract, ScenePlan, SceneStateChange


class SceneEngineConflictError(ValueError):
    pass


def _digest(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(
            value,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()


class ScenePlanner:
    """Compile accepted Chapter Plan beats into deterministic Scene contracts."""

    MAX_SCENES = 12

    @staticmethod
    def _rhythm(metadata: dict[str, Any], order: int, total: int) -> str:
        value = str(metadata.get("rhythm", "")).strip().lower()
        if value in {
            "quiet",
            "build",
            "tension",
            "revelation",
            "aftermath",
            "release",
            "climax",
        }:
            return value
        if order == total and total > 1:
            return "revelation"
        if order == 1:
            return "build"
        return "tension"

    @staticmethod
    def _required_changes(
        beat: Any,
        *,
        turning_point: str,
    ) -> list[SceneStateChange]:
        raw = beat.metadata.get("state_changes", [])
        if not isinstance(raw, list) or len(raw) > 8 or any(not isinstance(item, dict) for item in raw):
            raise SceneEngineConflictError(
                f"Invalid state_changes metadata for {beat.beat_id}: expected at most 8 objects"
            )
        if raw:
            parsed: list[SceneStateChange] = []
            for item in raw:
                try:
                    parsed.append(SceneStateChange.model_validate(item))
                except ValueError as exc:
                    raise SceneEngineConflictError(
                        f"Invalid state_changes metadata for {beat.beat_id}: {exc}"
                    ) from exc
            return parsed
        change_type = str(beat.metadata.get("state_change_type", "action"))
        if change_type not in {
            "action",
            "knowledge",
            "relationship",
            "emotion",
            "resource",
            "decision",
        }:
            change_type = "action"
        return [
            SceneStateChange(
                change_type=change_type,
                summary=turning_point,
                evidence_target=str(beat.metadata.get("evidence_target", "")),
            )
        ]

    @staticmethod
    def _marker_list(
        metadata: dict[str, Any],
        key: str,
    ) -> list[str]:
        value = metadata.get(key, [])
        if isinstance(value, str):
            value = [value]
        if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
            raise SceneEngineConflictError(f"Invalid {key} metadata: expected strings")
        limit = 32 if key in {"required_terms", "forbidden_terms", "reserved_terms"} else 16
        if len(value) > limit:
            raise SceneEngineConflictError(f"Invalid {key} metadata: maximum {limit} markers")
        return list(dict.fromkeys(item.strip() for item in value if item.strip()))

    @classmethod
    def _quality_contract(cls, metadata: dict[str, Any]) -> dict[str, Any]:
        value = metadata.get("quality_contract", {})
        return dict(value) if isinstance(value, dict) else {}

    def compile(self, chapter: ChapterPlan) -> ScenePlan:
        beats = chapter.scene_beats[: self.MAX_SCENES]
        if not beats:
            raise SceneEngineConflictError(
                "Chapter Plan must contain at least one scene beat."
            )
        if len(beats) != len(chapter.scene_beats):
            raise SceneEngineConflictError(
                f"Chapter Plan has more than {self.MAX_SCENES} scene beats."
            )
        orders = [beat.order for beat in beats]
        if len(set(orders)) != len(orders):
            raise SceneEngineConflictError(
                "Chapter Plan scene beat orders must be unique."
            )
        ordered = sorted(beats, key=lambda beat: (beat.order, beat.beat_id))
        if [beat.order for beat in ordered] != list(range(1, len(ordered) + 1)):
            raise SceneEngineConflictError(
                "Chapter Plan scene beat orders must start at 1 and be contiguous."
            )
        # Scene identity follows planning content and coordinates, not storage
        # timestamps or a transient stale flag. This keeps retries and
        # reloaded plans idempotent while still changing the digest whenever
        # an accepted Chapter Plan field changes.
        source = chapter.model_dump(mode="json")
        source = {
            key: value
            for key, value in source.items()
            if key not in {"created_at", "updated_at", "is_stale"}
        }
        source_digest = _digest(source)
        targets = scene_targets(chapter.target_word_count, len(ordered))
        contracts: list[SceneContract] = []
        prior_state = chapter.opening_state.strip() or "章节开始时的既定状态"
        for index, beat in enumerate(ordered):
            metadata = dict(beat.metadata or {})
            quality_contract = self._quality_contract(metadata)
            marker_source = {**quality_contract, **metadata}
            turning_point = str(
                metadata.get("turning_point")
                or metadata.get("exit_state")
                or beat.summary
                or beat.purpose
                or beat.title
            ).strip()
            exit_state = str(
                metadata.get("exit_state")
                or f"完成场景{index + 1}：{turning_point}"
            ).strip()
            if exit_state == prior_state:
                exit_state = f"{exit_state}（状态推进）"
            objective = str(beat.purpose or beat.summary or beat.title).strip()
            reveal = str(
                metadata.get("reveal")
                or (chapter.reveal if index == len(ordered) - 1 else "")
            ).strip()
            contract = SceneContract(
                scene_id=f"scene_{chapter.chapter_plan_id}_{chapter.revision}_{beat.beat_id}",
                chapter_plan_id=chapter.chapter_plan_id,
                chapter_plan_revision=chapter.revision,
                chapter_number=chapter.chapter_number,
                order=index + 1,
                beat_id=beat.beat_id,
                title=beat.title,
                pov_character_id=chapter.pov_character_id,
                pov_character_name=chapter.pov_character_name,
                participant_ids=list(dict.fromkeys(
                    [item for item in [chapter.pov_character_id, *beat.character_ids] if item]
                )),
                location_id=beat.location_id,
                time=str(
                    marker_source.get("time")
                    or marker_source.get("time_label")
                    or ""
                ).strip(),
                pov_markers=self._marker_list(
                    marker_source,
                    "pov_markers",
                ),
                location_markers=self._marker_list(
                    marker_source,
                    "location_markers",
                ),
                time_markers=self._marker_list(
                    marker_source,
                    "time_markers",
                ),
                participant_markers=(
                    dict(marker_source.get("participant_markers", {}))
                    if isinstance(marker_source.get("participant_markers", {}), dict)
                    else {}
                ),
                required_terms=self._marker_list(
                    marker_source,
                    "required_terms",
                ),
                forbidden_terms=self._marker_list(
                    marker_source,
                    "forbidden_terms",
                ),
                reserved_terms=self._marker_list(
                    marker_source,
                    "reserved_terms",
                ),
                state_change_markers=self._marker_list(
                    marker_source,
                    "state_change_markers",
                ),
                closing_state_markers=self._marker_list(
                    marker_source,
                    "closing_state_markers",
                ),
                rhythm=self._rhythm(metadata, index + 1, len(ordered)),
                surface_objective=objective or "推进当前场景目标",
                conflict=chapter.conflict,
                information_reveal=reveal,
                turning_point=turning_point,
                opening_state=prior_state,
                exit_state=exit_state,
                required_changes=self._required_changes(
                    beat,
                    turning_point=turning_point,
                ),
                target_word_count=targets[index],
                source_digest=source_digest,
            )
            contracts.append(contract)
            prior_state = exit_state
        return ScenePlan(
            chapter_plan_id=chapter.chapter_plan_id,
            chapter_plan_revision=chapter.revision,
            chapter_number=chapter.chapter_number,
            source_digest=source_digest,
            scenes=contracts,
        )
