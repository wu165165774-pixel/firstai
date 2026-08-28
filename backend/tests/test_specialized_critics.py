from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from app.agents.critic_agent import SpecializedCriticAgent
from app.agents.schemas import AgentContext
from app.llm.schemas import ChatResponse


class SpecializedCriticAgentTests(unittest.IsolatedAsyncioTestCase):
    async def test_critic_is_independently_routed_and_json_targeted(self) -> None:
        response = ChatResponse(
            content='{"critic":"plot","score":92,"summary":"ok","findings":[]}',
            provider="test",
            model="critic-model",
            finish_reason="stop",
        )
        manager = SimpleNamespace(chat=AsyncMock(return_value=response))
        result = await SpecializedCriticAgent(manager, "plot").run(
            AgentContext(
                user_id="u",
                novel_id="n",
                instruction="评审章节",
                provider="test",
                model="critic-model",
                use_memory=False,
                use_canon=False,
                task_mode="creative",
                metadata={"generation_target": "critic_review"},
            )
        )
        self.assertEqual(result.agent, "critic_plot")
        request = manager.chat.await_args.args[1]
        self.assertEqual(request.metadata["generation_target"], "critic_review")
        self.assertTrue(
            any(
                item["prompt_id"] == "agent.critic_plot.request"
                for item in request.metadata["prompt_provenance"]
            )
        )


if __name__ == "__main__":
    unittest.main()
