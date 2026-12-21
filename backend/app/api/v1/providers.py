import asyncio
import time
from typing import Any, Literal
from urllib.parse import urlsplit

from anthropic import AsyncAnthropic
from fastapi import APIRouter, Query
from openai import AsyncOpenAI
from pydantic import BaseModel, ConfigDict, Field
from pydantic import field_validator

from app.llm.bootstrap import llm_manager, registry
from app.llm.exceptions import ProviderConfigurationError
from app.llm.policy import require_deepseek_text_model
from app.llm.schemas import ProviderCatalogData, ProviderCatalogResponse


router = APIRouter()


class ProviderTestRequest(BaseModel):
    """Ephemeral provider probe; credentials are never persisted."""

    model_config = ConfigDict(extra="forbid")

    protocol: Literal["ollama", "openai_compatible", "anthropic"] = (
        "openai_compatible"
    )
    base_url: str = Field(min_length=1, max_length=2048)
    api_key: str = Field(default="", max_length=4096)
    model: str = Field(min_length=1, max_length=256)
    timeout_ms: int = Field(default=8000, ge=500, le=30000)

    @field_validator("base_url")
    @classmethod
    def validate_base_url(cls, value: str) -> str:
        cleaned = value.strip().rstrip("/")
        parsed = urlsplit(cleaned)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ValueError("base_url must be an absolute HTTP(S) URL")
        if parsed.username or parsed.password:
            raise ValueError("base_url must not embed credentials")
        if parsed.query or parsed.fragment:
            raise ValueError("base_url must not contain a query or fragment")
        return cleaned


class ProviderTestResponse(BaseModel):
    code: int = 0
    message: str = "success"
    data: dict[str, Any]


@router.get("/providers", response_model=ProviderCatalogResponse)
async def providers(
    probe: bool = False,
    timeout_ms: int = Query(default=3000, ge=100, le=30000),
) -> ProviderCatalogResponse:

    catalog = await llm_manager.provider_status(
        probe=probe,
        timeout_ms=timeout_ms,
    )
    return ProviderCatalogResponse(
        data=ProviderCatalogData(
            providers=registry.list(),
            catalog=catalog,
            probed=probe,
        )
    )


def _safe_error(error: Exception, *, secret: str = "") -> str:
    # Do not echo request credentials or large provider responses to the UI.
    message = " ".join(str(error).split())
    if secret:
        message = message.replace(secret, "[redacted]")
    if not message:
        return "provider_request_failed"
    return message[:400]


@router.post("/providers/test", response_model=ProviderTestResponse)
async def test_provider(payload: ProviderTestRequest) -> ProviderTestResponse:
    """Run a bounded connectivity test using request-scoped credentials."""

    base_url = payload.base_url.strip().rstrip("/")
    started = time.perf_counter()

    try:
        require_deepseek_text_model(
            "openai" if payload.protocol == "openai_compatible" else payload.protocol,
            payload.model,
        )
    except ProviderConfigurationError:
        return ProviderTestResponse(
            data={
                "ok": False,
                "protocol": payload.protocol,
                "model": payload.model,
                "latency_ms": 0,
                "error": "disabled_by_model_policy",
            }
        )

    async def probe() -> tuple[str, str]:
        if payload.protocol in {"ollama", "openai_compatible"}:
            resolved_url = base_url
            if payload.protocol == "ollama" and not resolved_url.endswith("/v1"):
                resolved_url += "/v1"
            client = AsyncOpenAI(
                api_key=payload.api_key.strip() or "ollama",
                base_url=resolved_url,
                timeout=payload.timeout_ms / 1000,
            )
            response = await client.chat.completions.create(
                model=payload.model.strip(),
                messages=[
                    {
                        "role": "user",
                        "content": "Reply with exactly: CONNECTION_OK",
                    }
                ],
                max_tokens=8,
                temperature=0,
            )
            model = str(getattr(response, "model", None) or payload.model)
            return model, "connection_ok"

        client = AsyncAnthropic(
            api_key=payload.api_key.strip(),
            base_url=base_url,
            timeout=payload.timeout_ms / 1000,
        )
        response = await client.messages.create(
            model=payload.model.strip(),
            max_tokens=8,
            messages=[
                {
                    "role": "user",
                    "content": "Reply with exactly: CONNECTION_OK",
                }
            ],
        )
        model = str(getattr(response, "model", None) or payload.model)
        return model, "connection_ok"

    try:
        model, result = await asyncio.wait_for(
            probe(),
            timeout=payload.timeout_ms / 1000,
        )
    except TimeoutError:
        return ProviderTestResponse(
            data={
                "ok": False,
                "protocol": payload.protocol,
                "model": payload.model,
                "latency_ms": round((time.perf_counter() - started) * 1000, 2),
                "error": "provider_request_timed_out",
            }
        )
    except Exception as exc:
        return ProviderTestResponse(
            data={
                "ok": False,
                "protocol": payload.protocol,
                "model": payload.model,
                "latency_ms": round((time.perf_counter() - started) * 1000, 2),
                "error": _safe_error(exc, secret=payload.api_key),
            }
        )

    return ProviderTestResponse(
        data={
            "ok": True,
            "protocol": payload.protocol,
            "model": model,
            "latency_ms": round((time.perf_counter() - started) * 1000, 2),
            "message": result,
        }
    )
