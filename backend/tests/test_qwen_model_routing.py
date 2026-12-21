import unittest

from app.llm.exceptions import TextModelPolicyError
from app.llm.manager import LLMManager
from app.llm.registry import ProviderRegistry
from app.llm.routing import infer_qwen_model_role
from app.llm.schemas import ChatMessage, ChatRequest


class QwenModelRoutingTests(unittest.IsolatedAsyncioTestCase):
    def test_legacy_role_classifier_remains_deterministic(self) -> None:
        self.assertEqual(
            infer_qwen_model_role(
                {"workflow_stage": "draft", "agent": "chapter"}
            ),
            "fast",
        )
        self.assertEqual(
            infer_qwen_model_role({"planner_target": "novel_plan"}),
            "strategic",
        )

    async def test_qwen_text_provider_is_rejected_before_instantiation(self) -> None:
        calls = []

        def forbidden_factory():
            calls.append("instantiated")
            raise AssertionError("disabled text provider must not be instantiated")

        registry = ProviderRegistry()
        registry.register("qwen_local", forbidden_factory)

        with self.assertRaises(TextModelPolicyError):
            await LLMManager(registry).chat(
                "qwen_local",
                ChatRequest(
                    model="qwen3:8b",
                    messages=[ChatMessage(role="user", content="policy probe")],
                ),
            )

        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
