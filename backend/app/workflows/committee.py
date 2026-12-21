from __future__ import annotations

from typing import Any, Iterable, Literal, Sequence

from pydantic import BaseModel, ConfigDict, Field

from app.story_state.obligations import (
    registry_proposal_required,
    registry_transition_satisfies,
)

from .review_json import review_number, review_object
from .schemas import ReviewReport, ReviewSeverity


CriticName = Literal[
    "continuity",
    "character",
    "plot",
    "emotion",
    "pacing",
    "prose",
    "originality",
    "deterministic",
]

SPECIALIZED_CRITICS: tuple[CriticName, ...] = (
    "continuity",
    "character",
    "plot",
    "emotion",
    "pacing",
    "prose",
    "originality",
)


class CommitteeCriticScore(BaseModel):
    """One specialist score with enough provenance for later calibration."""

    model_config = ConfigDict(extra="forbid")

    critic: CriticName
    score: float = Field(ge=0.0, le=100.0)
    finding_count: int = Field(default=0, ge=0)
    evidence_codes: list[str] = Field(default_factory=list, max_length=64)
    source: Literal["deterministic", "llm"] = "deterministic"
    provider: str = ""
    model: str = ""
    prompt_id: str = ""
    prompt_revision: int = Field(default=0, ge=0)
    prompt_sha256: str = ""
    prompt_tokens: int = Field(default=0, ge=0)
    completion_tokens: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)
    latency_ms: float = Field(default=0.0, ge=0.0)
    summary: str = ""


class CommitteeCriticUsage(BaseModel):
    """Token and latency accounting for one committee review round."""

    model_config = ConfigDict(extra="forbid")

    selected: int = Field(default=0, ge=0)
    calls: int = Field(default=0, ge=0)
    failed_calls: int = Field(default=0, ge=0)
    successful_calls: int = Field(default=0, ge=0)
    prompt_tokens: int = Field(default=0, ge=0)
    completion_tokens: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)
    latency_ms: float = Field(default=0.0, ge=0.0)

CommitteeDecision = Literal[
    "pass",
    "targeted_rewrite",
    "review_required",
]


class CommitteeFinding(BaseModel):
    """One normalized finding owned by a single critic."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    finding_id: str = Field(min_length=1, max_length=160)
    critic: CriticName
    code: str = Field(min_length=1, max_length=160)
    severity: ReviewSeverity
    category: str = Field(min_length=1, max_length=160)
    issue: str = Field(min_length=1, max_length=4000)
    evidence: str = Field(min_length=1, max_length=1000)
    recommendation: str = Field(min_length=1, max_length=4000)
    confidence: float = Field(ge=0.0, le=1.0)
    scene_id: str | None = Field(default=None, max_length=160)
    blocking: bool = False
    rewrite_scope: Literal["scene", "chapter", "review"] = "scene"


class CommitteeRewriteScope(BaseModel):
    """Deterministic impact boundary consumed by the Rewrite agent."""

    model_config = ConfigDict(extra="forbid")

    scope: Literal["none", "scene", "chapter", "review"] = "none"
    affected_scene_ids: list[str] = Field(default_factory=list, max_length=64)
    finding_ids: list[str] = Field(default_factory=list, max_length=256)
    critic_names: list[CriticName] = Field(default_factory=list, max_length=8)
    preserve_unaffected_scenes: bool = True


class CommitteeQualityVector(BaseModel):
    """The judge's stable quality vector, kept separate from LLM scores."""

    model_config = ConfigDict(extra="forbid")

    continuity: float = Field(ge=0.0, le=100.0)
    character_consistency: float = Field(ge=0.0, le=100.0)
    world_consistency: float = Field(ge=0.0, le=100.0)
    plot_logic: float = Field(ge=0.0, le=100.0)
    prose_quality: float = Field(ge=0.0, le=100.0)
    pacing: float = Field(ge=0.0, le=100.0)
    emotion: float = Field(ge=0.0, le=100.0)
    originality: float = Field(ge=0.0, le=100.0)
    overall: float = Field(ge=0.0, le=100.0)


