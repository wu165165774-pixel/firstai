from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable, Sequence
from typing import Any

from .schemas import (
    SceneContract,
    ScenePlan,
    SceneValidationIssue,
    SceneValidationResult,
)


def _content_hash(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _normalise(value: str) -> str:
    return re.sub(r"\s+", "", str(value or "")).strip()


def _markers(value: Iterable[Any]) -> tuple[str, ...]:
    return tuple(
        marker
        for marker in (_normalise(item) for item in value)
        if marker
    )


class SceneContractValidator:
    """Validate one generated scene against its immutable contract.

    The validator deliberately only enforces explicit markers supplied by
    planning. Canonical IDs alone are not searched for in prose, because an
    ID such as ``char_001`` is normally absent from narrative text. This keeps
    the check deterministic without inventing a name-resolution heuristic.
    """

    @staticmethod
    def _issue(
        contract: SceneContract,
        code: str,
        message: str,
        evidence: str = "",
    ) -> SceneValidationIssue:
        return SceneValidationIssue(
            code=code,
            message=message,
            evidence=evidence[:500],
            scene_id=contract.scene_id,
        )

    @staticmethod
    def _contains_any(content: str, markers: Sequence[str]) -> str | None:
        for marker in markers:
            if marker in content:
                return marker
        return None

    @staticmethod
    def prose_requirements(contract: SceneContract) -> list[tuple[str, tuple[str, ...]]]:
        """Explicit positive checks that survive a complete chapter rewrite.

        Each evidence target is required independently. Alternative state or
        closing markers form an any-of group, never a substitute for a target.
        These are lexical checks, not proof that a discovery actually occurred.
        """
        checks = [
            ("missing_required_term", (marker,))
            for marker in _markers(contract.required_terms)
        ]
        checks.extend(
            ("required_state_change_missing", (marker,))
            for marker in _markers(item.evidence_target for item in contract.required_changes)
        )
        for code, values in (
            ("required_state_change_missing", contract.state_change_markers),
            ("closing_state_missing", contract.closing_state_markers),
        ):
            markers = _markers(values)
            if markers:
                checks.append((code, markers))
        return list(dict.fromkeys(checks))

    def validate_requirements(
        self, contract: SceneContract, content: str,
    ) -> SceneValidationResult:
        """Recheck retained requirements without guessing final scene boundaries.

        A full rewrite no longer has reliable segment offsets. Scene-local
        prohibitions, participants and future leakage remain segment checks.
        """
        compact = _normalise(content)
        issues = [
            self._issue(
                contract, code,
                "Required prose evidence is missing: " + " | ".join(markers),
                " | ".join(markers),
            )
            for code, markers in self.prose_requirements(contract)
            if self._contains_any(compact, markers) is None
        ]
        return SceneValidationResult(
            scene_id=contract.scene_id, valid=not issues,
            content_hash=_content_hash(content), issues=issues,
        )

    def validate(
        self,
        contract: SceneContract,
        content: str,
        *,
        future_contracts: Sequence[SceneContract] = (),
        chapter_closing_state: str = "",
        is_final_scene: bool = False,
    ) -> SceneValidationResult:
        """Return all violations; no mutation or persistence occurs."""

        raw_content = str(content or "")
        compact_content = _normalise(raw_content)
        issues: list[SceneValidationIssue] = []

        if not compact_content:
            issues.append(
                self._issue(contract, "empty_content", "Scene prose is empty.")
            )

        requirement_issues = self.validate_requirements(contract, raw_content).issues
        issues.extend(item for item in requirement_issues if item.code == "missing_required_term")
        for marker in _markers(contract.forbidden_terms):
            if marker in compact_content:
                issues.append(
                    self._issue(
                        contract,
                        "forbidden_term",
                        f"Forbidden scene term is present: {marker}",
                        marker,
                    )
                )

        # A scene may not realize a marker reserved by a later scene. This is
        # stricter than semantic model review and intentionally fail-closed.
        for later in future_contracts:
            for marker in _markers(later.reserved_terms):
                if marker in compact_content:
                    issues.append(
                        self._issue(
                            contract,
                            "future_information_leakage",
                            f"Future scene information appeared early: {marker}",
                            marker,
                        )
                    )

        # A character name is descriptive metadata by default. Planning must
        # provide ``pov_markers`` when it wants a deterministic text-level
        # POV assertion (first-person scenes often never repeat the name).
        pov_markers = _markers(contract.pov_markers)
        if pov_markers and self._contains_any(compact_content, pov_markers) is None:
            issues.append(
                self._issue(
                    contract,
                    "pov_violation",
                    "The configured POV marker is absent from the scene prose.",
                    ", ".join(pov_markers),
                )
            )

        location_markers = _markers(contract.location_markers)
        if location_markers and self._contains_any(compact_content, location_markers) is None:
            issues.append(
                self._issue(
                    contract,
                    "location_violation",
                    "The configured location marker is absent from the scene prose.",
                    ", ".join(location_markers),
                )
            )

        time_markers = _markers(contract.time_markers)
        if time_markers and self._contains_any(compact_content, time_markers) is None:
            issues.append(
                self._issue(
                    contract,
                    "time_boundary_violation",
                    "The configured scene-time marker is absent from the scene prose.",
                    ", ".join(time_markers),
                )
            )

        for participant_id in contract.participant_ids:
            markers = _markers(contract.participant_markers.get(participant_id, []))
            if markers and self._contains_any(compact_content, markers) is None:
                issues.append(
                    self._issue(
                        contract,
                        "missing_participant",
                        f"Participant {participant_id} has no configured prose marker.",
                        ", ".join(markers),
                    )
                )

        issues.extend(item for item in requirement_issues if item.code != "missing_required_term")

        # Preserve order while deduplicating repeated checks from overlapping
        # marker lists. A stable result is important for idempotent retries.
        deduped: list[SceneValidationIssue] = []
        seen: set[tuple[str, str]] = set()
        for issue in issues:
            key = (issue.code, issue.evidence)
            if key not in seen:
                seen.add(key)
                deduped.append(issue)

        return SceneValidationResult(
            scene_id=contract.scene_id,
            valid=not deduped,
            content_hash=_content_hash(raw_content),
            issues=deduped,
        )

    def validate_plan(
        self,
        plan: ScenePlan,
        scene_contents: Sequence[str],
    ) -> list[SceneValidationResult]:
        """Validate a complete scene sequence without writing any state."""

        if len(scene_contents) != len(plan.scenes):
            raise ValueError(
                "scene_contents must contain exactly one item per Scene Contract"
            )
        results: list[SceneValidationResult] = []
        for index, (contract, content) in enumerate(
            zip(plan.scenes, scene_contents, strict=True)
        ):
            results.append(
                self.validate(
                    contract,
                    content,
                    future_contracts=plan.scenes[index + 1 :],
                    is_final_scene=index == len(plan.scenes) - 1,
                )
            )
        return results
