from __future__ import annotations

from typing import Any, Callable

from open_skydive.config import ModelsConfig
from open_skydive.providers.anthropic_provider import AnthropicProvider
from open_skydive.providers.base import EscalationPlan, LiveProvider, ToolCall, ToolCallHandler
from open_skydive.providers.free_combo import FreeComboProvider
from open_skydive.providers.gemini_live import GeminiLiveProvider, format_quota_diagnostic
from open_skydive.providers.groq_provider import GroqProvider
from open_skydive.providers.local_vlm import LocalVlmProvider
from open_skydive.providers.mock import MockProvider
from open_skydive.providers.openai_provider import OpenAiProvider


def create_provider(
    models: ModelsConfig,
    *,
    on_audio_out: Callable[[bytes], None] | None = None,
    **kwargs: Any,
) -> LiveProvider:
    """Instantiate any configured Tier 0/1/2 BYOK or local provider."""
    if models.provider == "mock":
        return MockProvider(on_audio_out=on_audio_out, **kwargs)
    if models.provider == "free_combo":
        return FreeComboProvider(models, **kwargs)
    if models.provider == "local_vlm":
        return LocalVlmProvider(models, on_audio_out=on_audio_out, **kwargs)
    if models.provider == "groq":
        return GroqProvider(models, on_audio_out=on_audio_out, **kwargs)
    if models.provider == "gemini":
        return GeminiLiveProvider(models, on_audio_out=on_audio_out, **kwargs)
    if models.provider == "openai":
        return OpenAiProvider(models, on_audio_out=on_audio_out, **kwargs)
    if models.provider == "anthropic":
        return AnthropicProvider(models, on_audio_out=on_audio_out, **kwargs)
    raise ValueError(f"Unsupported provider: {models.provider!r}")


__all__ = [
    "AnthropicProvider",
    "EscalationPlan",
    "FreeComboProvider",
    "GeminiLiveProvider",
    "GroqProvider",
    "LiveProvider",
    "LocalVlmProvider",
    "MockProvider",
    "OpenAiProvider",
    "ToolCall",
    "ToolCallHandler",
    "create_provider",
    "format_quota_diagnostic",
]
