from __future__ import annotations

import time
import uuid

from collections.abc import (
    AsyncIterator,
)
from typing import Any

from openai import AsyncOpenAI

from app.llm.base import BaseChatProvider
from app.config.settings import get_settings
from app.llm.schemas import (
    ChatMessage,
    ChatRequest,
    ChatResponse,
    TokenUsage,
)


class QwenLocalProvider(BaseChatProvider):
    """
    Local Qwen provider through Ollama's
    OpenAI-compatible API.
    """

    name = "qwen_local"

    def __init__(
        self,
        base_url: str | None = None,
        model: str | None = None,
    ) -> None:

        settings = get_settings()
        resolved_base_url = (
            base_url
            or settings.qwen_base_url
        ).rstrip("/")
        if not resolved_base_url.endswith("/v1"):
            resolved_base_url += "/v1"

        self.model = model or settings.qwen_model

        self.client = AsyncOpenAI(
            api_key="ollama",
            base_url=resolved_base_url,
        )

    @staticmethod
    def _message_to_dict(
        message: ChatMessage | dict[str, Any],
    ) -> dict[str, str]:

        if isinstance(
            message,
            ChatMessage,
        ):

            return {
                "role": message.role,
                "content": message.content,
            }

        return {
            "role": str(
                message["role"]
            ),
            "content": str(
                message["content"]
            ),
        }

    def _build_completion_kwargs(
        self,
        request: ChatRequest,
        *,
        stream: bool,
    ) -> dict[str, Any]:

        temperature = (
            0.7
            if request.temperature is None
            else request.temperature
        )

        kwargs: dict[str, Any] = {
            "model": (
                request.model
                or self.model
            ),
            "messages": [
                self._message_to_dict(
                    message
                )
                for message
                in request.messages
            ],
            "temperature": temperature,
            "stream": stream,
            "extra_body": {
                "reasoning_effort": (
                    request.reasoning_effort
                ),
            },
        }

        structured_target = (
            request.metadata.get("generation_target") == "story_bible"
            or request.metadata.get("generation_target") == "critic_review"
            or request.metadata.get("planner_target")
            in {
                "novel_plan",
                "story_arc",
                "chapter_plan",
            }
        )
        if structured_target:
            # Ollama's OpenAI-compatible endpoint constrains the decoder to
            # a JSON object, while Pydantic remains the authoritative schema.
            kwargs["response_format"] = {"type": "json_object"}

        chapter_prose = (
            request.metadata.get("workflow") == "chapter_production"
            and request.metadata.get("workflow_stage") in {"draft", "rewrite"}
        )
        if chapter_prose:
            # Ollama's OpenAI endpoint forwards these standard penalties to
            # llama.cpp. They reduce short-cycle prose loops without changing
            # structured planning/review sampling.
            kwargs["frequency_penalty"] = 0.25
            kwargs["presence_penalty"] = 0.05

        if request.max_tokens is not None:

            kwargs["max_tokens"] = (
                request.max_tokens
            )

        return kwargs

    async def chat(
        self,
        request: ChatRequest,
    ) -> ChatResponse:

        start = time.perf_counter()

        kwargs = (
            self._build_completion_kwargs(
                request,
                stream=False,
            )
        )

        response = (
            await self.client
            .chat
            .completions
            .create(
                **kwargs
            )
        )

        latency_ms = (
            time.perf_counter() - start
        ) * 1000

        usage = None

        if response.usage is not None:

            usage = TokenUsage(
                prompt_tokens=(
                    response.usage.prompt_tokens
                    or 0
                ),
                completion_tokens=(
                    response.usage
                    .completion_tokens
                    or 0
                ),
                total_tokens=(
                    response.usage.total_tokens
                    or 0
                ),
            )

        choice = response.choices[0]

        content = (
            choice.message.content
            or ""
        )

        selected_model = (
            getattr(
                response,
                "model",
                None,
            )
            or request.model
            or self.model
        )

        return ChatResponse(
            id=(
                getattr(
                    response,
                    "id",
                    None,
                )
                or str(uuid.uuid4())
            ),
            content=content,
            model=selected_model,
            provider=self.name,
            finish_reason=(
                choice.finish_reason
            ),
            usage=usage,
            latency_ms=latency_ms,
            metadata={
                "reasoning_effort": (
                    request.reasoning_effort
                ),
                "thinking_enabled": (
                    request.reasoning_effort
                    != "none"
                ),
            },
        )

    async def stream_chat(
        self,
        request: ChatRequest,
    ) -> AsyncIterator[str]:

        kwargs = (
            self._build_completion_kwargs(
                request,
                stream=True,
            )
        )

        stream = (
            await self.client
            .chat
            .completions
            .create(
                **kwargs
            )
        )

        async for chunk in stream:

            if not chunk.choices:
                continue

            content = (
                chunk
                .choices[0]
                .delta
                .content
            )

            if content:
                yield content

    async def health(
        self,
    ) -> bool:

        try:

            await self.client.models.list()

            return True

        except Exception:

            return False
