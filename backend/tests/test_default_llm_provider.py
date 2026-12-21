from __future__ import annotations

import unittest

from app.agents.schemas import AgentContext
from app.blueprints.schemas import BlueprintGenerateRequest
from app.consistency.schemas import ConsistencyAnalyzeRequest
from app.llm.schemas import ChatMessage, ChatRequest
from app.orchestrator.schemas import (
    NovelOrchestrationCreateRequest,
    OrchestrationWorkflowPolicy,
)
from app.planner.schemas import PlannerGenerateRequest
from app.story_bible_generation.schemas import StoryBibleGenerateRequest
from app.workflows.schemas import ChapterWorkflowRequest


class DefaultLLMProviderTests(unittest.TestCase):
    def test_new_generation_paths_default_to_deepseek(self) -> None:
        cases = (
            ChatRequest(messages=[ChatMessage(role="user", content="test")]),
            AgentContext(user_id="u", novel_id="n", instruction="test"),
            PlannerGenerateRequest(target="novel_plan", instruction="test"),
            BlueprintGenerateRequest(user_id="u"),
            StoryBibleGenerateRequest(instruction="test"),
            ChapterWorkflowRequest(
                user_id="u",
                novel_id="n",
                instruction="test",
                chapter_plan_id="plan-1",
                chapter_plan_revision=1,
            ),
            ConsistencyAnalyzeRequest(
                user_id="u",
                chapter_number=1,
                content="test",
            ),
            OrchestrationWorkflowPolicy(),
            NovelOrchestrationCreateRequest(user_id="u").workflow,
        )

        self.assertEqual(
            [request.provider for request in cases],
            ["deepseek"] * len(cases),
        )


if __name__ == "__main__":
    unittest.main()