class ReviewCommitteeReport(BaseModel):
    """Auditable merge of deterministic checks and the model review."""

    model_config = ConfigDict(extra="forbid")

    decision: CommitteeDecision
    quality_vector: CommitteeQualityVector
    findings: list[CommitteeFinding] = Field(default_factory=list, max_length=256)
    critic_scores: list[CommitteeCriticScore] = Field(
        default_factory=list,
        max_length=16,
    )
    hard_gate_failures: list[str] = Field(default_factory=list, max_length=128)
    targeted_rewrite_plan: list[str] = Field(default_factory=list, max_length=128)
    rewrite_scope: CommitteeRewriteScope = Field(
        default_factory=CommitteeRewriteScope
    )
    reviewed_scene_ids: list[str] = Field(default_factory=list, max_length=64)
    state_change_scene_count: int = Field(default=0, ge=0)
    story_state_proposal_present: bool | None = None
    state_change_projection: Literal[
        "not_declared",
        "proposal_present",
        "proposal_missing_advisory",
    ] = "not_declared"
    story_state_obligation_count: int = Field(default=0, ge=0)
    story_state_overdue_count: int = Field(default=0, ge=0)
    story_state_due_count: int = Field(default=0, ge=0)
    critic_mode: Literal["deterministic", "hybrid"] = "deterministic"
    critic_failures: list[str] = Field(default_factory=list, max_length=32)
    critic_usage: CommitteeCriticUsage = Field(
        default_factory=CommitteeCriticUsage
    )
    critic_budget_tokens: int = Field(default=0, ge=0)
    critic_budget_remaining: int | None = Field(default=None, ge=0)
    # Re-review audit.  A targeted rewrite may run only the specialists that
    # own the affected findings; the protected dimensions are checked against
    # the previous committee vector before the chapter can pass.
    evaluated_critic_names: list[CriticName] = Field(
        default_factory=list,
        max_length=8,
    )
    protected_quality_dimensions: list[str] = Field(
        default_factory=list,
        max_length=16,
    )
    quality_regressions: list[str] = Field(
        default_factory=list,
        max_length=64,
    )


def _critic_for_category(category: str) -> CriticName:
    value = category.strip().lower()
    if any(token in value for token in ("character", "人物", "关系")):
        return "character"
    if any(token in value for token in ("world", "世界", "设定")):
        return "continuity"
    if any(token in value for token in ("plot", "logic", "因果", "情节")):
        return "plot"
    if any(token in value for token in ("emotion", "情绪", "情感")):
        return "emotion"
    if any(token in value for token in ("pace", "pacing", "节奏")):
        return "pacing"
    if any(token in value for token in ("original", "原创", "套路")):
        return "originality"
    return "prose"


