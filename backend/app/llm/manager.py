import asyncio
import time

from collections.abc import AsyncIterator
from app.config.settings import get_settings
from .exceptions import ProviderConfigurationError
from .policy import is_deepseek_model, require_deepseek_text_model
from .registry import ProviderRegistry
from .routing import route_qwen_request
from .schemas import ChatRequest, ChatResponse, ProviderStatus

class LLMManager:
    def __init__(self, registry: ProviderRegistry) -> None:
        self._registry = registry

    def _ensure_provider_enabled(
        self, provider: str, model: str | None = None
    ) -> None:
        settings = get_settings()
        default_model = {
            "deepseek": settings.deepseek_model,
            "openai": settings.openai_model,
        }.get(provider)
        require_deepseek_text_model(
            provider, model or default_model
        )
        if provider == "qwen_local" and not settings.qwen_chat_enabled:
            raise ProviderConfigurationError(
                "Qwen chat generation is disabled; use the DeepSeek Provider."
            )

    async def chat(self, provider: str, request: ChatRequest) -> ChatResponse:
        self._ensure_provider_enabled(provider, request.model)
        routed_request, routing_metadata = route_qwen_request(
            request,
            provider=provider,
        )
        response = await self._registry.get(provider).chat(routed_request)
        if routing_metadata:
            response.metadata.update(routing_metadata)
        return response

    async def stream_chat(self, provider: str, request: ChatRequest) -> AsyncIterator[str]:
        self._ensure_provider_enabled(provider, request.model)
        routed_request, _ = route_qwen_request(
            request,
            provider=provider,
        )
        async for chunk in self._registry.get(provider).stream_chat(routed_request):
            yield chunk

    async def health(self, provider: str) -> bool:
        self._ensure_provider_enabled(provider)
        return await self._registry.get(provider).health()

    def providers(self) -> list[str]:
        return self._registry.list()

    async def provider_status(
        self,
        *,
        probe: bool = False,
        timeout_ms: int = 3000,
    ) -> list[ProviderStatus]:
        async def resolve(name: str) -> ProviderStatus:
            descriptor = self._registry.describe(name)
            configured = self._registry.configured(name)
            policy_enabled = True
            policy_blocked = False
            try:
                self._ensure_provider_enabled(name)
            except ProviderConfigurationError:
                configured = False
                policy_blocked = True
            if policy_enabled and name in {"deepseek", "openai"}:
                descriptor = descriptor.model_copy(
                    update={
                        "supported_models": [
                            model for model in descriptor.supported_models
                            if is_deepseek_model(model)
                        ],
                    }
                )
            available: bool | None = None
            latency_ms: float | None = None
            health_error: str | None = None

            if probe:
                if not configured:
                    available = False
                    health_error = (
                        "disabled_by_model_policy" if policy_blocked
                        else "not_configured"
                    )
                else:
                    started = time.perf_counter()
                    try:
                        available = await asyncio.wait_for(
                            self.health(name),
                            timeout=timeout_ms / 1000,
                        )
                        if not available:
                            health_error = "health_check_failed"
                    except TimeoutError:
                        available = False
                        health_error = "health_check_timed_out"
                    except Exception:
                        available = False
                        health_error = "health_check_failed"
                    latency_ms = (time.perf_counter() - started) * 1000

            return ProviderStatus(
                **descriptor.model_dump(),
                configured=configured,
                available=available,
                latency_ms=latency_ms,
                health_error=health_error,
            )

        return list(
            await asyncio.gather(
                *(resolve(name) for name in self.providers())
            )
        )
