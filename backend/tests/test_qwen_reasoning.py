from __future__ import annotations

import unittest

from app.llm.exceptions import TextModelPolicyError
from app.llm.manager import LLMManager
from app.llm.registry import ProviderRegistry
from app.llm.schemas import ChatMessage, ChatRequest


class QwenReasoningTests(unittest.IsolatedAsyncioTestCase):
    async def test_legacy_qwen_text_provider_is_rejected_before_factory(self) -> None:
        factory_calls = 0

        def forbidden_factory():
            nonlocal factory_calls
            factory_calls += 1
            raise AssertionError("Qwen text provider must remain unreachable")

        registry = ProviderRegistry()
        registry.register("qwen_local", forbidden_factory)

        with self.assertRaises(TextModelPolicyError):
            await LLMManager(registry).chat(
                "qwen_local",
                ChatRequest(
                    model="qwen3:8b",
                    messages=[
                        ChatMessage(role="user", content="policy sentinel")
                    ],
                ),
            )

        self.assertEqual(factory_calls, 0)