class ReviewCommittee:
    """Deterministically merge review output without calling another model."""

    _score_names = (
        "continuity",
        "character_consistency",
        "world_consistency",
        "plot_logic",
        "prose_quality",
        "pacing",
    )

    _reason_critic_map: tuple[tuple[tuple[str, ...], CriticName], ...] = (
        (
            (
                "canon",
                "continuity",
                "timeline",
                "identity",
                "pov",
                "location",
                "participant",
                "future_information",
                "knowledge",
                "world",
            ),
            "continuity",
        ),
        (("character", "relationship", "ooc", "state_change"), "character"),
        (("plot", "causal", "conflict", "reveal", "turning", "solution"), "plot"),
        (("emotion", "emotional", "empathy"), "emotion"),
        (("pacing", "length", "stagnation", "progress"), "pacing"),
        (
            (
                "prose",
                "repetition",
                "duplicate",
                "meta_output",
                "summary",
                "padding",
            ),
            "prose",
        ),
        (("originality", "cliche", "template", "predictable", "套路"), "originality"),
    )

    _critic_recommendations: dict[CriticName, str] = {
        "continuity": "核对 Canon、时间线、视角和场景边界，只修复受影响段落。",
        "character": "核对人物当前动机、关系和状态变化，避免无铺垫的 OOC。",
        "plot": "补足当前行动的因果、阻力和揭露来源，不凭空添加解决方案。",
        "emotion": "补充可观察的情绪刺激、反应和转折，避免直接总结情绪。",
        "pacing": "压缩无推进段落并恢复场景状态变化，保持节奏预算。",
        "prose": "删除重复、元话语和空泛总结，只保留推进叙事的正文。",
        "originality": "替换模板化反应，保留人物与当前处境特有的选择和细节。",
    }

    @classmethod
    def _parse_llm_critic_result(
        cls,
        raw: dict[str, object],
    ) -> tuple[dict[str, object], list[CommitteeFinding]]:
        expected = str(raw.get("critic") or "").strip().lower()
        if expected not in SPECIALIZED_CRITICS:
            raise ValueError(f"unsupported critic: {expected or '<empty>'}")
        content = str(raw.get("content") or "").strip()
        if not content:
            raise ValueError("critic output was empty")
        payload = review_object(content)
        returned = str(payload.get("critic") or expected).strip().lower()
        if returned != expected:
            raise ValueError(
                f"critic identity mismatch: expected {expected}, got {returned}"
            )
        score = round(review_number(payload.get("score"), "critic score"), 2)
        raw_findings = payload.get("findings", [])
        if not isinstance(raw_findings, list):
            raise ValueError("critic findings must be a list")
        findings: list[CommitteeFinding] = []
        allowed_severity = {"critical", "major", "moderate", "minor"}
        allowed_scope = {"scene", "chapter", "review"}
        if len(raw_findings) > 64:
            raise ValueError("critic findings exceed the 64-item review limit")
        for index, item in enumerate(raw_findings, start=1):
            if not isinstance(item, dict):
                raise ValueError(f"critic finding {index} must be an object")
            severity = str(item.get("severity") or "moderate").lower()
            if severity not in allowed_severity:
                raise ValueError(f"invalid critic severity: {severity}")
            scope = str(item.get("rewrite_scope") or "scene").lower()
            if scope not in allowed_scope:
                raise ValueError(f"invalid critic rewrite scope: {scope}")
            code = str(item.get("code") or f"finding_{index}").strip()
            issue = str(item.get("issue") or "").strip()
            evidence = str(item.get("evidence") or "").strip()
            recommendation = str(item.get("recommendation") or "").strip()
            if not issue or not evidence or not recommendation:
                raise ValueError(f"critic finding {index} is missing evidence")
            confidence = review_number(item.get("confidence", 0.5), "critic confidence", 1.0)
            findings.append(
                CommitteeFinding(
                    finding_id=f"llm:{expected}:{code}"[:160],
                    critic=expected,  # type: ignore[arg-type]
                    code=f"llm:{expected}:{code}"[:160],
                    severity=severity,  # type: ignore[arg-type]
                    category=str(item.get("category") or expected)[:160],
                    issue=issue[:4000],
                    evidence=evidence[:1000],
                    recommendation=recommendation[:4000],
                    confidence=confidence,
                    scene_id=(str(item.get("scene_id")).strip() or None)
                    if item.get("scene_id") is not None
                    else None,
                    blocking=(
                        bool(item.get("blocking"))
                        or (severity == "critical" and confidence >= 0.8)
                    ),
                    rewrite_scope=scope,  # type: ignore[arg-type]
                )
            )
        return (
            {
                "critic": expected,
                "score": score,
                "summary": str(payload.get("summary") or "").strip()[:1000],
            },
            findings,
        )

    @classmethod
    def _llm_critic_panel(
        cls,
        results: Sequence[dict[str, object]],
    ) -> tuple[list[CommitteeFinding], list[CommitteeCriticScore], list[str]]:
        findings: list[CommitteeFinding] = []
        scores: list[CommitteeCriticScore] = []
        failures: list[str] = []
        for raw in results:
            critic = str(raw.get("critic") or "").strip().lower()
            explicit_error = str(raw.get("error") or "").strip()
            if explicit_error:
                failures.append(f"{critic or 'unknown'}:{explicit_error[:240]}")
                continue
            try:
                parsed, parsed_findings = cls._parse_llm_critic_result(raw)
            except (TypeError, ValueError) as exc:
                failures.append(f"{critic or 'unknown'}:{str(exc)[:240]}")
                continue
            metadata = raw.get("metadata")
            metadata = metadata if isinstance(metadata, dict) else {}
            usage = raw.get("usage")
            usage = usage if isinstance(usage, dict) else {}
            provenance = metadata.get("prompt_provenance", [])
            provenance = provenance if isinstance(provenance, list) else []
            request_provenance = next(
                (
                    item
                    for item in provenance
                    if isinstance(item, dict)
                    and str(item.get("prompt_id", "")).endswith(".request")
                ),
                {},
            )
            scores.append(
                CommitteeCriticScore(
                    critic=parsed["critic"],  # type: ignore[arg-type]
                    score=float(parsed["score"]),
                    finding_count=len(parsed_findings),
                    evidence_codes=[item.code for item in parsed_findings],
                    source="llm",
                    provider=str(raw.get("provider") or ""),
                    model=str(raw.get("model") or ""),
                    prompt_id=str(request_provenance.get("prompt_id") or ""),
                    prompt_revision=int(request_provenance.get("revision") or 0),
                    prompt_sha256=str(request_provenance.get("rendered_sha256") or ""),
                    prompt_tokens=int(usage.get("prompt_tokens") or 0),
                    completion_tokens=int(usage.get("completion_tokens") or 0),
                    total_tokens=int(usage.get("total_tokens") or 0),
                    latency_ms=float(raw.get("latency_ms") or 0.0),
                    summary=str(parsed.get("summary") or ""),
                )
            )
            findings.extend(parsed_findings)
        return findings, scores, list(dict.fromkeys(failures))

    @classmethod
    def _critic_for_gate_reason(cls, reason: str) -> CriticName:
        normalized = reason.strip().lower()
        for tokens, critic in cls._reason_critic_map:
            if any(token in normalized for token in tokens):
                return critic
        return "prose"

    @classmethod
    def _specialized_gate_findings(
        cls,
        gate_reasons: Sequence[str],
    ) -> tuple[list[CommitteeFinding], list[CommitteeCriticScore]]:
        """Turn deterministic gate evidence into independent critic records.

        This is intentionally a local adapter rather than a second LLM call:
        the same input reason always produces the same critic, score penalty,
        evidence code, and rewrite scope. Future model critics can append
        findings to this panel without changing the Judge contract.
        """

        findings: list[CommitteeFinding] = []
        by_critic: dict[CriticName, list[str]] = {
            critic: [] for critic in SPECIALIZED_CRITICS
        }
        for raw_reason in gate_reasons:
            reason = str(raw_reason).strip()
            if not reason:
                continue
            critic = cls._critic_for_gate_reason(reason)
            code = f"deterministic_gate:{reason}"[:160]
            if code in by_critic[critic]:
                continue
            by_critic[critic].append(code)
            scene_id = None
            rewrite_scope: Literal["scene", "chapter", "review"] = "chapter"
            invalid_review_evidence = reason.startswith("review_evidence_not_in_current_content:")
            recommendation = cls._critic_recommendations[critic]
            length_parts = reason.removeprefix("chapter_boundary:").split(":")
            if (
                len(length_parts) == 3
                and length_parts[1].isdigit()
                and length_parts[2].isdigit()
            ):
                actual, limit = length_parts[1:]
                if length_parts[0] in {
                    "content_length_below_target", "content_length_below_boundary",
                }:
                    recommendation = (
                        f"当前正文为{actual}个非空白字符，需补足至至少{limit}个。"
                        "完整替换正文，在计划授权的既有场景节拍内、首次收束前补足必要动作、"
                        "观察或因果衔接；不得新增计划外情节、重复注水或在收束后追加。"
                    )
                elif length_parts[0] == "content_length_above_boundary":
                    recommendation = (
                        f"当前正文为{actual}个非空白字符，需压缩至不超过{limit}个。"
                        "保留计划要求的事实、场景节拍和唯一收束，删除重复和无推进段落。"
                    )
            if invalid_review_evidence:
                rewrite_scope = "review"
                recommendation = "重新核对当前正文的审核引文；保留真实问题，禁止据此直接改写正文。"
            elif reason.startswith("scene:"):
                parts = reason.split(":", 2)
                if len(parts) >= 2:
                    scene_id = parts[1] or None
                rewrite_scope = "scene"
            findings.append(
                CommitteeFinding(
                    finding_id=code,
                    critic=critic,
                    code=code,
                    # Deterministic hard gates remain blocking, but they do
                    # not silently escalate a normal rewrite into human
                    # review. The existing Judge policy decides that only
                    # from explicit model-critical findings.
                    severity="major",
                    category=f"{critic}_critic",
                    issue=f"{critic.title()} Critic detected deterministic gate: {reason}",
                    evidence=reason,
                    recommendation=recommendation,
                    confidence=1.0,
                    scene_id=scene_id,
                    blocking=True,
                    rewrite_scope=rewrite_scope,
                )
            )

        scores: list[CommitteeCriticScore] = []
        for critic in SPECIALIZED_CRITICS:
            codes = by_critic[critic]
            # Every deterministic defect costs 12 points. Hard-gate severity
            # is carried separately, so score penalties remain predictable.
            penalty = sum(
                12
                for code in codes
            )
            scores.append(
                CommitteeCriticScore(
                    critic=critic,
                    score=max(0.0, 100.0 - penalty),
                    finding_count=len(codes),
                    evidence_codes=codes,
                    source="deterministic",
                )
            )
        return findings, scores

    @classmethod
    def _model_findings(cls, report: ReviewReport) -> list[CommitteeFinding]:
        findings: list[CommitteeFinding] = []
        for index, issue in enumerate(report.issues, start=1):
            critic = _critic_for_category(issue.category)
            findings.append(
                CommitteeFinding(
                    finding_id=(issue.issue_id.strip() or f"MODEL-{index:03d}"),
                    critic=critic,
                    code=f"model_issue:{issue.issue_id.strip() or index}",
                    severity=issue.severity,
                    category=issue.category,
                    issue=issue.issue,
                    evidence=issue.evidence,
                    recommendation=issue.recommendation,
                    confidence=0.75 if issue.severity in {"critical", "major"} else 0.6,
                    blocking=issue.severity == "critical",
                    rewrite_scope="chapter" if issue.severity in {"critical", "major"} else "scene",
                )
            )
        return findings

    @classmethod
    def _scene_findings(
        cls,
        scene_validations: Sequence[dict[str, object]],
    ) -> tuple[list[CommitteeFinding], list[str], list[str]]:
        # A retry may produce several candidates. Only the latest candidate
        # for each scene is authoritative for this review round.
        latest: dict[str, dict[str, object]] = {}
        for raw in scene_validations:
            scene_id = str(raw.get("scene_id") or "").strip()
            if not scene_id:
                continue
            previous = latest.get(scene_id)
            retry = int(raw.get("retry_index") or 0)
            if previous is None or retry >= int(previous.get("retry_index") or 0):
                latest[scene_id] = dict(raw)

        findings: list[CommitteeFinding] = []
        hard_failures: list[str] = []
        plan: list[str] = []
        for scene_id, raw in sorted(latest.items()):
            valid = bool(raw.get("valid", raw.get("validation_valid", False)))
            codes = raw.get("violation_codes", [])
            if not isinstance(codes, list):
                codes = []
            for code_value in codes:
                code = str(code_value).strip()
                if not code:
                    continue
                hard_code = f"scene_contract:{scene_id}:{code}"
                hard_failures.append(hard_code)
                plan.append(f"scene:{scene_id}:{code}")
                findings.append(
                    CommitteeFinding(
                        finding_id=hard_code,
                        critic="deterministic",
                        code=hard_code,
                        severity="major",
                        category="scene_contract",
                        issue=f"Scene Contract validation failed: {code}",
                        evidence=str(raw.get("evidence") or code),
                        recommendation="Rewrite only this scene and rerun its contract validator.",
                        confidence=1.0,
                        scene_id=scene_id,
                        blocking=True,
                        rewrite_scope="scene",
                    )
                )
            if not valid and not codes:
                hard_code = f"scene_contract:{scene_id}:invalid"
                hard_failures.append(hard_code)
                plan.append(f"scene:{scene_id}:invalid")
                findings.append(
                    CommitteeFinding(
                        finding_id=hard_code,
                        critic="deterministic",
                        code=hard_code,
                        severity="major",
                        category="scene_contract",
                        issue="Scene Contract validator did not produce a valid candidate.",
                        evidence="scene validation valid=false",
                        recommendation="Regenerate the current scene within its retry budget.",
                        confidence=1.0,
                        scene_id=scene_id,
                        blocking=True,
                        rewrite_scope="scene",
                    )
                )
        return findings, list(dict.fromkeys(hard_failures)), list(dict.fromkeys(plan))

    @classmethod
    def _story_state_obligation_findings(
        cls,
        obligations: Sequence[dict[str, object]],
        report: ReviewReport,
    ) -> tuple[list[CommitteeFinding], list[str]]:
        """Turn missed narrative windows into auditable hard gates.

        Early due windows remain advisory. On the last legal chapter,
        grounding explicitly requires an evidenced transition so missing
        extraction cannot silently turn into unrepairable historical debt.
        StoryStateService still validates the proposal and its window.
        """

        covered: dict[str, dict[str, str]] = {
            "thread": {
                item.thread_id: item.after
                for item in report.story_state_proposal.thread_changes
            }
            if report.story_state_proposal
            else {},
            "foreshadow": {
                item.foreshadow_id: item.after
                for item in report.story_state_proposal.foreshadow_changes
            }
            if report.story_state_proposal
            else {},
            "question": {
                item.question_id: item.after
                for item in report.story_state_proposal.question_changes
            }
            if report.story_state_proposal
            else {},
        }
        findings: list[CommitteeFinding] = []
        failures: list[str] = []
        for raw in obligations:
            issue_type = str(raw.get("issue_type") or "").strip()
            registry_id = str(raw.get("registry_id") or "").strip()
            if not registry_proposal_required(raw) or not registry_id:
                continue
            # Keep historical overdue debt visible in the report, but do not
            # demand a transition outside the registry's authorized chapter
            # window.  The authoritative Story State validator still rejects
            # any attempted out-of-window proposal.
            if raw.get("current_chapter_actionable", True) is False:
                continue
            registry_type = issue_type.split("_", 1)[0]
            if registry_type not in covered:
                continue
            # A proposal is an explicit author/model decision to address the
            # obligation in this chapter. Accepted projection still performs
            # the authoritative transition/window/evidence validation.
            if registry_transition_satisfies(
                raw, covered[registry_type].get(registry_id),
            ):
                continue
            code = f"story_state_obligation:{registry_id}:{issue_type}"
            failures.append(code)
            importance = max(
                0.0,
                min(1.0, float(raw.get("importance") or 0.0)),
            )
            resolution_overdue = issue_type.endswith(
                "resolution_overdue"
            )
            blocking = resolution_overdue and importance >= 0.9
            findings.append(
                CommitteeFinding(
                    finding_id=code,
                    critic="deterministic",
                    code=code,
                    severity="critical" if blocking else "major",
                    category="story_state_obligation",
                    issue=(
                        "Narrative obligation is required without a matching "
                        f"state proposal: {registry_id}"
                    ),
                    evidence=str(raw.get("detail") or issue_type),
                    recommendation=(
                        "Address the required setup/payoff/resolution in this "
                        "chapter or pause for author review; do not claim it "
                        "occurred without exact prose evidence."
                    ),
                    confidence=1.0,
                    scene_id=None,
                    blocking=blocking,
                    rewrite_scope="review" if blocking else "chapter",
                )
            )
        return findings, list(dict.fromkeys(failures))

    @classmethod
    def quality_vector(cls, report: ReviewReport, critic_scores: list[CommitteeCriticScore]) -> CommitteeQualityVector:
        """Use the same score calculation for live review and offline evidence replay."""
        base = {name: float(getattr(report.scores, name)) for name in cls._score_names}
        critic_score_map: dict[CriticName, float] = {}
        for item in critic_scores:
            critic_score_map[item.critic] = min(
                critic_score_map.get(item.critic, 100.0),
                item.score,
            )
        vector_values = dict(base)
        dimension_critic_map = {
            "continuity": "continuity",
            "character_consistency": "character",
            "world_consistency": "continuity",
            "plot_logic": "plot",
            "prose_quality": "prose",
            "pacing": "pacing",
        }
        for dimension, critic in dimension_critic_map.items():
            vector_values[dimension] = min(
                vector_values[dimension],
                critic_score_map.get(critic, 100.0),
            )
        return CommitteeQualityVector(
            **vector_values,
            emotion=min(
                base["character_consistency"],
                critic_score_map.get("emotion", 100.0),
            ),
            originality=min(
                base["prose_quality"],
                critic_score_map.get("originality", 100.0),
            ),
            overall=min(
                float(report.scores.overall),
                min(
                    [
                        *vector_values.values(),
                        critic_score_map.get("emotion", 100.0),
                        critic_score_map.get("originality", 100.0),
                    ]
                ),
            ),
        )

    @classmethod
    def evaluate(
        cls,
        report: ReviewReport,
        *,
        scene_validations: Sequence[dict[str, object]] = (),
        deterministic_gate_reasons: Iterable[str] = (),
        minimum_overall_score: float = 80.0,
        minimum_dimension_score: float = 70.0,
        story_state_proposal_present: bool | None = None,
        llm_critic_results: Sequence[dict[str, object]] = (),
        critic_mode: Literal["deterministic", "hybrid"] = "deterministic",
        critic_budget_tokens: int = 0,
        critic_budget_remaining: int | None = None,
        evaluated_critic_names: Sequence[str] = (),
        protected_quality_vector: CommitteeQualityVector | None = None,
        protected_quality_dimensions: Sequence[str] = (),
        story_state_obligations: Sequence[dict[str, object]] = (),
    ) -> ReviewCommitteeReport:
        findings = cls._model_findings(report)
        scene_findings, scene_failures, scene_plan = cls._scene_findings(scene_validations)
        findings.extend(scene_findings)
        obligation_findings, obligation_failures = (
            cls._story_state_obligation_findings(
                story_state_obligations,
                report,
            )
        )
        findings.extend(obligation_findings)
        gate_reasons = [
            str(item).strip()
            for item in deterministic_gate_reasons
            if str(item).strip()
        ]
        specialized_findings, critic_scores = cls._specialized_gate_findings(
            gate_reasons
        )
        findings.extend(specialized_findings)
        llm_findings, llm_scores, critic_failures = cls._llm_critic_panel(
            llm_critic_results
        )
        findings.extend(llm_findings)
        critic_scores.extend(llm_scores)
        critic_usage = CommitteeCriticUsage(
            selected=len(llm_critic_results),
            calls=sum(
                1
                for item in llm_critic_results
                if not bool(
                    isinstance(item.get("metadata"), dict)
                    and item["metadata"].get("critic_budget_exhausted")
                )
            ),
            failed_calls=len(critic_failures),
            successful_calls=len(llm_scores),
            prompt_tokens=sum(
                int((item.get("usage") or {}).get("prompt_tokens") or 0)
                for item in llm_critic_results
                if isinstance(item.get("usage"), dict)
            ),
            completion_tokens=sum(
                int((item.get("usage") or {}).get("completion_tokens") or 0)
                for item in llm_critic_results
                if isinstance(item.get("usage"), dict)
            ),
            total_tokens=sum(
                int((item.get("usage") or {}).get("total_tokens") or 0)
                for item in llm_critic_results
                if isinstance(item.get("usage"), dict)
            ),
            latency_ms=sum(
                float(item.get("latency_ms") or 0.0)
                for item in llm_critic_results
            ),
        )
        hard_failures = list(
            dict.fromkeys(
                gate_reasons + scene_failures + obligation_failures
            )
        )
        state_change_scene_count = sum(
            1
            for item in scene_validations
            if isinstance(item.get("state_change_types"), list)
            and item.get("state_change_types")
        )
        if state_change_scene_count and story_state_proposal_present:
            state_change_projection = "proposal_present"
        elif state_change_scene_count:
            state_change_projection = "proposal_missing_advisory"
        else:
            state_change_projection = "not_declared"

        vector = cls.quality_vector(report, critic_scores)
        quality_dimensions = (*cls._score_names, "emotion", "originality")
        low_score = vector.overall < minimum_overall_score or any(
            getattr(vector, name) < minimum_dimension_score
            for name in quality_dimensions
        )
        blocking = any(item.blocking for item in findings) or bool(hard_failures)
        unresolved = bool(findings) or low_score or not report.approved
        if critic_failures:
            decision = "review_required"
        elif blocking and any(item.severity == "critical" or item.rewrite_scope == "review" for item in findings):
            decision: CommitteeDecision = "review_required"
        elif blocking or unresolved:
            decision = "targeted_rewrite"
        else:
            decision = "pass"

        plan = list(dict.fromkeys(
            scene_plan
            + [f"hard_gate:{item}" for item in hard_failures]
            + [
                f"finding:{item.finding_id}"
                for item in findings
                if item.rewrite_scope != "review"
            ]
        ))
        if not report.approved:
            plan.append("review:not_approved")
        if low_score:
            plan.extend(
                f"score:{name}"
                for name in quality_dimensions
                if getattr(vector, name) < minimum_dimension_score
            )
            if vector.overall < minimum_overall_score:
                plan.append("score:overall")
        plan.extend(f"critic_failed:{item}" for item in critic_failures)
        plan = list(dict.fromkeys(plan))
        rewrite_findings = [
            item
            for item in findings
            if item.rewrite_scope in {"scene", "chapter", "review"}
        ]
        if any(item.rewrite_scope == "review" for item in rewrite_findings):
            rewrite_scope = "review"
        elif any(item.rewrite_scope == "chapter" for item in rewrite_findings):
            rewrite_scope = "chapter"
        elif rewrite_findings:
            rewrite_scope = "scene"
        else:
            # A score-only failure has no safe scene coordinate. Treat it as
            # chapter-scoped so the rewrite agent cannot pretend a local edit
            # repaired an unlocalized quality deficit.
            rewrite_scope = "chapter" if low_score or not report.approved else "none"
        rewrite_boundary = CommitteeRewriteScope(
            scope=rewrite_scope,
            affected_scene_ids=sorted({
                item.scene_id
                for item in rewrite_findings
                if item.scene_id
            }),
            finding_ids=[item.finding_id for item in rewrite_findings],
            critic_names=list(dict.fromkeys(item.critic for item in rewrite_findings)),
            preserve_unaffected_scenes=rewrite_scope in {"none", "scene"},
        )
        normalized_evaluated = [
            item
            for item in dict.fromkeys(
                str(value).strip().lower()
                for value in evaluated_critic_names
                if str(value).strip().lower() in SPECIALIZED_CRITICS
            )
        ]
        protected_dimensions = [
            item
            for item in dict.fromkeys(
                str(value).strip()
                for value in protected_quality_dimensions
                if str(value).strip() in {
                    *quality_dimensions,
                }
            )
        ]
        quality_regressions: list[str] = []
        if protected_quality_vector is not None:
            for dimension in protected_dimensions:
                previous = float(getattr(protected_quality_vector, dimension))
                current = float(getattr(vector, dimension))
                # A previously passing dimension must not fall below the
                # current quality gate after a targeted rewrite.  We do not
                # reject harmless score noise while it remains above the
                # configured threshold.
                if (
                    previous >= minimum_dimension_score
                    and current < minimum_dimension_score
                ):
                    quality_regressions.append(
                        f"{dimension}:{previous:g}->{current:g}"
                    )
        if quality_regressions:
            decision = "review_required"
            plan.extend(
                f"quality_regression:{item}"
                for item in quality_regressions
            )
        return ReviewCommitteeReport(
            decision=decision,
            quality_vector=vector,
            findings=findings,
            critic_scores=critic_scores,
            hard_gate_failures=hard_failures,
            targeted_rewrite_plan=plan,
            rewrite_scope=rewrite_boundary,
            reviewed_scene_ids=sorted({
                str(item.get("scene_id"))
                for item in scene_validations
                if str(item.get("scene_id") or "").strip()
            }),
            state_change_scene_count=state_change_scene_count,
            story_state_proposal_present=story_state_proposal_present,
            state_change_projection=state_change_projection,
            story_state_obligation_count=len(story_state_obligations),
            story_state_overdue_count=sum(
                "overdue" in str(item.get("issue_type") or "")
                for item in story_state_obligations
            ),
            story_state_due_count=sum(
                str(item.get("issue_type") or "").endswith("_due")
                for item in story_state_obligations
            ),
            critic_mode=critic_mode,
            critic_failures=critic_failures,
            critic_usage=critic_usage,
            critic_budget_tokens=max(0, int(critic_budget_tokens)),
            critic_budget_remaining=(
                max(0, int(critic_budget_remaining))
                if critic_budget_remaining is not None
                else None
            ),
            evaluated_critic_names=normalized_evaluated,  # type: ignore[arg-type]
            protected_quality_dimensions=protected_dimensions,
            quality_regressions=quality_regressions,
        )
