"""Smart Model Router mapping task traits & available credentials to the right model role."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class RouteDecision:
    provider: str
    model: str
    role: str  # "fast" | "vision" | "planner" | "escalation" | "stt" | "offline"
    reason: str


def choose_route(
    *,
    available_keys: dict[str, bool],
    needs_vision: bool = False,
    complex_multi_step: bool = False,
    stalled_attempts: int = 0,
    prefer_offline: bool = False,
) -> RouteDecision:
    """Select the fastest capable model based on task traits and Credential Manager availability."""
    if prefer_offline:
        return RouteDecision("local_vlm", "qwen3-vl-2b-cuda-int4", "offline", "Offline mode requested")

    # Escalation on repeated stalls -> strongest reasoning/vision model available.
    if stalled_attempts >= 2:
        if available_keys.get("anthropic"):
            return RouteDecision("anthropic", "claude-sonnet-4-20250514", "escalation", "Escalated after repeated stalls")
        if available_keys.get("openai"):
            return RouteDecision("openai", "gpt-4o", "escalation", "Escalated after repeated stalls")
        if available_keys.get("gemini"):
            return RouteDecision("gemini", "gemini-4-neon", "escalation", "Escalated after repeated stalls")
        if available_keys.get("groq"):
            return RouteDecision("groq", "openai/gpt-oss-120b", "escalation", "Fallback escalation on Groq 120B")

    # Visual grounding / screenshot critique tasks.
    if needs_vision:
        if available_keys.get("anthropic"):
            return RouteDecision("anthropic", "claude-sonnet-4-20250514", "vision", "Strongest vision reasoning")
        if available_keys.get("openai"):
            return RouteDecision("openai", "gpt-4o-mini", "vision", "Fast cloud vision")
        if available_keys.get("gemini"):
            return RouteDecision("gemini", "gemini-live-1", "vision", "Live multimodal stream")
        if available_keys.get("openrouter"):
            return RouteDecision("free_combo", "openrouter/free", "vision", "Zero-billing cloud vision")
        return RouteDecision("local_vlm", "qwen3-vl-2b-cuda-int4", "vision", "Local CUDA vision fallback")

    # Complex multi-step planning (Code-as-Action SDK / unfamiliar app workflows).
    if complex_multi_step:
        if available_keys.get("groq"):
            return RouteDecision("groq", "openai/gpt-oss-120b", "planner", "Fast 120B planning on Groq")
        if available_keys.get("anthropic"):
            return RouteDecision("anthropic", "claude-sonnet-4-20250514", "planner", "Strong multi-step planner")
        if available_keys.get("openai"):
            return RouteDecision("openai", "gpt-4o-mini", "planner", "Cloud planner")
        if available_keys.get("gemini"):
            return RouteDecision("gemini", "gemini-4-neon", "planner", "Gemini planner")

    # Default fast lane.
    if available_keys.get("groq"):
        return RouteDecision("groq", "openai/gpt-oss-120b", "fast", "Fastest available OS planner")
    if available_keys.get("openai"):
        return RouteDecision("openai", "gpt-4o-mini", "fast", "Fast OpenAI lane")
    if available_keys.get("anthropic"):
        return RouteDecision("anthropic", "claude-sonnet-4-20250514", "fast", "Anthropic lane")
    if available_keys.get("gemini"):
        return RouteDecision("gemini", "gemini-live-1", "fast", "Gemini lane")
    if available_keys.get("openrouter"):
        return RouteDecision("free_combo", "openrouter/free", "fast", "OpenRouter free lane")
    return RouteDecision("mock", "mock", "fast", "No API keys configured")
