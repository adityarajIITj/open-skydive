"""Tier-0 offline mock provider (zero cost, zero API key required).

Used for benchmarking fixed ~7.3 MB media buffers, <5 ms kill switch latency,
DPI scaling, 48 px anchor snapping, 64x64 patch drift aborts, and dry-run crosshair demos.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Callable, Iterable

from open_skydive.providers.base import EscalationPlan, LiveProvider, ToolCall, ToolCallHandler


class MockProvider(LiveProvider):
    """Deterministic zero-key provider replaying scripted tool calls and optional audio chunks."""

    def __init__(
        self,
        *,
        scripted_calls: Iterable[ToolCall] = (),
        scripted_audio: Iterable[bytes] = (),
        on_audio_out: Callable[[bytes], None] | None = None,
        simulated_rtt_ms: float = 1.5,
    ) -> None:
        self._scripted_calls = list(scripted_calls)
        self._scripted_audio = list(scripted_audio)
        self._on_audio_out = on_audio_out
        self._tool_handler: ToolCallHandler | None = None
        self.connected = False
        self.last_ws_rtt_ms: float | None = simulated_rtt_ms
        self.estimated_cost_usd: float = 0.0
        self.frames_sent: int = 0
        self.audio_bytes_sent: int = 0
        self.tool_responses: list[tuple[str, str, dict[str, Any]]] = []
        self.recovery_crops: list[tuple[str, bytes, str]] = []
        self.escalations: list[dict[str, Any]] = []

    def on_tool_call(self, handler: ToolCallHandler) -> None:
        self._tool_handler = handler

    async def connect(self) -> None:
        self.connected = True
        for chunk in self._scripted_audio:
            if self._on_audio_out is not None:
                self._on_audio_out(chunk)

    async def send_audio(self, pcm_chunk: bytes) -> None:
        if not self.connected:
            raise RuntimeError("MockProvider is not connected")
        self.audio_bytes_sent += len(pcm_chunk)

    async def send_frame(self, jpeg_bytes: bytes, frame_id: int) -> None:
        del jpeg_bytes, frame_id
        if not self.connected:
            raise RuntimeError("MockProvider is not connected")
        self.frames_sent += 1
        if self._scripted_calls and self._tool_handler is not None:
            call = self._scripted_calls.pop(0)
            resp = await self._tool_handler(call)
            await self.send_tool_response(call.call_id, call.name, resp)

    async def send_tool_response(self, call_id: str, name: str, response: dict[str, Any]) -> None:
        self.tool_responses.append((call_id, name, response))

    async def send_recovery_crop(self, call_id: str, png_bytes: bytes, reason: str) -> None:
        self.recovery_crops.append((call_id, png_bytes, reason))

    async def escalate(
        self,
        *,
        frame_jpeg: bytes,
        goal: str,
        model: str | None = None,
        context: dict[str, Any] | None = None,
    ) -> EscalationPlan:
        t0 = time.perf_counter()
        chosen = model or "gemini-4-neon"
        self.escalations.append(
            {
                "model": chosen,
                "goal": goal,
                "frame_bytes": len(frame_jpeg),
                "context": context or {},
            }
        )
        await asyncio.sleep(0)
        return EscalationPlan(
            model=chosen,
            steps=[{"action": "noop", "reason": "mock_offline_escalation"}],
            raw_text='{"steps":[{"action":"noop","reason":"mock_offline_escalation"}]}',
            estimated_cost_usd=0.0,
            latency_ms=(time.perf_counter() - t0) * 1000.0,
        )

    async def close(self) -> None:
        self.connected = False
