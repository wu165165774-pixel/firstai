from functools import lru_cache
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):

    @staticmethod
    def _parse_policy_boolean(value: object) -> bool:
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            normalized = value.strip().lower()
            if normalized in {"true", "1", "yes", "on"}:
                return True
            if normalized in {"false", "0", "no", "off"}:
                return False
        raise ValueError("policy value must be a boolean")

    @field_validator("deepseek_only", mode="before")
    @classmethod
    def _require_deepseek_only(cls, value: object) -> bool:
        if not cls._parse_policy_boolean(value):
            raise ValueError("DeepSeek-only text model policy cannot be disabled")
        return True

    @field_validator("qwen_chat_enabled", mode="before")
    @classmethod
    def _require_qwen_chat_disabled(cls, value: object) -> bool:
        if cls._parse_policy_boolean(value):
            raise ValueError("Qwen text generation cannot be enabled")
        return False

    app_name: str = "NovelForge"

    api_version: str = "v1"

    debug: bool = False

    # Host-side Compose exposure policy. NovelForge is local-only by default.
    # Non-loopback exposure requires authentication and DEBUG=false unless the
    # operator explicitly accepts the risk through the insecure override.
    novelforge_bind_host: str = "127.0.0.1"

    allow_insecure_network_exposure: bool = False

    # Authentication is opt-in for local development. When enabled,
    # tokens are loaded from a JSON object without ever being returned
    # by an API. Example value:
    # {"long-secret":{"user_id":"alice","roles":["user"]}}
    auth_enabled: bool = False

    auth_tokens_json: str = "{}"

    # Plugin manifests are discovered read-only. Third-party code execution is
    # intentionally disabled until the runtime activation phase.
    plugin_root: str = "/app/plugins"

    plugin_enabled_json: str = "[]"

    plugin_execution_enabled: bool = False

    plugin_permission_grants_json: str = "{}"


    # DeepSeek

    # Fixed project policy: configuration cannot enable other text models.
    deepseek_only: Literal[True] = True

    deepseek_api_key: str = ""

    deepseek_base_url: str = (
        "https://api.deepseek.com"
    )

    deepseek_model: str = "deepseek-v4.1-flash"

    # Structured planning and long-form generation can take several minutes.
    # Keep DeepSeek's SDK timeout explicit instead of inheriting its short
    # default request timeout.
    deepseek_request_timeout_seconds: float = Field(
        default=600.0,
        gt=0,
        le=3600.0,
    )

    deepseek_max_retries: int = Field(default=2, ge=0, le=10)

    # OpenAI cloud API.
    openai_api_key: str = ""

    openai_base_url: str = "https://api.openai.com/v1"

    # The default runtime uses the configured OpenAI-compatible gateway. The
    # gateway currently exposes the DeepSeek V4.1 Flash model under this ID.
    openai_model: str = "deepseek-v4.1-flash"

    openai_request_timeout_seconds: float = Field(
        default=600.0,
        gt=0,
        le=3600.0,
    )

    openai_max_retries: int = Field(default=2, ge=0, le=10)

    # Anthropic Claude Messages API.
    claude_api_key: str = ""

    claude_base_url: str = "https://api.anthropic.com"

    claude_model: str = "claude-sonnet-5"

    claude_max_tokens: int = Field(default=4096, gt=0, le=128_000)

    # Alibaba Cloud Model Studio OpenAI-compatible API (Beijing).
    dashscope_api_key: str = ""

    dashscope_base_url: str = (
        "https://dashscope.aliyuncs.com/compatible-mode/v1"
    )

    dashscope_model: str = "qwen-plus"

    # Local Qwen / Ollama OpenAI-compatible endpoint.
    # Ollama remains available for embedding-based retrieval only.
    qwen_chat_enabled: Literal[False] = False

    qwen_base_url: str = "http://ollama:11434"

    qwen_model: str = "qwen3:8b"

    # Strategic local Qwen lane. Ollama's official Qwen3 catalog currently
    # exposes the 14B Q4_K_M build (the practical 15B-class Q4 option).
    # Keep this configurable so a locally built/custom 15B Q4 tag can be used
    # without changing application code.
    qwen_strategic_model: str = "qwen3:14b-q4_K_M"


    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
