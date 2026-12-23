"""Universal Anthropic Claude BYOK vision provider (Messages API).

Reads key solely from Windows Credential Manager (service="open-skydive", account="anthropic-api-key").
Supports local CPU Whisper STT (`LocalWhisperStt`, 0 MB VRAM) for voice commands as well as
typed commands via `submit_text_command()`.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import time
import urllib.error
import urllib.request
from typing import Any, Awaitable, Callable

from open_skydive.audio import EnergyVad
from open_skydive.config import ModelsConfig
from open_skydive.keys import redact_text, register_secret_for_redaction, require_api_key
from open_skydive.local_stt import LocalWhisperStt
from open_skydive.providers.base import EscalationPlan, LiveProvider, ToolCall, ToolCallHandler
from open_skydive.providers.free_combo import _SYSTEM_PROMPT, extract_assistant_message, validate_tool_json

logger = logging.getLogger(__name__)

ANTHROPIC_MESSAGES_URL = "https://api.anthropic.com/v1/messages"
ANTHROPIC_VERSION = "2023-06-01"

AnthropicTransportFn = Callable[[dict[str, Any], str], Awaitable[dict[str, Any]]]


class AnthropicProvider(LiveProvider):
    """BYOK provider for Anthropic Claude Messages API with vision."""

    def __init__(
        self,
        models: ModelsConfig | None = None,
        *,
        api_key: str | None = None,
        stt: Any = None,
        transport: AnthropicTransportFn | None = None,
        on_audio_out: Callable[[bytes], None] | None = None,
        on_transcript: Callable[[str], None] | None = None,
        min_speech_bytes: int = 4800,
        silence_flush_chunks: int = 22,
    ) -> None:
        del on_audio_out
        self.models = models if models is not None else ModelsConfig(provider="anthropic")
        self._explicit_key = api_key
        if api_key:
            register_secret_for_redaction(api_key)
        self._stt = stt
        self._transport = transport
        self._on_transcript = on_transcript
        self._min_speech_bytes = min_speech_bytes
        self._silence_flush_chunks = silence_flush_chunks

        self._vad = EnergyVad()
        self._speech_buf = bytearray()
        self._in_turn = False
        self._silence_chunks = 0
        self._latest_frame_jpeg: bytes | None = None
        self._tool_handler: ToolCallHandler | None = None
        self._connected = False

        self.last_ws_rtt_ms: float | None = None
        self.last_error: str | None = None
        self.last_message: str = ""
        self.last_transcript: str = ""
        self.estimated_cost_usd: float = 0.0
        self.frames_sent: int = 0
        self.audio_bytes_sent: int = 0

    def __repr__(self) -> str:
        return f"AnthropicProvider(model={self.models.anthropic_model!r}, connected={self._connected})"

    def _get_key(self) -> str:
        if self._explicit_key:
            register_secret_for_redaction(self._explicit_key)
            return self._explicit_key
        return require_api_key("anthropic")

    def on_tool_call(self, handler: ToolCallHandler) -> None:
        self._tool_handler = handler

    async def connect(self) -> None:
        self._get_key()
        self._connected = True
        self.last_error = None

    async def send_frame(self, jpeg_bytes: bytes, frame_id: int) -> None:
        del frame_id
        self._latest_frame_jpeg = jpeg_bytes
        self.frames_sent += 1

    async def send_audio(self, pcm_chunk: bytes) -> None:
        self.audio_bytes_sent += len(pcm_chunk)
        if not self._connected:
            return
        vad_res = self._vad.process(pcm_chunk)
        if vad_res.is_speech:
            self._in_turn = True
            self._silence_chunks = 0
            self._speech_buf.extend(pcm_chunk)
            return
        if self._in_turn:
            self._speech_buf.extend(pcm_chunk)
            self._silence_chunks += 1
            if self._silence_chunks >= self._silence_flush_chunks:
                utterance = bytes(self._speech_buf)
                self._speech_buf.clear()
                self._in_turn = False
                self._silence_chunks = 0
                if len(utterance) >= self._min_speech_bytes:
                    await self._transcribe_and_run(utterance)

    async def _transcribe_and_run(self, pcm_bytes: bytes) -> None:
        if self._stt is None:
            self._stt = LocalWhisperStt()
        try:
            text = await asyncio.to_thread(self._stt.transcribe_pcm16, pcm_bytes)
        except Exception as exc:
            self.last_error = f"Local STT error: {redact_text(str(exc))}"
            return
        if not text:
            return
        self.last_transcript = text
        if self._on_transcript is not None:
            self._on_transcript(text)
        await self.submit_text_command(text)

    async def submit_text_command(self, instruction: str) -> ToolCall | None:
        if not instruction.strip():
            return None
        if self._latest_frame_jpeg is None:
            self.last_error = "No captured frame yet — wait for preview or click Snapshot."
            return None
        self.last_error = None
        self.last_message = ""
        t0 = time.perf_counter()
        raw = await self._messages(instruction.strip(), self._latest_frame_jpeg)
        self.last_ws_rtt_ms = (time.perf_counter() - t0) * 1000.0
        call = validate_tool_json(raw)
        if call is None:
            if not self.last_error:
                msg = extract_assistant_message(raw)
                if msg:
                    self.last_message = redact_text(msg)
                else:
                    self.last_error = f"No action parsed. Model said: {redact_text(raw[:160]) or '(empty)'}"
            return None
        if self._tool_handler is not None:
            resp = await self._tool_handler(call)
            await self.send_tool_response(call.call_id, call.name, resp)
        return call

    async def send_recovery_crop(self, call_id: str, png_bytes: bytes, reason: str) -> None:
        if self._tool_handler is None:
            return
        prompt = f"Previous snap missed ({call_id}: {reason}). Re-anchor on the red crosshair."
        raw = await self._messages(prompt, png_bytes, mime_type="image/png")
        call = validate_tool_json(raw)
        if call is not None:
            await self._tool_handler(call)

    async def escalate(
        self,
        *,
        frame_jpeg: bytes,
        goal: str,
        model: str | None = None,
        context: dict[str, Any] | None = None,
    ) -> EscalationPlan:
        t0 = time.perf_counter()
        chosen = model or self.models.anthropic_model
        prompt = (
            f"Goal: {goal}\n"
            f"Context: {json.dumps(context or {}, separators=(',', ':'))}\n"
            "Return JSON with key 'steps'."
        )
        raw = await self._messages(prompt, frame_jpeg, model_override=chosen)
        try:
            parsed = json.loads(raw)
            steps = parsed.get("steps", [parsed]) if isinstance(parsed, dict) else [{"raw": raw}]
        except json.JSONDecodeError:
            steps = [{"raw": raw.strip()}]
        return EscalationPlan(
            model=chosen,
            steps=steps if isinstance(steps, list) else [steps],
            raw_text=raw,
            estimated_cost_usd=0.0,
            latency_ms=(time.perf_counter() - t0) * 1000.0,
        )

    async def close(self) -> None:
        self._connected = False
        self._speech_buf.clear()

    async def _messages(
        self,
        prompt: str,
        image_bytes: bytes,
        *,
        mime_type: str = "image/jpeg",
        model_override: str | None = None,
    ) -> str:
        key = self._get_key()
        payload: dict[str, Any] = {
            "model": model_override or self.models.anthropic_model,
            "max_tokens": 256,
            "temperature": 0.0,
            "system": _SYSTEM_PROMPT,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "image",
                            "source": {
                                "type": "base64",
                                "media_type": mime_type,
                                "data": base64.b64encode(image_bytes).decode("ascii"),
                            },
                        },
                        {"type": "text", "text": prompt},
                    ],
                }
            ],
        }
        try:
            if self._transport is not None:
                data = await self._transport(payload, key)
            else:
                data = await asyncio.to_thread(self._http_post, payload, key)
        except Exception as exc:
            self.last_error = f"Anthropic request failed: {redact_text(str(exc))}"
            logger.warning("%s", self.last_error)
            return '{"tool":"none","message":"anthropic error"}'

        blocks = data.get("content") or []
        return "".join(str(b.get("text", "")) for b in blocks if b.get("type") == "text")

    @staticmethod
    def _http_post(payload: dict[str, Any], api_key: str) -> dict[str, Any]:
        req = urllib.request.Request(
            ANTHROPIC_MESSAGES_URL,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "x-api-key": api_key,
                "anthropic-version": ANTHROPIC_VERSION,
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=30.0) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = ""
            try:
                body = exc.read().decode("utf-8", errors="ignore")
            except Exception:
                pass
            raise RuntimeError(f"HTTP {exc.code}: {redact_text(body or str(exc.reason))}") from None
