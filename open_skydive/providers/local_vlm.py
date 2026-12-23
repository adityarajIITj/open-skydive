"""Offline local VLM provider — runs Qwen3-VL-2B-Instruct INT4 IN-PROCESS on CUDA.

Default mode uses `onnxruntime-genai-cuda` directly inside this process (NO Ollama,
NO llama-server, NO external daemon, ZERO API keys) while keeping
`OmniParser-v2.0_icon_detect` (50 ms) as the fast Tier-2 pixel snapper.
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
from open_skydive.keys import redact_text
from open_skydive.local_stt import LocalWhisperStt
from open_skydive.local_vlm_model import Qwen3VlLocalEngine, is_vlm_installed
from open_skydive.providers.base import EscalationPlan, LiveProvider, ToolCall, ToolCallHandler
from open_skydive.providers.free_combo import _SYSTEM_PROMPT, extract_assistant_message, validate_tool_json

logger = logging.getLogger(__name__)

# Qwen3-VL natively grounds in normalized [0..1000] coordinates; we scale them back to frame pixels.
_QWEN3_VL_SYSTEM_PROMPT = (
    "You are open-skydive, a Windows desktop assistant. "
    "Use normalized 0..1000 coordinates (0,0 top-left; 1000,1000 bottom-right). "
    "Your own window is hidden from screen capture, so use stop_agent to stop or close yourself. "
    "Respond ONLY with a single JSON object matching one of:\n"
    '{"tool": "click_anchor", "x": <0..1000>, "y": <0..1000>, "label": "<2-4 words>"}\n'
    '{"tool": "type_text", "text": "<string>", "press_enter": <true|false>, "label": "<optional>"}\n'
    '{"tool": "press_hotkey", "keys": ["alt", "f4"], "label": "<short description>"}\n'
    '{"tool": "open_app", "app": "<any installed app name, Start Menu name, or https:// URL>", "label": "<short description>"}\n'
    '{"tool": "stop_agent", "reason": "<short reason>"}\n'
    '{"tool": "none", "message": "<short reply>"}'
)

LocalVlmTransportFn = Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]]


def _scale_norm1000_call(call: ToolCall, frame_w: int = 1280, frame_h: int = 720) -> ToolCall:
    if call.name != "click_anchor":
        return call
    nx = max(0, min(1000, int(call.args["x"])))
    ny = max(0, min(1000, int(call.args["y"])))
    new_args = dict(call.args)
    new_args["x"] = int(round((nx / 1000.0) * frame_w))
    new_args["y"] = int(round((ny / 1000.0) * frame_h))
    return ToolCall(call_id=call.call_id, name=call.name, args=new_args, received_ms=call.received_ms)


class LocalVlmProvider(LiveProvider):
    """Turn-based offline provider running Qwen3-VL-2B INT4 in-process (or optional HTTP)."""

    def __init__(
        self,
        models: ModelsConfig | None = None,
        *,
        engine: Any = None,
        stt: Any = None,
        transport: LocalVlmTransportFn | None = None,
        on_audio_out: Callable[[bytes], None] | None = None,
        on_transcript: Callable[[str], None] | None = None,
        on_response: Callable[[ToolCall | None, str, str | None], None] | None = None,
        timeout_s: float = 30.0,
        min_speech_bytes: int = 4800,  # ~150 ms at 16 kHz mono int16
        silence_flush_chunks: int = 22,  # ~440 ms trailing silence
    ) -> None:
        del on_audio_out
        self.models = models if models is not None else ModelsConfig(provider="local_vlm")
        self._engine = engine
        self._stt = stt
        self._transport = transport
        self._on_transcript = on_transcript
        self._on_response = on_response
        self._timeout_s = timeout_s
        self._min_speech_bytes = min_speech_bytes
        self._silence_flush_chunks = silence_flush_chunks
        self._vad = EnergyVad()
        self._speech_buf = bytearray()
        self._in_turn = False
        self._silence_chunks = 0
        self._tool_handler: ToolCallHandler | None = None
        self._latest_frame_jpeg: bytes | None = None
        self._connected = False

        self.last_ws_rtt_ms: float | None = None
        self.last_error: str | None = None
        self.last_message: str = ""
        self.last_transcript: str = ""
        self.last_raw_reply: str = ""
        self.estimated_cost_usd: float = 0.0
        self.frames_sent: int = 0
        self.audio_bytes_sent: int = 0

    def __repr__(self) -> str:
        mode = "in-process" if (self._engine is not None or self._transport is None) else "http"
        return (
            f"LocalVlmProvider(mode={mode!r}, model={self.models.local_vlm_model!r}, "
            f"connected={self._connected})"
        )

    def on_tool_call(self, handler: ToolCallHandler) -> None:
        self._tool_handler = handler

    async def connect(self) -> None:
        self._connected = True
        self.last_error = None
        # Auto-load in-process CUDA engine when installed (or custom local path selected).
        if self._engine is None and self._transport is None:
            custom_path = self.models.local_vlm_path.strip()
            if custom_path:
                self._engine = await asyncio.to_thread(
                    Qwen3VlLocalEngine, model_path=custom_path, auto_install=False
                )
            elif is_vlm_installed():
                self._engine = await asyncio.to_thread(Qwen3VlLocalEngine, auto_install=False)

    async def send_audio(self, pcm_chunk: bytes) -> None:
        """Buffer speech via local VAD, transcribe offline with CPU Whisper, and act on it."""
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
            try:
                self._stt = LocalWhisperStt()
            except Exception as exc:
                self.last_error = f"Local Whisper unavailable: {redact_text(str(exc))}"
                return
        try:
            text = await asyncio.to_thread(self._stt.transcribe_pcm16, pcm_bytes)
        except Exception as exc:
            self.last_error = f"Local STT error: {redact_text(str(exc))}"
            logger.warning("%s", self.last_error)
            return
        if not text:
            return
        self.last_transcript = text
        if self._on_transcript is not None:
            self._on_transcript(text)
        call = await self.submit_text_command(text)
        if self._on_response is not None:
            self._on_response(call, self.last_message, self.last_error)

    async def transcribe_and_submit(self, pcm_bytes: bytes) -> None:
        """Public entry point for Push-to-Talk recordings (bypasses EnergyVad)."""
        if len(pcm_bytes) < 1600:
            self.last_error = "Recording too short — speak a little longer."
            if self._on_response is not None:
                self._on_response(None, "", self.last_error)
            return
        await self._transcribe_and_run(pcm_bytes)

    async def send_frame(self, jpeg_bytes: bytes, frame_id: int) -> None:
        del frame_id
        self._latest_frame_jpeg = jpeg_bytes
        self.frames_sent += 1

    async def submit_text_command(self, instruction: str) -> ToolCall | None:
        """Send an instruction + the latest 720p JPEG to the local VLM server."""
        if not instruction.strip():
            return None
        if self._latest_frame_jpeg is None:
            self.last_error = "No captured frame yet — wait for Live Capture Preview or click Snapshot."
            return None
        self.last_error = None
        self.last_message = ""
        t0 = time.perf_counter()
        raw = await self._chat(instruction.strip(), self._latest_frame_jpeg)
        self.last_raw_reply = raw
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
        if self._engine is not None:
            call = _scale_norm1000_call(call, frame_w=1280, frame_h=720)
        if self._tool_handler is not None:
            resp = await self._tool_handler(call)
            await self.send_tool_response(call.call_id, call.name, resp)
        return call

    async def send_recovery_crop(self, call_id: str, png_bytes: bytes, reason: str) -> None:
        if self._tool_handler is None:
            return
        prompt = f"Previous snap missed ({call_id}: {reason}). Re-anchor on the red crosshair."
        raw = await self._chat(prompt, png_bytes, mime_type="image/png")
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
        target_model = model or self.models.local_vlm_model
        prompt = (
            f"Goal: {goal}\n"
            f"Context: {json.dumps(context or {}, separators=(',', ':'))}\n"
            "Return JSON with key 'steps'."
        )
        raw = await self._chat(prompt, frame_jpeg, model_override=target_model)
        try:
            parsed = json.loads(raw)
            steps = parsed.get("steps", [parsed]) if isinstance(parsed, dict) else [{"raw": raw}]
        except json.JSONDecodeError:
            steps = [{"raw": raw.strip()}]
        return EscalationPlan(
            model=target_model,
            steps=steps if isinstance(steps, list) else [steps],
            raw_text=raw,
            estimated_cost_usd=0.0,
            latency_ms=(time.perf_counter() - t0) * 1000.0,
        )

    async def close(self) -> None:
        self._connected = False
        self._latest_frame_jpeg = None
        if self._engine is not None:
            import gc

            self._engine = None
            gc.collect()

    async def _chat(
        self,
        prompt: str,
        image_bytes: bytes,
        *,
        mime_type: str = "image/jpeg",
        model_override: str | None = None,
    ) -> str:
        # Preferred path: 100% in-process CUDA engine (no external server).
        if self._engine is not None:
            try:
                return await asyncio.to_thread(
                    self._engine.generate,
                    _QWEN3_VL_SYSTEM_PROMPT,
                    prompt,
                    image_bytes,
                )
            except Exception as exc:
                self.last_error = f"In-process local VLM error: {redact_text(str(exc))}"
                logger.warning("%s", self.last_error)
                return '{"tool":"none","message":"local vlm error"}'

        b64 = base64.b64encode(image_bytes).decode("ascii")
        payload: dict[str, Any] = {
            "model": model_override or self.models.local_vlm_model,
            "messages": [
                {"role": "system", "content": _SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {"type": "image_url", "image_url": {"url": f"data:{mime_type};base64,{b64}"}},
                    ],
                },
            ],
            "temperature": 0.0,
            "stream": False,
        }
        url = self.models.local_vlm_url
        try:
            if self._transport is not None:
                data = await self._transport(url, payload)
            else:
                data = await asyncio.to_thread(self._http_post, url, payload, self._timeout_s)
        except Exception as exc:
            self.last_error = (
                f"Local VLM request failed ({url}): {redact_text(str(exc))}. "
                "Install the in-process model (`python -m open_skydive.local_vlm_model install`) "
                "or start an OpenAI-compatible local server."
            )
            logger.warning("%s", self.last_error)
            return '{"tool":"none","message":"local vlm unavailable"}'

        choices = data.get("choices") or []
        if not choices:
            return ""
        content = (choices[0].get("message") or {}).get("content", "")
        return str(content)

    @staticmethod
    def _http_post(url: str, payload: dict[str, Any], timeout_s: float) -> dict[str, Any]:
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout_s) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"HTTP {exc.code}: {redact_text(str(exc.reason))}") from None
