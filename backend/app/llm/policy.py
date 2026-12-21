"""Fixed DeepSeek-only policy for text generation and request probes."""

from .exceptions import TextModelPolicyError


def is_deepseek_model(model: str | None) -> bool:
    name = (model or "").strip().lower()
    if any(marker in name for marker in ("qwen", "distill", "llama")):
        return False
    basename = name.rsplit("/", 1)[-1]
    return basename == "deepseek" or basename.startswith("deepseek-")


def require_deepseek_text_model(
    provider: str,
    model: str | None,
) -> None:
    if (
        provider not in {"deepseek", "openai"} or not is_deepseek_model(model)
    ):
        raise TextModelPolicyError(
            "Text provider or model is disabled by the DeepSeek-only policy; "
            "use a DeepSeek model "
            "through the DeepSeek or OpenAI-compatible Provider."
        )
