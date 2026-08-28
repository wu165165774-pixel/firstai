from __future__ import annotations

from typing import Any

from app.agents.registry import AgentRegistry
from app.agents.schemas import (
    AgentContext,
    AgentResult,
)
from app.agents.errors import AgentNotFoundError


class AgentManager:
    """
    Agent 统一管理器。
    """

    def __init__(
        self,
        registry: AgentRegistry,
        llm_manager=None,
    ) -> None:

        self._registry = registry
        self._llm_manager = llm_manager
        self._critic_agents: dict[str, Any] = {}

    async def execute(
        self,
        agent_name: str,
        context: AgentContext | dict[str, Any],
    ) -> AgentResult:

        if not isinstance(
            context,
            AgentContext,
        ):

            context = AgentContext.model_validate(
                context
            )

        try:
            agent = self._registry.get(agent_name)
        except AgentNotFoundError:
            normalized = str(agent_name or "").strip().lower()
            if not normalized.startswith("critic_") or self._llm_manager is None:
                raise
            from app.agents.critic_agent import SpecializedCriticAgent

            critic = normalized.removeprefix("critic_")
            agent = self._critic_agents.get(normalized)
            if agent is None:
                agent = SpecializedCriticAgent(self._llm_manager, critic)
                self._critic_agents[normalized] = agent

        return await agent.run(
            context
        )

    def agents(
        self,
    ) -> list[str]:

        return self._registry.list()

    def registry(
        self,
    ) -> AgentRegistry:

        return self._registry
