from __future__ import annotations

from textwrap import dedent
from typing import Literal

from app.agents.llm_specialized_agent import LLMSpecializedAgent
from app.llm.schemas import ReasoningEffort


CriticName = Literal[
    "continuity",
    "character",
    "plot",
    "emotion",
    "pacing",
    "prose",
    "originality",
]


_CRITIC_PROFILES: dict[CriticName, tuple[str, str]] = {
    "continuity": (
        "continuity and canon",
        "Check identity, timeline, POV, locations, knowledge boundaries, and the grounded scene contract.",
    ),
    "character": (
        "character and relationship",
        "Check current motivation, decisions, voice, directional relationships, and state changes for OOC behavior.",
    ),
    "plot": (
        "plot causality",
        "Check goals, resistance, escalation, reveals, turning points, and whether outcomes have supplied causes.",
    ),
    "emotion": (
        "emotion",
        "Check whether stimuli produce observable, character-specific emotional reactions and meaningful changes.",
    ),
    "pacing": (
        "pacing and progression",
        "Check scene purpose, rhythm, information progress, repetition, quiet/build/tension balance, and ending movement.",
    ),
    "prose": (
        "prose",
        "Check clarity, concrete detail, sentence variety, dialogue, empty summary, repetition, and meta output.",
    ),
    "originality": (
        "originality",
        "Check template-like beats, predictable reactions, stock metaphors, and whether choices arise from this story's specifics.",
    ),
}


class SpecializedCriticAgent(LLMSpecializedAgent):
    """One independently routed, JSON-only quality critic.

    Critic instances are created lazily by AgentManager so the public legacy
    agent catalog remains stable while Chapter Workflow can opt into the R5
    committee. Each instance has its own prompt identity and model call.
    """

    def __init__(self, llm_manager, critic: CriticName) -> None:
        if critic not in _CRITIC_PROFILES:
            raise ValueError(f"Unsupported critic: {critic}")
        super().__init__(llm_manager)
        self.critic = critic
        self._ensure_prompt_revisions()

    def _ensure_prompt_revisions(self) -> None:
        # Critic prompts are registered on first use so the legacy public
        # catalog remains unchanged until the optional panel is actually run.
        from app.prompts.bootstrap import prompt_registry

        label, _ = _CRITIC_PROFILES[self.critic]
        for suffix, description in (
            ("system", f"{label.title()} specialist critic system instruction."),
            ("request", f"{label.title()} specialist critic request."),
        ):
            prompt_id = f"agent.{self.name}.{suffix}"
            try:
                prompt_registry.select(prompt_id)
            except Exception:
                prompt_registry.register(
                    prompt_id=prompt_id,
                    revision=1,
                    category="agent",
                    description=description,
                )

    @property
    def name(self) -> str:
        return f"critic_{self.critic}"

    @property
    def description(self) -> str:
        label, _ = _CRITIC_PROFILES[self.critic]
        return f"Independent {label} critic for the Review Committee."

    @property
    def memory_types(self) -> frozenset[str]:
        return frozenset({"character", "world", "short_term"})

    @property
    def grounding_label(self) -> str:
        return "Review Committee grounding"

    @property
    def execution_mode(self) -> str:
        return "specialized_critic"

    @property
    def recommended_reasoning_effort(self) -> ReasoningEffort:
        return "medium"

    def _system_prompt(self) -> str:
        label, focus = _CRITIC_PROFILES[self.critic]
        return dedent(
            f"""
            You are NovelForge's independent {label} Critic.

            Review only the supplied chapter and authoritative grounding.
            Your specialist focus is: {focus}

            Canon, accepted manuscript continuity, and the grounded Chapter
            Plan are evidence. Do not invent missing facts or rewrite prose.
            Separate a confirmed defect from a creative preference. Every
            finding must cite a short exact excerpt or an explicit contract
            marker from the supplied material. If evidence is insufficient,
            return no finding. Do not let another critic's dimension affect
            your score.

            Return exactly one JSON object, without Markdown or code fences:
            {{
              "critic": "{self.critic}",
              "score": 0,
              "summary": "short specialist summary",
              "findings": [
                {{
                  "code": "stable_short_code",
                  "severity": "critical|major|moderate|minor",
                  "category": "specialist category",
                  "issue": "specific defect",
                  "evidence": "exact short excerpt or contract marker",
                  "recommendation": "targeted correction",
                  "confidence": 0.0,
                  "scene_id": null,
                  "blocking": false,
                  "rewrite_scope": "scene|chapter|review"
                }}
              ]
            }}

            Score from 0 to 100. Use an empty findings list for a clean
            chapter. A critical finding means the chapter needs human review;
            do not mark a preference as critical. Respond in the language of
            the supplied chapter.
            """
        ).strip()
