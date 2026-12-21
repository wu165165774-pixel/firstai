from __future__ import annotations

import os
import unittest
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.config.settings import Settings, settings
from app.llm.exceptions import TextModelPolicyError
from app.llm.manager import LLMManager
from app.llm.policy import is_deepseek_model
from app.llm.registry import ProviderRegistry
from app.llm.schemas import ChatMessage, ChatRequest, ChatResponse, ProviderDescriptor
from app.main import app


class TextModelPolicyTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        policy = patch.object(settings, "deepseek_only", True)
        policy.start()
        self.addCleanup(policy.stop)
        self.registry = ProviderRegistry()
        self.calls = []

    def _register(self, name: str, model: str = "deepseek-test") -> None:
        def factory():
            self.calls.append(name)
            provider = AsyncMock()
            provider.chat.return_value = ChatResponse(
                content="ok", provider=name, model=model
            )
            provider.health.return_value = True
            return provider

        self.registry.register(
            name,
            factory,
            descriptor=ProviderDescriptor(
                name=name, default_model=model,
                supported_models=[model, "qwen-plus", "gpt-test"],
            ),
        )

    @staticmethod
    def _request(model: str | None = None) -> ChatRequest:
        return ChatRequest(
            messages=[ChatMessage(role="user", content="test")], model=model
        )

    def test_fresh_settings_enforce_policy_by_default(self) -> None:
        defaults = Settings(_env_file=None)
        self.assertTrue(defaults.deepseek_only)
        self.assertFalse(defaults.qwen_chat_enabled)
        with self.assertRaises(ValidationError):
            Settings(_env_file=None, deepseek_only=False)
        with self.assertRaises(ValidationError):
            Settings(_env_file=None, qwen_chat_enabled=True)
        with patch.dict(os.environ, {"DEEPSEEK_ONLY": "false"}):
            with self.assertRaises(ValidationError):
                Settings(_env_file=None)
        with patch.dict(os.environ, {"QWEN_CHAT_ENABLED": "true"}):
            with self.assertRaises(ValidationError):
                Settings(_env_file=None)
        with patch.dict(
            os.environ,
            {"DEEPSEEK_ONLY": "true", "QWEN_CHAT_ENABLED": "false"},
            clear=True,
        ):
            environment_defaults = Settings(_env_file=None)
        self.assertTrue(environment_defaults.deepseek_only)
        self.assertFalse(environment_defaults.qwen_chat_enabled)
        explicit_compose_values = Settings(
            _env_file=None,
            deepseek_only="true",
            qwen_chat_enabled="false",
        )
        self.assertTrue(explicit_compose_values.deepseek_only)
        self.assertFalse(explicit_compose_values.qwen_chat_enabled)

    def test_model_names_exclude_non_deepseek_and_distill_aliases(self) -> None:
        for name in ("deepseek-flash", "DeepSeek/DeepSeek-V4.1-Flash", "deepseek"):
            with self.subTest(name=name):
                self.assertTrue(is_deepseek_model(name))
        for name in (None, "", "qwen3:8b", "gpt-test", "not-deepseek", "deepseek-qwen",
                     "deepseek-r1-distill-llama", "qwen/deepseek-test"):
            with self.subTest(name=name):
                self.assertFalse(is_deepseek_model(name))

    async def test_legacy_providers_cannot_bypass_policy(self) -> None:
        manager = LLMManager(self.registry)
        with (
            patch.object(settings, "qwen_chat_enabled", True),
            patch.object(settings, "deepseek_only", False),
        ):
            for name in ("qwen_local", "dashscope", "claude", "custom"):
                self._register(name)
                with self.subTest(provider=name):
                    with self.assertRaises(TextModelPolicyError):
                        await manager.chat(name, self._request("deepseek-test"))
        self.assertEqual(self.calls, [])

    async def test_model_overrides_are_rejected_before_factory_or_network(self) -> None:
        manager = LLMManager(self.registry)
        for name in ("deepseek", "openai"):
            self._register(name)
            for model in ("qwen3:8b", "gpt-test", "deepseek-r1-distill-qwen"):
                with self.subTest(provider=name, model=model):
                    with self.assertRaises(TextModelPolicyError):
                        await manager.chat(name, self._request(model))
        self.assertEqual(self.calls, [])

    async def test_deepseek_and_compatible_transport_are_allowed(self) -> None:
        manager = LLMManager(self.registry)
        for name in ("deepseek", "openai"):
            self._register(name)
            response = await manager.chat(name, self._request("vendor/deepseek-test"))
            self.assertEqual(response.content, "ok")
        self.assertEqual(self.calls, ["deepseek", "openai"])

    async def test_configured_model_is_checked_when_request_omits_model(self) -> None:
        self._register("openai")
        with patch.object(settings, "openai_model", "qwen-plus"):
            with self.assertRaises(TextModelPolicyError):
                await LLMManager(self.registry).chat("openai", self._request())
        self.assertEqual(self.calls, [])

    async def test_stream_and_health_apply_policy_before_instantiation(self) -> None:
        self._register("qwen_local")
        manager = LLMManager(self.registry)
        with self.assertRaises(TextModelPolicyError):
            async for _ in manager.stream_chat("qwen_local", self._request()):
                self.fail("blocked stream must not yield text")
        with self.assertRaises(TextModelPolicyError):
            await manager.health("qwen_local")
        self.assertEqual(self.calls, [])

    async def test_catalog_does_not_probe_disabled_providers(self) -> None:
        for name in ("qwen_local", "dashscope", "claude", "openai", "deepseek"):
            self._register(name)
        catalog = await LLMManager(self.registry).provider_status(probe=True)
        by_name = {item.name: item for item in catalog}
        for name in ("qwen_local", "dashscope", "claude"):
            self.assertFalse(by_name[name].configured)
            self.assertFalse(by_name[name].available)
            self.assertEqual(by_name[name].health_error, "disabled_by_model_policy")
        self.assertEqual(sorted(self.calls), ["deepseek", "openai"])
        self.assertEqual(by_name["openai"].supported_models, ["deepseek-test"])


