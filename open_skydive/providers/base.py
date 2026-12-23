"""Abstract provider interface for live audio/video streaming & planner escalation."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable


@dataclass(frozen=True, slots=True)
class ToolCall:
    call_id: str
    name: str
    args: dict[str, Any] = field(default_factory=dict)
    received_ms: float = 0.0


@dataclass(frozen=True, slots=True)
class EscalationPlan:
    model: str
    steps: list[dict[str, Any]]
    raw_text: str = ""
    estimated_cost_usd: float = 0.0
    latency_ms: float = 0.0


ToolCallHandler = Callable[[ToolCall], Awaitable[dict[str, Any]]]


class LiveProvider(ABC):
    """Base contract for direct-stream desktop agent model providers."""

    @abstractmethod
    async def connect(self) -> None:
        """Open the live streaming session."""

    @abstractmethod
    async def send_audio(self, pcm_chunk: bytes) -> None:
        """Stream a 16 kHz mono int16 PCM audio chunk."""

    @abstractmethod
    async def send_frame(self, jpeg_bytes: bytes, frame_id: int) -> None:
        """Stream a diff-gated JPEG frame (1280x720 Q72)."""

    async def send_tool_response(self, call_id: str, name: str, response: dict[str, Any]) -> None:
        """Send tool execution result back to the active session."""

    async def send_recovery_crop(self, call_id: str, png_bytes: bytes, reason: str) -> None:
        """Return a 256x256 crosshair recovery crop to the active session."""

    @abstractmethod
    def on_tool_call(self, handler: ToolCallHandler) -> None:
        """Register an async callback invoked when the model emits a tool call."""

    @abstractmethod
    async def escalate(
        self,
        *,
        frame_jpeg: bytes,
        goal: str,
        model: str | None = None,
        context: dict[str, Any] | None = None,
    ) -> EscalationPlan:
        """Call planner escalation model (e.g. gemini-4-neon / gemini-4-carbon)."""

    @abstractmethod
    async def close(self) -> None:
        """Close the live session and release network resources."""
