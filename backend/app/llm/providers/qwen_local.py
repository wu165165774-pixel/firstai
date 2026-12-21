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
from app.llm.policy import require_deepseek_text_model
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
        # Keep this legacy provider importable for compatibility, but do not
        # allow direct construction to bypass the DeepSeek-only text policy.
        require_deepseek_text_model(self.name, self.model)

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

    @staticmethod
    def _thinking_disabled(request: ChatRequest) -> bool:
        chapter_prose = (
            request.metadata.get("workflow") == "chapter_production"
            and request.metadata.get("workflow_stage") in {"draft", "rewrite"}
        )
        return (
            request.reasoning_effort == "none"
            or (
                chapter_prose
                and request.reasoning_effort == "low"
            )
        )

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
            # Keep the application-level reasoning value top-level for
            # provider telemetry and compatibility with OpenAI-compatible
            # servers that support it.  Ollama-specific flags are forwarded
            # through ``extra_body`` below.
            "reasoning_effort": request.reasoning_effort,
            "extra_body": {
                "reasoning_effort": (
                    request.reasoning_effort
                ),
            },
        }
        # Qwen3 exposes a reasoning trace in Ollama's OpenAI-compatible API.
        # ``reasoning_effort=none`` is an application-level contract, but
        # Ollama does not interpret that extra_body field as a disable switch;
        # it still spends the completion budget on hidden thinking and may
        # return an empty/truncated ``content``.  Chapter prose uses the
        # low-effort lane for throughput, so disable hidden thinking there as
        # well; strategic calls keep their reasoning trace for planning and
        # consistency work.  The native-compatible ``think`` is an Ollama
        # extension and is not a keyword accepted by the OpenAI Python
        # client's ``chat.completions.create`` method. Put it in
        # ``extra_body`` so the client forwards it without raising a
        # TypeError.
        chapter_prose = (
            request.metadata.get("workflow") == "chapter_production"
            and request.metadata.get("workflow_stage") in {"draft", "rewrite"}
        )
        thinking_disabled = self._thinking_disabled(request)
        if thinking_disabled:
            kwargs["extra_body"]["think"] = False

        structured_target = (
            request.metadata.get("generation_target") == "story_bible"
            or request.metadata.get("generation_target") == "critic_review"
            or request.metadata.get("planner_target")
            in {
                "novel_plan",
                "story_arc",
                "chapter_plan",
            }
            # Consistency extraction is a strategic Qwen task and its caller
            # parses a single JSON object before applying deterministic
            # validation.  Keep the decoder constrained here as well; without
            # this branch a local model may emit Markdown or explanatory prose
            # even though the request is routed to the strategic lane.
            or bool(request.metadata.get("consistency_stage"))
        )
        if structured_target:
            structured_schema = request.metadata.get(
                "structured_output_schema"
            )
            if (
                request.metadata.get("generation_target") == "story_bible"
                and isinstance(structured_schema, dict)
            ):
                # Ollama supports constrained decoding from an inline JSON
                # Schema through its OpenAI-compatible response_format. Keep
                # strict=False because Pydantic supplies defaults for
                # non-required fields and remains the validation authority.
                kwargs["response_format"] = {
                    "type": "json_schema",
                    "json_schema": {
                        "name": "story_bible_candidate",
                        "strict": False,
                        "schema": structured_schema,
                    },
                }
            else:
                # Other structured tasks retain JSON-object mode until they
                # provide a target-specific schema.
                kwargs["response_format"] = {"type": "json_object"}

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

        thinking_disabled = self._thinking_disabled(request)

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
                    not thinking_disabled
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