class TextModelPolicyApiTests(unittest.TestCase):
    def test_connection_probe_cannot_call_other_models(self) -> None:
        with (
            patch.object(settings, "deepseek_only", True),
            patch("app.api.v1.providers.AsyncOpenAI") as openai_client,
            patch("app.api.v1.providers.AsyncAnthropic") as anthropic_client,
        ):
            for protocol, model in (
                ("ollama", "qwen3:8b"), ("anthropic", "claude-test"),
                ("openai_compatible", "qwen-plus"),
                ("openai_compatible", "deepseek-r1-distill-qwen"),
            ):
                response = TestClient(app).post("/api/v1/providers/test", json={
                    "protocol": protocol, "base_url": "https://provider.example.test/v1",
                    "model": model, "api_key": "ephemeral-secret",
                })
                self.assertEqual(response.status_code, 200)
                self.assertFalse(response.json()["data"]["ok"])
                self.assertEqual(response.json()["data"]["error"], "disabled_by_model_policy")
                self.assertNotIn("ephemeral-secret", response.text)
            openai_client.assert_not_called()
            anthropic_client.assert_not_called()

    def test_chat_rejects_legacy_provider_with_a_clear_http_error(self) -> None:
        with (
            patch.object(settings, "deepseek_only", True),
            patch("app.api.v1.chat.memory_context_builder.build", new_callable=AsyncMock, return_value=""),
        ):
            response = TestClient(app).post("/api/v1/chat", json={
                "provider": "dashscope", "model": "qwen-plus",
                "messages": [{"role": "user", "content": "test"}],
            })
        self.assertEqual(response.status_code, 422)
        self.assertIn("DeepSeek-only", response.json()["message"])


if __name__ == "__main__":
    unittest.main()
